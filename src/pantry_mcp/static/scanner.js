// Stregkodescanneren. Arket (#scanner) ligger i base.html og åbnes af en knap med [data-scan-start].
//
// Motor: browserens BarcodeDetector, hvor den findes og kan læse EAN/UPC (Chrome på Android), ellers
// den medfølgende ZXing (iOS Safari, Firefox, desktop). `?scanner=zxing` i adressen tvinger ZXing.
// Kameraet startes her i begge tilfælde, så lys, zoom og oprydning er ens.
// En aflæst kode slås op på /app/ean/<kode> og udfylder formularen med [data-scan-form].
"use strict";

(() => {
  const appRoot = new URL(document.querySelector('meta[name="pantry-app"]').content, location.href);
  const FORMATS = ["ean_13", "ean_8", "upc_a", "upc_e"];
  const EAN = /^(\d{8}|\d{12,14})$/;
  const SCAN_EVERY_MS = 120;
  const HELD_MS = 650; // så længe står den låste ramme, før arket lukker

  const ERRORS = {
    insecure: ["Kameraet kræver HTTPS",
      "Browseren giver kun adgang til kameraet på en sikker adresse. Åbn appen på en https-adresse, fx gennem Tailscale. Indtil da kan du skrive nummeret under stregkoden."],
    denied: ["Kameraet er blokeret",
      "Giv siden lov til at bruge kameraet i browserens indstillinger, og prøv igen. Du kan også skrive nummeret under stregkoden."],
    missing: ["Intet kamera fundet", "Enheden har ikke et kamera, appen kan bruge. Skriv nummeret under stregkoden i stedet."],
    busy: ["Kameraet er optaget", "En anden app bruger kameraet. Luk den, og prøv igen."],
    failed: ["Kameraet kunne ikke starte", "Prøv igen, eller skriv nummeret under stregkoden."],
    black: ["Kameraet viser intet billede",
      "iOS har en kendt fejl, der rammer apps på hjemmeskærmen. Luk Pantry helt ved at stryge appen væk, og åbn den igen. Hjælper det ikke, så åbn appen i Safari, eller skriv nummeret under stregkoden."],
  };

  let session = null; // { stream, track, caps, running } mens kameraet kører
  let noAuto = false;

  const $ = (selector, root = document) => root.querySelector(selector);
  const dialog = () => document.getElementById("scanner");
  const buzz = (pattern) => window.Pantry?.buzz(pattern);

  // --- Motorer -----------------------------------------------------------------------------------

  function loadZXing() {
    if (window.ZXing) return Promise.resolve(window.ZXing);
    return new Promise((resolve, reject) => {
      const script = document.createElement("script");
      script.src = new URL("../static/vendor/zxing.min.js", appRoot).href;
      script.onload = () => resolve(window.ZXing);
      script.onerror = () => reject(new Error("ZXing kunne ikke indlæses"));
      document.head.appendChild(script);
    });
  }

  async function nativeEngine() {
    if (new URLSearchParams(location.search).get("scanner") === "zxing") return null;
    if (!("BarcodeDetector" in window)) return null;
    try {
      const supported = await window.BarcodeDetector.getSupportedFormats();
      const formats = FORMATS.filter((f) => supported.includes(f));
      if (!formats.length) return null;
      const detector = new window.BarcodeDetector({ formats });
      return {
        name: "native",
        async read(video) {
          const codes = await detector.detect(video);
          return codes.length ? codes[0].rawValue : null;
        },
      };
    } catch {
      return null;
    }
  }

  async function zxingEngine() {
    const ZXing = await loadZXing();
    const reader = new ZXing.MultiFormatReader();
    const hints = new Map();
    hints.set(ZXing.DecodeHintType.POSSIBLE_FORMATS,
      [ZXing.BarcodeFormat.EAN_13, ZXing.BarcodeFormat.EAN_8, ZXing.BarcodeFormat.UPC_A, ZXing.BarcodeFormat.UPC_E]);
    hints.set(ZXing.DecodeHintType.TRY_HARDER, true);
    reader.setHints(hints);
    const canvas = document.createElement("canvas");
    const ctx = canvas.getContext("2d", { willReadFrequently: true });
    let turn = 0;
    return {
      name: "zxing",
      async read(video) {
        const vw = video.videoWidth;
        const vh = video.videoHeight;
        if (!vw || !vh) return null;
        // Den midterste del af billedet, højst 960 px bred. Hver tredje gang drejet 90°, så en
        // stregkode, der holdes på højkant, også læses.
        const sw = vw;
        const sh = Math.round(vh * 0.6);
        const scale = Math.min(1, 960 / sw);
        const w = Math.round(sw * scale);
        const h = Math.round(sh * scale);
        const rotated = turn++ % 3 === 2;
        canvas.width = rotated ? h : w;
        canvas.height = rotated ? w : h;
        ctx.save();
        if (rotated) {
          ctx.translate(h, 0);
          ctx.rotate(Math.PI / 2);
        }
        ctx.drawImage(video, 0, Math.round((vh - sh) / 2), sw, sh, 0, 0, w, h);
        ctx.restore();
        try {
          const bitmap = new ZXing.BinaryBitmap(new ZXing.HybridBinarizer(new ZXing.HTMLCanvasElementLuminanceSource(canvas)));
          return reader.decodeWithState(bitmap).getText();
        } catch {
          return null; // ingen stregkode i dette billede
        } finally {
          reader.reset();
        }
      },
    };
  }

  // --- Kamera ------------------------------------------------------------------------------------

  /** Starter bagkameraet. Strømmen hæftes på `mine` med det samme, så `stop()` kan slukke den,
   *  også hvis arket lukkes, før videoen er kommet i gang. */
  async function openCamera(video, mine, retried = false) {
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: false,
      video: { facingMode: { ideal: "environment" }, width: { ideal: 1920 }, height: { ideal: 1080 } },
    });
    if (session !== mine) { // lukket, mens browseren spurgte om lov
      stream.getTracks().forEach((track) => track.stop());
      throw new DOMException("Scanneren blev lukket", "AbortError");
    }
    mine.stream = stream;
    video.setAttribute("playsinline", "");
    video.setAttribute("autoplay", "");
    video.muted = true;
    await attach(video, stream);
    if (!(await firstFrame(video))) {
      // Strømmen kører, men videoen får ingen billeder (WebKit-fejl 252465 i hjemmeskærms-apps).
      // Først hæftes strømmen på igen; hjælper det ikke, prøves et helt nyt kamera én gang.
      await attach(video, stream);
      if (!(await firstFrame(video))) {
        stream.getTracks().forEach((track) => track.stop());
        if (!retried && session === mine) return openCamera(video, mine, true);
        throw Object.assign(new Error("Intet billede fra kameraet"), { name: "NoFramesError" });
      }
    }
    const track = stream.getVideoTracks()[0];
    const caps = track.getCapabilities?.() || {};
    if (caps.focusMode?.includes("continuous")) {
      track.applyConstraints({ advanced: [{ focusMode: "continuous" }] }).catch(() => {});
    }
    return { track, caps };
  }

  async function attach(video, stream) {
    video.srcObject = null;
    video.srcObject = stream;
    await video.play().catch(() => {});
  }

  /** Venter på det første billede fra kameraet. `false`, hvis intet kommer inden `ms`. */
  function firstFrame(video, ms = 2500) {
    return new Promise((resolve) => {
      let waiting = true;
      const finish = (ok) => { if (waiting) { waiting = false; resolve(ok); } };
      setTimeout(() => finish(false), ms);
      if (video.requestVideoFrameCallback) {
        video.requestVideoFrameCallback(() => finish(true));
      } else {
        const poll = () => {
          if (!waiting) return;
          if (video.readyState >= 2 && video.videoWidth) finish(true);
          else setTimeout(poll, 100);
        };
        poll();
      }
    });
  }

  /** `?scanner=debug`: viser motor, videoens størrelse og tilstand og kameraets indstillinger, så en
   *  fejl på en telefon kan aflæses på et skærmbillede. */
  function debugReadout(mine, engine, video, status) {
    const tick = () => {
      if (!mine.running) return;
      const s = mine.track?.getSettings?.() || {};
      status.textContent = `${engine.name} · video ${video.videoWidth}×${video.videoHeight} · ready ${video.readyState} · ` +
        `paused ${video.paused} · spor ${mine.track?.readyState} ${s.width || "?"}×${s.height || "?"} ${s.facingMode || ""}`;
      setTimeout(tick, 500);
    };
    tick();
  }

  function stop() {
    if (!session) return;
    session.running = false;
    session.stream?.getTracks().forEach((track) => track.stop());
    const video = $("[data-scan-video]", dialog());
    if (video) video.srcObject = null;
    session = null;
  }

  // iOS spiller kun lyd fra en AudioContext, der er startet under et tryk, og koden aflæses først
  // sekunder efter trykket. Konteksten startes derfor ved hvert tryk i appen og genbruges til bippet.
  let audio = null;
  function wakeAudio() {
    if (!dialog()) return;
    try {
      audio ??= new (window.AudioContext || window.webkitAudioContext)();
      if (audio.state !== "running") audio.resume().catch(() => {});
    } catch { /* ingen lyd her */ }
  }
  document.addEventListener("click", wakeAudio, true);

  function beep() {
    if (audio?.state !== "running") return;
    const osc = audio.createOscillator();
    const gain = audio.createGain();
    osc.frequency.value = 1320;
    gain.gain.setValueAtTime(0.08, audio.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.0001, audio.currentTime + 0.12);
    osc.connect(gain).connect(audio.destination);
    osc.start();
    osc.stop(audio.currentTime + 0.12);
  }

  // --- Arket ---------------------------------------------------------------------------------------

  function showError(kind) {
    const box = dialog();
    const [title, text] = ERRORS[kind];
    $("[data-scan-view]", box).hidden = true;
    $("[data-scan-error]", box).hidden = false;
    $("[data-scan-error-title]", box).textContent = title;
    $("[data-scan-error-text]", box).textContent = text;
    $("[data-scan-retry]", box).hidden = kind === "insecure" || kind === "missing";
    $("[data-scan-status]", box).textContent = "";
    box.dataset.scanState = `error:${kind}`;
    if (kind === "insecure" || kind === "missing") $('[data-scan-manual] input', box).focus();
  }

  function errorKind(error) {
    if (error.name === "NoFramesError") return "black";
    if (error.name === "NotAllowedError" || error.name === "SecurityError") return "denied";
    if (error.name === "NotFoundError" || error.name === "OverconstrainedError") return "missing";
    if (error.name === "NotReadableError" || error.name === "AbortError") return "busy";
    return "failed";
  }

  async function start() {
    const box = dialog();
    const view = $("[data-scan-view]", box);
    const video = $("[data-scan-video]", box);
    const status = $("[data-scan-status]", box);
    stop();
    view.hidden = false;
    view.classList.remove("locked");
    $("[data-scan-error]", box).hidden = true;
    $("[data-scan-code]", box).hidden = true;
    $("[data-scan-torch]", box).hidden = true;
    $("[data-scan-zoom]", box).hidden = true;
    box.dataset.scanState = "starting";

    if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) return showError("insecure");
    status.textContent = "Starter kameraet …";
    const mine = { running: true };
    session = mine;
    try {
      const [camera, engine] = await Promise.all([openCamera(video, mine), nativeEngine().then((e) => e || zxingEngine())]);
      if (session !== mine) return; // arket blev lukket, mens kameraet startede
      Object.assign(mine, camera);
      document.documentElement.dataset.scanEngine = engine.name;
      box.dataset.scanState = "scanning";
      status.textContent = "Hold stregkoden inden for rammen.";
      const torch = $("[data-scan-torch]", box);
      torch.hidden = !camera.caps.torch;
      torch.setAttribute("aria-pressed", "false");
      const zoom = $("[data-scan-zoom]", box);
      zoom.hidden = !(camera.caps.zoom && camera.caps.zoom.max >= 2);
      zoom.setAttribute("aria-pressed", "false");
      if (debugging()) debugReadout(mine, engine, video, status);
      loop(mine, engine, video);
    } catch (error) {
      if (session !== mine) return;
      stop();
      noAuto = true; // "Pak ud" skal ikke åbne et kamera, der ikke virker, ved hver vare
      if (box.open) showError(error.message?.includes("ZXing") ? "failed" : errorKind(error));
    }
  }

  async function loop(mine, engine, video) {
    while (mine.running) {
      let code = null;
      try { code = await engine.read(video); } catch { /* næste billede */ }
      if (!mine.running) return;
      if (code && EAN.test(code)) return found(code);
      await new Promise((resolve) => setTimeout(resolve, SCAN_EVERY_MS));
    }
  }

  function found(code) {
    const box = dialog();
    const out = $("[data-scan-code]", box);
    $("[data-scan-view]", box).classList.add("locked");
    out.textContent = code;
    out.hidden = false;
    box.dataset.scanState = "found";
    buzz([20, 40, 20]);
    beep();
    if (session) session.running = false;
    const lookedUp = lookup(code);
    setTimeout(async () => {
      stop();
      closeAndFocus(await lookedUp);
    }, window.Pantry?.reduced() ? 250 : HELD_MS);
  }

  // Det modale ark gør resten af siden inert, så feltet kan først få fokus, når arket er lukket.
  function closeAndFocus(field) {
    if (dialog().open) dialog().close();
    field?.focus({ preventScroll: true });
    field?.select?.();
  }

  // --- Opslag og formular ------------------------------------------------------------------------

  /** Udfylder formularen og returnerer feltet, brugeren skal videre til. */
  async function lookup(ean) {
    const form = $("[data-scan-form]");
    if (!form) return;
    const button = $("[data-scan-start]", form);
    const result = $("[data-scan-result]", form);
    const say = (text, ok) => {
      result.textContent = text;
      button.classList.toggle("found", ok);
      $("[data-scan-status]", dialog()).textContent = text;
    };
    form.elements.ean.value = ean;
    $("[data-ean-text]", form).textContent = ean;
    $("[data-ean-chip]", form).hidden = false;
    say("Slår varen op …", false);
    let data;
    try {
      const resp = await fetch(new URL(`ean/${encodeURIComponent(ean)}`, appRoot), { credentials: "same-origin" });
      if (resp.status === 401) return location.assign(new URL("login", appRoot));
      data = await resp.json();
    } catch {
      say("Opslaget fejlede. Skriv navnet selv.", false);
      return form.elements.name;
    } finally {
      document.dispatchEvent(new CustomEvent("pantry:scan", { detail: { ean } }));
    }
    if (!data.found) {
      say(data.unavailable ? "Kunne ikke nå Open Food Facts. Skriv navnet, så genkendes stregkoden næste gang."
        : "Ukendt stregkode. Skriv navnet, så genkendes den næste gang.", false);
      form.elements.name.value = "";
      return form.elements.name;
    }
    form.elements.name.value = data.name;
    if (data.category) {
      form.elements.category.value = data.category;
      form.querySelector("details").open = true;
    }
    if (data.unit && data.source === "local") form.elements.unit.value = data.unit;
    const zone = form.querySelector(`input[name="location"][value="${data.location_id}"]`);
    if (zone) zone.checked = true;
    const extra = [data.brand, data.quantity].filter(Boolean).join(", ");
    say(`Fundet: ${data.name}${extra ? ` (${extra})` : ""}`, true);
    return form.elements.quantity;
  }

  // En app på hjemmeskærmen har ingen adresselinje til `?scanner=debug`. Tre hurtige tryk på
  // statuslinjen slår aflæsningen til og fra og huskes på enheden.
  const DEBUG_KEY = "pantry:scanner-debug";
  function debugging() {
    if (new URLSearchParams(location.search).get("scanner") === "debug") return true;
    try { return localStorage.getItem(DEBUG_KEY) === "1"; } catch { return false; }
  }
  let taps = [];
  function tapStatus() {
    const now = Date.now();
    taps = [...taps.filter((t) => now - t < 800), now];
    if (taps.length < 3) return;
    taps = [];
    try {
      if (debugging()) localStorage.removeItem(DEBUG_KEY);
      else localStorage.setItem(DEBUG_KEY, "1");
    } catch { return; }
    start();
  }

  // --- Hændelser ---------------------------------------------------------------------------------

  function open() {
    const box = dialog();
    if (!box) return;
    if (!box.open) box.showModal();
    manualHint(null);
    start();
  }

  document.addEventListener("click", async (event) => {
    if (event.target.closest("[data-scan-start]")) return open();
    if (event.target.closest("[data-scan-close]")) return dialog().close();
    if (event.target.closest("[data-scan-retry]")) return start();
    if (event.target.closest("[data-scan-status]")) return tapStatus();

    const torch = event.target.closest("[data-scan-torch]");
    if (torch && session?.track) {
      const on = torch.getAttribute("aria-pressed") !== "true";
      try {
        await session.track.applyConstraints({ advanced: [{ torch: on }] });
        torch.setAttribute("aria-pressed", String(on));
      } catch { torch.hidden = true; }
    }
    const zoom = event.target.closest("[data-scan-zoom]");
    if (zoom && session?.track) {
      const on = zoom.getAttribute("aria-pressed") !== "true";
      try {
        await session.track.applyConstraints({ advanced: [{ zoom: on ? 2 : Math.max(1, session.caps.zoom.min) }] });
        zoom.setAttribute("aria-pressed", String(on));
      } catch { zoom.hidden = true; }
    }
  });

  // --- Nummeret skrevet i hånden -----------------------------------------------------------------
  // Kameraets dekodere tjekker selv kontrolcifferet. Et nummer skrevet i hånden tjekkes her, så en
  // tastefejl ikke slås op som en ukendt vare og gemmes på den vare, brugeren derefter skriver.

  /** GS1's kontrolciffer for EAN-8, UPC-A, EAN-13 og GTIN-14: cifrene vægtes skiftevis 3 og 1 fra højre. */
  function checkDigitOk(code) {
    const digits = [...code].map(Number);
    const check = digits.pop();
    const sum = digits.reverse().reduce((total, digit, i) => total + digit * (i % 2 ? 1 : 3), 0);
    return (10 - (sum % 10)) % 10 === check;
  }

  /** UPC-E udfoldet til UPC-A, som dens kontrolciffer er regnet på. */
  function upcA(code) {
    const [p, last] = [code.slice(1, 7), Number(code[6])];
    const middle = last <= 2 ? p.slice(0, 2) + p[5] + "0000" + p.slice(2, 5)
      : last === 3 ? p.slice(0, 3) + "00000" + p.slice(3, 5)
      : last === 4 ? p.slice(0, 4) + "00000" + p[4]
      : p.slice(0, 5) + "0000" + p[5];
    return code[0] + middle + code[7];
  }

  // Otte cifre er EAN-8 eller UPC-E.
  const validCode = (code) => checkDigitOk(code) || (code.length === 8 && /^[01]/.test(code) && checkDigitOk(upcA(code)));

  /** Hjælpeteksten under feltet viser også fejlen. `null` sætter den oprindelige tekst tilbage. */
  function manualHint(problem) {
    const hint = $("[data-scan-manual-hint]", dialog());
    hint.dataset.text ??= hint.textContent;
    hint.textContent = problem || hint.dataset.text;
    hint.classList.toggle("bad", Boolean(problem));
  }

  document.addEventListener("submit", (event) => {
    const form = event.target.closest("[data-scan-manual]");
    if (!form) return;
    event.preventDefault();
    const ean = form.elements.ean.value.replace(/\s+/g, "");
    const problem = !EAN.test(ean) ? "Nummeret skal være på 8, 12, 13 eller 14 cifre."
      : !validCode(ean) ? "Et af cifrene er forkert. Tjek nummeret." : null;
    manualHint(problem);
    if (problem) return form.elements.ean.focus();
    form.reset();
    stop();
    lookup(ean).then(closeAndFocus);
  });

  // Kameraet slukkes, når arket lukkes, siden skjules eller HTMX skifter side.
  document.addEventListener("close", (event) => { if (event.target.id === "scanner") stop(); }, true);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden" && session) {
      stop();
      if (dialog()?.open) dialog().close();
    }
  });
  addEventListener("pagehide", stop);
  document.addEventListener("htmx:beforeSwap", (event) => { if (event.detail.target === document.body) stop(); });

  // "Pak ud" åbner scanneren af sig selv ved hver ny vare.
  function auto() {
    if (!noAuto && $("[data-scan-auto] [data-scan-start]") && window.isSecureContext && navigator.mediaDevices?.getUserMedia) open();
  }
  document.addEventListener("DOMContentLoaded", auto);
  document.addEventListener("htmx:afterSettle", (event) => { if (event.target === document.body) auto(); });
})();
