// home.js - Cards and rows, the category tabs, and Home.

function makeCard(item, { withProgress = false } = {}) {
  const card = el("div", "card");
  card.dataset.id = item.id; // stable id so "back" can restore focus to this card
  card._item = item; // reference for the hero backdrop
  const img = el("img", "poster");
  img.loading = "lazy";
  img.alt = item.title || item.name || "";
  const src = posterSrc(item);
  if (src) {
    img.src = POSTER_PLACEHOLDER; // fill in when (near) visible
    img.dataset.posterSrc = src;
    observePoster(img);
  }
  const posterWrap = el("div", "poster-wrap");
  posterWrap.appendChild(img);

  // Progress bar overlay at the bottom of the poster (red, Netflix-style).
  // Drawn here only for Continue Watching movies, whose item already carries
  // it; every card (shows included, as watched / aired episodes) gets its
  // bar from POST /watch/status afterwards (decorateCards).
  if (item.position_ms != null && (item.duration_ms > 0 || item.completed) && item.type !== "tv") {
    const frac = item.completed ? 1 : Math.min(1, item.position_ms / item.duration_ms);
    const bar = el("div", "card-progress");
    const fill = el("i");
    fill.style.width = (frac * 100) + "%";
    bar.appendChild(fill);
    posterWrap.appendChild(bar);
    if (item.completed) posterWrap.appendChild(el("span", "card-check", "\u2713"));
  }
  card.appendChild(posterWrap);

  const meta = el("div", "meta");
  meta.appendChild(el("div", "title", item.title || item.name || ""));
  card.appendChild(meta);
  card.tabIndex = 0; // focusable so "back" can restore focus here
  card.setAttribute("role", "button");
  card.addEventListener("click", () => navPush("detail", { id: item.id, type: item.type, season: item.season, episode: item.episode }));
  card.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " " || e.key === "Spacebar") {
      e.preventDefault();
      navPush("detail", { id: item.id, type: item.type, season: item.season, episode: item.episode });
    }
  });
  card._ctxMenu = (c, at) => openContextMenu(() => posterMenuItems(item, withProgress), at || c);
  // Netflix/Prime-style: hovering a card updates the backdrop at the top
  // and moves the focus there so keyboard nav picks up from the mouse.
  card.addEventListener("mouseenter", () => {
    if (ctxMenuEl) return; // don't move focus under an open menu
    // Ignore hovers that are just the page scrolling under a stationary cursor
    // (no physical mouse move, or still within the scroll lock). A real mouse
    // move sets pointerMoved, so deliberate hover-to-navigate still works; this
    // only stops the scroll-induced re-hover chain from re-focusing/re-scrolling.
    if (!pointerMoved || Date.now() < scrollLockUntil) return;
    pointerMoved = false;
    showBackdrop(item);
    focusFromHover(card);
  });
  return card;
}

function makeRow(title, items, opts) {
  if (!items || !items.length) return null;
  const row = el("section", "row");
  row.appendChild(el("h2", null, title));
  const cards = el("div", "cards");
  for (const it of items) cards.appendChild(makeCard(it, opts));
  row.appendChild(cards);
  return row;
}

function normTmdb(it, type) {
  return { id: it.id, title: it.title || it.name, type, poster_path: it.poster_path,
           anime: tmdbIsAnime(it) };
}

// ---- category tabs: All / Movies / TV / Anime (v0.4.2) ----
// Anime = Animation + Japanese, the backend's seasons.is_anime rule, so a
// title counts the same here, in its season layout and in its sources. TMDB
// list results carry genre_ids, original_language and (shows) origin_country.
const ANIMATION_GENRE = 16;
function tmdbIsAnime(it) {
  if (!it) return false;
  const genres = it.genre_ids || (it.genres || []).map((g) => g && g.id);
  return genres.includes(ANIMATION_GENRE)
    && (it.original_language === "ja" || (it.origin_country || []).includes("JP"));
}

const CAT_TABS = [["all", "All"], ["movie", "Movies"], ["tv", "TV"], ["anime", "Anime"]];
const ANIME_SUBS = [["all", "All"], ["tv", "Shows"], ["movie", "Movies"]];

// Movies and TV leave anime out (it has its own tab); All keeps everything.
// Under Anime, `sub` narrows to shows or movies.
function filterByCat(items, cat, sub) {
  if (!cat || cat === "all") return items;
  if (cat === "anime") {
    return items.filter((it) => it.anime && (!sub || sub === "all" || it.type === sub));
  }
  return items.filter((it) => it.type === cat && !it.anime);
}

