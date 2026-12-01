# Phase 2 recognition notes and benchmark

Findings from Gnani docs (docs.gnani.ai, read this session) and real-API experiments on synthetic audio:

* REST `POST /stt/v3`: `language_code` takes `indic-auto` or 1-4 codes as HINTS (not a lock); `format` = verbatim | transcribe (model ITN:
  digits, ₹, Indian grouping) | codemix (English stays Latin, numbers stay as words) | transliterate (all Latin, numbers as words);
  `keyterms` (JSON array, max 200, Prisma v3.0), `topic` (<=1600 chars), `previous_text` (REST only, last 600 chars), `speaker_names` (1-4).
* Chosen profile (see `STT_PROFILES` in `voice_gateway/app.py`): selected language + English as hints; Hindi/English -> `transliterate`
  (names arrive in Latin and match the ledger; the extractor reads number words); Telugu/Tamil/Kannada -> `transcribe` (digits from the
  model's own ITN; native script is normalised by `intent/indic.py`). `indic-auto` is not used: with a selected language it only adds risk
  on short utterances.
* `keyterms` with the merchant's own customer names measurably helped: Telugu "వెంకటేశ్వర్లు" came back as the ledger's own spelling
  "Venkateshwarlu", split names were rejoined ("ముని యప్ప" -> "మునియప్ప"), "Muniyappan" -> "Muniyappa". `topic` showed no gain and the
  docs warn context can hurt, so it is not sent.
* Streaming (`wss://api.vachana.ai/stt/v3/stream`) returns only FINAL segment transcripts (`transcript`, `speech_start`, `processing`);
  no partial hypotheses are documented. Needs 1024-byte raw PCM16 frames at real-time cadence, headers for auth/config. See Phase 3.

Run: `.venv/bin/python -I benchmarks/phase2_stt_ledger.py` (real Gnani, spends credits). Audio is SYNTHETIC (Gnani Timbre voices): it
validates the pipeline, not accents, speed or noise. Scoring: exact amount, then customer, then direction.
