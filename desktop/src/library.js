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
    await api("/play", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      // The title fields let the backend track progress (and pick languages
      // in round 2) for whatever plays.
      body: JSON.stringify({ file_path: ep.file_path, start_seconds: start,
                             title_id: t.tmdb_id, type: t.type, season, episode }),
    });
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
  await refreshDownloads(activeList, activeEmpty, failedList, failedHeader, seasonList);
  if (dlPollTimer) clearInterval(dlPollTimer);
  dlPollTimer = setInterval(() => {
    if (!wrap.isConnected) { clearInterval(dlPollTimer); dlPollTimer = null; return; } // left the page
    refreshDownloads(activeList, activeEmpty, failedList, failedHeader, seasonList);
  }, 3000);
  window.scrollTo(0, 0);
}

async function refreshDownloads(activeList, activeEmpty, failedList, failedHeader, seasonList) {
  let data;
  try {
    data = await api("/downloads");
  } catch (e) {
    return;
  }
  const all = data.downloads || [];
  const active = all.filter((d) => d.status === "queued" || d.status === "downloading");
  const failed = all.filter((d) => d.status === "failed");
  updateDlBadge(active.length);
  renderSeasonJobs(seasonList, data.seasons || [],
    () => refreshDownloads(activeList, activeEmpty, failedList, failedHeader, seasonList));

  // Active section
  activeList.innerHTML = "";
  activeEmpty.style.display = active.length ? "none" : "";
  for (const d of active) {
    const name = dlName(d);
    const pct = d.status === "downloading" ? Math.round((d.progress || 0) * 100) : 0;
    const item = el("div", "dl-item");
    const top = el("div", "dl-item-top");
    top.appendChild(el("span", "dl-name", name));
    let pctText = d.status === "queued" ? "Queued" : pct + "%";
    if (d.status === "downloading" && d.speed) pctText += " " + fmtSpeed(d.speed);
    top.appendChild(el("span", "dl-pct", pctText));
    item.appendChild(top);
    const track = el("div", "dl-progress-track");
    const bar = el("div", "dl-progress");
    bar.style.width = pct + "%";
    track.appendChild(bar);
    item.appendChild(track);
    const foot = el("div", "dl-item-foot");
    foot.appendChild(el("span", "dl-size", d.size_bytes ? fmtBytes(d.size_bytes) : ""));
    const cancel = el("button", "btn btn-ghost dl-cancel", "Cancel");
    cancel.addEventListener("click", async () => {
      cancel.disabled = true;
      try {
        await api("/downloads/" + d.id, { method: "DELETE" });
        await refreshDownloads(activeList, activeEmpty, failedList, failedHeader, seasonList);
      } catch (e) {
        alert("Could not cancel: " + e.message);
        cancel.disabled = false;
      }
    });
    foot.appendChild(cancel);
    item.appendChild(foot);
    activeList.appendChild(item);
  }

  // Failed section
  failedList.innerHTML = "";
  failedHeader.style.display = failed.length ? "" : "none";
  // The header is kept between refreshes (every 3 s): one Clear all, not
  // one more per refresh.
  for (const old of failedHeader.querySelectorAll(".dl-clear-all")) old.remove();
  if (failed.length) {
    const clearAll = el("button", "btn btn-ghost dl-clear-all", "Clear all");
    clearAll.addEventListener("click", async () => {
      clearAll.disabled = true;
      for (const d of failed) {
        try { await api("/downloads/" + d.id, { method: "DELETE" }); } catch (e) { /* best-effort */ }
      }
      await refreshDownloads(activeList, activeEmpty, failedList, failedHeader, seasonList);
    });
    failedHeader.appendChild(clearAll);
  }
  for (const d of failed) {
    const name = dlName(d);
    const item = el("div", "dl-item dl-item-failed");
    const top = el("div", "dl-item-top");
    top.appendChild(el("span", "dl-name", name));
    top.appendChild(el("span", "dl-pct", "Failed"));
    item.appendChild(top);
    // Why it failed (HTTP error, disk full, stopped when the app closed...).
    if (d.error) item.appendChild(el("div", "muted dl-error", d.error));
    const foot = el("div", "dl-item-foot");
    foot.appendChild(el("span", "dl-size", d.size_bytes ? fmtBytes(d.size_bytes) : ""));
    const remove = el("button", "btn btn-ghost dl-cancel", "Remove");
    remove.addEventListener("click", async () => {
      remove.disabled = true;
      try {
        await api("/downloads/" + d.id, { method: "DELETE" });
        await refreshDownloads(activeList, activeEmpty, failedList, failedHeader, seasonList);
      } catch (e) {
        alert("Could not remove: " + e.message);
        remove.disabled = false;
      }
    });
    foot.appendChild(remove);
    item.appendChild(foot);
    failedList.appendChild(item);
  }
}

// One card per season download: what it's doing, how far it got, and the
// episodes that failed (with why). Stop (running) leaves what it started
// downloading; Dismiss (finished) clears the card.
function renderSeasonJobs(list, jobs, refresh) {
  if (!list) return;
  list.innerHTML = "";
  for (const j of jobs) {
    const item = el("div", "dl-item dl-season");
    const top = el("div", "dl-item-top");
    top.appendChild(el("span", "dl-name", [j.title, j.label].filter(Boolean).join(" \u00b7 ")));
    const state = j.status === "running" ? (j.current || "Starting\u2026")
      : j.status === "stopped" ? "Stopped" : "Done";
    top.appendChild(el("span", "dl-pct", state));
    item.appendChild(top);
    const handled = j.started + j.skipped + j.failed.length;
    const track = el("div", "dl-progress-track");
    const bar = el("div", "dl-progress");
    bar.style.width = (j.total ? Math.round((handled / j.total) * 100) : 0) + "%";
    track.appendChild(bar);
    item.appendChild(track);
    const parts = [`${j.started} of ${j.total} episodes started`];
    if (j.skipped) parts.push(`${j.skipped} already downloaded`);
    if (j.failed.length) parts.push(`${j.failed.length} failed`);
    item.appendChild(el("div", "muted dl-season-sum", parts.join(" \u00b7 ")));
    for (const f of j.failed) item.appendChild(el("div", "muted dl-error", `${f.episode}: ${f.error}`));
    const foot = el("div", "dl-item-foot");
    foot.appendChild(el("span", "dl-size", ""));
    const btn = el("button", "btn btn-ghost dl-cancel", j.status === "running" ? "Stop" : "Dismiss");
    btn.title = j.status === "running"
      ? "Start no more episodes (the ones downloading carry on)" : "Clear this";
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      try {
        await api("/downloads/season/" + j.id, { method: "DELETE" });
      } catch (e) {
        console.warn("[downloads] season stop/dismiss failed:", e);
      }
      await refresh();
    });
    foot.appendChild(btn);
    item.appendChild(foot);
    list.appendChild(item);
  }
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
