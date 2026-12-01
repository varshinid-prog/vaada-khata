"""Response-language policy: every outcome, in every language, with no leakage of another language (esp. Hinglish).
Mocked STT/TTS and a fake ledger backend; utterances are Latin-script (English / Hindi-English code-mix), which a merchant may
speak whatever language they selected."""
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_gateway_tts import build, wav                                   # noqa: E402

from dialogue import i18n                                                 # noqa: E402
from dialogue import prompts as P                                         # noqa: E402
from dialogue.catalog import CATALOG, ORDER                               # noqa: E402
from voice_gateway import app as A                                        # noqa: E402

LANGS = ["en-IN", "hi-IN", "te-IN", "ta-IN", "kn-IN"]
NAMES = {"Ramesh", "Suresh", "Ravindra", "Lakshmi", "Auto wale", "School wale", "Zzzname"}   # customer names and nicknames from the ledger: data, kept unchanged on purpose
HINGLISH = re.compile(r"\b(dobara|bolein|nahi|nahin|hai|haan|kar doon|karun|likho|udhaar|udhar|baaki|rupaye|samajh|theek|kitna|batayein|"
                      r"pehle|abhi|gadbad|dikkat|bol|chahiye|hua|ho gaya|jawab|awaaz|dekh raha|poochein|karein|naam)\b", re.I)
SCRIPT = {"hi-IN": "ऀ-ॿ", "te-IN": "ఀ-౿", "ta-IN": "஀-௿", "kn-IN": "ಀ-೿"}


def placeholders(text):
    return set(re.findall(r"\{(\w+)\}", text))


# ------------------------------------------------------------------ the catalog itself
def test_every_message_exists_in_all_five_languages_with_matching_placeholders():
    for key, row in CATALOG.items():
        assert set(row) == set(ORDER), f"{key}: languages {set(row)}"
        base = placeholders(row["en-IN"])
        for lang, text in row.items():
            assert text.strip() or key.endswith("PREFIX"), f"{key}/{lang} empty"
            assert placeholders(text) == base, f"{key}/{lang}: placeholders differ ({placeholders(text)} vs {base})"


def test_regional_rows_contain_no_latin_words():
    allowed = {"UPI", "AI"}
    for key, row in CATALOG.items():
        for lang in ("hi-IN", "te-IN", "ta-IN", "kn-IN"):
            stripped = re.sub(r"\{\w+\}", "", row[lang])
            latin = set(re.findall(r"[A-Za-z]{2,}", stripped)) - allowed
            assert not latin, f"{key}/{lang} contains Latin words {latin}"


def test_english_rows_contain_no_hinglish_or_indic_script():
    for key, row in CATALOG.items():
        text = re.sub(r"\{\w+\}", "", row["en-IN"])
        assert not HINGLISH.search(text), f"{key}: {text}"
        assert not re.search("[ऀ-෿]", text), key


def test_every_legacy_prompt_constant_and_repeat_code_has_a_translation():
    for name in P._LEGACY:
        assert name in CATALOG, f"prompts.{name} has no catalog entry"
    for code in P.REPEAT_BY_CODE._legacy:
        assert f"REPEAT_{code}" in CATALOG, code


def test_money_and_names_are_never_altered_by_translation():
    for lang in LANGS:
        tok = i18n.language.set(lang)
        try:
            assert "₹1,50,000" in i18n.t("BAL_POS", who="Ramesh", amt="₹1,50,000") and "Ramesh" in i18n.t("BAL_POS", who="Ramesh", amt="₹1")
        finally:
            i18n.language.reset(tok)


def test_missing_translation_uses_localized_fallback_and_is_reported(monkeypatch):
    monkeypatch.setitem(CATALOG, "SAVING", {"en-IN": "x"})                # te-IN row removed on purpose
    bucket = []
    t1, t2 = i18n.language.set("te-IN"), i18n.missing.set(bucket)
    try:
        assert i18n.t("SAVING") == CATALOG["GENERIC_RETRY"]["te-IN"]
        assert bucket == ["SAVING:te-IN"]
    finally:
        i18n.missing.reset(t2); i18n.language.reset(t1)


def test_unsupported_language_resolves_to_english_never_hinglish():
    assert i18n.resolve("mr-IN") == "en-IN" and i18n.resolve("hi-IN,en-IN") == "hi-IN" and i18n.resolve(None) is None


