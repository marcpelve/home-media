// settings.js - The Settings screen, and the Playback, Language, Storage and About panels.

/* Settings: a rail of categories and one category's sections at a time.
   Only the open category's loaders run, so opening Settings no longer walks
   the poster folder or calls every service. Each loader looks its panel up
   by id and does nothing when the panel isn't on screen. */
const SETTINGS = [
  { id: "playback", title: "Playback", sections: [
    { id: "playbutton-panel", title: "Play button", load: () => loadPlayButtonPanel() },
    { id: "playback-panel", title: "Fullscreen mode", load: () => loadPlaybackStatus() },
    { id: "hdr-panel", title: "HDR", load: () => loadHdrPanel() },
    { id: "playnext-panel", title: "Next episode", load: () => loadPlayNextPanel() },
  ] },
  { id: "language", title: "Language", sections: [
    { id: "language-panel", title: "Audio and subtitles", load: () => loadLanguagePanel() },
  ] },
  { id: "accounts", title: "Accounts", sections: [
    { id: "torbox-panel", title: "Torbox", load: () => loadTorboxStatus() },
    { id: "tmdb-panel", title: "TMDB", load: () => loadTmdbStatus() },
    { id: "sync-panel", title: "Google Drive", load: () => loadSyncStatus() },
    { id: "trakt-panel", title: "Trakt", load: () => loadTraktStatus() },
  ] },
  { id: "storage", title: "Storage", sections: [
    { id: "downloads-panel", title: "Downloads", load: () => loadDownloadsFolderPanel() },
    { id: "cache-panel", title: "Cache", load: () => loadCacheStatus() },
  ] },
  { id: "about", title: "About", sections: [
    { id: "updates-panel", title: "Updates", load: () => loadUpdatesStatus() },
    { id: "logs-panel", title: "Logs", load: () => loadLogsPanel() },
  ] },
];
// Which category a top-bar problem dot belongs to.
const CAT_SVC = { tmdb: "accounts", torbox: "accounts", drive: "accounts" };
// The category last open, for this session ("s" and the gear reopen it).
let lastSettingsCat = "playback";
// One GET /config per category view: Storage has two panels that read it,
// and the size walk is the slow part.
let settingsConfigCache = {};

function settingsCat(id) { return SETTINGS.find((c) => c.id === id) || SETTINGS[0]; }
function settingsCatOf(panelId) {
  return SETTINGS.find((c) => c.sections.some((x) => x.id === panelId)) || null;
}

function getSettingsConfig(sizes) {
  const k = sizes ? "sizes" : "paths";
  if (!settingsConfigCache[k]) {
    settingsConfigCache[k] = api(sizes ? "/config" : "/config?sizes=false");
    settingsConfigCache[k].catch(() => { settingsConfigCache = {}; });
  }
  return settingsConfigCache[k];
}

async function renderSettings(params) {
  stopPlayPoll();
  hideHero();
  const cat = settingsCat((params && params.cat) || lastSettingsCat);
  const app = document.getElementById("app");
  app.innerHTML =
    '<div class="settings"><h1>Settings</h1><div class="set-layout">' +
    '<nav class="set-rail" aria-label="Settings categories">' +
    SETTINGS.map((c) =>
      '<button class="set-cat" data-cat="' + c.id + '">' + esc(c.title) +
      '<span class="flag" title="Needs attention"></span></button>').join("") +
    '</nav><div class="set-pane"></div></div></div>';
  const root = app.querySelector(".settings");
  root.addEventListener("keydown", settingsKeydown);
  // Real focus drives the existing .focused styles.
  root.addEventListener("focusin", (e) => {
    root.querySelectorAll(".focused").forEach((n) => n.classList.remove("focused"));
    if (e.target.matches("button, select, .set-cat")) e.target.classList.add("focused");
  });
  root.querySelectorAll(".set-cat").forEach((b) =>
    b.addEventListener("click", () => { showSettingsCat(b.dataset.cat); b.focus(); }));
  const loaded = showSettingsCat(cat.id);
  const active = root.querySelector('.set-cat[data-cat="' + cat.id + '"]');
  if (active) active.focus();
  renderServiceStatus(); // paint the rail's problem flags from the last status
  await loaded;
  refreshSvcStatus();
}

