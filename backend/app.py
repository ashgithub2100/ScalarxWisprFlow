"""FormBol backend. Run:  .venv/Scripts/python -m uvicorn backend.app:app --host 127.0.0.1 --port 8000

Binds to localhost only (SEC-1). Session data lives in memory and is wiped on
"new citizen" or after 30 minutes idle. Audio clips are never stored, except
when REPLAY recording is explicitly on (then only transcript + ops are kept).
"""
from __future__ import annotations

import asyncio
import base64
import html
import logging
import os
import secrets
import time
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi import Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import citizen, licence, rules, scan
from .pipeline import (STT_TIMEOUT_S, ClaudeExtractor, GeminiExtractor, Pipeline, ReplayStore, RuleExtractor, SarvamSTT, SarvamTTS, StageError,
                       build_readback, load_fixtures)
from .schema import DATA_DIR, ROOT, load_adapters, load_catalog

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
log = logging.getLogger("formbol")

IDLE_WIPE_S = 30 * 60
OVERRIDE_REASONS = {"doc_tomorrow": "दस्तावेज़ कल आएगा", "verified_manually": "हाथ से जाँचा गया", "other": "अन्य"}

def _load_dotenv(path: Path = ROOT / ".env") -> None:
    """Minimal .env reader: KEY=VALUE lines; real environment variables win."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            if value.strip():
                os.environ.setdefault(key.strip(), value.strip())


_load_dotenv()
catalog = load_catalog()
guidance = citizen.load_guidance()
adapters = load_adapters(catalog)  # fails at startup if an adapter misses a field (STRUCT-1)


def _env(name: str, default: str | None = None) -> str | None:
    """Empty values count as unset (docker-compose passes KEY= for keys you didn't fill)."""
    return os.environ.get(name, "").strip() or default


def _build_pipeline() -> Pipeline:
    sarvam_key = _env("SARVAM_API_KEY")
    stt = SarvamSTT(sarvam_key, model=_env("FORMBOL_STT_MODEL", "saaras:v4"),
                    mode=_env("FORMBOL_STT_MODE", "transcribe")) if sarvam_key else None
    use = _env("FORMBOL_EXTRACTOR", "claude" if _env("ANTHROPIC_API_KEY") else "gemini" if _env("GEMINI_API_KEY") else "rules")
    extractor = (ClaudeExtractor(effort=_env("FORMBOL_LLM_EFFORT", "low")) if use == "claude"
                 else GeminiExtractor(_env("GEMINI_API_KEY"), model=_env("FORMBOL_GEMINI_MODEL")) if use == "gemini"
                 else RuleExtractor())
    tts = SarvamTTS(sarvam_key) if sarvam_key and _env("FORMBOL_READBACK_TTS", "1") == "1" else None
    replay_mode = _env("REPLAY", "0")  # 0 = off, record = save turns, 1 = serve saved turns only
    replay = ReplayStore(DATA_DIR / "fixtures" / "replay.json") if replay_mode in ("1", "record") else None
    return Pipeline(catalog, stt=stt, extractor=extractor, tts=tts, replay=replay, replay_only=replay_mode == "1")


pipeline = _build_pipeline()
sessions: dict[str, rules.Session] = {}
locks: dict[str, asyncio.Lock] = {}

app = FastAPI(title="FormBol")
ext_id = _env("FORMBOL_EXTENSION_ID")

# Hosted server for paying e-Mitra shops: every call except the free pages below needs an active
# licence key (and this computer's id, so the plan's computer limit counts it).
# With FORMBOL_LICENCES unset there is no key check, so the server only answers this same computer
# (one laptop running its own server), unless FORMBOL_OPEN=1 says it is a local demo (docker compose).
licences = licence.Licences(Path(_env("FORMBOL_LICENCES"))) if _env("FORMBOL_LICENCES") else None
open_demo = _env("FORMBOL_OPEN") == "1"
if not licences:
    log.warning("FORMBOL_LICENCES is not set: no licence check. %s", "FORMBOL_OPEN=1, anyone who can reach this "
                "server can use it." if open_demo else "Only requests from this same computer are served.")
# Free: pages, static files, health, the admin console (its own password) and the phone upload link
# (its own short-lived token, and the shop's plan is checked again). Everything else is paid, so a new
# endpoint is paid unless someone adds it here.
FREE_EXACT = {"/", "/health", "/options", "/adapters", "/admin", "/citizen", "/citizen/slip", "/demo/panel",
              "/favicon.ico", "/web", "/portal", "/ext"}
FREE_PREFIXES = ("/web/", "/portal/", "/ext/", "/admin/api/", "/p/", "/slip/")
session_keys: dict[str, str] = {}   # session id -> hash of the licence key that made it


def _free(path: str) -> bool:
    return path in FREE_EXACT or path.startswith(FREE_PREFIXES)


def _same_computer(request: Request) -> bool:
    """A call from this machine itself, not passed on by a proxy (which would hide who really sent it)."""
    host = request.client.host if request.client else ""
    proxied = any(h in request.headers for h in ("x-forwarded-for", "forwarded", "x-real-ip"))
    return host in ("127.0.0.1", "::1") and not proxied


@app.middleware("http")
async def require_licence(request: Request, call_next):
    if request.method != "OPTIONS" and not _free(request.url.path):
        if licences:
            key = request.headers.get("x-formbol-key")
            reason, seat = licences.admit(key, request.headers.get("x-formbol-device"),
                                          request.headers.get("x-formbol-seat"))
            if reason:
                return JSONResponse({"detail": reason, "licence": True}, status_code=402)
            request.state.licence_hash = licence.key_hash(key)
            response = await call_next(request)
            if seat:   # this computer's new seat token: the client sends it back from now on
                response.headers["X-FormBol-Seat"] = seat
            return response
        if not (open_demo or _same_computer(request)):
            return JSONResponse({"detail": licence.LOCKED, "licence": True}, status_code=402)
    return await call_next(request)


# Admin console (/admin): shops, their plans, keys and connected computers. Needs FORMBOL_LICENCES and
# FORMBOL_ADMIN_TOKEN; every admin call sends "Authorization: Bearer <token>".
admin_token = _env("FORMBOL_ADMIN_TOKEN")


def _admin(request: Request) -> licence.Licences:
    if not (licences and admin_token):
        raise HTTPException(503, "Admin console is off: set FORMBOL_LICENCES and FORMBOL_ADMIN_TOKEN on the server.")
    given = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    if not secrets.compare_digest(given.encode(), admin_token.encode()):
        raise HTTPException(401, "Wrong admin password.")
    return licences


class NewShop(BaseModel):
    shop: str
    until: str
    devices: int = 1


class ShopChange(BaseModel):
    shop: str | None = None
    until: str | None = None
    devices: int | None = None
    paused: bool | None = None


def _shop_call(fn, *args, **kw):
    try:
        return fn(*args, **kw)
    except KeyError:
        raise HTTPException(404, "No such shop.")
    except ValueError as e:
        raise HTTPException(400, f"Check the values: {e}")


@app.get("/admin")
def admin_page():
    return RedirectResponse("/web/admin.html")


@app.get("/admin/api/shops")
def admin_shops(request: Request):
    lic = _admin(request)
    rows = lic.shops()
    count = lambda st: sum(r["status"] == st for r in rows)
    return {"shops": rows, "online_minutes": licence.ONLINE_S // 60,
            "totals": {"shops": len(rows), "active": count("active"), "expiring": count("expiring"),
                       "expired": count("expired"), "paused": count("paused"),
                       "online": sum(r["online"] for r in rows)}}


@app.post("/admin/api/shops")
def admin_new_shop(body: NewShop, request: Request):
    if not body.shop.strip():
        raise HTTPException(400, "Shop name is empty.")
    shop_id, key = _shop_call(_admin(request).create, body.shop, body.until, body.devices)
    return {"id": shop_id, "key": key}


@app.post("/admin/api/shops/{shop_id}")
def admin_change_shop(shop_id: str, body: ShopChange, request: Request):
    _shop_call(_admin(request).update, shop_id, **body.model_dump())
    return {"ok": True}


@app.post("/admin/api/shops/{shop_id}/new-key")
def admin_new_key(shop_id: str, request: Request):
    new_id, key = _shop_call(_admin(request).rotate, shop_id)
    return {"id": new_id, "key": key}


@app.post("/admin/api/shops/{shop_id}/reset-devices")
def admin_reset_devices(shop_id: str, request: Request):
    _shop_call(_admin(request).reset_devices, shop_id)
    return {"ok": True}


app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=rf"^chrome-extension://{ext_id or '[a-p]{32}'}$",
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
    expose_headers=["X-FormBol-Seat"],
)
app.mount("/portal", StaticFiles(directory=ROOT / "portal", html=True), name="portal")
# Web demo (no extension needed): the same side panel and fill engine, run in frames of one page.
app.mount("/ext", StaticFiles(directory=ROOT / "extension"), name="ext")
app.mount("/web", StaticFiles(directory=ROOT / "web"), name="web")


