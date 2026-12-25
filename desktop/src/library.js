// library.js - The Library, playing and deleting local files, and the Downloads screen.

// ---- offline library (works with no internet) ----
async function renderLibrary(category, sub) {
  const gen = viewGen;
  stopPlayPoll();
  hideHero();
  if (!category) {
    const saved = savedTabs("library");
    category = saved.cat;
    sub = saved.sub;
  }
  sub = sub || "all";
  app.innerHTML = "";
  let data;
  try {
    data = await api("/library");
    if (gen !== viewGen) return;
  } catch (e) {
    if (gen !== viewGen) return;
    app.appendChild(el("p", "muted", "Could not load library: " + e.message));
    return;
  }
  const titles = data.titles || [];
  if (!titles.length) {
    const box = el("div", "boot");
    box.appendChild(el("p", "muted", "No local files yet. Download content to build your library."));
    const btn = el("button", "btn", "Browse");
    btn.addEventListener("click", () => navPush("search", { query: "" }));
    box.appendChild(btn);
    app.appendChild(box);
    return;
  }
  drawLibraryGrid(titles, category, sub);
  window.scrollTo(0, 0);
}

// The library under a tab. Anime-ness comes from the backend (the title's
// cached TMDB details); a title whose page was never opened counts as not
// anime until it is.
function drawLibraryGrid(titles, category, sub) {
  app.innerHTML = "";
  app.appendChild(catTabsEl("library", category, sub, (cat, s) => {
    if (history.state && history.state.view === "library") {
      history.replaceState({ ...history.state, params: { ...(history.state.params || {}), category: cat, sub: s } }, "", "");
    }
    drawLibraryGrid(titles, cat, s);
  }));
  const shown = filterByCat(titles.map((t) => ({ ...t, anime: !!t.anime })), category, sub);
  const row = el("section", "row");
  row.appendChild(el("h2", null, `My Library (${shown.length})`));
  if (!shown.length) {
    row.appendChild(el("p", "muted", "Nothing downloaded under this tab."));
  } else {
    const grid = el("div", "grid");
    for (const t of shown) grid.appendChild(makeLibraryCard(t));
    row.appendChild(grid);
  }
  app.appendChild(row);
}

function makeLibraryCard(t) {
  const card = el("div", "card");
  // Watch status (bar + check) comes from decorateCards, as on Home. Not
  // _item: that would also show the hero backdrop, which Library hides.
  card._statusItem = { id: t.tmdb_id, type: t.type };
  const img = el("img", "poster");
  img.loading = "lazy";
  img.src = posterSrc(t);
  img.alt = t.title || "";
  const posterWrap = el("div", "poster-wrap");
  posterWrap.appendChild(img);
  card.appendChild(posterWrap);
  const meta = el("div", "meta");
  meta.appendChild(el("div", "title", t.title || ""));
  const sub = [t.type, t.file_count ? t.file_count + (t.type === "tv" ? " eps" : " file") : ""].filter(Boolean).join(" \u00b7 ");
  if (sub) meta.appendChild(el("div", "muted", sub));
  card.appendChild(meta);
  const trash = el("button", "lib-trash");
  trash.title = "Remove from library";
  trash.setAttribute("aria-label", "Remove from library");
  trash.innerHTML = TRASH_SVG;
  trash.addEventListener("click", (e) => {
    e.stopPropagation();
    removeFromLibrary(t.tmdb_id, null, t.title, t.type);
  });
  card.appendChild(trash);
  card.addEventListener("click", () => navPush("librarytitle", { id: t.tmdb_id, type: t.type }));
  return card;
}