// Swap the pane to one category and run only its loaders.
function showSettingsCat(catId) {
  const root = document.querySelector(".settings");
  if (!root) return Promise.resolve();
  const cat = settingsCat(catId);
  lastSettingsCat = cat.id;
  settingsConfigCache = {};
  if (history.state && history.state.view === "settings") {
    history.replaceState({ ...history.state, params: { ...(history.state.params || {}), cat: cat.id } }, "", "");
  }
  root.querySelectorAll(".set-cat").forEach((b) => b.classList.toggle("active", b.dataset.cat === cat.id));
  const pane = root.querySelector(".set-pane");
  pane.dataset.cat = cat.id;
  pane.innerHTML = cat.sections.length
    ? cat.sections.map((x) =>
        '<section class="trakt-panel" id="' + x.id + '"><h2>' + esc(x.title) + '</h2>' +
        '<p class="muted">Loading&hellip;</p></section>').join("")
    : '<p class="muted">Nothing here yet.</p>';
  return Promise.all(cat.sections.map((x) => Promise.resolve().then(x.load).catch((e) =>
    console.warn("settings: " + x.id + " failed to load", e))));
}

// Controls in the pane, in DOM order, that can take focus right now.
function settingsPaneControls() {
  const pane = document.querySelector(".settings .set-pane");
  if (!pane) return [];
  return [...pane.querySelectorAll("button, input, select, textarea, a[href]")]
    .filter((n) => !n.disabled && n.offsetParent !== null && n.type !== "hidden");
}

function focusSettingsRail() {
  const b = document.querySelector(".settings .set-cat.active") || document.querySelector(".settings .set-cat");
  if (b) b.focus();
}

// Controls of one card (section), in DOM order.
function settingsCardControls(card) {
  return settingsPaneControls().filter((n) => card.contains(n));
}

// Cards in the pane that have something to focus, in reading order.
function settingsCards() {
  const pane = document.querySelector(".settings .set-pane");
  if (!pane) return [];
  return [...pane.querySelectorAll(":scope > section")].filter((c) => settingsCardControls(c).length);
}

function focusSettingsControl(n) {
  if (!n) return false;
  n.focus();
  n.scrollIntoView({ block: "nearest" });
  return true;
}

// Up/Down: within the card; past its first/last control, the card above or
// below in the grid (overlapping columns, nearest first), entering at its
// last/first control. Stays put when there's none.
function stepSettingsPane(from, delta) {
  const card = from.closest(".set-pane > section");
  if (!card) return;
  const list = settingsCardControls(card);
  const i = list.indexOf(from);
  if (focusSettingsControl(list[i + delta])) return;
  const r = card.getBoundingClientRect();
  let best = null, bestGap = Infinity;
  for (const c of settingsCards()) {
    if (c === card) continue;
    const q = c.getBoundingClientRect();
    if (q.right <= r.left || q.left >= r.right) continue; // not in this column
    const gap = delta > 0 ? q.top - r.bottom : r.top - q.bottom;
    if (gap >= -1 && gap < bestGap) { best = c; bestGap = gap; }
  }
  if (best) {
    const ctl = settingsCardControls(best);
    focusSettingsControl(delta > 0 ? ctl[0] : ctl[ctl.length - 1]);
  }
}

// Left/Right: the previous/next card in reading order, at its first
// control. Left from the first card returns to the rail.
function stepSettingsCard(from, delta) {
  const cards = settingsCards();
  const i = cards.indexOf(from.closest(".set-pane > section"));
  const next = cards[i + delta];
  if (next) focusSettingsControl(settingsCardControls(next)[0]);
  else if (delta < 0) focusSettingsRail();
}

