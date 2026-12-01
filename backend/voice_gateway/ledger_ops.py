"""Explicit ledger operations the proposal flow does not cover: REMOVE an existing entry and ADD a new customer.

Both are WRITES, so both follow the same rule as a transaction: the merchant hears exactly what will happen and nothing is changed
until they say yes. They run only for the authenticated merchant (the caller passes that merchant's own ledger client), never touch
anything else, and report success only after the backend confirmed it.

  * Removing an entry is a REVERSAL (POST /transactions/{id}/reverse): the original is kept with status REVERSED, a compensating
    entry is appended and linked: an audit trail, never a deletion. The backend allows one reversal per entry.
  * A correction ("nahi 430") is never a removal: only an explicit remove/delete/hata word starts this flow, and the entry it will
    reverse is read back (customer, amount, type, date) before anything happens.
  * A pending operation lives 120 s, is bound to the merchant, and any unrelated sentence simply drops it.
"""
import re
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any, Dict, List, Optional

from dialogue import i18n
from dialogue.prompts import format_rupees
from intent import extract_intent
from intent import lexicon as L
from intent.extractor import tokenize
from ledger_api.errors import LedgerAPIError, LedgerConflict, LedgerUnauthorized

TTL = 120.0
REMOVE_WORDS = {"hata", "hatao", "hatado", "hatana", "hatayiye", "delete", "remove", "mita", "mitao", "mitado", "mitana", "void", "undo", "reverse"}
ENTRY_WORDS = {"entry", "entries", "transaction", "lenden", "record"}
YES = {"haan", "han", "ha", "haa", "hanji", "haanji", "yes", "yeah", "yep", "ok", "okay", "theek", "thik", "sahi", "bilkul", "pakka", "confirm", "हाँ", "हां", "जी"}
NO = {"nahi", "nahin", "nai", "no", "cancel", "mat", "rehne", "rahne", "ruko", "stop", "galat", "nope"}
CUSTOMER_WORDS = {"customer", "grahak", "grahakh"}
CREATE_WORDS = {"banao", "bana", "banado", "jodo", "jod", "add", "create", "naya", "nayi", "new"}
_STOP_NAME = (set(L.FILLERS) | set(L.PARTICLES) | CUSTOMER_WORDS | CREATE_WORDS | {"naam", "name", "named", "ka", "ke", "ki", "ek", "a", "the"})


@dataclass
class OpsResult:
    text: str
    kind: str                                   # REMOVE_CONFIRM | REMOVED | CUSTOMER_CONFIRM | CUSTOMER_CREATED | OPS_INFO | OPS_CANCELLED | OPS_ERROR
    awaiting: Optional[str] = None              # "confirmation" | "clarification" | None
    pending: Optional[Dict[str, Any]] = None    # customer_name, amount_paise, transaction_type, intent
    duplicate: bool = False


@dataclass
class _Pending:
    kind: str                                   # remove_who | remove_confirm | create_name | create_confirm
    fp: str
    expires: float
    customer_id: Optional[int] = None
    customer_name: Optional[str] = None
    txn_id: Optional[int] = None
    amount_paise: Optional[int] = None
    ttype: Optional[str] = None
    date: Optional[str] = None
    amount_hint: Optional[int] = None
    type_hint: Optional[str] = None
    new_name: Optional[str] = None


