// play.js - The source list, picking or downloading a source, and one-click Play.

// ---- source picker ----
// Map a capability tag to a CSS class slug for color coding (e.g. "Dolby
// Vision" -> "cap-dolby-vision", "H.264" -> "cap-h-264").
function tagSlug(t) {
  return "cap-" + t.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
}

// Where keyboard focus goes back to when an overlay closes: the element that
// had real focus (Play button, episode card), else the focus-map highlight
// (movie detail buttons move only the highlight). Read before the overlay
// exists.
function overlayOpener() {
  const a = document.activeElement;
  if (a && a !== document.body && app.contains(a)) return a;
  return currentFocus();
}

// After an overlay closes: rebuild the focus map (it was empty while the
// overlay was open) and put focus back where the overlay was opened from.
function restoreOverlayFocus(opener) {
  buildFocusMap();
  if (opener && opener.isConnected) {
    focusFromHover(opener);
    opener.focus({ preventScroll: true });
  }
}

// Close whatever overlay is open through its own dismiss (which restores the
// Play label and focus); a bare overlay without one is just removed.
function closeOverlay(overlay) {
  if (overlay._dismiss) { overlay._dismiss(); return; }
  overlay.remove();
  buildFocusMap();
}

// Open the source modal immediately (with a loading state) so the user sees
// it working; the list is populated by fillSourceList once sources return.
//
// The list owns the keyboard while open (onPickerKey): the detail page's
// own handlers stop arrows/Enter from reaching the global handler, so with
// focus left on the Play button or an episode card, keys used to act on the
// page under the list (a second Enter even started a second scrape).
// opener: where focus returns on close (default: what has focus now).
function openSourcePickerLoading(d, btn, seasonSel, episodeSel, opener = overlayOpener()) {
  const overlay = el("div", "overlay");
  const panel = el("div", "picker");
  panel.appendChild(el("h2", null, `Play ${d.title || d.name}`));
  const sub = el("div", "muted");
  sub.textContent = "Finding sources via Torbox...";
  panel.appendChild(sub);

  // Make it explicit that downloads resolve through the Torbox debrid, not a
  // direct torrent (the user's ISP should never see a raw peer connection).
  const via = el("div", "via");
  via.appendChild(el("span", "badge debrid", "Torbox debrid"));
  via.appendChild(el("span", "via-note", "- downloads resolve via debrid, no direct torrent"));
  panel.appendChild(via);

  // Watch / Download mode toggle, inside the source list. Default is Watch
  // (the usual play flow); flipping to DL makes a picked source download the
  // episode to the library instead of playing it.
  // The episode this list is for, fixed now: a late answer for anything
  // else never fills it.
  const t = sourceTarget(d, seasonSel ? Number(seasonSel.value) : null,
                         episodeSel ? Number(episodeSel.value) : null);
  const handles = {
    mode: "play", closed: false, moved: false, attempt: null,
    season: t.season, episode: t.episode,
    // What a pick plays/downloads: the selection as it was (null for a
    // movie), as pickSource always sent it.
    pickSeason: seasonSel ? Number(seasonSel.value) : null,
    pickEpisode: episodeSel ? Number(episodeSel.value) : null,
  };
  const epLabel = (d._type === "tv" && seasonSel && episodeSel)
    ? ` S${shownEp(seasonSel, episodeSel).season} E${shownEp(seasonSel, episodeSel).episode}` : "";
  const modeToggle = el("div", "mode-toggle");
  const playSeg = el("button", "mode-seg active", "Play");
  const dlSeg = el("button", "mode-seg", "DL");
  const epSeg = el("span", "mode-ep", epLabel);
  modeToggle.appendChild(playSeg);
  modeToggle.appendChild(dlSeg);
  modeToggle.appendChild(epSeg);
  panel.appendChild(modeToggle);
  function setMode(m) {
    handles.mode = m;
    playSeg.classList.toggle("active", m === "play");
    dlSeg.classList.toggle("active", m === "download");
  }
  playSeg.addEventListener("click", () => setMode("play"));
  dlSeg.addEventListener("click", () => setMode("download"));

  const list = el("div", "src-list picker-loading");
  list.appendChild(el("div", "spinner"));
  panel.appendChild(list);

  // Refresh re-scrapes (the list is otherwise cached for 30 minutes).
  const foot = el("div", "picker-foot");
  const refresh = el("button", "btn btn-ghost picker-refresh", "Refresh");
  refresh.addEventListener("click", () => loadSourceList(handles, d, seasonSel, episodeSel, { refresh: true }));
  const close = el("button", "btn btn-ghost", "Cancel");
  close.addEventListener("click", () => dismiss());
  foot.appendChild(close);
  foot.appendChild(refresh);
  panel.appendChild(foot);
  overlay.addEventListener("click", (e) => { if (e.target === overlay) dismiss(); });

  // The only close path (Cancel, Escape/Back, a pick, the global handlers
  // through overlay._dismiss).
  function dismiss() {
    if (handles.closed) return;
    // Once the player is starting there's no cancel: closing now would let
    // a late /play open mpv behind a closed list.
    if (handles.attempt && handles.attempt.locked) return;
    if (handles.attempt) { handles.attempt.controller.abort(); handles.attempt = null; }
    handles.closed = true;
    overlay.remove();
    if (btn) { setPlayBusy(btn, false); btn.textContent = playLabelFor(d, seasonSel, episodeSel); }
    restoreOverlayFocus(opener);
  }
  overlay._dismiss = dismiss;
  overlay.addEventListener("keydown", (e) => onPickerKey(e, handles));
  overlay.appendChild(panel);
  app.appendChild(overlay);
  close.focus({ preventScroll: true });
  return Object.assign(handles, {
    overlay, panel, sub, list, dismiss, close, refresh, modeToggle, setMode,
    activeSeg: () => (handles.mode === "download" ? dlSeg : playSeg),
  });
}