// Keys inside Settings. Rail: Up/Down switch category, Right/Enter go into
// the pane, Backspace goes back. Pane: Up/Down move within a card (and on
// to the card above/below), Left/Right move from card to card (Left from
// the first card returns to the rail), Backspace/Escape return to the rail. In a text field only Up/Down/Escape are taken; the
// rest edit the text. An open dropdown handles its own keys. Every key
// handled here stops before the global handler, which drives the card focus
// map.
function settingsKeydown(e) {
  const t = e.target;
  const k = e.key;
  const take = () => { e.preventDefault(); e.stopPropagation(); };
  const typing = (t.tagName === "INPUT" && !["button", "checkbox", "radio", "submit"].includes(t.type)) ||
    t.tagName === "TEXTAREA";
  if (typing) {
    if (k === "ArrowUp" || k === "ArrowDown") { take(); stepSettingsPane(t, k === "ArrowDown" ? 1 : -1); return; }
    if (k === "Escape") { take(); focusSettingsRail(); return; }
    e.stopPropagation(); // typing "s" or Backspace must stay in the field
    return;
  }
  if (t.classList.contains("set-cat")) {
    const rail = [...document.querySelectorAll(".settings .set-cat")];
    const i = rail.indexOf(t);
    if (k === "ArrowUp" || k === "ArrowDown") {
      take();
      const n = rail[i + (k === "ArrowDown" ? 1 : -1)];
      if (n) { n.focus(); showSettingsCat(n.dataset.cat); }
      return;
    }
    if (k === "ArrowRight" || k === "Enter" || k === " ") {
      take();
      const first = settingsPaneControls()[0];
      if (first) first.focus();
      return;
    }
    if (k === "Backspace") { take(); navBack(); return; }
    if (k === "ArrowLeft") { take(); return; }
    return;
  }
  if (k === "ArrowDown" || k === "ArrowUp") { take(); stepSettingsPane(t, k === "ArrowDown" ? 1 : -1); return; }
  if (k === "ArrowRight" || k === "ArrowLeft") { take(); stepSettingsCard(t, k === "ArrowRight" ? 1 : -1); return; }
  if (k === "Backspace" || k === "Escape") { take(); focusSettingsRail(); return; }
  if (k === "Enter" || k === " ") { e.stopPropagation(); return; } // the button's own click
}

// PUT one or more settings; returns the refreshed settings view. Kept source
// lists are dropped: the language and HDR settings change their order (the
// backend keeps the scrape, so asking again is quick).
async function putSettings(body) {
  const view = await api("/settings", { method: "PUT", headers: { "Content-Type": "application/json" },
                                        body: JSON.stringify(body) });
  abortStalePrefetch(null);
  sourceCache.clear();
  return view;
}

// A row of buttons for one choice setting, like the fullscreen modes:
// the chosen one is solid, the others ghost. Buttons are updated in place so
// keyboard focus stays on the one pressed. onChange(value) saves.
function choiceButtons(options, current, onChange) {
  const wrap = el("div", "mode-list");
  const paint = (v) => wrap.querySelectorAll("[data-value]").forEach((b) =>
    b.classList.toggle("btn-ghost", b.dataset.value !== v));
  for (const o of options) {
    const b = el("button", "btn", o.label);
    b.dataset.value = o.value;
    b.addEventListener("click", async () => {
      if (b.dataset.value === wrap.dataset.value) return;
      if (await onChange(o.value) !== false) { wrap.dataset.value = o.value; paint(o.value); }
    });
    wrap.appendChild(b);
  }
  wrap.dataset.value = current;
  paint(current);
  return wrap;
}

// A dropdown that looks and works like the season selector: a button you
// enter with Enter/Space; only while its list is open do Up/Down move, Enter
// picks, Escape/Backspace close. onPick(value) saves; false keeps the old
// value.
function settingsDropdown(id, label, options, current, onPick) {
  const field = el("div", "set-field");
  field.appendChild(el("span", "set-label", label));
  const wrap = el("div", "set-dropdown");
  const btn = el("button", "season-btn", "");
  btn.id = id;
  btn.setAttribute("aria-haspopup", "listbox");
  btn.setAttribute("aria-expanded", "false");
  const list = el("div", "season-list");
  list.setAttribute("role", "listbox");
  list.tabIndex = -1;
  const items = options.map((o) => {
    const it = el("div", "season-item", o.label);
    it.dataset.value = o.value;
    it.setAttribute("role", "option");
    list.appendChild(it);
    return it;
  });
  let value = current;
  const labelOf = (v) => (options.find((o) => o.value === v) || options[0]).label;
  btn.textContent = labelOf(value);
  const setActive = (idx) => items.forEach((it, i) => it.classList.toggle("active", i === idx));
  const open = () => {
    list.classList.add("open");
    btn.setAttribute("aria-expanded", "true");
    setActive(Math.max(0, items.findIndex((it) => it.dataset.value === value)));
    list.focus();
  };
  const close = () => {
    list.classList.remove("open");
    btn.setAttribute("aria-expanded", "false");
    btn.focus();
  };
  const pick = async (v) => {
    close();
    if (v === value) return;
    const old = value;
    value = v;
    btn.textContent = labelOf(v);
    if (await onPick(v) === false) { value = old; btn.textContent = labelOf(old); }
  };
  btn.addEventListener("click", () => (list.classList.contains("open") ? close() : open()));
  list.addEventListener("keydown", (e) => {
    e.stopPropagation(); // the list owns every key while open
    const k = e.key;
    let idx = items.findIndex((it) => it.classList.contains("active"));
    if (k === "ArrowDown") { e.preventDefault(); idx = Math.min(idx + 1, items.length - 1); }
    else if (k === "ArrowUp") { e.preventDefault(); idx = Math.max(idx - 1, 0); }
    else if (k === "Enter" || k === " " || k === "Spacebar") { e.preventDefault(); pick(items[idx].dataset.value); return; }
    else if (k === "Escape" || k === "Backspace") { e.preventDefault(); close(); return; }
    else { e.preventDefault(); return; }
    setActive(idx);
    items[idx].scrollIntoView({ block: "nearest" });
  });
  items.forEach((it) => it.addEventListener("click", () => pick(it.dataset.value)));
  wrap.appendChild(btn);
  wrap.appendChild(list);
  field.appendChild(wrap);
  return field;
}

