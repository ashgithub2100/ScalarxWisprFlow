// FormBol background: the only place that talks to the backend (OV-5).
// Side panel and content scripts send messages here; every state change is
// broadcast to the panel and to open portal tabs, so refill works even while
// the side panel is closed.
const LOCAL = "http://127.0.0.1:8000";
let BACKEND = LOCAL;   // a hosted FormBol server can be set in the panel's ⚙ settings
let headers = {};      // licence key, this computer's id and its seat token, sent with every call
let seatKey = "";      // a seat token belongs to one key on one server

async function loadSettings() {
  let { server, licenceKey, deviceId } = await chrome.storage.local.get(["server", "licenceKey", "deviceId"]);
  if (!deviceId) { deviceId = crypto.randomUUID(); await chrome.storage.local.set({ deviceId }); }
  BACKEND = server || LOCAL;
  seatKey = `seat:${BACKEND}:${licenceKey || ""}`;
  const seat = (await chrome.storage.local.get(seatKey))[seatKey];
  headers = licenceKey ? { "X-FormBol-Key": licenceKey, "X-FormBol-Device": deviceId, ...(seat ? { "X-FormBol-Seat": seat } : {}) } : {};
}

// The server changes this computer's seat token every few minutes; a copy of this computer's id
// on another PC is caught because it keeps sending an old one.
async function keepSeat(r) {
  const seat = r.headers.get("X-FormBol-Seat");
  if (seat && headers["X-FormBol-Key"]) { headers["X-FormBol-Seat"] = seat; await chrome.storage.local.set({ [seatKey]: seat }); }
}
const settingsReady = loadSettings();
chrome.storage.onChanged.addListener((changes, area) => {
  if (area === "local" && (changes.server || changes.licenceKey)) {
    loadSettings();
    chrome.storage.session.remove("sid");   // sessions live on one server
  }
});
let adapters = null;

chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true }).catch(() => {});

async function loadAdapters() {
  if (adapters) return adapters;
  const ids = ["mock_portal"];  // real_portal is added when operator access arrives (PORTAL-1)
  adapters = {};
  for (const id of ids) {
    const r = await fetch(chrome.runtime.getURL(`adapters/${id}.json`));
    adapters[id] = await r.json();
  }
  return adapters;
}

function urlMatches(pattern, url) {
  const re = new RegExp("^" + pattern.replace(/[.+?^${}()|[\]\\]/g, "\\$&").replace(/\*/g, ".*") + "$");
  return re.test(url);
}

async function adapterFor(url) {
  const all = await loadAdapters();
  return Object.values(all).find((a) => a.url_patterns.some((p) => urlMatches(p, url))) || null;
}

async function sessionId() {
  const { sid } = await chrome.storage.session.get("sid");
  return sid || null;
}

async function api(path, { method = "GET", json, form } = {}) {
  await settingsReady;
  const opts = { method, headers: { ...headers } };
  if (json) { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(json); }
  if (form) opts.body = form;
  const r = await fetch(BACKEND + path, opts);
  await keepSeat(r);
  const body = await r.json().catch(() => ({}));
  if (!r.ok) throw Object.assign(new Error(body.detail || `HTTP ${r.status}`), { status: r.status, licence: !!body.licence });
  return body;
}

async function ensureSession() {
  let sid = await sessionId();
  if (sid) {
    try { return { sid, state: await api(`/session/${sid}/state`) }; } catch (e) { if (e.status !== 404) throw e; }
  }
  const state = await api("/session", { method: "POST" });
  await chrome.storage.session.set({ sid: state.session_id });
  return { sid: state.session_id, state };
}

async function pageTabs() {
  const { pageTabs: ids } = await chrome.storage.session.get("pageTabs");
  return ids || [];
}

async function broadcast(state, extra = {}) {
  chrome.runtime.sendMessage({ type: "state", state, ...extra }).catch(() => {});  // panel may be closed
  const all = await loadAdapters();
  const patterns = Object.values(all).flatMap((a) => a.url_patterns);
  const tabs = await chrome.tabs.query({ url: patterns });
  const sent = new Set();
  for (const tab of tabs) {
    const adapter = await adapterFor(tab.url);
    sent.add(tab.id);
    chrome.tabs.sendMessage(tab.id, { type: "state", state, adapter, ...extra }).catch(() => {});
  }
  for (const id of await pageTabs()) {   // tabs where the operator had FormBol read the page
    if (!sent.has(id)) chrome.tabs.sendMessage(id, { type: "state", state, adapter: null, ...extra }).catch(() => {});
  }
}

