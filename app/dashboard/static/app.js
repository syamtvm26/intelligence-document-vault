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