// Keyboard inside the source list: one linear list of stops (the Play/DL
// toggle as one stop, the rows, Cancel). Up/Down move, Left/Right switch
// the toggle, Enter/Space activate, Escape/Back close.
function onPickerKey(e, handles) {
  const keys = ["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "Enter", " ", "Spacebar",
                "Escape", "Backspace", "Tab"];
  if (!keys.includes(e.key)) return;
  e.stopPropagation();
  e.preventDefault();
  if (e.key === "Escape" || e.key === "Backspace") { handles.dismiss(); return; }
  const a = document.activeElement;
  if (e.key === "Enter" || e.key === " " || e.key === "Spacebar") {
    // A repeat is the key still held from the press that opened the list.
    if (e.repeat || !a || !handles.overlay.contains(a)) return;
    if (a.classList.contains("src-row") && a.classList.contains("disabled")) return;
    a.click();
    return;
  }
  const stops = [handles.modeToggle, ...handles.list.querySelectorAll(".src-row"), handles.close,
                 handles.refresh];
  const goTo = (s) => {
    if (!s) return;
    handles.moved = true;
    (s === handles.modeToggle ? handles.activeSeg() : s).focus({ preventScroll: false });
  };
  const i = stops.findIndex((s) => s === a || s.contains(a));
  // Cancel and Refresh sit side by side at the bottom: Left/Right move
  // between them, Up from either goes to the last row.
  const bottom = a === handles.close || a === handles.refresh;
  if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
    if (i === 0) { handles.setMode(e.key === "ArrowLeft" ? "play" : "download"); goTo(handles.modeToggle); }
    else if (a === handles.close && e.key === "ArrowRight" && handles.refresh && !handles.refresh.disabled) goTo(handles.refresh);
    else if (a === handles.refresh && e.key === "ArrowLeft") goTo(handles.close);
    return;
  }
  if (i === -1) { goTo(stops[0]); return; }
  if (e.key === "Tab") goTo(stops[Math.min(i + 1, stops.length - 1)]);
  else if (e.key === "ArrowDown") { if (!bottom) goTo(stops[Math.min(i + 1, stops.length - 1)]); }
  else if (e.key === "ArrowUp") goTo(stops[Math.max(stops.indexOf(handles.close) > -1 && bottom ? stops.indexOf(handles.close) - 1 : i - 1, 0)]);
}