// A click elsewhere closes an open settings dropdown, like the season list.
// One handler for all of them: a listener per dropdown was added on every
// Settings > Language visit and never removed (review 2026-12-08 §3).
document.addEventListener("click", (e) => {
  for (const list of document.querySelectorAll(".set-dropdown .season-list.open")) {
    const wrap = list.parentElement;
    if (wrap.contains(e.target)) continue;
    list.classList.remove("open");
    const btn = wrap.querySelector(".season-btn");
    if (btn) btn.setAttribute("aria-expanded", "false");
  }
});

/* Settings > Playback: what the Play button does (v0.3.0 item 1). */
const PLAY_BUTTON_INFO = [
  { value: "top", label: "Play the top source" },
  { value: "list", label: "Always show the source list" },
];
const PLAY_FALLBACK_INFO = [
  { value: "list", label: "Open the source list" },
  { value: "next", label: "Try the next source (up to 3)" },
];

async function loadPlayButtonPanel() {
  const panel = document.getElementById("playbutton-panel");
  if (!panel) return;
  let s;
  try { s = await api("/settings"); }
  catch (e) { panel.innerHTML = '<h2>Play button</h2><p class="muted">Status unavailable.</p>'; return; }
  if (!document.getElementById("playbutton-panel")) return;
  panel.innerHTML = '<h2>Play button</h2>';
  const msg = el("p", "muted", "");
  const fallback = el("div", "set-sub");
  fallback.appendChild(el("p", "set-label", "If it fails"));
  const save = async (body) => {
    try {
      await putSettings(body);
      msg.textContent = "Saved.";
      if (typeof refreshPlayPrefs === "function") refreshPlayPrefs();
      return true;
    } catch (e) {
      msg.textContent = "Couldn't save: " + e.message;
      return false;
    }
  };
  const showFallback = (mode) => { fallback.style.display = mode === "top" ? "" : "none"; };
  panel.appendChild(choiceButtons(PLAY_BUTTON_INFO, s.play_button || "top", async (v) => {
    const ok = await save({ play_button: v });
    if (ok) showFallback(v);
    return ok;
  }));
  fallback.appendChild(choiceButtons(PLAY_FALLBACK_INFO, s.play_fallback || "list",
    (v) => save({ play_fallback: v })));
  panel.appendChild(fallback);
  panel.appendChild(el("p", "muted", "Sources (next to Play) and \u201cChoose source\u2026\u201d in a card's menu always open the list, with Download."));
  panel.appendChild(msg);
  showFallback(s.play_button || "top");
}

/* Settings > Playback > Next episode (v0.5.0, backend app/play_next.py). */
async function loadPlayNextPanel() {
  const panel = document.getElementById("playnext-panel");
  if (!panel) return;
  let s;
  try { s = await api("/settings"); }
  catch (e) { panel.innerHTML = '<h2>Next episode</h2><p class="muted">Status unavailable.</p>'; return; }
  if (!document.getElementById("playnext-panel")) return;
  panel.innerHTML = '<h2>Next episode</h2>';
  const msg = el("p", "muted", "");
  panel.appendChild(choiceButtons(
    [{ value: "1", label: "Play it automatically" }, { value: "", label: "Only show a button" }],
    s.auto_play_next === false ? "" : "1",
    async (v) => {
      try { await putSettings({ auto_play_next: v }); msg.textContent = "Saved."; return true; }
      catch (e) { msg.textContent = "Couldn't save: " + e.message; return false; }
    }));
  panel.appendChild(el("p", "muted",
    "At the end of an episode, a countdown over the video starts the next one; Cancel stops it. " +
    "After two in a row it asks if you're still watching."));
  panel.appendChild(msg);
}

