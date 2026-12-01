"""Regression: /v1/voice/turn must never answer HTTP 500 because of a valid dialogue state, and every response field must be truthful.
Root cause found on the phone: PendingInfo.intent was a required string, but a pending request that is still waiting for a slot
(direction or customer) honestly has NO intent yet, so building the response raised a validation error -> HTTP 500 and a dead app."""
import sys
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_gateway_tts import build, wav                                   # noqa: E402

from voice_gateway import app as A                                        # noqa: E402


def turns(lang, *utterances):
    client, rig, stt, provider = build()
    sid = "c-" + uuid.uuid4().hex[:8]
    out = []
    try:
        for i, u in enumerate(utterances):
            stt.say(u)
            r = client.post("/v1/voice/turn", data={"session_id": sid, "language": lang, "client_msg_id": f"m{i}"},
                            files={"audio": ("a.wav", wav(), "audio/wav")})
            out.append((r.status_code, r.json()))
    finally:
        A.app.dependency_overrides.clear()
    return out, rig


@pytest.mark.parametrize("lang", [None, "en-IN", "hi-IN", "te-IN", "ta-IN", "kn-IN"])
@pytest.mark.parametrize("first", ["Suresh ka 300", "Suresh 300", "300 rupaye Suresh", "Ramesh ka 300", "ka udhaar", "Suresh ka udhaar"])
def test_a_request_still_waiting_for_a_slot_is_a_normal_200_with_no_intent_yet(lang, first):
    (status, body), = turns(lang, first)[0]
    assert status == 200, body
    assert body["reply"]["text"].strip() and body["dialogue"]["awaiting"] in ("clarification", "confirmation", None)


def test_pending_without_intent_reports_null_intent_not_an_invented_one():
    (status, body), = turns("en-IN", "Suresh ka 300")[0]
    p = body["dialogue"]["pending"]
    assert status == 200 and p["intent"] is None and p["customer_name"] == "Suresh" and p["amount_paise"] == 30000 and "DIRECTION" in p["needs"]


def test_answering_the_direction_question_completes_the_same_entry_and_saves_it_once():
    out, rig = turns("en-IN", "Suresh ka 300", "udhaar", "haan")
    assert [s for s, _ in out] == [200, 200, 200]
    assert out[1][1]["dialogue"]["pending"]["intent"] == "ADD_CREDIT" and out[1][1]["dialogue"]["awaiting"] == "confirmation"
    assert out[2][1]["ledger"]["committed"] is True
    assert [(c["amount_paise"], c["type"]) for c in rig.backend.committed()] == [(30000, "CREDIT")]


def test_an_unexpected_server_error_is_a_structured_envelope_not_a_bare_500(monkeypatch):
    client, rig, stt, provider = build()
    stt.say("Suresh ka 300 udhaar")
    monkeypatch.setattr(A, "_dialogue_view", lambda r: (_ for _ in ()).throw(RuntimeError("boom")))
    from fastapi.testclient import TestClient
    client = TestClient(A.app, raise_server_exceptions=False)
    try:
        r = client.post("/v1/voice/turn", data={"session_id": "e1", "language": "en-IN"}, files={"audio": ("a.wav", wav(), "audio/wav")})
    finally:
        A.app.dependency_overrides.clear()
    body = r.json()
    assert r.status_code == 500 and body["status"] == "error" and body["error"]["code"] == "INTERNAL" and body["reply"]["text"].strip()
    assert "boom" not in r.text                                         # nothing internal leaks


PHRASES = ["Suresh ka 300 udhaar", "Suresh ka 300", "300", "udhaar", "payment", "haan", "nahi", "nahi 430", "430", "Suresh nahi Lakshmi", "credit nahi payment",
           "Ramesh ka 200", "Auto wale", "School wale", "rehne do", "Suresh ka balance kitna", "usne 200 diya", "aur 100 add karo", "kal 200 diya",
           "Suresh ne kal 200 diya", "yes", "no", "cancel", "ok", "Lakshmi ne 50 diye", "total kitna", "aaj kitna udhaar gaya", "hello", "..", "ka",
           "ke liye", "Zzz ka 100 udhaar", "Suresh Suresh 300 300", "Suresh ka 3 40", "1000000000 udhaar Suresh", "Suresh ka minus 300",
           "సురేష్ కు 340 బాకీ", "అవును", "కాదు 430", "சுரேஷுக்கு 340 கடன்", "ஆமாம்", "ಸುರೇಶ್ ಗೆ 340 ಸಾಲ", "ಹೌದು"]


@pytest.mark.parametrize("lang", ["en-IN", "hi-IN", "te-IN", "ta-IN", "kn-IN"])
def test_random_conversations_never_produce_an_unstructured_failure_or_an_empty_reply(lang):
    import random
    rng = random.Random(7)
    client, rig, stt, provider = build()
    try:
        for conv in range(25):
            sid = f"f-{lang}-{conv}"
            for t in range(rng.randint(1, 6)):
                stt.say(rng.choice(PHRASES))
                r = client.post("/v1/voice/turn", data={"session_id": sid, "language": lang, "client_msg_id": f"{sid}-{t}"},
                                files={"audio": ("a.wav", wav(), "audio/wav")})
                body = r.json()
                assert r.status_code == 200, (r.status_code, body)
                assert body["reply"]["text"].strip() and body["reply"]["speak"], body
                assert body["status"] in ("ok", "unclear")
        txs = [(c["customer_id"], c["amount_paise"], c["type"]) for c in rig.backend.committed()]
        assert all(a > 0 for _, a, _ in txs)
    finally:
        A.app.dependency_overrides.clear()
