// detail.js - the title detail page: openDetail / renderDetail (season
// picker, episode grid, Play / Sources / mark-watched controls).
//
// Split out of main.js (v0.4.0, review 2026-12-08 §7) when anime seasons
// reworked this page. Loaded by index.html BEFORE the other files, as a
// classic script: it shares the page's global scope, so it uses their helpers
// (api, el, startPlayback, the watched-state functions, ...) freely, but
// only inside functions: they haven't run yet when this file loads, so no
// top-level code here may touch their bindings.

async function openDetail(id, type, season, episode, autoplay, pick) {
  const gen = viewGen;
  try {
    const key = detailKey(id, type);
    let d = cacheGet(key);
    if (!d) {
      const qs = (type === "movie" || type === "tv") ? "?type=" + type : "";
      d = await api(`/tmdb/title/${id}${qs}`);
      cacheSet(key, d);
      // Also under its resolved type, which is what Now Playing looks up.
      if (d && d._type && d._type !== type) cacheSet(detailKey(id, d._type), d);
    }
    let currentEp = null;
    if (d._type === "tv") {
      if (season != null && episode != null) {
        // A Continue Watching card carries its resume episode - open that
        // directly instead of re-deriving the most-recent one. Coming back
        // from Now Playing after play next went on: the one it got to.
        const on = playedOn && playedOn.id === d.id && playedOn.type === d._type
          && playedOn.left.has(season + ":" + episode) ? playedOn : null;
        currentEp = on ? { season: on.season, episode: on.episode } : { season, episode };
      } else {
        // Cheap localhost read of local watch progress; defaults the picker and
        // the background prefetch to the episode the user is on.
        const wp = await api("/watch/progress/" + id + "?type=tv").catch(() => null);
        if (wp && wp.episode != null) currentEp = { season: wp.season, episode: wp.episode };
      }
    }
    if (gen !== viewGen) return; // left before it loaded
    renderDetail(d, currentEp, autoplay, pick);
  } catch (e) {
    if (gen !== viewGen) return;
    app.appendChild(el("p", "muted", "Could not load details: " + e.message));
  }
}

// ---- seasons as shown -------------------------------------------------------
// Anime that TMDB lumps into one season come with `layout` (the backend's
// app/seasons.py: TMDB's "Seasons" episode group): the real seasons, each
// episode carrying its TMDB numbers. Everything else uses TMDB's seasons.
// A view hides the difference from renderDetail:
//   seasons            [{n, subtitle, year}] as listed in the season picker
//   episodes(n)        the season's episodes: {e, s_tmdb, e_tmdb, name, ...}
//   toTmdb(n, e)       shown -> TMDB {season, episode} (what the API uses)
//   toDisplay(s, e)    TMDB -> shown {season, episode}, or null
//   first(n)           the number of the season's first episode, as shown
//   aired(n), all(n)   the season's shown episode numbers (aired / all)
function seasonView(d) {
  const last = d.last_episode_to_air;
  const airedTmdb = (s, e) => !!last && last.season_number != null && last.episode_number != null
    && (s < last.season_number || (s === last.season_number && e <= last.episode_number));
  if (d.layout && Array.isArray(d.layout.seasons) && d.layout.seasons.length) {
    const seasons = d.layout.seasons;
    const byN = new Map(seasons.map((s) => [s.n, s]));
    const epsOf = (n) => (byN.get(n) || { episodes: [] }).episodes;
    return {
      layout: true,
      seasons: seasons.map((s) => ({
        n: s.n, subtitle: seasonSubtitle(s, d.name || d.title),
        year: ((s.episodes.find((ep) => ep.air_date) || {}).air_date || "").slice(0, 4),
      })),
      episodes: async (n) => epsOf(n),
      toTmdb: (n, e) => {
        const x = epsOf(n).find((ep) => ep.e === e);
        return x ? { season: x.s_tmdb, episode: x.e_tmdb } : { season: n, episode: e };
      },
      toDisplay: (s, e) => {
        const real = realEpisode(d, s, e);
        for (const se of seasons) {
          const x = se.episodes.find((ep) => ep.s_tmdb === s && ep.e_tmdb === real);
          if (x) return { season: se.n, episode: x.e };
        }
        return null;
      },
      first: () => 1,
      aired: (n) => epsOf(n).filter((ep) => airedTmdb(ep.s_tmdb, ep.e_tmdb)).map((ep) => ep.e),
      all: (n) => epsOf(n).map((ep) => ep.e),
    };
  }
  const seasons = (d.seasons || []).filter((s) => s.season_number !== 0)
    .map((s) => ({ n: s.season_number,
                   subtitle: seasonSubtitle({ n: s.season_number, name: s.name }, d.name || d.title),
                   year: (s.air_date || "").slice(0, 4) }));
  return {
    layout: false,
    seasons,
    episodes: async (n) => {
      const data = await api(`/tmdb/season/${d.id}/${n}`);
      return (data.episodes || []).slice()
        .sort((a, b) => a.episode_number - b.episode_number)
        .map((ep) => ({ e: ep.episode_number, s_tmdb: n, e_tmdb: ep.episode_number, name: ep.name,
                        overview: ep.overview, still_path: ep.still_path, air_date: ep.air_date }));
    },
    toTmdb: (n, e) => ({ season: n, episode: e }),
    toDisplay: (s, e) => (seasons.some((x) => x.n === s) ? { season: s, episode: realEpisode(d, s, e) } : null),
    first: (n) => seasonStart(d, n),
    aired: (n) => airedEpisodes(d, n),
    all: (n) => airedEpisodes(d, n),
  };
}