/* Settings > Playback > HDR (v0.3.0 item 11): switch the display to HDR for
   HDR videos, like Kodi. The backend does it (app/hdr.py) and switches back
   when playback stops. */
async function loadHdrPanel() {
  const panel = document.getElementById("hdr-panel");
  if (!panel) return;
  let s;
  try { s = await api("/settings"); }
  catch (e) { panel.innerHTML = '<h2>HDR</h2><p class="muted">Status unavailable.</p>'; return; }
  if (!document.getElementById("hdr-panel")) return;
  panel.innerHTML = '<h2>HDR</h2>';
  const msg = el("p", "muted", "");
  panel.appendChild(choiceButtons(
    [{ value: "1", label: "Switch to HDR for HDR videos" }, { value: "", label: "Leave the display as it is" }],
    s.hdr_auto_switch === false ? "" : "1",
    async (v) => {
      try { await putSettings({ hdr_auto_switch: v }); msg.textContent = "Saved."; return true; }
      catch (e) { msg.textContent = "Couldn't save: " + e.message; return false; }
    }));
  panel.appendChild(el("p", "muted",
    "Turns Windows HDR on for the display the video plays on, and off again when it stops. " +
    "If Windows HDR is already on, it's left alone."));
  // v0.4.3: an HDR video on a screen that stays SDR is converted by mpv,
  // which is too heavy for a slower PC (app/hdr_lowspec.py). Per PC:
  // settings don't sync.
  const sdr = el("div", "set-sub");
  sdr.appendChild(el("p", "set-label", "On an SDR screen"));
  sdr.appendChild(choiceButtons(
    [{ value: "quality", label: "Best quality" }, { value: "low_spec", label: "Low spec" }],
    s.hdr_sdr_mode === "low_spec" ? "low_spec" : "quality",
    async (v) => {
      try { await putSettings({ hdr_sdr_mode: v }); msg.textContent = "Saved."; return true; }
      catch (e) { msg.textContent = "Couldn't save: " + e.message; return false; }
    }));
  sdr.appendChild(el("p", "muted",
    "When an HDR video plays on a screen left in SDR, the player converts it. " +
    "Low spec uses a lighter converter, for a PC where HDR videos stutter and SDR ones don't. " +
    "Colours are a little less accurate. Dolby Vision files without an HDR10 layer can't use it, so Play picks those last."));
  panel.appendChild(sdr);
  panel.appendChild(msg);
}

/* Settings > Language: audio and subtitle languages (v0.3.0 item 4). The
   backend sets them in mpv on every /play. */
async function loadLanguagePanel() {
  const panel = document.getElementById("language-panel");
  if (!panel) return;
  let s;
  try { s = await api("/settings"); }
  catch (e) { panel.innerHTML = '<h2>Audio and subtitles</h2><p class="muted">Status unavailable.</p>'; return; }
  if (!document.getElementById("language-panel")) return;
  const langs = s.languages || [{ code: "en", name: "English" }];
  panel.innerHTML = '<h2>Audio and subtitles</h2>';
  const msg = el("p", "muted", "Applies from the next video you play.");
  const save = async (body) => {
    try { await putSettings(body); msg.textContent = "Saved. Applies from the next video you play."; return true; }
    catch (e) { msg.textContent = "Couldn't save: " + e.message; return false; }
  };
  const options = langs.map((l) => ({ value: l.code, label: l.name }));
  const select = (id, label, key) => {
    panel.appendChild(settingsDropdown(id, label, options, s[key] || "en",
      (v) => save({ [key]: v })));
  };
  select("lang-audio", "Audio language", "audio_lang");
  select("lang-sub", "Subtitle language", "sub_lang");
  panel.appendChild(el("p", "set-label", "Original audio for titles not in your audio language"));
  panel.appendChild(choiceButtons(
    [{ value: "1", label: "On: original audio, with subtitles" }, { value: "", label: "Off: always your audio language" }],
    s.prefer_original_audio === false ? "" : "1",
    (v) => save({ prefer_original_audio: v })));
  panel.appendChild(el("p", "muted",
    "Subtitles show only when the audio isn't in your subtitle language. Forced subtitles (signs, foreign lines) always show."));
  panel.appendChild(msg);
}

