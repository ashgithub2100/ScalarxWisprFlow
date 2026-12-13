// FormBol side panel: consent, listen toggle, risks, documents, turns, counter.
// All backend calls go through background.js (OV-5).
const $ = (id) => document.getElementById(id);
const OVERRIDE_REASONS = { doc_tomorrow: "दस्तावेज़ कल आएगा", verified_manually: "हाथ से जाँचा गया", other: "अन्य" };
const MAX_CLIP_MS = 15000;

let state = null;
let health = null;
let recorder = null;
let chunks = [];
let busy = false;
let capTimer = null;

async function send(msg) {
  const r = await chrome.runtime.sendMessage(msg);
  if (!r?.ok) throw new Error(r?.error || "background did not answer");
  return r.res;
}

function setStatus(text, err = false) {
  $("status").textContent = text || "";
  $("status").className = err ? "err" : "";
  $("consentStatus").textContent = text || "";   // seen before consent too (e.g. a missing licence key)
  $("consentStatus").className = err ? "err" : "";
}

function render(s, turn) {
  state = s;
  $("consentBox").classList.toggle("hidden", s.consent);
  $("main").classList.toggle("hidden", !s.consent);
  $("formTitle").textContent = s.form_title;
  $("question").textContent = s.question.text;
  $("btnOpenNext").classList.add("hidden");
  const info = $("pageInfo");
  info.classList.toggle("hidden", !s.page);
  if (s.page) {
    $("notice").style.display = "none";
    const lines = [`पेज से पढ़ा: ${s.page.total} फ़ील्ड (${s.page.known} जाने-पहचाने)।`];
    if (s.page.operator_fields.length) lines.push("ऑपरेटर खुद भरें (पहचान/बैंक नंबर): " + s.page.operator_fields.join(", "));
    if (s.page.skipped.length) lines.push("नहीं छुआ (लॉगिन/OTP/CAPTCHA): " + s.page.skipped.join(", "));
    lines.push("टिक बॉक्स, फ़ाइल अपलोड और सबमिट ऑपरेटर करेंगे।");
    info.textContent = lines.join(" ");
  }

  const risks = $("risks");
  risks.innerHTML = "";
  if (!s.risks.length) risks.innerHTML = '<span class="ok">कोई जोखिम नहीं</span>';
  for (const r of s.risks) {
    const div = document.createElement("div");
    div.className = "risk";
    div.textContent = r.message;
    if (r.chain) {
      const c = document.createElement("div");
      c.className = "chain";
      c.textContent = r.chain.join(" → ");   // OV-9: why this document is needed
      div.appendChild(c);
    }
    const sel = document.createElement("select");
    sel.innerHTML = '<option value="">छूट दें (Override)…</option>' +
      Object.entries(OVERRIDE_REASONS).map(([k, v]) => `<option value="${k}">${v}</option>`).join("");
    sel.onchange = () => sel.value && action("override", { risk: r.id, reason: sel.value });
    div.appendChild(sel);
    risks.appendChild(div);
  }

  const docs = $("docs");
  docs.innerHTML = "";
  for (const d of s.documents) {
    const row = document.createElement("div");
    row.className = "doc";
    const label = document.createElement("label");
    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.checked = d.ticked;
    cb.onchange = () => action("doc", { doc: d.id, ticked: cb.checked });
    label.append(cb, document.createTextNode(d.label + (d.chain ? "  (" + d.chain.slice(-2, -1)[0] + " के लिए ज़रूरी)" : "")));
    row.appendChild(label);
    docs.appendChild(row);
  }

  const turns = $("turns");
  turns.innerHTML = "";
  for (const t of s.turns) {
    const div = document.createElement("div");
    div.className = "turn";
    div.textContent = t.heard ? `“${t.heard}”` : "—";
    if (t.applied?.length) {
      const a = document.createElement("div");
      a.className = "applied";
      a.textContent = t.applied.map((x) => (x.kind === "correct" ? `✎ ${x.old} → ${x.new}` : `✓ ${x.new}`)).join(" · ");
      div.appendChild(a);
    }
    if (t.rescue) {
      const r = document.createElement("div");
      r.className = "rescue";
      r.textContent = `${t.rescue.say} (${t.rescue.stage}: ${t.rescue.detail})`;
      div.appendChild(r);
    }
    turns.appendChild(div);
  }

  const st = s.stats;
  const mm = String(Math.floor(st.elapsed_s / 60)).padStart(1, "0");
  const ss = String(st.elapsed_s % 60).padStart(2, "0");
  $("stats").textContent = `जोखिम पकड़े: ${st.risks_caught} · आवाज़ से भरे: ${st.fields_by_voice}/${st.spoken_total} · समय: ${mm}:${ss}`;

  if (turn) {
    $("debug").textContent = JSON.stringify({ health, speech: engine, turn }, null, 1);
    if (turn.rescue) { setStatus(`${turn.rescue.say} — ${turn.rescue.stage}: ${turn.rescue.detail}. जवाब टाइप भी कर सकते हैं।`, true); $("typeText").focus(); }
    else if (turn.handled?.handled === "open_next_form") {
      setStatus("आय प्रमाण पत्र: “अगला फॉर्म खोलें” दबाएँ।");
      $("btnOpenNext").classList.remove("hidden");
      $("btnOpenNext").onclick = () => send({ type: "open_form", form: turn.handled.form });
    } else setStatus(`${turn.timings.total_ms} ms`);
  }
}

