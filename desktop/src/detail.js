// detail.js - the title detail page: openDetail / renderDetail (season
// picker, episode grid, Play / Sources / mark-watched controls).
//
// Split out of main.js (v0.4.0, review 2026-12-08 §7) when anime seasons
// reworked this page. Loaded by index.html BEFORE main.js as a classic
// script: it shares the page's global scope, so it uses main.js helpers
// (api, el, startPlayback, the watched-state functions, ...) freely, but
// only inside functions: main.js hasn't run yet when this file loads, so no
// top-level code here may touch its bindings.

async function openDetail(id, type, season, episode, autoplay, pick) {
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
        // directly instead of re-deriving the most-recent one.
        currentEp = { season, episode };
      } else {
        // Cheap localhost read of local watch progress; defaults the picker and
        // the background prefetch to the episode the user is on.
        const wp = await api("/watch/progress/" + id + "?type=tv").catch(() => null);
        if (wp && wp.episode != null) currentEp = { season: wp.season, episode: wp.episode };
      }
    }
    renderDetail(d, currentEp, autoplay, pick);
  } catch (e) {
    app.appendChild(el("p", "muted", "Could not load details: " + e.message));
  }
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

  let seasonSel = null, episodeSel = null, selectedEp = 1, curSeason = 1, curEp = 1;
  let picker = null, pickerActiveEl = null, seasonBtn = null, grid = null;
  // TV watched state: completed episodes by season (all seasons) and the
  // shown season's per-episode progress. Labels/ticks read these and
  // repaint after every mark, so nothing waits for a reload.
  const wm = {};
  let seasonProgress = {};
  let updateMarkLabels = () => {};
  let paintAllEpisodes = () => {};
  if (d._type === "tv" && Array.isArray(d.seasons) && d.seasons.length) {
    // Proxies so the downstream play/prefetch/mark-watched code that reads
    // *.value keeps working; the episode grid and the season dropdown are the
    // real selectors (they mutate selectedEp / curSeason).
    episodeSel = { get value() { return String(selectedEp); } };
    seasonSel = { get value() { return String(curSeason); } };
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
    for (const s of d.seasons) {
      if (s.season_number === 0) continue;
      const item = el("div", "season-item", `Season ${s.season_number}`);
      item.dataset.season = s.season_number;
      item.setAttribute("role", "option");
      seasonList.appendChild(item);
      seasonItems.push(item);
    }
    picker.appendChild(seasonBtn);
    picker.appendChild(seasonList);
    wrap.appendChild(picker);
    grid = el("div", "ep-grid");
    wrap.appendChild(grid);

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
      const done = isEpWatched(wm, curSeason, n);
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
      const watched = isEpWatched(wm, s, n);
      const upTo = [];
      for (let e = 1; e <= n; e++) if (!isEpWatched(wm, s, e)) upTo.push(e);
      const seasonDone = seasonAllWatched(d, wm, s);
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
        { separator: true },
        {
          label: watched ? "Unmark episode watched" : "Mark episode watched",
          action: () => changeWatched(() => setEpisodesWatched(d, wm, s, [n], !watched), s, [n], !watched),
        },
        {
          label: "Mark watched up to here",
          disabled: !upTo.length,
          action: () => changeWatched(() => setEpisodesWatched(d, wm, s, upTo, true), s, upTo, true),
        },
        {
          label: seasonDone ? "Unmark season watched" : "Mark season watched",
          disabled: !seasonDone && !airedCount(d, s),
          action: () => changeWatched(() => setSeasonWatched(d, wm, s, !seasonDone), s, null, !seasonDone),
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
    const renderEpisodes = async (season) => {
      grid.innerHTML = "";
      grid.appendChild(el("div", "ep-loading", "Loading episodes..."));
      let eps = [];
      try {
        const [data, prog] = await Promise.all([
          api(`/tmdb/season/${d.id}/${season}`),
          api(`/watch/progress/${d.id}/season/${season}`).catch(() => ({})),
        ]);
        eps = (data.episodes || []).slice()
          .sort((a, b) => a.episode_number - b.episode_number);
        seasonProgress = prog || {};
        // This season's rows are the freshest view of its watched state.
        const set = new Set();
        for (const [e, p] of Object.entries(seasonProgress)) if (p.completed) set.add(Number(e));
        if (set.size) wm[season] = set; else delete wm[season];
      } catch (e) {
        grid.innerHTML = "";
        grid.appendChild(el("div", "muted", "Could not load episodes."));
        return;
      }
      grid.innerHTML = "";
      if (!eps.length) { grid.appendChild(el("div", "muted", "No episodes found.")); return; }
      for (const ep of eps) {
        const card = el("div", "ep-card");
        card.dataset.ep = ep.episode_number;
        card.tabIndex = 0;
        card.setAttribute("role", "button");
        const key = d.id + "-s" + season + "e" + ep.episode_number;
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
        body.appendChild(el("div", "ep-name", `E${ep.episode_number} \u00b7 ${ep.name || "Untitled"}`));
        const airLabel = episodeAirLabel(ep.air_date);
        if (airLabel) body.appendChild(el("div", "ep-date", airLabel));
        if (ep.overview) body.appendChild(el("div", "ep-overview", ep.overview));
        card.appendChild(body);
        card.addEventListener("click", () => { setEp(ep.episode_number); startPlayback(d, btn, seasonSel, episodeSel); });
        card._ctxMenu = (c, at) => openContextMenu(episodeMenu(ep.episode_number), at || c);
        card.addEventListener("mouseenter", () => {
          if (ctxMenuEl) return; // don't move the selection under an open menu
          // Same pointer-moved guard as the home rows: card.focus() scrolls the
          // card into view, which would otherwise leave a different card under
          // the stationary cursor and chain into a re-hover loop. Ignore hovers
          // that are just scroll-induced (no physical move / within the lock); a
          // real mouse move re-arms pointerMoved so hover-to-select still works.
          if (!pointerMoved || Date.now() < scrollLockUntil) return;
          pointerMoved = false;
          card.focus();
          setEp(ep.episode_number);
          scrollLockUntil = Date.now() + 120;
        });
        grid.appendChild(card);
      }
      // Default to the user's current episode if it's in this season, else E1.
      const cur = currentEp && currentEp.season === season ? currentEp.episode : null;
      setEp(cur && cur >= 1 ? cur : 1);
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
    curSeason = d.seasons.find((s) => s.season_number !== 0).season_number;
    curEp = 1;
    if (currentEp && d.seasons.some((x) => x.season_number === currentEp.season)) {
      curSeason = currentEp.season;
      curEp = (currentEp.episode && currentEp.episode >= 1) ? currentEp.episode : 1;
    }
    seasonBtn.textContent = `Season ${curSeason}`;
    // Set now, not when the season's episodes load, so Play (and autoplay
    // from a Continue Watching card) targets the right episode at once.
    selectedEp = curEp;
    renderEpisodes(curSeason);
    fetchWatchedMap(d.id).then((m) => {
      // Keep the shown season's fresher rows; take the rest.
      for (const [k, v] of Object.entries(m)) if (Number(k) !== curSeason || !wm[curSeason]) wm[k] = v;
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

  // Mark-as-watched controls (manual). A movie marks the title; a show marks
  // the selected episode, its season, or the whole show. Each label says
  // what a click will do (Mark or Unmark) for the current selection.
  const actionRow = el("div", "btn-row");
  let epBtn = null, markSeasonBtn = null, markShowBtn = null;
  if (d._type === "tv") {
    epBtn = el("button", "btn btn-ghost", "Mark episode watched");
    markSeasonBtn = el("button", "btn btn-ghost", "Mark season watched");
    markShowBtn = el("button", "btn btn-ghost", "Mark show watched");
    updateMarkLabels = () => {
      if (!epBtn.disabled) {
        epBtn.textContent = isEpWatched(wm, curSeason, selectedEp) ? "Unmark episode watched" : "Mark episode watched";
      }
      if (!markSeasonBtn.disabled) {
        markSeasonBtn.textContent = seasonAllWatched(d, wm, curSeason) ? "Unmark season watched" : "Mark season watched";
      }
      if (!markShowBtn.disabled) {
        markShowBtn.textContent = showAllWatched(d, wm) ? "Unmark show watched" : "Mark show watched";
      }
    };
    const repaint = () => { paintAllEpisodes(); updateMarkLabels(); };
    const clearShownProgress = () => {
      for (const e of Object.keys(seasonProgress)) {
        seasonProgress[e] = { ...seasonProgress[e], position_ms: 0, completed: false };
      }
    };
    epBtn.addEventListener("click", () => {
      const s = curSeason, n = selectedEp, w = !isEpWatched(wm, s, n);
      runMarkButton(epBtn, async () => {
        await setEpisodesWatched(d, wm, s, [n], w);
        if (!w && seasonProgress[n]) seasonProgress[n] = { ...seasonProgress[n], position_ms: 0 };
      }, repaint);
    });
    markSeasonBtn.addEventListener("click", () => {
      const s = curSeason, w = !seasonAllWatched(d, wm, s);
      runMarkButton(markSeasonBtn, async () => {
        await setSeasonWatched(d, wm, s, w);
        if (!w) clearShownProgress();
      }, repaint);
    });
    markShowBtn.addEventListener("click", () => {
      const w = !showAllWatched(d, wm);
      runMarkButton(markShowBtn, async () => {
        await setShowWatched(d, wm, w);
        if (!w) clearShownProgress();
      }, repaint);
    });
    actionRow.appendChild(epBtn);
    actionRow.appendChild(markSeasonBtn);
    actionRow.appendChild(markShowBtn);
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
    const rowBtns = [seasonBtn, btn, srcBtn, epBtn, markSeasonBtn, markShowBtn];
    pickerActiveEl = seasonBtn;
    rowBtns.forEach((b) => b.addEventListener("focus", () => { pickerActiveEl = b; }));
    picker.addEventListener("keydown", (e) => {
      if (["ArrowLeft", "ArrowRight", "ArrowDown", "ArrowUp", "Enter", " ", "Spacebar"].includes(e.key)) {
        e.stopPropagation();
      }
      const idx = rowBtns.indexOf(document.activeElement);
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