async function openLibraryTitle(id, type) {
  const gen = viewGen;
  stopPlayPoll();
  hideHero();
  app.innerHTML = "";
  let data;
  try {
    data = await api("/library");
    if (gen !== viewGen) return;
  } catch (e) {
    if (gen !== viewGen) return;
    app.appendChild(el("p", "muted", "Could not load library: " + e.message));
    return;
  }
  // A movie and a show can share a TMDB id, so match the type too.
  const t = (data.titles || []).find((x) => x.tmdb_id === id && (!type || x.type === type));
  if (!t) {
    app.appendChild(el("p", "muted", "Title not found."));
    return;
  }
  const wrap = el("div", "detail");
  const img = el("img", "poster");
  img.src = posterSrc(t);
  img.alt = t.title || "";
  wrap.appendChild(img);

  const info = el("div", "info");
  info.appendChild(el("h1", null, t.title || ""));
  info.appendChild(el("div", "meta", [t.type, t.year].filter(Boolean).join(" \u00b7 ")));
  if (t.overview) info.appendChild(el("div", "overview", t.overview));

  const eps = t.episodes || [];
  if (!eps.length) {
    info.appendChild(el("div", "muted", "No local files for this title."));
  } else {
    const list = el("div", "ep-list");
    for (const ep of eps) {
      const rowEl = el("div", "ep-row");
      rowEl.appendChild(el("span", "ep-label", t.type === "tv" ? libEpLabel(ep) : "Movie"));
      rowEl.appendChild(el("span", "ep-status", ep.completed ? "Completed" : (ep.position_ms ? "In progress" : "Not started")));
      if (ep.completed || (ep.position_ms && ep.duration_ms > 0)) {
        const bar = el("div", "progress lib-ep-progress");
        const fill = el("i");
        fill.style.width = (ep.completed ? 100 : Math.min(100, (ep.position_ms / ep.duration_ms) * 100)) + "%";
        bar.appendChild(fill);
        rowEl.appendChild(bar);
      }
      const playBtn = el("button", "btn", "Play");
      playBtn.addEventListener("click", () => playLocal(t, ep));
      rowEl.appendChild(playBtn);
      const trash = el("button", "ep-trash");
      trash.title = "Remove episode";
      trash.setAttribute("aria-label", "Remove episode");
      trash.innerHTML = TRASH_SVG;
      trash.addEventListener("click", (e) => {
        e.stopPropagation();
        const label = t.title + (ep.episode != null ? " " + libEpLabel(ep) : "");
        removeFromLibrary(t.tmdb_id, ep.episode != null ? ep.episode : null, label, t.type,
          ep.season != null ? ep.season : null);
      });
      rowEl.appendChild(trash);
      list.appendChild(rowEl);
    }
    info.appendChild(list);
  }
  wrap.appendChild(info);
  app.appendChild(wrap);
  window.scrollTo(0, 0);
}

// Titles played from the Library whose details weren't loaded, by detailKey.
const localTitles = new Map();

async function playLocal(t, ep) {
  try {
    // The download row's season. Files downloaded before seasons were stored
    // have none; those keep the old assumption of season 1.
    const season = t.type === "tv" && ep.episode != null
      ? (ep.season != null ? ep.season : 1) : null;
    const episode = ep.episode != null ? ep.episode : null;
    const start = await savedStartSeconds(t.tmdb_id, season, episode, t.type);
    // The title fields let the backend track progress (and pick languages
    // in round 2) for whatever plays.
    await apiPlay({ file_path: ep.file_path, start_seconds: start,
                    title_id: t.tmdb_id, type: t.type, season, episode });
    // For Now Playing's title. Never over the details from TMDB: this has no
    // seasons, and the show's page then came up without its episodes.
    const key = detailKey(t.tmdb_id, t.type);
    if (!cacheGet(key)) localTitles.set(key, { ...t, id: t.tmdb_id, _type: t.type });
    navPush("nowplaying", { id: t.tmdb_id, type: t.type, source: { quality: "Local" }, season, episode });
  } catch (e) {
    alert("Playback failed: " + e.message);
  }
}

// ---- library delete + downloads screen -------------------------------------

const TRASH_SVG = '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18M8 6V4h8v2m-9 0v14a2 2 0 0 0 2 2h6a2 2 0 0 0 2-2V6"/></svg>';

// TMDB (season, episode) -> as shown, for a title whose details carry an
// anime season layout (detail.js); unchanged otherwise.
function shownSE(d, season, episode) {
  const layout = d && d.layout;
  if (layout && season != null && episode != null) {
    for (const s of layout.seasons || []) {
      const ep = (s.episodes || []).find((x) => x.s_tmdb === season && x.e_tmdb === episode);
      if (ep) return { season: s.n, episode: ep.e };
    }
  }
  return { season, episode };
}

// The episode as the user sees it: the detail page's selectors carry the
// anime layout's numbers in `label` and TMDB's in `value` (detail.js).
function shownEp(seasonSel, episodeSel) {
  return {
    season: seasonSel.label ?? seasonSel.value,
    episode: episodeSel.label ?? episodeSel.value,
  };
}

function playLabelFor(d, seasonSel, episodeSel) {
  if (d._type !== "tv" || !seasonSel || !episodeSel) return "Play";
  const se = shownEp(seasonSel, episodeSel);
  return `Play S${se.season} E${se.episode}`;
}

let toastTimer = null;
function toast(msg) {
  let t = document.getElementById("app-toast");
  if (!t) {
    t = el("div", "app-toast");
    t.id = "app-toast"; // or a second one leaves the first on screen
    document.body.appendChild(t);
  }
  t.textContent = msg;
  t.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove("show"), 2200);
}