def _get(session_id: str) -> rules.Session:
    now = time.time()
    for sid in [s for s, sess in sessions.items() if now - sess.last_seen > IDLE_WIPE_S]:
        sessions.pop(sid, None)
        locks.pop(sid, None)
        session_keys.pop(sid, None)
    sess = sessions.get(session_id)
    if not sess:
        raise HTTPException(404, "session not found (expired or wiped)")
    sess.touch()
    return sess


def _cat(sess: rules.Session):
    """The shared catalog, plus the read page's form while page mode is active."""
    return scan.catalog_for(catalog, sess)


def _state(sess: rules.Session) -> dict:
    return rules.state_for(_cat(sess), sess)


@app.get("/")
def root():
    return RedirectResponse("/web/index.html")


@app.get("/demo/panel", response_class=HTMLResponse)
def demo_panel():
    """The extension's side panel, with a shim in place of the chrome.* APIs (web demo)."""
    page = (ROOT / "extension" / "panel.html").read_text(encoding="utf-8")
    return page.replace('<script src="panel.js"></script>',
                        '<script src="/web/shim.js"></script><script src="/ext/panel.js"></script>')


@app.get("/health")
def health():
    return {"stt": "sarvam" if pipeline.stt else "not_configured",
            "extractor": pipeline.extractor.name,
            "readback_tts": bool(pipeline.tts),
            "replay": "serve" if pipeline.replay_only else ("record" if pipeline.replay else "off"),
            "adapters": list(adapters),
            "licence": bool(licences)}


