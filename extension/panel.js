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
}

function render(s, turn) {
  state = s;
  $("consentBox").classList.toggle("hidden", s.consent);
  $("main").classList.toggle("hidden", !s.consent);
  $("formTitle").textContent = s.form_title;
  $("question").textContent = s.question.text;
  $("btnOpenNext").classList.add("hidden");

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
    $("debug").textContent = JSON.stringify({ health, turn }, null, 1);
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

function toggleListen() {
  if (busy || !state?.consent) return;
  if (recorder && recorder.state === "recording") recorder.stop();   // MIC-2: toggle is the stop on stage
  else startListening();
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
$("btnSlip").onclick = async () => chrome.tabs.create({ url: (await send({ type: "slip_url" })).url });
$("btnNew").onclick = async () => { if (confirm("नया नागरिक? इस नागरिक का सारा डेटा मिट जाएगा।")) await action("new_citizen"); };
$("btnFixture").onclick = async () => {
  if (busy) return;
  busy = true;
  try { const res = await send({ type: "fixture", n: Number($("fixtureN").value) }); render(res.state, res.turn); }
  catch (e) { setStatus(e.message, true); }
  finally { busy = false; }
};

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (msg.type === "state") render(msg.state, msg.turn);
  if (msg.type === "page_mismatch") {
    const n = $("notice");
    n.style.display = "block";
    n.textContent = "यह पेज सेव किए गए लेआउट से मेल नहीं खाता — FormBol इसे नहीं भरेगा। फॉर्म हाथ से भरें।";
  }
  if (msg.type === "toggle-listen") { toggleListen(); sendResponse({ ok: true }); }
});

(async () => {
  try {
    const res = await send({ type: "init" });
    health = res.health;
    render(res.state);
    if (health && health.stt === "not_configured") setStatus("SARVAM_API_KEY सेट नहीं — अभी सिर्फ़ टाइप करके या fixture से चलेगा।", true);
  } catch (e) {
    setStatus("FormBol सर्वर नहीं चल रहा (127.0.0.1:8000)। README देखें।", true);
  }
})();
