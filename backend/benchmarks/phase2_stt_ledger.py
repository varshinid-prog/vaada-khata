"""Repeatable Phase-2 benchmark: speech -> Gnani STT (the gateway's real recognition profile + customer keyterms) -> number/intent layer.

Run from backend/:   .venv/bin/python benchmarks/phase2_stt_ledger.py [cases.json]
Uses the REAL Gnani API (credits) and the key from .env. The audio is SYNTHETIC (Gnani Timbre voices reading the case text), so it
measures the recognition + parsing pipeline, NOT real shop speech, accents or noise. Scores amount first, then customer, then
direction; transcript similarity is reported but never counts. Writes nothing but stdout (no audio or transcripts are stored)."""
import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from dotenv import load_dotenv                                           # noqa: E402

load_dotenv(HERE.parent / ".env")
os.environ["VAADA_TTS_ENABLED"] = "true"
from intent import extract_intent                                        # noqa: E402
from intent.indic import normalize                                       # noqa: E402
from voice_gateway import gnani_stt as G, gnani_tts as T                 # noqa: E402
from voice_gateway.app import STT_PROFILES                               # noqa: E402

KNOWN = [{"id": i, "name": n, "aliases": []} for i, n in enumerate(["Ramesh", "Suresh", "Lakshmi", "Venkateshwarlu", "Muniyappa"], 1)]
DIRECTION = {"ADD_CREDIT": "CREDIT", "RECORD_PAYMENT": "PAYMENT"}


def retry(fn, tries=4):
    """The provider allows one active request at a time and sometimes times out: wait and retry, then give up (a miss, not a pass)."""
    for i in range(tries):
        try:
            return fn()
        except Exception as e:
            if i == tries - 1 or getattr(e, "code", "") not in ("tts_rate_limited", "STT_RATE_LIMITED", "STT_TIMEOUT", "tts_timeout", "tts_busy"):
                raise
            time.sleep(3 * (i + 1))


def main(path):
    cases = json.loads(Path(path).read_text(encoding="utf-8"))
    tts, stt = T.GnaniTTS(), G.GnaniSTT()
    rows, lat = [], []
    for c in cases:
        try:
            audio = retry(lambda: tts.synthesize(c["say"], c["tts"])).audio
        except Exception as e:
            rows.append((c["id"], False, False, False, f"TTS FAIL {getattr(e, 'code', type(e).__name__)}", ""))
            continue
        hints, fmt = STT_PROFILES[c["lang"]]
        t0 = time.monotonic()
        try:
            heard = retry(lambda: stt.transcribe(audio, "a.wav", "audio/wav", hints, fmt, keyterms=[k["name"] for k in KNOWN])).text
        except Exception as e:                                           # provider failure counts as a miss, never as a pass
            rows.append((c["id"], False, False, False, f"STT FAIL {getattr(e, 'code', type(e).__name__)}", ""))
            continue
        ms = (time.monotonic() - t0) * 1000
        lat.append(ms)
        r = extract_intent(normalize(heard, c["lang"]), known_customers=KNOWN)
        amount_ok = r.amount_paise == c["paise"] if c["intent"] != "GET_BALANCE" else True
        cust_ok = r.customer_name == c["customer"] and len(r.customer_candidates or []) == 1
        dir_ok = r.intent == c["intent"]
        rows.append((c["id"], amount_ok, cust_ok, dir_ok, heard, f"{r.intent}/{r.amount_paise}/{r.customer_name} {ms:.0f}ms"))
    print(f"{'case':20} amt cust dir  heard  ->  parsed")
    for id_, a, cu, d, heard, parsed in rows:
        print(f"{id_:20} {'OK ' if a else 'BAD'} {'OK  ' if cu else 'BAD '} {'OK ' if d else 'BAD'}  {heard}  ->  {parsed}")
    n = len(rows)
    full = sum(1 for r in rows if r[1] and r[2] and r[3])
    print(f"\nexact amount {sum(r[1] for r in rows)}/{n} | customer {sum(r[2] for r in rows)}/{n} | direction {sum(r[3] for r in rows)}/{n} | all three {full}/{n}")
    if lat:
        lat.sort()
        print(f"STT latency ms: median {lat[len(lat)//2]:.0f}  p95 {lat[int(len(lat)*0.95)-1]:.0f}  (n={len(lat)}, synthetic audio)")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else HERE / "cases_phase2.json")