// A season's own name (a layout's, or TMDB's), shown under "Season N" unless
// it only says that ("Season 2", "Season 02") or repeats the show's name.
function seasonSubtitle(s, showName) {
  const name = (s.name || "").trim();
  if (!name) return "";
  const m = /^season\s*0*(\d+)$/i.exec(name);
  if (m && Number(m[1]) === s.n) return "";
  // Nor the show's own name again ("Bleach" season 1: 39 of the 368 named
  // seasons in the anime survey, review 2026-12-09 §3).
  if (showName && name.toLowerCase() === String(showName).trim().toLowerCase()) return "";
  return name;
}

// How long the mouse rests on an episode card before it is selected.
const HOVER_SELECT_MS = 250;

// A button that opens its choices beside it (the picker row's Download and
// Watched). One group is open at a time; a click elsewhere, Escape, or
// opening another closes it. Keyboard: Enter opens it and focuses the first
// choice; the row's Left/Right then move through the choices.
function buttonGroup(label) {
  const wrap = el("span", "btn-group");
  const toggle = el("button", "btn btn-ghost group-toggle", label);
  toggle.setAttribute("aria-expanded", "false");
  const items = el("span", "group-items");
  wrap.appendChild(toggle);
  wrap.appendChild(items);
  const g = {
    el: wrap,
    add(text) {
      const b = el("button", "btn btn-ghost group-item", text);
      items.appendChild(b);
      return b;
    },
    open(focusFirst) {
      for (const other of document.querySelectorAll(".btn-group.open")) {
        if (other !== wrap) other._group.close();
      }
      wrap.classList.add("open");
      toggle.setAttribute("aria-expanded", "true");
      const first = items.querySelector("button:not(:disabled)");
      if (focusFirst && first) first.focus();
    },
    close(focusToggle) {
      wrap.classList.remove("open");
      toggle.setAttribute("aria-expanded", "false");
      if (focusToggle) toggle.focus();
    },
  };
  wrap._group = g;
  toggle.addEventListener("click", (e) => {
    if (wrap.classList.contains("open")) g.close();
    // A click from the keyboard (detail 0) moves focus into the choices.
    else g.open(e.detail === 0);
  });
  return g;
}

// A click outside an open group closes it (one listener for the page). Not
// on mousedown over another group: closing this one would slide that
// group's button left before the mouse comes up, and the click would miss
// it. Its own click closes this one (open() closes the others).
document.addEventListener("mousedown", (e) => {
  if (e.target.closest && e.target.closest(".btn-group")) return;
  for (const g of document.querySelectorAll(".btn-group.open")) g._group.close();
});

