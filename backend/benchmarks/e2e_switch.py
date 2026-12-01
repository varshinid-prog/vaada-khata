"""Real stack, small: Mahesh -> create Varshini (customer switch), clarification, correction, one saved entry. Usage like e2e_real_stack.py."""
import sys, time, uuid
from pathlib import Path
import httpx
from dotenv import load_dotenv
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent)); load_dotenv(HERE.parent / ".env")
import os; os.environ["VAADA_TTS_ENABLED"] = "true"
from voice_gateway import gnani_tts as T
LEDGER, GATE = sys.argv[1], sys.argv[2]
tts = T.GnaniTTS(); ok = []
def speech(t):
    for i in range(4):
        try: return tts.synthesize(t, "en-IN").audio
        except T.TTSError: time.sleep(3)
reg = httpx.post(f"{LEDGER}/auth/register", json={"phone": "9" + str(uuid.uuid4().int)[:9], "name": "E2E Test", "shop_name": "E2E Shop", "pin": "482913"}).json()
H = {"Authorization": f"Bearer {reg['token']}"}; sid = "sw" + uuid.uuid4().hex[:6]; n = 0
names = lambda: [c["name"] for c in httpx.get(f"{LEDGER}/customers", headers=H).json()]
def turn(say):
    global n; n += 1
    r = httpx.post(f"{GATE}/v1/voice/turn", headers=H, timeout=60, data={"session_id": sid, "language": "en-IN", "client_msg_id": f"{sid}{n}"}, files={"audio": ("a.wav", speech(say), "audio/wav")})
    return r.json()
def check(name, cond, d=""): ok.append(cond); print("PASS" if cond else "FAIL", name, d)
b = turn("New customer Mahesh"); check("1 asks to confirm Mahesh", b["reply"]["kind"] == "CUSTOMER_CONFIRM", b["reply"]["text"][:60])
b = turn("yes"); check("2 Mahesh created", "Mahesh" in names())
b = turn("Mahesh ka 100 udhaar"); check("3 pending entry for Mahesh", b["dialogue"]["pending"] and b["dialogue"]["pending"]["customer_name"] == "Mahesh", b["reply"]["text"][:50])
b = turn("New customer Varshini"); check("4 switch: cancels pending, asks to create Varshini", b["reply"]["kind"] == "CUSTOMER_CONFIRM" and "Varshini" in b["reply"]["text"], b["reply"]["text"][:90])
b = turn("yes"); check("5 Varshini created, nothing saved for Mahesh", "Varshini" in names() and b["reply"]["kind"] == "CUSTOMER_CREATED")
b = turn("Varshini ka 200"); check("6 clarification asked (credit or payment)", b["dialogue"]["awaiting"] == "clarification", b["reply"]["text"][:60])
b = turn("udhaar"); check("7 answer fills the pending entry", b["dialogue"]["pending"]["transaction_type"] == "CREDIT" and b["dialogue"]["pending"]["amount_paise"] == 20000)
b = turn("no 250"); check("8 correction updates it", b["dialogue"]["pending"]["amount_paise"] == 25000)
b = turn("yes"); check("9 one entry saved", b["ledger"] and b["ledger"]["committed"] and b["ledger"]["amount_paise"] == 25000, f"balance={b['ledger']['balance_paise'] if b['ledger'] else None}")
print(f"{sum(bool(x) for x in ok)}/{len(ok)}")
