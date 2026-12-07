"use strict";

(() => {
  const rootUrl = new URL(document.querySelector('meta[name="pantry-app"]').content, location.href);
  const appUrl = path => new URL(path, rootUrl).href;
  const standalone = rootUrl.pathname === "/app/";
  const listKey = "pantry.indkoeb.liste";
  const queueKey = "pantry.indkoeb.koe";
  const {toast, buzz} = window.Pantry;
  const view = () => document.querySelector("[data-shopping]");
  const empty = {lines: [], mark: 0, generated_at: null};
  const choices = new Map();
  let state = empty;
  let queue = [];
  let offline = !navigator.onLine;
  let syncing;
  let repeat = false;
  let timer;
  let pending;
  let stocking = false;

  function read(key, fallback) {
    if (!standalone) return fallback;
    try {
      return JSON.parse(localStorage.getItem(key)) ?? fallback;
    } catch {
      return fallback;
    }
  }

  function write(key, value) {
    if (!standalone) return;
    try {
      localStorage.setItem(key, JSON.stringify(value));
    } catch {
      // Listen virker stadig online, hvis browseren har blokeret lokal lagring.
    }
  }

  function forget() {
    state = empty;
    queue = [];
    write(listKey, null);
    write(queueKey, []);
  }

  function setState(next) {
    if (Date.parse(next.generated_at) < Date.parse(state.generated_at)) return;
    state = {lines: next.lines, mark: next.mark, generated_at: next.generated_at};
    write(listKey, state);
  }

  function newId() {
    return Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, "0")).join("");
  }

  function displayed() {
    const lines = new Map(state.lines.map(line => [line.key, {...line}]));
    for (const change of read(queueKey, queue)) {
      if (change.kind === "add" && !lines.has(change.line)) {
        lines.set(change.line, {key: change.line, kind: "free", title: change.text, amount: "", note: "",
                                checked: false, copy: change.text});
      } else if (change.kind === "check" && lines.has(change.line)) {
        lines.get(change.line).checked = change.checked;
      } else if (change.kind === "remove") {
        lines.delete(change.line);
      }
    }
    return [...lines.values()];
  }

  function renderChoices(row, choice) {
    const panel = row.querySelector("[data-choice]");
    panel.hidden = !choice;
    if (!choice) {
      delete panel.dataset.choiceFor;
      return;
    }
    panel.dataset.choiceFor = row.dataset.key;
    panel.querySelector("[data-question]").textContent = choice.question;
    const buttons = choice.candidates.map(candidate => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "wide";
      button.dataset.productId = candidate.product_id;
      button.textContent = candidate.name;
      return button;
    });
    panel.querySelector("[data-candidates]").replaceChildren(...buttons);
  }

  function render() {
    const root = view();
    if (!root) return;
    const lines = displayed();
    const list = root.querySelector("[data-lines]");
    const rows = new Map([...list.children].map(row => [row.dataset.key, row]));
    let next = list.firstElementChild;
    for (const line of lines) {
      const row = rows.get(line.key) ?? root.querySelector("[data-line-template]").content.firstElementChild.cloneNode(true);
      row.dataset.key = line.key;
      row.classList.toggle("checked", line.checked);
      row.querySelector("[data-check]").checked = line.checked;
      row.querySelector("[data-title]").textContent = line.title;
      row.querySelector("[data-note]").textContent = line.note;
      row.querySelector("[data-amount]").textContent = line.amount;
      row.querySelector("[data-remove]").hidden = line.kind !== "free";
      const choice = choices.get(line.key);
      if (row.shoppingChoice !== choice) {
        renderChoices(row, choice);
        row.shoppingChoice = choice;
      }
      if (row !== next) list.insertBefore(row, next);
      next = row.nextElementSibling;
      rows.delete(line.key);
    }
    rows.forEach(row => row.remove());

    const checked = lines.filter(line => line.checked).length;
    root.querySelector("[data-checked]").textContent = checked;
    root.querySelector("[data-total]").textContent = lines.length;
    const bar = root.querySelector(".progress");
    bar.setAttribute("aria-valuemax", Math.max(1, lines.length));
    bar.setAttribute("aria-valuenow", checked);
    bar.firstElementChild.style.width = `${lines.length ? 100 * checked / lines.length : 0}%`;
    root.querySelector("[data-stock]").disabled = !checked || offline || stocking ||
      Boolean(pending) || read(queueKey, queue).length !== 0;
    root.querySelector("[data-stock-label]").textContent =
      checked ? `Læg ${checked} på lager` : "Læg de afkrydsede på lager";
    root.querySelector("[data-offline]").hidden = !offline;
    root.querySelector("[data-offline]").textContent = state.generated_at
      ? "Ingen forbindelse. Dine ændringer sendes, når du er online igen."
      : "Ingen forbindelse. Åbn listen med net én gang for at gemme den på telefonen.";
    root.querySelector("[data-empty]").hidden = lines.length > 0;
    root.querySelector("[data-copy-text]").value = lines.filter(line => !line.checked).map(line => line.copy).join("\n");
  }

  async function request(path, data, keepalive = false) {
    const controller = new AbortController();
    const deadline = setTimeout(() => controller.abort(), 8000);
    try {
      return await fetch(appUrl(path), {
        cache: "no-store",
        signal: controller.signal,
        ...(data && {method: "POST", headers: {"Content-Type": "application/json"},
                     body: JSON.stringify(data), keepalive}),
      });
    } finally {
      clearTimeout(deadline);
    }
  }

  function authorized(response) {
    if (response.status !== 401) return true;
    forget();
    if (view()) location.assign(appUrl("login"));
    return false;
  }

  async function sync(forStock = false) {
    if (stocking && !forStock) return;
    if (syncing) {
      repeat = true;
      return syncing;
    }
    syncing = (async () => {
      do {
        repeat = false;
        const batch = read(queueKey, queue).slice(0, 100);
        try {
          const resp = await (batch.length
            ? request("indkoeb/aendringer", {changes: batch}) : request("indkoeb/liste"));
          if (!authorized(resp)) break;
          if (!resp.ok) throw new Error("Listen kunne ikke hentes");
          const result = await resp.json();
          setState(result);
          if (batch.length) {
            const sent = new Set(batch.map(change => change.op));
            queue = read(queueKey, queue).filter(change => !sent.has(change.op));
            write(queueKey, queue);
            result.rejected.forEach(({message}) => toast(message));
            repeat ||= queue.length > 0;
          }
          offline = false;
        } catch {
          offline = true;
          break;
        }
      } while (repeat);
      render();
    })();
    try {
      await syncing;
    } finally {
      syncing = null;
    }
  }

  function enqueue(change) {
    queue = [...read(queueKey, queue), {...change, op: newId(), at: Date.now()}];
    write(queueKey, queue);
    render();
    if (navigator.onLine) void sync();
  }

  async function stock(keys, picked = {}) {
    stocking = true;
    render();
    try {
      if (read(queueKey, queue).length) await sync(true);
      if (offline || read(queueKey, queue).length) throw new Error("Det kræver forbindelse til Pantry.");
      const resp = await request("indkoeb/paa-lager", {lines: keys, choices: picked}, true);
      if (!authorized(resp)) return;
      const result = await resp.json();
      if (!resp.ok) throw new Error(result.error || "Varerne kunne ikke lægges på lager.");
      setState(result);
      for (const outcome of result.outcomes) {
        choices.delete(outcome.key);
        if (outcome.status === "needs_choice") choices.set(outcome.key, outcome);
      }
      toast(result.message);
      buzz(10);
    } catch (error) {
      toast(error.message);
    } finally {
      stocking = false;
      render();
      if (!offline && read(queueKey, queue).length) void sync();
    }
  }

  function finish() {
    pending?.finish();
  }

  function schedule() {
    clearInterval(timer);
    if (document.hidden) return;
    if (view()) timer = setInterval(sync, 20000);
    if (view() || read(queueKey, queue).length) void sync();
  }

  function init() {
    const root = view();
    state = read(listKey, state);
    if (root) {
      const seed = JSON.parse(root.dataset.state);
      offline = !navigator.onLine || root.hasAttribute("data-offline-shell");
      if (seed.generated_at && (!state.generated_at || Date.parse(seed.generated_at) >= Date.parse(state.generated_at))) {
        setState(seed);
      }
      render();
    }
    schedule();
  }

  document.addEventListener("change", event => {
    const box = event.target.closest("[data-check]");
    if (!box || !view()?.contains(box)) return;
    enqueue({kind: "check", line: box.closest("[data-key]").dataset.key, checked: box.checked, seen: state.mark});
    buzz(box.checked ? 10 : 5);
  });
  document.addEventListener("submit", event => {
    const form = event.target;
    if (!view()?.contains(form)) return;
    if (form.matches("[data-add-line]")) {
      event.preventDefault();
      const text = form.elements.text.value.trim();
      if (!text) return;
      enqueue({kind: "add", line: "f:" + newId(), text});
      form.reset();
    } else if (form.matches("[data-choose-name]")) {
      event.preventDefault();
      const key = form.closest("[data-key]").dataset.key;
      const name = form.elements.name.value.trim();
      if (!stocking && name) void stock([key], {[key]: {name}});
    }
  });
  document.addEventListener("click", async event => {
    const button = event.target.closest("button");
    const root = view();
    if (!button || !root?.contains(button)) return;
    const key = button.closest("[data-key]")?.dataset.key;
    if (button.matches("[data-remove]")) enqueue({kind: "remove", line: key});
    if (button.matches("[data-product-id]") && !stocking) {
      void stock([key], {[key]: {product_id: Number(button.dataset.productId)}});
    }
    if (button.matches("[data-stock]")) {
      const keys = displayed().filter(line => line.checked).map(line => line.key);
      pending = toast(`Lægger ${keys.length} på lager`, {
        undo: () => { pending = null; render(); },
        done: () => { pending = null; void stock(keys); },
      });
      render();
    }
    if (button.matches("[data-copy]")) {
      const area = root.querySelector("[data-copy-text]");
      try {
        await navigator.clipboard.writeText(area.value);
        toast("Indkøbslisten er kopieret.");
      } catch {
        area.closest("details").open = true;
        area.select();
        root.querySelector("[data-copy-status]").textContent = "Markér teksten, og kopiér den.";
      }
    }
  });

  document.addEventListener("DOMContentLoaded", init);
  document.addEventListener("htmx:afterSettle", event => { if (event.target === document.body) init(); });
  document.addEventListener("htmx:confirm", finish);
  document.addEventListener("visibilitychange", () => { if (document.hidden) finish(); schedule(); });
  addEventListener("pagehide", finish);
  addEventListener("online", schedule);
  addEventListener("offline", () => { offline = true; render(); });
  addEventListener("storage", event => {
    if (event.key === listKey) state = read(listKey, empty);
    if (event.key === listKey || event.key === queueKey) render();
  });

  if (standalone && isSecureContext && "serviceWorker" in navigator) {
    let newCode = false;
    let controlled = Boolean(navigator.serviceWorker.controller);
    navigator.serviceWorker.addEventListener("controllerchange", () => {
      newCode = controlled;
      controlled = true;
    });
    navigator.serviceWorker.register(appUrl("sw.js"), {scope: rootUrl.href, updateViaCache: "none"}).then(reg => {
      document.addEventListener("visibilitychange", () => { if (!document.hidden) reg.update().catch(() => {}); });
    }).catch(() => {});
    document.addEventListener("htmx:beforeRequest", event => {
      const config = event.detail.requestConfig;
      if (newCode && config?.boosted && config.verb === "get") {
        event.preventDefault();
        location.assign(config.path);
      }
    });
  }
})();