// "S2 E5" for a library episode; "Episode 5" when its season is unknown
// (downloaded before seasons were stored).
function libEpLabel(ep) {
  // An anime download carries its real season/episode (season layout).
  if (ep.display_season != null) return `S${ep.display_season} E${ep.display_episode}`;
  return ep.season != null ? `S${ep.season} E${ep.episode}` : `Episode ${ep.episode}`;
}

async function removeFromLibrary(titleId, episode, label, type, season) {
  const msg = episode != null
    ? `Remove "${label}" from your library? This deletes the downloaded file.`
    : `Remove "${label}" from your library? This deletes all of its downloaded files.`;
  if (!confirm(msg)) return;
  try {
    // Episode numbers repeat every season: delete by (season, episode). The
    // season-less route only matches files whose season is unknown.
    const path = episode != null
      ? (season != null
        ? `/library/${titleId}/seasons/${season}/episodes/${episode}`
        : `/library/${titleId}/episodes/${episode}`)
      : `/library/${titleId}` + (type ? `?type=${type}` : "");
    await api(path, { method: "DELETE" });
    if (history.state && history.state.view === "librarytitle") {
      openLibraryTitle(titleId, type);
    } else {
      const lp = (history.state && history.state.params) || {};
      renderLibrary(lp.category, lp.sub);
    }
  } catch (e) {
    alert("Could not remove: " + e.message);
  }
}

let dlPollTimer = null;

async function renderDownloads() {
  stopPlayPoll();
  hideHero();
  app.innerHTML = "";
  const wrap = el("div", "downloads-view");
  wrap.appendChild(el("h1", null, "Downloads"));
  // Whole-season downloads (POST /downloads/season) still finding sources,
  // or finished with something to report.
  const seasonList = el("div", "dl-list dl-seasons");
  wrap.appendChild(seasonList);
  const activeList = el("div", "dl-list");
  wrap.appendChild(activeList);
  const activeEmpty = el("p", "muted dl-empty", "No active downloads.");
  activeEmpty.style.display = "none";
  wrap.appendChild(activeEmpty);
  const failedHeader = el("h2", "dl-failed-header", "Failed");
  failedHeader.style.display = "none";
  wrap.appendChild(failedHeader);
  const failedList = el("div", "dl-list");
  wrap.appendChild(failedList);
  app.appendChild(wrap);
  const page = {
    wrap, seasonList, activeList, activeEmpty, failedHeader, failedList,
    clearAll: el("button", "btn btn-ghost dl-clear-all", "Clear all"),
    cards: new Map(), // by the path that removes it: /downloads/<id>, /downloads/season/<id>
    failed: [], // the cards in the Failed list
    asked: 0, // refreshes sent
    shown: 0, // the newest one on screen
  };
  page.clearAll.addEventListener("click", () => clearFailedDownloads(page));
  await refreshDownloads(page);
  if (!wrap.isConnected) return; // left while it loaded
  if (dlPollTimer) clearInterval(dlPollTimer);
  dlPollTimer = setInterval(() => {
    if (!wrap.isConnected) { clearInterval(dlPollTimer); dlPollTimer = null; return; } // left the page
    refreshDownloads(page);
  }, 3000);
  window.scrollTo(0, 0);
}

async function refreshDownloads(page) {
  const asked = ++page.asked;
  let data;
  try {
    data = await api("/downloads");
  } catch (e) {
    return;
  }
  if (asked < page.shown) return; // a newer answer came first
  page.shown = asked;
  const all = data.downloads || [];
  const active = all.filter((d) => d.status === "queued" || d.status === "downloading");
  updateDlBadge(active.length);
  if (page.wrap.isConnected) showDownloads(page, active, all.filter((d) => d.status === "failed"), data.seasons || []);
}