// errors: optional Map of row index -> reason, shown inline (one-click
// Play opens the list this way after its own tries failed).
function fillSourceList(handles, d, sources, seasonSel, episodeSel, errors) {
  const { sub, list } = handles;
  sub.textContent = seasonSel && episodeSel
    ? `Season ${shownEp(seasonSel, episodeSel).season}, Episode ${shownEp(seasonSel, episodeSel).episode}  -  ${sources.length} sources`
    : `${sources.length} sources`;
  list.classList.remove("picker-loading");
  list.innerHTML = "";
  sources.forEach((s, i) => {
    const row = el("div", "src-row");
    row.tabIndex = 0;
    const top = el("div", "src-row-top");
    // Tags live in a flex:1 wrapper so they take all the width, pinning the
    // Cached badge (a sibling) to the right edge of the row.
    const tags = el("div", "src-tags");
    tags.appendChild(el("span", "badge " + (s.quality === "4K" ? "q4k" : "qhd"), s.quality || "?"));
    for (const t of (s.tags || [])) tags.appendChild(el("span", "badge cap " + tagSlug(t), t));
    top.appendChild(tags);
    if (s.cached) top.appendChild(el("span", "badge cached", "Cached"));
    row.appendChild(top);
    const meta = el("span", "src-meta");
    meta.textContent = [
      s.size != null ? `${s.size} GB` : "",
      s.seeders != null ? `${s.seeders} seeders` : "",
      s.provider || "",
    ].filter(Boolean).join("  \u00b7  ");
    row.appendChild(meta);
    if (errors && errors.has(i)) row.appendChild(el("div", "src-error", errors.get(i)));
    row.addEventListener("click", () => pickFromRow(handles, d, s, row));
    list.appendChild(row);
  });
  // Focus the first row, unless the user already moved somewhere (e.g. to
  // Cancel) while the list was loading.
  const first = list.querySelector(".src-row");
  if (first && !handles.moved && !handles.closed) first.focus({ preventScroll: true });
}

// One pick from the list. The other rows are disabled before the first
// await, so a second click (or Enter) can't start a second resolve.
async function pickFromRow(handles, d, source, row) {
  if (handles.closed || handles.attempt || row.classList.contains("disabled")) return;
  const attempt = { controller: new AbortController(), locked: false };
  handles.attempt = attempt;
  handles.list.querySelectorAll(".src-row").forEach((r) => { if (r !== row) r.classList.add("disabled"); });
  const res = await pickSource(d, source, handles.pickSeason, handles.pickEpisode, handles.mode,
                               rowReporter(handles, row, attempt), attempt.controller.signal);
  if (handles.attempt !== attempt) return; // cancelled (list closed)
  handles.attempt = null;
  if (res.ok) { handles.closed || handles.dismiss(); }
}

// Progress shown on the picked row: a spinner and the current step, then
// either success (the caller closes the list) or an inline error with the
// rows enabled again. Does nothing once the list is closed or the attempt
// was cancelled.
function rowReporter(handles, row, attempt) {
  const live = () => !handles.closed && handles.attempt === attempt;
  const clear = () => {
    row.classList.remove("busy");
    row.querySelectorAll(":scope > .src-busy, :scope > .src-error").forEach((n) => n.remove());
  };
  return {
    // final: from this step on the attempt can't be cancelled.
    step(text, final) {
      if (final) attempt.locked = true;
      if (!live()) return;
      let line = row.querySelector(":scope > .src-busy");
      if (!line) {
        clear();
        row.classList.add("busy");
        line = el("div", "src-busy");
        line.appendChild(el("div", "spinner"));
        line.appendChild(el("span", "src-status"));
        row.appendChild(line);
      }
      line.querySelector(".src-status").textContent = text;
    },
    fail(reason) {
      attempt.locked = false;
      if (!live()) return;
      clear();
      row.appendChild(el("div", "src-error", reason));
      handles.attempt = null;
      handles.list.querySelectorAll(".src-row").forEach((r) => r.classList.remove("disabled"));
    },
    done() {
      if (live()) clear();
    },
  };
}