/* Settings > Storage: the downloads folder and the space it uses. */
async function loadDownloadsFolderPanel() {
  const panel = document.getElementById("downloads-panel");
  if (!panel) return;
  let st;
  try { st = await getSettingsConfig(true); }
  catch (e) { panel.innerHTML = '<h2>Downloads</h2><p class="muted">Status unavailable.</p>'; return; }
  if (!document.getElementById("downloads-panel")) return;
  panel.innerHTML =
    '<h2>Downloads</h2>' +
    '<p>Space used: <strong>' + fmtBytes(st.download_bytes || 0) + '</strong></p>' +
    '<p class="muted">' + esc(st.download_dir || "") + '</p>' +
    '<button class="btn" id="dl-open">Open downloads folder</button>' +
    '<p class="muted" id="dl-open-msg"></p>';
  panel.querySelector("#dl-open").addEventListener("click", () =>
    openFolder(st.download_dir, panel.querySelector("#dl-open-msg")));
}

/* Settings > About: where the logs are, and a button to open the folder. */
async function loadLogsPanel() {
  const panel = document.getElementById("logs-panel");
  if (!panel) return;
  let st;
  try { st = await getSettingsConfig(false); }
  catch (e) { panel.innerHTML = '<h2>Logs</h2><p class="muted">Status unavailable.</p>'; return; }
  if (!document.getElementById("logs-panel")) return;
  panel.innerHTML =
    '<h2>Logs</h2>' +
    '<p class="muted">shell.log and backend.log, useful when something goes wrong.</p>' +
    '<p class="muted">' + esc(st.log_dir || "") + '</p>' +
    '<button class="btn" id="logs-open">Open logs folder</button>' +
    '<p class="muted" id="logs-open-msg"></p>';
  panel.querySelector("#logs-open").addEventListener("click", () =>
    openFolder(st.log_dir, panel.querySelector("#logs-open-msg")));
}

// open::that in the shell opens folders as well as URLs.
async function openFolder(dir, msgEl) {
  if (!dir) return;
  try { await tauriInvoke("open_url", { url: dir }); if (msgEl) msgEl.textContent = ""; }
  catch (e) {
    console.warn("could not open " + dir, e);
    if (msgEl) msgEl.textContent = "Couldn't open the folder: " + e;
  }
}

/* Settings: playback mode (how mpv times frames; PUT /settings playback_mode).
   Keys must match PLAYBACK_MODES in backend/app/mpv.py. Buttons, not a
   <select>, so arrow-key navigation keeps working. */
const PLAYBACK_MODE_INFO = [
  { key: "exclusive", label: "Exclusive fullscreen",
    desc: "Smoothest. mpv takes over the screen and times frames to its real refresh, with frame blending. Alt-tab is slower and the screen may blank briefly when entering or leaving fullscreen." },
  { key: "windowed-resample", label: "Fullscreen window",
    desc: "Frame blending and display-synced timing in a fullscreen window. Switching apps is instant, but playback is a little less smooth than exclusive when your monitors run at different refresh rates." },
];

async function loadPlaybackStatus() {
  const panel = document.getElementById("playback-panel");
  if (!panel) return;
  let s;
  try { s = await api("/settings"); }
  catch (e) { panel.innerHTML = '<h2>Fullscreen mode</h2><p class="muted">Status unavailable.</p>'; return; }
  renderPlaybackPanel(s.playback_mode || "exclusive");
}

