// Web demo: stands in for the chrome.* extension APIs inside a frame of /web/index.html,
// so the extension's own panel.js and content.js run unchanged. Calls go to bus.js in the parent page.
(() => {
  // the bus lives in the top page; a form inside an iframe of the portal frame is two levels down
  let bus = null;
  try { bus = window.top !== window ? window.top.FormBolBus : null; } catch (e) { /* another origin */ }
  if (!bus) return;
  const api = {
    runtime: {
      sendMessage: (msg) => bus.send(msg, window),
      onMessage: { addListener: (fn) => bus.listen(window, fn) },
      getURL: (p) => "/ext/" + p,
    },
    tabs: { create: ({ url }) => { window.open(url, "_blank"); return Promise.resolve(); } },
  };
  Object.defineProperty(window, "chrome", { value: api, configurable: true, writable: true });
  document.addEventListener("keydown", bus.hotkey);
})();