@app.get("/options")
def options():
    """Dropdown lists for the mock portal pages (same lists the matcher uses)."""
    return {k: [{"value": o["value"], "label": o["label"], **({"parent": o["parent"]} if "parent" in o else {})}
                for o in v] for k, v in catalog.option_lists.items()}


@app.get("/adapters")
def get_adapters():
    return adapters


@app.post("/session")
def new_session(request: Request):
    sess = rules.Session()
    sessions[sess.id] = sess
    locks[sess.id] = asyncio.Lock()
    if getattr(request.state, "licence_hash", None):
        session_keys[sess.id] = request.state.licence_hash
    return _state(sess)


@app.get("/session/{sid}/state")
def get_state(sid: str):
    return _state(_get(sid))


@app.post("/session/{sid}/consent")
def give_consent(sid: str):
    sess = _get(sid)
    sess.consent = True
    sess.started_at = sess.started_at or time.time()
    return _state(sess)


@app.post("/session/{sid}/new_citizen")
def new_citizen(sid: str, request: Request):
    sessions.pop(sid, None)
    locks.pop(sid, None)
    session_keys.pop(sid, None)
    return new_session(request)


@app.post("/session/{sid}/turn")
async def turn(sid: str, audio: UploadFile | None = File(None), text: str | None = Form(None)):
    sess = _get(sid)
    if not sess.consent:
        raise HTTPException(403, "consent not given")
    if audio is None and text is None:
        raise HTTPException(400, "send audio or text")
    data = await audio.read() if audio is not None else None
    async with locks[sid]:  # EDGE-1: one turn at a time per session
        result = await pipeline.run_turn(sess, audio=data, mime=(audio.content_type if audio else "text/plain") or "audio/webm",
                                         text=text, catalog=_cat(sess))
    del data  # clips are not kept
    return {"turn": result, "state": _state(sess)}