async function action(path, json, method) {
  try {
    const res = await send({ type: "action", path, json, method });
    if (res.fields) render(res);
    return res;
  } catch (e) { setStatus(e.message, true); }
}

async function submitTurn(payload) {
  busy = true;
  $("talk").disabled = true;           // EDGE-1: no new clip while thinking
  $("talk").className = "thinking";
  $("talk").textContent = "सोच रहा है…";
  try {
    const res = await send({ type: "turn", ...payload });
    render(res.state, res.turn);
  } catch (e) {
    setStatus("सर्वर से जवाब नहीं: " + e.message + " — जवाब टाइप करें।", true);
  } finally {
    busy = false;
    $("talk").disabled = false;
    $("talk").className = "primary";
    $("talk").textContent = "🎙 सुनें (Alt+Shift+M)";
  }
}

function blobToB64(blob) {
  return new Promise((resolve) => {
    const r = new FileReader();
    r.onloadend = () => resolve(String(r.result).split(",")[1]);
    r.readAsDataURL(blob);
  });
}

async function startListening() {
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, noiseSuppression: true } });
  } catch (e) {
    // MIC-1: a side panel can't show the permission prompt; grant it once from a tab
    setStatus("माइक की अनुमति चाहिए — खुले टैब में अनुमति दें, फिर दोबारा दबाएँ।", true);
    chrome.tabs.create({ url: chrome.runtime.getURL("permission.html") });
    return;
  }
  chunks = [];
  const mime = MediaRecorder.isTypeSupported("audio/webm;codecs=opus") ? "audio/webm;codecs=opus" : "audio/webm";
  recorder = new MediaRecorder(stream, { mimeType: mime });
  recorder.ondataavailable = (e) => e.data.size && chunks.push(e.data);
  recorder.onstop = async () => {
    clearTimeout(capTimer);
    stream.getTracks().forEach((t) => t.stop());
    const blob = new Blob(chunks, { type: "audio/webm" });
    chunks = [];
    recorder = null;
    if (blob.size < 2000) { setStatus("कुछ सुनाई नहीं दिया — दोबारा बोलें।", true); resetTalk(); return; }
    submitTurn({ audio_b64: await blobToB64(blob), mime: "audio/webm" });
  };
  recorder.start();
  capTimer = setTimeout(() => recorder && recorder.state === "recording" && recorder.stop(), MAX_CLIP_MS);  // 15 s cap
  $("talk").className = "listening";
  $("talk").textContent = "⏹ सुन रहा है… (रोकने के लिए फिर दबाएँ)";
  setStatus("");
}

function resetTalk() {
  $("talk").className = "primary";
  $("talk").textContent = "🎙 सुनें (Alt+Shift+M)";
}

// Speech engine: Sarvam on the server when SARVAM_API_KEY is set; otherwise Chrome's
// built-in recognition (no key needed, but Chrome sends the audio to Google), else type-only.
const BrowserSR = window.SpeechRecognition || window.webkitSpeechRecognition;
let engine = "none";   // "sarvam" | "browser" | "none"
let recog = null;

