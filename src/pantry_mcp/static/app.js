// Små hjælpere til dashboardet. Event delegation, så det også virker efter HTMX-skift af siden.
"use strict";

document.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-copy]");
  if (!button) return;
  const card = button.closest(".card");
  const status = card.querySelector("[data-copy-status]");
  const lines = [...card.querySelectorAll("[data-line]")]
    .filter((box) => !box.checked)
    .map((box) => box.dataset.line);
  const text = lines.join("\n");
  try {
    await navigator.clipboard.writeText(text);
    status.textContent = lines.length ? `Kopieret: ${lines.length} varer.` : "Alt er krydset af.";
  } catch {
    const area = card.querySelector("[data-copy-text]");
    area.value = text;
    area.closest("details").open = true;
    area.select();
    status.textContent = "Markér teksten og kopiér den.";
  }
});
