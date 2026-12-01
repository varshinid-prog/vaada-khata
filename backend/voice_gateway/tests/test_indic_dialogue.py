"""Telugu / Tamil / Kannada end to end through the gateway: mocked STT (native-script transcripts), fake ledger, mocked TTS."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_gateway_tts import build, wav                                   # noqa: E402

from intent import extract_intent                                         # noqa: E402
from intent.indic import normalize, transliterate                         # noqa: E402
from voice_gateway import app as A                                        # noqa: E402

KNOWN = [{"id": 1, "name": "Ramesh", "aliases": []}, {"id": 2, "name": "Sita", "aliases": []}]

# (language, spoken command in native script as Gnani `codemix` returns it, intent, amount_paise, customer)
CASES = [
    ("te-IN", "రమేష్కు ఐదు వందల రూపాయలు బాకీగా రాయండి.", "ADD_CREDIT", 50000, "Ramesh"),
    ("te-IN", "సీత రెండు వందల రూపాయలు ఇచ్చింది.", "RECORD_PAYMENT", 20000, "Sita"),
    ("te-IN", "రమేష్ దగ్గర ఎంత బాకీ ఉంది?", "GET_BALANCE", None, "Ramesh"),
    ("ta-IN", "ரமேஷுக்கு ஐநூறு ரூபாய் கடனாக எழுதுங்கள்.", "ADD_CREDIT", 50000, "Ramesh"),
    ("ta-IN", "சீதா இருநூறு ரூபாய் கொடுத்தார்.", "RECORD_PAYMENT", 20000, "Sita"),
    ("ta-IN", "ரமேஷிடம் எவ்வளவு பாக்கி உள்ளது?", "GET_BALANCE", None, "Ramesh"),
    ("kn-IN", "ರಮೇಶ್ಗೆ ಐನೂರು ರೂಪಾಯಿ ಸಾಲವಾಗಿ ಬರೆಯಿರಿ.", "ADD_CREDIT", 50000, "Ramesh"),
    ("kn-IN", "ಸೀತಾ ಇನ್ನೂರು ರೂಪಾಯಿ ಕೊಟ್ಟಿದ್ದಾರೆ.", "RECORD_PAYMENT", 20000, "Sita"),
    ("kn-IN", "ರಮೇಶ್ ಅವರ ಬಳಿ ಎಷ್ಟು ಬಾಕಿ ಇದೆ?", "GET_BALANCE", None, "Ramesh"),
]


@pytest.mark.parametrize("lang,text,intent,paise,customer", CASES)
def test_native_command_reaches_the_right_intent_amount_and_customer(lang, text, intent, paise, customer):
    r = extract_intent(normalize(text, lang), known_customers=KNOWN)
    assert (r.intent, r.amount_paise, r.customer_name) == (intent, paise, customer)


@pytest.mark.parametrize("lang,text,value", [
    ("te-IN", "ఇరవై ఐదు వందలు", "2500"), ("te-IN", "రెండు వేల ఐదు వందల రూపాయలు", "2500 rupaye"),
    ("ta-IN", "ஆயிரம் ரூபாய்", "1000 rupaye"), ("kn-IN", "ಒಂದು ಲಕ್ಷ", "100000"), ("te-IN", "300 రూపాయలు", "300 rupaye")])
def test_number_words_become_exact_integers(lang, text, value):
    assert normalize(text, lang) == value


def test_unrecognised_number_word_is_never_turned_into_an_amount():
    assert not any(c.isdigit() for c in normalize("రమేష్కు ఏదో రూపాయలు బాకీగా రాయండి", "te-IN"))


def test_other_languages_are_left_untouched():
    assert normalize("रमेश को पाँच सौ", "hi-IN") == "रमेश को पाँच सौ"
    assert transliterate("సురేష్", "te-IN") == "suresh"


@pytest.mark.parametrize("lang,credit,yes,balance_q,word_baaki", [
    ("te-IN", "సురేష్కు మూడు వందల రూపాయలు బాకీగా రాయండి", "అవును", "సురేష్ దగ్గర ఎంత బాకీ ఉంది", "బాకీ"),
    ("ta-IN", "சுரேஷுக்கு முந்நூறு ரூபாய் கடனாக எழுதுங்கள்", "ஆமாம்", "சுரேஷிடம் எவ்வளவு பாக்கி உள்ளது", "பாக்கி"),
    ("kn-IN", "ಸುರೇಶ್ಗೆ ಮುನ್ನೂರು ರೂಪಾಯಿ ಸಾಲವಾಗಿ ಬರೆಯಿರಿ", "ಹೌದು", "ಸುರೇಶ್ ಅವರ ಬಳಿ ಎಷ್ಟು ಬಾಕಿ ಇದೆ", "ಬಾಕಿ")])
def test_full_turn_credit_confirm_balance_in_the_selected_language(lang, credit, yes, balance_q, word_baaki):
    client, rig, stt, provider = build()
    stt.say(credit, yes, balance_q)

    def turn(msg):
        return client.post("/v1/voice/turn", data={"session_id": "s1", "language": lang, "client_msg_id": msg},
                           files={"audio": ("a.wav", wav(), "audio/wav")}).json()
    try:
        t1 = turn("m1")
        assert t1["reply"]["kind"] == "CONFIRMATION_PROMPT" and t1["dialogue"]["awaiting"] == "confirmation"
        assert t1["dialogue"]["pending"]["amount_paise"] == 30000 and t1["dialogue"]["pending"]["customer_name"] == "Suresh"
        assert "Suresh" in t1["reply"]["text"] and "₹300" in t1["reply"]["text"] and "kar doon" not in t1["reply"]["text"]
        assert t1["ledger"] is None                              # nothing is saved before the merchant confirms
        t2 = turn("m2")
        assert t2["ledger"]["committed"] is True and t2["ledger"]["amount_paise"] == 30000
        assert "Suresh" in t2["reply"]["text"] and "₹300" in t2["reply"]["text"] and "Done!" not in t2["reply"]["text"]
        t3 = turn("m3")
        assert t3["ledger"] is None and "Suresh" in t3["reply"]["text"] and "₹300" in t3["reply"]["text"]
        assert "baaki" not in t3["reply"]["text"] and word_baaki in t3["reply"]["text"]
        assert t1["transcript"]["text"] == credit                # the merchant sees what was actually heard, in their script
        assert [c["body"]["language"] for c in provider.calls][0] in (lang, "hi-en")
    finally:
        A.app.dependency_overrides.clear()


def test_telugu_uses_transcribe_and_hindi_uses_transliterate():
    client, rig, stt, provider = build()
    seen = []
    orig = stt.__call__

    def spy(url, headers, data, files, timeout):
        seen.append(data["format"]); return orig(url, headers, data, files, timeout)
    A.app.dependency_overrides[A.get_services]().stt._post = spy
    stt.say("రమేష్", "Suresh ka balance")
    for lang in ("te-IN", "hi-IN"):
        client.post("/v1/voice/turn", data={"session_id": "s9", "language": lang}, files={"audio": ("a.wav", wav(), "audio/wav")})
    A.app.dependency_overrides.clear()
    assert seen[0] == "transcribe" and seen[1] == "transliterate"
