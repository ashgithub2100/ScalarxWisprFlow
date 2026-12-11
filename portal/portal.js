// Mock portal behaviour (all demo pages): dropdown options come from /data/forms.json,
// the tehsil list reloads after a short delay when the district changes
// (like a real dependent dropdown), and Submit only shows a demo message.
(async function () {
  const resp = await fetch("/options");
  const lists = await resp.json();

  function fill(select, options, placeholder) {
    select.innerHTML = "";
    const empty = document.createElement("option");
    empty.value = "";
    empty.textContent = placeholder || "-- चुनें --";
    select.appendChild(empty);
    for (const o of options) {
      const opt = document.createElement("option");
      opt.value = o.value;
      opt.textContent = o.label;
      select.appendChild(opt);
    }
  }

  for (const sel of document.querySelectorAll("select[data-list]")) {
    if (sel.dataset.list !== "tehsil") fill(sel, lists[sel.dataset.list] || []);
  }

  const district = document.querySelector('select[data-list="district"]');
  const tehsil = document.querySelector('select[data-list="tehsil"]');
  if (district && tehsil) {
    fill(tehsil, [], "-- पहले जिला चुनें --");
    district.addEventListener("change", () => {
      tehsil.disabled = true;
      fill(tehsil, [], "लोड हो रहा है…");
      setTimeout(() => {
        fill(tehsil, (lists.tehsil || []).filter((t) => t.parent === district.value));
        tehsil.disabled = false;
        tehsil.dispatchEvent(new Event("formbol:options-loaded", { bubbles: true }));
      }, 400);
    });
  }

  document.querySelector("form").addEventListener("submit", (e) => {
    e.preventDefault();
    const msg = document.getElementById("submitMsg");
    msg.textContent = "आवेदन जमा हुआ (डेमो — कुछ भी कहीं नहीं भेजा गया)।";
    msg.hidden = false;
  });
})();