// The cards stay from one refresh to the next, and only what changed is
// touched. Building them again (until v0.5.0) moved the highlight to the
// first button on the page, so Enter stopped another download.
function showDownloads(page, active, failed, seasons) {
  // A card that comes or goes redraws the focus map, which scrolls to the
  // highlight: not if you had scrolled away from it with the mouse.
  const lit = currentFocus();
  const box = lit && lit.getBoundingClientRect();
  focusNoScroll = !!box && (box.top < 0 || box.bottom > window.innerHeight);

  const cardFor = (path, info) => {
    let card = page.cards.get(path);
    if (!card) page.cards.set(path, card = makeDlCard(page, path));
    updateDlCard(card, info);
    return card;
  };
  const seasonCards = seasons.map((j) => cardFor("/downloads/season/" + j.id, seasonJobInfo(j)));
  const activeCards = active.map((d) => cardFor("/downloads/" + d.id, downloadInfo(d)));
  page.failed = failed.map((d) => cardFor("/downloads/" + d.id, downloadInfo(d)));

  const listed = new Set([...seasonCards, ...activeCards, ...page.failed]);
  for (const [path, card] of page.cards) {
    if (listed.has(card)) continue;
    // Every button here stops or deletes something, so no other one may
    // take over the highlight by itself.
    if (lit === card.btn) leaveFocusGap(page.wrap);
    card.item.remove();
    page.cards.delete(path);
  }
  // Failed first: it takes its cards out of the active list, whose other
  // cards then don't need to move.
  placeDlCards(page.failedList, page.failed);
  placeDlCards(page.activeList, activeCards);
  placeDlCards(page.seasonList, seasonCards);

  page.activeEmpty.style.display = active.length ? "none" : "";
  page.failedHeader.style.display = failed.length ? "" : "none";
  // Taken out, not just hidden: the arrow keys would still stop on it.
  if (failed.length) {
    if (!page.clearAll.isConnected) page.failedHeader.appendChild(page.clearAll);
  } else if (page.clearAll.isConnected) {
    if (lit === page.clearAll) leaveFocusGap(page.wrap);
    page.clearAll.remove();
  }
}

function placeDlCards(list, cards) {
  cards.forEach((card, i) => {
    if (list.children[i] !== card.item) list.insertBefore(card.item, list.children[i] || null);
  });
}

function downloadInfo(d) {
  const size = d.size_bytes ? fmtBytes(d.size_bytes) : "";
  if (d.status === "failed") {
    // The error says why (HTTP error, disk full, stopped when the app closed...).
    return { name: dlName(d), state: "Failed", failed: true, errors: d.error ? [d.error] : [], size, action: "Remove" };
  }
  const pct = d.status === "downloading" ? Math.round((d.progress || 0) * 100) : 0;
  let state = d.status === "queued" ? "Queued" : pct + "%";
  if (d.status === "downloading" && d.speed) state += " " + fmtSpeed(d.speed);
  return { name: dlName(d), state, pct, size, action: "Cancel" };
}

// A season download: what it's doing, how far it got, and the episodes that
// failed (with why). Stop (running) leaves what it started downloading;
// Dismiss (finished) clears the card.
function seasonJobInfo(j) {
  const running = j.status === "running";
  const handled = j.started + j.skipped + j.failed.length;
  const parts = [`${j.started} of ${j.total} episodes started`];
  if (j.skipped) parts.push(`${j.skipped} already downloaded`);
  if (j.failed.length) parts.push(`${j.failed.length} failed`);
  return {
    name: [j.title, j.label].filter(Boolean).join(" \u00b7 "),
    state: running ? (j.current || "Starting\u2026") : j.status === "stopped" ? "Stopped" : "Done",
    pct: j.total ? Math.round((handled / j.total) * 100) : 0,
    season: true,
    summary: parts.join(" \u00b7 "),
    errors: j.failed.map((f) => `${f.episode}: ${f.error}`),
    action: running ? "Stop" : "Dismiss",
    title: running ? "Start no more episodes (the ones downloading carry on)" : "Clear this",
  };
}

function makeDlCard(page, path) {
  // Starts with a text node, for setDlText.
  const text = (tag, cls) => { const n = el(tag, cls); n.append(document.createTextNode("")); return n; };
  const card = {
    path, busy: false, item: el("div", "dl-item"),
    name: text("span", "dl-name"), state: text("span", "dl-pct"),
    track: el("div", "dl-progress-track"), bar: el("div", "dl-progress"),
    summary: text("div", "muted dl-season-sum"), errors: el("div"), errorText: "",
    size: text("span", "dl-size"), btn: text("button", "btn btn-ghost dl-cancel"),
  };
  const top = el("div", "dl-item-top");
  top.append(card.name, card.state);
  card.track.append(card.bar);
  const foot = el("div", "dl-item-foot");
  foot.append(card.size, card.btn);
  card.item.append(top, card.track, card.summary, card.errors, foot);
  card.btn.addEventListener("click", () => removeDownload(page, card));
  return card;
}