async function readPage() {
  // Page mode: read the form on the operator's current tab. The panel asked for site access first.
  const [tab] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  if (!tab || !/^https?:/.test(tab.url || "")) throw new Error("इस टैब पर कोई वेब फॉर्म नहीं है");
  await chrome.scripting.executeScript({ target: { tabId: tab.id }, files: ["content.js"] });
  const scan = await chrome.tabs.sendMessage(tab.id, { type: "scan" });
  if (!scan?.fields?.length) throw new Error("इस पेज पर भरने लायक कोई फ़ील्ड नहीं मिली");
  const { sid } = await ensureSession();
  const state = await api(`/session/${sid}/page`, { method: "POST", json: scan });
  const ids = (await pageTabs()).filter((id) => id !== tab.id);
  await chrome.storage.session.set({ pageTabs: [...ids, tab.id].slice(-5) });
  await broadcast(state);
  return { state };
}

function b64ToBlob(b64, mime) {
  const bin = atob(b64);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
  return new Blob([bytes], { type: mime });
}

async function handle(msg, sender) {
  switch (msg.type) {
    case "init": {
      const { state } = await ensureSession();
      const health = await api("/health").catch(() => null);
      return { state, health };
    }
    case "hello": {  // content script loaded (or reloaded): refill from server state
      const adapter = await adapterFor(sender.tab.url);
      if (!adapter) return { adapter: null };
      let { sid, state } = await ensureSession();
      if (msg.form && state.form !== msg.form) {
        state = await api(`/session/${sid}/form`, { method: "POST", json: { form: msg.form } });
        broadcast(state);
      }
      return { adapter, state };
    }
    case "page_mismatch":
    case "page_unknown":
      chrome.runtime.sendMessage({ type: msg.type, url: sender.tab.url }).catch(() => {});
      return {};
    case "read_page":
      return readPage();
    case "page_options": {   // a dependent dropdown on a read page loaded its options
      const { sid } = await ensureSession();
      const state = await api(`/session/${sid}/page_options`, { method: "POST", json: { field: msg.field, options: msg.options } });
      await broadcast(state);
      return {};
    }
    case "turn": {
      const { sid } = await ensureSession();
      const form = new FormData();
      if (msg.audio_b64) form.append("audio", b64ToBlob(msg.audio_b64, msg.mime), "clip.webm");
      if (msg.text != null) form.append("text", msg.text);
      const res = await api(`/session/${sid}/turn`, { method: "POST", form });
      await broadcast(res.state, { turn: res.turn });
      return res;
    }
    case "photo": {   // 📷 a document photo or PDF from this computer
      const { sid } = await ensureSession();
      const form = new FormData();
      form.append("file", b64ToBlob(msg.b64, msg.mime), "document");
      const res = await api(`/session/${sid}/photo`, { method: "POST", form });
      await broadcast(res.state);
      return res;
    }
    case "phone_link": {   // 📱 QR for sending photos from a phone
      const { sid } = await ensureSession();
      return api(`/session/${sid}/phone_link`, { method: "POST" });
    }
    case "phone_poll": {   // the phone sent a photo: fill the page with the new values
      const { state } = await ensureSession();
      if (state.photos !== msg.seen) await broadcast(state);
      return { state };
    }
    case "fixture": {
      const { sid } = await ensureSession();
      const res = await api(`/session/${sid}/fixture/${msg.n}`, { method: "POST" });
      await broadcast(res.state, { turn: res.turn });
      return res;
    }
    case "action": {  // consent, manual_set, doc, override, readback, new_citizen
      const { sid } = await ensureSession();
      const method = msg.method || "POST";
      const res = await api(`/session/${sid}/${msg.path}`, { method, json: msg.json });
      if (msg.path === "new_citizen") await chrome.storage.session.set({ sid: res.session_id });
      if (res.session_id || res.fields) await broadcast(res);
      return res;
    }
    case "slip_url": {
      const { sid } = await ensureSession();
      return { url: `${BACKEND}/slip/${sid}` };
    }
    case "open_form": {  // operator clicked a button in the panel
      const all = await loadAdapters();
      const page = all.mock_portal.forms[msg.form].page;
      const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
      const url = `${BACKEND}/portal/${page}`;
      if (tab) await chrome.tabs.update(tab.id, { url }); else await chrome.tabs.create({ url });
      return {};
    }
    default:
      throw new Error(`unknown message ${msg.type}`);
  }
}

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (msg.type === "state" || msg.type === "toggle-listen") return false;  // broadcasts, not requests
  handle(msg, sender).then(
    (res) => sendResponse({ ok: true, res }),
    (err) => sendResponse({ ok: false, error: err.message, status: err.status }),
  );
  return true;
});

chrome.commands.onCommand.addListener(async (command, tab) => {
  if (command !== "toggle-listen") return;
  // PTT-1: works only while the panel is open; otherwise the shortcut opens it.
  const delivered = await chrome.runtime.sendMessage({ type: "toggle-listen" }).then(() => true, () => false);
  if (!delivered && tab) chrome.sidePanel.open({ windowId: tab.windowId }).catch(() => {});
});