@app.post("/session/{sid}/fixture/{n}")
async def play_fixture(sid: str, n: int):
    """OV-7: send a recorded fixture through the real pipeline (bypasses the mic)."""
    sess = _get(sid)
    if not sess.consent:
        raise HTTPException(403, "consent not given")
    fixtures = load_fixtures()
    if not 1 <= n <= len(fixtures):
        raise HTTPException(404, f"fixture {n} not found ({len(fixtures)} available)")
    fx = fixtures[n - 1]
    audio = None
    if fx.get("file") and (DATA_DIR / "fixtures" / fx["file"]).exists():
        audio = (DATA_DIR / "fixtures" / fx["file"]).read_bytes()
    async with locks[sid]:
        result = await pipeline.run_turn(sess, audio=audio, mime=fx.get("mime", "audio/webm"),
                                         text=None if audio else fx["text"], catalog=_cat(sess))
    return {"turn": result, "state": _state(sess)}


class ManualSet(BaseModel):
    field: str
    value: str


@app.post("/session/{sid}/manual_set")
def manual(sid: str, body: ManualSet):
    sess = _get(sid)
    cat = _cat(sess)
    if body.field not in cat.fields:
        raise HTTPException(400, "unknown field")
    rules.manual_set(cat, sess, body.field, body.value)
    sess.last_field = body.field
    return _state(sess)


class DocTick(BaseModel):
    doc: str
    ticked: bool


@app.post("/session/{sid}/doc")
def doc(sid: str, body: DocTick):
    sess = _get(sid)
    (sess.docs_ticked.add if body.ticked else sess.docs_ticked.discard)(body.doc)
    return _state(sess)


class Override(BaseModel):
    risk: str
    reason: str


@app.post("/session/{sid}/override")
def override(sid: str, body: Override):
    sess = _get(sid)
    if body.reason not in OVERRIDE_REASONS:
        raise HTTPException(400, f"reason must be one of {list(OVERRIDE_REASONS)}")
    open_ids = {r["id"] for r in rules.compute_risks(_cat(sess), sess, sess.active_form)}
    if body.risk not in open_ids:
        raise HTTPException(400, "no such open risk")
    sess.overrides.setdefault(sess.active_form, {})[body.risk] = body.reason
    return _state(sess)


class FormSwitch(BaseModel):
    form: str


@app.post("/session/{sid}/form")
def switch_form(sid: str, body: FormSwitch):
    sess = _get(sid)
    if body.form not in catalog.forms and not (sess.page and body.form == sess.page["form_id"]):
        raise HTTPException(400, "unknown form")
    sess.active_form = body.form
    sess.awaiting_next_form = False
    return _state(sess)


class PageField(BaseModel):
    selector: str
    label: str = ""
    name: str = ""
    type: str = "text"
    options: list[dict] = []
    required: bool = False
    value: str = ""        # what is already on the page (typed earlier or pre-filled by the portal)
    frame: str = ""        # address of the frame the field is in, when the form sits in an iframe


class PageScan(BaseModel):
    title: str = ""
    heading: str = ""
    url: str = ""
    fields: list[PageField]