const NO_REPORTER = { step() {}, fail() {}, done() {} };

function showPickerMessage(handles, msg) {
  const { list } = handles;
  list.classList.remove("picker-loading");
  list.innerHTML = "";
  list.appendChild(el("div", "muted picker-empty", msg));
}

// Seconds to resume a title/episode at, from local watch progress. A saved
// position under 30s (or a completed item) starts from the top. An answer
// that doesn't come is asked for once more, then stops the play: starting at
// 0 instead would save over the position within seconds.
async function savedStartSeconds(id, season, episode, type) {
  const params = new URLSearchParams();
  if (type === "movie" || type === "tv") params.set("type", type);
  if (season != null) params.set("season", season);
  if (episode != null) params.set("episode", episode);
  const qs = params.toString() ? "?" + params.toString() : "";
  const path = "/watch/progress/" + id + qs;
  const wp = await api(path).catch(async () => {
    await new Promise((r) => setTimeout(r, 300));
    return api(path).catch((e) => { throw new Error("couldn't read where you left off (" + e.message + ")"); });
  });
  if (wp && !wp.completed && wp.position_ms > 30000) return wp.position_ms / 1000;
  return 0;
}

// Play (or, in "download" mode, download) one source. Progress and errors
// go to `reporter` ({step, fail, done}; no dialogs). `signal` cancels the
// Torbox step; once "Starting the player..." begins it can't be cancelled.
// Returns {ok, error, cancelled}.
async function pickSource(d, source, season, episode, mode, reporter, signal) {
  const r = reporter || NO_REPORTER;
  if (mode === "download") return pickSourceDownload(d, source, season, episode, r, signal);
  try {
    r.step("Getting the stream from Torbox\u2026");
    const resolved = await api("/sources/resolve", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ hash: source.hash, season, episode, title_id: d.id, type: d._type }),
      signal,
    });
    if (signal && signal.aborted) return { ok: false, cancelled: true };
    if (!resolved.download_url) {
      const error = resolved.error || "Could not get a stream link for this source. Try a cached source.";
      r.fail(error);
      return { ok: false, error };
    }
    r.step("Starting the player\u2026", true);
    const shown = shownSE(d, season, episode);
    const label = (source.title || d.title || d.name) + (episode ? ` S${shown.season}E${shown.episode}` : "");
    const start = await savedStartSeconds(d.id, season, episode, d._type);
    await apiPlay({ url: resolved.download_url, file_path: label, start_seconds: start,
                    title_id: d.id, type: d._type, season, episode });
    r.done();
    navPush("nowplaying", { id: d.id, type: d._type, source, season, episode });
    return { ok: true };
  } catch (e) {
    if (e.name === "AbortError" || (signal && signal.aborted)) return { ok: false, cancelled: true };
    const error = "Playback failed: " + e.message;
    r.fail(error);
    return { ok: false, error };
  }
}

