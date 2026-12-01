"""FastAPI voice gateway.

    Android audio --POST /v1/voice/turn--> Gnani STT --transcript--> DialogueManager --> LedgerAdapter --> ledger backend

This module only glues the pieces together. Dialogue logic, confirmation safeguards and ledger calls all live in
the existing `dialogue` and `ledger_api` packages and are used unchanged. The gateway never writes to a ledger,
never confirms anything itself, and never logs transcripts, names, amounts or proposal ids.

Run (from backend/):  uvicorn voice_gateway.app:app --host 0.0.0.0 --port 8100     Swagger UI: /docs
"""
import base64
import contextlib
import io
import logging
import os
import re
import time
import wave
from dataclasses import dataclass, replace
from datetime import date, datetime
from zoneinfo import ZoneInfo
from pathlib import Path
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv
from collections import OrderedDict

from fastapi import Depends, FastAPI, File, Form, Header, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from dialogue import DialogueManager
from dialogue import models as M
from ledger_api import LedgerAPIClient, LedgerAPIConfig
from ledger_api.adapter import LedgerAdapter
from ledger_api.config import valid_token
from ledger_api.merchant import MerchantLedgerRouter, mode_from_env
from voice_auth.api import get_voice_auth, router as voice_auth_router
from voice_auth.service import VoiceAuthService
from voice_gateway import gnani_stt as G
from voice_gateway import gnani_tts as T
from voice_gateway.ledger_ops import Ops
from voice_gateway.gemini import Brain, already_seen, pending_summary
from intent import extract_intent
from intent import indic
from dialogue import i18n

load_dotenv(Path(__file__).resolve().parent.parent / ".env")      # GNANI_API_KEY etc.; the file is never printed
log = logging.getLogger("vaada.gateway")

# Recognition profile per selected language: (language hints, Gnani output format). The selected language is a HINT, not a lock:
# English is always allowed alongside it, so code-mixed speech works. Hindi/English use "transliterate" (everything in Latin
# letters: customer names match the ledger directly, number words are handled by the extractor); Telugu/Tamil/Kannada use
# "transcribe" (native script with digits written by the model's own inverse text normalisation; English words stay readable).
STT_PROFILES = {
    "en-IN": ("en-IN,hi-IN", "transliterate"),
    "hi-IN": ("hi-IN,en-IN", "transliterate"),
    "te-IN": ("te-IN,en-IN", "transcribe"),
    "ta-IN": ("ta-IN,en-IN", "transcribe"),
    "kn-IN": ("kn-IN,en-IN", "transcribe"),
}
IST = ZoneInfo("Asia/Kolkata")                       # the merchant's calendar day, whatever timezone the server runs in
BRAIN = Brain()                                     # Gemini Flash interpreter (only called when the parser is unsure; off without a key)
OPS = Ops()                                          # remove-an-entry / add-a-customer flows (explicit, confirmed, audited)
_UNFETCHED = object()
SESSION_RE = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")
MSG_ID_RE = re.compile(r"^[A-Za-z0-9_\-:.]{1,100}$")
MAX_AUDIO_BYTES = int(os.environ.get("VAADA_MAX_AUDIO_BYTES") or 5_000_000)
MAX_AUDIO_SECONDS = 30.0                                         # Gnani REST limit
UNCLEAR_REPLY = "Awaaz samajh nahi aayi, dobara bolein."
SPOKEN = {                                                        # short Hindi-English lines Android can show/speak
    "BAD_REQUEST": "Request theek nahi thi, dobara try karein.",
    "BAD_AUDIO": "Audio theek se nahi mili, dobara bolein.",
    "STT_TIMEOUT": "Awaaz samajhne mein der lag rahi hai, dobara bolein.",
    "STT_UNAVAILABLE": "Awaaz samajhne ki service abhi available nahi hai.",
    "STT_RATE_LIMITED": "Thodi der ruk kar dobara bolein.",
    "STT_AUTH": "Awaaz service ki setting mein dikkat hai.",
    "STT_NOT_CONFIGURED": "Awaaz service set nahi hai.",
    "STT_BAD_RESPONSE": "Awaaz samajh nahi aayi, dobara bolein.",
    "INTERNAL": "Kuch gadbad ho gayi. Dobara try karein.",
    "AUTH_REQUIRED": "Pehle awaaz se verify karein.",       # only when VAADA_VOICE_AUTH_MODE=enforce
    "MERCHANT_AUTH_REQUIRED": "Dukaan ka login chahiye. Pehle login karein.",   # only when VAADA_LEDGER_AUTH_MODE=passthrough
}
ERROR_KEYS = {"BAD_REQUEST": "ERR_BAD_REQUEST", "BAD_AUDIO": "ERR_BAD_AUDIO", "AUDIO_TOO_LARGE": "ERR_BAD_AUDIO",
              "STT_TIMEOUT": "ERR_STT_TIMEOUT", "STT_UNAVAILABLE": "ERR_STT_UNAVAILABLE", "STT_RATE_LIMITED": "ERR_STT_RATE_LIMITED",
              "STT_AUTH": "ERR_STT_AUTH", "STT_NOT_CONFIGURED": "ERR_STT_NOT_CONFIGURED", "STT_BAD_RESPONSE": "ERR_STT_BAD_RESPONSE",
              "INTERNAL": "ERR_INTERNAL", "UNCLEAR": "UNCLEAR", "AUTH_REQUIRED": "ERR_AUTH_REQUIRED", "MERCHANT_AUTH_REQUIRED": "ERR_MERCHANT_AUTH_REQUIRED"}