class Ops:
    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._pending: "OrderedDict[str, _Pending]" = OrderedDict()
        self._seen: "OrderedDict[tuple, OpsResult]" = OrderedDict()

    @staticmethod
    def explicit_operation(text: str) -> bool:
        """An unmistakable remove-an-entry / add-a-customer sentence. Starting one while a transaction is pending SWITCHES to it."""
        _, toks = tokenize(text or "")
        w = set(toks)
        if w & YES and w <= (YES | L.CONFIRM_TOKENS):
            return False
        return bool(w & REMOVE_WORDS) or bool(w & CUSTOMER_WORDS and w & CREATE_WORDS and not w & L.QUESTION_WORDS)

    def active(self, session_id: str, fp: str) -> bool:
        p = self._pending.get(session_id)
        return bool(p and p.fp == fp and p.expires > self._clock())

    # ------------------------------------------------------------------ entry point
    def handle(self, *, session_id: str, msg_id: Optional[str], text: str, known: Optional[List[dict]], ops, fp: str,
               dialogue_busy: bool) -> Optional[OpsResult]:
        """-> an OpsResult when this sentence belongs to a remove/add-customer flow, else None (the normal dialogue handles it).
        `ops` is (client, adapter) of the authenticated merchant, or None."""
        if ops is None:
            return None
        key = (session_id, msg_id)
        if msg_id and key in self._seen:                       # the same upload retried: the same answer, nothing done twice
            r = self._seen[key]
            return OpsResult(r.text, r.kind, r.awaiting, r.pending, duplicate=True)
        result = self._handle(session_id, text, known or [], ops, fp, dialogue_busy)
        if result is not None and msg_id:
            self._seen[key] = result
            while len(self._seen) > 2000:
                self._seen.popitem(last=False)
        return result

    # ------------------------------------------------------------------ routing
    def _handle(self, sid, text, known, ops, fp, busy) -> Optional[OpsResult]:
        _, toks = tokenize(text or "")
        words = set(toks)
        p = self._pending.get(sid)
        if p is not None and (p.fp != fp or p.expires <= self._clock()):
            self._pending.pop(sid, None)
            p = None
        if p is not None:
            return self._continue(sid, p, text, toks, words, known, ops, busy)
        if busy:                                               # the dialogue has its own pending question: not ours
            return None
        if words & REMOVE_WORDS or ("cancel" in words and words & ENTRY_WORDS and not words & YES):
            return self._start_remove(sid, text, known, ops, fp)
        if words & CUSTOMER_WORDS and words & CREATE_WORDS and not (words & L.QUESTION_WORDS):
            return self._start_create(sid, text, known, ops, fp)
        return None

    def _continue(self, sid, p: _Pending, text, toks, words, known, ops, busy=False) -> Optional[OpsResult]:
        if p.kind in ("remove_confirm", "create_confirm"):
            if words and words <= (YES | L.CONFIRM_TOKENS) and words & YES:
                return self._execute(sid, p, ops)
            self._pending.pop(sid, None)
            if words & NO or any(ph in " " + " ".join(toks) + " " for ph in L.CANCEL_PHRASES):
                return OpsResult(i18n.t("OPS_KEPT") if p.kind == "remove_confirm" else i18n.t("CANCELLED"), "OPS_CANCELLED")
            return self._handle(sid, text, known, ops, p.fp, busy)   # an unrelated sentence drops it; it may itself be a new operation
        if p.kind == "remove_who":
            self._pending.pop(sid, None)
            if words & NO:
                return OpsResult(i18n.t("CANCELLED"), "OPS_CANCELLED")
            r = extract_intent(text, known_customers=known)
            if not (r.customer_candidates or r.customer_name):
                return None
            return self._remove_for(sid, r, ops, p.fp, p.amount_hint, p.type_hint)
        if p.kind == "create_name":
            self._pending.pop(sid, None)
            name = self._name_from(text, toks)
            return self._confirm_create(sid, name, known, p.fp) if name else None
        return None

    # ------------------------------------------------------------------ remove
    def _start_remove(self, sid, text, known, ops, fp) -> OpsResult:
        r = extract_intent(text, known_customers=known)
        return self._remove_for(sid, r, ops, fp, r.amount_paise, r.transaction_type)

    def _remove_for(self, sid, r, ops, fp, amount, ttype) -> OpsResult:
        cands = r.customer_candidates or []
        if len(cands) > 1:                                      # similar names: never pick one
            names = f" {i18n.t('JOIN_OR')} ".join(c["name"] + (f" ({c['aliases'][0]})" if c.get("aliases") else "") for c in cands)
            self._pending[sid] = _Pending("remove_who", fp, self._clock() + TTL, amount_hint=amount, type_hint=ttype)
            return OpsResult(names + "?", "OPS_INFO", "clarification")
        if not cands:
            if r.customer_name:
                return OpsResult(i18n.t("NOT_FOUND_READ", spoken=r.customer_name), "OPS_INFO")
            self._pending[sid] = _Pending("remove_who", fp, self._clock() + TTL, amount_hint=amount, type_hint=ttype)
            return OpsResult(i18n.t("OPS_ASK_WHOSE"), "OPS_INFO", "clarification")
        c = cands[0]
        client, _ = ops
        try:
            txs = client.get_transactions(int(c["customer_id"]), 100)
        except LedgerUnauthorized:
            return OpsResult(i18n.t("AUTH_READ"), "OPS_ERROR")
        except (LedgerAPIError, ValueError, TypeError):
            return OpsResult(i18n.t("SERVER_NO_ANSWER"), "OPS_ERROR")
        live = [t for t in txs if t.status == "COMMITTED" and t.reversed_transaction_id is None]
        if ttype in ("CREDIT", "PAYMENT"):
            live = [t for t in live if t.type == ttype]
        if isinstance(amount, int):
            live = [t for t in live if t.amount_paise == amount]
        live.sort(key=lambda t: (t.transaction_date or "", t.transaction_id), reverse=True)
        if not live:
            return OpsResult(i18n.t("OPS_NO_ENTRY", who=c["name"]), "OPS_INFO")
        t = live[0]                                             # the newest match; it is read back in full before anything happens
        self._pending[sid] = _Pending("remove_confirm", fp, self._clock() + TTL, customer_id=int(c["customer_id"]), customer_name=c["name"],
                                      txn_id=t.transaction_id, amount_paise=t.amount_paise, ttype=t.type, date=t.transaction_date)
        entry = i18n.t("HIST_CREDIT" if t.type == "CREDIT" else "HIST_PAYMENT", amt=format_rupees(t.amount_paise))
        return OpsResult(i18n.t("OPS_REMOVE_CONFIRM", who=c["name"], entry=entry, date=self._date(t.transaction_date)), "REMOVE_CONFIRM",
                         "confirmation", {"customer_name": c["name"], "amount_paise": t.amount_paise, "transaction_type": t.type,
                                          "intent": "REMOVE_ENTRY"})

    @staticmethod
    def _date(raw: Optional[str]) -> str:
        m = re.match(r"(\d{4})-(\d{2})-(\d{2})", raw or "")
        return f"{int(m.group(3))} {i18n.month_name(int(m.group(2)))}" if m else (raw or "")

    # ------------------------------------------------------------------ create customer
    def _name_from(self, text, toks_unused) -> Optional[str]:
        pats = [r"(?:naya|nayi|new)\s+customer\s+(?:named\s+)?([A-Za-z][A-Za-z.'\- ]{1,30}?)(?:\s+(?:banao|bana|jodo|jod|add|create)\b|$)",
                r"customer\s+([A-Za-z][A-Za-z.'\-]+(?: [A-Za-z.'\-]+)?)\s+(?:banao|bana|jodo|jod|add|create)\b",
                r"([A-Za-z][A-Za-z.'\-]+(?: [A-Za-z.'\-]+)?)\s+naam\s+(?:ka|ke|ki)\s+customer",
                r"(?:add|create|banao|jodo)\s+(?:customer\s+)?([A-Za-z][A-Za-z.'\-]+(?: [A-Za-z.'\-]+)?)"]
        text = text.strip().rstrip(".?!।,;: ")                  # the recogniser ends sentences with a full stop: never part of a name
        for pat in pats:
            m = re.search(pat, text, re.I)
            if m:
                parts = [w for w in m.group(1).split() if w.lower() not in _STOP_NAME]
                if parts:
                    return " ".join(w.strip(".'-").capitalize() for w in parts[:2] if w.strip(".'-"))
        caps = [w for w in re.findall(r"[A-Za-z][A-Za-z'\-]+", text) if w.lower() not in _STOP_NAME and w[:1].isupper()]
        return " ".join(c.strip(".'-") for c in caps[:2]) if caps else None

    def _start_create(self, sid, text, known, ops, fp) -> OpsResult:
        name = self._name_from(text, None)
        if not name:
            self._pending[sid] = _Pending("create_name", fp, self._clock() + TTL)
            return OpsResult(i18n.t("OPS_CREATE_ASK"), "OPS_INFO", "clarification")
        return self._confirm_create(sid, name, known, fp)

    def _confirm_create(self, sid, name, known, fp) -> OpsResult:
        for c in known:
            n = c["name"].lower()
            if n == name.lower() or SequenceMatcher(None, n, name.lower()).ratio() >= 0.88:
                return OpsResult(i18n.t("OPS_EXISTS", name=c["name"]), "OPS_INFO")      # never a near-duplicate
        self._pending[sid] = _Pending("create_confirm", fp, self._clock() + TTL, new_name=name)
        return OpsResult(i18n.t("OPS_CREATE_CONFIRM", name=name), "CUSTOMER_CONFIRM", "confirmation",
                         {"customer_name": name, "amount_paise": None, "transaction_type": None, "intent": "CREATE_CUSTOMER"})

    # ------------------------------------------------------------------ execute (only after an explicit yes)
    def _execute(self, sid, p: _Pending, ops) -> OpsResult:
        self._pending.pop(sid, None)                            # one yes = one attempt; never replayed
        client, adapter = ops
        try:
            if p.kind == "remove_confirm":
                client.reverse_transaction(p.txn_id, reason="removed by voice", idempotency_key=f"voice-remove-{p.txn_id}")
                bal = client.get_balance(p.customer_id).balance_paise
                entry = i18n.t("HIST_CREDIT" if p.ttype == "CREDIT" else "HIST_PAYMENT", amt=format_rupees(p.amount_paise))
                text = i18n.t("OPS_REMOVED", who=p.customer_name, entry=entry)
                text += (i18n.t("BAL_AFTER_POS", bal=format_rupees(bal)) if bal > 0 else
                         i18n.t("BAL_AFTER_ZERO") if bal == 0 else i18n.t("BAL_AFTER_NEG", bal=format_rupees(-bal)))
                return OpsResult(text, "REMOVED")
            created = client.create_customer(p.new_name)
            adapter.invalidate_customers()
            return OpsResult(i18n.t("OPS_CREATED", name=created.name), "CUSTOMER_CREATED")
        except LedgerConflict:
            return OpsResult(i18n.t("OPS_ALREADY_REMOVED"), "OPS_ERROR")
        except LedgerUnauthorized:
            return OpsResult(i18n.t("AUTH_FAILED_CONFIRM"), "OPS_ERROR")
        except (LedgerAPIError, ValueError, TypeError):
            return OpsResult(i18n.t("OPS_REMOVE_FAIL" if p.kind == "remove_confirm" else "OPS_CREATE_FAIL"), "OPS_ERROR")
