"""Gemini Flash as the INTELLIGENCE layer: it only TRANSLATES a messy spoken sentence into one validated command.

What Gemini can and cannot do
  * It never touches the ledger. Its output is JSON that is validated here, then turned into a short canonical sentence that goes
    through the SAME deterministic pipeline as any other utterance (customer resolution against the merchant's own directory, exact
    integer-paise amounts, explicit confirmation, idempotency, reversal-instead-of-delete). Nothing it says can save, change or delete
    anything by itself.
  * It is called only when the deterministic parser is unsure (unknown intent, ambiguity, missing customer, possible customer switch
    while something is pending). Plain commands like "Suresh ka 340 udhaar" or "haan" never cost a model call.
  * Any failure (no key, timeout, HTTP error, bad JSON, invalid fields) means "no help": the deterministic path continues unchanged.
  * Amounts are cross-checked: if the parser and Gemini disagree, the amount is dropped and the merchant is asked.
Privacy: the transcript, the merchant's own customer names and a short pending summary go to Google when GEMINI_API_KEY is set. Without
a key (or VAADA_LLM=off) nothing is sent. The key lives only in the server environment.
"""
import json
import logging
import os
import re
import time
from decimal import Decimal, InvalidOperation

from intent.extractor import classify_direction_answer
from difflib import SequenceMatcher
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx

log = logging.getLogger("vaada.gemini")
URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
ACTS = ["ADD_CREDIT", "RECORD_PAYMENT", "BALANCE", "HISTORY", "DAILY_SUMMARY", "REMOVE_ENTRY", "CREATE_CUSTOMER",
        "CONFIRM", "CANCEL", "CORRECTION", "ANSWER", "UNKNOWN"]
MAX_NAMES = 100
MAX_AMOUNT_RUPEES = Decimal("100000000")

SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "act": {"type": "STRING", "enum": ACTS},
        "customer": {"type": "STRING", "nullable": True},
        "new_customer_name": {"type": "STRING", "nullable": True},
        "amount_rupees": {"type": "NUMBER", "nullable": True},
        "direction": {"type": "STRING", "enum": ["CREDIT", "PAYMENT"], "nullable": True},
        "is_new_command": {"type": "BOOLEAN"},
        "mentions_past_date": {"type": "BOOLEAN"},
    },
    "required": ["act", "is_new_command"],
}

SYSTEM = (
    "You convert ONE spoken sentence from an Indian kirana shop owner (Hindi, Telugu, Tamil, Kannada or English, often code-mixed or "
    "romanised) into a JSON command for a credit ledger (khata). Output JSON only.\\n"
    "Rules: never invent a customer, amount or direction; use null when it was not said. credit = customer owes / udhaar / baaki / goods "
    "given on credit. payment = customer paid / jama / diye. 'customer' = the person the entry is about: copy the spelling from "
    "DIRECTORY when the speech matches one (accent and spelling variants are fine), otherwise the name as spoken. amount_rupees = the "
    "amount as a plain number of rupees (3 lakh 40 thousand = 340000; 'three forty' = 340); null if unclear. Use CREATE_CUSTOMER with "
    "new_customer_name only when asked to add a new customer. REMOVE_ENTRY only for an explicit remove/delete/cancel of a SAVED entry.\\n"
    "PENDING describes what the assistant just asked. If the sentence answers or edits it use ANSWER, CORRECTION, CONFIRM or CANCEL and "
    "is_new_command=false. If it starts a different request (another customer or operation) set is_new_command=true, even if something "
    "is pending. mentions_past_date=true if it refers to a day before today (yesterday, kal diya tha...)."
)


class GeminiClient:
    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None, timeout: Optional[float] = None,
                 post: Optional[Callable[..., Tuple[int, Any]]] = None, clock: Callable[[], float] = time.monotonic):
        env = os.environ
        self._key = (api_key if api_key is not None else env.get("GEMINI_API_KEY", "")).strip()
        self.model = (model or env.get("GEMINI_MODEL") or "gemini-3.5-flash-lite").strip()
        self.timeout = float(timeout or env.get("GEMINI_TIMEOUT") or 4.0)
        self.enabled = bool(self._key) and (env.get("VAADA_LLM", "on").strip().lower() not in ("0", "off", "false", "no"))
        self._post, self._clock = post or self._httpx_post, clock
        self._fails, self._open_until = 0, 0.0

    @staticmethod
    def _httpx_post(url, headers, body, timeout):
        r = httpx.post(url, headers=headers, json=body, timeout=timeout)
        return r.status_code, r.json() if r.content else {}

    def available(self) -> bool:
        return self.enabled and self._clock() >= self._open_until

    def interpret(self, utterance: str, context: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """-> the raw parsed JSON object, or None on ANY problem (never raises, never logs content or the key)."""
        if not self.available():
            return None
        prompt = "CONTEXT: " + json.dumps(context, ensure_ascii=False, separators=(",", ":")) + "\nSENTENCE: " + utterance
        body = {"systemInstruction": {"parts": [{"text": SYSTEM}]}, "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": 0, "maxOutputTokens": 200, "responseMimeType": "application/json",
                                     "responseSchema": SCHEMA}}
        try:
            status, data = self._post(URL.format(model=self.model), {"x-goog-api-key": self._key, "Content-Type": "application/json"},
                                      body, self.timeout)
            if status != 200:
                raise RuntimeError(f"http {status}")
            text = data["candidates"][0]["content"]["parts"][0]["text"]
            out = json.loads(text)
            if not isinstance(out, dict):
                raise ValueError("not an object")
            self._fails = 0
            return out
        except Exception as exc:                                  # unavailable, slow, malformed: deterministic path takes over
            self._fails += 1
            if self._fails >= 3:                                  # circuit breaker: stop paying the timeout on every turn
                self._open_until = self._clock() + 60.0
                self._fails = 0
            log.warning("gemini unavailable (%s)", type(exc).__name__)
            return None