def spoken_error(code: str, language: Optional[str], legacy: str) -> str:
    """The gateway's own short messages come from the central catalog in the merchant's language; with no language requested
    the legacy Hindi-English line is kept (older clients and tests)."""
    lang = i18n.resolve(language)
    if lang is None:
        return legacy
    token = i18n.language.set(lang)
    try:
        return i18n.t(ERROR_KEYS.get(code, "ERR_INTERNAL"))
    finally:
        i18n.language.reset(token)


HTTP_STATUS = {"MERCHANT_AUTH_REQUIRED": 401, "AUTH_REQUIRED": 401, "BAD_REQUEST": 422, "BAD_AUDIO": 400, "AUDIO_TOO_LARGE": 413, "STT_TIMEOUT": 504,
               "STT_UNAVAILABLE": 503, "STT_RATE_LIMITED": 429, "STT_AUTH": 502, "STT_NOT_CONFIGURED": 503,
               "STT_BAD_RESPONSE": 502, "INTERNAL": 500}


# ====================================================================== response models (shown in Swagger)
class Transcript(BaseModel):
    text: str = Field(description="What Gnani STT heard. Show it to the user; it is the only thing the dialogue acted on.")
    language_code: Optional[str] = Field(None, description="Language detected by the provider, when it says.")


class Reply(BaseModel):
    text: str = Field(description="The answer to this turn (always non-empty).")
    speak: List[str] = Field(description="Sentences to show/speak IN ORDER: [notice, text, followup]. Empty for a "
                                         "duplicate replay (nothing must be spoken twice).")
    kind: str = Field(description="Dialogue kind, e.g. CONFIRMATION_PROMPT, CONFIRMED, CLARIFICATION_PROMPT, "
                                  "CANCELLED, QUERY_PASSTHROUGH, BACKEND_ERROR, REMINDER, DUPLICATE_REPLAY.")


class AudioOut(BaseModel):
    status: str = Field(description="'generated' (audio is in `data`), 'unavailable' (TTS was attempted and failed: use the "
                                    "text) or 'skipped' (TTS was intentionally not run). The text reply is ALWAYS present.")
    reason: Optional[str] = Field(None, description="Why it was skipped/unavailable, e.g. nothing_to_speak, tts_disabled, "
                                                    "not_requested, text_too_long, tts_timeout, tts_auth, tts_rate_limited, "
                                                    "tts_unavailable, tts_invalid_audio, tts_not_configured, tts_busy.")
    mime_type: Optional[str] = Field(None, description="'audio/wav' (a complete WAV file with header, PCM 16-bit).")
    encoding: Optional[str] = Field(None, description="'base64' (standard alphabet, no line breaks).")
    data: Optional[str] = Field(None, description="The WAV file, base64-encoded. Present only when status is 'generated'.")
    sample_rate: Optional[int] = Field(None, description="Read from the WAV header actually received (Hz).")
    channels: Optional[int] = None
    duration_ms: Optional[int] = None


class PendingInfo(BaseModel):
    action_id: str
    intent: Optional[str] = Field(None, description="ADD_CREDIT, RECORD_PAYMENT or SET_COMMITMENT once known. null while the request is still "
                                                    "waiting for a slot (customer or credit/payment direction): it honestly has no intent yet.")
    customer_name: Optional[str] = None
    amount_paise: Optional[int] = None
    transaction_type: Optional[str] = Field(None, description="CREDIT or PAYMENT")
    needs: List[str] = Field(default_factory=list, description="Open clarification slots: CUSTOMER, AMOUNT, DIRECTION")