// The tab each screen (home, search, library) opens on when its history
// entry doesn't say: the last one picked there, kept across launches.
// localStorage can throw (or be empty) in some contexts; then it's All.
function savedTabs(screen) {
  try {
    const v = JSON.parse(localStorage.getItem("hm.tabs." + screen) || "null");
    if (v && CAT_TABS.some(([c]) => c === v.cat)) {
      return { cat: v.cat, sub: ANIME_SUBS.some(([c]) => c === v.sub) ? v.sub : "all" };
    }
  } catch (_) { /* fall through */ }
  return { cat: "all", sub: "all" };
}

function saveTabs(screen, cat, sub) {
  try { localStorage.setItem("hm.tabs." + screen, JSON.stringify({ cat, sub })); } catch (_) { /* ignore */ }
}

// The tab rows for a screen: the main row, plus All / Shows / Movies under
// Anime. onPick(cat, sub) re-renders; picking also remembers the choice.
// data-level/data-val let the focus map put focus back on the picked tab
// after the re-render replaces the buttons.
function catTabsEl(screen, cat, sub, onPick) {
  const wrap = el("div", "cat-tabs-wrap");
  const row = (choices, level, current, pick) => {
    const tabs = el("div", "cat-tabs" + (level === "sub" ? " cat-subtabs" : ""));
    for (const [val, label] of choices) {
      const t = el("button", "cat-tab" + (val === current ? " active" : ""), label);
      t.dataset.level = level;
      t.dataset.val = val;
      t.addEventListener("click", () => pick(val));
      tabs.appendChild(t);
    }
    wrap.appendChild(tabs);
  };
  row(CAT_TABS, "main", cat, (val) => {
    saveTabs(screen, val, sub);
    onPick(val, sub);
  });
  if (cat === "anime") {
    row(ANIME_SUBS, "sub", sub, (val) => {
      saveTabs(screen, cat, val);
      onPick(cat, val);
    });
  }
  return wrap;
}

function tmdbItems(movie, tv) {
  return [
    ...(movie || []).map((it) => normTmdb(it, "movie")),
    ...(tv || []).map((it) => normTmdb(it, "tv")),
  ].filter((it) => it.poster_path);
}

// GET /watch -> Continue Watching card items.
function continueItems(watch) {
  return ((watch && watch.items) || []).map((it) => ({
    id: it.title_id,
    title: it.title,
    type: it.type,
    anime: !!it.anime,
    poster: it.poster,
    position_ms: it.position_ms,
    duration_ms: it.duration_ms,
    completed: it.completed,
    season: it.season,
    episode: it.episode,
    // An anime's real season/episode (its season layout), for labels.
    display_season: it.display_season,
    display_episode: it.display_episode,
  }));
}

// Home's last two rows (GET /tmdb/recommendations, v0.4.3): TMDB's
// recommendations for what was watched here. "Because You Watched" is the
// very last row. Items are TMDB list results, so normTmdb types them and
// tags anime; opts.recs marks them for the Anime tab.
// Both come per tab (recs.for_you[tabKey], recs.because[tabKey]), made from
// what was watched in that tab; opts.recsTab says which, and renderHomeRows
// draws only the open tab's.
function recommendationRows(recs) {
  const items = (list) => (list || [])
    .filter((it) => it.media_type === "movie" || it.media_type === "tv")
    .map((it) => normTmdb(it, it.media_type))
    .filter((it) => it.poster_path);
  const out = Object.entries(recs.for_you || {}).map(([cat, list]) =>
    ["Recommended for You", items(list), { recs: true, recsTab: cat }]);
  for (const [cat, b] of Object.entries(recs.because || {})) {
    if (!b || !b.seed) continue;
    const name = b.seed.title ? "Because You Watched " + b.seed.title : "Because You Watched";
    out.push([name, items(b.items), { recs: true, recsTab: cat }]);
  }
  return out;
}

// The recs.for_you / recs.because key for a tab: "movie", "tv", "all", "anime", or
// "anime:tv" / "anime:movie" under Anime's Shows / Movies.
function recsTabKey(category, sub) {
  if (category === "anime") return sub && sub !== "all" ? "anime:" + sub : "anime";
  return category || "all";
}

