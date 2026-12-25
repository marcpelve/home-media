// accounts.js - The Accounts panels in Settings: Trakt, sync, TMDB and Torbox.

async function loadTraktStatus() {
  const panel = document.getElementById("trakt-panel");
  if (!panel) return;
  let st;
  try { st = await api("/trakt/status"); }
  catch (e) { panel.innerHTML = '<h2>Trakt</h2><p class="muted">Status unavailable.</p>'; return; }
  if (st.authenticated) {
    let syncLine = "";
    if (st.last_sync) {
      syncLine = '<p class="muted">Last sync: ' + esc(st.last_sync.last_sync_at) +
        (st.last_sync.last_error ? ' &mdash; ' + esc(st.last_sync.last_error) : '') + '</p>';
    }
    panel.innerHTML = '<h2>Trakt</h2>' +
      '<p>Connected as <strong>' + esc(st.username || "unknown") + '</strong></p>' +
      syncLine +
      '<button class="btn" id="trakt-sync">Import from Trakt</button>' +
      '<p class="trakt-msg muted" id="trakt-msg"></p>';
    const b = document.getElementById("trakt-sync");
    if (b) b.addEventListener("click", doTraktSync);
  } else {
    panel.innerHTML = '<h2>Trakt</h2>' +
      '<p class="muted">Optional. Sign in to import your Trakt watch history one time.</p>' +
      '<button class="btn" id="trakt-signin">Sign in with Trakt</button>' +
      '<div class="trakt-auth-flow" id="trakt-auth-flow"></div>';
    const b = document.getElementById("trakt-signin");
    if (b) b.addEventListener("click", startTraktAuth);
  }
}

let traktPollTimer = null;
async function startTraktAuth() {
  const flow = document.getElementById("trakt-auth-flow");
  if (!flow) return;
  flow.innerHTML = '<p class="muted">Requesting code&hellip;</p>';
  let res;
  try { res = await api("/trakt/auth", { method: "POST" }); }
  catch (e) { flow.innerHTML = '<p class="muted">Could not start sign-in: ' + esc(e.message) + '</p>'; return; }
  flow.innerHTML =
    '<p>Enter this code at the link, then approve:</p>' +
    '<div class="user-code">' + esc(res.user_code) + '</div>' +
    '<button class="btn" id="trakt-open-link">Open ' + esc(res.verification_url) + '</button>' +
    '<p class="trakt-msg muted">Waiting for approval&hellip;</p>';
  const ob = document.getElementById("trakt-open-link");
  if (ob) ob.addEventListener("click", () => openExternal(res.verification_url));
  pollTraktAuth();
}

function pollTraktAuth() {
  if (traktPollTimer) clearInterval(traktPollTimer);
  traktPollTimer = setInterval(async () => {
    let st;
    try { st = await api("/trakt/auth"); } catch (e) { return; }
    const msg = document.querySelector("#trakt-auth-flow .trakt-msg");
    if (st.status === "authorized") {
      clearInterval(traktPollTimer); traktPollTimer = null;
      if (msg) msg.textContent = "Connected as " + (st.username || "your account") + ".";
      setTimeout(() => { loadTraktStatus(); refreshSvcStatus(); }, 800);
    } else if (st.status === "expired") {
      clearInterval(traktPollTimer); traktPollTimer = null;
      if (msg) msg.textContent = "The code expired. Sign in again.";
    }
  }, 5000);
}

async function doTraktSync() {
  const msg = document.getElementById("trakt-msg");
  if (msg) msg.textContent = "Importing&hellip;";
  let res;
  try { res = await api("/trakt/import", { method: "POST" }); }
  catch (e) { if (msg) msg.textContent = "Import failed: " + e.message; return; }
  if (msg) msg.textContent = res.error
    ? "Import: " + res.error
    : "Imported " + res.imported + " items.";
  setTimeout(loadTraktStatus, 600);
}

