# FormBol: speak once, check, submit

Voice-first form filling for e-Mitra counters in Rajasthan. The operator asks the questions,
FormBol listens to the citizen's Hindi answers, fills the portal page, and blocks Submit
(on the demo portal) when the application would likely be rejected, for example a missing
father's caste certificate for an SC applicant.

Assist-only: it never logs in, never touches OTP/CAPTCHA fields and never submits.
The portal in this repo is a **mock**, nothing is sent to any government site.

Plan and design decisions: [docs/designs/formbol-live-demo-full-plan.md](docs/designs/formbol-live-demo-full-plan.md)

## How it works

```
Chrome side panel (mic / typed answer)
        │  audio or text
        ▼
FastAPI backend on 127.0.0.1:8000
  1. Speech to text ......... Sarvam Saaras (SARVAM_API_KEY), or Chrome's built-in
                              recognition in the panel when no key is set
                              (skipped for typed answers)
  2. Answer to field values . Claude (ANTHROPIC_API_KEY) or the offline rule-based extractor
  3. Checks ................. caste/district matching, date/mobile validators, document risks
        │  field values + risks
        ▼
Content script fills the mock e-Mitra page and disables Submit while a risk is open,
or fills any other application page after the operator presses 📄 (page mode, below)
```

## About Wispr Flow

FormBol does **not** call the Wispr Flow API. Wispr's API is only offered to organisation
accounts, so speech-to-text uses **Sarvam** (an Indian speech API with strong Hindi support).
Adding a Wispr key to `.env` changes nothing.