@app.post("/session/{sid}/page")
async def read_page(sid: str, body: PageScan):
    """Page mode: the extension read a form off the open page; make it the active form.
    The extension reads again when the form changes (next step, a section opening), so a read
    that finds the same form changes nothing, and questions already written are kept."""
    sess = _get(sid)
    page = scan.build_page_form(catalog, body.model_dump())
    if not page["form"]["fields"]:
        raise HTTPException(422, "no fillable fields on this page")
    prev = sess.page if sess.active_form == scan.PAGE_FORM_ID else None
    if prev and prev["signature"] == page["signature"] and prev["url"] == page["url"]:
        return _state(sess)
    for f, d in page["fields"].items():
        old = (prev or {}).get("fields", {}).get(f) if f.startswith("pg_") else None
        if old and old.get("label") == d["label"] and old.get("question"):
            d["question"] = old["question"]
    english = {f: d["label"] for f, d in page["fields"].items()
               if f.startswith("pg_") and d.get("spoken") and not scan._DEVANAGARI.search(d["label"])
               and d["question"] == scan.question_for(d["label"], d["type"], page["option_lists"].get(d.get("options"), []))}
    if english and hasattr(pipeline.extractor, "questions"):
        for f, q in (await pipeline.extractor.questions(english)).items():
            page["fields"][f]["question"] = q
    async with locks[sid]:
        scan.apply_page(catalog, sess, page)
    return _state(sess)


class PageOptions(BaseModel):
    field: str
    options: list[dict]


@app.post("/session/{sid}/page_options")
def page_options(sid: str, body: PageOptions):
    """A dependent dropdown on the read page loaded new options (tehsil after district)."""
    sess = _get(sid)
    try:
        scan.update_options(catalog, sess, body.field, body.options)
    except KeyError:
        raise HTTPException(400, "unknown page field")
    return _state(sess)


# Fill from a document photo: the operator uploads a photo or PDF (Aadhaar, ration card, old certificate)
# from this computer, or from a phone through a short-lived QR link. Claude reads it; only spoken fields
# are filled (never ID numbers), through the same checks as voice. The photo is not stored or logged.
PHOTO_TYPES = {"image/jpeg", "image/png", "image/webp", "application/pdf"}
MAX_PHOTO_BYTES = 8_000_000
PHONE_LINK_S = 10 * 60
phone_links: dict[str, tuple[str, float]] = {}   # token -> (session id, expiry)


async def _read_photo(sid: str, sess: rules.Session, upload: UploadFile) -> dict:
    if not sess.consent:
        raise HTTPException(403, "consent not given")
    if not hasattr(pipeline.extractor, "read_document"):
        raise HTTPException(503, "फ़ोटो से भरने के लिए सर्वर पर Claude या Gemini की कुंजी (ANTHROPIC_API_KEY / GEMINI_API_KEY) चाहिए।")
    mime = (upload.content_type or "").split(";")[0].strip().lower()
    if mime not in PHOTO_TYPES:
        raise HTTPException(415, "सिर्फ़ फ़ोटो (JPG, PNG, WebP) या PDF भेजें।")
    data = await upload.read(MAX_PHOTO_BYTES + 1)
    if len(data) > MAX_PHOTO_BYTES:
        raise HTTPException(413, "फ़ाइल बहुत बड़ी है (8 MB तक)।")
    async with locks[sid]:
        cat = _cat(sess)
        try:
            ops = await pipeline.extractor.read_document(cat, sess.active_form, data, mime)
        except StageError as e:
            raise HTTPException(502, f"फ़ोटो नहीं पढ़ सका ({e.detail})। साफ़ फ़ोटो फिर से भेजें।")
        finally:
            del data  # the photo is not kept
        applied, rejected = rules.apply_ops(cat, sess, ops)
        sess.photos += 1
        sess.turns.append({"heard": "📷 दस्तावेज़ की फ़ोटो", "applied": applied, "rescue": None})
        sess.turns = sess.turns[-8:]
    log.info("photo form=%s applied=%s rejected=%s", sess.active_form,  # field names only, never values
             [a["field"] for a in applied], [r.get("why") for r in rejected])
    return {"applied": applied, "state": _state(sess)}


@app.post("/session/{sid}/photo")
async def photo(sid: str, file: UploadFile = File(...)):
    return await _read_photo(sid, _get(sid), file)


