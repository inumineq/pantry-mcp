// Pantry-appen: det, der får de server-renderede sider til at føles som en app. Alt virker også uden
// dette script (formularer sender, links navigerer); her kommer fortryd, ark nedefra, swipe og små
// bevægelser ovenpå. Event delegation overalt, så det også virker, når HTMX har skiftet siden.
"use strict";

(() => {
  const UNDO_MS = 8000;
  const reduced = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
  const buzz = (pattern) => { try { navigator.vibrate?.(pattern); } catch { /* ingen haptik her */ } };
  const fmt = (n) => String(Math.round(n * 1000) / 1000).replace(".", ",");
  const parse = (text) => parseFloat(String(text).trim().replace(",", "."));
  const store = {
    get(key) { try { return localStorage.getItem(key); } catch { return null; } },
    set(key, value) { try { localStorage.setItem(key, value); } catch { /* privat tilstand */ } },
  };

  // --- Toast -----------------------------------------------------------------------------------

  /** Besked nederst. Med `undo` får den en Fortryd-knap og en streg, der løber ud; `done` kaldes, når
   *  tiden er gået uden fortrydelse. Returnerer `{ close, finish }`. */
  function toast(text, { undo = null, done = null, life = undo ? UNDO_MS : 3200 } = {}) {
    const host = document.getElementById("toasts");
    if (!host) { done?.(); return { close() {}, finish() {} }; }
    const el = document.createElement("div");
    el.className = undo ? "toast" : "toast plain";
    el.style.setProperty("--life", `${life}ms`);
    const label = document.createElement("span");
    label.textContent = text;
    el.append(label);
    let settled = false;
    const close = () => {
      clearTimeout(timer);
      el.classList.add("out");
      setTimeout(() => el.remove(), 220);
    };
    const finish = () => {
      if (settled) return;
      settled = true;
      close();
      done?.();
    };
    if (undo) {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = "Fortryd";
      button.addEventListener("click", () => {
        if (settled) return;
        settled = true;
        close();
        undo();
      });
      el.append(button);
    }
    const timer = setTimeout(finish, life);
    host.append(el);
    return { close, finish };
  }

  // --- Svar, der ikke er en side fra appen ---------------------------------------------------------
  // HTMX bytter kun appens egne sider ind (HTML med 2xx eller 4xx). En serverfejl, en proxys fejlside
  // eller FastAPI's JSON-fejl ville ellers erstatte hele appen med rå tekst.

  const toLogin = () => location.assign("/app/login");

  document.addEventListener("htmx:beforeSwap", (event) => {
    const { xhr } = event.detail;
    if (xhr.status === 401) {
      event.detail.shouldSwap = false;
      toLogin();
    } else if (event.detail.shouldSwap && !xhr.getResponseHeader("Content-Type")?.startsWith("text/html")) {
      event.detail.shouldSwap = false;
      event.detail.isError = true;
    }
  });
  // Navneforslagene spørger serveren igen og igen, mens der skrives, så samme fejl vises kun én ad gangen.
  const problem = (text) => {
    if (![...document.querySelectorAll(".toast span")].some((span) => span.textContent === text)) toast(text);
  };
  document.addEventListener("htmx:responseError", () => problem("Pantry svarede med en fejl. Prøv igen."));
  document.addEventListener("htmx:sendError", () => problem("Ingen forbindelse til Pantry. Tjek nettet, og prøv igen."));

  // --- Brugt, halvt, flyt, kassér: vis det med det samme, send det efter fortrydelsesfristen ------

  const pending = new Map(); // vare-id → { finish } for handlinger, der endnu ikke er sendt

  function leave(el) {
    const height = el.offsetHeight;
    el.style.overflow = "hidden";
    const anim = el.animate(
      [
        { height: `${height}px`, opacity: 1, transform: "none" },
        { height: `${height}px`, opacity: 0, transform: "translateX(-48px)", offset: 0.5 },
        { height: "0px", opacity: 0, transform: "translateX(-48px)" },
      ],
      { duration: reduced() ? 1 : 420, easing: "cubic-bezier(.16, 1, .3, 1)", fill: "forwards" },
    );
    anim.finished.then(() => { el.hidden = true; }).catch(() => {});
    return () => {
      anim.cancel();
      el.hidden = false;
      el.style.overflow = "";
      if (!reduced()) el.animate([{ opacity: 0, transform: "translateX(-24px)" }, { opacity: 1, transform: "none" }],
        { duration: 260, easing: "cubic-bezier(.16, 1, .3, 1)" });
    };
  }

  function setQuantity(el, text) {
    const out = el.querySelector("[data-qty]");
    if (!out) return () => {};
    const before = out.textContent;
    out.textContent = text;
    out.classList.remove("tick");
    void out.offsetWidth;
    out.classList.add("tick");
    return () => { out.textContent = before; };
  }

  async function send(form, body) {
    const resp = await fetch(form.action, {
      method: "POST", body, credentials: "same-origin", keepalive: true, headers: { "HX-Request": "true" },
    });
    const tpl = document.createElement("template");
    tpl.innerHTML = await resp.text();
    return { ok: resp.ok, status: resp.status, card: tpl.content.querySelector(".item") };
  }

  /** Returnerer false, hvis siden ikke viser varen (så sender browseren formularen selv). */
  function act(form, submitter) {
    const source = form.closest("[data-sheet-body]") || form.closest("[data-item]");
    const id = source?.dataset.itemId || source?.dataset.item;
    const targets = id ? [...document.querySelectorAll(`main [data-item="${id}"]`)] : [];
    if (!targets.length) return false;

    const kind = form.dataset.act;
    const { name, unit } = source.dataset;
    const quantity = parseFloat(source.dataset.quantity);
    const body = new URLSearchParams(new FormData(form));
    if (submitter?.name) body.set(submitter.name, submitter.value);
    form.closest("dialog")?.close();
    pending.get(id)?.finish();

    let restore;
    let text;
    if (kind === "halvt") {
      const undos = targets.map((el) => setQuantity(el, `${fmt(quantity / 2)} ${unit}`));
      restore = () => undos.forEach((undo) => undo());
      text = `Halvt brugt: ${name}`;
    } else {
      const undos = targets.map(leave);
      restore = () => undos.forEach((undo) => undo());
      text = { brugt: `Brugt: ${name}`, kasser: `Kasseret: ${name}`,
               flyt: `Flyttet til ${submitter?.dataset.label || "en anden zone"}: ${name}` }[kind];
    }
    buzz(12);

    const commit = async () => {
      pending.delete(id);
      let result;
      try { result = await send(form, body); } catch { result = { ok: false, card: null }; }
      if (result.status === 401) return toLogin();
      const card = result.card;
      const shown = targets.find((el) => el.classList.contains("item"));
      if (!result.ok || !card) {
        restore();
        toast("Det blev ikke gemt. Tjek forbindelsen, og prøv igen.");
      } else if (card.querySelector(".error")) {
        restore();
        if (shown) shown.replaceWith(card);
        else toast(card.querySelector(".error").textContent);
        buzz([30, 60, 30]);
      } else if (card.classList.contains("done")) {
        targets.forEach((el) => {
          const group = el.closest(".group");
          el.remove();
          if (group && !group.querySelector(".item")) group.remove();
        });
      } else if (shown) {
        shown.replaceWith(card);
      }
    };
    const entry = toast(text, {
      undo: () => { pending.delete(id); restore(); buzz(8); },
      done: () => { entry.sent = commit(); },
    });
    pending.set(id, entry);
    return true;
  }

  /** Send alt, der venter, og vent på svaret. Kaldes før navigation, så næste side er opdateret. */
  async function flush() {
    const entries = [...pending.values()];
    entries.forEach((entry) => entry.finish());
    await Promise.all(entries.map((entry) => entry.sent));
  }

  document.addEventListener("submit", (event) => {
    const form = event.target.closest("form[data-act]");
    if (form && act(form, event.submitter)) event.preventDefault();
  });
  document.addEventListener("htmx:confirm", (event) => {
    if (!pending.size) return;
    event.preventDefault();
    flush().then(() => event.detail.issueRequest(true));
  });
  addEventListener("pagehide", () => { pending.forEach((entry) => entry.finish()); });
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") pending.forEach((entry) => entry.finish());
  });

  // --- Et tryk sender én gang ----------------------------------------------------------------------
  // HTMX stiller et tryk mere i kø, mens svaret er undervejs, og så bliver varen oprettet to gange.
  // Knapperne er derfor slået fra imens.

  const busy = (form, on) => form.querySelectorAll("button").forEach((button) => { button.disabled = on; });
  document.addEventListener("htmx:beforeRequest", (event) => {
    if (event.target instanceof HTMLFormElement) busy(event.target, true);
  });
  document.addEventListener("htmx:afterRequest", (event) => {
    if (event.target instanceof HTMLFormElement) busy(event.target, false);
  });
  // Sender browseren selv, slås knapperne først fra bagefter, så den trykkede knaps værdi kommer med.
  document.addEventListener("submit", (event) => {
    setTimeout(() => { if (!event.defaultPrevented) busy(event.target, true); });
  });

  // --- Swipe til venstre på en vare = Brugt -------------------------------------------------------

  let swipe = null;
  let swallowClick = false;
  document.addEventListener("pointerdown", (event) => {
    if (event.pointerType === "mouse") return;
    const slide = event.target.closest(".item-slide");
    if (!slide || event.target.closest("button, .button")) return;
    swipe = { slide, item: slide.parentElement, x: event.clientX, y: event.clientY, dx: 0, active: false };
  });
  document.addEventListener("pointermove", (event) => {
    if (!swipe) return;
    const dx = event.clientX - swipe.x;
    const dy = event.clientY - swipe.y;
    if (!swipe.active) {
      if (Math.abs(dy) > 10 && Math.abs(dy) > Math.abs(dx)) { swipe = null; return; }
      if (dx > -10) return;
      swipe.active = true;
      swipe.item.classList.add("swiping");
    }
    swipe.dx = Math.min(0, dx);
    swipe.slide.style.transform = `translateX(${swipe.dx}px)`;
  });
  const endSwipe = (event) => {
    if (!swipe) return;
    const { slide, item, dx, active } = swipe;
    swipe = null;
    if (!active) return;
    swallowClick = true;
    setTimeout(() => { swallowClick = false; }, 300);
    item.classList.remove("swiping");
    slide.style.transform = "";
    const far = dx < -Math.min(130, item.offsetWidth * 0.35);
    if (far && event.type === "pointerup") {
      const form = item.querySelector('form[data-act="brugt"]');
      if (form) act(form, null);
    }
  };
  document.addEventListener("pointerup", endSwipe);
  document.addEventListener("pointercancel", endSwipe);
  document.addEventListener("click", (event) => {
    if (swallowClick) { event.preventDefault(); event.stopPropagation(); }
  }, true);

  // --- Ark nedefra ---------------------------------------------------------------------------------

  async function openSheet(href) {
    const dialog = document.getElementById("sheet");
    if (!dialog?.showModal) { location.href = href; return; }
    try {
      const resp = await fetch(href, { credentials: "same-origin" });
      const doc = new DOMParser().parseFromString(await resp.text(), "text/html");
      const body = doc.querySelector("[data-sheet-body]");
      if (!resp.ok || !body) { location.href = href; return; }
      dialog.querySelector("[data-sheet-target]").replaceChildren(document.importNode(body, true));
      dialog.showModal();
      buzz(8);
    } catch {
      location.href = href;
    }
  }

  document.addEventListener("click", (event) => {
    const link = event.target.closest("a[data-sheet]");
    if (link && !event.metaKey && !event.ctrlKey) {
      event.preventDefault();
      openSheet(link.href);
      return;
    }
    // Tryk uden for arket lukker det.
    const dialog = event.target.closest("dialog.sheet");
    if (dialog && event.target === dialog) {
      const box = dialog.getBoundingClientRect();
      if (event.clientY < box.top || event.clientX < box.left || event.clientX > box.right) dialog.close();
    }
  });

  let drag = null;
  document.addEventListener("pointerdown", (event) => {
    const grab = event.target.closest("[data-sheet-grab]");
    if (grab) drag = { dialog: grab.closest("dialog"), y: event.clientY, dy: 0 };
  });
  document.addEventListener("pointermove", (event) => {
    if (!drag) return;
    drag.dy = Math.max(0, event.clientY - drag.y);
    drag.dialog.style.transition = "none";
    drag.dialog.style.transform = `translateY(${drag.dy}px)`;
  });
  const endDrag = () => {
    if (!drag) return;
    const { dialog, dy } = drag;
    drag = null;
    dialog.style.transition = "";
    dialog.style.transform = "";
    if (dy > 90) dialog.close();
  };
  document.addEventListener("pointerup", endDrag);
  document.addEventListener("pointercancel", endDrag);

  // --- Plus og minus ved talfelter -----------------------------------------------------------------

  document.addEventListener("click", (event) => {
    const button = event.target.closest("[data-step]");
    if (!button) return;
    const input = button.closest(".stepper").querySelector("input");
    // Et tomt felt tæller fra det foreslåede tal i pladsholderen.
    const current = parse(input.value.trim() === "" ? input.placeholder || "0" : input.value);
    input.value = fmt(Number.isFinite(current) ? Math.max(0, current + Number(button.dataset.step)) : 0);
    input.dispatchEvent(new Event("input", { bubbles: true }));
    buzz(6);
  });

  // --- Indkøb: kryds af, tæl og kopiér -------------------------------------------------------------

  function refreshShopping(root) {
    const boxes = [...root.querySelectorAll("[data-line]")];
    const checked = boxes.filter((box) => box.checked).length;
    root.querySelector("[data-checked]").textContent = checked;
    const bar = root.querySelector(".progress");
    bar.setAttribute("aria-valuenow", checked);
    bar.firstElementChild.style.width = `${boxes.length ? (100 * checked) / boxes.length : 0}%`;
    root.querySelector("[data-all-checked]").hidden = checked !== boxes.length;
    return boxes;
  }

  function initShopping() {
    const root = document.querySelector("[data-shopping]");
    if (!root) return;
    let saved = [];
    try { saved = JSON.parse(store.get("pantry.shopping") || "[]"); } catch { /* start forfra */ }
    root.querySelectorAll("[data-line]").forEach((box) => { box.checked = saved.includes(box.dataset.line); });
    refreshShopping(root);
  }

  document.addEventListener("change", (event) => {
    const box = event.target.closest("[data-line]");
    if (!box) return;
    const boxes = refreshShopping(box.closest("[data-shopping]"));
    store.set("pantry.shopping", JSON.stringify(boxes.filter((b) => b.checked).map((b) => b.dataset.line)));
    buzz(box.checked ? 10 : 5);
  });

  document.addEventListener("click", async (event) => {
    const button = event.target.closest("[data-copy]");
    if (!button) return;
    const root = button.closest("[data-shopping]");
    const status = root.querySelector("[data-copy-status]");
    const lines = [...root.querySelectorAll("[data-line]")].filter((box) => !box.checked).map((box) => box.dataset.line);
    const text = lines.join("\n");
    try {
      await navigator.clipboard.writeText(text);
      status.textContent = "";
      toast(lines.length ? `Kopieret: ${lines.length} ${lines.length === 1 ? "vare" : "varer"}` : "Alt er krydset af.");
      buzz(10);
    } catch {
      const area = root.querySelector("[data-copy-text]");
      area.value = text;
      area.closest("details").open = true;
      area.select();
      status.textContent = "Markér teksten, og kopiér den.";
    }
  });

  // --- Tal, der tæller op --------------------------------------------------------------------------

  function countUp() {
    if (reduced()) return;
    document.querySelectorAll("[data-count]").forEach((el) => {
      const goal = Number(el.dataset.count);
      if (!goal || el.dataset.counted) return;
      el.dataset.counted = "1";
      const start = performance.now();
      const frame = (now) => {
        const t = Math.min(1, (now - start) / 450);
        el.textContent = Math.round(goal * (1 - (1 - t) ** 3));
        if (t < 1) requestAnimationFrame(frame);
      };
      requestAnimationFrame(frame);
    });
  }

  // --- Introduktion --------------------------------------------------------------------------------

  let installPrompt = null;
  addEventListener("beforeinstallprompt", (event) => {
    event.preventDefault();
    installPrompt = event;
    document.querySelectorAll("[data-install]").forEach((button) => { button.hidden = false; });
  });

  function platform() {
    if (matchMedia("(display-mode: standalone)").matches || navigator.standalone) return "installed";
    const ua = navigator.userAgent;
    if (/iPad|iPhone|iPod/.test(ua) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1)) return "ios";
    if (/Android/.test(ua)) return "android";
    return "";
  }

  function slideState(root) {
    const slides = root.querySelector("[data-slides]");
    const count = slides.children.length;
    const index = Math.min(count - 1, Math.round(slides.scrollLeft / slides.clientWidth));
    return { slides, count, index };
  }

  function refreshOnboarding(root) {
    const { count, index } = slideState(root);
    root.querySelectorAll("[data-dots] i").forEach((dot, n) => dot.classList.toggle("on", n === index));
    root.querySelector("[data-onboarding-next]").textContent = index === count - 1 ? "Kom i gang" : "Næste";
  }

  function initOnboarding() {
    const root = document.querySelector("[data-onboarding]");
    if (!root) return;
    const box = root.querySelector("[data-platform-box]");
    const kind = platform();
    if (kind) box.dataset.show = kind;
    box.querySelector('[data-platform="installed"]').hidden = kind !== "installed";
    if (installPrompt) root.querySelector("[data-install]").hidden = false;
    const { slides } = slideState(root);
    slides.addEventListener("scroll", () => refreshOnboarding(root), { passive: true });
    refreshOnboarding(root);
  }

  document.addEventListener("click", async (event) => {
    const next = event.target.closest("[data-onboarding-next]");
    if (next) {
      const { slides, count, index } = slideState(next.closest("[data-onboarding]"));
      if (index < count - 1) {
        event.preventDefault();
        event.stopPropagation();
        slides.scrollTo({ left: (index + 1) * slides.clientWidth, behavior: reduced() ? "auto" : "smooth" });
        buzz(6);
        return;
      }
    }
    if (event.target.closest("[data-onboarding-done]")) store.set("pantry.onboarded", "1");

    if (event.target.closest("[data-install]") && installPrompt) {
      installPrompt.prompt();
      installPrompt = null;
      event.target.closest("[data-install]").hidden = true;
    }

    const ask = event.target.closest("[data-camera-ask]");
    if (ask) {
      const status = ask.parentElement.querySelector("[data-camera-status]");
      if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
        status.textContent = "Kameraet virker kun på en https-adresse. Indtil da kan du skrive nummeret under stregkoden.";
        return;
      }
      try {
        const stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" }, audio: false });
        stream.getTracks().forEach((track) => track.stop());
        status.textContent = "Kameraet er klar.";
        ask.disabled = true;
        buzz(12);
      } catch (error) {
        status.textContent = error.name === "NotAllowedError"
          ? "Kameraet er blokeret. Du kan give lov i browserens indstillinger for siden."
          : "Vi fandt ikke et kamera på enheden. Du kan skrive nummeret i stedet.";
      }
    }
  }, true);

  // --- Start ---------------------------------------------------------------------------------------

  function init() {
    initShopping();
    initOnboarding();
    countUp();
    if (document.querySelector("main [data-haptic]")) buzz(15);
  }
  document.addEventListener("DOMContentLoaded", init);
  document.addEventListener("htmx:afterSettle", (event) => { if (event.target === document.body) init(); });

  window.Pantry = { toast, buzz, reduced };
})();