function updateDlCard(card, info) {
  setDlText(card.name, info.name);
  setDlText(card.state, info.state);
  setDlText(card.summary, info.summary || "");
  setDlText(card.size, info.size || "");
  setDlText(card.btn, info.action);
  card.btn.title = info.title || "";
  // Still off while its own request is out, whatever this refresh says.
  card.btn.disabled = card.busy;
  card.item.classList.toggle("dl-item-failed", !!info.failed);
  card.item.classList.toggle("dl-season", !!info.season);
  card.track.style.display = info.failed ? "none" : "";
  card.summary.style.display = info.summary ? "" : "none";
  card.bar.style.width = (info.pct || 0) + "%";
  const errors = info.errors || [];
  if (errors.join("\n") !== card.errorText) {
    card.errorText = errors.join("\n");
    card.errors.replaceChildren(...errors.map((e) => el("div", "muted dl-error", e)));
  }
}

// Changes the text node itself: textContent swaps it for a new one, which
// main.js's observer sees as a changed page, and scrolls to the highlight.
function setDlText(node, text) {
  if (node.firstChild.data !== text) node.firstChild.data = text;
}

// The card's button: Cancel or Remove a download, Stop or Dismiss a season.
async function removeDownload(page, card) {
  const action = card.btn.textContent;
  card.busy = card.btn.disabled = true;
  try {
    await api(card.path, { method: "DELETE" });
  } catch (e) {
    if (action === "Cancel" || action === "Remove") {
      alert(`Could not ${action.toLowerCase()}: ${e.message}`);
      card.busy = card.btn.disabled = false;
      return;
    }
    console.warn("[downloads] season stop/dismiss failed:", e);
  }
  // The button comes back with the next answer, which knows what it does now.
  card.busy = false;
  await refreshAfterRemoving(page);
}

async function clearFailedDownloads(page) {
  page.clearAll.disabled = true;
  let kept = 0;
  for (const card of [...page.failed]) {
    try { await api(card.path, { method: "DELETE" }); } catch (e) { kept += 1; }
  }
  if (kept) toast(`Couldn't clear ${kept} of them`);
  await refreshAfterRemoving(page);
  page.clearAll.disabled = false;
}

function refreshAfterRemoving(page) {
  page.shown = page.asked + 1; // answers already on their way still list what was removed
  return refreshDownloads(page);
}

// Download a season: the top source of each aired episode, found and
// started by the backend (app/season_downloads.py), two at a time.
// Episodes already downloaded or downloading are skipped there.
async function downloadSeason(d, view, n) {
  let eps;
  try {
    eps = await view.episodes(n);
  } catch (e) {
    toast("Couldn't load the season's episodes");
    return;
  }
  const aired = new Set(view.aired(n));
  const episodes = eps.filter((ep) => aired.has(ep.e)).map((ep) => ({
    season: ep.s_tmdb, episode: ep.e_tmdb,
    ...(view.layout ? { display_season: n, display_episode: ep.e } : {}),
  }));
  if (!episodes.length) { toast("No aired episodes in this season"); return; }
  const what = episodes.length === 1 ? "1 episode" : `${episodes.length} episodes`;
  if (!confirm(`Download Season ${n} (${what}), the top source of each? `
    + "Episodes you already have are skipped; two download at a time.")) return;
  try {
    await api("/downloads/season", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title_id: d.id, title: d.title || d.name || "", label: `Season ${n}`, episodes }),
    });
  } catch (e) {
    toast("Couldn't start the season download: " + e.message);
    return;
  }
  toast(`Season ${n}: finding sources (see Downloads)`);
  updateDlBadgeFromApi();
}

// A download's display name: its file name, else title id + episode.
function dlName(d) {
  if (d.file_path) return String(d.file_path).split(/[\\/]/).pop();
  const ep = d.episode != null ? " " + libEpLabel(d).replace(/^Episode /, "E") : "";
  return `Title #${d.title_id}${ep}`;
}

function updateDlBadge(n) {
  const badge = document.getElementById("dl-badge");
  if (!badge) return;
  badge.textContent = n;
  badge.classList.toggle("hidden", n === 0);
}

// Lightweight global poll so the downloads badge stays current on any view.
async function updateDlBadgeFromApi() {
  try {
    const data = await api("/downloads");
    const active = (data.downloads || []).filter(
      (d) => d.status === "queued" || d.status === "downloading"
    ).length;
    updateDlBadge(active);
  } catch (e) { /* ignore */ }
}

function startBadgePoll() {
  updateDlBadgeFromApi();
  setInterval(updateDlBadgeFromApi, 10000);
}

// Cache key for title details. Typed: a movie and a TV show can share a TMDB
// id (79744). Every reader and writer of the detail cache must use this.
function detailKey(id, type) {
  return "detail:" + id + ":" + (type || "");
}

// The detail page (openDetail, renderDetail) lives in detail.js.
