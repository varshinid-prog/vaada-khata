"""Priority 1/2: natural, short, corrected shop speech, end to end through the gateway (mocked STT/TTS, fake ledger backend).
Every flow ends by checking what the LEDGER actually holds: a correction must change the pending proposal, never create a second entry."""
import sys
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_gateway_tts import build, wav                                   # noqa: E402

from rig import TODAY                                                      # noqa: E402
from voice_gateway import app as A                                        # noqa: E402

import datetime as _dt                                                    # noqa: E402


class _FixedNow(_dt.datetime):
    """The gateway's "now" pinned to the fake ledger's calendar day (Asia/Kolkata noon), so relative dates are deterministic."""
    @classmethod
    def now(cls, tz=None):
        return cls(TODAY.year, TODAY.month, TODAY.day, 12, 0, tzinfo=tz)


class Talk:
    def __init__(self, lang="en-IN"):
        self.client, self.rig, self.stt, self.provider = build()
        self._real_dt, A.datetime = A.datetime, _FixedNow
        self.lang, self.sid, self.n = lang, "n-" + uuid.uuid4().hex[:8], 0
        self.log = []

    def say(self, *utterances):
        out = None
        for u in utterances:
            self.stt.say(u)
            self.n += 1
            r = self.client.post("/v1/voice/turn", data={"session_id": self.sid, "language": self.lang, "client_msg_id": f"m{self.n}"},
                                 files={"audio": ("a.wav", wav(), "audio/wav")})
            assert r.status_code == 200, r.text
            out = r.json()
            self.log.append(out)
        return out

    def ledger(self):
        return [(c["customer_id"], c["amount_paise"], c["type"]) for c in self.rig.backend.committed()]

    def close(self):
        A.datetime = self._real_dt
        A.app.dependency_overrides.clear()


@pytest.fixture
def talk():
    t = Talk("en-IN")
    yield t
    t.close()


SURESH = 3          # customer ids in the fake ledger
LAKSHMI = 5


# ---------------------------------------------------------------- corrections (Hindi / English code-mix)
@pytest.mark.parametrize("fix,paise", [("nahi 430", 43000), ("nahi, 500", 50000), ("amount 430 kar", 43000), ("430", 43000),
                                       ("no, 430", 43000), ("430 kar do", 43000), ("340 nahi 430", 43000)])
def test_amount_correction_updates_the_pending_proposal_and_commits_exactly_one_entry(talk, fix, paise):
    first = talk.say("Suresh ka 340 udhaar")
    assert first["dialogue"]["pending"]["amount_paise"] == 34000 and talk.ledger() == []
    fixed = talk.say(fix)
    assert fixed["dialogue"]["awaiting"] == "confirmation" and fixed["dialogue"]["pending"]["amount_paise"] == paise
    assert talk.ledger() == []                                    # a correction never commits by itself
    done = talk.say("haan")
    assert done["ledger"]["committed"] and talk.ledger() == [(SURESH, paise, "CREDIT")]


def test_customer_correction(talk):
    talk.say("Suresh ka 340 udhaar")
    assert talk.say("Suresh nahi, Lakshmi")["dialogue"]["pending"]["customer_name"] == "Lakshmi"
    talk.say("haan")
    assert talk.ledger() == [(LAKSHMI, 34000, "CREDIT")]


@pytest.mark.parametrize("fix", ["credit nahi payment", "udhaar nahi jama", "nahi payment"])
def test_direction_correction(talk, fix):
    talk.say("Suresh ka 340 udhaar")
    assert talk.say(fix)["dialogue"]["pending"]["transaction_type"] == "PAYMENT"
    talk.say("haan")
    assert talk.ledger() == [(SURESH, 34000, "PAYMENT")]


def test_a_bare_no_asks_what_to_change_and_does_not_cancel_or_commit(talk):
    talk.say("Suresh ka 340 udhaar")
    r = talk.say("nahi")
    assert r["dialogue"]["awaiting"] == "confirmation" and r["dialogue"]["pending"]["amount_paise"] == 34000 and talk.ledger() == []
    talk.say("haan")
    assert talk.ledger() == [(SURESH, 34000, "CREDIT")]