function renderPlaybackPanel(current) {
  const panel = document.getElementById("playback-panel");
  if (!panel) return;
  panel.innerHTML =
    '<h2>Fullscreen mode</h2>' +
    '<div class="mode-list">' +
    PLAYBACK_MODE_INFO.map(m =>
      '<button class="btn" data-mode="' + m.key + '">' + esc(m.label) + '</button>').join("") +
    '</div>' +
    '<p class="muted" id="playback-desc"></p>' +
    '<p class="muted" id="playback-msg"></p>';
  const msg = panel.querySelector("#playback-msg");
  // Update the existing buttons in place (no re-render) so keyboard focus
  // stays on the button that was pressed.
  const show = (mode, note) => {
    current = mode;
    panel.querySelectorAll("[data-mode]").forEach(b =>
      b.classList.toggle("btn-ghost", b.dataset.mode !== mode));
    const info = PLAYBACK_MODE_INFO.find(m => m.key === mode) || PLAYBACK_MODE_INFO[0];
    panel.querySelector("#playback-desc").textContent = info.desc;
    msg.textContent = note;
  };
  show(current, "Applies from the next video you play.");
  panel.querySelectorAll("[data-mode]").forEach(b => b.addEventListener("click", async () => {
    const mode = b.dataset.mode;
    if (mode === current) return;
    try {
      await api("/settings", { method: "PUT", headers: { "Content-Type": "application/json" },
                               body: JSON.stringify({ playback_mode: mode }) });
      show(mode, "Saved. Applies from the next video you play.");
    } catch (e) {
      msg.textContent = "Couldn't save: " + e.message;
    }
  }));
}

/* What this build was made from, stamped into index.html by
   scripts/build-info.cjs; null when run from source. */
function appBuild() {
  const meta = document.querySelector('meta[name="hm-build"]');
  try { return (meta && JSON.parse(meta.content)) || null; }
  catch (e) { return null; }
}

function buildDate(iso, withTime) {
  const d = new Date(iso);
  if (isNaN(d)) return "at an unknown time";
  const opts = { month: "short", day: "numeric", year: "numeric" };
  if (withTime) Object.assign(opts, { hour: "numeric", minute: "2-digit" });
  return d.toLocaleString("en-US", opts);
}

// One line each: branch and commit, uncommitted changes, date. A release has
// no branch, and mentions changes only if there are any.
function buildLines(b) {
  const release = b.kind === "release";
  const commit = b.commit || "unknown commit";
  const from = release ? "Release at " + commit : (b.branch ? b.branch + " at " : "") + commit;
  const changes = b.changed ? "Has uncommitted changes" : release ? "" : "No uncommitted changes";
  return [from, changes, buildDate(b.built, !release)].filter(Boolean);
}

// The app reuses a backend that's already running and doesn't stop it on
// closing, so an older one can stay behind. [] when both are from one build.
function backendBuildWarning(app, backend) {
  if (!app || (backend && backend.commit === app.commit && backend.built === app.built)) return [];
  const which = backend
    ? "The backend is from another build: " + (backend.commit || "unknown commit") + ", " +
      buildDate(backend.built, true)
    : "The backend isn't from this build: it was run from source or is older than 0.4.5";
  return ["\u26a0 " + which,
    "To fix it, close Home Media, end home-media.exe in Task Manager, then open the app again."];
}

async function showBackendBuild(panel, build) {
  if (!build) return;
  let health;
  try { health = await api("/health"); } catch (e) { return; }
  const lines = backendBuildWarning(build, health.build);
  const box = panel.querySelector("#upd-backend");
  if (!lines.length || !box) return;
  box.innerHTML = lines.map(esc).join("<br>");
  box.style.display = "";
}

// The video player: the mpv this version was built with, or a warning when
// it's another one or gone (backend/app/mpv_build.py).
function mpvLine(st) {
  if (!st || !st.state) return null;
  const pinned = "mpv " + st.build + " (" + st.commit + ")";
  if (st.state === "pinned") return { text: "Video player: " + pinned };
  if (st.state === "missing") {
    return { warn: true, text: "\u26a0 The video player (mpv.exe) is missing. Reinstall Home Media to put it back." };
  }
  return { warn: true, text: "\u26a0 This isn't the video player this version was built with, " + pinned +
    ". Playback may differ. Reinstall Home Media to put it back." };
}

async function showMpv(panel) {
  let line;
  try { line = mpvLine(await api("/mpv")); } catch (e) { return; }  // an older backend
  const box = panel.querySelector("#upd-mpv");
  if (!line || !box) return;
  box.textContent = line.text;
  box.classList.toggle("muted", !line.warn);
  box.style.display = "";
}

/* Settings > About: the version and build, and app updates (Tauri updater via
   GitHub Releases). */