class Dialogue(BaseModel):
    state: str = Field(description="IDLE, AWAITING_CLARIFICATION or AWAITING_CONFIRMATION (after the whole turn)")
    awaiting: Optional[str] = Field(None, description="'confirmation' (user must say haan/nahi), 'clarification', or null")
    pending: Optional[PendingInfo] = None


class LedgerOutcome(BaseModel):
    committed: bool = Field(description="True ONLY when the ledger backend confirmed the entry was saved this turn.")
    transaction_id: Optional[Any] = None
    type: Optional[str] = None
    amount_paise: Optional[int] = None
    balance_paise: Optional[int] = Field(None, description="The backend's own balance; never computed here.")
    replayed: bool = False


class VoiceTurnResponse(BaseModel):
    status: str = Field(description="'ok' (dialogue produced a reply) or 'unclear' (nothing usable was heard; "
                                    "the dialogue was NOT called and nothing changed).")
    session_id: str
    transcript: Transcript
    reply: Reply
    dialogue: Optional[Dialogue] = None
    ledger: Optional[LedgerOutcome] = None
    notice: Optional[str] = None
    duplicate: bool = False
    response_language: Optional[str] = Field(None, description="Language of reply.text / reply.speak / audio (en-IN, hi-IN, te-IN, ta-IN or kn-IN).")
    localization_error: bool = Field(False, description="True if any sentence of this reply had no translation (a safe localized fallback was used instead).")
    audio: AudioOut = Field(default_factory=lambda: AudioOut(status="skipped", reason="tts_disabled"),
                            description="Spoken version of reply.speak (Gnani Timbre). Optional audio layer: see AudioOut.")


class ErrorBody(BaseModel):
    code: str
    message: str
    recoverable: bool = True


class ErrorResponse(BaseModel):
    status: str = "error"
    error: ErrorBody
    reply: Reply


class GatewayError(Exception):
    def __init__(self, code: str, message: str, recoverable: bool = True, language: Optional[str] = None):
        self.code, self.message, self.recoverable, self.language = code, message, recoverable, language


# ====================================================================== services (overridable in tests)
@dataclass
class Services:
    stt: G.GnaniSTT
    manager: DialogueManager
    adapter: LedgerAdapter
    tts: Optional[T.GnaniTTS] = None          # optional audio layer; None = no TTS
    router: Optional[MerchantLedgerRouter] = None     # merchant-scoped ledger access; None = legacy single adapter


_services: Optional[Services] = None


def build_services() -> Services:
    """VAADA_LEDGER_AUTH_MODE: none (default, legacy) | static | passthrough. See ledger_api/merchant.py.
    An invalid mode or a static mode without a token raises here: authentication must never silently degrade."""
    cfg = LedgerAPIConfig.from_env()
    mode = mode_from_env()
    if mode == "none":
        adapter = LedgerAdapter(LedgerAPIClient(cfg))
        manager = DialogueManager(120, ledger=adapter, query_resolver=adapter.answer_query)
        return Services(stt=G.GnaniSTT(), manager=manager, adapter=adapter, tts=T.GnaniTTS())
    router = MerchantLedgerRouter(cfg, mode)
    manager = DialogueManager(120, ledger=router, query_resolver=router.answer_query)
    # `adapter` is unused in router mode (every call goes through the router); it carries no token.
    unused = LedgerAdapter(LedgerAPIClient(replace(cfg, api_token=None)))
    return Services(stt=G.GnaniSTT(), manager=manager, adapter=unused, tts=T.GnaniTTS(), router=router)


def get_services() -> Services:
    global _services
    if _services is None:
        _services = build_services()
    return _services


app = FastAPI(
    title="Vaada Kaatha voice gateway",
    version="0.1.0",
    description=(
        "One endpoint for the Android app: `POST /v1/voice/turn` takes a recorded utterance, transcribes it with "
        "Gnani Prisma STT, runs it through the dialogue manager (which proposes / confirms / cancels through the ledger "
        "backend) and returns what to show and say. The backend is authoritative for every saved entry. "
        "No authentication: for trusted-LAN demo use only."),
)


app.include_router(voice_auth_router)                  # additive: /v1/auth/* and /v1/admin/voiceprints/*
_session_account: "OrderedDict[str, str]" = OrderedDict()      # gateway session -> account it was last authenticated as
_disclosed: "OrderedDict[str, bool]" = OrderedDict()           # sessions that already heard the AI disclosure
_session_merchant: "OrderedDict[str, str]" = OrderedDict()     # gateway session -> fingerprint of the merchant token it used