function pickEngine() {
  if (!window.isSecureContext || !navigator.mediaDevices) engine = "none";   // mic needs https or localhost
  else if (health?.stt === "sarvam") engine = "sarvam";
  else if (BrowserSR) engine = "browser";
  else engine = "none";
  // the consent names every service the citizen's voice, words and photos actually go to
  const ai = { claude: "Anthropic (Claude)", gemini: "Google (Gemini)" }[health?.extractor];
  $("consentText").textContent = "नागरिक को पढ़कर सुनाएँ: “आपके जवाब इस फॉर्म को भरने के लिए सुने जाएँगे। "
    + (engine === "sarvam" ? "आवाज़ Sarvam AI को लिखने के लिए भेजी जाती है। "
      : engine === "browser" ? "आवाज़ को लिखने के लिए Chrome (Google) की आवाज़ पहचान इस्तेमाल होती है। " : "")
    + (ai ? `लिखा हुआ जवाब ${ai} को प्रोसेस करने के लिए भेजा जाता है। दस्तावेज़ की फ़ोटो से भरने पर फ़ोटो भी ${ai} को पढ़ने के लिए भेजी जाती है। ` : "")
    + "आवाज़ और फ़ोटो FormBol सेव नहीं करता। पहचान संख्या बोलकर या फ़ोटो से नहीं ली जाती।”";
}

async function micGranted() {
  // MIC-1: a side panel can't show the permission prompt; grant it once from a tab
  try {
    const s = await navigator.mediaDevices.getUserMedia({ audio: true });
    s.getTracks().forEach((t) => t.stop());
    return true;
  } catch (e) {
    setStatus("माइक की अनुमति चाहिए — खुले टैब में अनुमति दें, फिर दोबारा दबाएँ।", true);
    chrome.tabs.create({ url: chrome.runtime.getURL("permission.html") });
    return false;
  }
}

async function startBrowserListening() {
  if (!(await micGranted())) return;
  const r = new BrowserSR();
  r.lang = "hi-IN";
  r.continuous = true;        // keeps listening until the operator presses again (MIC-2)
  r.interimResults = true;
  let finalText = "";
  let error = null;
  r.onresult = (e) => {
    let interim = "";
    finalText = "";
    for (const res of e.results) (res.isFinal ? (finalText += res[0].transcript) : (interim += res[0].transcript));
    setStatus("सुना: " + (finalText + interim).trim());
  };
  r.onerror = (e) => { error = e.error; };
  r.onend = () => {
    clearTimeout(capTimer);
    recog = null;
    resetTalk();
    const text = finalText.trim();
    if (error && error !== "no-speech" && error !== "aborted") {
      const why = { "not-allowed": "माइक की अनुमति नहीं", network: "इंटरनेट चाहिए (Chrome की आवाज़ पहचान ऑनलाइन है)" }[error] || error;
      setStatus(`आवाज़ पहचान नहीं चली: ${why} — जवाब टाइप करें।`, true);
      if (error === "not-allowed") chrome.tabs.create({ url: chrome.runtime.getURL("permission.html") });
      return;
    }
    if (!text) { setStatus("कुछ सुनाई नहीं दिया — दोबारा बोलें।", true); return; }
    submitTurn({ text });
  };
  recog = r;
  r.start();
  capTimer = setTimeout(() => recog && recog.stop(), MAX_CLIP_MS);  // 15 s cap
  $("talk").className = "listening";
  $("talk").textContent = "⏹ सुन रहा है… (रोकने के लिए फिर दबाएँ)";
  setStatus("");
}

function toggleListen() {
  if (busy || !state?.consent) return;
  if (recorder && recorder.state === "recording") return recorder.stop();   // MIC-2: toggle is the stop on stage
  if (recog) return recog.stop();
  if (engine === "sarvam") startListening();
  else if (engine === "browser") startBrowserListening();
  else { setStatus("इस ब्राउज़र में आवाज़ पहचान नहीं है और SARVAM_API_KEY सेट नहीं — जवाब टाइप करें।", true); $("typeText").focus(); }
}