Live voice works **without any key**: when `SARVAM_API_KEY` is not set, the side panel uses
Chrome's built-in Hindi speech recognition (needs internet; Chrome sends the audio to Google).
A Sarvam key (sign up at https://dashboard.sarvam.ai) switches to Sarvam, which is tuned for
Indian names and code-mixed Hindi.

## Run with Docker (one command, no keys)

```bash
git clone https://github.com/ashgithub2100/ScalarxWisprFlow
cd ScalarxWisprFlow
docker compose up --build
```

Open **http://localhost:8000** in Chrome. It shows the web demo: the mock e-Mitra form on the
left and the FormBol panel on the right, so no extension install is needed.

1. Click **सहमति मिली — शुरू करें** (consent given, start).
2. Answer by voice (🎙 or Alt+Shift+M), by typing, or open the debug drawer at the bottom of
   the panel and press **play fixture N** for N = 1 to 12 to run the scripted demo.

No `.env` is needed. Optional keys go in a `.env` next to `docker-compose.yml`
(copy `.env.example`); without them the app shows which features are off.
The microphone only works on `localhost` or https, so open it as `localhost`, not by IP.

## Quick start without Docker

Needs Python 3.10+ (tested on 3.14) and Google Chrome.

**1. Install**

Windows (PowerShell):
```powershell
git clone https://github.com/ashgithub2100/ScalarxWisprFlow
cd ScalarxWisprFlow
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```

macOS / Linux:
```bash
git clone https://github.com/ashgithub2100/ScalarxWisprFlow
cd ScalarxWisprFlow
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

**2. Keys (optional)**

Copy `.env.example` to `.env` and fill in what you have:

| Key | What it turns on | Without it |
|---|---|---|
| `SARVAM_API_KEY` | Sarvam speech-to-text and the spoken read-back | Voice still works through Chrome's built-in recognition; read-back shows text |
| `ANTHROPIC_API_KEY` | Claude reads free-form answers ("पिता का नाम रमेश नहीं, रामेश्वर") and document photos | The offline rule-based extractor does it (handles the demo script; whole sentences land in the box) |
| `GEMINI_API_KEY` | Used instead of Claude when `ANTHROPIC_API_KEY` is not set: Google's Gemini reads answers and photos. Model: `FORMBOL_GEMINI_MODEL` (default `gemini-3.5-flash-lite`, about 1 s an answer) | As above |

The side panel's consent text names whichever service is in use (Sarvam or Chrome for voice, Claude or Gemini
for answers and photos), so the citizen hears where their words go. `FORMBOL_EXTRACTOR=claude|gemini|rules` forces one.

With **no keys at all** the full demo still works: voice (Chrome recognition), typed answers
and the 12-step fixture script all go through the same pipeline.

**3. Start the server**

```powershell
.venv\Scripts\python -m uvicorn backend.app:app --host 127.0.0.1 --port 8000
```
(macOS / Linux: `.venv/bin/python -m uvicorn backend.app:app --host 127.0.0.1 --port 8000`)

Check http://127.0.0.1:8000/health. It shows which speech and extractor are active.
http://127.0.0.1:8000 opens the web demo (same as Docker). Steps 4-5 are the extension
version, which fills the page in a normal tab the way an operator would use it.

**4. Load the Chrome extension**

`chrome://extensions` → turn on **Developer mode** → **Load unpacked** → choose the `extension`
folder of this repo.

**5. Try it**

1. Open http://127.0.0.1:8000/portal/caste.html (mock caste certificate form).
2. Click the FormBol toolbar icon (pin it from the puzzle-piece menu) to open the side panel.
3. Click **सहमति मिली — शुरू करें** (consent given, start).
4. Answer the question shown in the panel:
   - **Voice**: press **Alt+Shift+M** or 🎙, speak in Hindi, press again to stop. The first
     time, Chrome opens a tab: click **अनुमति दें** to grant the microphone, close it, press 🎙 again.
     Without a Sarvam key the panel shows what it hears live while you speak.
   - **Typed**: type the answer in the box (e.g. `सुनीता मेघवाल`) and press भेजें.
   - **Scripted demo**: open the debug drawer at the bottom and press **play fixture N**
     for N = 1 to 12.

What to look for in the 12-step script:
- Step 3 says "पिता का नाम रमेश नहीं, रामेश्वर": only the father's name is corrected.
- Step 7 says "मेघवाड़": FormBol asks to confirm **मेघवाल** instead of guessing.
- After step 12 the panel lists missing documents with the reason chain
  (मेघवाड़ → मेघवाल → SC → पिता का जाति प्रमाण पत्र) and the page's Submit stays disabled
  until the documents are ticked or the operator overrides with a reason.
- Typing a field on the page yourself marks it blue: the operator's value always wins over voice.
- **पर्ची** opens a printable slip for the citizen; **नया नागरिक** wipes the session.

## Demo without Wi-Fi

- `REPLAY=record` in `.env` saves each live turn's transcript and field values;
  `REPLAY=1` then serves only those saved turns, with no network calls.
- The fixture script (`data/fixtures/fixtures.json`) never needs the network.

## Tests

```powershell
.venv\Scripts\python -m pytest -q
```

## Troubleshooting

| Symptom | Fix |
|---|---|
| Panel says the server is not running | Start step 3; the extension only talks to `127.0.0.1:8000` |
| Panel says `SARVAM_API_KEY सेट नहीं — Chrome की आवाज़ पहचान से सुनेगा` | Expected without a key: voice uses Chrome's recognition |
| `इंटरनेट चाहिए` after speaking | Chrome's recognition is online-only: connect, or type answers / play fixtures |
| Page does not fill | Use `127.0.0.1:8000/portal/...` or `localhost:8000/portal/...`, then reload the page after loading the extension |
| Alt+Shift+M does nothing | The side panel must be open; check `chrome://extensions/shortcuts` for a clash |
| Mic tab never appeared | Click 🎙 once; allow the microphone in the tab that opens, then close it |

## Layout

| Path | What |
|---|---|
| `data/forms.json` | Fields, Hindi questions, document rules, dropdown lists (single source of truth) |
| `data/guidance.json` | Citizen-mode steps and sources per service (3 of 5 still demo text) |
| `data/caste.json` | **Demo subset, not authoritative**: replace with the official Rajasthan lists |
| `backend/rules.py` | Value ownership, option matching, validators, risks, next question |
| `backend/pipeline.py` | Sarvam STT → Claude (or rules) → field values; timeouts, 6 s turn deadline, replay |
| `backend/app.py` | FastAPI routes, slip page, mock portal hosting |
| `backend/citizen.py` | Citizen mode: need matching, spoken steps, missing-document check, number masking |
| `web/admin.html` | Admin console for shops, plans, keys and connected computers |
| `web/phone.html` | Phone page behind the 📱 QR: take or pick a document photo for the open citizen |
| `backend/licence.py` | Licence keys for a hosted server: check, issue, renew |
| `backend/bench.py` | Citizen-mode test bench (`data/bench/`) |
| `backend/scan.py` | Page mode: turns the fields read off any form page into questions FormBol can ask and fill |
| `extension/` | MV3 side panel, background (all backend calls), content-script fill engine, site adapters |
| `portal/` | Mock pages (demo only): caste and income (hand-mapped), domicile, old age pension, scholarship and ration card with an iframe and custom widgets (page mode) |
| `web/` | Web demo at `/`: runs the extension's panel and fill engine in two frames, with a shim for the `chrome.*` APIs |
| `Dockerfile`, `docker-compose.yml` | One-command start on port 8000; `.github/workflows/docker.yml` checks it on every push |

## Privacy

- Run directly, the server binds to `127.0.0.1` only (in Docker it listens inside the container
  and is published on port 8000); sessions live in memory and are wiped on "नया नागरिक"
  or after 30 minutes idle.
- Audio is never stored by FormBol. It goes to Sarvam when a key is set, otherwise to Google
  through Chrome's recognition; the consent line read to the citizen names which one. ID numbers (Aadhaar / Jan Aadhaar) are never filled by voice or read aloud.
- Document photos go to Anthropic to be read and are never stored by FormBol; ID numbers are not taken from them.
- API keys stay in `.env` on the laptop, never in the extension.

## Any application page (page mode)

FormBol no longer needs a hand-written adapter for every form. On a page it has no map for,
it reads the form itself, then fills it from what the operator or citizen says, types, or shows
in a document photo (📷 / 📱):

1. The first time, the operator presses **📄 इस पेज का फॉर्म पढ़ें** and Chrome asks once for
   permission to read pages (the extension's optional host permission).
2. From then on, while the side panel is open, a form is read **by itself** when its page loads or
   the operator switches to its tab (two or more fields; never on a hand-mapped page). 📄 still reads on demand.
3. The extension reads every frame of the tab: each field's label (from `<label>`, aria,
   table cell, legend or placeholder), its type, dropdown and radio options, and whether it is required.
   It also reads:
   - forms inside **iframes** (each field is filled in the frame it was read in);
   - fields inside **web components** (open shadow DOM);
   - **custom dropdowns** (`role="combobox"` / listbox): FormBol opens the list and clicks the option
     that matches the answer;
   - **type-ahead boxes**: it types the answer and picks the matching suggestion;
   - **select2 / chosen / bootstrap-select** boxes (the hidden `<select>` behind them);
   - **rich-text boxes** (`contenteditable`).
4. `backend/scan.py` matches fields FormBol already knows (name, father's name, date of birth,
   district...) so their Hindi questions and checks carry over, writes a Hindi question for the
   rest, uses the page's own dropdown values, and picks a document checklist when the page
   title names a known service. With `ANTHROPIC_API_KEY` set, Claude improves the questions for English labels.
5. Answers are filled as they come. Dropdowns that load later (tehsil after district) are re-read.
6. When the form **changes** (Next to step 2, a section opens, another page of a single-page app,
   a frame is added) it is read again by itself. Answers already given are kept: fields FormBol
   has no name for get an id from their label, so the same field keeps its answer across reads,
   and Hindi questions already written are not asked of Claude again.

What page mode never does: read or fill passwords, OTP, CAPTCHA or login fields; file uploads;
tick boxes (declarations stay with the operator); ID and bank numbers, ration card number included
(shown, typed by the operator); press Submit or any other button; or move to another page.
Not covered: closed shadow roots, frames from a site the operator hasn't allowed, and canvas-drawn forms.
A chosen-style box may keep showing its old text although the real `<select>` behind it has the new value.

Try it in the web demo: pick **मूल निवास**, **Old Age Pension**, **छात्रवृत्ति** or **Ration card**
above the portal; the panel reads it by itself. The first three mock pages are built in different
styles (table layout with generated ids, English labels with coded values, placeholder-only fields).
**Ration card** (`portal/anyform.html`) has two steps on one page, a web component, a custom dropdown,
a select2-style box, a type-ahead box, a rich-text address and family details inside an iframe.

On a real portal: sign in yourself as usual and open the application form with the side panel open.
Real portals have not been tested yet. Still open: Sarvam accuracy on real kiosk voices,
the official caste list, and each real portal's quirks.

## Several fields in one answer

The operator (or citizen) can say several fields at once, and correct one on the way:
"नाम सुनीता है, पिता का नाम रमेश नहीं, रामेश्वर है, मोबाइल 9876543210 और गाँव खेड़ापा".
Each field named is filled; "X नहीं, Y" replaces the value. Every value still goes through the
same checks (mobile digits, dropdown values, date format), and typing in a box always wins.
ID numbers are still never taken by voice.

## Correcting a field

A correction fixes the field you mean, never the next empty one. Any of these work, by voice or
typed in the panel's box:
- "रमेश नहीं, रामेश्वर": the field that holds रमेश (no need to name it).
- "पिता का नाम रामेश्वर" or "नाम सुनीता शर्मा": naming a field that already has a value replaces it,
  even one the operator typed.
- "गलत, कमला देवी", "नाम ठीक करो सुनीता शर्मा", "नहीं, कमला देवी": with no field named, the field
  filled last.

A value with no field name and no correction word ("सुनीता शर्मा" alone) still answers the question
being asked. When FormBol reads a page (📄), values already on it count as the operator's, so it
doesn't ask for them again; ID and bank numbers on the page are never read.

## Fill from a document photo

The operator can fill the form from the citizen's documents instead of asking (Aadhaar, Jan Aadhaar,
ration card, an old certificate). Needs `ANTHROPIC_API_KEY` or `GEMINI_API_KEY`; Claude or Gemini reads the photo.