def _bearer(header: Optional[str]) -> Optional[str]:
    """The token of an `Authorization: Bearer <token>` header, or None if absent or malformed (never echoed)."""
    parts = (header or "").strip().split(" ")
    if len(parts) == 2 and parts[0].lower() == "bearer" and valid_token(parts[1]):
        return parts[1]
    return None


def _bind_session_to_merchant(services: "Services", session_id: str, merchant_fp: Optional[str]) -> None:
    """One gateway session belongs to one merchant: if a different merchant's token shows up on the same session, the
    dialogue state (including a pending confirmation) is discarded, so it can never be confirmed under another merchant."""
    if merchant_fp is None:
        return
    previous = _session_merchant.get(session_id)
    if previous is not None and previous != merchant_fp:
        services.manager.end_session(session_id)
    _session_merchant[session_id] = merchant_fp
    _session_merchant.move_to_end(session_id)
    while len(_session_merchant) > 10_000:
        _session_merchant.popitem(last=False)


@app.exception_handler(GatewayError)
def _gateway_error(_request, exc: GatewayError):
    return _error(exc.code, exc.message, exc.recoverable, exc.language)


@app.exception_handler(Exception)
async def _unexpected_error(request, exc: Exception):
    """Last line of defence: anything unforeseen becomes the structured error envelope (never a bare 500 body), in the merchant's
    language when the form carried one. Only the exception TYPE is logged: messages may contain customer data."""
    log.error("unhandled gateway error (%s)", type(exc).__name__)
    language = None
    try:
        language = (await request.form()).get("language")
    except Exception:
        pass
    return _error("INTERNAL", "internal error", True, language)


@app.exception_handler(RequestValidationError)
def _validation_error(_request, exc: RequestValidationError):
    fields = sorted({str(e.get("loc", ["?"])[-1]) for e in exc.errors()})
    return _error("BAD_REQUEST", "missing or invalid field(s): " + ", ".join(fields))


def _error(code: str, message: str, recoverable: bool = True, language: Optional[str] = None) -> JSONResponse:
    spoken = SPOKEN.get(code, SPOKEN["INTERNAL"] if code not in ("AUDIO_TOO_LARGE",) else SPOKEN["BAD_AUDIO"])
    spoken = spoken_error(code, language, spoken)
    body = ErrorResponse(error=ErrorBody(code=code, message=message, recoverable=recoverable),
                         reply=Reply(text=spoken, speak=[spoken], kind="ERROR"))
    return JSONResponse(status_code=HTTP_STATUS.get(code, 500), content=body.model_dump())


# ====================================================================== helpers
def _audio_name(upload: UploadFile) -> str:
    """Gnani detects the format from the file-name extension, so make sure it has a supported one."""
    ext = (upload.filename or "").rsplit(".", 1)[-1].lower() if "." in (upload.filename or "") else ""
    if ext not in G.AUDIO_EXTENSIONS:
        ext = G.CONTENT_TYPE_EXT.get((upload.content_type or "").split(";")[0].strip().lower(), "")
    if ext not in G.AUDIO_EXTENSIONS:
        raise GatewayError("BAD_AUDIO", "unsupported audio type; send wav, mp3, ogg, flac, aac or m4a")
    return f"audio.{ext}"


def _check_wav(data: bytes) -> None:
    if data[:4] == b"RIFF":
        try:
            with wave.open(io.BytesIO(data)) as w:
                seconds = w.getnframes() / float(w.getframerate() or 1)
        except (wave.Error, EOFError, ZeroDivisionError):
            raise GatewayError("BAD_AUDIO", "the WAV file could not be read") from None
        if seconds > MAX_AUDIO_SECONDS:
            raise GatewayError("BAD_AUDIO", f"audio longer than {int(MAX_AUDIO_SECONDS)} seconds")


def _usable(text: str) -> bool:
    return len(re.sub(r"[\W_]+", "", text, flags=re.UNICODE)) >= 2


SPEEDS = {"slow": 0.8, "normal": 1.0, "fast": 1.2}
_last_reply: "OrderedDict[str, tuple]" = OrderedDict()      # session -> (merchant token fingerprint, speak sentences, language)


def _token_fp(token: Optional[str]) -> str:
    import hashlib
    return hashlib.sha256((token or "").encode()).hexdigest()[:16]