$("talk").onclick = toggleListen;
$("btnConsent").onclick = () => action("consent");
$("btnType").onclick = () => {
  const text = $("typeText").value.trim();
  if (!text || busy) return;
  $("typeText").value = "";
  submitTurn({ text });
};
$("typeText").addEventListener("keydown", (e) => e.key === "Enter" && $("btnType").click());
$("btnReadback").onclick = async () => {
  const res = await action("readback", undefined, "GET");
  if (!res?.text) return setStatus("अभी सुनाने को कुछ नहीं।");
  if (res.audio_wav_b64) new Audio("data:audio/wav;base64," + res.audio_wav_b64).play();
  else setStatus("आवाज़ बंद है — ऑपरेटर पढ़कर सुनाएँ: " + res.text);
};
$("btnReadPage").onclick = async () => {
  if (busy) return;
  // site access for the open tab's portal; asked once, inside the click (Chrome needs a user gesture)
  if (chrome.permissions?.request) {
    const ok = await chrome.permissions.request({ origins: ["https://*/*", "http://*/*"] }).catch(() => false);
    if (!ok) return setStatus("पेज पढ़ने के लिए साइट की अनुमति चाहिए।", true);
  }
  setStatus("पेज पढ़ रहा है…");
  try {
    const res = await send({ type: "read_page" });
    render(res.state);
    setStatus(`“${res.state.form_title}” पढ़ लिया — अब सवाल पूछें।`);
  } catch (e) { setStatus("पेज नहीं पढ़ सका: " + e.message, true); }
};
// 📷 Fill from a document photo (this computer) or 📱 from a phone via a QR link
async function shrink(file) {   // send at most 1600 px, as JPEG; a PDF goes as it is
  if (file.type === "application/pdf") return file;
  const img = await createImageBitmap(file);
  const scale = Math.min(1, 1600 / Math.max(img.width, img.height));
  const c = document.createElement("canvas");
  c.width = Math.round(img.width * scale);
  c.height = Math.round(img.height * scale);
  c.getContext("2d").drawImage(img, 0, 0, c.width, c.height);
  return new Promise((resolve) => c.toBlob(resolve, "image/jpeg", 0.85));
}

function photoStatus(applied) {
  const ok = applied.filter((a) => a.ok).length;
  if (!applied.length) return setStatus("इस फ़ोटो से कोई खाना नहीं भरा। साफ़ फ़ोटो या दूसरा दस्तावेज़ लें।", true);
  setStatus(`फ़ोटो से ${applied.length} खाने भरे${ok < applied.length ? ` (${applied.length - ok} जाँचने हैं)` : ""}। नागरिक से पक्का करें।`);
}

$("btnPhoto").onclick = () => !busy && $("photoFile").click();
$("photoFile").onchange = async () => {
  const file = $("photoFile").files[0];
  $("photoFile").value = "";
  if (!file || busy) return;
  busy = true;
  setStatus("फ़ोटो पढ़ रहा है…");
  try {
    const blob = await shrink(file);
    const res = await send({ type: "photo", b64: await blobToB64(blob), mime: blob.type });
    render(res.state);
    photoStatus(res.applied);
  } catch (e) { setStatus("फ़ोटो से नहीं भर सका: " + e.message, true); }
  finally { busy = false; }
};

let phoneTimer = null;
function closePhone() {
  clearInterval(phoneTimer);
  phoneTimer = null;
  $("phoneBox").classList.add("hidden");
}
$("btnPhoneClose").onclick = closePhone;
$("btnPhone").onclick = async () => {
  try {
    const res = await send({ type: "phone_link" });
    if (!res.url) return setStatus(res.why, true);
    $("phoneQr").src = "data:image/svg+xml;base64," + res.qr_svg_b64;
    $("phoneBox").classList.remove("hidden");
    const until = Date.now() + res.expires_s * 1000;
    clearInterval(phoneTimer);
    phoneTimer = setInterval(async () => {   // the phone posts to the server; pick its fills up here
      if (Date.now() > until) return closePhone();
      try {
        const seen = state?.photos;
        const r = await send({ type: "phone_poll", seen });
        if (r.state.photos !== seen) { render(r.state); setStatus("फ़ोन की फ़ोटो से खाने भरे। नागरिक से पक्का करें।"); }
      } catch (e) { /* the next poll tries again */ }
    }, 3000);
  } catch (e) { setStatus("QR नहीं बना: " + e.message, true); }
};

