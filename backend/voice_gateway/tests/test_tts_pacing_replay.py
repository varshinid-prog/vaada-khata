"""Priority 4: slower default speech, supported rates only, and replay that cannot touch the ledger."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_gateway_tts import KEY, build, wav                              # noqa: E402

from voice_gateway import app as A                                        # noqa: E402
from voice_gateway import gnani_tts as T                                  # noqa: E402

BEARER = {"Authorization": "Bearer " + "t" * 40}


def post(client, **kw):
    data = {"session_id": kw.pop("sid", "r1"), "language": kw.pop("language", "en-IN"), "client_msg_id": kw.pop("mid", "m1")}
    return client.post("/v1/voice/turn", data=data, headers=kw.pop("headers", {}), files={"audio": ("a.wav", wav(), "audio/wav")}).json()


def test_default_speed_is_natural_and_slow_is_available():
    assert T.GnaniTTSConfig().speed == 1.0 and 0.8 in T.V3_SPEEDS
    client, rig, stt, provider = build()
    stt.say("Suresh ka 340 udhaar")
    post(client)
    A.app.dependency_overrides.clear()
    assert provider.calls[0]["body"]["speed"] == 1.0 and provider.calls[0]["body"]["audio_config"]["sample_rate"] == 24000


@pytest.mark.parametrize("name,rate", [("slow", 0.8), ("normal", 1.0), ("fast", 1.2)])
def test_speed_override_uses_only_provider_supported_rates(name, rate):
    client, rig, stt, provider = build()
    stt.say("Suresh ka balance kitna")
    post(client, headers={"X-Voice-Speed": name})
    A.app.dependency_overrides.clear()
    assert provider.calls[0]["body"]["speed"] == rate


def test_an_unsupported_speed_is_rejected_before_any_network_call():
    provider_calls = []
    tts = T.GnaniTTS(T.GnaniTTSConfig(enabled=True, api_key=KEY), post=lambda *a: provider_calls.append(a))
    with pytest.raises(T.TTSBadRequest):
        tts.synthesize("namaste", None, 0.9)
    assert provider_calls == []


def test_replay_repeats_the_last_reply_without_any_ledger_or_stt_activity():
    client, rig, stt, provider = build()
    stt.say("Suresh ka 340 udhaar")
    first = post(client)
    stt_calls, ledger_before, tts_before = stt.calls, len(rig.backend.committed()), len(provider.calls)
    r = client.post("/v1/voice/replay", data={"session_id": "r1"}).json()
    A.app.dependency_overrides.clear()
    assert r["reply"]["speak"] == first["reply"]["speak"] and r["audio"]["status"] == "generated"
    assert stt.calls == stt_calls and len(rig.backend.committed()) == ledger_before == 0 and len(provider.calls) == tts_before + 1


def test_replay_after_a_saved_entry_does_not_save_it_again():
    client, rig, stt, provider = build()
    stt.say("Suresh ka 340 udhaar", "haan")
    post(client, mid="m1"); post(client, mid="m2")
    assert len(rig.backend.committed()) == 1
    for _ in range(3):
        client.post("/v1/voice/replay", data={"session_id": "r1"})
    A.app.dependency_overrides.clear()
    assert len(rig.backend.committed()) == 1


def test_replay_is_scoped_to_the_merchant_that_heard_the_reply_and_unknown_sessions_fail_safely():
    from voice_gateway.app import _last_reply
    client, rig, stt, provider = build()
    stt.say("Suresh ka 340 udhaar")
    post(client, sid="mine", headers=BEARER)
    ok = client.post("/v1/voice/replay", data={"session_id": "mine"}, headers=BEARER)
    other = client.post("/v1/voice/replay", data={"session_id": "mine"}, headers={"Authorization": "Bearer " + "x" * 40})
    none = client.post("/v1/voice/replay", data={"session_id": "never-spoke"}, headers=BEARER)
    A.app.dependency_overrides.clear()
    assert ok.status_code == 200 and other.status_code == 422 and none.status_code == 422
