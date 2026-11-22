// No inline scripts (CSP). Small progressive enhancements only.
document.addEventListener("click", (e) => {
  const btn = e.target.closest("[data-copy]");
  if (!btn) return;
  const input = document.querySelector(btn.dataset.copy);
  navigator.clipboard.writeText(input.value).then(() => { btn.textContent = "Copied"; });
});
document.addEventListener("submit", (e) => {
  const msg = e.target.dataset.confirm;
  if (msg && !window.confirm(msg)) e.preventDefault();
});
document.addEventListener("DOMContentLoaded", () => {
  const form = document.getElementById("provider-form");
  const type = document.getElementById("provider_type");
  const url = document.getElementById("base_url");
  if (!form || !type || !url) return;
  const defaults = JSON.parse(form.dataset.defaultUrls || "{}");
  const update = () => { url.placeholder = defaults[type.value] || "required, e.g. https://host/v1"; };
  type.addEventListener("change", update); update();
});

// Model suggestions: offline hints per provider type, replaced by the live list after "Fetch".
document.addEventListener("DOMContentLoaded", () => {
  const form = document.getElementById("provider-form");
  if (!form) return;
  const suggested = JSON.parse(form.dataset.suggestedModels || "{}");
  const typeSelect = document.getElementById("provider_type");
  const fill = () => {
    const list = document.getElementById("model-options");
    const target = document.getElementById("model-discovery");
    const t = typeSelect ? typeSelect.value : (form.querySelector("input[name=provider_type]") || {}).value;
    const items = suggested[t] || [];
    if (list) list.innerHTML = items.map((m) => `<option value="${m}">`).join("");
    if (target) {
      target.innerHTML = items.length
        ? `<div class="small text-secondary mb-1">Common models (may be out of date):</div>` +
          items.map((m) => `<button type="button" class="btn btn-sm btn-outline-secondary me-1 mb-1" data-model="${m}">${m}</button>`).join("")
        : `<div class="small text-secondary">No suggestions for this type. Fetch models after entering the base URL.</div>`;
    }
  };
  if (typeSelect) typeSelect.addEventListener("change", fill);
  fill();
});
document.addEventListener("click", (e) => {
  const chip = e.target.closest("[data-model]");
  if (!chip) return;
  const input = document.getElementById("model");
  if (input) { input.value = chip.dataset.model; input.focus(); }
});

// Show progress on long-running form submits (test console).
document.addEventListener("submit", (e) => {
  const btn = e.target.querySelector("button[data-busy]");
  if (btn && !e.defaultPrevented) { btn.disabled = true; btn.textContent = btn.dataset.busy; }
});

// "Select all" checkbox for the training field tables
document.addEventListener("change", (e) => {
  const form = e.target.getAttribute && e.target.getAttribute("data-check-all");
  if (!form) return;
  document.querySelectorAll(`input[type=checkbox][name=field][form="${form}"]`)
    .forEach((box) => { box.checked = e.target.checked; });
});