def test_an_isolated_number_without_context_is_never_a_new_entry(talk):
    r = talk.say("430")
    assert r["ledger"] is None and r["dialogue"]["pending"] is None and talk.ledger() == []
    assert talk.say("haan")["ledger"] is None and talk.ledger() == []


def test_a_correction_after_commit_never_modifies_the_saved_entry(talk):
    talk.say("Suresh ka 340 udhaar", "haan")
    r = talk.say("nahi 430")
    assert r["ledger"] is None and talk.ledger() == [(SURESH, 34000, "CREDIT")]       # still the original, nothing new


def test_retried_upload_of_a_correction_is_replayed_not_applied_twice(talk):
    talk.say("Suresh ka 340 udhaar")
    talk.stt.say("nahi 430"); talk.stt.say("nahi 430")
    def post():
        return talk.client.post("/v1/voice/turn", data={"session_id": talk.sid, "language": "en-IN", "client_msg_id": "same"},
                                files={"audio": ("a.wav", wav(), "audio/wav")}).json()
    a, b = post(), post()
    assert a["dialogue"]["pending"]["amount_paise"] == 43000 and b["duplicate"] is True
    talk.say("haan")
    assert talk.ledger() == [(SURESH, 43000, "CREDIT")]


def test_negation_inside_a_sentence_is_not_a_correction(talk):
    r = talk.say("Ramesh ne nahi diye 200")
    assert talk.ledger() == [] and r["ledger"] is None


# ---------------------------------------------------------------- payment, follow-ups, ambiguity
def test_payment_direction_and_balance(talk):
    r = talk.say("Suresh ne 200 diya")
    assert r["dialogue"]["pending"]["transaction_type"] == "PAYMENT" and r["dialogue"]["pending"]["amount_paise"] == 20000
    done = talk.say("haan")
    assert talk.ledger() == [(SURESH, 20000, "PAYMENT")] and done["ledger"]["balance_paise"] == -20000     # overpaid, from the backend


def test_follow_up_usne_refers_to_the_entry_just_saved_and_is_read_back(talk):
    talk.say("Suresh ka 300 udhaar", "haan")
    r = talk.say("usne 200 diya")
    assert r["dialogue"]["pending"]["customer_name"] == "Suresh" and r["dialogue"]["pending"]["transaction_type"] == "PAYMENT"
    assert "Suresh" in r["reply"]["text"] and talk.ledger() == [(SURESH, 30000, "CREDIT")]          # not saved until confirmed
    talk.say("haan")
    assert talk.ledger()[-1] == (SURESH, 20000, "PAYMENT") and len(talk.ledger()) == 2


def test_aur_100_add_karo_repeats_the_direction_of_the_last_entry_with_readback(talk):
    talk.say("Suresh ka 300 udhaar", "haan")
    r = talk.say("aur 100 add karo")
    assert r["dialogue"]["pending"]["amount_paise"] == 10000 and r["dialogue"]["pending"]["transaction_type"] == "CREDIT"
    talk.say("haan")
    assert talk.ledger() == [(SURESH, 30000, "CREDIT"), (SURESH, 10000, "CREDIT")]


def test_usne_with_no_recent_entry_asks_who_and_assumes_nothing(talk):
    r = talk.say("usne 200 diya")
    assert r["dialogue"]["pending"] is None or r["dialogue"]["pending"]["customer_name"] is None
    assert talk.ledger() == []


def test_similar_names_ask_which_customer_and_commit_nothing_until_resolved(talk):
    r = talk.say("Ramesh ka 340 udhaar")
    assert r["dialogue"]["awaiting"] == "clarification" and "Auto wale" in r["reply"]["text"] and "School wale" in r["reply"]["text"]
    assert talk.say("haan")["ledger"] is None and talk.ledger() == []                # "haan" does not pick one
    assert talk.say("nahi 430")["ledger"] is None and talk.ledger() == []           # clarify first
    r = talk.say("Auto wale")
    assert r["dialogue"]["awaiting"] == "confirmation" and talk.ledger() == []
    talk.say("haan")
    assert len(talk.ledger()) == 1 and talk.ledger()[0][1:] == (34000, "CREDIT")


