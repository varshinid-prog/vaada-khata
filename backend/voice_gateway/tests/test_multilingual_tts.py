"""Per-request TTS language and localized gateway messages. Mocked provider: no network, no credits."""
import io
import json
import sys
import wave
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_gateway_tts import KEY, build, wav                              # noqa: E402
from tts_fakes import FakeProvider                                        # noqa: E402

from dialogue.catalog import CATALOG                                  # noqa: E402
from voice_gateway import app as A                                        # noqa: E402
from voice_gateway import gnani_tts as T                                  # noqa: E402

TE, TA, KN = "రమేష్‌కు ఐదు వందలు", "ரமேஷுக்கு ஐநூறு", "ರಮೇಶ್‌ಗೆ ಐನೂರು"


@pytest.mark.parametrize("requested,text,expected", [
    ("te-IN", TE, "te-IN"), ("ta-IN", TA, "ta-IN"), ("kn-IN", KN, "kn-IN"), ("hi-IN", "रमेश को पाँच सौ", "hi-IN"),
    ("te-IN", "Ramesh ke paanch sau", None),      # Latin-script reply keeps the Hinglish default
    ("te-IN", TA, None),                          # wrong script never routes to Telugu
    ("hi-IN,en-IN", "रमेश", "hi-IN"), ("indic-auto", TE, None), (None, TE, None)])
def test_choose_language(requested, text, expected):
    assert T.choose_language(requested, text) == expected


def tts_with(provider):
    return T.GnaniTTS(T.GnaniTTSConfig(enabled=True, api_key=KEY), post=provider)


def test_synthesize_sends_requested_language_and_default_otherwise():
    p = FakeProvider()
    tts = tts_with(p)
    tts.synthesize(TE, "te-IN")
    tts.synthesize("namaste")
    assert [c["body"]["language"] for c in p.calls] == ["te-IN", "hi-en"]


def test_unsupported_tts_language_is_rejected_before_any_network_call():
    p = FakeProvider()
    with pytest.raises(T.TTSBadRequest):
        tts_with(p).synthesize("x", "xx-YY")
    assert p.calls == []


@pytest.mark.parametrize("lang,word", [("te-IN", "రూపాయలు"), ("ta-IN", "ரூபாய்"), ("kn-IN", "ಪೈಸೆ"), (None, "rupaye")])
def test_spoken_money_uses_the_language_word_and_keeps_the_amount(lang, word):
    out = T.spoken_form("₹340.50", lang)
    assert "340" in out and "50" in out and word in out


def test_unclear_reply_is_localized_and_spoken_in_that_language():
    client, rig, stt, provider = build()
    stt.say("..")                                    # unusable transcript
    r = client.post("/v1/voice/turn", data={"session_id": "s1", "language": "te-IN"},
                    files={"audio": ("a.wav", wav(), "audio/wav")}).json()
    A.app.dependency_overrides.clear()
    assert r["status"] == "unclear" and r["reply"]["text"] == CATALOG["UNCLEAR"]["te-IN"]
    assert provider.calls[0]["body"]["language"] == "te-IN"


def test_stt_error_message_is_localized():
    client, rig, stt, provider = build()
    A.app.dependency_overrides[A.get_services]().stt._post = lambda *a, **k: (504, b"{}")      # provider timeout
    r = client.post("/v1/voice/turn", data={"session_id": "s1", "language": "kn-IN"},
                    files={"audio": ("a.wav", wav(), "audio/wav")})
    A.app.dependency_overrides.clear()
    assert r.status_code == 504 and r.json()["reply"]["text"] == CATALOG["ERR_STT_TIMEOUT"]["kn-IN"]
