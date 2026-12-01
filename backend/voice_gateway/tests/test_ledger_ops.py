"""Remove an entry (reversal with audit trail), add a customer, daily summary: explicit, confirmed, merchant-scoped. Fake ledger backend."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_natural_corrections import Talk, SURESH                          # noqa: E402


@pytest.fixture
def talk():
    t = Talk("en-IN")
    yield t
    t.close()


def live(t):
    txs = t.rig.backend.transactions
    reversed_ids = {x["reversed_transaction_id"] for x in txs if x["reversed_transaction_id"]}
    return [(x["type"], x["amount_paise"]) for x in txs if x["reversed_transaction_id"] is None and x["transaction_id"] not in reversed_ids]


def test_remove_reads_the_entry_back_and_changes_nothing_until_yes(talk):
    talk.say("Suresh ka 340 udhaar", "haan")
    r = talk.say("Suresh ki last entry hata do")
    assert r["reply"]["kind"] == "REMOVE_CONFIRM" and r["dialogue"]["awaiting"] == "confirmation"
    assert r["dialogue"]["pending"]["intent"] == "REMOVE_ENTRY" and r["dialogue"]["pending"]["amount_paise"] == 34000
    assert "Suresh" in r["reply"]["text"] and "₹340" in r["reply"]["text"] and "Nov" in r["reply"]["text"]
    assert len(talk.rig.backend.transactions) == 1                       # nothing reversed yet
    done = talk.say("haan")
    assert done["reply"]["kind"] == "REMOVED" and "Nothing is pending" in done["reply"]["text"] or "pending" in done["reply"]["text"]
    txs = talk.rig.backend.transactions
    assert len(txs) == 2 and txs[1]["reversed_transaction_id"] == txs[0]["transaction_id"]    # audit trail: original kept + compensating row
    assert live(talk) == []


def test_no_keeps_the_entry(talk):
    talk.say("Suresh ka 340 udhaar", "haan")
    talk.say("Suresh ki entry delete karo")
    r = talk.say("nahi")
    assert r["reply"]["kind"] == "OPS_CANCELLED" and len(talk.rig.backend.transactions) == 1
    assert talk.say("haan")["ledger"] is None and len(talk.rig.backend.transactions) == 1       # a later yes does nothing


def test_a_correction_or_a_bare_no_never_removes_a_saved_entry(talk):
    talk.say("Suresh ka 340 udhaar", "haan")
    talk.say("nahi 430"); talk.say("nahi"); talk.say("credit nahi payment")
    assert len(talk.rig.backend.transactions) == 1


def test_amount_picks_the_exact_entry(talk):
    talk.say("Suresh ka 100 udhaar", "haan", "Suresh ka 300 udhaar", "haan")
    r = talk.say("Suresh ka 100 wala entry delete karo")
    assert r["dialogue"]["pending"]["amount_paise"] == 10000
    talk.say("haan")
    assert live(talk) == [("CREDIT", 30000)]


def test_no_matching_entry_and_unknown_customer(talk):
    talk.say("Suresh ka 340 udhaar", "haan")
    assert talk.say("Suresh ka 999 wala entry hata do")["reply"]["kind"] == "OPS_INFO"
    assert talk.say("Zzzname ki entry hata do")["reply"]["kind"] == "OPS_INFO"
    assert len(talk.rig.backend.transactions) == 1


def test_similar_names_ask_which_customer_before_anything(talk):
    r = talk.say("Ramesh ki entry hata do")
    assert r["dialogue"]["awaiting"] == "clarification" and "Auto wale" in r["reply"]["text"]
    assert talk.say("Auto wale")["reply"]["kind"] in ("REMOVE_CONFIRM", "OPS_INFO")          # the answer continues the same request
    assert talk.say("haan")["reply"]["kind"] != "REMOVED" and talk.rig.backend.transactions == []


def test_an_unrelated_sentence_drops_the_pending_removal(talk):
    talk.say("Suresh ka 340 udhaar", "haan")
    talk.say("Suresh ki entry hata do")
    talk.say("Suresh ka balance kitna")
    talk.say("haan")
    assert len(talk.rig.backend.transactions) == 1


def test_retried_remove_upload_reverses_only_once(talk):
    talk.say("Suresh ka 340 udhaar", "haan", "Suresh ki entry hata do")
    talk.stt.say("haan"); talk.stt.say("haan")
    from test_gateway_tts import wav
    def post():
        return talk.client.post("/v1/voice/turn", data={"session_id": talk.sid, "language": "en-IN", "client_msg_id": "same"},
                                files={"audio": ("a.wav", wav(), "audio/wav")}).json()
    a, b = post(), post()
    assert a["reply"]["kind"] == "REMOVED" and b["duplicate"] is True and len(talk.rig.backend.transactions) == 2


def test_create_customer_confirms_the_name_then_adds_once(talk):
    r = talk.say("naya customer Mahesh banao")
    assert r["reply"]["kind"] == "CUSTOMER_CONFIRM" and "Mahesh" in r["reply"]["text"]
    assert all(c["name"] != "Mahesh" for c in talk.rig.backend.customers)
    done = talk.say("haan")
    assert done["reply"]["kind"] == "CUSTOMER_CREATED" and [c["name"] for c in talk.rig.backend.customers].count("Mahesh") == 1
    talk.say("Mahesh ka 100 udhaar")                                    # the new customer is immediately usable
    assert talk.log[-1]["dialogue"]["pending"]["customer_name"] == "Mahesh"


def test_an_existing_or_near_duplicate_customer_is_never_created(talk):
    r = talk.say("naya customer Suresh jodo")
    assert r["reply"]["kind"] == "OPS_INFO" and sum(c["name"] == "Suresh" for c in talk.rig.backend.customers) == 1


def test_asking_for_a_customer_name_when_it_was_not_heard(talk):
    assert talk.say("naya customer banao")["dialogue"]["awaiting"] == "clarification"
    r = talk.say("Naresh")
    assert r["reply"]["kind"] == "CUSTOMER_CONFIRM" and "Naresh" in r["reply"]["text"]


@pytest.mark.parametrize("lang,remove,yes,script", [
    ("te-IN", "సురేష్ చివరి ఎంట్రీ తొలగించండి", "అవును", "ఀ-౿"),
    ("ta-IN", "சுரேஷ் கடைசி பதிவு நீக்குங்கள்", "ஆமாம்", "஀-௿"),
    ("kn-IN", "ಸುರೇಶ್ ಕೊನೆಯ ಎಂಟ್ರಿ ಅಳಿಸಿ", "ಹೌದು", "ಀ-೿")])
def test_remove_in_telugu_tamil_kannada(lang, remove, yes, script):
    import re
    t = Talk(lang)
    try:
        t.say("Suresh ka 340 udhaar", "haan")
        r = t.say(remove)
        assert r["reply"]["kind"] == "REMOVE_CONFIRM" and re.search(f"[{script}]", r["reply"]["text"]) and len(t.rig.backend.transactions) == 1
        assert t.say(yes)["reply"]["kind"] == "REMOVED" and len(t.rig.backend.transactions) == 2
    finally:
        t.close()


@pytest.mark.parametrize("said", ["New customer Mahesh.", "naya customer Mahesh banao.", "Add customer Mahesh?", "new customer mahesh"])
def test_punctuation_from_the_recogniser_never_ends_up_in_a_customer_name(talk, said):
    r = talk.say(said)
    assert r["reply"]["kind"] == "CUSTOMER_CONFIRM" and r["dialogue"]["pending"]["customer_name"] == "Mahesh"
    talk.say("haan")
    assert [c["name"] for c in talk.rig.backend.customers].count("Mahesh") == 1