function buildHomeRows(watch, popular, trending, latest, recs) {
  const rows = [];
  if (watch.status === "fulfilled") {
    rows.push(["Continue Watching", continueItems(watch.value), { withProgress: true }]);
  }
  if (popular.status === "fulfilled") {
    rows.push(["Popular", tmdbItems(popular.value.movie, popular.value.tv)]);
  }
  if (trending.status === "fulfilled") {
    rows.push(["Trending This Week", (trending.value.results || []).map((it) => normTmdb(it, it.media_type)).filter((it) => it.poster_path)]);
  }
  if (latest.status === "fulfilled") {
    rows.push(["Latest Releases", tmdbItems(latest.value.movie, latest.value.tv)]);
  }
  if (recs.status === "fulfilled" && recs.value) {
    rows.push(...recommendationRows(recs.value));
  }
  return rows;
}

// The Anime tab's rows (GET /tmdb/anime), fetched the first time the tab
// is opened and kept like the other Home data (the backend caches them for
// a day, "Airing" for 6 h). Discover only returns anime, so every item is.
let animeRowsP = null;
let animeRowsCache = null;
function loadAnimeRows() {
  if (!animeRowsP) {
    animeRowsP = api("/tmdb/anime").catch((e) => { animeRowsP = null; throw e; });
  }
  return animeRowsP;
}

function animeHomeRows(rows, anime) {
  const asAnime = (list, type) => (list || []).map((it) => ({ ...normTmdb(it, type), anime: true }))
    .filter((it) => it.poster_path);
  const both = (pair) => [...asAnime(pair && pair.tv, "tv"), ...asAnime(pair && pair.movie, "movie")];
  const out = [];
  // Continue Watching and the recommendation rows come from the home rows;
  // renderHomeRows keeps only their anime. The recommendations stay last,
  // as on All.
  const cw = rows.find(([title]) => title === "Continue Watching");
  if (cw) out.push(cw);
  out.push(["Airing This Week", asAnime(anime.airing, "tv")]);
  out.push(["Popular Anime", both(anime.popular)]);
  out.push(["New Anime", both(anime.new)]);
  out.push(["Top Rated Anime", both(anime.top)]);
  out.push(...rows.filter(([, , opts]) => opts && opts.recs));
  return out;
}

// The rows Home was drawn from. Picking a tab draws them again, so a refreshed
// Continue Watching goes in here too.
let homeRows = null;
function keepContinueItems(items) {
  if (!homeRows) return;
  const cw = homeRows.find(([title]) => title === "Continue Watching");
  if (cw) cw[1] = items;
  else homeRows.unshift(["Continue Watching", items, { withProgress: true }]);
}

// The first Home of the day is drawn from saved TMDB answers, and the backend
// fetches the new ones behind it (GET /watch says how many). When they're here
// and one differs, Continue Watching is refreshed, once: last night's episode.
// The other rows are new the next time Home is drawn: a trending list that
// changes while you look at it helps nobody.
let savedAnswersGen = 0;
async function followSavedAnswers(watch) {
  const gen = ++savedAnswersGen;
  if (!watch.refreshing) return;
  for (let i = 0; i < 120; i++) {
    await new Promise((r) => setTimeout(r, 1000));
    if (gen !== savedAnswersGen) return; // asked again since: that one follows
    if (ctxMenuEl) continue; // not under an open menu
    let st;
    try { st = await api("/watch/refreshed"); } catch (_) { continue; }
    if (gen !== savedAnswersGen) return;
    if (!st.done) continue;
    if (st.changed) {
      if (history.state && history.state.view === "home") refreshContinueWatching(true, false);
      else continueStale = true; // when Home is shown again
    }
    return;
  }
}