- **📷 फ़ोटो से भरें** in the side panel: pick a photo (JPG, PNG, WebP) or a PDF from this computer.
- **📱 फ़ोन से फ़ोटो**: shows a QR. The operator scans it with a phone, takes the photo there,
  and the fields fill on the computer. The link works for 10 minutes and only for this citizen
  ("नया नागरिक" stops it). The phone has to reach the server, so this works on a hosted server;
  on a laptop server set `FORMBOL_PUBLIC_URL` to an address the phone can open.

Only the fields a citizen could say are filled, through the same checks as voice; a value the
operator typed is kept. ID and bank numbers are never taken from a photo. Each photo shows in
the panel's conversation list as "📷 दस्तावेज़ की फ़ोटो" with the values it filled, for the operator
to confirm with the citizen. Photos are shrunk to 1600 px in the browser, sent to Anthropic to be read,
and never stored or logged by FormBol (logs keep field names only). The phone page is told
field names, not values.

## Citizen mode (`/citizen`)

A page the citizen can talk to at the kiosk, before the operator starts a form:

- **Ask by voice or text** what they need ("बुढ़ापे की पेंशन चाहिए"). FormBol answers out loud:
  the counter steps and the documents to bring (Sarvam voice when a key is set, otherwise the browser's Hindi voice).
- **Source or refusal.** Each service in `data/guidance.json` has a `source` field. While it is empty,
  FormBol says the list has not been checked and to confirm with the operator. Questions about
  amounts, deadlines, eligibility or status always get "इसकी पक्की जानकारी मेरे पास नहीं है".
- **What's missing.** The citizen ticks the documents they have; FormBol says what is still missing
  and prints a take-home slip with no name or number on it.
- **Hand-off.** After two misses (need not understood, or voice not heard) it shows "संचालक से बात करें".
- **No numbers kept.** Any run of 8+ digits in what the citizen says is masked before matching.

Sources so far: the old age pension and scholarship document lists come from the government's
myScheme pages (Mukhyamantri Vriddhjan Samman Pension Yojana, Chief Minister Higher Education
Scholarship Scheme), checked Dec 11, 2026 and translated to Hindi by the team. Caste, income and
domicile certificates are still **demo text**: FormBol says so out loud until a department page is added.

**Test bench:** `python -m backend.bench` runs the phrases in `data/bench/citizen_needs.json`
(Hindi, Hinglish, Rajasthani-style, and needs FormBol should hand to a person) and prints accuracy
and misses; add `--llm` to include Claude's fallback. The test suite fails if any phrase is matched
to the wrong service. The phrases were written by the team: add real ones heard at the counter.

**Page reader check:** `web/reader-test.html` runs the extension's page reader on the three page-mode
mock forms in any browser and shows a pass/fail table.

## Hosted server for e-Mitra shops (monthly plan)

By default each laptop runs its own server with your API keys. To sell FormBol as a monthly plan,
run one server yourself (in India) and give each shop a licence key:

1. Deploy the Docker image behind HTTPS, with `SARVAM_API_KEY`, `ANTHROPIC_API_KEY` and
   `FORMBOL_LICENCES=/data/licences.json` set.
2. Issue a key: `python -m backend.licence new "Ram e-Mitra, Jodhpur" --until 2027-01-31 --devices 2 --file /data/licences.json`.
   The key is printed once; the file keeps only its hash. Renew with
   `python -m backend.licence renew "Ram e-Mitra, Jodhpur" --until 2027-02-28 --file /data/licences.json` (no restart needed).
3. The operator opens **⚙ सर्वर और लाइसेंस** in the side panel, enters the server's `https://` address
   and the key. Citizen mode on a hosted server is opened once as `/citizen?key=<key>`.

With `FORMBOL_LICENCES` set, every call needs an active key and the computer's id, except the free
pages (the web pages and static files, `/health`, `/options`, `/adapters`, `/citizen/slip`, the admin
console behind its own password, and the phone upload link, which checks the shop's plan again).
A new endpoint is paid unless it is added to the free list in `backend/app.py`. An expired or paused
plan, a wrong key, a missing computer id or more computers than the plan allows gets a Hindi message
in the panel, also in a session that was already open.

Computers bound to a key are kept in the licence file (as hashes), so a restart does not free them.
Each bound computer also gets a seat token that the server changes every 5 minutes. A computer id
copied onto another PC is stopped at once if only the id was copied, and within about 5 minutes of
both PCs being used if the whole browser profile was copied; the admin console then shows the shop's
place as stopped, and **Reset computers** lets the real computer bind again. It cannot catch a copy
that is only ever used while the original is switched off (that is still one computer at a time).
Run the server as one process (uvicorn's default; no `--workers`), and change shops from the admin
console rather than the command line while the server runs, so seat updates are not overwritten.
Shops need the updated extension: an older one never sends its seat token and is stopped after 10 minutes.

Without `FORMBOL_LICENCES` there is no key check, so the server only answers requests from the same
computer (not passed through a proxy). `FORMBOL_OPEN=1` opens it to anyone as a local demo;
`docker compose` sets this, the plain Docker image does not. Never run a shop server without
`FORMBOL_LICENCES`.
Payments (for example Razorpay or Cashfree subscriptions) are not built in: renew a shop's date when
its payment arrives. The offline rules mode still works on a laptop without any key.

### Admin console (/admin)

Set `FORMBOL_ADMIN_TOKEN` (a long password) next to `FORMBOL_LICENCES`, then open `https://<server>/admin`.
The console shows every shop with its plan status, days left, computers allowed, computers connected in
the last 10 minutes and when it was last active. From there you can add a shop (its key is shown once),
add 30 days or change dates and computer limits, pause or resume a plan, give a shop a new key (the old
one stops at once) and reset its computer count. Keys are kept only as hashes, so a lost key is replaced,
not shown again. Bound computers are kept across restarts; the "connected now" count lives in memory. Use the
console only over HTTPS, since the admin password travels with every request.

## License

MIT, see [LICENSE](LICENSE). `data/caste.json` is a demo subset, not an official government list.
