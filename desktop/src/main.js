// main.js - Runs last: the page-wide key and mouse handlers, then startup.

document.addEventListener("keydown", (e) => {
  const search = document.getElementById("search");
  const inSearch = document.activeElement === search;
  if (inSearch) {
    // Pass text editing through (typing, backspace, delete, punctuation);
    // only hand off to grid navigation for arrows / enter / escape.
    const nav = ["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Enter", "Escape"].includes(e.key);
    if (!nav) return;
    search.blur();
  }
  if (e.key === "/") { e.preventDefault(); search.focus(); return; }
  if (!inSearch && e.key === "s") { e.preventDefault(); navPush("settings", {}); return; }
  // Settings handles its own keys once focus is inside it (settingsKeydown);
  // a key pressed with focus elsewhere (after a mouse click, or leaving the
  // search box) brings focus back to the rail.
  const settingsRoot = app.querySelector(".settings");
  if (settingsRoot && !settingsRoot.contains(document.activeElement) &&
      ["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Enter", " "].includes(e.key)) {
    e.preventDefault();
    focusSettingsRail();
    return;
  }

  const cur = currentFocus();
  if (cur && cur.tagName === "SELECT") {
    if (e.key === "ArrowRight" || e.key === "ArrowDown") { e.preventDefault(); stepSelect(cur, 1); return; }
    if (e.key === "ArrowLeft" || e.key === "ArrowUp") { e.preventDefault(); stepSelect(cur, -1); return; }
    if (e.key === "Enter" || e.key === " ") { e.preventDefault(); return; }
  }

  switch (e.key) {
    case "ArrowLeft":  e.preventDefault(); setFocus(focusRow, focusCol - 1); break;
    case "ArrowRight": e.preventDefault(); setFocus(focusRow, focusCol + 1); break;
    case "ArrowUp":    e.preventDefault(); setFocus(focusRow - 1, focusCol); break;
    case "ArrowDown":  e.preventDefault(); setFocus(focusRow + 1, focusCol); break;
    case "Enter":
    case " ":          e.preventDefault(); activate(); break;
    case "Backspace": {
      // Back acts as "back" (close an overlay, else navigate back) - but never
      // while typing in a field, where it should delete a character.
      const t = document.activeElement;
      const typing = t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.tagName === "SELECT" || t.isContentEditable);
      if (!typing) { e.preventDefault(); goBack(); }
      break;
    }
    case "Escape": {
      // Escape closes open menus (season dropdown, source picker) rather than
      // navigating back - that's now Backspace's job.
      e.preventDefault();
      const openList = document.querySelector(".season-list.open");
      if (openList) {
        openList.classList.remove("open");
        const a = openList.querySelector(".season-item.active");
        if (a) a.classList.remove("active");
      } else {
        const overlay = document.querySelector(".overlay");
        if (overlay) closeOverlay(overlay);
      }
      break;
    }
  }
});

// Track physical pointer movement so hover-to-focus can be told apart from a
// card that merely scrolled under a stationary cursor (see the mouseenter
// guard in the card builder). A real move re-arms pointerMoved.
document.addEventListener("mousemove", () => { pointerMoved = true; });

// Clicking outside an open season dropdown closes it (dismiss the menu without
// re-clicking the season button).
document.addEventListener("click", (e) => {
  const openList = document.querySelector(".season-list.open");
  if (openList) {
    const picker = openList.closest(".ep-picker");
    if (picker && !picker.contains(e.target)) {
      openList.classList.remove("open");
      const a = openList.querySelector(".season-item.active");
      if (a) a.classList.remove("active");
    }
  }
});

// Rebuild the focus map whenever the app DOM changes (after each render).
// Not for the bars and checks on cards: they change nothing in it, and can
// come seconds after Home, when a rebuild would scroll back to the highlight.
new MutationObserver((changes) => {
  if (changes.every((c) => c.target.classList.contains("poster-wrap"))) return;
  buildFocusMap();
  scheduleDecorate();
}).observe(app, { childList: true, subtree: true });

// ---- startup grace ----
// The page loads before the backend is ready, so ask /health until it answers
// (or time out) before rendering. This turns the "frontend loads first" race
// into a brief "Starting..." state instead of a dead-end error screen.
// The backend takes its port before it's ready (server.py), so a request
// waits in line for it. Hence the limit on each: one that never gets an
// answer (the backend hangs) must end in "Backend didn't start" too.
let databaseRepair = null; // what /health says about it, until it's shown

async function ensureBackend(timeoutMs = 20000) {
  const started = Date.now();
  let left;
  while ((left = timeoutMs - (Date.now() - started)) > 0) {
    const ctl = new AbortController();
    const limit = setTimeout(() => ctl.abort(), left);
    try {
      const res = await fetch(API + "/health", { signal: ctl.signal });
      if (res.ok) {
        databaseRepair = (await res.json().catch(() => ({}))).database || databaseRepair;
        return;
      }
    } catch (_) {
      // not up yet
    } finally {
      clearTimeout(limit);
    }
    // Short: the backend is usually up within half a second, so a long
    // wait here was most of the "Starting..." time.
    await new Promise((r) => setTimeout(r, 150));
  }
  throw new Error("backend timeout");
}