# ------------------------------------------------------------------ every dialogue outcome, every language
SCRIPT_UTTERANCES = [
    "Suresh ka 300 udhaar",        # confirmation prompt
    "haan",                         # saved + balance
    "haan",                         # nothing pending
    "Suresh ka 300 udhaar",
    "nahi 450",                     # correction -> new prompt
    "rehne do",                     # cancelled
    "Ramesh ka 200 udhaar",         # two Rameshes: which one?
    "rehne do",
    "Zzzname ka 300 udhaar",        # customer not found (after confirm) / or clarification
    "300 udhaar",                   # who?
    "rehne do",
    "Suresh ka udhaar",             # how much?
    "rehne do",
    "Suresh ka balance kitna",      # balance answer
    "blah blah blah",               # not understood
]


def run_session(lang):
    import uuid
    sid = f"s-{lang}-{uuid.uuid4().hex[:8]}"
    client, rig, stt, provider = build()
    stt.say(*SCRIPT_UTTERANCES)
    out = []
    try:
        for i, _ in enumerate(SCRIPT_UTTERANCES):
            r = client.post("/v1/voice/turn", data={"session_id": sid, "language": lang, "client_msg_id": f"m{i}"},
                            files={"audio": ("a.wav", wav(), "audio/wav")})
            out.append((r.status_code, r.json()))
    finally:
        A.app.dependency_overrides.clear()
    return out, provider


def strip_allowed(text):
    for n in NAMES:
        text = text.replace(n, "")
    text = re.sub(r"[₹\d,.]+", "", text)
    return re.sub(r"\b(UPI|AI|Vaada)\b", "", text)


@pytest.mark.parametrize("lang", LANGS)
def test_every_reply_is_in_the_selected_language_with_no_hinglish_leak(lang):
    out, provider = run_session(lang)
    kinds = set()
    for status, body in out:
        assert status == 200, body
        assert body["response_language"] == lang and body["localization_error"] is False
        texts = [body["reply"]["text"]] + body["reply"]["speak"] + ([body["notice"]] if body["notice"] else [])
        for text in texts:
            kinds.add(body["reply"]["kind"])
            plain = strip_allowed(text)
            if lang == "en-IN":
                assert not re.search("[ऀ-෿]", plain), f"Indic text in English reply: {text}"
                assert not HINGLISH.search(plain), f"Hinglish in English reply: {text}"
            else:
                assert not re.search("[A-Za-z]{2,}", plain), f"Latin words leaked into {lang} reply: {text}"
                assert re.search(f"[{SCRIPT[lang]}]", plain), f"reply not in {lang} script: {text}"
    assert {"CONFIRMATION_PROMPT", "CONFIRMED", "CANCELLED", "CLARIFICATION_PROMPT"} <= kinds, kinds


@pytest.mark.parametrize("lang", LANGS)
def test_tts_is_asked_for_the_selected_language(lang):
    out, provider = run_session(lang)
    sent = {c["body"]["language"] for c in provider.calls}
    assert sent == {lang}, sent          # every spoken reply goes to the provider in the merchant's language, never hi-en


def test_ai_disclosure_is_spoken_once_per_session_in_the_selected_language():
    out, _ = run_session("te-IN")
    first, second = out[0][1], out[1][1]
    assert CATALOG["AI_DISCLOSURE"]["te-IN"] in first["reply"]["speak"][0]
    assert all(CATALOG["AI_DISCLOSURE"]["te-IN"] not in " ".join(b["reply"]["speak"]) for _, b in out[1:])


def test_changing_language_mid_conversation_keeps_the_pending_action_and_answers_in_the_new_language():
    client, rig, stt, provider = build()
    stt.say("Suresh ka 300 udhaar", "haan")
    try:
        def turn(msg, lang):
            return client.post("/v1/voice/turn", data={"session_id": "sw", "language": lang, "client_msg_id": msg},
                               files={"audio": ("a.wav", wav(), "audio/wav")}).json()
        first = turn("m1", "te-IN")
        assert first["dialogue"]["pending"]["amount_paise"] == 30000 and first["response_language"] == "te-IN"
        second = turn("m2", "kn-IN")                 # merchant switched to Kannada before confirming
        assert second["ledger"]["committed"] is True and second["ledger"]["amount_paise"] == 30000
        assert second["response_language"] == "kn-IN" and re.search("[ಀ-೿]", second["reply"]["text"])
        assert not re.search("[ఀ-౿]", second["reply"]["text"])      # no Telugu left in the Kannada answer
    finally:
        A.app.dependency_overrides.clear()


def test_english_is_never_hinglish_even_for_gateway_errors():
    client, rig, stt, provider = build()
    try:
        r = client.post("/v1/voice/turn", data={"session_id": "bad id!", "language": "en-IN"},
                        files={"audio": ("a.wav", wav(), "audio/wav")}).json()
        assert r["reply"]["text"] == CATALOG["ERR_BAD_REQUEST"]["en-IN"]
    finally:
        A.app.dependency_overrides.clear()
