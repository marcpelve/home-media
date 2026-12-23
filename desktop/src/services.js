// services.js - The top bar's problem dots and update notice.

// ---- service status (TMDB / Torbox / Drive) --------------------------------
// A lightweight top-bar indicator: a dot per service that needs attention
// (no key / not signed in). Hovering a dot shows a box explaining how to fix
// it; "Open Settings" jumps to and highlights the relevant panel. Nothing
// renders when every service is healthy. Driven by the /status endpoints
// (they read the in-app settings table, so no external calls — stays light).
// Trakt has no dot since v0.4.3: it's only the optional history import
// (Settings), and Home's recommendations come from TMDB.
let svcStatus = null; // { tmdb: bool, torbox: bool, drive: bool }
// The shell's check_for_update result: { version, notes } or null.
let updateAvailable = null;
// A PC left on for days still learns about a release (one HTTPS request).
const UPDATE_RECHECK_MS = 12 * 60 * 60 * 1000;
let updateRecheckTimer = null;

const SVC_MESSAGES = {
  tmdb: { name: "TMDB", msg: "Not configured. Add your token to enable metadata (trending, posters, titles)." },
  torbox: { name: "Torbox", msg: "Not connected. Add your key to enable debrid downloads." },
  drive: { name: "Google Drive", msg: "Sign-in expired. Reconnect Drive to resume syncing watch progress between PCs.", panel: "sync-panel" },
};

async function getServiceStatus() {
  const [tmdb, torbox, drive] = await Promise.allSettled([
    api("/tmdb/status"),
    api("/sources/status"),
    api("/drive/status"),
  ]);
  svcStatus = {
    tmdb: tmdb.status === "fulfilled" && tmdb.value.configured,
    torbox: torbox.status === "fulfilled" && torbox.value.configured,
    // Drive is optional: no dot when it was never connected, only when a
    // connected sign-in has died (otherwise sync just quietly stops).
    drive: !(drive.status === "fulfilled" && drive.value.needs_reconnect),
  };
  return svcStatus;
}

function refreshSvcStatus() {
  return getServiceStatus().then(renderServiceStatus);
}

function renderServiceStatus() {
  const wrap = document.getElementById("svc-status");
  if (!wrap) return;
  wrap.innerHTML = "";
  if (!svcStatus) { paintSettingsFlags(); return; }
  for (const key of ["tmdb", "torbox", "drive"]) {
    if (svcStatus[key]) continue; // healthy -> no dot
    const m = SVC_MESSAGES[key];
    const dot = el("span", "svc-dot");
    dot.title = m.name + " needs attention";
    const tip = el("span", "svc-tip");
    tip.innerHTML =
      "<strong>" + m.name + "</strong>" +
      '<span class="svc-msg">' + m.msg + "</span>" +
      '<button class="svc-fix" data-panel="' + (m.panel || key + "-panel") + '">Open Settings</button>';
    dot.appendChild(tip);
    wrap.appendChild(dot);
  }
  if (updateAvailable) {
    const v = updateAvailable.version ? String(updateAvailable.version) : "";
    const dot = el("span", "svc-dot svc-dot-update");
    dot.title = "Update available";
    const tip = el("span", "svc-tip");
    tip.innerHTML =
      "<strong>Update available</strong>" +
      '<span class="svc-msg">Home Media ' + esc(v) + ' is ready to install.</span>' +
      '<button class="svc-fix" data-panel="updates-panel">Open Settings</button>';
    dot.appendChild(tip);
    wrap.appendChild(dot);
  }
  paintSettingsFlags();
}

// The Settings rail flags each category that has a problem dot.
function paintSettingsFlags() {
  const rail = document.querySelectorAll(".settings .set-cat");
  if (!rail.length) return;
  const flagged = new Set();
  if (svcStatus) {
    for (const [key, cat] of Object.entries(CAT_SVC)) if (svcStatus[key] === false) flagged.add(cat);
  }
  if (updateAvailable) flagged.add("about");
  rail.forEach((b) => b.classList.toggle("has-flag", flagged.has(b.dataset.cat)));
}

// check_for_update returns the update ({version, notes}) or null; it was
// compared with `true`, so the bubble never showed.
async function checkForUpdateOnStartup() {
  try {
    const update = await tauriInvoke("check_for_update");
    updateAvailable = update && update.version ? update : null;
  } catch (e) {
    console.warn("update check failed", e); // offline: no bubble
  }
  renderServiceStatus();
  if (!updateRecheckTimer) {
    updateRecheckTimer = setInterval(checkForUpdateOnStartup, UPDATE_RECHECK_MS);
  }
}

// One-time delegated handler: "Open Settings" from any status dot.
document.getElementById("svc-status").addEventListener("click", (e) => {
  const b = e.target.closest(".svc-fix");
  if (b) openSettingsFor(b.dataset.panel);
});

function openSettingsFor(panelId) {
  const cat = settingsCatOf(panelId);
  navPush("settings", cat ? { cat: cat.id } : {});
  // renderSettings sets the panels synchronously, so a short delay is enough to
  // scroll to + highlight the relevant one; retry briefly in case it's not up yet.
  let tries = 0;
  const go = () => {
    const p = document.getElementById(panelId);
    if (p) {
      p.scrollIntoView({ behavior: "smooth", block: "start" });
      p.classList.add("panel-highlight");
      setTimeout(() => p.classList.remove("panel-highlight"), 1600);
    } else if (++tries < 15) {
      setTimeout(go, 40);
    }
  };
  setTimeout(go, 40);
}