// The database was missing or damaged at this start, and something is lost
// (db_copies.py). Rare and important, so a box that waits, not a note.
function showDatabaseRepair() {
  if (!databaseRepair) return;
  const { reason, copy } = databaseRepair;
  databaseRepair = null;
  const what = reason === "missing" ? "couldn't find its database" : "found its database damaged";
  const day = copy && new Date(copy + "T00:00").toLocaleDateString(undefined, { month: "long", day: "numeric" });
  alert(copy
    ? `Home Media ${what} and put back its copy of ${day}.\n\nWhat you watched since then comes back from Google Drive, `
      + "if it's connected. Settings you changed since then may have to be set again."
    : `Home Media ${what}, and there was no copy to put back, so it starts empty.\n\nYour watch history comes back `
      + "when you connect Google Drive under Settings > Accounts. The damaged file was kept.");
}

// Retry: asking again isn't enough when no backend runs, so the shell starts
// one if it has to (start_backend in lib.rs).
function askShellForBackend() {
  const p = tauriInvoke("start_backend");
  if (p) p.catch((e) => console.error("[backend] start_backend failed:", e));
}

// ---- the backend went away while the window was open ----
// Every call that gets no answer ends up here (api in core.js), and they all
// wait together. The shell starts a dead backend again within a second or two,
// so usually nothing shows but a note. Otherwise the page says so, with Retry;
// it also comes back by itself, since the downloads badge keeps asking.
let backendBackP = null;
let backendLostShown = false;

function backendGone() {
  return !booted || backendLostShown || !!backendBackP;
}

function backendBack() {
  if (!backendBackP) {
    const since = Date.now();
    backendBackP = ensureBackend().then(() => {
      if (backendLostShown) {
        backendLostShown = false;
        homeStash = null; // it can hold the "stopped" page
        const s = history.state || { view: "home", params: {} };
        renderView(s.view, s.params);
        updateBackButton();
      } else if (Date.now() - since > 500) {
        // Not for a single broken connection, which is back at once.
        toast(nowPlaying ? "The backend stopped and was started again. Playback ended."
          : "The backend stopped and was started again");
      }
      showDatabaseRepair();
      return true;
    }, () => {
      showBackendLost();
      return false;
    }).finally(() => { backendBackP = null; });
  }
  return backendBackP;
}

function showBackendLost() {
  if (leaving || (backendLostShown && app.querySelector(".boot .btn"))) return; // there already
  backendLostShown = true;
  stopPlayPoll();
  document.querySelectorAll(".overlay").forEach((o) => closeOverlay(o));
  viewGen++; // a page still waiting for data must not draw over this
  hideHero();
  showBackendDown(() => {
    askShellForBackend();
    bootScreen(["Starting..."]);
    backendBack();
  }, "The backend stopped.");
}

// The Drive pull at launch runs in the background on the backend. When it
// brings in changes (progress from the other PC), refresh Continue Watching
// once, if Home is still showing. Gives up after ~30 s.
async function watchStartupSync() {
  for (let i = 0; i < 30; i++) {
    await new Promise((r) => setTimeout(r, 1000));
    let st;
    try { st = await api("/sync/startup"); } catch (_) { continue; }
    if (!st.done) continue;
    if (st.changed > 0) {
      progressChanged();
      refreshContinueWatching(true);
    }
    return;
  }
}

// One line in backend.log per launch: how long until the backend answered and
// until Home's rows were drawn (ms since the page started loading).
function reportStartupTiming(backendMs, homeMs) {
  fetch(API + "/startup-timing", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ backend_ms: Math.round(backendMs), home_ms: Math.round(homeMs) }),
  }).catch(() => {});
}

function bootScreen(lines) {
  app.innerHTML = "";
  const box = el("div", "boot");
  for (const t of lines) box.appendChild(el("p", "muted pulse", t));
  app.appendChild(box);
  return box;
}

function showBackendDown(retryFn, text = "Backend didn't start.") {
  const box = bootScreen([text]);
  const btn = el("button", "btn", "Retry");
  btn.addEventListener("click", retryFn);
  box.appendChild(btn);
}

async function boot() {
  history.replaceState({ view: "home", params: {}, scroll: 0 }, "", "");
  bootScreen(["Starting..."]);
  try {
    await ensureBackend();
  } catch (_) {
    showBackendDown(() => { askShellForBackend(); boot(); });
    updateBackButton();
    return;
  }
  booted = true;
  const backendMs = performance.now();
  const home = renderHome();
  updateBackButton();
  startBadgePoll();
  checkForUpdateOnStartup();
  watchStartupSync();
  // renderHome resolves after the status dots; the rows are drawn before
  // that, so time the first .row appearing instead.
  waitForHomeRows().then((homeMs) => {
    reportStartupTiming(backendMs, homeMs);
    showDatabaseRepair();
  });
  home.catch(() => {});
}

function waitForHomeRows(limitMs = 30000) {
  return new Promise((resolve) => {
    const started = performance.now();
    const check = () => {
      if (app.querySelector(".row, .boot, .svc-note") || performance.now() - started > limitMs) {
        resolve(performance.now());
      } else {
        setTimeout(check, 20);
      }
    };
    check();
  });
}

boot();
