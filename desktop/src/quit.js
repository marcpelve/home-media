// quit.js - Leaving the app: the question, the last sync, then the shell's quit.

// ---- quit ----
// The power button and the window's X both quit through here: save
// progress, stop mpv, run one cloud sync, then the shell's quit_app (which
// asks the backend to shut down gracefully). The shell sends the X here
// through window.__quitFromShell instead of killing the backend.
// The power button asks first; the X doesn't (closing is the answer)
// unless downloads are running, which quitting would stop.
// Quitting goes through quit_app because window.__TAURI__ is undefined
// (withGlobalTauri is off) and WebView2 ignores window.close() on the main
// window.
const QUIT_SYNC_TIMEOUT_MS = 15000;
let quitting = false;
let leaving = false; // also while asking: a dead backend isn't waited for (api)

async function activeDownloadCount() {
  try {
    const r = await api("/downloads");
    // A season download still finding sources stops too.
    return (r.downloads || []).filter(
      d => d.status === "queued" || d.status === "downloading").length
      + (r.seasons || []).filter((j) => j.status === "running").length;
  } catch (err) {
    console.warn("[quit] couldn't list downloads:", err);
    return 0;
  }
}

function quitQuestion(active) {
  if (!active) return "Quit Home Media?";
  const what = active === 1 ? "1 download" : `${active} downloads`;
  return `${what} in progress will stop. Quit Home Media?`;
}

async function exitAndSync(opts) {
  // A click passes its event; only a plain options object counts.
  const { ask = true, reason = "quit" } =
    opts && !(opts instanceof Event) ? opts : {};
  if (quitting) return;
  leaving = true;
  // Without a backend there's nothing to ask, save or sync.
  const gone = backendGone();
  const active = gone ? 0 : await activeDownloadCount();
  if ((ask || active) && !confirm(quitQuestion(active))) {
    leaving = false;
    // The X was answered No: tell the shell, so the next X asks again
    // instead of quitting at once.
    if (reason === "close") {
      const p = tauriInvoke("cancel_close");
      if (p) p.catch(err => console.error("[quit] cancel_close failed:", err));
    }
    return;
  }
  quitting = true;
  const btn = document.getElementById("power");
  if (btn) { btn.classList.add("syncing"); btn.title = "Syncing..."; }
  try {
    if (gone) return; // straight to quit_app
    if (nowPlaying) {
      await api("/play/progress", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(nowPlaying),
      }).catch(err => console.error("[quit] save progress failed:", err));
    }
    stopPlayPoll();
    nowPlaying = null;
    await api("/play/quit", { method: "POST" })
      .catch(err => console.error("[quit] stop mpv failed:", err));
    // Bounded: an offline PC or a slow Drive must not block quitting.
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), QUIT_SYNC_TIMEOUT_MS);
    try {
      const r = await api(`/sync?reason=${reason === "close" ? "close" : "quit"}`,
        { method: "POST", signal: ctl.signal });
      if (r && r.error) console.warn("[quit] sync:", r.error);
    } catch (err) {
      console.error("[quit] sync failed:", err);
    } finally {
      clearTimeout(timer);
    }
  } finally {
    const p = tauriInvoke("quit_app");
    if (p) {
      p.catch(err => {
        console.error("[quit] quit_app failed:", err);
        quitting = leaving = false;
        if (btn) { btn.classList.remove("syncing"); btn.title = "Sync and quit"; }
      });
    } else {
      window.close(); // plain browser (dev): best effort
    }
  }
}

// Called by the shell when the window's X (or Alt+F4) is pressed.
window.__quitFromShell = () => exitAndSync({ ask: false, reason: "close" });