@app.post("/session/{sid}/phone_link")
def phone_link(sid: str, request: Request):
    """A QR the operator scans with a phone to send document photos into this session (10 minutes)."""
    sess = _get(sid)
    if not sess.consent:
        raise HTTPException(403, "consent not given")
    public = _env("FORMBOL_PUBLIC_URL")
    if not public and request.url.hostname in ("127.0.0.1", "localhost", "::1"):
        return {"url": None, "why": "फ़ोन से भेजने के लिए FormBol ऑनलाइन सर्वर पर चलना चाहिए (या FORMBOL_PUBLIC_URL सेट करें)। "
                                    "अभी इसी कंप्यूटर से फ़ोटो चुनें।"}
    import qrcode
    import qrcode.image.svg
    base = (public or str(request.base_url)).rstrip("/")
    now = time.time()
    for t in [t for t, (_, exp) in phone_links.items() if exp < now]:
        phone_links.pop(t, None)
    token = secrets.token_urlsafe(16)
    phone_links[token] = (sid, now + PHONE_LINK_S)
    url = f"{base}/p/{token}"
    svg = qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage, box_size=10).to_string(encoding="unicode")
    return {"url": url, "qr_svg_b64": base64.b64encode(svg.encode()).decode(), "expires_s": PHONE_LINK_S}


def _phone_session(token: str) -> tuple[str, rules.Session]:
    sid, exp = phone_links.get(token, ("", 0.0))
    if exp < time.time() or sid not in sessions:
        phone_links.pop(token, None)
        raise HTTPException(410, "यह लिंक बंद हो गया। कंप्यूटर पर नया QR बनाइए।")
    if licences:   # the phone sends no key: check the plan of the shop whose session this is
        reason = licences.plan_reason(session_keys.get(sid))
        if reason:
            phone_links.pop(token, None)
            raise HTTPException(402, reason)
    return sid, _get(sid)