// Download a single resolved source to the library. Dedupes: an episode that
// is already done is skipped ("Already in library"); one already in progress
// is skipped ("Already downloading"). Same reporter/signal/result as
// pickSource.
async function pickSourceDownload(d, source, season, episode, reporter, signal) {
  const r = reporter || NO_REPORTER;
  try {
    r.step("Adding to downloads\u2026");
    const existing = await findDownload(d.id, season, episode, d._type);
    if (signal && signal.aborted) return { ok: false, cancelled: true };
    if (existing && existing.status === "done") { r.done(); toast("Already in library"); return { ok: true }; }
    if (existing && (existing.status === "queued" || existing.status === "downloading")) {
      r.done();
      toast("Already downloading");
      return { ok: true };
    }
    const resolved = await api("/sources/resolve", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ hash: source.hash, season, episode, title_id: d.id, type: d._type }),
      signal,
    });
    if (signal && signal.aborted) return { ok: false, cancelled: true };
    if (!resolved.download_url) {
      const error = resolved.error || "Could not get a download link for this source. Try a cached source.";
      r.fail(error);
      return { ok: false, error };
    }
    r.step("Adding to downloads\u2026", true);
    // The file the backend picked (the episode's video in a season pack).
    const files = resolved.files || [];
    const target = files.find((f) => f.file_id === resolved.file_id) || files[0] || {};
    const res = await fetch(API + "/downloads", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        hash: source.hash,
        file_url: resolved.download_url,
        title_id: d.id,
        type: d._type,
        season: d._type === "tv" ? season : null,
        episode: episode,
        size_bytes: target.size || null,
        filename: target.name || null,
        // An anime's real numbers name the file (Season 02/... S02E01.mkv).
        ...(d._type === "tv" && d.layout ? {
          display_season: shownSE(d, season, episode).season,
          display_episode: shownSE(d, season, episode).episode,
        } : {}),
      }),
    });
    if (!res.ok) {
      // A refusal says why (no room on the disk, for one).
      const said = await res.json().catch(() => null);
      const error = said && typeof said.detail === "string" ? said.detail
        : `Download failed: ${res.status} ${res.statusText}`;
      r.fail(error);
      return { ok: false, error };
    }
    r.done();
    toast("Download started");
    return { ok: true };
  } catch (e) {
    if (e.name === "AbortError" || (signal && signal.aborted)) return { ok: false, cancelled: true };
    const error = "Download failed: " + e.message;
    r.fail(error);
    return { ok: false, error };
  }
}

// Look up an existing download row for (title, season, episode) to dedupe
// before starting a new one. Season counts: S2E1 is not S1E1.
async function findDownload(titleId, season, episode, type) {
  const data = await api("/downloads").catch((e) => {
    console.warn("[downloads] lookup failed", e);
    return null;
  });
  const list = (data && data.downloads) || [];
  const same = (a, b) => (a == null ? b == null : a === b);
  return list.find((r) => r.title_id === titleId && (!type || !r.type || r.type === type) &&
    same(season, r.season) && same(episode, r.episode)) || null;
}

// ---- Play: one click, or the list (item 1) ----
// The Play button setting (Settings > Playback, saved by the settings
// panel, which calls refreshPlayPrefs after saving):
//   play_button   "top" plays the best source at once; "list" opens the list.
//   play_fallback when "top" fails: "list" opens the list with the error;
//                 "next" tries the next sources (up to MAX_AUTO_TRIES) first.
const PLAY_PREF_DEFAULTS = { play_button: "top", play_fallback: "list" };
const MAX_AUTO_TRIES = 3;
let playPrefs = { ...PLAY_PREF_DEFAULTS };
let playPrefsLoaded = false;
let playPrefsLoad = null;

// Re-read the Play settings from GET /settings (a missing key means its
// default). Keeps the last values if the backend can't be reached.
async function refreshPlayPrefs() {
  try {
    const st = await api("/settings");
    playPrefs = {
      play_button: st && st.play_button === "list" ? "list" : "top",
      play_fallback: st && st.play_fallback === "next" ? "next" : "list",
    };
    playPrefsLoaded = true;
  } catch (e) {
    console.warn("[play] couldn't read the Play settings; using", playPrefs, e);
    playPrefsLoad = null; // try again next time
  }
  return playPrefs;
}

// Load once (the detail page starts it, so Play rarely waits on it).
function ensurePlayPrefs() {
  if (!playPrefsLoad) playPrefsLoad = refreshPlayPrefs();
  return playPrefsLoad;
}

// Play and Sources are both off while a play or a list is in progress.
function setPlayBusy(btn, busy) {
  btn.disabled = busy;
  if (btn._sourcesBtn) btn._sourcesBtn.disabled = busy;
}

