"""End-to-end check of the REAL stack (not mocks): Gnani TTS makes the speech -> gateway /v1/voice/turn -> real Gnani STT -> dialogue ->
real ledger backend (scratch database) -> real Gnani TTS reply. Only the phone microphone and speaker are not involved.

Setup (scratch services, your real data is never touched):
  s-vyasa:   DATABASE_PATH=/tmp/x.db .venv/bin/python -m uvicorn backend.main:app --port 8200
  gateway:   VAADA_LEDGER_API_URL=http://127.0.0.1:8200 VAADA_LEDGER_AUTH_MODE=passthrough VAADA_TTS_ENABLED=true \\
             VAADA_VOICE_AUTH_MODE=off .venv/bin/python -m uvicorn voice_gateway.app:app --port 8300
Run:   .venv/bin/python -I benchmarks/e2e_real_stack.py http://127.0.0.1:8200 http://127.0.0.1:8300
Spends Gnani credits. Prints categories, amounts and pass/fail only, never tokens or the key."""
import base64
import io
import sys
import time
import uuid
import wave
from pathlib import Path

import httpx
from dotenv import load_dotenv

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
load_dotenv(HERE.parent / ".env")
import os                                                                  # noqa: E402

os.environ["VAADA_TTS_ENABLED"] = "true"
from voice_gateway import gnani_tts as T                                   # noqa: E402

LEDGER, GATE = sys.argv[1], sys.argv[2]
tts = T.GnaniTTS()
results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")


def speech(text, lang="hi-en"):
    for i in range(4):
        try:
            return tts.synthesize(text, lang).audio
        except T.TTSError as e:
            if i == 3 or e.code not in ("tts_rate_limited", "tts_busy", "tts_timeout"):
                raise
            time.sleep(3)


def valid_wav(b64):
    raw = base64.b64decode(b64)
    with wave.open(io.BytesIO(raw)) as w:
        return w.getframerate(), w.getnchannels(), w.getnframes() / w.getframerate()


phone = "9" + str(uuid.uuid4().int)[:9]
reg = httpx.post(f"{LEDGER}/auth/register", json={"phone": phone, "name": "E2E Test", "shop_name": "E2E Shop", "pin": "482913"}, timeout=10).json()
tok = reg["token"]
H = {"Authorization": f"Bearer {tok}"}
for n in ("Suresh", "Ramesh Kumar", "Ramesh Patel", "Lakshmi"):
    httpx.post(f"{LEDGER}/customers", json={"name": n}, headers=H, timeout=10).raise_for_status()
sid = "e2e" + uuid.uuid4().hex[:8]
n = 0


def turn(say, lang="en-IN", tts_lang="en-IN", sid_=None, mid=None):
    global n
    n += 1
    audio = speech(say, tts_lang)
    t0 = time.monotonic()
    r = httpx.post(f"{GATE}/v1/voice/turn", headers=H, timeout=60, data={"session_id": sid_ or sid, "language": lang, "client_msg_id": mid or f"{sid}-{n}"},
                   files={"audio": ("a.wav", audio, "audio/wav")})
    ms = (time.monotonic() - t0) * 1000
    return r, r.json(), ms


def balance(name):
    cs = httpx.get(f"{LEDGER}/customers", headers=H, timeout=10).json()
    c = next(x for x in cs if x["name"] == name)
    return httpx.get(f"{LEDGER}/customers/{c['customer_id']}/balance", headers=H, timeout=10).json()["balance_paise"]


def txs(name):
    cs = httpx.get(f"{LEDGER}/customers", headers=H, timeout=10).json()
    c = next(x for x in cs if x["name"] == name)
    return [(t["type"], t["amount_paise"]) for t in httpx.get(f"{LEDGER}/customers/{c['customer_id']}/transactions", headers=H, timeout=10).json() if t["status"] == "COMMITTED"]


# 1-3: speak, see the transcript, see the reply, hear a valid reply
r, b, ms = turn("Suresh ka 340 udhaar", "hi-IN", "hi-en")
check("1 transcript returned", r.status_code == 200 and len(b["transcript"]["text"]) > 3, f"http={r.status_code} chars={len(b['transcript']['text'])} {ms:.0f}ms")
check("2 reply text present", bool(b["reply"]["text"].strip()) and b["dialogue"]["awaiting"] == "confirmation", f"kind={b['reply']['kind']}")
a = b["audio"]
ok = a["status"] == "generated"
sr = valid_wav(a["data"]) if ok else None
check("3 reply audio is a valid WAV", ok and sr[0] == 24000 and sr[1] == 1 and sr[2] > 0.5, f"{sr}")
check("3b nothing saved before confirmation", txs("Suresh") == [])
# 5: correction then confirm -> exactly one entry of 430
r, b, ms = turn("nahi 430", "hi-IN", "hi-en")
check("5a correction updates pending", b["dialogue"]["pending"]["amount_paise"] == 43000 and txs("Suresh") == [], f"pending={b['dialogue']['pending']['amount_paise']}")
r, b, ms = turn("haan", "hi-IN", "hi-en")
check("4/5 confirm saves ONE credit of 430", b["ledger"] and b["ledger"]["committed"] and txs("Suresh") == [("CREDIT", 43000)], f"ledger={txs('Suresh')}")
# 8: replay must not change the ledger
before = txs("Suresh")
rp = httpx.post(f"{GATE}/v1/voice/replay", headers=H, data={"session_id": sid}, timeout=30)
check("8 replay returns audio and adds no entry", rp.status_code == 200 and rp.json()["audio"]["status"] == "generated" and txs("Suresh") == before)
# duplicate upload of the same message id
r2 = httpx.post(f"{GATE}/v1/voice/turn", headers=H, timeout=60, data={"session_id": sid, "language": "hi-IN", "client_msg_id": f"{sid}-{n}"},
                files={"audio": ("a.wav", speech("haan", "hi-en"), "audio/wav")})