/* Settings: sync panel (device, drive connect/creds, sync now) */
// sync_status times are UTC in SQLite form ("2026-12-15 09:30:27"); shown
// raw they read as local time, hours off. Unparseable values are shown as is.
function fmtSyncTime(s) {
  const d = new Date(String(s).replace(" ", "T") + "Z");
  if (isNaN(d.getTime())) return String(s);
  return d.toLocaleString(undefined, { year: "numeric", month: "short", day: "numeric",
    hour: "numeric", minute: "2-digit" });
}

async function loadSyncStatus() {
  const panel = document.getElementById("sync-panel");
  if (!panel) return;
  let s, d;
  try {
    [s, d] = await Promise.all([api("/settings"), api("/drive/status")]);
  } catch (e) {
    panel.innerHTML = '<h2>Google Drive</h2><p class="muted">Status unavailable.</p>';
    return;
  }
  const syncInfo = s.sync || {};
  const lastSync = syncInfo.last_sync || null;
  const pending = syncInfo.pending_count != null ? syncInfo.pending_count : 0;

  let html = '<h2>Google Drive</h2>';

  // 1. Device (read-only: this machine's id, defaults to the Windows username)
  html += '<p class="muted">Device: ' + esc(s.device_id || "") + '</p>';

  // 2. Drive
  if (s.drive_connected && s.drive_auth_error) {
    // Google refused the stored sign-in (expired/revoked): sync is paused
    // until the user signs in again. Same button id as the first-time
    // connect, so one handler runs the browser flow for both.
    html += '<p class="sync-warn">Drive: ' + esc(s.drive_auth_error) + '</p>' +
      '<button class="btn" id="sync-drive-connect">Reconnect Drive</button> ' +
      '<a href="#" id="sync-drive-disconnect" class="creds-toggle">Disconnect</a>' +
      '<p class="trakt-msg muted" id="sync-connect-msg"></p>';
  } else if (s.drive_connected) {
    // Reconnect stays available even when things look healthy: Google can
    // revoke a sign-in at any time, and the app only notices on next sync.
    html += '<p class="muted">Drive: connected &check; &mdash; ' +
      '<a href="#" id="sync-drive-connect" class="creds-toggle">Reconnect</a> &middot; ' +
      '<a href="#" id="sync-drive-disconnect" class="creds-toggle">Disconnect</a></p>' +
      '<p class="trakt-msg muted" id="sync-connect-msg"></p>';
  } else {
    html += '<button class="btn" id="sync-drive-connect">Connect Drive</button>' +
      '<p class="trakt-msg muted" id="sync-connect-msg"></p>';
  }

  // Drive credentials: collapsible block, open by default only until the
  // client id has been set. The link below re-opens it any time. Left out
  // when this build has its own (every release), unless this PC has one
  // saved, which then is the one used.
  const credsOpen = !s.drive_client_id;
  if (!s.drive_client_built_in || s.drive_client_id) html +=
    '<p><a href="#" id="sync-drive-creds-toggle" class="creds-toggle">Drive credentials</a></p>' +
    '<div id="sync-drive-creds"' + (credsOpen ? '' : ' style="display:none"') + '>' +
    '<p class="muted">OAuth credentials ' +
    '<span class="info-tip" data-tip="OAuth credentials from your Google Cloud project. Get them at console.cloud.google.com &rarr; APIs &amp; Services &rarr; Credentials &rarr; your Desktop OAuth client &rarr; Client ID and Client Secret. You only set these once.">?</span></p>' +
    '<input type="text" class="key-input" id="sync-drive-client-id" placeholder="Drive client ID" value="' + esc(s.drive_client_id || "") + '" autocomplete="off" spellcheck="false">' +
    '<input type="password" class="key-input" id="sync-drive-client-secret" placeholder="Client secret" autocomplete="off" spellcheck="false">' +
    '<button class="btn" id="sync-drive-creds-save">Save</button>' +
    '<p class="trakt-msg muted" id="sync-drive-msg"></p>' +
    '</div>';

  // 3. Sync now + last sync info
  html +=
    '<button class="btn" id="sync-now">Sync now</button>' +
    '<p class="trakt-msg muted" id="sync-now-msg"></p>';
  if (lastSync) {
    let lastLine = "Last sync: " + (lastSync.last_sync_at ? esc(fmtSyncTime(lastSync.last_sync_at)) : "");
    // A full sync stamps both with the same time; only a differing push time adds anything.
    if (lastSync.last_push_at && lastSync.last_push_at !== lastSync.last_sync_at)
      lastLine += " &mdash; pushed: " + esc(fmtSyncTime(lastSync.last_push_at));
    if (lastSync.last_error) lastLine += " &mdash; error: " + esc(lastSync.last_error);
    html += '<p class="muted">' + lastLine + '</p>';
  }
  html += '<p class="muted">pending: ' + esc(String(pending)) + '</p>';

  panel.innerHTML = html;

  // Toggle the Drive credentials block open/closed
  const credsToggle = document.getElementById("sync-drive-creds-toggle");
  if (credsToggle) credsToggle.addEventListener("click", (e) => {
    e.preventDefault();
    const block = document.getElementById("sync-drive-creds");
    if (block) block.style.display = block.style.display === "none" ? "" : "none";
  });

  // Drive credentials save. A blank secret keeps the stored one (partial
  // update); a secret is required only when nothing is saved yet.
  const credsSave = document.getElementById("sync-drive-creds-save");
  if (credsSave) credsSave.addEventListener("click", async () => {
    const idInput = document.getElementById("sync-drive-client-id");
    const secInput = document.getElementById("sync-drive-client-secret");
    const msg = document.getElementById("sync-drive-msg");
    const cid = idInput ? idInput.value.trim() : "";
    const csec = secInput ? secInput.value.trim() : "";
    if (!cid && !csec) { if (msg) msg.textContent = "Enter the client ID and secret."; return; }
    if (!csec && !s.drive_client_id) { if (msg) msg.textContent = "Enter the client secret."; return; }
    if (msg) msg.textContent = "Saving\u2026";
    const body = {};
    if (cid) body.drive_client_id = cid;
    if (csec) body.drive_client_secret = csec;
    try {
      await api("/settings", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      loadSyncStatus();
    } catch (e) { if (msg) msg.textContent = "Save failed: " + e.message; }
  });

  // Drive connect / reconnect. While the browser flow is in flight the
  // button is disabled and a "cancel" link stops the wait; timeout also
  // re-renders the panel clean so the button is always usable again.
  // The wait ends when the attempt is no longer pending (the callback
  // clears it on success AND on failure), not when tokens exist: on a
  // reconnect the old tokens are still stored, so "connected" was true
  // before the user had even signed in.
  let pollTimer = null;
  const stopPoll = () => { if (pollTimer) { clearInterval(pollTimer); pollTimer = null; } };
  const connBtn = document.getElementById("sync-drive-connect");
  if (connBtn) connBtn.addEventListener("click", async (ev) => {
    ev.preventDefault(); // the healthy-state Reconnect is a link
    // A link can't be disabled, so guard against starting two flows.
    if (connBtn.dataset.busy) return;
    connBtn.dataset.busy = "1";
    const msg = document.getElementById("sync-connect-msg");
    connBtn.disabled = true;
    if (msg) msg.textContent = "Starting\u2026";
    try {
      const res = await api("/drive/connect", { method: "POST" });
      openExternal(res.authorization_url);
      if (msg) {
        msg.innerHTML = 'Waiting for browser authorization\u2026 ' +
          '<a href="#" id="sync-connect-cancel" class="creds-toggle">cancel</a>';
        const cancel = document.getElementById("sync-connect-cancel");
        if (cancel) cancel.addEventListener("click", (e) => {
          e.preventDefault();
          stopPoll();
          loadSyncStatus();
        });
      }
      // Poll /drive/status every ~2s for up to ~3 min (Google's screens,
      // account picker and "unverified app" warning take a while).
      let attempts = 0;
      pollTimer = setInterval(async () => {
        attempts++;
        if (attempts > 90) {
          stopPoll();
          loadSyncStatus();
          return;
        }
        try {
          const st = await api("/drive/status");
          if (st.pending) return; // still in the browser
          stopPoll();
          await loadSyncStatus();
          refreshSvcStatus();
          const m = document.getElementById("sync-connect-msg");
          if (st.connect_error) {
            if (m) m.textContent = st.connect_error;
          } else if (st.connected && !st.needs_reconnect) {
            if (m) m.textContent = "Drive connected. Syncing\u2026";
            // Sync right away so the other PC's progress shows up now,
            // not on the next 5-minute tick.
            try { await api("/sync", { method: "POST" }); } catch (_) {}
            loadSyncStatus();
          }
        } catch (_) { /* keep polling */ }
      }, 2000);
    } catch (e) {
      connBtn.disabled = false;
      delete connBtn.dataset.busy;
      if (msg) msg.textContent = "Connect failed: " + e.message;
    }
  });

  // Drive disconnect: forget the stored sign-in (nothing on Drive changes).
  const discLink = document.getElementById("sync-drive-disconnect");
  if (discLink) discLink.addEventListener("click", async (e) => {
    e.preventDefault();
    if (!confirm("Disconnect Google Drive? Watch progress stops syncing between PCs until you connect again. Nothing in your Drive is deleted.")) return;
    try { await api("/drive/disconnect", { method: "POST" }); } catch (err) {
      alert("Couldn't disconnect Google Drive: " + err.message);
    }
    stopPoll();
    await loadSyncStatus();
    refreshSvcStatus();
  });

  // Sync now
  const syncBtn = document.getElementById("sync-now");
  if (syncBtn) syncBtn.addEventListener("click", async () => {
    const msg = document.getElementById("sync-now-msg");
    // Read before disabling: a disabled button loses focus.
    const hadFocus = document.activeElement === syncBtn;
    syncBtn.disabled = true;
    if (msg) msg.textContent = "Syncing\u2026";
    let text;
    try {
      const res = await api("/sync", { method: "POST" });
      if (res.error) {
        text = res.error;
      } else {
        text = "Synced: " + (res.pushed || 0) + " pushed, " + (res.pulled || 0) + " pulled";
        if (res.pulled) progressChanged();
      }
    } catch (e) {
      text = "Sync failed: " + e.message;
    }
    // Re-render so "Last sync" and "pending" show this sync, not the values
    // from when the panel opened. That replaces the button and the message,
    // so the result is written into the new message and focus goes back to
    // the new button (Settings moves real focus; it would otherwise drop).
    await loadSyncStatus();
    const newMsg = document.getElementById("sync-now-msg");
    if (newMsg) newMsg.textContent = text;
    const newBtn = document.getElementById("sync-now");
    if (newBtn && hadFocus) newBtn.focus();
    else if (newBtn === syncBtn) syncBtn.disabled = false;
  });
}

/* Settings: TMDB API token (stored in-app, validated on save) */
async function loadTmdbStatus() {
  const panel = document.getElementById("tmdb-panel");
  if (!panel) return;
  let st;
  try { st = await api("/tmdb/status"); }
  catch (e) { panel.innerHTML = '<h2>TMDB</h2><p class="muted">Status unavailable.</p>'; return; }
  if (st.configured) {
    panel.innerHTML = '<h2>TMDB</h2>' +
      '<p>Connected. Metadata (posters, stills, titles) is enabled.</p>' +
      '<button class="btn" id="tmdb-remove">Remove token</button>' +
      '<p class="trakt-msg muted" id="tmdb-msg"></p>';
    const b = document.getElementById("tmdb-remove");
    if (b) b.addEventListener("click", removeTmdbKey);
  } else {
    panel.innerHTML = '<h2>TMDB</h2>' +
      '<p class="muted">Not connected. Add your TMDB v4 token to enable metadata lookups.</p>' +
      '<input type="password" class="key-input" id="tmdb-key" placeholder="TMDB v4 read token" autocomplete="off" spellcheck="false">' +
      '<button class="btn" id="tmdb-save">Save token</button> ' +
      '<button class="btn btn-ghost" id="tmdb-getkey">Get a token</button>' +
      '<p class="trakt-msg muted" id="tmdb-msg"></p>';
    const b = document.getElementById("tmdb-save");
    if (b) b.addEventListener("click", saveTmdbKey);
    const g = document.getElementById("tmdb-getkey");
    if (g) g.addEventListener("click", () => openExternal("https://www.themoviedb.org/settings/api"));
  }
}

async function saveTmdbKey() {
  const input = document.getElementById("tmdb-key");
  const msg = document.getElementById("tmdb-msg");
  const key = input ? input.value.trim() : "";
  if (!key) { if (msg) msg.textContent = "Enter a token first."; return; }
  if (msg) msg.textContent = "Saving&hellip;";
  try {
    await api("/tmdb/auth", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ key }),
    });
    loadTmdbStatus();
    refreshSvcStatus();
  } catch (e) {
    if (msg) msg.textContent = "Save failed: " + e.message;
  }
}

