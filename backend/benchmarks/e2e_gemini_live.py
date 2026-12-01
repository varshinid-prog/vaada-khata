"""Real stack WITH real Gemini (needs GEMINI_API_KEY): free-form speech the deterministic parser cannot read. Scratch ledger. Usage: LEDGER GATE."""
import sys, time, uuid
from pathlib import Path
import httpx
from dotenv import load_dotenv
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent)); load_dotenv(HERE.parent / ".env")
import os; os.environ["VAADA_TTS_ENABLED"] = "true"
from voice_gateway import gnani_tts as T
LEDGER, GATE = sys.argv[1], sys.argv[2]
tts = T.GnaniTTS(); res = []
def speech(t, l):
    for i in range(4):
        try: return tts.synthesize(t, l).audio
        except T.TTSError: time.sleep(3)
reg = httpx.post(f"{LEDGER}/auth/register", json={"phone": "9" + str(uuid.uuid4().int)[:9], "name": "E2E Test", "shop_name": "E2E Shop", "pin": "482913"}).json()
H = {"Authorization": f"Bearer {reg['token']}"}; sid = "gm" + uuid.uuid4().hex[:6]; n = 0
for nm in ("Mahesh", "Lakshmi"): httpx.post(f"{LEDGER}/customers", json={"name": nm}, headers=H).raise_for_status()
names = lambda: [c["name"] for c in httpx.get(f"{LEDGER}/customers", headers=H).json()]
def txs(nm):
    c = next(x for x in httpx.get(f"{LEDGER}/customers", headers=H).json() if x["name"] == nm)
    return [(t["type"], t["amount_paise"]) for t in httpx.get(f"{LEDGER}/customers/{c['customer_id']}/transactions", headers=H).json() if t["status"] == "COMMITTED"]
def turn(say, lang="hi-IN", tl="hi-en"):
    global n; n += 1
    t0 = time.monotonic()
    r = httpx.post(f"{GATE}/v1/voice/turn", headers=H, timeout=60, data={"session_id": sid, "language": lang, "client_msg_id": f"{sid}{n}"}, files={"audio": ("a.wav", speech(say, tl), "audio/wav")})
    b = r.json(); b["_ms"] = (time.monotonic() - t0) * 1000; return b
def check(name, cond, d=""): res.append(bool(cond)); print("PASS" if cond else "FAIL", name, d)
b = turn("Mahesh ka 100 udhaar"); check("1 pending Mahesh 100", b["dialogue"]["pending"]["customer_name"] == "Mahesh")
b = turn("arre nahi yeh nahi, ek nayi grahak jodo Varshini")
check("2 free-form switch to creating Varshini (no keyword the parser knows)", b["reply"]["kind"] == "CUSTOMER_CONFIRM" and "Varshini" in b["reply"]["text"], f"{b['reply']['kind']} {b['_ms']:.0f}ms {b['reply']['text'][:70]}")
b = turn("haan"); check("3 Varshini created, Mahesh entry never saved", "Varshini" in names() and txs("Mahesh") == [])
b = turn("ఆ మహేష్ గారికి ఇంకో రెండు వందలు అప్పు రాసుకో", "te-IN", "auto")
p = b["dialogue"]["pending"]
check("4 messy Telugu -> Mahesh, ₹200, credit, Telugu reply", p and p["customer_name"] == "Mahesh" and p["amount_paise"] == 20000 and p["transaction_type"] == "CREDIT" and b["response_language"] == "te-IN", f"{b['_ms']:.0f}ms transcript={len(b['transcript']['text'])}c")
b = turn("అవును", "te-IN", "auto"); check("5 saved exactly once after yes", txs("Mahesh") == [("CREDIT", 20000)], f"{txs('Mahesh')}")
b = turn("Zzorro ka 500 udhaar"); turn("haan")
check("6 invented customer never created or charged", "Zzorro" not in names())
b = turn("Lakshmi ka 300 udhaar"); b = turn("sorry woh teen sau nahi tha, char sau tha bhai")
check("7 spoken correction updates the pending entry", b["dialogue"]["pending"] and b["dialogue"]["pending"]["amount_paise"] == 40000, f"{b['dialogue']['pending']['amount_paise'] if b['dialogue']['pending'] else None}")
b = turn("haan"); check("8 one entry of 400 saved", txs("Lakshmi") == [("CREDIT", 40000)], f"{txs('Lakshmi')}")
print(f"{sum(res)}/{len(res)}")
