# FormBol — speak once, check, submit

Voice-first form filling for e-Mitra counters. The operator asks the questions,
FormBol listens to the citizen's Hindi answers, fills the portal page, and blocks
Submit (on the demo portal) when the application would likely be rejected.
Assist-only: it never logs in, never touches OTP/CAPTCHA fields and never submits.

Plan and review decisions: [docs/designs/formbol-live-demo-full-plan.md](docs/designs/formbol-live-demo-full-plan.md)

## Run it (Windows, PowerShell)

1. Backend (first time: create the environment)
   ```powershell
   python -m venv .venv
   .venv\Scripts\python -m pip install -r requirements.txt
   ```
2. Keys (optional). Copy `.env.example` to `.env` and fill `SARVAM_API_KEY` (speech) and
   `ANTHROPIC_API_KEY` (field extraction). Without them FormBol still runs: answers can be
   typed, fixtures play, and a rule-based extractor fills fields.
3. Start the server
   ```powershell
   .venv\Scripts\python -m uvicorn backend.app:app --host 127.0.0.1 --port 8000
   ```
4. Load the extension: Chrome → `chrome://extensions` → Developer mode → **Load unpacked** →
   choose the `extension` folder. Optionally copy its ID into `FORMBOL_EXTENSION_ID` in `.env`
   to lock CORS to it, and restart the server.
5. Open `http://127.0.0.1:8000/portal/caste.html`, click the FormBol toolbar icon to open the
   side panel, read the consent line, then press **Alt+Shift+M** (or the 🎙 button) to listen
   and again to stop. The first time, Chrome opens a tab to grant the microphone.

## Demo without Wi-Fi

- Debug drawer → **play fixture N** runs `data/fixtures/fixtures.json` turn N through the real
  pipeline (1-12 is the full caste-certificate script: correction beat, caste beat, documents).
- `REPLAY=record` saves each live turn's transcript and ops; `REPLAY=1` serves only saved turns.

## Tests

```powershell
.venv\Scripts\python -m pytest -q
```

## Layout

| Path | What |
|---|---|
| `data/forms.json` | Fields, Hindi questions, document rules, dropdown lists (single source of truth) |
| `data/caste.json` | **Demo subset, not authoritative** — replace with the official Rajasthan lists |
| `backend/rules.py` | Value ownership, option matching, validators, risks, next question |
| `backend/pipeline.py` | Sarvam STT → Claude (or rules) → ops; timeouts, 6 s turn deadline, replay |
| `backend/app.py` | FastAPI routes, slip page, mock portal hosting |
| `extension/` | MV3 side panel, background (all backend calls), content-script fill engine, site adapters |
| `portal/` | Mock e-Mitra pages (demo only) |

## Real portal (PORTAL-1)

Add `extension/adapters/real_portal.json` (same shape as `mock_portal.json`, with
`"block_submit": false`) once an operator gives access, add its id in `background.js`,
and grant the optional host permission when prompted. An adapter missing any field fails to load.
Day-1 checks still open: Sarvam accuracy on real voices and the `keyterms` limit, LLM bake-off
(Opus 5.5 vs Haiku 5.5), the official caste list, and the real form's fields.