check("8b retried upload is a replay, not a second entry", r2.json().get("duplicate") is True and txs("Suresh") == before)
# 6: payment
r, b, ms = turn("Suresh ne 200 diya", "hi-IN", "hi-en")
check("6a payment direction", b["dialogue"]["pending"]["transaction_type"] == "PAYMENT" and b["dialogue"]["pending"]["amount_paise"] == 20000)
r, b, ms = turn("haan", "hi-IN", "hi-en")
check("6b payment saved, balance 230", balance("Suresh") == 23000 and ("PAYMENT", 20000) in txs("Suresh"), f"balance={balance('Suresh')}")
# 7: ambiguity
s2 = sid + "b"
r, b, ms = turn("Ramesh ka 100 udhaar", "hi-IN", "hi-en", sid_=s2)
check("7a ambiguous customer asks which one", b["dialogue"]["awaiting"] == "clarification" and txs("Ramesh Kumar") == [] and txs("Ramesh Patel") == [], b["reply"]["text"][:60])
r, b, ms = turn("haan", "hi-IN", "hi-en", sid_=s2)
check("7b 'yes' does not pick one", txs("Ramesh Kumar") == [] and txs("Ramesh Patel") == [])
# Telugu mixed command
s3 = sid + "t"
r, b, ms = turn("లక్ష్మి కు 250 రూపాయలు credit రాయండి", "te-IN", "auto", sid_=s3)
te = b["reply"]["text"]
check("D1 telugu: customer/amount/direction", b["dialogue"]["pending"]["customer_name"] == "Lakshmi" and b["dialogue"]["pending"]["amount_paise"] == 25000
      and b["dialogue"]["pending"]["transaction_type"] == "CREDIT", f"transcript={len(b['transcript']['text'])} chars")
check("D2 telugu reply is Telugu with TTS", any("ఀ" <= ch <= "౿" for ch in te) and b["audio"]["status"] == "generated" and b["response_language"] == "te-IN")
turn("అవును", "te-IN", "auto", sid_=s3)
check("D3 telugu confirm saved once", txs("Lakshmi") == [("CREDIT", 25000)], f"{txs('Lakshmi')}")
# 9: failed network is a client-visible failure; here: a bad token gives a structured, localized error
rbad = httpx.post(f"{GATE}/v1/voice/turn", headers={"Authorization": "Bearer " + "z" * 40}, timeout=30, data={"session_id": "bad1", "language": "te-IN"},
                  files={"audio": ("a.wav", speech("Suresh ka balance", "hi-en"), "audio/wav")})
check("9 bad login -> structured error with reply text (no HTTP 500)", rbad.status_code in (401, 200) and "reply" in rbad.json(), f"http={rbad.status_code}")
# ---- Katha operations: history, summary, remove (reversal), add customer
s4 = sid + "o"
r, b, ms = turn("Suresh ki entry dikhao", "hi-IN", "hi-en", sid_=s4)
check("H history from the ledger", "430" in b["reply"]["text"] and b["ledger"] is None, b["reply"]["text"][:80])
r, b, ms = turn("Aaj ka total batao", "hi-IN", "hi-en", sid_=s4)
check("S daily summary uses real backend totals", "₹680" in b["reply"]["text"] and "₹200" in b["reply"]["text"] and "₹480" in b["reply"]["text"], b["reply"]["text"][:90])   # 430+250 credit, 200 paid, 480 outstanding
before = txs("Suresh")
r, b, ms = turn("Suresh ki last entry hata do", "en-IN", "en-IN", sid_=s4)
check("R1 remove reads the entry back, changes nothing", b["reply"]["kind"] == "REMOVE_CONFIRM" and txs("Suresh") == before, b["reply"]["text"][:90])
r, b, ms = turn("haan", "en-IN", "en-IN", sid_=s4)
after_bal = balance("Suresh")
check("R2 yes reverses it (balance back, history kept)", b["reply"]["kind"] == "REMOVED" and after_bal == 43000, f"balance={after_bal}")
r, b, ms = turn("naya customer Mahesh banao", "en-IN", "en-IN", sid_=s4)
check("C1 new customer asks to confirm the name", b["reply"]["kind"] == "CUSTOMER_CONFIRM" and "Mahesh" in b["reply"]["text"])
names = lambda: [c["name"] for c in httpx.get(f"{LEDGER}/customers", headers=H, timeout=10).json()]
check("C2 not created before yes", "Mahesh" not in names())
r, b, ms = turn("yes", "en-IN", "en-IN", sid_=s4)
check("C3 created after yes", names().count("Mahesh") == 1)
print(f"\n{sum(results)}/{len(results)} checks passed")