// Every Play entry point (Play button, episode card/Enter/menu, a poster's
// Play via autoplay) lands here. opts.list always opens the list (Sources,
// "Choose source..."); opts.download downloads the top source the same way
// one-click Play plays it (a card menu's "Download"), whatever the Play
// button setting.
async function startPlayback(d, btn, seasonSel, episodeSel, opts = {}) {
  if (btn.disabled) return; // one play or list at a time
  const opener = overlayOpener();
  setPlayBusy(btn, true);
  // Synchronous once loaded, so the overlay shows in the same tick.
  const prefs = playPrefsLoaded ? playPrefs : await ensurePlayPrefs();
  if (opts.download) {
    await playTopSource(d, btn, seasonSel, episodeSel, prefs, opener, "download");
    return;
  }
  if (opts.list || prefs.play_button === "list") {
    // Open the modal up front so the user sees it working; the list fills
    // in once sources come back.
    const handles = openSourcePickerLoading(d, btn, seasonSel, episodeSel, opener);
    await loadSourceList(handles, d, seasonSel, episodeSel);
    return;
  }
  await playTopSource(d, btn, seasonSel, episodeSel, prefs, opener);
}

// The order Play tries sources in, as indexes into the list: the ones Torbox
// has cached first (best first), since only those can play. The list itself
// keeps its order. When none is known to be cached (Torbox couldn't be
// asked), just the list's order.
function playOrder(sources) {
  return sources.map((_, i) => i).sort((a, b) => !!sources[b].cached - !!sources[a].cached || a - b);
}

// One-click Play: find sources (cache, in-flight prefetch, or a scrape) and
// play the best one that's cached (playOrder), showing the steps in a small
// status overlay. Escape cancels until the player is starting. On failure:
// the list with the error, or (fallback "next") the next sources first.
// mode "download" (a menu's Download) runs the same steps with
// pickSourceDownload, and a failure opens the list set to DL.
async function playTopSource(d, btn, seasonSel, episodeSel, prefs, opener, mode = "play") {
  const season = seasonSel ? Number(seasonSel.value) : null;
  const episode = episodeSel ? Number(episodeSel.value) : null;
  const t = sourceTarget(d, season, episode);
  const st = openPlayStatus(d, btn, seasonSel, episodeSel, opener, mode);
  st.step("Finding sources\u2026");
  const toList = (fill) => {
    st.handOff();
    const handles = openSourcePickerLoading(d, btn, seasonSel, episodeSel, opener);
    if (mode === "download" && handles.setMode) handles.setMode("download");
    fill(handles);
  };
  let sources;
  try {
    sources = (await getSources(d, t.season, t.episode)).sources || [];
  } catch (e) {
    if (st.closed) return;
    toList((h) => showPickerMessage(h, "Source lookup failed: " + e.message));
    return;
  }
  if (st.closed) return;
  if (!sources.length) {
    toList((h) => showPickerMessage(h, "No sources found for this title."));
    return;
  }
  const tries = prefs.play_fallback === "next" ? Math.min(MAX_AUTO_TRIES, sources.length) : 1;
  const errors = new Map();
  const order = playOrder(sources);
  for (let n = 0; n < tries; n++) {
    const i = order[n];
    st.setTry(n > 0 ? `Trying source ${n + 1} of ${tries}\u2026` : "");
    const attempt = st.newAttempt();
    const res = mode === "download"
      ? await pickSourceDownload(d, sources[i], season, episode, st.reporter(attempt),
                                 attempt.controller.signal)
      : await pickSource(d, sources[i], season, episode, "play", st.reporter(attempt),
                         attempt.controller.signal);
    if (res.ok) { if (mode === "download") st.cancelled(); else st.finish(); return; }
    if (res.cancelled || st.closed) return;
    errors.set(i, res.error);
  }
  toList((h) => fillSourceList(h, d, sources, seasonSel, episodeSel, errors));
}