def _speak(services: "Services", speak: List[str], want_audio: bool, language: Optional[str] = None,
           speed: Optional[float] = None) -> AudioOut:
    """Turn the FINAL reply text into audio. Runs strictly AFTER the dialogue/ledger work is finished, never raises, and has no
    way to influence a ledger action: it only reads text. Nothing about the text or audio is logged.

    Duplicate replays arrive with an empty `speak` and are therefore skipped (nothing is ever spoken twice, and no audio is
    cached or regenerated)."""
    if not want_audio:
        return AudioOut(status="skipped", reason="not_requested")
    text = " ".join(s.strip() for s in speak if s and s.strip())
    if not text:
        return AudioOut(status="skipped", reason="nothing_to_speak")
    tts = services.tts
    if tts is None or not tts.enabled:
        return AudioOut(status="skipped", reason="tts_disabled")
    try:
        r = tts.synthesize(text, T.choose_language(language, text), speed)
    except T.TTSError as exc:
        log.warning("voice turn: tts unavailable (%s)", exc.code)
        return AudioOut(status="skipped" if isinstance(exc, T.TTSTextTooLong) else "unavailable", reason=exc.code)
    except Exception as exc:
        log.error("voice turn: tts failed unexpectedly (%s)", type(exc).__name__)
        return AudioOut(status="unavailable", reason="tts_error")
    return AudioOut(status="generated", mime_type=r.mime_type, encoding="base64",
                    data=base64.b64encode(r.audio).decode("ascii"), sample_rate=r.sample_rate, channels=r.channels,
                    duration_ms=r.duration_ms)


def _dialogue_view(r: M.TurnResult) -> Dialogue:
    p = r.pending
    pending = PendingInfo(action_id=p.action_id, intent=p.intent, customer_name=p.customer_name,
                          amount_paise=p.amount_paise, transaction_type=p.transaction_type,
                          needs=list(p.needs)) if p else None
    awaiting = {M.AWAITING_CONFIRMATION: "confirmation", M.AWAITING_CLARIFICATION: "clarification"}.get(r.state)
    return Dialogue(state=r.state, awaiting=awaiting, pending=pending)


# ====================================================================== routes
@app.post(
    "/v1/voice/turn", response_model=VoiceTurnResponse, tags=["Voice"],
    summary="One spoken turn: audio in, reply out",
    responses={400: {"model": ErrorResponse, "description": "BAD_AUDIO: unreadable, empty, unsupported or too long"},
               413: {"model": ErrorResponse, "description": "AUDIO_TOO_LARGE"},
               422: {"model": ErrorResponse, "description": "BAD_REQUEST: bad session_id / language / client_msg_id"},
               429: {"model": ErrorResponse, "description": "STT_RATE_LIMITED"},
               502: {"model": ErrorResponse, "description": "STT_AUTH / STT_BAD_RESPONSE: provider problem"},
               503: {"model": ErrorResponse, "description": "STT_UNAVAILABLE / STT_NOT_CONFIGURED"},
               504: {"model": ErrorResponse, "description": "STT_TIMEOUT"}})