// The per-show "Season layout" choice (anime with more than one): TMDB
// order or one of the show's episode groups. PUT /tmdb/layout stores it
// (synced between the PCs) and answers with the new layout.
function layoutChooser(d, currentEp) {
  const choices = d.layout_choices || [];
  if (choices.length < 2) return null;
  const options = [{ value: "auto", label: "Automatic" },
    ...choices.map((c) => ({ value: c.id, label: c.seasons ? `${c.name} (${c.seasons} seasons)` : c.name }))];
  const current = options.some((o) => o.value === d.layout_choice) ? d.layout_choice : "auto";
  return settingsDropdown("layout-choice", "Season layout", options, current, async (choice) => {
    let res;
    try {
      res = await api(`/tmdb/layout/${d.id}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ choice }),
      });
    } catch (e) {
      console.warn("[layout] saving the season layout failed:", e);
      toast("Couldn't change the season layout");
      return false;
    }
    const nd = { ...d, ...res };
    cacheSet(detailKey(d.id, "tv"), nd);
    renderDetail(nd, currentEp);
    return true;
  });
}

// Episode air dates. Created once: Intl formatters are costly to build per card.
const AIR_DATE_FMT = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", year: "numeric" });

// TMDB air_date "YYYY-MM-DD" -> "May 8, 2025" (aired, incl. today) or
// "Airs Jun 3, 2026" (future); "" for null/garbage. Parsed as a LOCAL date:
// new Date("2025-05-08") is UTC midnight, which shows May 7 west of UTC.
function episodeAirLabel(airDate, now = new Date()) {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(airDate || "");
  if (!m) return "";
  const day = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
  if (isNaN(day)) return "";
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const text = AIR_DATE_FMT.format(day);
  return day > today ? "Airs " + text : text;
}

// autoplay: press Play once rendered (a poster's "Play"); pick: open the
// source list instead (a poster's "Choose source..."), or "download" to
// download the top source (a poster's "Download").
function renderDetail(d, currentEp, autoplay, pick) {
  stopPlayPoll();
  app.innerHTML = "";
  const wrap = el("div", "detail");
  const top = el("div", "detail-top");
  const img = el("img", "poster");
  img.src = d.poster_path ? `https://image.tmdb.org/t/p/w500${d.poster_path}` : "";
  top.appendChild(img);
  wrap.appendChild(top);

  const info = el("div", "info");
  info.appendChild(el("h1", null, d.title || d.name || "Unknown"));
  const year = (d.release_date || d.first_air_date || "").slice(0, 4);
  const genres = (d.genres || []).map((g) => g.name).join(" \u00b7 ");
  info.appendChild(el("div", "meta", [year, genres, `\u2605 ${d.vote_average ?? "\u2014"}`].filter(Boolean).join("   ")));
  info.appendChild(el("div", "overview", d.overview || ""));
  if (d._type === "tv") {
    const chooser = layoutChooser(d, currentEp);
    if (chooser) info.appendChild(chooser);
  }

  let seasonSel = null, episodeSel = null, selectedEp = 1, curSeason = 1, curEp = 1, view = null;
  let picker = null, pickerActiveEl = null, seasonBtn = null, grid = null;
  // TV watched state: completed episodes by TMDB season (all seasons) and
  // the shown season's per-episode progress, keyed by the episode number
  // shown. Labels/ticks read these and repaint after every mark, so nothing
  // waits for a reload.
  const wm = {};
  let seasonProgress = {};
  let updateMarkLabels = () => {};
  let paintAllEpisodes = () => {};
  // Watched state and marking for the episodes as shown; wm and the API
  // stay in TMDB numbering (seasonView converts).
  const watchedShown = (s, e) => {
    const t = view.toTmdb(s, e);
    return isEpWatched(wm, t.season, t.episode);
  };
  const seasonDoneShown = (s) => {
    const aired = view.aired(s);
    return aired.length > 0 && aired.every((e) => watchedShown(s, e));
  };
  const markEps = async (s, eps, watched) => {
    const bySeason = new Map();
    for (const e of eps) {
      const t = view.toTmdb(s, e);
      if (!bySeason.has(t.season)) bySeason.set(t.season, []);
      bySeason.get(t.season).push(t.episode);
    }
    for (const [ts, list] of bySeason) await setEpisodesWatched(d, wm, ts, list, watched);
  };
  const markSeason = async (s, watched) => {
    // TMDB's own seasons: as before (an unmark clears the whole season).
    // A layout season can be part of a TMDB season, so it marks or
    // unmarks exactly its own episodes.
    if (!view.layout) return setSeasonWatched(d, wm, s, watched);
    const eps = watched ? view.aired(s).filter((e) => !watchedShown(s, e)) : view.all(s);
    await markEps(s, eps, watched);
  };
  const confirmUnmarkSeason = (s) =>
    confirmUnmark(`season ${s}`, view.all(s).filter((e) => watchedShown(s, e)).length);
  if (d._type === "tv" && Array.isArray(d.seasons) && d.seasons.length) {
    // Proxies so the downstream play/prefetch/mark-watched code that reads
    // *.value keeps working; the episode grid and the season dropdown are the
    // real selectors (they mutate selectedEp / curSeason).
    // With an anime layout (detail.js seasonView) the page shows the real
    // seasons: curSeason / selectedEp are those numbers, `label` shows them,
    // and `value` is TMDB's numbering, which every API call uses.
    view = seasonView(d);
    episodeSel = {
      get value() { return String(view.toTmdb(curSeason, selectedEp).episode); },
      get label() { return String(selectedEp); },
    };
    seasonSel = {
      get value() { return String(view.toTmdb(curSeason, selectedEp).season); },
      get label() { return String(curSeason); },
    };
    // The episode the user is on (TMDB numbers from Continue Watching or
    // their progress), as shown.
    const shownCurrent = currentEp ? view.toDisplay(currentEp.season, currentEp.episode) : null;
    const freshTmdbSeasons = new Set();
    picker = el("div", "ep-picker");
    // Custom season dropdown. A native <select> traps the arrow keys (focusing
    // it and pressing up/down changes the season, so you can never reach the
    // episodes). This is a button you "enter" with Enter/Space; only while the
    // list is open do the arrows do anything.
    seasonBtn = el("button", "season-btn", `Season ${curSeason}`);
    seasonBtn.setAttribute("aria-haspopup", "listbox");
    seasonBtn.setAttribute("aria-expanded", "false");
    const seasonList = el("div", "season-list");
    seasonList.setAttribute("role", "listbox");
    seasonList.tabIndex = -1;
    const seasonItems = [];
    for (const s of view.seasons) {
      const item = el("div", "season-item", `Season ${s.n}`);
      // An anime layout's own name for the season ("Culling Game"), under it.
      if (s.subtitle) item.appendChild(el("span", "season-sub", s.subtitle));
      item.dataset.season = s.n;
      item.setAttribute("role", "option");
      seasonList.appendChild(item);
      seasonItems.push(item);
    }
    picker.appendChild(seasonBtn);
    picker.appendChild(seasonList);
    wrap.appendChild(picker);
    // The season's own name over its episodes (v0.4.0, plan B): only when
    // it says more than "Season N".
    const seasonHead = el("div", "season-head");
    wrap.appendChild(seasonHead);
    grid = el("div", "ep-grid");
    wrap.appendChild(grid);
    const showSeasonHead = (n) => {
      seasonHead.innerHTML = "";
      const info = view.seasons.find((x) => x.n === n);
      if (!info || !info.subtitle) return;
      seasonHead.appendChild(el("div", "season-head-name", info.subtitle));
      const count = view.aired(n).length;
      const sub = [count ? `${count} episode${count === 1 ? "" : "s"}` : "", info.year || ""]
        .filter(Boolean).join(" \u00b7 ");
      if (sub) seasonHead.appendChild(el("div", "season-head-sub", sub));
    };

    const setEp = (n) => {
      selectedEp = n;
      grid.querySelectorAll(".ep-card").forEach((c) =>
        c.classList.toggle("selected", Number(c.dataset.ep) === n));
      updateMarkLabels();
    };
    // Progress bar + check on an episode card, from wm/seasonProgress.
    const paintEpisode = (card) => {
      const n = Number(card.dataset.ep);
      const pw = card.querySelector(".poster-wrap");
      if (!pw) return;
      pw.querySelectorAll(".card-progress, .card-check").forEach((x) => x.remove());
      const done = watchedShown(curSeason, n);
      const p = seasonProgress[n];
      const frac = done ? 1 : (p && p.duration_ms > 0 ? Math.min(1, p.position_ms / p.duration_ms) : 0);
      if (frac > 0) {
        const bar = el("div", "card-progress");
        const fill = el("i");
        fill.style.width = (frac * 100) + "%";
        bar.appendChild(fill);
        pw.appendChild(bar);
      }
      if (done) pw.appendChild(el("span", "card-check", "\u2713"));
    };
    paintAllEpisodes = () => grid.querySelectorAll(".ep-card").forEach(paintEpisode);
    // Mark/unmark from a menu or button, then repaint. Unmarking also
    // clears the saved position (the backend does the same).
    const changeWatched = async (fn, season, eps, watched) => {
      await fn();
      if (season === curSeason && !watched) {
        for (const e of eps || Object.keys(seasonProgress).map(Number)) {
          if (seasonProgress[e]) seasonProgress[e] = { ...seasonProgress[e], position_ms: 0, completed: false };
        }
      }
      paintAllEpisodes();
      updateMarkLabels();
    };
    const episodeMenu = (n) => {
      const s = curSeason;
      const watched = watchedShown(s, n);
      const upTo = [];
      for (let e = view.first(s); e <= n; e++) if (!watchedShown(s, e)) upTo.push(e);
      const seasonDone = seasonDoneShown(s);
      return [
        { label: `Play E${n}`, action: () => { setEp(n); startPlayback(d, btn, seasonSel, episodeSel); } },
        {
          label: "Choose source\u2026",
          action: () => { setEp(n); startPlayback(d, btn, seasonSel, episodeSel, { list: true }); },
        },
        {
          label: "Download",
          action: () => { setEp(n); startPlayback(d, btn, seasonSel, episodeSel, { download: true }); },
        },
        {
          label: `Download season ${s}`,
          disabled: !view.aired(s).length,
          action: () => downloadSeason(d, view, s),
        },
        { separator: true },
        {
          label: watched ? "Unmark episode watched" : "Mark episode watched",
          action: () => changeWatched(() => markEps(s, [n], !watched), s, [n], !watched),
        },
        {
          label: "Mark watched up to here",
          disabled: !upTo.length,
          action: () => changeWatched(() => markEps(s, upTo, true), s, upTo, true),
        },
        {
          label: seasonDone ? "Unmark season watched" : "Mark season watched",
          disabled: !seasonDone && !view.aired(s).length,
          action: () => {
            if (seasonDone && !confirmUnmarkSeason(s)) return;
            return changeWatched(() => markSeason(s, !seasonDone), s, null, !seasonDone);
          },
        },
      ];
    };
    // Keep keyboard focus in the episode list (the current card) rather than
    // letting it fall back to the Play button.
    const focusCurrentCard = () => {
      const cards = [...grid.querySelectorAll(".ep-card")];
      const cur = cards.find((c) => Number(c.dataset.ep) === selectedEp) || cards[0];
      if (cur) cur.focus();
    };
    // Grid keyboard nav, added once (not per render) so listeners don't
    // accumulate across season changes: arrows move between cards, Enter/Space
    // plays the focused card.
    grid.addEventListener("keydown", (e) => {
      // Stop the global document keydown handler from also running its own
      // grid-nav on the same key (that double-handling was the dual-focus bug).
      if (["ArrowRight", "ArrowLeft", "ArrowDown", "ArrowUp", "Enter", " ", "Spacebar"].includes(e.key)) {
        e.stopPropagation();
      }
      if (e.key === "Enter" || e.key === " " || e.key === "Spacebar") {
        const card = e.target.closest(".ep-card");
        if (!card) return;
        e.preventDefault();
        setEp(Number(card.dataset.ep));
        startPlayback(d, btn, seasonSel, episodeSel);
        return;
      }
      if (!["ArrowRight", "ArrowLeft", "ArrowDown", "ArrowUp"].includes(e.key)) return;
      e.preventDefault();
      const cards = [...grid.querySelectorAll(".ep-card")];
      const i = cards.indexOf(document.activeElement);
      if (i === -1) { cards[0].focus(); return; }
      // Down/Up move a full column (next/prev row); Left/Right move within a
      // row. The column count comes from the live grid so it tracks the
      // responsive breakpoints (4/3/2/1).
      const cols = (getComputedStyle(grid).gridTemplateColumns || "").split(" ").filter(Boolean).length || 1;
      // Up from the top row returns to the picker row (the control last used).
      if (e.key === "ArrowUp" && i < cols) { (pickerActiveEl || seasonBtn).focus(); return; }
      let next;
      if (e.key === "ArrowRight") next = Math.min(i + 1, cards.length - 1);
      else if (e.key === "ArrowLeft") next = Math.max(i - 1, 0);
      else if (e.key === "ArrowDown") next = Math.min(i + cols, cards.length - 1);
      else next = Math.max(i - cols, 0);
      cards[next].focus();
      cards[next].scrollIntoView({ block: "center" });
      // If the card ended up above the visible area (below the topbar),
      // scroll up so the picker row is in view.
      const rect = cards[next].getBoundingClientRect();
      const tb = document.querySelector(".topbar");
      const topLimit = (tb ? tb.offsetHeight : 0) + 8;
      if (rect.top < topLimit) {
        const pk = grid.closest(".detail")?.querySelector(".ep-picker");
        if (pk) {
          const pkPageY = pk.getBoundingClientRect().top + window.scrollY;
          window.scrollTo(0, pkPageY - topLimit);
        }
      }
      });

    // Fetch a season's episodes and render them as cards (still, title,
    // synopsis). Stills are proxied + disk-cached like posters (offline-safe).
    // Only the season picked last is drawn: a slower one, picked before it,
    // put its episodes under the new season's name, and Play then played
    // that number of the wrong season.
    let episodesLoad = 0;
    const renderEpisodes = async (season) => {
      const load = ++episodesLoad;
      grid.innerHTML = "";
      grid.appendChild(el("div", "ep-loading", "Loading episodes..."));
      let eps = [];
      try {
        eps = await view.episodes(season);
        // Progress for every TMDB season this season's episodes come from
        // (a layout season can span two), keyed by the episode shown.
        const tmdbSeasons = [...new Set(eps.map((ep) => ep.s_tmdb))];
        const progs = await Promise.all(tmdbSeasons.map((ts) =>
          api(`/watch/progress/${d.id}/season/${ts}`).catch(() => ({}))));
        if (load !== episodesLoad) return;
        seasonProgress = {};
        tmdbSeasons.forEach((ts, i) => {
          const prog = progs[i] || {};
          // These rows are the freshest view of that season's watched state.
          const set = new Set();
          for (const [e, p] of Object.entries(prog)) if (p.completed) set.add(Number(e));
          if (set.size) wm[ts] = set; else delete wm[ts];
          freshTmdbSeasons.add(ts);
          for (const ep of eps) {
            if (ep.s_tmdb === ts && prog[ep.e_tmdb]) seasonProgress[ep.e] = prog[ep.e_tmdb];
          }
        });
      } catch (e) {
        if (load !== episodesLoad) return;
        grid.innerHTML = "";
        grid.appendChild(el("div", "muted", "Could not load episodes."));
        return;
      }
      grid.innerHTML = "";
      if (!eps.length) { grid.appendChild(el("div", "muted", "No episodes found.")); return; }
      for (const ep of eps) {
        const card = el("div", "ep-card");
        card.dataset.ep = ep.e;
        card.tabIndex = 0;
        card.setAttribute("role", "button");
        const key = d.id + "-s" + ep.s_tmdb + "e" + ep.e_tmdb;
        const img = el("img", "ep-still");
        if (ep.still_path) {
          img.src = API + "/tmdb/image?path=" + encodeURIComponent(ep.still_path)
            + "&key=" + encodeURIComponent(key) + "&size=w500";
        } else {
          card.classList.add("no-still");
        }
        const posterWrap = el("div", "poster-wrap");
        posterWrap.appendChild(img);
        card.appendChild(posterWrap);
        paintEpisode(card);
        const body = el("div", "ep-body");
        body.appendChild(el("div", "ep-name", `E${ep.e} \u00b7 ${ep.name || "Untitled"}`));
        const airLabel = episodeAirLabel(ep.air_date);
        if (airLabel) body.appendChild(el("div", "ep-date", airLabel));
        if (ep.overview) body.appendChild(el("div", "ep-overview", ep.overview));
        card.appendChild(body);
        card.addEventListener("click", () => { setEp(ep.e); startPlayback(d, btn, seasonSel, episodeSel); });
        card._ctxMenu = (c, at) => openContextMenu(episodeMenu(ep.e), at || c);
        card.addEventListener("mouseenter", () => {
          if (ctxMenuEl) return; // don't move the selection under an open menu
          // Same pointer-moved guard as the home rows: card.focus() scrolls the
          // card into view, which would otherwise leave a different card under
          // the stationary cursor and chain into a re-hover loop. Ignore hovers
          // that are just scroll-induced (no physical move / within the lock); a
          // real mouse move re-arms pointerMoved so hover-to-select still works.
          if (!pointerMoved || Date.now() < scrollLockUntil) return;
          pointerMoved = false;
          // Selected only once the mouse rests on the card: on the way up
          // to the buttons it crosses other cards, which used to become the
          // episode Play played.
          clearTimeout(card._hoverTimer);
          card._hoverTimer = setTimeout(() => {
            if (ctxMenuEl) return;
            card.focus();
            setEp(ep.e);
            scrollLockUntil = Date.now() + 120;
          }, HOVER_SELECT_MS);
        });
        card.addEventListener("mouseleave", () => clearTimeout(card._hoverTimer));
        grid.appendChild(card);
      }
      // Default to the user's current episode if it's in this season, else
      // its first.
      const cur = shownCurrent && shownCurrent.season === season ? shownCurrent.episode : null;
      setEp(cur && cur >= 1 ? cur : view.first(season));
      paintAllEpisodes();
      focusCurrentCard();
    };

    const openSeasons = () => {
      seasonList.classList.add("open");
      seasonBtn.setAttribute("aria-expanded", "true");
      seasonItems.forEach((it) => it.classList.toggle("active", Number(it.dataset.season) === curSeason));
      seasonList.focus();
    };
    const closeSeasons = () => {
      seasonList.classList.remove("open");
      seasonBtn.setAttribute("aria-expanded", "false");
      seasonBtn.focus();
    };
    const pickSeason = (n) => {
      seasonList.classList.remove("open");
      seasonBtn.setAttribute("aria-expanded", "false");
      curSeason = n;
      seasonBtn.textContent = `Season ${n}`;
      showSeasonHead(n);
      renderEpisodes(n);
    };
    seasonBtn.addEventListener("keydown", (e) => {
      // Only the dropdown keys are handled here; Left/Right/Down/Up are handled
      // by the picker-row handler (the season selector is part of that row).
      if (["Enter", " ", "Spacebar", "Escape"].includes(e.key)) e.stopPropagation();
      if (e.key === "Enter" || e.key === " " || e.key === "Spacebar") {
        e.preventDefault();
        openSeasons();
      } else if (e.key === "Escape") {
        closeSeasons();
      }
    });
    seasonBtn.addEventListener("click", () => {
      if (seasonList.classList.contains("open")) closeSeasons();
      else openSeasons();
    });
    seasonList.addEventListener("keydown", (e) => {
      if (["ArrowDown", "ArrowUp", "Enter", " ", "Spacebar", "Escape"].includes(e.key)) e.stopPropagation();
      const active = seasonList.querySelector(".season-item.active");
      let idx = seasonItems.indexOf(active);
      if (e.key === "ArrowDown") { e.preventDefault(); idx = Math.min(idx + 1, seasonItems.length - 1); }
      else if (e.key === "ArrowUp") { e.preventDefault(); idx = Math.max(idx - 1, 0); }
      else if (e.key === "Enter" || e.key === " " || e.key === "Spacebar") { e.preventDefault(); pickSeason(Number(seasonItems[idx].dataset.season)); return; }
      else if (e.key === "Escape") { e.preventDefault(); closeSeasons(); return; }
      else return;
      seasonItems.forEach((it, i) => it.classList.toggle("active", i === idx));
      seasonItems[idx].scrollIntoView({ block: "nearest" });
    });
    seasonItems.forEach((it) => it.addEventListener("click", () => pickSeason(Number(it.dataset.season))));

    // Default to the user's current season/episode if listed, else S1E1.
    curSeason = view.seasons.length ? view.seasons[0].n : 1;
    curEp = 1;
    if (shownCurrent) {
      curSeason = shownCurrent.season;
      curEp = (shownCurrent.episode && shownCurrent.episode >= 1) ? shownCurrent.episode : 1;
    }
    seasonBtn.textContent = `Season ${curSeason}`;
    showSeasonHead(curSeason);
    // Set now, not when the season's episodes load, so Play (and autoplay
    // from a Continue Watching card) targets the right episode at once.
    selectedEp = curEp;
    renderEpisodes(curSeason);
    fetchWatchedMap(d.id).then((m) => {
      // Keep the shown season's fresher rows; take the rest.
      for (const [k, v] of Object.entries(m)) if (!freshTmdbSeasons.has(Number(k))) wm[k] = v;
      paintAllEpisodes();
      updateMarkLabels();
    });
  }

  const playLabel = playLabelFor(d, seasonSel, episodeSel);
  const btn = el("button", "btn play-btn", playLabel);
  btn.addEventListener("click", () => startPlayback(d, btn, seasonSel, episodeSel));
  // Play plays (one click, the top source) unless the Play button setting
  // says "list"; Sources always opens the list, with Download.
  const srcBtn = el("button", "btn btn-ghost sources-btn", "Sources");
  srcBtn.addEventListener("click", () => startPlayback(d, btn, seasonSel, episodeSel, { list: true }));
  btn._sourcesBtn = srcBtn;
  ensurePlayPrefs();

  // Mark-as-watched controls (manual). A movie marks the title. A show has
  // two groups in the picker row (v0.4.0), each a button that opens its
  // choices beside it: Download (this episode, the season) and Watched (the
  // season, the show). Marking one episode is in its card's menu only: a
  // button for "the selected episode" marked whichever card the mouse last
  // crossed on its way to the button.
  const actionRow = el("div", "btn-row");
  let dlGroup = null, watchGroup = null, dlEpBtn = null, markSeasonBtn = null, markShowBtn = null;
  if (d._type === "tv") {
    dlGroup = buttonGroup("Download");
    dlEpBtn = dlGroup.add("");
    const dlSeasonBtn = dlGroup.add("");
    watchGroup = buttonGroup("Watched");
    markSeasonBtn = watchGroup.add("");
    markShowBtn = watchGroup.add("");
    updateMarkLabels = () => {
      const se = shownEp(seasonSel, episodeSel);
      dlEpBtn.textContent = `S${se.season} E${se.episode}`;
      dlSeasonBtn.textContent = `Season ${curSeason}`;
      dlSeasonBtn.disabled = !view.aired(curSeason).length;
      if (!markSeasonBtn.classList.contains("saving")) {
        markSeasonBtn.textContent = seasonDoneShown(curSeason)
          ? `Unmark season ${curSeason}` : `Season ${curSeason}`;
      }
      if (!markShowBtn.classList.contains("saving")) {
        markShowBtn.textContent = showAllWatched(d, wm) ? "Unmark show" : "Show";
      }
      // Play names the episode it will play, as the selection moves.
      if (!btn.disabled) btn.textContent = playLabelFor(d, seasonSel, episodeSel);
    };
    const repaint = () => { paintAllEpisodes(); updateMarkLabels(); };
    const clearShownProgress = () => {
      for (const e of Object.keys(seasonProgress)) {
        seasonProgress[e] = { ...seasonProgress[e], position_ms: 0, completed: false };
      }
    };
    const runMark = (b, fn) => {
      b.classList.add("saving");
      runMarkButton(b, fn, () => { b.classList.remove("saving"); repaint(); });
    };
    dlEpBtn.addEventListener("click", () => {
      dlGroup.close();
      startPlayback(d, btn, seasonSel, episodeSel, { download: true });
    });
    dlSeasonBtn.addEventListener("click", () => {
      dlGroup.close();
      downloadSeason(d, view, curSeason);
    });
    markSeasonBtn.addEventListener("click", () => {
      const s = curSeason, w = !seasonDoneShown(s);
      if (!w && !confirmUnmarkSeason(s)) return;
      runMark(markSeasonBtn, async () => {
        await markSeason(s, w);
        if (!w) clearShownProgress();
      });
    });
    markShowBtn.addEventListener("click", () => {
      const w = !showAllWatched(d, wm);
      if (!w && !confirmUnmark(d.name || "this show", watchedCount(wm))) return;
      runMark(markShowBtn, async () => {
        await setShowWatched(d, wm, w);
        if (!w) clearShownProgress();
      });
    });
    actionRow.appendChild(dlGroup.el);
    actionRow.appendChild(watchGroup.el);
    updateMarkLabels();
  } else {
    const mBtn = el("button", "btn btn-ghost", "Mark as watched");
    let movieDone = false;
    const relabel = () => { mBtn.textContent = movieDone ? "Unmark watched" : "Mark as watched"; };
    movieWatched(d.id).then((w) => { movieDone = w; if (!mBtn.disabled) relabel(); });
    mBtn.addEventListener("click", () => runMarkButton(mBtn, async () => {
      await setMovieWatched(d.id, !movieDone);
      movieDone = !movieDone;
    }, relabel));
    actionRow.appendChild(mBtn);
  }

  // On TV the Play + mark-watched controls sit in the picker row (next to the
  // season selector) so they share one keyboard flow with the episode grid:
  // Left/Right move across the row, Down enters the grid, Enter/Space activates.
  // Movies keep them in the info panel.
  if (d._type === "tv") {
    picker.appendChild(btn);
    picker.appendChild(srcBtn);
    picker.appendChild(actionRow);
    // The row's buttons as shown: a group's choices only while it's open.
    const rowBtnsNow = () => [...picker.querySelectorAll("button")]
      .filter((b) => !b.closest(".season-list") && !b.disabled && b.offsetParent !== null);
    pickerActiveEl = seasonBtn;
    picker.addEventListener("focusin", (e) => {
      if (e.target.tagName === "BUTTON") pickerActiveEl = e.target;
    });
    picker.addEventListener("keydown", (e) => {
      if (["ArrowLeft", "ArrowRight", "ArrowDown", "ArrowUp", "Enter", " ", "Spacebar"].includes(e.key)) {
        e.stopPropagation();
      }
      const rowBtns = rowBtnsNow();
      const idx = rowBtns.indexOf(document.activeElement);
      if (e.key === "Escape") {
        const g = document.activeElement && document.activeElement.closest(".btn-group.open");
        if (g) { e.stopPropagation(); g._group.close(true); }
        return;
      }
      if (e.key === "ArrowRight") { e.preventDefault(); const n = rowBtns[Math.min(idx + 1, rowBtns.length - 1)]; if (n) n.focus(); }
      else if (e.key === "ArrowLeft") { e.preventDefault(); const n = rowBtns[Math.max(idx - 1, 0)]; if (n) n.focus(); }
      else if (e.key === "ArrowDown") { e.preventDefault(); const cards = [...grid.querySelectorAll(".ep-card")]; if (cards.length) cards[0].focus(); }
      else if (e.key === "ArrowUp") { e.preventDefault(); }
      else if (e.key === "Enter" || e.key === " " || e.key === "Spacebar") {
        const a = document.activeElement;
        // The season selector opens its dropdown via its own handler
        // (stopPropagation); the plain buttons activate here.
        if (a && a !== seasonBtn && a.tagName === "BUTTON") { e.preventDefault(); a.click(); }
      }
    });
  } else {
    info.appendChild(btn);
    info.appendChild(srcBtn);
    info.appendChild(actionRow);
  }

  top.appendChild(info);
  app.appendChild(wrap);
  window.scrollTo(0, 0);
  // Kick off the background source prefetch once the user has settled on the
  // card (debounced), so Play can show a populated or near-instant list.
  schedulePrefetch(d, seasonSel, episodeSel);
  showHero();
  heroEl.classList.add("full");
  document.body.classList.add("full-hero");
  showBackdrop(d);
  if (autoplay) btn.click();
  else if (pick === "download") startPlayback(d, btn, seasonSel, episodeSel, { download: true });
  else if (pick) srcBtn.click();
}