$("btnSlip").onclick = async () => chrome.tabs.create({ url: (await send({ type: "slip_url" })).url });
$("btnNew").onclick = async () => { if (confirm("नया नागरिक? इस नागरिक का सारा डेटा मिट जाएगा।")) await action("new_citizen"); };
$("btnFixture").onclick = async () => {
  if (busy) return;
  busy = true;
  try { const res = await send({ type: "fixture", n: Number($("fixtureN").value) }); render(res.state, res.turn); }
  catch (e) { setStatus(e.message, true); }
  finally { busy = false; }
};

// ⚙ settings: a hosted FormBol server and the shop's licence key (only in the real extension)
if (chrome.storage?.local) {
  $("settings").classList.remove("hidden");
  chrome.storage.local.get(["server", "licenceKey"]).then(({ server, licenceKey }) => {
    $("setServer").value = server || "";
    $("setKey").value = licenceKey || "";
  });
  $("btnSaveSettings").onclick = async () => {
    let server = $("setServer").value.trim().replace(/\/+$/, "");
    if (server && !/^https:\/\//.test(server)) return setStatus("सर्वर का पता https:// से शुरू होना चाहिए।", true);
    if (server) {
      const ok = await chrome.permissions.request({ origins: [server + "/*"] }).catch(() => false);
      if (!ok) return setStatus("इस सर्वर से बात करने की अनुमति चाहिए।", true);
    }
    await chrome.storage.local.set({ server, licenceKey: $("setKey").value.trim() });
    setStatus("सेव हो गया — पैनल दोबारा खोलें।");
  };
}

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (msg.type === "state") render(msg.state, msg.turn);
  if (msg.type === "page_mismatch") {
    const n = $("notice");
    n.style.display = "block";
    n.textContent = "यह पेज सेव किए गए लेआउट से मेल नहीं खाता — FormBol इसे नहीं भरेगा। फॉर्म हाथ से भरें।";
  }
  if (msg.type === "page_read") {
    $("notice").style.display = "none";
    setStatus(`“${msg.title}” पेज से पढ़ लिया — अब सवाल पूछें, बोलें या फ़ोटो दें।`);
  }
  if (msg.type === "page_unknown" && !state?.page) {
    const n = $("notice");
    n.style.display = "block";
    n.textContent = "FormBol के पास इस फॉर्म का नक्शा नहीं है — “📄 इस पेज का फॉर्म पढ़ें” दबाएँ।";
  }
  if (msg.type === "toggle-listen") { toggleListen(); sendResponse({ ok: true }); }
});

// While this panel is open, the background reads forms on the operator's tab by itself.
// The connection drops when the panel closes (or the background restarts: connect again).
function stayConnected() {
  if (!chrome.runtime.connect) return;   // web demo: its bus reads pages by itself
  chrome.runtime.connect({ name: "panel" }).onDisconnect.addListener(() => setTimeout(stayConnected, 1000));
}
stayConnected();

(async () => {
  try {
    const res = await send({ type: "init" });
    health = res.health;
    pickEngine();
    render(res.state);
    if (engine === "browser") setStatus("SARVAM_API_KEY सेट नहीं — Chrome की आवाज़ पहचान से सुनेगा (इंटरनेट चाहिए)।");
    else if (engine === "none" && !window.isSecureContext) setStatus("माइक सिर्फ़ localhost या https पर चलता है — http://localhost:8000 से खोलें, या जवाब टाइप करें।", true);
    else if (engine === "none") setStatus("SARVAM_API_KEY सेट नहीं — अभी सिर्फ़ टाइप करके या fixture से चलेगा।", true);
  } catch (e) {
    // a licence problem comes back as its own Hindi reason; anything else means the server is unreachable
    setStatus(/fetch|HTTP/i.test(e.message) ? "FormBol सर्वर नहीं चल रहा (127.0.0.1:8000)। README देखें।" : e.message, true);
  }
})();
