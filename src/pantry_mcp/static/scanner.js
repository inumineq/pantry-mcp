// Stregkodescanner til "Tilføj": BarcodeDetector, hvor browseren har den, ellers ZXing (vendoreret).
// Kameraet kræver HTTPS eller localhost. Fundet EAN slås op via /dashboard/ean/<ean>.
"use strict";

(() => {
  const FORMATS = ["ean_13", "ean_8", "upc_a", "upc_e"];
  let stopCurrent = null;

  function loadZXing() {
    if (window.ZXing) return Promise.resolve(window.ZXing);
    return new Promise((resolve, reject) => {
      const script = document.createElement("script");
      script.src = "/static/vendor/zxing.min.js";
      script.onload = () => resolve(window.ZXing);
      script.onerror = () => reject(new Error("ZXing kunne ikke indlæses"));
      document.head.appendChild(script);
    });
  }

  async function nativeDetector() {
    if (!("BarcodeDetector" in window)) return null;
    const supported = await window.BarcodeDetector.getSupportedFormats();
    const formats = FORMATS.filter((f) => supported.includes(f));
    return formats.length ? new window.BarcodeDetector({ formats }) : null;
  }

  async function scanNative(detector, video, onCode) {
    const stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" } });
    video.srcObject = stream;
    await video.play();
    let running = true;
    const stop = () => { running = false; stream.getTracks().forEach((t) => t.stop()); };
    const tick = async () => {
      if (!running) return;
      try {
        const codes = await detector.detect(video);
        if (codes.length) {
          stop();
          return onCode(codes[0].rawValue);
        }
      } catch { /* næste billede */ }
      requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
    return stop;
  }

  async function scanZXing(video, onCode) {
    const ZXing = await loadZXing();
    const reader = new ZXing.BrowserMultiFormatReader();
    await reader.decodeFromConstraints({ video: { facingMode: "environment" } }, video, (result) => {
      if (result) onCode(result.getText());
    });
    return () => reader.reset();
  }

  async function lookup(form, ean, status) {
    form.elements.ean.value = ean;
    status.textContent = `Stregkode ${ean}. Slår op …`;
    try {
      const resp = await fetch(`/dashboard/ean/${encodeURIComponent(ean)}`, { credentials: "same-origin" });
      const data = await resp.json();
      if (!data.found) {
        status.textContent = `Stregkode ${ean} er ukendt. Skriv navnet; næste gang genkendes den.`;
        form.elements.name.focus();
        return;
      }
      form.elements.name.value = data.name;
      if (data.category && !form.elements.category.value) form.elements.category.value = data.category;
      if (data.unit && data.source === "local") form.elements.unit.value = data.unit;
      const zone = form.querySelector(`input[name="location"][value="${data.location_id}"]`);
      if (zone) zone.checked = true;
      const extra = [data.brand, data.quantity].filter(Boolean).join(", ");
      status.textContent = `Fundet: ${data.name}${extra ? ` (${extra})` : ""}.`;
    } catch {
      status.textContent = "Opslaget fejlede. Skriv navnet selv.";
    }
  }

  document.addEventListener("click", async (event) => {
    const button = event.target.closest("[data-scan-start]");
    if (!button) return;
    const box = button.closest("[data-scanner]");
    const form = button.closest("form");
    const video = box.querySelector("[data-scan-video]");
    const status = box.querySelector("[data-scan-status]");

    if (stopCurrent) {
      stopCurrent();
      stopCurrent = null;
      video.hidden = true;
      button.textContent = "Scan stregkode";
      return;
    }
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      status.textContent = "Kameraet er ikke tilgængeligt her (kræver HTTPS).";
      return;
    }
    video.hidden = false;
    button.textContent = "Stop scanning";
    status.textContent = "Hold stregkoden foran kameraet.";
    let found = false;
    const onCode = (code) => {
      if (found) return;
      found = true;
      if (stopCurrent) stopCurrent();
      stopCurrent = null;
      video.hidden = true;
      button.textContent = "Scan igen";
      lookup(form, code, status);
    };
    try {
      const detector = await nativeDetector();
      stopCurrent = detector ? await scanNative(detector, video, onCode) : await scanZXing(video, onCode);
    } catch {
      video.hidden = true;
      button.textContent = "Scan stregkode";
      status.textContent = "Kameraet kunne ikke startes. Giv adgang til kameraet, eller skriv navnet.";
    }
  });

  // Stop kameraet, når HTMX skifter side.
  document.addEventListener("htmx:beforeSwap", () => {
    if (stopCurrent) stopCurrent();
    stopCurrent = null;
  });
})();
