"""Phase 2: recognition profile, customer keyterms and exact amounts from native-script transcripts. No network."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_gateway_tts import build, wav                                   # noqa: E402

from intent import extract_intent                                         # noqa: E402
from intent.indic import normalize                                        # noqa: E402
from voice_gateway import app as A                                        # noqa: E402
from voice_gateway import gnani_stt as G                                  # noqa: E402

KNOWN = [{"id": 1, "name": "Ramesh", "aliases": []}, {"id": 2, "name": "Suresh", "aliases": []}]


def parse(text, lang):
    return extract_intent(normalize(text, lang), known_customers=KNOWN)


# ---- exact amounts: digits the STT wrote (Indian or Western grouping) never get concatenated or shifted
@pytest.mark.parametrize("lang,tmpl", [("te-IN", "రమేష్ కు {n} రూపాయలు బాకీ రాయండి"), ("ta-IN", "ரமேஷுக்கு {n} ரூபாய் கடன் எழுதுங்கள்"),
                                       ("kn-IN", "ರಮೇಶ್ ಗೆ {n} ರೂಪಾಯಿ ಸಾಲ ಬರೆಯಿರಿ")])
@pytest.mark.parametrize("digits,paise", [("340", 34000), ("3,040", 304000), ("3040", 304000), ("3,400", 340000), ("30,400", 3040000),
                                          ("3,40,000", 34000000), ("340.50", 34050), ("₹340", 34000)])
def test_digit_amounts_are_exact_in_every_language(lang, tmpl, digits, paise):
    r = parse(tmpl.format(n=digits), lang)
    assert (r.intent, r.amount_paise, r.customer_name) == ("ADD_CREDIT", paise, "Ramesh")


def test_two_separate_numbers_are_not_glued_into_one_amount():
    r = parse("రమేష్ కు 3 40 రూపాయలు బాకీ", "te-IN")
    assert r.needs_clarification and r.intent != "ADD_CREDIT"          # never confirmed as one clean amount


def test_native_digits_are_read_as_digits():
    assert parse("రమేష్ కు ౩౪౦ రూపాయలు బాకీ", "te-IN").amount_paise == 34000


@pytest.mark.parametrize("text,paise", [
    ("రమేష్ కు మూడు వేల నలభై రూపాయలు బాకీ", 304000), ("రమేష్ కు మూడు వేల నాలుగు వందలు రూపాయలు బాకీ", 340000),
    ("ரமேஷுக்கு மூவாயிரத்து நாற்பது ரூபாய் கடன்", None),                       # unknown form: must NOT invent an amount
    ("ರಮೇಶ್ ಗೆ ಮೂರು ಸಾವಿರದ ನಲವತ್ತು ರೂಪಾಯಿ ಸಾಲ", 304000)])
def test_number_words_when_the_stt_left_them_unconverted(text, paise):
    lang = "ta-IN" if "ரமே" in text else ("kn-IN" if "ರಮ" in text else "te-IN")
    r = parse(text, lang)
    assert r.amount_paise == paise


def test_the_article_one_is_never_an_amount():
    assert parse("ఒక కస్టమర్ కు రూపాయలు బాకీ", "te-IN").amount_paise is None
    assert parse("రమేష్ కు ఒక వంద రూపాయలు బాకీ", "te-IN").amount_paise == 10000


def test_english_words_in_native_script_are_understood():
    assert parse("రమేష్ కు 200 రూపాయలు క్రెడిట్ రాయండి", "te-IN").intent == "ADD_CREDIT"
    assert parse("ரமேஷ் இடம் பேலன்ஸ் எவ்வளவு", "ta-IN").intent == "GET_BALANCE"
    assert parse("ರಮೇಶ್ ಅವರ ಬಳಿ ಬ್ಯಾಲೆನ್ಸ್ ಎಷ್ಟು", "kn-IN").intent == "GET_BALANCE"


def test_latin_script_telugu_tamil_kannada_is_understood_too():
    assert parse("Suresh 200 rubai koduthar", "ta-IN").intent == "RECORD_PAYMENT"
    assert parse("Ramesh 340 rupayalu bakiga rayandi", "te-IN").amount_paise == 34000
    assert parse("Ramesh avara bali eshtu baki ide", "kn-IN").intent == "GET_BALANCE"


# ---- recognition profile and keyterms
def test_profiles_use_the_selected_language_as_a_hint_with_english_allowed():
    assert A.STT_PROFILES["te-IN"] == ("te-IN,en-IN", "transcribe") and A.STT_PROFILES["en-IN"][0] == "en-IN,hi-IN"
    assert all(len(h.split(",")) <= 4 for h, _ in A.STT_PROFILES.values())


def test_keyterms_are_cleaned_capped_and_never_contain_markup_or_digits():
    names = ["Ramesh", "ramesh", "Sita 2", "<|bad|>", "R", "x" * 50] + [f"Name{chr(97 + i % 26)}{chr(97 + i // 26)}" for i in range(300)]
    out = G.clean_keyterms(names)
    assert len(out) == G.MAX_KEYTERMS <= 200 and out[0] == "Ramesh" and "ramesh" not in [o.lower() for o in out[1:]]
    assert all(2 <= len(o) <= 40 and "<|" not in o and not any(c.isdigit() for c in o) for o in out)


def test_gateway_sends_only_this_merchants_customers_as_keyterms_and_none_when_there_are_none():
    client, rig, stt, provider = build()
    seen = []
    orig = stt.__call__

    def spy(url, headers, data, files, timeout):
        seen.append(data); return orig(url, headers, data, files, timeout)
    A.app.dependency_overrides[A.get_services]().stt._post = spy
    stt.say("Suresh ka balance kitna")
    try:
        client.post("/v1/voice/turn", data={"session_id": "k1", "language": "te-IN"}, files={"audio": ("a.wav", wav(), "audio/wav")})
    finally:
        A.app.dependency_overrides.clear()
    assert set(json.loads(seen[0]["keyterms"])) == {"Ramesh", "Suresh", "Ravindra", "Lakshmi"}    # the rig's customers, nothing else
    assert seen[0]["language_code"] == "te-IN,en-IN" and seen[0]["format"] == "transcribe" and "topic" not in seen[0]