async function removeTmdbKey() {
  try {
    await api("/tmdb/auth", { method: "DELETE" });
    loadTmdbStatus();
    refreshSvcStatus();
  } catch (e) { alert("Couldn't remove the TMDB key: " + e.message); }
}

/* Settings: Torbox API key (stored in-app, validated on save) */
async function loadTorboxStatus() {
  const panel = document.getElementById("torbox-panel");
  if (!panel) return;
  let st;
  try { st = await api("/sources/status"); }
  catch (e) { panel.innerHTML = '<h2>Torbox</h2><p class="muted">Status unavailable.</p>'; return; }
  if (st.configured) {
    panel.innerHTML = '<h2>Torbox</h2>' +
      '<p>Connected. Debrid downloads are enabled.</p>' +
      '<button class="btn" id="torbox-remove">Remove key</button>' +
      '<p class="trakt-msg muted" id="torbox-msg"></p>';
    const b = document.getElementById("torbox-remove");
    if (b) b.addEventListener("click", removeTorboxKey);
  } else {
    panel.innerHTML = '<h2>Torbox</h2>' +
      '<p class="muted">Not connected. Add your Torbox API key to enable debrid downloads.</p>' +
      '<input type="password" class="key-input" id="torbox-key" placeholder="Torbox API key" autocomplete="off" spellcheck="false">' +
      '<button class="btn" id="torbox-save">Save key</button> ' +
      '<button class="btn btn-ghost" id="torbox-getkey">Get a key</button>' +
      '<p class="trakt-msg muted" id="torbox-msg"></p>';
    const b = document.getElementById("torbox-save");
    if (b) b.addEventListener("click", saveTorboxKey);
    const g = document.getElementById("torbox-getkey");
    if (g) g.addEventListener("click", () => openExternal("https://torbox.app"));
  }
}

async function saveTorboxKey() {
  const input = document.getElementById("torbox-key");
  const msg = document.getElementById("torbox-msg");
  const key = input ? input.value.trim() : "";
  if (!key) { if (msg) msg.textContent = "Enter a key first."; return; }
  if (msg) msg.textContent = "Saving&hellip;";
  try {
    await api("/sources/auth", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ key }),
    });
    loadTorboxStatus();
    refreshSvcStatus();
  } catch (e) {
    if (msg) msg.textContent = "Save failed: " + e.message;
  }
}

async function removeTorboxKey() {
  try {
    await api("/sources/auth", { method: "DELETE" });
    loadTorboxStatus();
    refreshSvcStatus();
  } catch (e) { alert("Couldn't remove the TorBox key: " + e.message); }
}
