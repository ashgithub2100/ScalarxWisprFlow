// FormBol adapter engine (content script). Assist-only, enforced here:
//  - fills only fields mapped in the site adapter, never login/password/OTP/CAPTCHA
//  - never clicks Submit, never navigates
//  - refuses to fill when the page fingerprint doesn't match the saved layout
//  - fills selects in dependency order, skips unchanged values, waits for
//    dependent options, and caps fill passes per page load (OV-2/3)
//  - only real operator input (event.isTrusted) is sent back as manual_set (ARCH-1, OV-1)
(() => {
  const DENY = [
    'input[type="password"]', '[autocomplete="one-time-code"]', '[autocomplete="current-password"]',
    '[name*="otp" i]', '[id*="otp" i]', '[name*="captcha" i]', '[id*="captcha" i]',
    '[name*="password" i]', '[id*="password" i]', '[id*="login" i]', '[name*="username" i]',
  ].join(",");
  const MAX_FILL_PASSES = 30;

  let adapter = null;
  let formId = null;
  let page = null;
  let fillPasses = 0;
  let filling = Promise.resolve();
  const writing = new WeakSet();   // elements the engine is writing right now

  function detectForm(a) {
    for (const [fid, p] of Object.entries(a.forms)) {
      if (location.pathname.endsWith("/" + p.page)) return fid;
    }
    return null;
  }

  function fingerprintOk(a) {
    return a.fingerprint.every((sel) => document.querySelector(sel));
  }

  function denied(el) {
    return !el || el.matches(DENY) || !!el.closest("form[id*='login' i]");
  }

  function waitForOption(select, value, ms = 2500) {
    return new Promise((resolve) => {
      const has = () => [...select.options].some((o) => o.value === value) && !select.disabled;
      if (has()) return resolve(true);
      const t0 = Date.now();
      const iv = setInterval(() => {
        if (has()) { clearInterval(iv); resolve(true); }
        else if (Date.now() - t0 > ms) { clearInterval(iv); resolve(false); }
      }, 50);
    });
  }

  async function setValue(el, type, value) {
    if (denied(el)) return "denied";
    if (el.value === value) return "unchanged";        // no event -> no postback loop
    if (type === "select") {
      if (!(await waitForOption(el, value))) return "option_missing";
    }
    writing.add(el);
    try {
      el.value = value;
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
    } finally {
      setTimeout(() => writing.delete(el), 0);
    }
    return "filled";
  }

  function orderedFields() {
    // parents before children ("after": "district")
    const entries = Object.entries(page.fields);
    const done = new Set();
    const out = [];
    while (out.length < entries.length) {
      const before = out.length;
      for (const [fid, def] of entries) {
        if (done.has(fid)) continue;
        if (!def.after || done.has(def.after) || !page.fields[def.after]) { out.push([fid, def]); done.add(fid); }
      }
      if (out.length === before) break;  // cycle guard
    }
    return out;
  }

  function mark(el, info, flash) {
    el.style.outline = "";
    el.style.background = "";
    el.title = "";
    if (!info) return;
    if (!info.ok) {
      el.style.outline = "3px dashed #d97706";
      el.title = "FormBol: जाँचें — " + (info.reason || "");
    } else if (info.source === "operator") {
      el.style.outline = "2px solid #2563eb";
      el.title = "FormBol: ऑपरेटर ने भरा";
    }
    if (flash) {
      el.style.transition = "background 1.2s";
      el.style.background = "#fde68a";
      setTimeout(() => { el.style.background = ""; }, 1200);
    }
  }

  function renderBlock(state) {
    const submit = document.querySelector(page.submit);
    let banner = document.getElementById("formbol-risk-banner");
    const risks = state.risks || [];
    if (!adapter.block_submit || !submit) return;   // OV-4: real portal adapters leave Submit alone
    if (risks.length === 0) {
      submit.disabled = false;
      if (banner) banner.remove();
      return;
    }
    submit.disabled = true;
    if (!banner) {
      banner = document.createElement("div");
      banner.id = "formbol-risk-banner";
      banner.style.cssText = "border:2px solid #b91c1c;background:#fef2f2;color:#7f1d1d;padding:10px;margin:12px 0;border-radius:6px;font-size:14px";
      submit.closest(".actions")?.before(banner) ?? submit.before(banner);
    }
    banner.innerHTML = "<b>अभी जमा किया तो खारिज हो सकता है (FormBol):</b>";
    const ul = document.createElement("ul");
    ul.style.margin = "6px 0 0";
    for (const r of risks) {
      const li = document.createElement("li");
      li.textContent = r.chain ? `${r.message} (${r.chain.join(" → ")})` : r.message;
      ul.appendChild(li);
    }
    banner.appendChild(ul);
  }

  async function fill(state, turn) {
    if (!adapter || !page) return;
    if (state.form !== formId) return;   // panel is on another form; don't touch this page
    if (++fillPasses > MAX_FILL_PASSES) { console.warn("FormBol: fill pass limit reached on this page load"); return; }
    const corrected = new Set((turn?.applied || []).filter((a) => a.kind === "correct").map((a) => a.field));
    for (const [fid, def] of orderedFields()) {
      const el = document.querySelector(def.selector);
      if (!el) {
        chrome.runtime.sendMessage({ type: "page_mismatch", field: fid }).catch(() => {});
        continue;
      }
      const info = state.fields[fid];
      if (def.manual_only) { mark(el, null); continue; }   // ID numbers: operator types them
      if (info && info.value && (info.ok || def.type !== "select")) {
        const result = await setValue(el, def.type, info.value);
        if (result === "denied") continue;
      }
      mark(el, info, corrected.has(fid));
    }
    renderBlock(state);
  }

  function queueFill(state, turn) {
    filling = filling.then(() => fill(state, turn)).catch((e) => console.error("FormBol fill", e));
  }

  // operator typing on the page wins (ARCH-1). Programmatic events are never trusted.
  document.addEventListener("change", (e) => {
    if (!adapter || !page || !e.isTrusted || writing.has(e.target)) return;
    for (const [fid, def] of Object.entries(page.fields)) {
      if (e.target.matches(def.selector) && !denied(e.target)) {
        chrome.runtime.sendMessage({ type: "action", path: "manual_set", json: { field: fid, value: e.target.value } });
        return;
      }
    }
  }, true);

  chrome.runtime.onMessage.addListener((msg) => {
    if (msg.type === "state" && msg.adapter && adapter && msg.adapter.id === adapter.id) queueFill(msg.state, msg.turn);
  });

  (async () => {
    const res = await chrome.runtime.sendMessage({ type: "hello", form: null });
    if (!res?.ok || !res.res.adapter) return;
    const a = res.res.adapter;
    if (!fingerprintOk(a)) {
      chrome.runtime.sendMessage({ type: "page_mismatch" });  // refuse when unsure
      return;
    }
    adapter = a;
    formId = detectForm(a);
    if (!formId) return;
    page = a.forms[formId];
    const again = await chrome.runtime.sendMessage({ type: "hello", form: formId });
    if (again?.ok && again.res.state) queueFill(again.res.state);
  })();
})();