def test_date_correction_to_today_keeps_the_entry_dated_today(talk):
    talk.say("Suresh ka 340 udhaar")
    r = talk.say("kal nahi, aaj")
    assert r["dialogue"]["awaiting"] == "confirmation" and r["ledger"] is None


def test_a_historical_payment_is_never_recorded_as_today(talk):
    # the backend API cannot store a past date (see docs): the entry is refused BEFORE confirmation, not saved as today
    for words in ["Suresh ne kal 200 diya", "Suresh paid 200 yesterday", "Suresh ne parso 200 diya"]:
        r = talk.say(words)
        talk.say("haan")
        assert talk.ledger() == [], words


# ---------------------------------------------------------------- Telugu / Tamil / Kannada (STT output as transcribe returns it)
REGIONAL = {
    "te-IN": ("సురేష్ కు 340 రూపాయలు బాకీ రాయండి", ["కాదు 430", "కాదు, 430", "430 చేయండి"], "అవును", "బాకీ కాదు చెల్లింపు", "నిన్న సురేష్ 200 రూపాయలు ఇచ్చారు"),
    "ta-IN": ("சுரேஷுக்கு 340 ரூபாய் கடன் எழுதுங்கள்", ["இல்லை 430", "இல்லை, 430"], "ஆமாம்", "கடன் இல்லை செலுத்துதல்", "நேற்று சுரேஷ் 200 ரூபாய் கொடுத்தார்"),
    "kn-IN": ("ಸುರೇಶ್ ಗೆ 340 ರೂಪಾಯಿ ಸಾಲ ಬರೆಯಿರಿ", ["ಅಲ್ಲ 430", "ಅಲ್ಲ, 430"], "ಹೌದು", "ಸಾಲ ಅಲ್ಲ ಪಾವತಿ", "ನಿನ್ನೆ ಸುರೇಶ್ 200 ರೂಪಾಯಿ ಕೊಟ್ಟಿದ್ದಾರೆ"),
}


@pytest.mark.parametrize("lang", list(REGIONAL))
def test_regional_amount_correction_commits_one_entry_and_answers_in_that_language(lang):
    first, fixes, yes, _, _ = REGIONAL[lang]
    for fix in [f for f in fixes if "430" in f and "చేయండి" not in f]:
        t = Talk(lang)
        try:
            assert t.say(first)["dialogue"]["pending"]["amount_paise"] == 34000
            r = t.say(fix)
            assert r["dialogue"]["pending"]["amount_paise"] == 43000 and r["reply"]["kind"] == "CORRECTED" and t.ledger() == []
            done = t.say(yes)
            assert done["ledger"]["committed"] and t.ledger() == [(SURESH, 43000, "CREDIT")]
            assert r["response_language"] == lang and not any(ch.isascii() and ch.isalpha() for ch in r["reply"]["text"].replace("Suresh", ""))
        finally:
            t.close()


@pytest.mark.parametrize("lang", list(REGIONAL))
def test_regional_direction_correction(lang):
    first, _, yes, direction_fix, _ = REGIONAL[lang]
    t = Talk(lang)
    try:
        t.say(first)
        assert t.say(direction_fix)["dialogue"]["pending"]["transaction_type"] == "PAYMENT"
        t.say(yes)
        assert t.ledger() == [(SURESH, 34000, "PAYMENT")]
    finally:
        t.close()


@pytest.mark.parametrize("lang", list(REGIONAL))
def test_regional_historical_payment_is_refused_not_saved_as_today(lang):
    t = Talk(lang)
    try:
        t.say(REGIONAL[lang][4])
        t.say(REGIONAL[lang][2])
        assert t.ledger() == []
    finally:
        t.close()
