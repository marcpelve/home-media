// watched.js - Watched state, and the bars and checks on cards.

// ---- watched state + marking ----
// Shared by the detail page's buttons and the context menus. A show's
// watched state is a map {season: Set(episode)} of completed episodes.

// The number of a season's first episode: 1, except for the few shows TMDB
// numbers straight through (Naruto: S1E1-52, S2E53-104, ...). The same rule
// as the backend's seasons.season_starts (backend/app/seasons.py says why and
// what it allows for): change both.
const COUNT_LAG = 2;
function seasonStart(d, season) {
  const seasons = (d.seasons || []).filter((s) => s.season_number > 0);
  const before = (n) => seasons.reduce((sum, s) =>
    sum + (s.season_number < n ? s.episode_count || 0 : 0), 0);
  const last = d.last_episode_to_air || {};
  const lastSeason = seasons.find((s) => s.season_number === last.season_number);
  const count = (lastSeason && lastSeason.episode_count) || 0;
  if (!count || !(season > 0)) return 1;
  const earlier = before(last.season_number);
  const runsOn = earlier > 0 && last.episode_number > count + COUNT_LAG
    && last.episode_number > earlier && last.episode_number <= earlier + count + COUNT_LAG;
  return runsOn ? before(season) + 1 : 1;
}

// TMDB's number for a season's episode (the backend's seasons.real_number):
// only a number below the season's first changes. Before v0.5.0 the app
// counted every season from 1, so a saved Naruto S3E1 is S3E105.
function realEpisode(d, season, ep) {
  const first = seasonStart(d, season);
  return ep >= first ? ep : first + ep - 1;
}

// How many episodes of `season` have aired, from TMDB tv details: all of a
// season before last_episode_to_air's season, up to that episode in its
// season, none after. episode_count alone includes announced episodes.
function airedCount(d, season) {
  const s = (d.seasons || []).find((x) => x.season_number === season);
  const count = (s && s.episode_count) || 0;
  const last = d.last_episode_to_air;
  if (!last || last.season_number == null || last.episode_number == null) return count;
  if (season < last.season_number) return count;
  if (season === last.season_number) {
    const aired = last.episode_number - seasonStart(d, season) + 1;
    return count ? Math.min(count, aired) : aired;
  }
  return 0;
}

// The numbers of the season's aired episodes.
function airedEpisodes(d, season) {
  const first = seasonStart(d, season);
  return Array.from({ length: airedCount(d, season) }, (_, i) => first + i);
}

function airedSeasons(d) {
  return (d.seasons || [])
    .map((s) => s.season_number)
    .filter((n) => n > 0 && airedCount(d, n) > 0);
}

async function fetchWatchedMap(id) {
  const raw = await api(`/watch/progress/${id}/watched`).catch(() => ({}));
  const wm = {};
  for (const [s, eps] of Object.entries(raw || {})) wm[Number(s)] = new Set(eps);
  return wm;
}

function isEpWatched(wm, season, ep) { return !!(wm[season] && wm[season].has(ep)); }

function seasonAllWatched(d, wm, season) {
  const aired = airedEpisodes(d, season);
  return aired.length > 0 && aired.every((e) => isEpWatched(wm, season, e));
}

function showAllWatched(d, wm) {
  const seasons = airedSeasons(d);
  return seasons.length > 0 && seasons.every((s) => seasonAllWatched(d, wm, s));
}

function postWatch(path, body) {
  return api(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

// Something's watched state changed: the stashed Home page's Continue
// Watching row is now stale (refreshed when Home is shown again).
let continueStale = false;

// ---- watch status on every card ----
// Any poster card (Home rows, search, browse) shows how far you got: a movie
// its position, a show its watched / aired episodes, with a checkmark when
// done. Cards are decorated after they're drawn, one POST /watch/status per
// batch, so rows never wait for it. Answers are kept until something changes
// progress (progressChanged), then every card is asked again.
const watchStatus = new Map(); // "type:id" -> status, or null for nothing
let watchStatusGen = 0;
let decorateTimer = null;

function statusKey(item) {
  return item.type + ":" + item.id;
}

function progressChanged() {
  continueStale = true;
  watchStatus.clear();
  watchStatusGen++;
  scheduleDecorate();
}

function scheduleDecorate() {
  if (decorateTimer) return;
  decorateTimer = setTimeout(() => { decorateTimer = null; decorateCards(); }, 30);
}

// The title a card shows: Home/search cards carry _item, Library cards
// _statusItem.
function cardStatusItem(c) {
  return c._item || c._statusItem || null;
}

async function decorateCards() {
  const gen = watchStatusGen;
  const cards = [...app.querySelectorAll(".card")].filter((c) => {
    const it = cardStatusItem(c);
    return it && it.id != null && (it.type === "movie" || it.type === "tv") && c._statusGen !== gen;
  });
  if (!cards.length) return;
  for (const c of cards) c._statusGen = gen; // claimed: a second pass skips them
  const missing = [...new Set(cards.map((c) => statusKey(cardStatusItem(c))))].filter((k) => !watchStatus.has(k));
  for (let i = 0; i < missing.length; i += 200) {
    const titles = missing.slice(i, i + 200).map((k) => {
      const [type, id] = k.split(":");
      return { id: Number(id), type };
    });
    let res;
    try {
      res = await api("/watch/status", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ titles }),
      });
    } catch (e) {
      console.warn("[status] watch status failed:", e);
      for (const c of cards) c._statusGen = undefined; // retried on the next render
      return;
    }
    if (gen !== watchStatusGen) return; // progress changed meanwhile: asked again
    for (const [k, v] of Object.entries(res.status || {})) watchStatus.set(k, v);
  }
  for (const c of cards) applyStatus(c, watchStatus.get(statusKey(cardStatusItem(c))));
}