def _paise(value: Any) -> Optional[int]:
    """Gemini's rupees -> integer paise with Decimal (never float arithmetic); None if not a sane positive amount."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        d = Decimal(str(value))
    except InvalidOperation:
        return None
    if not d.is_finite() or d <= 0 or d > MAX_AMOUNT_RUPEES or d != d.quantize(Decimal("0.01")):
        return None
    return int(d * 100)


def _directory_name(name: Optional[str], known: List[dict]) -> Optional[str]:
    """Snap a spoken name to the merchant's directory spelling when it clearly matches; otherwise keep it as spoken (the dialogue then
    reports 'not found' or asks which one: a customer is never invented or silently substituted)."""
    if not name or not name.strip():
        return None
    name = " ".join(name.split())[:40]
    best, best_r = None, 0.0
    for c in known:
        r = SequenceMatcher(None, name.lower(), c["name"].lower()).ratio()
        if r > best_r:
            best, best_r = c["name"], r
    return best if best and best_r >= 0.86 else name


class Brain:
    def __init__(self, client: Optional[GeminiClient] = None):
        self.client = client or GeminiClient()
        self.calls = 0

    # ------------------------------------------------------------------ when is the model worth a call?
    @staticmethod
    def needed(ir, pending: Optional[dict], ops_pending: bool, text: str = "") -> bool:
        if pending and len((text or "").split()) <= 3 and ir.intent in ("UNKNOWN", "CLARIFY_CUSTOMER", "CORRECTION"):
            # a short answer to the question just asked ("udhaar", "payment", "Auto wale", "nahi 430") is handled deterministically
            if classify_direction_answer(text) or (ir.customer_candidates and ir.amount_paise is None) or ir.intent == "CORRECTION":
                return False
        # The dialogue already asks about a missing direction, a similar-name customer or a shorthand amount: no model needed for those.
        real_doubt = set(ir.ambiguities) - {"DIRECTION_UNCLEAR", "AMBIGUOUS_CUSTOMER", "CUSTOMER_FUZZY_MATCH", "AMOUNT_SHORTHAND",
                                              "AMOUNT_UNUSUALLY_LARGE", "AMOUNT_ROUNDED"}
        if ir.intent == "UNKNOWN" and not (ir.customer_candidates and ir.amount_paise is not None and ir.ambiguities == ["DIRECTION_UNCLEAR"]):
            return True
        if real_doubt:
            return True
        if ir.amount_paise is None and not ir.amount_candidates_paise and re.search(r"\b(rupaye|rupees?|rs|inr)\b|₹", (text or "").lower()):
            return True                                           # money was mentioned but no amount could be read: never guess it
        if not pending and ir.intent in ("CORRECTION", "CLARIFY_CUSTOMER"):
            return True                                           # a reply to a question nobody asked
        write = ir.intent in ("ADD_CREDIT", "RECORD_PAYMENT")
        if write and not (ir.customer_candidates or ir.customer_name):
            return True
        if pending and ir.intent not in ("CONFIRM", "CANCEL", "CORRECTION", "CLARIFY_CUSTOMER"):
            return True                                           # something is pending and this is not a plain yes/no/fix: switch?
        if pending and ir.intent == "CORRECTION" and ir.customer_name and pending.get("customer") \
                and ir.customer_name.lower() != pending["customer"].lower():
            return True
        return False

    def rewrite(self, *, text: str, spoken: Optional[str] = None, ir, known: List[dict], language: Optional[str], today: str, pending: Optional[dict],
                last_customer: Optional[str], ops_pending: bool) -> Optional[Dict[str, Any]]:
        """-> {"text": canonical sentence, "new_command": bool} or None (use the deterministic result as it is)."""
        if not self.client.available() or not self.needed(ir, pending, ops_pending, text):
            return None
        names = [c["name"] for c in known[:MAX_NAMES]]
        ctx = {"language": language, "today": today, "DIRECTORY": names, "PENDING": pending, "last_customer": last_customer,
               "ops_pending": ops_pending}
        self.calls += 1
        raw = self.client.interpret(spoken or text, ctx)          # the ORIGINAL transcript (native script) is what the model reads
        return self._validate(raw, ir, known, pending) if raw else None

    # ------------------------------------------------------------------ validate, then canonicalise
    def _validate(self, raw: dict, ir, known: List[dict], pending: Optional[dict]) -> Optional[Dict[str, Any]]:
        out = self._validate_inner(raw, ir, known, pending)
        if out and raw.get("mentions_past_date") and not ir.date_expression and out["text"] not in ("haan", "rehne do"):
            out["text"] += " yesterday"                            # a historical entry is never saved as today: the dialogue refuses it
        return out

    def _validate_inner(self, raw: dict, ir, known: List[dict], pending: Optional[dict]) -> Optional[Dict[str, Any]]:
        act = raw.get("act")
        if act not in ACTS or act == "UNKNOWN":
            return None
        new_cmd = bool(raw.get("is_new_command"))
        cust = _directory_name(raw.get("customer") if isinstance(raw.get("customer"), str) else None, known)
        amount = _paise(raw.get("amount_rupees"))
        if amount is not None and ir.amount_paise is not None and amount != ir.amount_paise:
            amount = None                                          # the parser and the model disagree: ask, never guess
        if amount is None and ir.amount_paise is not None and not ir.amount_candidates_paise:
            amount = ir.amount_paise
        direction = raw.get("direction") if raw.get("direction") in ("CREDIT", "PAYMENT") else None
        if direction and ir.transaction_type and direction != ir.transaction_type:
            direction = None
        rupees = None if amount is None else (f"{amount // 100}" if amount % 100 == 0 else f"{amount // 100}.{amount % 100:02d}")
        word = {"CREDIT": "udhaar", "PAYMENT": "payment"}.get(direction or "")
        if act == "CONFIRM":
            return {"text": "haan", "new_command": False}
        if act == "CANCEL":
            return {"text": "rehne do", "new_command": False}
        if act == "ADD_CREDIT" and cust:
            return {"text": f"{cust} ka {rupees or ''} udhaar likho".replace("  ", " "), "new_command": new_cmd}
        if act == "RECORD_PAYMENT" and cust:
            return {"text": f"{cust} ne {rupees or ''} rupaye diye".replace("  ", " "), "new_command": new_cmd}
        if act in ("ADD_CREDIT", "RECORD_PAYMENT"):                   # no customer heard: keep what was said, the dialogue asks who
            kw = "udhaar" if act == "ADD_CREDIT" else "payment"
            return {"text": f"{rupees or ''} {kw}".strip(), "new_command": new_cmd} if rupees else None
        if act == "BALANCE" and cust:
            return {"text": f"{cust} ka balance kitna hai", "new_command": True}
        if act == "HISTORY" and cust:
            return {"text": f"{cust} ki entry dikhao", "new_command": True}
        if act == "DAILY_SUMMARY":
            return {"text": "aaj ka total batao", "new_command": True}
        if act == "REMOVE_ENTRY":
            tail = f" {rupees} wala" if rupees else " last"
            return {"text": f"{cust or ''} ka{tail} entry hata do".strip(), "new_command": True}
        if act == "CREATE_CUSTOMER":
            nm = raw.get("new_customer_name") if isinstance(raw.get("new_customer_name"), str) else raw.get("customer")
            nm = " ".join((nm or "").split())[:40]
            if nm and re.fullmatch(r"[^\d<>|{}\[\]\"\\]{2,40}", nm):
                return {"text": f"naya customer {nm} banao", "new_command": True}
            return {"text": "naya customer banao", "new_command": True}
        if act in ("CORRECTION", "ANSWER"):
            parts = []
            if cust:
                parts.append(f"{cust} ka")
            if rupees:
                parts.append(rupees)
            if word:
                parts.append(word)
            if not parts:
                return None
            awaiting_clar = bool(pending and pending.get("awaiting") == "clarification")
            return {"text": (" ".join(parts) if awaiting_clar and len(parts) == 1 else "nahi " + " ".join(parts)), "new_command": False}
        return None


def pending_summary(manager, session_id: str) -> Optional[dict]:
    """A small, content-light description of what the assistant is waiting for (no ids, no secrets)."""
    try:
        p = manager._sessions[session_id].pending                 # read-only peek at the dialogue state
    except Exception:
        return None
    if p is None:
        return None
    amt = getattr(p, "amount_paise", None)
    return {"awaiting": "confirmation" if p.state == "AWAITING_CONFIRMATION" else "clarification", "customer": p.customer_name,
            "amount_rupees": None if amt is None else amt / 100, "direction": getattr(p, "transaction_type", None),
            "needs": list(getattr(p, "needs", []) or [])}


def already_seen(manager, session_id: str, msg_id: Optional[str]) -> bool:
    """A retried upload of a message the dialogue already answered: it must be REPLAYED untouched (no model call, no switch, no cancel)."""
    try:
        return bool(msg_id) and msg_id in manager._sessions[session_id].seen
    except Exception:
        return False
