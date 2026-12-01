# Vaada Khata

**A multilingual, voice-first digital khata for India's kirana stores.**

Vaada Khata helps shopkeepers record *udhaar* (credit) and payments by speaking naturally instead of typing into a ledger. The project combines an Android application, a speech and dialogue gateway, and an authenticated ledger API.

> **Repository status:** The three components are currently kept on separate Git branches in this repository. They have been imported, but they are **not yet merged into one branch**. Follow the branch-specific setup below.

## Contents

- [Why Vaada Khata](#why-vaada-khata)
- [Product flow](#product-flow)
- [Architecture](#architecture)
- [Repository branches](#repository-branches)
- [Technology](#technology)
- [Run the Android app](#run-the-android-app)
- [Run the ledger API](#run-the-ledger-api)
- [Run the voice gateway](#run-the-voice-gateway)
- [Connect an Android phone to the services](#connect-an-android-phone-to-the-services)
- [API overview](#api-overview)
- [Safety and data integrity](#safety-and-data-integrity)
- [Testing](#testing)
- [Current limitations and next steps](#current-limitations-and-next-steps)
- [Contributing](#contributing)

## Why Vaada Khata

Many small retailers still track customer credit in paper notebooks. That makes it difficult to search old entries, calculate balances, correct mistakes, or quickly record a transaction while serving customers.

Vaada Khata is designed around the way a shopkeeper already speaks:

- “Ramesh ke 300 rupaye udhaar likho.”
- “Suresh ne 200 rupaye de diye.”
- “Ramesh ka kitna baaki hai?”

The assistant turns speech into a proposed action, asks for confirmation when needed, and relies on the ledger service—not the language model—to save and calculate financial records.

## Product flow

1. **Merchant access** — the Android app provides merchant registration/login and session handling.
2. **Language selection** — the merchant chooses a supported language.
3. **Listen** — the app can use local wake-word detection or an explicit push-to-talk interaction.
4. **Transcribe** — recorded audio is sent to the voice gateway, which uses Gnani speech recognition.
5. **Understand and clarify** — deterministic intent/dialogue logic interprets the utterance; Gemini is an optional assist when the parser is uncertain.
6. **Propose** — the dialogue layer resolves the customer and creates a pending action. It does not write a transaction merely because a model suggested one.
7. **Confirm** — the merchant confirms or cancels. The ledger API performs the authoritative write.
8. **Respond** — the gateway returns display text and ordered speech output; optional Gnani TTS audio can be played by Android.

A successful HTTP response or a spoken confirmation is not proof that a transaction was saved. The client must rely on the ledger result's committed status.

## Architecture

```text
┌────────────────────────────────────────────────────┐
│                 Android application                 │
│ Login · language · dashboard · local wake word      │
│ microphone/audio lifecycle · playback · settings   │
└───────────────────────┬────────────────────────────┘
                        │ audio + merchant session
                        ▼
┌────────────────────────────────────────────────────┐
│                 Voice gateway :8100                 │
│ Gnani STT · dialogue · intent extraction            │
│ optional Gemini assistance · optional Gnani TTS    │
└───────────────────────┬────────────────────────────┘
                        │ authenticated API requests
                        ▼
┌────────────────────────────────────────────────────┐
│                  Ledger API :8000                   │
│ Merchant auth · customers · transactions · balances│
│ pending proposals · confirmation · reversals       │
└───────────────────────┬────────────────────────────┘
                        ▼
                 SQLite database
```

**Responsibilities**

| Component | Responsibility |
|---|---|
| Android | User experience, local wake-word/audio capture, service lifecycle, network calls, and audio playback |
| Voice gateway | Speech recognition, language/dialogue handling, intent interpretation, clarification, and speech synthesis |
| Ledger API | Merchant identity, customer records, transaction persistence, balances, idempotency, and audit-safe corrections |

The voice gateway is an orchestration layer. The ledger API remains the source of truth for saved transactions and balances.

## Repository branches

Repository: [varshinid-prog/vaada-khata](https://github.com/varshinid-prog/vaada-khata)

| Branch | Component | What it contains |
|---|---|---|
| `feature/android-wakeword` | Android | Kotlin Android app, Jetpack Compose UI, wake-word/audio module, network clients |
| `import/ai-layer` | Voice/AI | FastAPI voice gateway, Gnani STT/TTS adapters, dialogue and intent packages, optional Gemini integration |
| `import/ledger-backend` | Ledger | FastAPI ledger API, merchant authentication, SQLite data layer, tests |
| `import/s-vyasa` | Older import | Earlier imported ledger snapshot; use `import/ledger-backend` for the latest ledger work |

These are separate branch snapshots, not a monorepo layout. Clone the required branch into its own working directory. Do not assume that files from one branch are present on another.

### Clone the components

```bash
git clone --branch feature/android-wakeword https://github.com/varshinid-prog/vaada-khata.git vaada-android
git clone --branch import/ledger-backend https://github.com/varshinid-prog/vaada-khata.git vaada-ledger
git clone --branch import/ai-layer https://github.com/varshinid-prog/vaada-khata.git vaada-voice
```

## Technology

| Area | Technology |
|---|---|
| Android | Kotlin, Android SDK, Jetpack Compose, Material 3 |
| Local wake word | ONNX Runtime Android and bundled ONNX models |
| Audio/network | Android audio APIs, OkHttp |
| API services | Python, FastAPI, Uvicorn, Pydantic |
| Speech recognition | Gnani Prisma STT |
| Speech synthesis | Gnani Timbre TTS (optional) |
| Language assistance | Google Gemini (optional; server-side only) |
| Ledger persistence | SQLite |
| Merchant PIN hashing | Argon2 |
| Tests | JUnit on Android; pytest for Python services |

## Run the Android app

### Prerequisites

- Android Studio with Android SDK Platform 35
- JDK 21 recommended for the current development environment (the app targets Java 17 bytecode)
- Android device or emulator, Android 8.0 / API 26 or newer
- The ledger and voice gateway services running and reachable for end-to-end voice/ledger functionality

### Build and install

From the Android branch:

```bash
./gradlew assembleDebug
./gradlew installDebug
```

The debug APK is generated at:

```text
app/build/outputs/apk/debug/app-debug.apk
```

On macOS with Homebrew OpenJDK 21, if Gradle cannot find Java:

```bash
export JAVA_HOME="$(/usr/libexec/java_home -v 21)"
```

The Android app's configured development host must be the Mac's LAN IP address when testing on a physical phone. Do not use `localhost` or `127.0.0.1` on the phone to reach services running on the Mac.

The app module defines development ports 8000 (ledger) and 8100 (voice gateway). The configured host can be overridden at build time with `-PvaadaHost=<mac-lan-ip>` or changed through the app's server settings where available.

## Run the ledger API

Use the `import/ledger-backend` branch in its own directory.

### Install dependencies

```bash
cd vaada-ledger
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

### Configure local environment

The backend reads configuration from environment variables. Start with the example file:

```bash
cp backend/.env.example backend/.env
```

Review `backend/.env` locally and set a safe development database path if desired. Do not commit this file or a real merchant database.

### Start the API

Run from the repository root:

```bash
uvicorn backend.main:app --host 0.0.0.0 --port 8000
```

Useful URLs:

- Health: `http://127.0.0.1:8000/health`
- Interactive API docs: `http://127.0.0.1:8000/docs`

The SQLite database is created/initialized by the backend. Keep the database file persistent and backed up; do not delete it as a troubleshooting step.

## Run the voice gateway

Use the `import/ai-layer` branch in its own directory.

### Install dependencies

```bash
cd vaada-voice/backend
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

### Configure credentials

The gateway loads its environment file from `backend/.env`:

```bash
cp .env.example .env
```

Set the Gnani credential required for speech recognition in this local file. Gemini and TTS configuration are optional. Refer to the comments in `backend/.env.example` and the documentation in `docs/`.

- Keep all real API keys in the server-side `.env` file.
- Never put provider keys in Android source code, build configuration, screenshots, issues, or commits.
- Gemini is an optional interpretation aid; without it, deterministic parsing/dialogue remains available.
- TTS is an optional response-audio layer; the text reply remains available if TTS is disabled or unavailable.

### Start the gateway

Run from the voice branch's `backend/` directory:

```bash
uvicorn voice_gateway.app:app --host 0.0.0.0 --port 8100
```

Useful URLs:

- Health: `http://127.0.0.1:8100/health`
- Interactive API docs: `http://127.0.0.1:8100/docs`

The gateway expects the ledger API to be reachable at the configured ledger API URL. See `docs/voice_gateway.md` and `docs/phase6_setup.md` in the AI branch for the detailed integration contract and environment options.

## Connect an Android phone to the services

1. Connect the Mac and Android phone to the same trusted Wi-Fi network.
2. Find the Mac's current LAN IP address:

   ```bash
   ipconfig getifaddr en0
   ```

3. Configure the Android app's server host to that IP address (not localhost).
4. Ensure the ledger service is listening on port 8000 and the voice gateway on port 8100.
5. Check both health endpoints from the Mac, then test connectivity from the phone.
6. Grant microphone and notification permissions when Android requests them.

The Android manifest currently permits cleartext HTTP for development. This is suitable only for a controlled local demo network. Use HTTPS and an appropriately secured deployment before exposing services beyond a trusted development network.

## API overview

The ledger API is documented interactively at `/docs`. Main route groups include:

| Area | Routes |
|---|---|
| Health | `GET /health` |
| Merchant authentication | `POST /auth/register`, `POST /auth/login`, `POST /auth/logout`, `GET /auth/me` |
| Customers | `POST /customers`, `GET /customers`, `GET /customers/lookup`, `GET /customers/{customer_id}` |
| Ledger | `POST /customers/{customer_id}/credit`, `POST /customers/{customer_id}/payment` |
| Balance/history | `GET /customers/{customer_id}/balance`, `GET /customers/{customer_id}/transactions` |
| Corrections | `POST /transactions/{transaction_id}/reverse` |
| Daily summary | `GET /summary/daily` |
| AI proposal workflow | `POST /ai/contract/propose`, `POST /ai/proposals/{proposal_id}/confirm`, `POST /ai/proposals/{proposal_id}/cancel` |

The voice gateway's primary Android endpoint is `POST /v1/voice/turn` (multipart audio upload). It also exposes health and replay routes. Read `docs/voice_gateway.md` on the AI branch for request fields, response structure, error codes, and playback rules.

## Safety and data integrity

Financial actions require stricter safeguards than ordinary chat:

- **Backend-authoritative balances:** balances are calculated from persisted ledger transactions, not generated by an AI model.
- **Explicit confirmation:** a proposal is staged before the merchant confirms it; cancellation must not create a ledger entry.
- **Merchant scoping:** authenticated ledger operations are scoped to the current merchant.
- **Idempotency:** repeated requests must not create duplicate financial entries when the same idempotency key is used.
- **Audit-safe reversals:** corrections use compensating entries so the original transaction history is retained.
- **Paise precision:** amounts are represented in integer paise in the ledger to avoid floating-point currency arithmetic.
- **Duplicate replay:** a replayed voice request must not repeat speech or execute a transaction twice.
- **Credential hygiene:** provider credentials and local databases are not source-controlled.

The gateway's documentation describes a trusted-LAN development mode. Configure and verify the intended ledger authentication mode before using the services outside a local demo environment.

## Testing

### Android

```bash
./gradlew test
./gradlew assembleDebug
```

### Ledger API

From the ledger repository root, with its virtual environment active:

```bash
python -m pytest -v
```

### Voice gateway / AI layer

From the AI repository's `backend/` directory, with its virtual environment active:

```bash
python -m pytest
```

For gateway-specific tests and manual/live provider checks, consult `docs/voice_gateway.md`, `docs/voice_tts.md`, and the benchmark README in the AI branch. Live provider tests may require credentials, network access, and a disposable test ledger. Never run live financial tests against a real merchant database.

## Current limitations and next steps

This repository is an active hackathon project, not a production-ready financial service. Before a public or commercial release:

- Integrate the three component branches into a clearly documented release branch, resolving overlapping backend paths deliberately.
- Complete physical-device tests for wake-word reliability, foreground microphone behavior, screen-off behavior, noisy-shop speech, and audio playback across supported Android versions.
- Validate the full merchant-authentication path end to end; do not rely on a trusted-LAN/no-auth gateway configuration for public deployment.
- Deploy the APIs behind HTTPS with proper network access controls, rate limits, monitoring, and secret management.
- Test recovery behavior for network loss, timeouts, duplicate submissions, and uncertain transaction outcomes.
- Review data retention, backups, privacy disclosures, and operational security before handling real customer financial data.

## Contributing

1. Work in the branch for the component you are changing.
2. Create a focused feature or fix branch rather than committing unrelated changes.
3. Run the relevant tests before opening a pull request.
4. Never commit `.env` files, API keys, local SQLite databases, build outputs, Python caches, installers, or private project notes.
5. Document API contract changes so Android, gateway, and ledger remain compatible.

For questions or bug reports, open an issue in the repository and include reproducible steps. Do not include customer data, voice recordings, access tokens, or provider credentials.

---

Built for the **Gnani Voice Hackathon** — making everyday khata management easier through natural speech.
