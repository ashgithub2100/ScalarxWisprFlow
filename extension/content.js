// FormBol fill engine (content script). Assist-only, enforced here:
//  - fills only fields mapped in the site adapter, or (page mode) fields it read off
//    this page when the operator pressed "read this page"; never login/password/OTP/CAPTCHA,
//    file uploads or tick boxes (declarations stay with the operator)
//  - never clicks Submit, never navigates
//  - refuses to fill when the page fingerprint doesn't match the saved layout
//  - fills selects in dependency order, skips unchanged values, waits for
//    dependent options, and caps fill passes per page load (OV-2/3)
//  - only real operator input (event.isTrusted) is sent back as manual_set (ARCH-1, OV-1)
(() => {
  if (window.__formbolLoaded) return;   // page mode can inject this file into a page that already has it
  window.__formbolLoaded = true;
  const DENY = [
    'input[type="password"]', '[autocomplete="one-time-code"]', '[autocomplete="current-password"]',
    '[name*="otp" i]', '[id*="otp" i]', '[name*="captcha" i]', '[id*="captcha" i]',
    '[name*="password" i]', '[id*="password" i]', '[id*="login" i]', '[name*="username" i]',
  ].join(",");
  const MAX_FILL_PASSES = 30;

  let adapter = null;
  let formId = null;
  let page = null;
  let pageMode = false;        // filling a form read off this page (no hand-written adapter)
  const PAGE_ADAPTER = { id: "page", block_submit: false };   // never touch Submit on a read page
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

  function nativeSet(el, value) {
    // pages built with React/Angular keep their own copy of the value; the native setter updates it too
    const proto = el instanceof HTMLSelectElement ? HTMLSelectElement.prototype
      : el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
    if (setter) setter.call(el, value); else el.value = value;
  }

  function forInput(el, value) {
    // FormBol keeps dates as DD/MM/YYYY; <input type="date"> wants YYYY-MM-DD
    const m = /^(\d{2})\/(\d{2})\/(\d{4})$/.exec(value);
    return el.type === "date" && m ? `${m[3]}-${m[2]}-${m[1]}` : value;
  }

  async function setRadio(selector, value) {
    const radios = [...document.querySelectorAll(selector)];
    const el = radios.find((r) => r.value === value);
    if (!el || denied(el)) return "option_missing";
    if (el.checked) return "unchanged";
    writing.add(el);
    try {
      el.checked = true;
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
    } finally {
      setTimeout(() => writing.delete(el), 0);
    }
    return "filled";
  }

  async function setValue(el, type, value) {
    if (denied(el)) return "denied";
    value = forInput(el, value);
    if (el.value === value) return "unchanged";        // no event -> no postback loop
    if (type === "select") {
      if (!(await waitForOption(el, value))) return "option_missing";
    }
    writing.add(el);
    try {
      nativeSet(el, value);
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
    if (!page.submit) return;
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
    if (pageMode && state.page && state.page.url === location.href) usePage(state.page);
    if (!adapter || !page) return;
    if (state.form !== formId) return;   // panel is on another form; don't touch this page
    if (++fillPasses > MAX_FILL_PASSES) { console.warn("FormBol: fill pass limit reached on this page load"); return; }
    const corrected = new Set((turn?.applied || []).filter((a) => a.kind === "correct").map((a) => a.field));
    for (const [fid, def] of orderedFields()) {
      const el = document.querySelector(def.selector);
      if (!el || (pageMode && !visible(el))) {
        chrome.runtime.sendMessage({ type: "page_mismatch", field: fid }).catch(() => {});
        continue;
      }
      const info = state.fields[fid];
      if (def.manual_only) { mark(el, null); continue; }   // ID numbers: operator types them
      if (info && info.value && (info.ok || def.type !== "select")) {
        const result = def.type === "radio" ? await setRadio(def.selector, info.value) : await setValue(el, def.type, info.value);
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

  // ---------------------------------------------------------------------------
  // Page mode: read the form off this page (any portal, no hand-written adapter)
  // ---------------------------------------------------------------------------
  const SKIP_TYPES = new Set(["hidden", "submit", "button", "reset", "image", "file", "checkbox", "password"]);
  const clean = (s) => (s || "").replace(/\s+/g, " ").trim();

  function visible(el) {
    if (!el.getClientRects().length) return false;
    const cs = getComputedStyle(el);
    return cs.visibility !== "hidden" && cs.display !== "none";
  }

  function textOf(node) {
    return node && !node.matches?.("input,select,textarea,button") ? clean(node.innerText || node.textContent) : "";
  }

  function labelText(label) {
    // a <label> that wraps its control would otherwise include the control's own option text
    const copy = label.cloneNode(true);
    copy.querySelectorAll("input,select,textarea,button").forEach((n) => n.remove());
    return copy.innerText ?? copy.textContent;
  }

  function rawLabel(el) {
    if (el.labels && el.labels.length) {
      const t = clean([...el.labels].map(labelText).join(" "));
      if (t && !(el.type === "radio")) return t;
    }
    if (el.getAttribute("aria-label")) return clean(el.getAttribute("aria-label"));
    const by = el.getAttribute("aria-labelledby");
    if (by) {
      const t = clean(by.split(/\s+/).map((id) => document.getElementById(id)?.innerText || "").join(" "));
      if (t) return t;
    }
    const legend = el.type === "radio" ? el.closest("fieldset")?.querySelector("legend") : null;
    if (legend) return clean(legend.innerText);
    const cell = el.closest("td,th");          // table layouts: label in the cell before
    if (cell?.previousElementSibling) {
      const t = textOf(cell.previousElementSibling);
      if (t && t.length <= 80) return t;
    }
    let host = el.type === "radio" ? el.parentElement : el;   // a radio's group label sits before the group
    if (host?.matches?.("label")) host = host.parentElement;
    for (let p = host?.previousElementSibling, hops = 0; p && hops < 2; p = p.previousElementSibling, hops++) {
      const t = textOf(p);
      if (t && t.length <= 80) return t;
      if (p.matches("input,select,textarea")) break;
    }
    if (el.placeholder) return clean(el.placeholder);
    if (el.title) return clean(el.title);
    return clean((el.name || el.id || "").replace(/^(txt|ddl|rdo|ctl\d+_|ContentPlaceHolder\d*_)+/gi, "").replace(/[_-]+/g, " ").replace(/([a-z])([A-Z])/g, "$1 $2"));
  }

  function selectorFor(el) {
    if (el.type === "radio" && el.name) return `input[type="radio"][name="${CSS.escape(el.name)}"]`;
    if (el.id && document.querySelectorAll("#" + CSS.escape(el.id)).length === 1) return "#" + CSS.escape(el.id);
    if (el.name) {
      const s = `${el.tagName.toLowerCase()}[name="${CSS.escape(el.name)}"]`;
      if (document.querySelectorAll(s).length === 1) return s;
    }
    const parts = [];
    for (let n = el; n && n.nodeType === 1 && n !== document.body; n = n.parentElement) {
      let i = 1;
      for (let s = n.previousElementSibling; s; s = s.previousElementSibling) if (s.tagName === n.tagName) i++;
      parts.unshift(`${n.tagName.toLowerCase()}:nth-of-type(${i})`);
    }
    return "body > " + parts.join(" > ");
  }

  function radioLabel(r) {
    if (r.labels && r.labels.length) return clean(r.labels[0].innerText);
    return clean(r.nextSibling?.textContent || r.nextElementSibling?.innerText || r.value);
  }

  // what is already in a field (typed before the page was read, or filled by the portal), so FormBol
  // doesn't ask for it again. ID and bank numbers are left out: FormBol never fills those.
  const ID_LABEL = /aadha?ar|आधार|\bpan\b|पैन|account|खाता|ifsc|\bbank\b|बैंक|voter|मतदाता|epic|passport|पासपोर्ट|\buid\b|card no/i;
  function onPage(label, value) {
    return value && !ID_LABEL.test(label) ? String(value).slice(0, 200) : "";
  }

  function scanPage() {
    const fields = [];
    const radiosDone = new Set();
    for (const el of document.querySelectorAll("input, select, textarea")) {
      const type = el.tagName === "SELECT" ? "select" : el.tagName === "TEXTAREA" ? "textarea" : (el.type || "text").toLowerCase();
      if (SKIP_TYPES.has(type) || denied(el) || el.readOnly || !visible(el)) continue;
      if (type === "radio") {
        if (!el.name || radiosDone.has(el.name)) continue;
        radiosDone.add(el.name);
        const group = [...document.querySelectorAll(selectorFor(el))].filter((r) => !denied(r));
        const label = rawLabel(el);
        fields.push({ selector: selectorFor(el), label, name: el.name, type: "radio",
          options: group.map((r) => ({ value: r.value, label: radioLabel(r) })),
          value: onPage(label, group.find((r) => r.checked)?.value),
          required: group.some((r) => r.required) || /\*/.test(label) });
        continue;
      }
      const label = rawLabel(el);
      const labelEl = el.labels?.[0] || el.closest("td,th")?.previousElementSibling;
      fields.push({
        selector: selectorFor(el), label, name: el.name || el.id || "", type,
        options: type === "select" ? [...el.options].map((o) => ({ value: o.value, label: clean(o.text) })) : [],
        value: onPage(label, el.value),
        required: el.required || el.getAttribute("aria-required") === "true" || /\*/.test(label)
          || /\breq(uired)?\b/i.test(labelEl?.className || ""),
      });
    }
    const heading = clean(document.querySelector("h1, h2, h3, legend")?.innerText || "");
    return { title: document.title, heading, url: location.href, fields };
  }

  const watched = new WeakSet();
  function usePage(p) {
    pageMode = true;
    adapter = PAGE_ADAPTER;
    formId = "page";
    page = { submit: null, fields: p.map };
    // dependent dropdowns (tehsil after district) load their options later: tell the server
    for (const [fid, def] of Object.entries(p.map)) {
      if (def.type !== "select") continue;
      const el = document.querySelector(def.selector);
      if (!el || watched.has(el)) continue;
      watched.add(el);
      let t = null;
      new MutationObserver(() => {
        clearTimeout(t);
        t = setTimeout(() => chrome.runtime.sendMessage({ type: "page_options", field: fid,
          options: [...el.options].map((o) => ({ value: o.value, label: clean(o.text) })) }).catch(() => {}), 250);
      }).observe(el, { childList: true });
    }
  }

  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (msg.type === "scan") {
      pageMode = true;
      sendResponse(scanPage());
      return false;
    }
    if (msg.type !== "state") return false;
    if (pageMode) { if (msg.state.page && msg.state.page.url === location.href) queueFill(msg.state, msg.turn); }
    else if (msg.adapter && adapter && msg.adapter.id === adapter.id) queueFill(msg.state, msg.turn);
    return false;
  });

  (async () => {
    const res = await chrome.runtime.sendMessage({ type: "hello", form: null });
    if (!res?.ok || !res.res.adapter) return;
    const a = res.res.adapter;
    const fid = detectForm(a);
    if (!fid) {   // a page FormBol has no map for: the operator can have it read the page instead
      chrome.runtime.sendMessage({ type: "page_unknown" }).catch(() => {});
      return;
    }
    if (!fingerprintOk(a)) {
      chrome.runtime.sendMessage({ type: "page_mismatch" });  // refuse when unsure
      return;
    }
    adapter = a;
    formId = fid;
    page = a.forms[formId];
    const again = await chrome.runtime.sendMessage({ type: "hello", form: formId });
    // values already on the page count as the operator's, so FormBol doesn't ask for them again
    const have = again?.ok && again.res.state ? again.res.state.fields || {} : {};
    let read = 0;
    for (const [fid, def] of Object.entries(page.fields)) {
      const el = document.querySelector(def.selector);
      const value = def.type === "radio" ? document.querySelector(`${def.selector}:checked`)?.value : el?.value;
      if (!value || ["0", "-1"].includes(value) || have[fid] || def.manual_only || (el && denied(el))) continue;
      read++;   // each manual_set broadcasts the new state, which refills the page
      await chrome.runtime.sendMessage({ type: "action", path: "manual_set", json: { field: fid, value } });
    }
    if (!read && again?.ok && again.res.state) queueFill(again.res.state);
  })();
})();
