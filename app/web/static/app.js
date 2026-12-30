// Ask before actions that are hard to undo, then show a busy label on slow forms.
document.querySelectorAll("form[data-confirm], form[data-busy]").forEach((form) => {
  form.addEventListener("submit", (event) => {
    if (form.dataset.confirm && !window.confirm(form.dataset.confirm)) { event.preventDefault(); return; }
    const btn = form.querySelector("button");
    if (form.dataset.busy && btn) { btn.disabled = true; btn.textContent = form.dataset.busy; }
  });
});

document.querySelectorAll("select.auto-submit").forEach((select) => {
  select.addEventListener("change", () => select.form.submit());
});

document.querySelectorAll("button.copy").forEach((btn) => {
  btn.addEventListener("click", async () => {
    const text = btn.dataset.copyText || document.querySelector(btn.dataset.copy)?.innerText;
    if (!text) return;
    await navigator.clipboard.writeText(text);
    const old = btn.textContent;
    btn.textContent = "Copied ✓";
    setTimeout(() => (btn.textContent = old), 1500);
  });
});

// Drag and drop for resume uploads.
document.querySelectorAll(".drop").forEach((zone) => {
  const input = zone.querySelector("input");
  ["dragenter", "dragover"].forEach((name) => zone.addEventListener(name, (e) => { e.preventDefault(); zone.classList.add("over"); }));
  ["dragleave", "drop"].forEach((name) => zone.addEventListener(name, () => zone.classList.remove("over")));
  zone.addEventListener("drop", (e) => { e.preventDefault(); if (e.dataTransfer.files.length) input.files = e.dataTransfer.files; });
});

// Settings: mark the section being read.
const settingsNav = document.getElementById("settings-nav");
if (settingsNav) {
  const panes = [...document.querySelectorAll(".pane")];
  const mark = () => {
    const atEnd = window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 4;
    const current = atEnd ? panes[panes.length - 1] : panes.filter((p) => p.getBoundingClientRect().top < 160).pop() || panes[0];
    settingsNav.querySelectorAll("a").forEach((a) => {
      const on = a.getAttribute("href") === "#" + current.id;
      a.classList.toggle("on", on);
      if (on) a.setAttribute("aria-current", "true"); else a.removeAttribute("aria-current");
    });
  };
  window.addEventListener("scroll", mark, { passive: true });
  mark();
}

// Light and dark theme. The first choice comes from the system; the slider's choice is remembered.
const theme = document.getElementById("theme");
if (theme) {
  const root = document.documentElement;
  const label = () => theme.setAttribute("aria-checked", root.dataset.theme === "dark");
  theme.addEventListener("click", () => {
    root.dataset.theme = root.dataset.theme === "dark" ? "light" : "dark";
    label();
    try { localStorage.setItem("theme", root.dataset.theme); } catch (e) { /* private window */ }
  });
  label();
}

// Forms marked data-autosave save each change by themselves.
const saveForms = [...document.querySelectorAll("form[data-autosave]")];
if (saveForms.length) {
  const state = document.createElement("div");
  state.className = "save-state";
  state.setAttribute("role", "status");
  state.hidden = true;
  document.body.append(state);
  let hide;
  const show = (text, retry) => {
    clearTimeout(hide);
    state.textContent = text;
    state.classList.toggle("error", retry !== undefined);
    if (retry) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "small-btn";
      button.textContent = "Try again";
      button.addEventListener("click", retry);
      state.append(button);
    }
    state.hidden = false;
    if (retry === undefined && text !== "Saving…") hide = setTimeout(() => (state.hidden = true), 2000);
  };

  const savers = new Map(saveForms.map((form) => {
    let timer, changed = false, saving = false;
    const send = async (leaving = false) => {
      clearTimeout(timer);
      if (saving && !leaving) return; // sent again when the current save is done
      if (!form.checkValidity()) {
        if (!leaving) show("Not saved yet. Check the marked field.", null);
        return;
      }
      changed = false;
      saving = true;
      if (!leaving) show("Saving…");
      try {
        const res = await fetch(form.action, { method: "POST", body: new FormData(form), headers: { "X-Autosave": "1" }, credentials: "same-origin", keepalive: leaving });
        if (res.redirected) { window.location.href = res.url; return; } // logged out
        if (!res.ok) throw new Error(res.status);
        const data = await res.json();
        if (!data.ok) show(data.message, null);
        else if (!changed) show("✓ Saved");
        if (data.searching !== undefined) document.getElementById("searching-off").hidden = data.searching;
        if (data.ok && data.reload) window.location.reload();
      } catch (e) {
        changed = true;
        show("Couldn't save. Is JobRadar still running?", () => send());
        return;
      } finally {
        saving = false;
      }
      if (changed) send();
    };
    form.addEventListener("submit", (event) => {
      if (event.submitter?.name) return; // a button with its own job, such as Remove my photo
      event.preventDefault();
      send();
    });
    return [form, {
      typed() { changed = true; clearTimeout(timer); timer = setTimeout(send, 900); },
      now() { changed = true; send(); },
      finish() { if (changed) send(); },
      leave() { if (changed || saving) send(true); },
    }];
  }));

  const typing = (el) => el.matches("textarea, input:not([type=checkbox], [type=radio], [type=file], [type=password])");
  // Listening on the page also covers fields that belong to a form through their form="…" attribute.
  document.addEventListener("input", (event) => {
    const el = event.target;
    if (!savers.has(el.form) || !typing(el)) return;
    if (el.dataset.mirror) {
      document.querySelectorAll(`[data-mirror="${el.dataset.mirror}"]`).forEach((other) => { if (other !== el) other.value = el.value; });
    }
    savers.get(el.form).typed();
  });
  document.addEventListener("change", (event) => {
    const saver = savers.get(event.target.form);
    if (saver) typing(event.target) ? saver.finish() : saver.now();
  });
  window.addEventListener("pagehide", () => savers.forEach((saver) => saver.leave()));
}