def voice_turn(
    audio: UploadFile = File(..., description="Recorded utterance: wav, mp3, ogg, flac, aac or m4a, up to 30 s "
                                              "(Gnani resamples to 16 kHz mono itself)."),
    session_id: str = Form(..., description="Stable id for this conversation, 1-64 chars of A-Z a-z 0-9 _ -. "
                                            "Pending confirmations live under it for 120 s."),
    language: Optional[str] = Form(None, description="Selected language (en-IN, hi-IN, te-IN, ta-IN or kn-IN): the assistant answers in it. Omitted = legacy Hindi-English replies and STT default hi-IN,en-IN. Also: 'hi-IN,en-IN' (default, Hindi+English mix), a single code like "
                                                     "'hi-IN', up to 4 comma-separated codes, or 'indic-auto'."),
    client_msg_id: Optional[str] = Form(None, description="Optional unique id per recording. If the app retries the "
                                                          "SAME upload with the same id, the dialogue replays its "
                                                          "earlier answer and nothing is done twice."),
    x_voice_speed: Optional[str] = Header(None, description="Optional speaking rate: slow (0.8), normal (1.0, the default) or fast (1.2), the only rates Timbre v3.0 supports."),
    x_voice_want_audio: Optional[str] = Header(None, description="Optional. 'false' skips text-to-speech for this turn (saves "
                                                                 "credits and latency). Only matters when the gateway runs "
                                                                 "with VAADA_TTS_ENABLED=true."),
    x_voice_auth_token: Optional[str] = Header(None, description="Voice-authentication token from POST /v1/auth/verify. "
                                                                  "Only checked when the gateway runs with "
                                                                  "VAADA_VOICE_AUTH_MODE=enforce; ignored otherwise."),
    authorization: Optional[str] = Header(None, description="Merchant backend session token as `Bearer <token>`. REQUIRED when "
                                                            "the gateway runs with VAADA_LEDGER_AUTH_MODE=passthrough "
                                                            "(forwarded unchanged to the ledger backend, which resolves the "
                                                            "merchant); ignored in the other modes. A merchant id in the "
                                                            "request is never accepted."),
    services: Services = Depends(get_services),
    auth: VoiceAuthService = Depends(get_voice_auth),
):
    t0 = time.monotonic()
    want_audio = (x_voice_want_audio or "true").strip().lower() not in ("0", "false", "no", "off")
    speed = SPEEDS.get((x_voice_speed or "").strip().lower())
    if not SESSION_RE.match(session_id or ""):
        raise GatewayError("BAD_REQUEST", "session_id must be 1-64 chars of A-Z a-z 0-9 _ -", language=language)
    if auth.enforcing:                       # authentication gate: before STT, dialogue or any ledger call
        account = auth.authorize(x_voice_auth_token, session_id)        # server-side lookup; the client cannot assert it
        if account is None:
            raise GatewayError("AUTH_REQUIRED", "voice authentication required for this session", language=language)
        previous = _session_account.get(session_id)
        if previous is not None and previous != account:
            services.manager.end_session(session_id)    # one account's pending confirmation is never confirmable by another
        _session_account[session_id] = account
        _session_account.move_to_end(session_id)
        while len(_session_account) > 10_000:
            _session_account.popitem(last=False)
    merchant_token = _bearer(authorization)
    if services.router is not None and services.router.mode == "passthrough" and merchant_token is None:
        # merchant identity is the backend's: without a token no ledger operation is even attempted (and no STT is spent)
        raise GatewayError("MERCHANT_AUTH_REQUIRED", "a valid merchant session token is required (Authorization: Bearer ...)", language=language)
    if client_msg_id is not None and not MSG_ID_RE.match(client_msg_id):
        raise GatewayError("BAD_REQUEST", "client_msg_id has invalid characters", language=language)
    lang = G.normalise_language(language)
    if lang is None:
        raise GatewayError("BAD_REQUEST", "language must be indic-auto or 1-4 of: " + ", ".join(sorted(G.SUPPORTED_CODES)), language=language)
    data = audio.file.read(MAX_AUDIO_BYTES + 1)
    if len(data) > MAX_AUDIO_BYTES:
        raise GatewayError("AUDIO_TOO_LARGE", f"audio larger than {MAX_AUDIO_BYTES} bytes", language=language)
    if len(data) < 100:
        raise GatewayError("BAD_AUDIO", "audio is empty", language=language)
    try:
        name = _audio_name(audio)
        _check_wav(data)
    except GatewayError as exc:
        exc.language = language
        raise

    resp = i18n.resolve(language)                    # the language the assistant ANSWERS in (None only for legacy clients)
    missing: List[str] = []
    cancelled_prev = False
    router = services.router

    def merchant_scope():
        return router.bind(merchant_token) if router is not None else contextlib.nullcontext(None)

    # The merchant's OWN customer names (never another merchant's: this runs inside their authenticated scope) bias recognition
    # toward the right spelling and are reused by the dialogue below.
    known: Any = _UNFETCHED
    try:
        with merchant_scope():
            known = router.known_customers() if router is not None else services.adapter.known_customers()
    except Exception as exc:
        log.warning("voice turn: customer list unavailable for recognition hints (%s)", type(exc).__name__)
        known = _UNFETCHED                           # the dialogue fetches (and handles failure) as before
    stt_lang, stt_fmt = STT_PROFILES.get((language or "").strip(), (lang, None))
    try:
        stt = services.stt.transcribe(data, name, audio.content_type or "application/octet-stream", stt_lang, stt_fmt,
                                      keyterms=[c.get("name", "") for c in (known if known is not _UNFETCHED else None) or []])
    except G.STTError as exc:
        log.warning("voice turn: stt failed (%s)", exc.code)
        raise GatewayError(exc.code, str(exc), recoverable=exc.code != "STT_NOT_CONFIGURED", language=language) from None

    if not _usable(stt.text):                       # silence / noise: never reaches the dialogue, never confirms
        spoken = spoken_error("UNCLEAR", language, UNCLEAR_REPLY)
        return VoiceTurnResponse(status="unclear", session_id=session_id,
                                 transcript=Transcript(text=stt.text, language_code=stt.language_code),
                                 reply=Reply(text=spoken, speak=[spoken], kind="UNCLEAR"),
                                 response_language=resp,
                                 audio=_speak(services, [spoken], want_audio, resp or lang, speed))

    try:
        with merchant_scope() as merchant_fp:           # every ledger call below is made as THIS request's merchant
            _bind_session_to_merchant(services, session_id, merchant_fp if router is not None else None)
            if known is _UNFETCHED:
                known = router.known_customers() if router is not None else services.adapter.known_customers()
            dialogue_text = indic.normalize(stt.text, resp or lang)          # te/ta/kn -> Latin wording the extractor understands
            lang_token = i18n.language.set(resp)               # every sentence below is produced in the merchant's language
            miss_token = i18n.missing.set(missing)
            try:
                # --- intelligence layer: only when the deterministic parser is unsure, or a new command arrives while something is pending
                today_d = datetime.now(IST).date()
                mgr = services.manager
                replay = already_seen(mgr, session_id, client_msg_id)
                pend = None if replay else pending_summary(mgr, session_id)
                ir0 = extract_intent(dialogue_text, known_customers=known, today=today_d)
                switch = bool(pend) and (OPS.explicit_operation(dialogue_text) or (
                    ir0.intent in ("ADD_CREDIT", "RECORD_PAYMENT") and len(ir0.customer_candidates) == 1 and ir0.amount_paise is not None
                    and ir0.transaction_type in ("CREDIT", "PAYMENT") and not ir0.refers_to_context))     # a complete NEW entry replaces the unsaved one
                if not switch and not replay:
                    rew = BRAIN.rewrite(text=dialogue_text, spoken=stt.text, ir=ir0, known=known or [], language=resp or lang, today=today_d.isoformat(),
                                        pending=pend, last_customer=(getattr(getattr(mgr, "_sessions", {}).get(session_id), "recent", None) or (None, None))[1],
                                        ops_pending=OPS.active(session_id, merchant_fp or "legacy"))
                    if rew:
                        dialogue_text = rew["text"]
                        switch = bool(pend) and rew["new_command"]
                if switch:                                    # a different request while an entry was pending: drop the unsaved one, never get stuck
                    ref = mgr.pending_ref(session_id)
                    if ref:
                        mgr.cancel_signal(session_id, ref[0])
                        cancelled_prev = True
                ops_pair = router.ops() if router is not None else (services.adapter._client, services.adapter)
                ops_result = OPS.handle(session_id=session_id, msg_id=client_msg_id, text=dialogue_text, known=known, ops=ops_pair,
                                        fp=merchant_fp or "legacy", dialogue_busy=services.manager.context(session_id) is not None)
                if ops_result is not None:
                    if cancelled_prev:
                        ops_result.text = i18n.t("PREV_CANCELLED") + " " + ops_result.text
                    return _ops_response(services, ops_result, stt, session_id, merchant_token, resp, lang, want_audio, speed, bool(missing))
                result = services.manager.process_text(
                    session_id, dialogue_text, known_customers=known, today=datetime.now(IST).date(), message_id=client_msg_id)
                if cancelled_prev:
                    result = replace(result, notice=i18n.t("PREV_CANCELLED"))
            finally:
                i18n.missing.reset(miss_token)
                i18n.language.reset(lang_token)
    except Exception as exc:                         # the manager is built not to raise; never leak internals if it does
        log.error("voice turn: dialogue failed (%s)", type(exc).__name__)
        raise GatewayError("INTERNAL", "dialogue failed", recoverable=True, language=language) from None

    lr = result.ledger_result
    ledger = LedgerOutcome(committed=True, transaction_id=lr.get("transaction_id"), type=lr.get("type"),
                           amount_paise=lr.get("amount_paise"), balance_paise=lr.get("balance_paise"),
                           replayed=bool(lr.get("replayed"))) if lr else None
    log.info("voice turn: ok kind=%s state=%s committed=%s %d ms", result.kind, result.state, ledger is not None,
             (time.monotonic() - t0) * 1000)
    speak = result.utterances()
    if resp is not None and session_id not in _disclosed and not result.duplicate:
        # responsible-AI disclosure: once per session, in the merchant's language, before the first spoken answer
        token = i18n.language.set(resp)
        try:
            speak = [i18n.t("AI_DISCLOSURE")] + speak
        finally:
            i18n.language.reset(token)
        _disclosed[session_id] = True
        while len(_disclosed) > 10_000:
            _disclosed.popitem(last=False)
    if missing:
        log.error("voice turn: %d untranslated message(s): %s", len(missing), ",".join(sorted(set(missing))))
    if speak and not result.duplicate:
        _last_reply[session_id] = (_token_fp(merchant_token), list(speak), resp or lang)
        _last_reply.move_to_end(session_id)
        while len(_last_reply) > 5000:
            _last_reply.popitem(last=False)
    return VoiceTurnResponse(
        status="ok", session_id=session_id,
        transcript=Transcript(text=stt.text, language_code=stt.language_code),
        reply=Reply(text=result.message, speak=speak, kind=result.kind),
        dialogue=_dialogue_view(result), ledger=ledger, notice=result.notice, duplicate=result.duplicate,
        response_language=resp, localization_error=bool(missing),
        audio=_speak(services, speak, want_audio, resp or lang, speed))          # the ledger work is already finished; TTS cannot change it


