// MIC-1: the grant is stored for the extension's origin, so the side panel can use the mic afterwards.
document.getElementById("grant").onclick = async () => {
  const out = document.getElementById("result");
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    stream.getTracks().forEach((t) => t.stop());
    out.textContent = "हो गया। यह टैब बंद करें और साइड पैनल में दोबारा 🎙 दबाएँ।";
  } catch (e) {
    out.textContent = "अनुमति नहीं मिली: " + e.name + ". Chrome की साइट सेटिंग में माइक चालू करें।";
  }
};