// Real logos. The app fetches each one once; until it is ready the coloured letter stays.
const logos = [...document.querySelectorAll("img[data-logo]")];
if (logos.length) {
  let left = 25;
  const look = async () => {
    const waiting = logos.filter((img) => !img.src && !img.closest(".names:not([open])")); // the long list only once it is opened
    if (!waiting.length) return;
    try {
      const keys = [...new Set(waiting.map((img) => img.dataset.logo))];
      const res = await fetch("/api/logos?keys=" + encodeURIComponent(keys.join(",")), { credentials: "same-origin" });
      if (!res.ok || res.redirected) return;
      const data = await res.json(), ready = new Set(data.ready);
      waiting.filter((img) => ready.has(img.dataset.logo)).forEach((img) => {
        img.addEventListener("load", () => (img.hidden = false));
        img.src = "/logos/" + img.dataset.logo;
      });
      if (data.more && --left) setTimeout(look, 2000);
    } catch (e) { /* the letters are fine */ }
  };
  look();
  document.querySelector(".names")?.addEventListener("toggle", (event) => {
    if (event.target.open) { left = 60; look(); }
  });
}

// The logo next to a list of AI models follows the choice.
document.querySelectorAll("#ai-models select").forEach((select) => select.addEventListener("change", () => {
  const chosen = select.selectedOptions[0].parentElement.dataset.ai;
  select.parentElement.querySelectorAll("span[data-ai]").forEach((logo) => (logo.hidden = logo.dataset.ai !== chosen));
}));

// A small celebration after an application, interview or offer.
const party = document.querySelector(".flash.celebrate");
if (party) {
  setTimeout(() => party.remove(), 7000);
  if (!matchMedia("(prefers-reduced-motion: reduce)").matches) {
    const canvas = Object.assign(document.createElement("canvas"), { className: "confetti", width: innerWidth, height: innerHeight });
    document.body.append(canvas);
    const ctx = canvas.getContext("2d"), colors = ["#4f46e5", "#0d9488", "#f59e0b", "#db2777", "#7c3aed", "#22c55e"];
    const bits = Array.from({ length: 130 }, (_, i) => ({
      x: innerWidth / 2, y: innerHeight - 60, vx: (Math.random() - .5) * 17, vy: -9 - Math.random() * 13,
      size: 6 + Math.random() * 6, turn: Math.random() * 6, color: colors[i % colors.length],
    }));
    const start = performance.now();
    const draw = (now) => {
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      ctx.globalAlpha = Math.max(0, 1 - (now - start) / 3000);
      for (const b of bits) {
        b.x += b.vx; b.y += b.vy; b.vy += .32; b.vx *= .99; b.turn += .12;
        ctx.save(); ctx.translate(b.x, b.y); ctx.rotate(b.turn); ctx.fillStyle = b.color;
        ctx.fillRect(-b.size / 2, -b.size / 4, b.size, b.size / 2); ctx.restore();
      }
      if (now - start < 3000) requestAnimationFrame(draw); else canvas.remove();
    };
    requestAnimationFrame(draw);
  }
}

function fmtTime(iso) {
  return iso ? new Date(iso).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "";
}

function setText(id, value) {
  const el = document.getElementById(id);
  if (el) el.textContent = value;
}

function startDashboardPolling() {
  const byId = (id) => document.getElementById(id);
  let wasRunning = false;
  const tick = async () => {
    let data;
    try {
      const res = await fetch("/api/status", { credentials: "same-origin" });
      if (!res.ok) return;
      data = await res.json();
    } catch (e) { return; }
    const a = data.agent, c = data.counts;
    setText("c-review", (c.ready || 0) + (c.matched || 0));
    setText("c-applied", (c.applied || 0) + (c.interview || 0) + (c.offer || 0) + (c.rejected || 0));
    setText("c-interview", (c.interview || 0) + (c.offer || 0));

    if (a.running) setText("agent-line", `${a.phase}… You can keep using the app or leave this open.`);
    else if (a.last_cycle_at) setText("agent-line", `Last search: ${fmtTime(a.last_cycle_at)}. Run again whenever you want new jobs.`);
    else setText("agent-line", "Searches your job portals once, picks the best matches, then stops.");
    const n = data.warnings;
    setText("run-log", n && !a.running ? `${n} ${n === 1 ? "warning" : "warnings"} in the last run. See the run log` : "Run log");
    byId("run-log").classList.toggle("warn-text", n > 0 && !a.running);
    byId("stop-form").hidden = !a.running;
    byId("run-form").hidden = a.running;
    byId("progress").hidden = !a.running;
    byId("hero").classList.toggle("busy", a.running);
    [...byId("progress").children].forEach((li, i) => {
      li.className = i + 1 < a.step ? "done" : i + 1 === a.step ? "now" : "";
    });

    if (wasRunning && !a.running) {
      // Refresh by itself unless that would close a letter being read.
      if (document.querySelector("details.kit[open]")) byId("new-results").hidden = false;
      else window.location.reload();
    }
    wasRunning = a.running;
  };
  tick();
  setInterval(tick, 3000);
}

// While a portal login window is open, reload as soon as the login has been found.
if (document.getElementById("connecting")) {
  const check = async () => {
    try {
      const res = await fetch("/api/portals", { credentials: "same-origin" });
      if (!res.ok || (await res.json()).connecting.length) return;
    } catch (e) { return; }
    clearInterval(timer);
    window.location.reload();
  };
  const timer = setInterval(check, 1000);
  document.addEventListener("visibilitychange", check);
}