class ReplayResponse(BaseModel):
    status: str
    session_id: str
    reply: Reply
    audio: AudioOut


@app.post("/v1/voice/replay", response_model=ReplayResponse, tags=["Voice"],
          summary="Say the last reply again (no speech recognition, no dialogue, no ledger call)")
def voice_replay(session_id: str = Form(...), language: Optional[str] = Form(None),
                 x_voice_speed: Optional[str] = Header(None), authorization: Optional[str] = Header(None),
                 services: Services = Depends(get_services)):
    """Re-synthesises the sentences of this session's last reply. It cannot touch the ledger: it never reads audio, never calls the
    dialogue manager and never changes state. Only the merchant that received the reply can replay it, and `language` may differ from
    the original (the text is then NOT translated: a replay is the same sentences; a new turn answers in the new language)."""
    if not SESSION_RE.match(session_id or ""):
        raise GatewayError("BAD_REQUEST", "session_id must be 1-64 chars of A-Z a-z 0-9 _ -", language=language)
    entry = _last_reply.get(session_id)
    if entry is None or entry[0] != _token_fp(_bearer(authorization)):
        raise GatewayError("BAD_REQUEST", "nothing to replay for this session", language=language)
    _, speak, lang = entry
    speed = SPEEDS.get((x_voice_speed or "").strip().lower())
    return ReplayResponse(status="ok", session_id=session_id, reply=Reply(text=" ".join(speak), speak=speak, kind="REPLAY"),
                          audio=_speak(services, speak, True, lang, speed))


