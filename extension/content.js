// FormBol fill engine (content script). Assist-only, enforced here:
//  - fills only fields mapped in the site adapter, or (page mode) fields it read off
//    this page; never login/password/OTP/CAPTCHA, file uploads or tick boxes
//    (declarations stay with the operator)
//  - never clicks Submit, never navigates (on a custom dropdown it clicks only the
//    dropdown and the option that matches the answer)
//  - refuses to fill when the page fingerprint doesn't match the saved layout
//  - fills selects in dependency order, skips unchanged values, waits for
//    dependent options, and caps fill passes per page load (OV-2/3)
//  - only real operator input (event.isTrusted) is sent back as manual_set (ARCH-1, OV-1)
// Page mode runs in every frame of the tab: each frame reads and fills its own fields
// (a field's "frame" is the address of the frame it was read in).
(() => {
  if (window.__formbolLoaded) return;   // page mode can inject this file into a page that already has it
  window.__formbolLoaded = true;
  const DENY = [
    'input[type="password"]', '[autocomplete="one-time-code"]', '[autocomplete="current-password"]',
    '[name*="otp" i]', '[id*="otp" i]', '[name*="captcha" i]', '[id*="captcha" i]',
    '[name*="password" i]', '[id*="password" i]', '[id*="login" i]', '[name*="username" i]',
  ].join(",");
  const MAX_FILL_PASSES = 30;
  const DEEP = " >>> ";        // selector step into a shadow root: "host-selector >>> inner-selector"

  let adapter = null;
  let formId = null;
  let page = null;
  let pageMode = false;        // filling a form read off this page (no hand-written adapter)
  const PAGE_ADAPTER = { id: "page", block_submit: false };   // never touch Submit on a read page
  let fillPasses = 0;
  let filling = Promise.resolve();
  const writing = new WeakSet();   // elements the engine is writing right now
  const wrote = new WeakMap();     // element -> the text FormBol put in it (so it isn't taken as the operator's)

  // querySelector that also steps into open shadow roots
  function q(sel) {
    let root = document, el = null;
    for (const part of sel.split(DEEP)) {
      el = root?.querySelector(part);
      if (!el) return null;
      root = el.shadowRoot;
    }
    return el;
  }
  function qa(sel) {
    const parts = sel.split(DEEP);
    const last = parts.pop();
    let root = document;
    for (const part of parts) { root = root.querySelector(part)?.shadowRoot; if (!root) return []; }
    return [...root.querySelectorAll(last)];
  }

  function detectForm(a) {
    for (const [fid, p] of Object.entries(a.forms)) {
      if (location.pathname.endsWith("/" + p.page)) return fid;
    }
    return null;
  }

  function fingerprintOk(a) {
    return a.fingerprint.every((sel) => q(sel));
  }

  function denied(el) {
    return !el || el.matches(DENY) || !!el.closest("form[id*='login' i]");
  }

  // in page mode, a field belongs to the frame it was read in
  function mine(def) {
    return !pageMode || (def.frame || page?.url) === location.href;
  }
  function owns(p) {
    return Object.values(p.map || {}).some((d) => (d.frame || p.url) === location.href);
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

  function release(...els) {
    setTimeout(() => els.forEach((e) => e && writing.delete(e)), 0);
  }

  async function setRadio(selector, value) {
    const radios = qa(selector);
    const el = radios.find((r) => r.value === value);
    if (!el || denied(el)) return "option_missing";
    if (el.checked) return "unchanged";
    writing.add(el);
    try {
      el.checked = true;
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
    } finally {
      release(el);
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
    wrote.set(el, value);
    try {
      nativeSet(el, value);
      // select2 / bootstrap-select redraw their own box on this change event
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
    } finally {
      release(el);
    }
    return "filled";
  }

  // contenteditable boxes (rich text editors): insertText keeps the editor's own model in step
  function setEditable(el, value) {
    if (denied(el)) return "denied";
    if (clean(el.innerText) === clean(value)) return "unchanged";
    writing.add(el);
    wrote.set(el, clean(value));
    try {
      el.focus();
      getSelection().selectAllChildren(el);
      if (!document.execCommand("insertText", false, value)) {
        el.textContent = value;
        el.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "insertText", data: value }));
      }
    } finally {
      release(el);
    }
    return "filled";
  }

  // custom dropdowns and type-ahead boxes (role="combobox"): open or type, then pick the option
  const norm = (s) => clean(s).toLowerCase();
  function comboInput(el) {
    return el.tagName === "INPUT" ? el : el.querySelector("input:not([type=hidden]):not([aria-hidden=true])");
  }
  function comboText(el) {
    const input = comboInput(el);
    return input ? input.value : clean(el.innerText);
  }
  function press(node) {
    for (const t of ["pointerdown", "mousedown", "pointerup", "mouseup", "click"]) {
      const Ev = t.startsWith("pointer") && typeof PointerEvent === "function" ? PointerEvent : MouseEvent;
      node.dispatchEvent(new Ev(t, { bubbles: true, cancelable: true, composed: true, button: 0 }));
    }
  }
  function listboxOptions(el, anyOpenList = true) {
    const root = el.getRootNode();
    const ids = [el, comboInput(el)].filter(Boolean)
      .flatMap((n) => [n.getAttribute("aria-controls"), n.getAttribute("aria-owns")]).filter(Boolean).join(" ").split(/\s+/);
    for (const id of ids) {
      const box = id && (root.getElementById?.(id) || document.getElementById(id));
      const opts = box ? [...box.querySelectorAll('[role="option"]')] : [];
      if (opts.length) return opts;
    }
    // while filling: many libraries draw the open list at the end of <body>, not linked by id
    return anyOpenList ? [...document.querySelectorAll('[role="listbox"] [role="option"]')].filter(visible) : [];
  }
  function pickOption(opts, value) {
    const v = norm(value);
    const exact = opts.find((o) => { const t = norm(o.innerText); return t === v || t.split(/\s*\/\s*/).includes(v); });
    if (exact) return exact;
    const part = opts.filter((o) => norm(o.innerText).includes(v));
    return part.length === 1 ? part[0] : null;
  }
  function waitForChoice(el, value, ms = 2000) {
    return new Promise((resolve) => {
      const t0 = Date.now();
      const iv = setInterval(() => {
        const opt = pickOption(listboxOptions(el), value);
        if (opt || Date.now() - t0 > ms) { clearInterval(iv); resolve(opt); }
      }, 80);
    });
  }
  async function setCombo(el, value) {
    if (denied(el)) return "denied";
    if (norm(comboText(el)) === norm(value)) return "unchanged";
    const input = comboInput(el);
    writing.add(el);
    if (input) writing.add(input);
    try {
      if (input) {
        input.focus();
        nativeSet(input, value);
        input.dispatchEvent(new Event("input", { bubbles: true }));
      } else {
        press(el);
      }
      const opt = await waitForChoice(el, value);
      if (!opt) {   // nothing on the list matches: close it and leave the field for the operator
        (input || el).dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
        return "option_missing";
      }
      press(opt);
      await new Promise((r) => setTimeout(r, 50));
      wrote.set(el, comboText(el));
    } finally {
      release(el, input);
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

  // what a hidden <select> behind a select2 / chosen / bootstrap-select box shows to the operator
  function markTarget(el) {
    if (visible(el) || el.tagName !== "SELECT") return el;
    return [el.nextElementSibling, el.parentElement].find((n) => n && visible(n)) || el;
  }

  function renderBlock(state) {
    if (!page.submit) return;
    const submit = q(page.submit);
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
    if (pageMode && state.page && owns(state.page)) usePage(state.page);
    if (!adapter || !page) return;
    if (state.form !== formId) return;   // panel is on another form; don't touch this page
    if (++fillPasses > MAX_FILL_PASSES) { console.warn("FormBol: fill pass limit reached on this page load"); return; }
    const corrected = new Set((turn?.applied || []).filter((a) => a.kind === "correct").map((a) => a.field));
    for (const [fid, def] of orderedFields()) {
      if (!mine(def)) continue;   // a field in another frame of this tab
      const el = q(def.selector);
      if (!el || (pageMode && !shown(el))) {
        chrome.runtime.sendMessage({ type: "page_mismatch", field: fid }).catch(() => {});
        continue;
      }
      const info = state.fields[fid];
      if (def.manual_only) { mark(el, null); continue; }   // ID numbers: operator types them
      // only a checked value goes on the page; a failed one stays in the panel, the box is marked to check
      if (info && info.value && info.ok) {
        const result = def.type === "radio" ? await setRadio(def.selector, info.value)
          : def.type === "combo" ? await setCombo(el, info.display || info.value)
          : def.type === "editable" ? setEditable(el, info.value)
          : await setValue(el, def.type, info.value);
        if (result === "denied") continue;
      }
      mark(markTarget(el), info, corrected.has(fid));
    }
    renderBlock(state);
  }

  function queueFill(state, turn) {
    filling = filling.then(() => fill(state, turn)).catch((e) => console.error("FormBol fill", e));
  }

  // operator typing on the page wins (ARCH-1). Programmatic events are never trusted.
  // Plain fields report on "change"; custom dropdowns and editable boxes when the operator leaves them.
  function operatorInput(e) {
    if (!adapter || !page || !e.isTrusted) return;
    const target = e.composedPath ? e.composedPath()[0] : e.target;
    if (!target?.matches || writing.has(target)) return;
    const late = e.type === "focusout";
    for (const [fid, def] of Object.entries(page.fields)) {
      if (!mine(def) || late !== (def.type === "combo" || def.type === "editable")) continue;
      const el = def.type === "radio" ? qa(def.selector).find((r) => r === target) : q(def.selector);
      if (!el || !(el === target || (late && el.contains(target))) || denied(el)) continue;
      const value = def.type === "editable" ? clean(el.innerText) : def.type === "combo" ? comboText(el) : target.value;
      if (late && (!value || wrote.get(el) === value)) return;   // left empty, or still what FormBol put there
      chrome.runtime.sendMessage({ type: "action", path: "manual_set", json: { field: fid, value } });
      return;
    }
  }
  const hooked = new WeakSet();
  function hook(root) {   // "change" stays inside a shadow root, so each root gets its own listeners
    if (hooked.has(root)) return;
    hooked.add(root);
    root.addEventListener("change", operatorInput, true);
    root.addEventListener("focusout", operatorInput, true);
  }
  hook(document);

  // ---------------------------------------------------------------------------
  // Page mode: read the form off this page (any portal, no hand-written adapter)
  // ---------------------------------------------------------------------------
  const SKIP_TYPES = new Set(["hidden", "submit", "button", "reset", "image", "file", "checkbox", "password"]);
  const CONTROL = 'input, select, textarea, [contenteditable=""], [contenteditable="true"], [role="combobox"], ' +
    '[role="textbox"], [aria-haspopup="listbox"]';
  const WIDGET = /select2|chosen|selectpicker|bootstrap-select|choices|dropdown|combo|ms-parent/i;
  const clean = (s) => (s || "").replace(/\s+/g, " ").trim();

  function visible(el) {
    if (!el.getClientRects().length) return false;
    const cs = getComputedStyle(el);
    return cs.visibility !== "hidden" && cs.display !== "none";
  }

  // select2, chosen and bootstrap-select hide the real <select> and draw their own box next to it
  function enhanced(el) {
    if (el.tagName !== "SELECT") return false;
    return [el.nextElementSibling, el.previousElementSibling, el.parentElement].some((n) => n && visible(n)
      && (WIDGET.test(typeof n.className === "string" ? n.className : "") || n.getAttribute("role") === "combobox"));
  }
  const shown = (el) => visible(el) || enhanced(el);

  function kindOf(el) {
    if (el.tagName === "SELECT") return "select";
    if (el.tagName === "TEXTAREA") return "textarea";
    if (el.tagName === "INPUT") {
      const auto = el.getAttribute("aria-autocomplete");
      return el.getAttribute("role") === "combobox" || (auto && auto !== "none") ? "combo" : (el.type || "text").toLowerCase();
    }
    if (el.getAttribute("role") === "combobox" || el.getAttribute("aria-haspopup") === "listbox") return "combo";
    return el.isContentEditable ? "editable" : null;
  }

  // every open shadow root on the page (web-component forms)
  function roots(root = document, out = []) {
    out.push(root);
    for (const el of root.querySelectorAll("*")) if (el.shadowRoot) roots(el.shadowRoot, out);
    return out;
  }

  function controls() {
    const out = [];
    const seen = new Set();
    for (const root of roots()) {
      for (const el of root.querySelectorAll(CONTROL)) {
        if (seen.has(el)) continue;
        seen.add(el);
        const type = kindOf(el);
        if (!type || SKIP_TYPES.has(type) || denied(el) || el.readOnly || !shown(el)) continue;
        if (el.closest('[aria-hidden="true"]')) continue;            // decoy inputs behind custom widgets
        if (el.parentElement?.closest('[role="combobox"], [role="listbox"]')) continue;   // read as the dropdown itself
        out.push({ el, type });
      }
    }
    // in page order (fields inside a web component are found after the rest of the page)
    const chain = (el) => { const c = [el]; while (c[0].getRootNode() instanceof ShadowRoot) c.unshift(c[0].getRootNode().host); return c; };
    const before = (a, b) => {
      const ca = chain(a), cb = chain(b);
      let i = 0;
      while (ca[i] && ca[i] === cb[i]) i++;
      if (!ca[i] || !cb[i]) return ca.length - cb.length;   // one sits inside the other's shadow root
      return ca[i].compareDocumentPosition(cb[i]) & Node.DOCUMENT_POSITION_FOLLOWING ? -1 : 1;
    };
    return out.sort((x, y) => before(x.el, y.el));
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
      const root = el.getRootNode();
      const t = clean(by.split(/\s+/).map((id) => (root.getElementById?.(id) || document.getElementById(id))?.innerText || "").join(" "));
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
    const hint = el.placeholder || el.getAttribute("aria-placeholder") || el.getAttribute("data-placeholder");
    if (hint) return clean(hint);
    if (el.title) return clean(el.title);
    return clean((el.name || el.id || "").replace(/^(txt|ddl|rdo|ctl\d+_|ContentPlaceHolder\d*_)+/gi, "").replace(/[_-]+/g, " ").replace(/([a-z])([A-Z])/g, "$1 $2"));
  }

  function selectorFor(el) {
    const root = el.getRootNode();
    const prefix = root instanceof ShadowRoot ? selectorFor(root.host) + DEEP : "";
    const count = (s) => root.querySelectorAll(s).length;
    if (el.type === "radio" && el.name) return prefix + `input[type="radio"][name="${CSS.escape(el.name)}"]`;
    if (el.id && count("#" + CSS.escape(el.id)) === 1) return prefix + "#" + CSS.escape(el.id);
    if (typeof el.name === "string" && el.name) {
      const s = `${el.tagName.toLowerCase()}[name="${CSS.escape(el.name)}"]`;
      if (count(s) === 1) return prefix + s;
    }
    const parts = [];
    for (let n = el; n && n.nodeType === 1 && n !== document.body; n = n.parentElement) {
      let i = 1;
      for (let s = n.previousElementSibling; s; s = s.previousElementSibling) if (s.tagName === n.tagName) i++;
      parts.unshift(`${n.tagName.toLowerCase()}:nth-of-type(${i})`);
    }
    return prefix + (root === document ? "body > " : "") + parts.join(" > ");
  }

  function radioLabel(r) {
    if (r.labels && r.labels.length) return clean(r.labels[0].innerText);
    return clean(r.nextSibling?.textContent || r.nextElementSibling?.innerText || r.value);
  }

  // what is already in a field (typed before the page was read, or filled by the portal), so FormBol
  // doesn't ask for it again. ID and bank numbers are left out: FormBol never fills those.
  const ID_LABEL = /aadha?ar|आधार|\bpan\b|पैन|account|खाता|ifsc|\bbank\b|बैंक|voter|मतदाता|epic|passport|पासपोर्ट|\buid\b|card no|card num|राशन कार्ड (?:संख्या|नंबर)/i;
  function onPage(label, value) {
    return value && !ID_LABEL.test(label) ? String(value).slice(0, 200) : "";
  }

  function currentValue(el, type) {
    if (type === "editable") return clean(el.innerText);
    if (type === "combo") return comboInput(el)?.value || "";   // a dropdown box shows a label, not a value
    return el.value;
  }

  function scanPage() {
    const fields = [];
    const radiosDone = new Set();
    for (const { el, type } of controls()) {
      if (type === "radio") {
        if (!el.name || radiosDone.has(el.name)) continue;
        radiosDone.add(el.name);
        const group = qa(selectorFor(el)).filter((r) => !denied(r));
        const label = rawLabel(el);
        fields.push({ selector: selectorFor(el), label, name: el.name, type: "radio", frame: location.href,
          options: group.map((r) => ({ value: r.value, label: radioLabel(r) })),
          value: onPage(label, group.find((r) => r.checked)?.value),
          required: group.some((r) => r.required) || /\*/.test(label) });
        continue;
      }
      const label = rawLabel(el);
      const labelEl = el.labels?.[0] || el.closest("td,th")?.previousElementSibling;
      const listed = type === "combo" ? listboxOptions(el, false)
        .map((o) => ({ value: clean(o.innerText || o.textContent), label: clean(o.innerText || o.textContent) })) : [];
      fields.push({
        selector: selectorFor(el), label, name: (typeof el.name === "string" && el.name) || el.id || "", type,
        frame: location.href,
        options: type === "select" ? [...el.options].map((o) => ({ value: o.value, label: clean(o.text) })) : listed,
        value: onPage(label, currentValue(el, type)),
        required: el.required || el.getAttribute("aria-required") === "true" || /\*/.test(label)
          || /\breq(uired)?\b/i.test(labelEl?.className || ""),
      });
    }
    const heading = clean(document.querySelector("h1, h2, h3, legend")?.innerText || "");
    return { title: document.title, heading, url: location.href, top: window === window.top, fields };
  }

  // the form changed (next step, a section opened, another page of a single-page app, a frame
  // added): tell the background so it reads the page again. Values already given carry over.
  let watching = false;
  function layout() {
    return location.href + "#" + document.querySelectorAll("iframe").length + "|" +
      controls().map(({ el }) => selectorFor(el)).join("|");
  }
  function watchForm() {
    if (watching) return;
    watching = true;
    let last = layout();
    let t = null;
    new MutationObserver(() => {
      clearTimeout(t);
      t = setTimeout(() => {
        const now = layout();
        if (now === last) return;
        last = now;
        chrome.runtime.sendMessage({ type: "page_changed" }).catch(() => {});
      }, 700);
    }).observe(document.documentElement, { subtree: true, childList: true, attributes: true,
      attributeFilter: ["style", "class", "hidden", "aria-hidden", "open"] });
  }

  const watched = new WeakSet();
  function usePage(p) {
    pageMode = true;
    adapter = PAGE_ADAPTER;
    formId = "page";
    page = { submit: null, fields: p.map, url: p.url };
    for (const [fid, def] of Object.entries(p.map)) {
      if (!mine(def)) continue;
      const el = q(def.selector);
      if (el) hook(el.getRootNode());
      // dependent dropdowns (tehsil after district) load their options later: tell the server
      if (def.type !== "select" || !el || watched.has(el)) continue;
      watched.add(el);
      let t = null;
      new MutationObserver(() => {
        clearTimeout(t);
        t = setTimeout(() => chrome.runtime.sendMessage({ type: "page_options", field: fid,
          options: [...el.options].map((o) => ({ value: o.value, label: clean(o.text) })) }).catch(() => {}), 250);
      }).observe(el, { childList: true });
    }
  }

  // the background reads every frame of the tab with chrome.scripting (it calls this directly)
  window.__formbolScan = () => {
    pageMode = true;
    watchForm();
    return scanPage();
  };

  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (msg.type === "scan") {
      sendResponse(window.__formbolScan());
      return false;
    }
    if (msg.type !== "state") return false;
    if (pageMode) { if (msg.state.page && owns(msg.state.page)) queueFill(msg.state, msg.turn); }
    else if (msg.adapter && adapter && msg.adapter.id === adapter.id) queueFill(msg.state, msg.turn);
    return false;
  });

  (async () => {
    const res = await chrome.runtime.sendMessage({ type: "hello", form: null });
    if (!res?.ok || !res.res.adapter) return;
    const a = res.res.adapter;
    const fid = detectForm(a);
    if (!fid) {   // a page FormBol has no map for: it is read instead (automatically, or with 📄)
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
      const el = q(def.selector);
      const value = def.type === "radio" ? q(`${def.selector}:checked`)?.value : el?.value;
      if (!value || ["0", "-1"].includes(value) || have[fid] || def.manual_only || (el && denied(el))) continue;
      read++;   // each manual_set broadcasts the new state, which refills the page
      await chrome.runtime.sendMessage({ type: "action", path: "manual_set", json: { field: fid, value } });
    }
    if (!read && again?.ok && again.res.state) queueFill(again.res.state);
  })();
})();
