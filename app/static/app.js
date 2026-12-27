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

// Settings: show one section at a time.
const settingsNav = document.getElementById("settings-nav");
if (settingsNav) {
  const panes = [...document.querySelectorAll(".pane")];
  const show = () => {
    const id = panes.some((p) => "#" + p.id === location.hash) ? location.hash.slice(1) : panes[0].id;
    panes.forEach((p) => (p.hidden = p.id !== id));
    settingsNav.querySelectorAll("a").forEach((a) => {
      const on = a.getAttribute("href") === "#" + id;
      a.classList.toggle("on", on);
      if (on) a.setAttribute("aria-current", "true"); else a.removeAttribute("aria-current");
    });
    window.scrollTo(0, 0);
  };
  window.addEventListener("hashchange", show);
  show();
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