async function loadUpdatesStatus() {
  const panel = document.getElementById("updates-panel");
  if (!panel) return;
  const hasTauri = !!(window.__TAURI_INTERNALS__ || window.__TAURI__?.core);
  if (!hasTauri) {
    panel.innerHTML = '<h2>Updates</h2><p class="muted">Not available in this build.</p>';
    return;
  }
  let current = "";
  try { current = await tauriInvoke("app_get_version"); } catch (e) { current = ""; }
  const build = appBuild();
  const kind = !build ? "Development build" : build.kind === "release" ? "" : "Test build";
  panel.innerHTML =
    '<h2>Home Media ' + (current ? esc(current) : "(unknown version)") +
      (kind ? ' <span class="muted build-kind">\u00b7 ' + kind + '</span>' : '') + '</h2>' +
    (build ? '<p class="muted" id="upd-build">' + buildLines(build).map(esc).join("<br>") + '</p>' : '') +
    '<p id="upd-backend" style="display:none"></p>' +
    '<p class="muted" id="upd-mpv" style="display:none"></p>' +
    '<button class="btn" id="upd-check">Check for updates</button>' +
    '<p class="muted" id="upd-status"></p>' +
    '<button class="btn" id="upd-install" style="display:none">Install update &amp; restart</button>';
  panel.querySelector("#upd-check").addEventListener("click", () => checkForUpdate(panel));
  await Promise.all([showBackendBuild(panel, build), showMpv(panel)]);
}

async function checkForUpdate(panel) {
  const status = panel.querySelector("#upd-status");
  const installBtn = panel.querySelector("#upd-install");
  status.textContent = "Checking for updates\u2026";
  installBtn.style.display = "none";
  try {
    const update = await tauriInvoke("check_for_update");
    if (!update) {
      status.textContent = "You're up to date.";
      return;
    }
    status.textContent = "Update available: v" + update.version;
    installBtn.style.display = "";
    installBtn.onclick = async () => {
      installBtn.disabled = true;
      status.textContent = "Downloading and installing\u2026";
      try {
        await tauriInvoke("install_update");
        status.textContent = "Installed \u2014 restarting\u2026";
      } catch (e) {
        status.textContent = "Update failed: " + e;
        installBtn.disabled = false;
      }
    };
  } catch (e) {
    status.textContent = "Check failed: " + e;
  }
}

/* Settings: poster cache size readout + clear (GET /config, POST /config/clear-cache). */
function fmtBytes(n) {
  if (n < 1024) return n + " B";
  const units = ["KB", "MB", "GB", "TB"];
  let i = -1;
  do { n /= 1024; i++; } while (n >= 1024 && i < units.length - 1);
  return n.toFixed(n < 10 ? 1 : 0) + " " + units[i];
}

function fmtSpeed(bytesPerSec) {
  if (bytesPerSec == null) return "";
  if (bytesPerSec >= 1024 * 1024) return (bytesPerSec / (1024 * 1024)).toFixed(1) + " MB/s";
  if (bytesPerSec >= 1024) return (bytesPerSec / 1024).toFixed(0) + " KB/s";
  return bytesPerSec.toFixed(0) + " B/s";
}

async function loadCacheStatus() {
  const panel = document.getElementById("cache-panel");
  if (!panel) return;
  let st;
  try { st = await getSettingsConfig(true); }
  catch (e) { panel.innerHTML = '<h2>Cache</h2><p class="muted">Status unavailable.</p>'; return; }
  renderCachePanel(st);
}

function renderCachePanel(st) {
  const panel = document.getElementById("cache-panel");
  if (!panel) return;
  panel.innerHTML =
    '<h2>Cache</h2>' +
    '<p>Poster cache: <strong>' + fmtBytes(st.cache_bytes) + '</strong></p>' +
    '<p class="muted">' + esc(st.poster_dir) + '</p>' +
    '<button class="btn" id="cache-clear">Clear cache</button>' +
    '<p class="trakt-msg muted" id="cache-msg"></p>';
  const b = document.getElementById("cache-clear");
  if (b) b.addEventListener("click", clearCache);
}

async function clearCache() {
  if (!confirm("Clear the poster cache? Posters will re-download when you view titles again.")) return;
  const msg = document.getElementById("cache-msg");
  if (msg) msg.textContent = "Clearing\u2026";
  try {
    await api("/config/clear-cache", { method: "POST" });
    const st = await api("/config");
    renderCachePanel(st);
    const m = document.getElementById("cache-msg");
    if (m) m.textContent = "Cache cleared.";
  } catch (e) {
    const m = document.getElementById("cache-msg");
    if (m) m.textContent = "Clear failed: " + e.message;
  }
}
