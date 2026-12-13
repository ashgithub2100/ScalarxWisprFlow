// Web demo bus: does extension/background.js's job for the two frames of this page
// (side panel on the right, mock portal on the left). Same messages, same backend calls,
// but same-origin, so no extension install is needed.
(() => {
  const listeners = new Map();   // frame window -> [onMessage listeners]
  let sid = null;
  let creating = null;
  let adapter = null;
  const portal = () => document.getElementById("portal");
  const panel = () => document.getElementById("panel");

  try { sid = sessionStorage.getItem("formbol_sid"); } catch (e) { /* storage blocked: session lives in memory */ }
  function setSid(id) {
    sid = id;
    try { sessionStorage.setItem("formbol_sid", id); } catch (e) { /* ignore */ }
  }

  async function api(path, { method = "GET", json, form } = {}) {
    const opts = { method };
    if (json) { opts.headers = { "Content-Type": "application/json" }; opts.body = JSON.stringify(json); }
    if (form) opts.body = form;
    const r = await fetch(path, opts);
    const body = await r.json().catch(() => ({}));
    if (!r.ok) throw Object.assign(new Error(body.detail || `HTTP ${r.status}`), { status: r.status });
    return body;
  }

  async function ensureSession() {
    if (sid) {
      try { return { sid, state: await api(`/session/${sid}/state`) }; }
      catch (e) { if (e.status !== 404) throw e; sid = null; }
    }
    // panel and portal both ask on load: create one session, not two
    creating = creating || api("/session", { method: "POST" }).then((st) => { setSid(st.session_id); return st; })
      .finally(() => { creating = null; });
    const state = await creating;
    return { sid: state.session_id, state };
  }

  async function loadAdapter() {
    adapter = adapter || await (await fetch("/ext/adapters/mock_portal.json")).json();
    return adapter;
  }

  function emit(win, msg) {
    for (const fn of listeners.get(win) || []) {
      try { fn(msg, {}, () => {}); } catch (e) { console.error("FormBol web demo", e); }
    }
  }

  function request(win, msg) {   // like chrome.tabs.sendMessage: the first listener that answers wins
    return new Promise((resolve) => {
      let done = false;
      for (const fn of listeners.get(win) || []) fn(msg, {}, (res) => { if (!done) { done = true; resolve(res); } });
      if (!done) resolve(null);
    });
  }

  // the portal frame and any frames inside it (a form can sit in an iframe of the portal page)
  const portalWindows = () => [...listeners.keys()].filter((w) => w !== panel().contentWindow && !w.closed);

  async function broadcast(state, extra = {}) {
    emit(panel().contentWindow, { type: "state", state, ...extra });
    const a = await loadAdapter();
    for (const win of portalWindows()) emit(win, { type: "state", state, adapter: a, ...extra });
  }

  // One form out of what each frame read: the top page's fields first. Same as extension/background.js.
  function mergeScans(scans) {
    scans = scans.filter((s) => s && Array.isArray(s.fields));
    if (!scans.length) return null;
    const top = scans.find((s) => s.top) || scans[0];
    const withFields = scans.filter((s) => s.fields.length).sort((a, b) => (b.top - a.top) || (b.fields.length - a.fields.length));
    return { title: top.title, heading: top.heading || withFields[0]?.heading || "", url: top.url,
             fields: withFields.flatMap((s) => s.fields) };
  }

  // In the demo the portal frame is the operator's "tab" and its page is the top: scan reports
  // top only for the portal frame itself.
  async function readPage(auto) {
    const scans = [];
    for (const win of portalWindows()) {
      const s = await request(win, { type: "scan" });
      if (s) scans.push({ ...s, top: win === portal().contentWindow });
    }
    const scan = mergeScans(scans);
    if (auto) {   // read by itself: only a real form, and only when something changed
      const key = scan ? scan.url + "|" + scan.fields.map((f) => f.frame + f.selector).join("|") : "";
      if (!scan || scan.fields.length < 2 || key === lastRead) return null;
      lastRead = key;
    }
    if (!scan?.fields?.length) throw new Error("इस पेज पर भरने लायक कोई फ़ील्ड नहीं मिली");
    const { sid: id } = await ensureSession();
    const state = await api(`/session/${id}/page`, { method: "POST", json: scan });
    await broadcast(state);
    if (auto) emit(panel().contentWindow, { type: "page_read", title: state.form_title });
    return { state };
  }
  let lastRead = "";
  let autoTimer = null;
  function autoRead(wait = 600) {
    clearTimeout(autoTimer);
    autoTimer = setTimeout(() => readPage(true).catch((e) => console.debug("FormBol auto-read", e.message)), wait);
  }

  function b64ToBlob(b64, mime) {
    const bin = atob(b64);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    return new Blob([bytes], { type: mime });
  }

  async function handle(msg) {
    switch (msg.type) {
      case "init": {
        const { state } = await ensureSession();
        const health = await api("/health").catch(() => null);
        return { state, health };
      }
      case "hello": {   // fill engine loaded in the portal frame
        const a = await loadAdapter();
        let { sid: id, state } = await ensureSession();
        if (msg.form && state.form !== msg.form) {
          state = await api(`/session/${id}/form`, { method: "POST", json: { form: msg.form } });
          broadcast(state);
        }
        return { adapter: a, state };
      }
      case "page_mismatch":
      case "page_unknown":
        emit(panel().contentWindow, { type: msg.type });
        if (msg.type === "page_unknown") autoRead();   // the panel is always open in the demo
        return {};
      case "page_changed":   // a read form changed (next step, a section opened): read it again
        autoRead(300);
        return {};
      case "read_page":   // page mode: the fill engine reads the form in the portal frame and its frames
        lastRead = "";
        return readPage(false);
      case "page_options": {
        const { sid: id } = await ensureSession();
        const state = await api(`/session/${id}/page_options`, { method: "POST", json: { field: msg.field, options: msg.options } });
        await broadcast(state);
        return {};
      }
      case "turn": {
        const { sid: id } = await ensureSession();
        const form = new FormData();
        if (msg.audio_b64) form.append("audio", b64ToBlob(msg.audio_b64, msg.mime), "clip.webm");
        if (msg.text != null) form.append("text", msg.text);
        const res = await api(`/session/${id}/turn`, { method: "POST", form });
        await broadcast(res.state, { turn: res.turn });
        return res;
      }
      case "photo": {   // 📷 a document photo or PDF from this computer
        const { sid: id } = await ensureSession();
        const form = new FormData();
        form.append("file", b64ToBlob(msg.b64, msg.mime), "document");
        const res = await api(`/session/${id}/photo`, { method: "POST", form });
        await broadcast(res.state);
        return res;
      }
      case "phone_link": {   // 📱 QR for sending photos from a phone
        const { sid: id } = await ensureSession();
        return api(`/session/${id}/phone_link`, { method: "POST" });
      }
      case "phone_poll": {   // the phone sent a photo: fill the page with the new values
        const { state } = await ensureSession();
        if (state.photos !== msg.seen) await broadcast(state);
        return { state };
      }
      case "fixture": {
        const { sid: id } = await ensureSession();
        const res = await api(`/session/${id}/fixture/${msg.n}`, { method: "POST" });
        await broadcast(res.state, { turn: res.turn });
        return res;
      }
      case "action": {   // consent, manual_set, doc, override, readback, new_citizen
        const { sid: id } = await ensureSession();
        const res = await api(`/session/${id}/${msg.path}`, { method: msg.method || "POST", json: msg.json });
        if (msg.path === "new_citizen") setSid(res.session_id);
        if (res.session_id || res.fields) await broadcast(res);
        return res;
      }
      case "slip_url": {
        const { sid: id } = await ensureSession();
        return { url: `${location.origin}/slip/${id}` };
      }
      case "open_form": {
        const a = await loadAdapter();
        portal().src = `/portal/${a.forms[msg.form].page}`;
        return {};
      }
      default:
        throw new Error(`unknown message ${msg.type}`);
    }
  }

  function hotkey(e) {   // Alt+Shift+M toggles listening, as in the extension
    if (e.altKey && e.shiftKey && e.code === "KeyM") {
      e.preventDefault();
      emit(panel().contentWindow, { type: "toggle-listen" });
    }
  }

  // The portal frame is a plain page: inject the shim and the extension's fill engine on every load
  // (called from the iframe's onload attribute).
  function inject(doc) {
    for (const src of ["/web/shim.js", "/ext/content.js"]) {
      const s = doc.createElement("script");
      s.src = src;
      s.async = false;
      doc.head.appendChild(s);
    }
  }

  // a frame inside the portal page (same origin): give it the fill engine too, on every load
  function injectFrames(doc) {
    for (const f of doc.querySelectorAll("iframe")) {
      if (f.dataset.formbol) continue;
      f.dataset.formbol = "1";
      const load = () => {
        const d = f.contentDocument;
        if (d && d.location.pathname.startsWith("/portal/")) { inject(d); injectFrames(d); }
      };
      f.addEventListener("load", load);
      if (f.contentDocument?.readyState === "complete") load();
    }
  }

  function portalLoaded() {
    for (const win of portalWindows()) listeners.delete(win);   // the old page's listeners are gone with it
    for (const win of [...listeners.keys()]) if (win.closed) listeners.delete(win);
    lastRead = "";
    const doc = portal().contentDocument;
    if (!doc || !doc.location.pathname.startsWith("/portal/")) return;
    inject(doc);
    injectFrames(doc);
  }

  window.FormBolBus = {
    send: (msg) => handle(msg).then((res) => ({ ok: true, res }), (err) => ({ ok: false, error: err.message, status: err.status })),
    listen: (win, fn) => listeners.set(win, [...(listeners.get(win) || []), fn]),
    hotkey,
    portalLoaded,
  };

  document.addEventListener("keydown", hotkey);

  window.addEventListener("DOMContentLoaded", () => {
    fetch("/health").then((r) => r.json()).then((h) => {
      const speech = h.stt === "sarvam" ? "Sarvam" : "Chrome built-in (SARVAM_API_KEY not set)";
      const extract = { rules: "offline rules (no ANTHROPIC_API_KEY or GEMINI_API_KEY)", gemini: "Gemini" }[h.extractor] || "Claude";
      document.getElementById("engines").textContent = `Speech: ${speech} · Field extraction: ${extract}`;
    }).catch(() => {});
  });
})();