function applyStatus(card, st) {
  const wrap = card.querySelector(".poster-wrap");
  if (!wrap) return;
  for (const old of wrap.querySelectorAll(".card-progress, .card-check")) old.remove();
  wrap.removeAttribute("title");
  if (!st) return;
  const bar = el("div", "card-progress");
  const fill = el("i");
  fill.style.width = (Math.min(1, st.done ? 1 : st.frac) * 100) + "%";
  bar.appendChild(fill);
  wrap.appendChild(bar);
  if (st.done) wrap.appendChild(el("span", "card-check", "\u2713"));
  if (st.aired) wrap.title = `${st.watched} of ${st.aired} episodes watched`;
}

async function setEpisodesWatched(d, wm, season, episodes, watched) {
  if (!episodes.length) return;
  await postWatch(watched ? "/watch/complete" : "/watch/uncomplete",
    { title_id: d.id, type: "tv", season, episodes });
  const set = wm[season] || (wm[season] = new Set());
  for (const e of episodes) { if (watched) set.add(e); else set.delete(e); }
  progressChanged();
}

// Marking a season marks only its aired episodes not already marked (so
// earlier watch dates are kept); unmarking clears every episode it has.
async function setSeasonWatched(d, wm, season, watched) {
  if (watched) {
    const eps = airedEpisodes(d, season).filter((e) => !isEpWatched(wm, season, e));
    await setEpisodesWatched(d, wm, season, eps, true);
  } else {
    await postWatch("/watch/uncomplete", { title_id: d.id, type: "tv", season, whole_season: true });
    delete wm[season];
    progressChanged();
  }
}

function watchedCount(wm) {
  return Object.values(wm).reduce((n, eps) => n + eps.size, 0);
}

// Unmarking can't be undone: it clears the dates and positions here, and the
// next sync clears them on the other PC. So a season or show asks first. One
// episode doesn't: marking it again puts back nearly everything.
function confirmUnmark(what, count) {
  if (count < 2) return true;
  return confirm(`Unmark ${what}? This clears the watch dates and positions of ${count} watched `
    + "episodes, also on your other PC. It can't be undone.");
}

async function setShowWatched(d, wm, watched) {
  if (watched) {
    for (const s of airedSeasons(d)) await setSeasonWatched(d, wm, s, true);
  } else {
    await postWatch("/watch/uncomplete", { title_id: d.id, type: "tv", whole_show: true });
    for (const k of Object.keys(wm)) delete wm[k];
    progressChanged();
  }
}

async function movieWatched(id) {
  const p = await api(`/watch/progress/${id}?type=movie`).catch(() => null);
  return !!(p && p.completed);
}

async function setMovieWatched(id, watched) {
  await postWatch(watched ? "/watch/complete" : "/watch/uncomplete", { title_id: id, type: "movie" });
  progressChanged();
}

// TV/movie details for a card, through the same cache openDetail uses.
async function titleDetails(id, type) {
  const key = detailKey(id, type);
  let d = cacheGet(key);
  if (!d) {
    d = await api(`/tmdb/title/${id}?type=${type}`);
    cacheSet(key, d);
  }
  return d;
}

// Run a mark/unmark from a button: "Saving..." while it runs, then the
// caller's relabel. Errors are shown, not swallowed.
async function runMarkButton(btn, fn, relabel) {
  btn.disabled = true;
  btn.textContent = "Saving…";
  try {
    await fn();
  } catch (e) {
    alert("Couldn't save: " + e.message);
  }
  btn.disabled = false;
  relabel();
}