// The small overlay one-click Play shows while it works. It owns the
// keyboard like the list does (Escape/Back or its Cancel button cancel).
function openPlayStatus(d, btn, seasonSel, episodeSel, opener, mode = "play") {
  const overlay = el("div", "overlay play-status-overlay");
  const box = el("div", "play-status");
  box.setAttribute("role", "status");
  box.appendChild(el("div", "spinner"));
  const text = el("div", "ps-text");
  const epLabel = (d._type === "tv" && seasonSel && episodeSel)
    ? ` S${shownEp(seasonSel, episodeSel).season} E${shownEp(seasonSel, episodeSel).episode}` : "";
  text.appendChild(el("div", "ps-title",
    `${mode === "download" ? "Download" : "Play"} ${d.title || d.name || ""}${epLabel}`));
  const tryLine = el("div", "ps-try");
  const stepLine = el("div", "ps-step");
  text.appendChild(tryLine);
  text.appendChild(stepLine);
  box.appendChild(text);
  const cancel = el("button", "btn btn-ghost", "Cancel");
  box.appendChild(cancel);
  overlay.appendChild(box);

  const st = { closed: false, attempt: null };
  const remove = () => { st.closed = true; overlay.remove(); };
  // Escape / Back / Cancel. No cancel once the player is starting (a late
  // /play would open mpv anyway).
  // Close and give the page back (cancelled, or a download was added).
  st.cancelled = () => {
    remove();
    setPlayBusy(btn, false);
    btn.textContent = playLabelFor(d, seasonSel, episodeSel);
    restoreOverlayFocus(opener);
  };
  st.cancel = () => {
    if (st.closed || (st.attempt && st.attempt.locked)) return;
    if (st.attempt) st.attempt.controller.abort();
    st.cancelled();
  };
  // The list takes over (it restores the buttons and focus when it closes).
  st.handOff = () => remove();
  // Played: Now Playing has replaced the page.
  st.finish = () => { remove(); setPlayBusy(btn, false); };
  st.step = (msg) => { if (!st.closed) stepLine.textContent = msg; };
  st.setTry = (msg) => { if (!st.closed) tryLine.textContent = msg; };
  st.newAttempt = () => (st.attempt = { controller: new AbortController(), locked: false });
  st.reporter = (attempt) => ({
    step(msg, final) { if (final) attempt.locked = true; st.step(msg); },
    fail() { attempt.locked = false; },
    done() {},
  });

  cancel.addEventListener("click", () => st.cancel());
  overlay._dismiss = () => st.cancel();
  overlay.addEventListener("keydown", (e) => {
    const keys = ["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "Enter", " ", "Spacebar",
                  "Escape", "Backspace", "Tab"];
    if (!keys.includes(e.key)) return;
    e.stopPropagation();
    e.preventDefault();
    if (e.key === "Escape" || e.key === "Backspace") st.cancel();
    else if ((e.key === "Enter" || e.key === " " || e.key === "Spacebar") && !e.repeat &&
             document.activeElement === cancel) st.cancel();
  });
  app.appendChild(overlay);
  cancel.focus({ preventScroll: true });
  return st;
}

// Fill an open list with the sources for the episode it was opened for
// (handles.season/episode, fixed at open). refresh re-scrapes.
async function loadSourceList(handles, d, seasonSel, episodeSel, opts = {}) {
  const token = (handles.loadToken = (handles.loadToken || 0) + 1);
  if (opts.refresh) {
    handles.list.classList.add("picker-loading");
    handles.list.innerHTML = "";
    handles.list.appendChild(el("div", "spinner"));
    handles.sub.textContent = "Finding sources via Torbox...";
  }
  try {
    const srcs = await getSources(d, handles.season, handles.episode, opts);
    // Closed, or a newer load (Refresh) took over.
    if (handles.closed || token !== handles.loadToken) return;
    if (!srcs.sources || !srcs.sources.length) {
      showPickerMessage(handles, "No sources found for this title.");
    } else {
      fillSourceList(handles, d, srcs.sources, seasonSel, episodeSel);
    }
  } catch (e) {
    if (handles.closed || token !== handles.loadToken) return;
    showPickerMessage(handles, "Source lookup failed: " + e.message);
  }
}