def _ops_response(services, r, stt, session_id, merchant_token, resp, lang, want_audio, speed, loc_error) -> "VoiceTurnResponse":
    speak = [r.text]
    if resp is not None and session_id not in _disclosed and not r.duplicate:
        speak = [i18n.t("AI_DISCLOSURE")] + speak
        _disclosed[session_id] = True
    if not r.duplicate:
        _last_reply[session_id] = (_token_fp(merchant_token), list(speak), resp or lang)
    pend = None
    if r.pending:
        pend = PendingInfo(action_id="ops-" + session_id[:20], intent=r.pending.get("intent"), customer_name=r.pending.get("customer_name"),
                           amount_paise=r.pending.get("amount_paise"), transaction_type=r.pending.get("transaction_type"), needs=[])
    state = "AWAITING_CONFIRMATION" if r.awaiting == "confirmation" else "AWAITING_CLARIFICATION" if r.awaiting else "IDLE"
    return VoiceTurnResponse(
        status="ok", session_id=session_id, transcript=Transcript(text=stt.text, language_code=stt.language_code),
        reply=Reply(text=r.text, speak=[] if r.duplicate else speak, kind=r.kind),
        dialogue=Dialogue(state=state, awaiting=r.awaiting, pending=pend), ledger=None, duplicate=r.duplicate,
        response_language=resp, localization_error=loc_error,
        audio=_speak(services, [] if r.duplicate else speak, want_audio, resp or lang, speed))


@app.get("/health", tags=["System"], summary="Gateway status (no secrets)")
def health(services: Services = Depends(get_services)) -> Dict[str, Any]:
    try:
        if services.router is not None:
            services.router.health()
        else:
            services.adapter._client.health()
        ledger = True
    except Exception:
        ledger = False
    return {"status": "ok", "stt_configured": services.stt.configured, "ledger_reachable": ledger}