@app.get("/p/{token}")
def phone_page(token: str):
    try:
        _phone_session(token)
    except HTTPException as e:
        return HTMLResponse(f'<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
                            f'<p style="font:18px system-ui;padding:20px">{html.escape(e.detail)}</p>', status_code=410)
    return FileResponse(ROOT / "web" / "phone.html", headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


@app.post("/p/{token}/photo")
async def phone_photo(token: str, file: UploadFile = File(...)):
    sid, sess = _phone_session(token)
    res = await _read_photo(sid, sess, file)
    cat = _cat(sess)
    filled = [cat.field(a["field"])["label"] for a in res["applied"] if a["ok"]]
    check = [cat.field(a["field"])["label"] for a in res["applied"] if not a["ok"]]
    return {"filled": filled, "check": check}  # field names only: values stay on the operator's screen


@app.post("/citizen/ask")
async def citizen_ask(audio: UploadFile | None = File(None), text: str | None = Form(None)):
    """Citizen mode: what the citizen said they need -> service, counter steps, documents, spoken reply."""
    if audio is None and not (text or "").strip():
        raise HTTPException(400, "send audio or text")
    if audio is not None:
        if not pipeline.stt:
            raise HTTPException(400, "speech to text is not configured; send text")
        data = await audio.read()
        try:
            text = await pipeline.stt.transcribe(data, audio.content_type or "audio/webm", [], STT_TIMEOUT_S)
        except StageError:
            return {"heard": "", "say": "कृपया दोबारा बोलिए।", "retry": True, "audio": None}
        finally:
            del data  # clips are not kept
    text = citizen.mask_numbers(text)
    sid = citizen.match_need(catalog, guidance, text)
    if not sid and hasattr(pipeline.extractor, "need"):
        sid = await pipeline.extractor.need(text, {k: catalog.services[k]["title"] for k in guidance["services"]
                                                   if k in catalog.services})
    out = citizen.answer(catalog, guidance, text, sid)
    out["heard"] = text
    out["audio"] = await pipeline.tts.speak(out["say"]) if pipeline.tts else None
    return out


class CitizenChecklist(BaseModel):
    service: str
    have: list[str] = []


@app.post("/citizen/checklist")
async def citizen_checklist(body: CitizenChecklist):
    """Missing-document check before the visit: what the citizen still has to bring."""
    if body.service not in guidance["services"] or body.service not in catalog.services:
        raise HTTPException(400, "unknown service")
    out = citizen.checklist(catalog, body.service, body.have)
    out["audio"] = await pipeline.tts.speak(out["say"]) if pipeline.tts else None
    return out


@app.get("/citizen/slip", response_class=HTMLResponse)
def citizen_slip(service: str, have: str = ""):
    """Take-home checklist to print or photograph."""
    if service not in guidance["services"] or service not in catalog.services:
        raise HTTPException(404, "unknown service")
    svc, g = catalog.services[service], guidance["services"][service]
    have_ids = set(have.split(","))
    steps = "".join(f"<li>{html.escape(s)}</li>" for s in g["steps"])
    docs = "".join(f"<li>{'☑' if d['id'] in have_ids else '☐ <b>अभी नहीं है</b> —'} {html.escape(d['label'])}</li>"
                   for d in svc["documents"])
    src = g.get("source")
    src_line = (f"स्रोत: {html.escape(src['title'])} ({html.escape(src['url'])}, {html.escape(src['checked'])} को देखा)"
                if src else html.escape(guidance["always"]["no_source"]))
    return f"""<!doctype html><html lang="hi"><meta charset="utf-8"><title>FormBol — साथ ले जाएँ</title>
<style>body{{font-family:system-ui,sans-serif;max-width:640px;margin:24px auto;padding:0 16px}}li{{margin:6px 0}}
@media print{{button{{display:none}}}}</style>
<h1>{html.escape(svc['title'])}</h1><h2>क्या करना है</h2><ol>{steps}</ol>
<h2>दस्तावेज़ साथ लाएँ</h2><ul>{docs}</ul><p>{src_line}</p>
<p>इस पर्ची पर आपका नाम या कोई नंबर नहीं है।</p><button onclick="print()">प्रिंट करें</button></html>"""


@app.get("/citizen")
def citizen_page():
    return RedirectResponse("/web/citizen.html")


@app.get("/session/{sid}/readback")
async def readback(sid: str):
    sess = _get(sid)
    text = build_readback(_cat(sess), sess)
    audio = await pipeline.tts.speak(text) if (pipeline.tts and text) else None
    return {"text": text, "audio_wav_b64": audio}


@app.get("/slip/{sid}", response_class=HTMLResponse)
def slip(sid: str):
    sess = _get(sid)
    st = _state(sess)
    cat = _cat(sess)
    rows = "".join(
        f"<tr><td>{html.escape(cat.field(f)['label'])}</td><td>{html.escape(v['display'])}"
        f"{'' if v['ok'] else ' ⚠'}</td></tr>"
        for f, v in st["fields"].items() if cat.field(f)["type"] != "id_number")
    docs = "".join(f"<li>{'☑' if d['ticked'] else '☐'} {html.escape(d['label'])}</li>" for d in st["documents"])
    ovr = "".join(f"<li>{html.escape(r)}: {html.escape(OVERRIDE_REASONS[why])}</li>" for r, why in st["overrides"].items())
    return f"""<!doctype html><html lang="hi"><meta charset="utf-8"><title>FormBol पर्ची</title>
<style>body{{font-family:system-ui,sans-serif;max-width:640px;margin:24px auto;padding:0 16px}}
td{{border-bottom:1px solid #ddd;padding:6px}}@media print{{button{{display:none}}}}</style>
<h1>{html.escape(st['form_title'])}</h1><p>आपने जो बताया और पुष्टि की:</p>
<table>{rows}</table><h2>दस्तावेज़</h2><ul>{docs}</ul>
{'<h2>ऑपरेटर ने छूट दी</h2><ul>' + ovr + '</ul>' if ovr else ''}
<p>जमा ऑपरेटर करेगा। पहचान संख्या इस पर्ची में नहीं छापी गई है।</p>
<button onclick="print()">प्रिंट करें</button></html>"""