function renderHomeRows(rows, category, allRejected, sub) {
  homeRows = rows;
  sub = sub || "all";
  app.innerHTML = "";
  showHero();
  heroEl.classList.remove("full");
  document.body.classList.remove("full-hero");
  app.appendChild(catTabsEl("home", category, sub, (cat, s) => {
    history.replaceState({ view: "home", params: { category: cat, sub: s }, scroll: 0 }, "", "");
    renderHomeRows(rows, cat, allRejected, s);
  }));

  let shown = rows;
  if (category === "anime") {
    // Not fetched yet: draw the tabs, then the rows once they come (if the
    // tab is still Anime and Home still showing).
    if (!animeRowsCache) {
      const wait = el("p", "muted anime-loading", "Loading anime\u2026");
      app.appendChild(wait);
      loadAnimeRows().then((a) => {
        animeRowsCache = a;
        const st = history.state;
        if (wait.isConnected && st && st.view === "home" && st.params && st.params.category === "anime") {
          renderHomeRows(rows, "anime", allRejected, st.params.sub || "all");
        }
      }, () => {
        if (wait.isConnected) wait.textContent = "Couldn't load anime.";
      });
      return;
    }
    shown = animeHomeRows(rows, animeRowsCache);
  }

  let rendered = 0;
  const recsKey = recsTabKey(category, sub);
  for (const [title, items, opts] of shown) {
    if (opts && opts.recsTab && opts.recsTab !== recsKey) continue;
    const row = makeRow(title, filterByCat(items, category, sub), opts);
    if (row) { app.appendChild(row); rendered++; }
  }
  if (!rendered) {
    const box = el("div", "boot");
    if (allRejected) {
      box.appendChild(el("p", "muted", "Backend unreachable."));
      const btn = el("button", "btn", "Retry");
      btn.addEventListener("click", () => renderHome(category, sub));
      box.appendChild(btn);
    } else {
      box.appendChild(el("p", "muted", "Nothing to show here yet."));
    }
    app.appendChild(box);
  }
  // Restore the exact home state (scroll + focused card) if this history entry
  // carries one - this is what makes "back" return to exactly where you were.
  // The page can still grow as lazy posters land, so an early scrollTo gets
  // clamped; keep retrying (over a short window) until we actually reach the
  // target, then stop so we never fight a user who has started scrolling.
  const st = history.state;
  if (st && (st.scroll || st.focus)) {
    const target = st.scroll || 0;
    const fid = st.focus || null;
    let tries = 0;
    const restore = () => {
      window.scrollTo(0, target);
      if (fid) { const fe = document.querySelector('.card[data-id="' + fid + '"]'); if (fe) fe.focus(); }
      if (Math.abs(window.scrollY - target) > 4 && ++tries < 150) setTimeout(restore, 16);
    };
    setTimeout(restore, 16);
  }
}

async function renderHome(category, sub) {
  const gen = viewGen;
  stopPlayPoll();
  if (!category) {
    const saved = savedTabs("home");
    category = saved.cat;
    sub = saved.sub;
    // Record it, so leaving and coming back (and the CW refresh) agree.
    if (history.state && history.state.view === "home") {
      history.replaceState({ ...history.state, params: { ...(history.state.params || {}), category, sub } }, "", "");
    }
  }
  sub = sub || "all";
  app.innerHTML = "";
  // The status checks run alongside the rows but don't hold them up:
  // the dots and the missing-key note fill in when they answer.
  const statusP = getServiceStatus();
  // Home is drawn afresh: the Anime rows are asked again too (the backend's
  // cache answers), so a long-running app's "Airing This Week" moves on.
  animeRowsP = null;
  animeRowsCache = null;
  const animeP = category === "anime"
    ? loadAnimeRows().then((a) => { animeRowsCache = a; }, () => {})
    : Promise.resolve();
  const [watch, popular, trending, latest, recs] = await Promise.allSettled([
    api("/watch"),
    api("/tmdb/popular"),
    api("/tmdb/home"),
    api("/tmdb/latest"),
    api("/tmdb/recommendations"),
  ]);
  await animeP;
  if (gen !== viewGen) return; // left before it loaded; Back draws it again
  const rows = buildHomeRows(watch, popular, trending, latest, recs);
  const allRejected = [watch, popular, trending, latest, recs].every((r) => r.status === "rejected");
  renderHomeRows(rows, category, allRejected, sub);
  if (watch.status === "fulfilled") followSavedAnswers(watch.value);
  const drawn = app.firstChild;
  let status;
  try { status = await statusP; } catch (_) { return; }
  // Surface a missing key right where that service's rows would be, unless
  // the user has already left Home.
  if (!status.tmdb && app.firstChild === drawn && history.state && history.state.view === "home") {
    const note = el("div", "svc-note");
    note.appendChild(el("span", null, "Set your TMDB key to see trending, popular, and latest."));
    const btn = el("button", "btn", "Open Settings");
    btn.addEventListener("click", () => openSettingsFor("tmdb-panel"));
    note.appendChild(btn);
    app.appendChild(note);
  }
  renderServiceStatus();
}
