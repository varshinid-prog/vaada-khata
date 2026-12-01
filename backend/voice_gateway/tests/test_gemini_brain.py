"""Gemini as the interpretation layer: mocked transport (no key, no network). It must only translate; the ledger rules stay deterministic."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_natural_corrections import Talk, SURESH, LAKSHMI                  # noqa: E402

from voice_gateway import app as A                                          # noqa: E402
from voice_gateway.gemini import Brain, GeminiClient, _paise                # noqa: E402

KEY = "AIza-test-key-not-real-0000000000000"


class Fake:
    """Stands in for Google. `script` maps a substring of the sentence to the JSON object Gemini would answer."""
    def __init__(self, script=None, fail=False):
        self.script, self.fail, self.calls = script or {}, fail, []

    def __call__(self, url, headers, body, timeout):
        self.calls.append({"url": url, "headers": dict(headers), "body": body})
        if self.fail:
            raise TimeoutError("down")
        sentence = body["contents"][0]["parts"][0]["text"].split("SENTENCE: ", 1)[1]
        for needle, out in self.script.items():
            if needle in sentence:
                payload = out if isinstance(out, str) else json.dumps(out)
                return 200, {"candidates": [{"content": {"parts": [{"text": payload}]}}]}
        return 200, {"candidates": [{"content": {"parts": [{"text": json.dumps({"act": "UNKNOWN", "is_new_command": False})}]}}]}


@pytest.fixture
def make():
    made = []

    def build(script=None, fail=False, lang="en-IN"):
        t = Talk(lang)
        fake = Fake(script, fail)
        t._old = A.BRAIN
        A.BRAIN = Brain(GeminiClient(api_key=KEY, post=fake))
        made.append(t)
        return t, fake
    yield build
    for t in made:
        A.BRAIN = t._old
        t.close()


def act(**kw):
    base = {"act": "UNKNOWN", "is_new_command": False, "mentions_past_date": False}
    base.update(kw)
    return base


# ---------------------------------------------------------------- no unnecessary calls
def test_plain_commands_and_answers_never_call_the_model(make):
    t, fake = make()
    t.say("Suresh ka 340 udhaar", "nahi 430", "haan", "Suresh ka 300", "udhaar", "haan", "Suresh ka balance kitna", "Suresh ne 100 diye", "rehne do")
    assert fake.calls == []


def test_no_key_means_no_model_and_no_network():
    assert Brain(GeminiClient(api_key="")).client.available() is False


# ---------------------------------------------------------------- understanding what the parser cannot
def test_a_messy_sentence_becomes_an_exact_pending_credit_and_is_saved_only_after_yes(make):
    t, fake = make({"bhai woh": act(act="ADD_CREDIT", customer="suresh", amount_rupees=340, direction="CREDIT")})
    r = t.say("bhai woh suresh")                                          # the parser reads a bare "reply" with nothing pending: needs help
    assert r["dialogue"]["pending"]["customer_name"] == "Suresh" and r["dialogue"]["pending"]["amount_paise"] == 34000
    assert t.ledger() == [] and len(fake.calls) == 1
    t.say("haan")
    assert t.ledger() == [(SURESH, 34000, "CREDIT")]


def test_the_model_cannot_invent_a_customer(make):
    t, fake = make({"mystery": act(act="ADD_CREDIT", customer="Zzzname", amount_rupees=100, direction="CREDIT")})
    r = t.say("mystery sentence here")
    t.say("haan")
    assert t.ledger() == [] and all(c["name"] != "Zzzname" for c in t.rig.backend.customers)


def test_parser_and_model_disagreeing_on_the_amount_asks_instead_of_guessing(make):
    t, fake = make({"Suresh 340 ke bare": act(act="ADD_CREDIT", customer="Suresh", amount_rupees=430, direction="CREDIT")})
    r = t.say("Suresh 340 ke bare mein ek baat")
    p = r["dialogue"]["pending"]
    assert p is None or p["amount_paise"] != 43000
    t.say("haan")
    assert all(a != 43000 for _, a, _ in t.ledger())


def test_a_model_correction_updates_the_pending_entry_without_a_second_entry(make):
    t, fake = make({"galti se": act(act="CORRECTION", amount_rupees=430)})
    t.say("Suresh ka 340 udhaar")
    r = t.say("arre galti se bol diya bhai, sahi rakam alag thi")
    assert r["dialogue"]["pending"]["amount_paise"] == 43000
    t.say("haan")
    assert t.ledger() == [(SURESH, 43000, "CREDIT")]


def test_historical_entries_are_never_saved_as_today_even_via_the_model(make):
    t, fake = make({"pichle": act(act="RECORD_PAYMENT", customer="Suresh", amount_rupees=200, direction="PAYMENT", mentions_past_date=True)})
    t.say("pichle hafte jo hua tha woh suresh ka")
    t.say("haan")
    assert t.ledger() == []


def test_telugu_mixed_sentence_through_the_model(make):
    t, fake = make({"లక్ష్మి": act(act="ADD_CREDIT", customer="Lakshmi", amount_rupees=250, direction="CREDIT")}, lang="te-IN")
    r = t.say("లక్ష్మి గారి ఖాతాలో రెండువందలయాభై రూపాయలు బాకీ")          # a number form the parser does not know
    assert r["dialogue"]["pending"]["amount_paise"] == 25000 and r["response_language"] == "te-IN"
    t.say("అవును")
    assert t.ledger() == [(LAKSHMI, 25000, "CREDIT")]


# ---------------------------------------------------------------- customer switching: Mahesh -> create Varshini
def test_switching_from_a_pending_entry_to_creating_a_new_customer(make):
    t, fake = make()                                                      # works with NO model: explicit operations switch deterministically
    t.say("naya customer Mahesh banao", "haan")
    assert [c["name"] for c in t.rig.backend.customers].count("Mahesh") == 1
    r = t.say("Mahesh ka 100 udhaar")
    assert r["dialogue"]["pending"]["customer_name"] == "Mahesh"
    r = t.say("Varshini naya customer banao")                              # new intent while an entry is pending
    assert r["reply"]["kind"] == "CUSTOMER_CONFIRM" and "Varshini" in r["reply"]["text"] and "cancelled" in r["reply"]["text"].lower()
    assert t.ledger() == []                                                # the unsaved Mahesh entry was dropped, never saved
    done = t.say("haan")
    assert done["reply"]["kind"] == "CUSTOMER_CREATED" and [c["name"] for c in t.rig.backend.customers].count("Varshini") == 1
    assert t.ledger() == []


def test_the_model_detects_the_switch_in_a_free_form_sentence(make):
    t, fake = make({"nahi yeh nahi": act(act="CREATE_CUSTOMER", new_customer_name="Varshini", is_new_command=True)})
    t.say("Mahesh ka 100 udhaar")
    r = t.say("nahi yeh nahi, ek nayi grahak ko jodo, Varshini")
    assert r["reply"]["kind"] == "CUSTOMER_CONFIRM" and "Varshini" in r["reply"]["text"] and t.ledger() == []
    t.say("haan")
    assert [c["name"] for c in t.rig.backend.customers].count("Varshini") == 1


def test_after_a_switch_the_next_entry_uses_the_new_customer_not_the_old_one(make):
    t, fake = make()
    t.say("Suresh ka 100 udhaar")
    t.say("Lakshmi ka balance kitna")
    r = t.say("Lakshmi ka 50 udhaar")
    assert r["dialogue"]["pending"]["customer_name"] == "Lakshmi"
    t.say("haan")
    assert t.ledger() == [(LAKSHMI, 5000, "CREDIT")]


# ---------------------------------------------------------------- safety, fallback, validation
def test_unavailable_model_falls_back_to_the_deterministic_path_and_the_breaker_stops_the_waiting(make):
    t, fake = make(fail=True)
    for _ in range(5):
        t.say("kuch bhi nahi samajh aane wala")
    assert len(fake.calls) == 3                                           # 3 failures open the breaker for 60 s: no more waiting
    t.say("Suresh ka 340 udhaar", "haan")
    assert t.ledger() == [(SURESH, 34000, "CREDIT")]


@pytest.mark.parametrize("bad", ["not json at all", json.dumps([1, 2]), json.dumps({"act": "DROP_TABLE", "is_new_command": True}),
                                 json.dumps(act(act="ADD_CREDIT", customer="Suresh", amount_rupees=1e12)),
                                 json.dumps(act(act="ADD_CREDIT", customer="Suresh", amount_rupees=-5)),
                                 json.dumps(act(act="ADD_CREDIT", customer="Suresh", amount_rupees=1.234))])
def test_invalid_model_output_never_creates_an_entry(make, bad):
    t, fake = make({"xyzzy": bad})
    t.say("xyzzy xyzzy")
    t.say("haan")
    assert t.ledger() == []


def test_money_conversion_is_exact_decimal_paise():
    assert _paise(340) == 34000 and _paise(3040.5) == 304050 and _paise("0.01") == 1 and _paise(0) is None and _paise(True) is None
    assert _paise(float("nan")) is None and _paise(0.001) is None


def test_the_key_never_appears_in_the_request_body_and_only_this_merchants_names_are_sent(make):
    t, fake = make({"q": act(act="BALANCE", customer="Suresh")})
    t.say("q q q")
    call = fake.calls[0]
    assert KEY not in json.dumps(call["body"]) and call["headers"]["x-goog-api-key"] == KEY
    ctx = json.loads(call["body"]["contents"][0]["parts"][0]["text"].split("CONTEXT: ", 1)[1].split("\nSENTENCE", 1)[0])
    assert set(ctx["DIRECTORY"]) == {"Ramesh", "Suresh", "Ravindra", "Lakshmi"} and "gemini-3.5-flash-lite" in call["url"]
    assert call["body"]["generationConfig"]["responseMimeType"] == "application/json" and call["body"]["generationConfig"]["temperature"] == 0


def test_retried_upload_with_the_same_message_id_never_repeats_an_operation(make):
    t, fake = make({"bhai woh": act(act="ADD_CREDIT", customer="Suresh", amount_rupees=340, direction="CREDIT")})
    from test_gateway_tts import wav
    t.stt.say("bhai woh suresh"); t.stt.say("haan"); t.stt.say("haan")
    def post(mid):
        return t.client.post("/v1/voice/turn", data={"session_id": t.sid, "language": "en-IN", "client_msg_id": mid}, files={"audio": ("a.wav", wav(), "audio/wav")}).json()
    post("a"); post("b"); again = post("b")
    assert again["duplicate"] is True and t.ledger() == [(SURESH, 34000, "CREDIT")]
