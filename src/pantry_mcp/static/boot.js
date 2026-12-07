// Kører før siden tegnes. Første besøg på oversigten sendes til introduktionen, så oversigten ikke
// når at blinke forbi. Introduktionen sætter `pantry.onboarded`, når den er set eller sprunget over.
"use strict";

(() => {
  const path = document.querySelector('meta[name="pantry-app"]').content;
  const key = path === "/app/" ? "pantry.onboarded" : `pantry.onboarded:${path}`;
  let seen = true;
  try { seen = localStorage.getItem(key) === "1"; } catch { /* privat tilstand: spring over */ }
  const kiosk = new URLSearchParams(location.search).get("kiosk") === "1";
  if (!seen && !kiosk && location.pathname === path) location.replace(path + "velkommen");
})();
