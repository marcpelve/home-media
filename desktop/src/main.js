// home-media frontend - vanilla JS, no bundler.
// Talks to the local backend on 127.0.0.1:8790.

const API = "http://127.0.0.1:8790";
const app = document.getElementById("app");
const searchInput = document.getElementById("search");

let playPollTimer = null;
let nowPlaying = null; // /play/progress body of the current playback: { title_id, type, season, episode }
let homeStash = null; // detached live home DOM while we're away from home

async function api(path, opts) {
  const res = await fetch(API + path, opts);
  if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
  return res.json();
}

console.log("[DEBUG] __TAURI__:", typeof window.__TAURI__);
console.log("[DEBUG] __TAURI_INTERNALS__:", typeof window.__TAURI_INTERNALS__);
console.log("[DEBUG] __TAURI_INTERNALS__.invoke:", typeof window.__TAURI_INTERNALS__?.invoke);
console.log("[DEBUG] __TAURI_INTERNALS__ keys:", window.__TAURI_INTERNALS__ ? Object.keys(window.__TAURI_INTERNALS__) : "n/a");

function el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text != null) n.textContent = text;
  return n;
}

function tauriInvoke(cmd, args) {
  const t = window.__TAURI_INTERNALS__ || window.__TAURI__?.core;
  if (!t) return null;
  return t.invoke(cmd, args);
}

function openExternal(url) {
  const p = tauriInvoke("open_url", { url });
  if (p) {
    p.then(() => console.log("[openExternal] success:", url))
     .catch(err => console.error("[openExternal] FAILED:", err));
  } else {
    window.open(url, "_blank");
  }
}

// Persistent hero on document.body (outside #app so the MutationObserver
// never fires on its mutations). Shown on focus/hover, hidden on view change.
let heroEl = null;
let heroBackdrop = null;
let heroInfo = null;
let backdropHideTimer = null;
const titleCache = {};

function initHero() {
  if (heroEl) return;
  heroEl = document.createElement("div");
  heroEl.className = "hero";
  heroBackdrop = document.createElement("div");
  heroBackdrop.className = "backdrop";
  const img = document.createElement("img");
  img.src = "data:image/gif;base64,R0lGODlhAQABAAAAACwAAAAAAQABAA==";
  img.onerror = function () {
    const cur = this.src;
    if (cur.includes("w1920")) this.src = cur.replace("w1920", "w1280");
  };
  heroBackdrop.appendChild(img);
  heroInfo = document.createElement("div");
  heroInfo.className = "hero-info";
  const h1 = document.createElement("h1");
  h1.className = "hero-title";
  const p = document.createElement("p");
  p.className = "hero-synopsis";
  heroInfo.appendChild(h1);
  heroInfo.appendChild(p);
  heroEl.appendChild(heroBackdrop);
  heroEl.appendChild(heroInfo);
  document.body.appendChild(heroEl);
}

function showBackdrop(item) {
  if (!item || !item.id) return;
  if (backdropHideTimer) { clearTimeout(backdropHideTimer); backdropHideTimer = null; }
  const mt = item._type || item.type;
  const t = (mt === "movie" || mt === "tv") ? "?type=" + mt : "";
  heroBackdrop.querySelector("img").src = API + "/tmdb/backdrop/" + item.id + t + "&size=w1920";
  heroBackdrop.classList.add("show");
  const key = item.id + "-" + (mt || "");
  if (titleCache[key]) {
    heroInfo.querySelector(".hero-title").textContent = titleCache[key].title;
    heroInfo.querySelector(".hero-synopsis").textContent = titleCache[key].overview;
  } else {
    api("/tmdb/title/" + item.id + (t ? t : ""))
      .then((d) => {
        const info = { title: d.title || d.name || "", overview: d.overview || "" };
        titleCache[key] = info;
        if (heroBackdrop.classList.contains("show")) {
          heroInfo.querySelector(".hero-title").textContent = info.title;
          heroInfo.querySelector(".hero-synopsis").textContent = info.overview;
        }
      })
      .catch(() => {});
  }
}

function hideBackdrop() {
  if (backdropHideTimer) clearTimeout(backdropHideTimer);
  heroEl.classList.remove("full");
  backdropHideTimer = setTimeout(() => {
    heroBackdrop.classList.remove("show");
    backdropHideTimer = null;
  }, 250);
}

function hideHero() {
  if (backdropHideTimer) { clearTimeout(backdropHideTimer); backdropHideTimer = null; }
  heroBackdrop.classList.remove("show");
  heroEl.classList.remove("full");
  heroEl.style.display = "none";
  document.body.classList.add("no-hero");
  document.body.classList.remove("full-hero");
}

function showHero() {
  heroEl.style.display = "block";
  document.body.classList.remove("no-hero");
}

initHero();

function esc(s) {
  return String(s == null ? "" : s).replace(/[&<>"']/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
  ));
}

function posterSrc(item) {
  if (item.poster) return API + item.poster; // local poster (continue watching)
  if (item.poster_path) {
    // type (movie/tv) disambiguates TMDB's shared numeric ids; without it the
    // proxy can resolve a poster-less movie for a tv id (and vice versa).
    const t = item.type ? "?type=" + item.type : "";
    return API + "/tmdb/poster/" + item.id + t; // proxy, disk-cached (offline)
  }
  return "";
}

// Lazy poster loading: a full home page has ~90 cards, and setting every
// img.src at once fires ~90 concurrent downloads (heavy on the CDN and slow).
// Native loading="lazy" only defers images below the vertical fold, not cards
// off to the side in a horizontally-scrolled row. An IntersectionObserver with
// a rootMargin loads a poster only when its card is (near) visible in the
// viewport, in both axes. The observer is created once and reused.
const POSTER_PLACEHOLDER = "data:image/gif;base64,R0lGODlhAQABAAAAACH5BAEKAAEALAAAAAABAAEAAAICTAEAOw==";
let posterObserver = null;
function observePoster(img) {
  if (!posterObserver) {
    posterObserver = new IntersectionObserver(
      (entries) => {
        for (const e of entries) {
          if (e.isIntersecting) {
            const el = e.target;
            el.src = el.dataset.posterSrc;
            posterObserver.unobserve(el);
          }
        }
      },
      { rootMargin: "200px 0px 200px 0px" }
    );
  }
  posterObserver.observe(img);
}

function stopPlayPoll() {
  if (playPollTimer) { clearInterval(playPollTimer); playPollTimer = null; }
}

// ---- background source prefetch + source cache ----
// Fire the source scrape as soon as the user settles on a detail card
// (debounced), so Play can show a populated list - or a near-instant one if
// it's still in flight. One prefetch runs at a time; leaving the card or
// opening another aborts its request (the backend still finishes the scrape
// and caches it). Results live in a small in-memory cache for 30 minutes
// (never persisted: sources go stale quickly).
//
// Strictly per title: the key is type + id + season + episode (TMDB reuses
// ids across movies and shows), every result is stored under the key the
// backend echoes, and nothing fills a list without that key matching the
// one the list was opened for.
const SOURCE_TTL_MS = 30 * 60 * 1000;
const sourceInFlight = new Map(); // key -> { promise, controller }
const sourceCache = new Map();    // key -> { payload, expiresAt }
let sourcePrefetchTimer = null;

// What a source lookup asks for: a show always names an episode (S1E1 when
// nothing is selected, as Play always did), a movie never does.
function sourceTarget(d, season, episode) {
  return d._type === "tv"
    ? { season: season || 1, episode: episode || 1 }
    : { season: null, episode: null };
}

function srcKey(d, season, episode) {
  const t = sourceTarget(d, season, episode);
  return ["src", d._type, d.id, t.season ?? "-", t.episode ?? "-"].join(":");
}

// The cache key of a /sources response, from the key it echoes.
function srcKeyOfPayload(payload) {
  const k = payload && payload.key;
  if (!k) return null;
  return ["src", k.type, k.tmdb_id, k.season ?? "-", k.episode ?? "-"].join(":");
}

function cachedSources(key) {
  const hit = sourceCache.get(key);
  if (!hit) return null;
  if (Date.now() >= hit.expiresAt) { sourceCache.delete(key); return null; }
  return hit.payload;
}

// Store a response under the key it says it is for (a late answer for an
// episode the user has left is still worth keeping). Empty results aren't
// kept, so reopening retries.
function rememberSources(payload) {
  const key = srcKeyOfPayload(payload);
  if (!key || !payload.sources || !payload.sources.length) return;
  sourceCache.delete(key);
  if (sourceCache.size >= 24) sourceCache.delete(sourceCache.keys().next().value);
  sourceCache.set(key, { payload, expiresAt: Date.now() + SOURCE_TTL_MS });
}

function fetchSources(d, season, episode, opts = {}) {
  const t = sourceTarget(d, season, episode);
  const body = d._type === "tv"
    ? { season: t.season, episode: t.episode, media_type: d._type }
    : { media_type: d._type };
  if (opts.refresh) body.refresh = true;
  return api("/sources/" + d.id, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal: opts.signal,
  }).then((payload) => { rememberSources(payload); return payload; });
}

function prefetchSources(d, season, episode) {
  const key = srcKey(d, season, episode);
  if (cachedSources(key) || sourceInFlight.has(key)) return;
  const controller = new AbortController();
  const p = fetchSources(d, season, episode, { signal: controller.signal });
  sourceInFlight.set(key, { promise: p, controller });
  p.catch(() => {}).finally(() => {
    if (sourceInFlight.get(key) && sourceInFlight.get(key).promise === p) sourceInFlight.delete(key);
  });
}

// Sources for one title/episode: the cache, else a prefetch in flight, else
// a fresh request (refresh skips the first two). The answer must echo the
// key asked for; anything else is dropped and asked for once more, so one
// title's sources can never be shown for another.
async function getSources(d, season, episode, opts = {}) {
  const key = srcKey(d, season, episode);
  if (!opts.refresh) {
    const hit = cachedSources(key);
    if (hit) return hit;
    const inflight = sourceInFlight.get(key);
    if (inflight) {
      try {
        const payload = await inflight.promise;
        if (srcKeyOfPayload(payload) === key) return payload;
        if (!payload || !payload.sources || !payload.sources.length) return { sources: [], count: 0 };
      } catch (e) {
        // Aborted prefetch (the user moved on and back): ask again below;
        // the backend joins the scrape that is still running.
        if (e.name !== "AbortError") throw e;
      }
    }
  }
  for (let attempt = 0; attempt < 2; attempt++) {
    const payload = await fetchSources(d, season, episode, { refresh: opts.refresh && attempt === 0 });
    if (srcKeyOfPayload(payload) === key) return payload;
    // Nothing found can't show the wrong title's sources.
    if (!payload || !payload.sources || !payload.sources.length) return { sources: [], count: 0 };
    console.warn("[sources] dropped a response for", srcKeyOfPayload(payload), "wanted", key);
  }
  throw new Error("the answer was for a different title");
}

// Abort any in-flight prefetch whose key is not keepKey (single-flight).
function abortStalePrefetch(keepKey) {
  for (const [key, entry] of sourceInFlight) {
    if (key !== keepKey) { entry.controller.abort(); sourceInFlight.delete(key); }
  }
}

// Debounced prefetch for the card's current selection. Called on open and on
// any season/episode change.
function schedulePrefetch(d, seasonSel, episodeSel) {
  const season = seasonSel ? Number(seasonSel.value) : null;
  const episode = episodeSel ? Number(episodeSel.value) : null;
  abortStalePrefetch(srcKey(d, season, episode));
  if (sourcePrefetchTimer) clearTimeout(sourcePrefetchTimer);
  sourcePrefetchTimer = setTimeout(() => prefetchSources(d, season, episode), 400);
}

// ---- navigation / history (lightweight SPA back-stack) ----
// Back returns to the previous screen (and where you were in it), not always
// home. The stack is the browser's native pushState/popstate (cheap, and it
// wires the browser/remote back button for free). A small bounded in-memory
// data cache makes back instant - no re-fetch, no rebuild from scratch - so
// it stays light on low-end hardware.
const dataCache = new Map();
function cacheGet(key) { return dataCache.get(key); }
function cacheSet(key, val) {
  if (dataCache.size >= 40) dataCache.delete(dataCache.keys().next().value);
  dataCache.set(key, val);
}

function renderView(view, params) {
  if (sourcePrefetchTimer) { clearTimeout(sourcePrefetchTimer); sourcePrefetchTimer = null; }
  if (view !== "detail") abortStalePrefetch(null);
  if (view === "search") return renderSearch(params.query, params.category || "all");
  if (view === "detail") {
    if ((params.autoplay || params.pick) && history.state && history.state.view === "detail") {
      // One-shot: going back to this entry must not start playback (or
      // open the source list) again.
      history.replaceState({ ...history.state, params: { ...params, autoplay: false, pick: false } }, "", "");
    }
    return openDetail(params.id, params.type, params.season, params.episode, params.autoplay, params.pick);
  }
  if (view === "settings") return renderSettings(params);
  if (view === "library") return renderLibrary();
  if (view === "librarytitle") return openLibraryTitle(params.id, params.type);
  if (view === "downloads") return renderDownloads();
  if (view === "nowplaying") {
    // Fall back to the id/type from the navigation so progress still saves
    // (with the right title) even if the detail cache has no entry.
    const d = cacheGet(detailKey(params.id, params.type)) || { id: params.id, _type: params.type };
    renderNowPlaying(d, params.source, params.season, params.episode);
    return;
  }
  return renderHome(params && params.category);
}

function navPush(view, params) {
  if (view === "home") { renderHome(params && params.category); updateBackButton(); return; }
  // Leaving home: stash the live home DOM so "back" restores it exactly -
  // scroll, active tab, and focused card all preserved, no re-fetch.
  if (history.state && history.state.view === "home") {
    // Capture scroll + focus BEFORE detaching the DOM - detaching collapses the
    // page to height 0, which would reset scrollY to 0 and blur the focus.
    const fe = currentFocus() || document.activeElement;
    const savedScroll = window.scrollY;
    const savedFocus = (fe && fe.dataset && fe.dataset.id) ? fe.dataset.id : null;
    homeStash = document.createElement("div");
    while (app.firstChild) homeStash.appendChild(app.firstChild);
    history.replaceState({
      view: "home",
      params: { category: (history.state.params && history.state.params.category) || "all" },
      scroll: savedScroll,
      focus: savedFocus,
    }, "", "");
  }
  history.pushState({ view, params, scroll: window.scrollY }, "", "");
  renderView(view, params);
  updateBackButton();
}

function navBack() {
  if (history.state && history.state.view && history.state.view !== "home") history.back();
  else navHome();
}

function navHome() {
  if (!history.state || history.state.view !== "home") {
    history.pushState({ view: "home", params: {}, scroll: 0 }, "", "");
    renderHome();
  } else {
    window.scrollTo(0, 0);
  }
  updateBackButton();
}

window.addEventListener("popstate", (e) => {
  const s = e.state;
  if (!s || s.view === "home") {
    showHero();
    heroEl.classList.remove("full");
    document.body.classList.remove("full-hero");
    if (homeStash && homeStash.childNodes.length) {
      // Restore the exact home DOM (no re-fetch): scroll, tab, and focus are
      // preserved because the same nodes come back.
      app.innerHTML = "";
      while (homeStash.firstChild) app.appendChild(homeStash.firstChild);
      homeStash = null;
      if (continueStale) refreshContinueWatching();
      setTimeout(() => {
        window.scrollTo(0, (s && s.scroll) || 0);
        if (s && s.focus) {
          const fe = document.querySelector('.card[data-id="' + s.focus + '"]');
          if (fe) {
            for (let r = 0; r < focusRows.length; r++) {
              const c = focusRows[r].indexOf(fe);
              if (c !== -1) { focusRow = r; focusCol = c; fe.classList.add("focused"); break; }
            }
          }
        }
      }, 0);
    } else {
      renderHome(s && s.params && s.params.category);
    }
  } else {
    renderView(s.view, s.params);
    setTimeout(() => window.scrollTo(0, (s && s.scroll) || 0), 0);
  }
  updateBackButton();
});

function updateBackButton() {
  const b = document.getElementById("back");
  if (b) b.classList.toggle("hidden", !(history.state && history.state.view && history.state.view !== "home"));
}

document.getElementById("back").addEventListener("click", navBack);
document.getElementById("home").addEventListener("click", navHome);
document.getElementById("library").addEventListener("click", () => navPush("library", {}));
document.getElementById("downloads").addEventListener("click", () => navPush("downloads", {}));
document.getElementById("settings").addEventListener("click", () => navPush("settings", {}));
document.getElementById("power").addEventListener("click", exitAndSync);

// ---- service status (TMDB / Torbox / Trakt) --------------------------------
// A lightweight top-bar indicator: a dot per service that needs attention
// (no key / not signed in). Hovering a dot shows a box explaining how to fix
// it; "Open Settings" jumps to and highlights the relevant panel. Nothing
// renders when every service is healthy. Driven by the three /status endpoints
// (they read the in-app settings table, so no external calls — stays light).
let svcStatus = null; // { tmdb: bool, torbox: bool, trakt: bool, drive: bool }
// Trakt is optional (a one-time history import), so its reminder can be
// dismissed; the choice is stored in the backend settings table.
let traktDotDismissed = false;
// The shell's check_for_update result: { version, notes } or null.
let updateAvailable = null;
// A PC left on for days still learns about a release (one HTTPS request).
const UPDATE_RECHECK_MS = 12 * 60 * 60 * 1000;
let updateRecheckTimer = null;

const SVC_MESSAGES = {
  tmdb: { name: "TMDB", msg: "Not configured. Add your token to enable metadata (trending, posters, titles)." },
  torbox: { name: "Torbox", msg: "Not connected. Add your key to enable debrid downloads." },
  trakt: { name: "Trakt", msg: "Not signed in. Optional: sign in to import your past watch history.", dismissable: true },
  drive: { name: "Google Drive", msg: "Sign-in expired. Reconnect Drive to resume syncing watch progress between PCs.", panel: "sync-panel" },
};

async function getServiceStatus() {
  const [tmdb, torbox, trakt, drive, settings] = await Promise.allSettled([
    api("/tmdb/status"),
    api("/sources/status"),
    api("/trakt/status"),
    api("/drive/status"),
    api("/settings"),
  ]);
  traktDotDismissed = settings.status === "fulfilled" && !!settings.value.trakt_dot_dismissed;
  svcStatus = {
    tmdb: tmdb.status === "fulfilled" && tmdb.value.configured,
    torbox: torbox.status === "fulfilled" && torbox.value.configured,
    // A dismissed reminder counts as healthy (no dot).
    trakt: (trakt.status === "fulfilled" && trakt.value.authenticated) || traktDotDismissed,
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
  for (const key of ["tmdb", "torbox", "trakt", "drive"]) {
    if (svcStatus[key]) continue; // healthy -> no dot
    const m = SVC_MESSAGES[key];
    const dot = el("span", "svc-dot");
    dot.title = m.name + " needs attention";
    const tip = el("span", "svc-tip");
    tip.innerHTML =
      "<strong>" + m.name + "</strong>" +
      '<span class="svc-msg">' + m.msg + "</span>" +
      '<button class="svc-fix" data-panel="' + (m.panel || key + "-panel") + '">Open Settings</button>' +
      (m.dismissable ? '<button class="svc-dismiss" data-svc="' + key + '">Don\'t use ' + m.name + '</button>' : "");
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

// One-time delegated handler: "Open Settings" / "Don't use ..." from any status dot.
document.getElementById("svc-status").addEventListener("click", (e) => {
  const b = e.target.closest(".svc-fix");
  if (b) { openSettingsFor(b.dataset.panel); return; }
  const d = e.target.closest(".svc-dismiss");
  if (d && d.dataset.svc === "trakt") setTraktDotDismissed(true);
});

// Persist the Trakt reminder choice, then redraw the dots (and the Trakt
// panel, if Settings is open).
async function setTraktDotDismissed(dismissed) {
  try {
    await api("/settings", { method: "PUT", headers: { "Content-Type": "application/json" },
                             body: JSON.stringify({ trakt_dot_dismissed: dismissed ? "1" : "" }) });
  } catch (e) {
    console.warn("could not save the Trakt reminder setting", e);
    return;
  }
  await refreshSvcStatus();
  if (document.getElementById("trakt-panel")) loadTraktStatus();
}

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

// ---- quit ----
// The power button and the window's X both quit through here: save
// progress, stop mpv, run one cloud sync, then the shell's quit_app (which
// asks the backend to shut down gracefully). The shell sends the X here
// through window.__quitFromShell instead of killing the backend.
// The power button asks first; the X doesn't (closing is the answer)
// unless downloads are running, which quitting would stop.
// Quitting goes through quit_app because window.__TAURI__ is undefined
// (withGlobalTauri is off) and WebView2 ignores window.close() on the main
// window.
const QUIT_SYNC_TIMEOUT_MS = 15000;
let quitting = false;

async function activeDownloadCount() {
  try {
    const r = await api("/downloads");
    return (r.downloads || []).filter(
      d => d.status === "queued" || d.status === "downloading").length;
  } catch (err) {
    console.warn("[quit] couldn't list downloads:", err);
    return 0;
  }
}

function quitQuestion(active) {
  if (!active) return "Quit Home Media?";
  const what = active === 1 ? "1 download" : `${active} downloads`;
  return `${what} in progress will stop. Quit Home Media?`;
}

async function exitAndSync(opts) {
  // A click passes its event; only a plain options object counts.
  const { ask = true, reason = "quit" } =
    opts && !(opts instanceof Event) ? opts : {};
  if (quitting) return;
  const active = await activeDownloadCount();
  if ((ask || active) && !confirm(quitQuestion(active))) {
    // The X was answered No: tell the shell, so the next X asks again
    // instead of quitting at once.
    if (reason === "close") {
      const p = tauriInvoke("cancel_close");
      if (p) p.catch(err => console.error("[quit] cancel_close failed:", err));
    }
    return;
  }
  quitting = true;
  const btn = document.getElementById("power");
  if (btn) { btn.classList.add("syncing"); btn.title = "Syncing..."; }
  try {
    if (nowPlaying) {
      await api("/play/progress", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(nowPlaying),
      }).catch(err => console.error("[quit] save progress failed:", err));
    }
    stopPlayPoll();
    nowPlaying = null;
    await api("/play/quit", { method: "POST" })
      .catch(err => console.error("[quit] stop mpv failed:", err));
    // Bounded: an offline PC or a slow Drive must not block quitting.
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), QUIT_SYNC_TIMEOUT_MS);
    try {
      const r = await api(`/sync?reason=${reason === "close" ? "close" : "quit"}`,
        { method: "POST", signal: ctl.signal });
      if (r && r.error) console.warn("[quit] sync:", r.error);
    } catch (err) {
      console.error("[quit] sync failed:", err);
    } finally {
      clearTimeout(timer);
    }
  } finally {
    const p = tauriInvoke("quit_app");
    if (p) {
      p.catch(err => {
        console.error("[quit] quit_app failed:", err);
        quitting = false;
        if (btn) { btn.classList.remove("syncing"); btn.title = "Sync and quit"; }
      });
    } else {
      window.close(); // plain browser (dev): best effort
    }
  }
}

// Called by the shell when the window's X (or Alt+F4) is pressed.
window.__quitFromShell = () => exitAndSync({ ask: false, reason: "close" });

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
  return { id: it.id, title: it.title || it.name, type, poster_path: it.poster_path };
}

function normRec(it, type) {
  return {
    id: it.id,
    title: it.title || "",
    type,
    poster_path: it.poster_path,
  };
}

function filterByCat(items, cat) {
  return cat === "all" ? items : items.filter((it) => it.type === cat);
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
    poster: it.poster,
    position_ms: it.position_ms,
    duration_ms: it.duration_ms,
    completed: it.completed,
    season: it.season,
    episode: it.episode,
  }));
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
  if (recs.status === "fulfilled") {
    rows.push(["Because You Watched", [
      ...(recs.value.movie || []).map((it) => normRec(it, "movie")),
      ...(recs.value.show || []).map((it) => normRec(it, "tv")),
    ].filter((it) => it.poster_path)]);
  }
  return rows;
}

function renderHomeRows(rows, category, allRejected) {
  app.innerHTML = "";
  showHero();
  heroEl.classList.remove("full");
  document.body.classList.remove("full-hero");
  const tabs = el("div", "cat-tabs");
  for (const [val, label] of [["all", "All"], ["movie", "Movies"], ["tv", "TV"]]) {
    const t = el("button", "cat-tab" + (val === category ? " active" : ""), label);
    t.addEventListener("click", () => {
      history.replaceState({ view: "home", params: { category: val }, scroll: 0 }, "", "");
      renderHomeRows(rows, val, allRejected);
    });
    tabs.appendChild(t);
  }
  app.appendChild(tabs);

  let rendered = 0;
  for (const [title, items, opts] of rows) {
    const row = makeRow(title, filterByCat(items, category), opts);
    if (row) { app.appendChild(row); rendered++; }
  }
  if (!rendered) {
    const box = el("div", "boot");
    if (allRejected) {
      box.appendChild(el("p", "muted", "Backend unreachable."));
      const btn = el("button", "btn", "Retry");
      btn.addEventListener("click", () => renderHome(category));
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

async function renderHome(category) {
  stopPlayPoll();
  category = category || "all";
  app.innerHTML = "";
  // The five status checks run alongside the rows but don't hold them up:
  // the dots and the missing-key note fill in when they answer.
  const statusP = getServiceStatus();
  const [watch, popular, trending, latest, recs] = await Promise.allSettled([
    api("/watch"),
    api("/tmdb/popular"),
    api("/tmdb/home"),
    api("/tmdb/latest"),
    api("/trakt/recommendations"),
  ]);
  const rows = buildHomeRows(watch, popular, trending, latest, recs);
  const allRejected = [watch, popular, trending, latest, recs].every((r) => r.status === "rejected");
  renderHomeRows(rows, category, allRejected);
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

// ---- offline library (works with no internet) ----
async function renderLibrary() {
  stopPlayPoll();
  hideHero();
  app.innerHTML = "";
  let data;
  try {
    data = await api("/library");
  } catch (e) {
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
  const grid = el("div", "grid");
  for (const t of titles) grid.appendChild(makeLibraryCard(t));
  const row = el("section", "row");
  row.appendChild(el("h2", null, `My Library (${titles.length})`));
  row.appendChild(grid);
  app.appendChild(row);
  window.scrollTo(0, 0);
}

function makeLibraryCard(t) {
  const card = el("div", "card");
  const img = el("img", "poster");
  img.loading = "lazy";
  img.src = posterSrc(t);
  img.alt = t.title || "";
  card.appendChild(img);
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
  stopPlayPoll();
  hideHero();
  app.innerHTML = "";
  let data;
  try {
    data = await api("/library");
  } catch (e) {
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
    cacheSet(detailKey(t.tmdb_id, t.type), { ...t, id: t.tmdb_id, _type: t.type });
    navPush("nowplaying", { id: t.tmdb_id, type: t.type, source: { quality: "Local" }, season, episode });
  } catch (e) {
    alert("Playback failed: " + e.message);
  }
}

// ---- library delete + downloads screen -------------------------------------

const TRASH_SVG = '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18M8 6V4h8v2m-9 0v14a2 2 0 0 0 2 2h6a2 2 0 0 0 2-2V6"/></svg>';

function playLabelFor(d, seasonSel, episodeSel) {
  const ep = (d._type === "tv" && seasonSel && episodeSel)
    ? ` S${seasonSel.value} E${episodeSel.value}` : "";
  return "Play" + ep;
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
      renderLibrary();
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
  await refreshDownloads(activeList, activeEmpty, failedList, failedHeader);
  if (dlPollTimer) clearInterval(dlPollTimer);
  dlPollTimer = setInterval(() => refreshDownloads(activeList, activeEmpty, failedList, failedHeader), 3000);
  window.scrollTo(0, 0);
}

async function refreshDownloads(activeList, activeEmpty, failedList, failedHeader) {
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
        await refreshDownloads(activeList, activeEmpty, failedList, failedHeader);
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
  if (failed.length) {
    const clearAll = el("button", "btn btn-ghost dl-clear-all", "Clear all");
    clearAll.addEventListener("click", async () => {
      clearAll.disabled = true;
      for (const d of failed) {
        try { await api("/downloads/" + d.id, { method: "DELETE" }); } catch (e) { /* best-effort */ }
      }
      await refreshDownloads(activeList, activeEmpty, failedList, failedHeader);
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
        await refreshDownloads(activeList, activeEmpty, failedList, failedHeader);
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

// A download's display name: its file name, else title id + episode.
function dlName(d) {
  if (d.file_path) return String(d.file_path).split(/[\\/]/).pop();
  const ep = d.episode != null
    ? (d.season != null ? ` S${d.season} E${d.episode}` : ` E${d.episode}`) : "";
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

// ---- watched state + marking ----
// Shared by the detail page's buttons and the context menus. A show's
// watched state is a map {season: Set(episode)} of completed episodes.

// How many episodes of `season` have aired, from TMDB tv details: all of a
// season before last_episode_to_air's season, up to that episode in its
// season, none after. episode_count alone includes announced episodes.
function airedCount(d, season) {
  const s = (d.seasons || []).find((x) => x.season_number === season);
  const count = (s && s.episode_count) || 0;
  const last = d.last_episode_to_air;
  if (!last || last.season_number == null || last.episode_number == null) return count;
  if (season < last.season_number) return count;
  if (season === last.season_number) return count ? Math.min(count, last.episode_number) : last.episode_number;
  return 0;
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
  const n = airedCount(d, season);
  if (!n) return false;
  for (let e = 1; e <= n; e++) if (!isEpWatched(wm, season, e)) return false;
  return true;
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

async function decorateCards() {
  const gen = watchStatusGen;
  const cards = [...app.querySelectorAll(".card")].filter((c) =>
    c._item && c._item.id != null && (c._item.type === "movie" || c._item.type === "tv")
    && c._statusGen !== gen);
  if (!cards.length) return;
  for (const c of cards) c._statusGen = gen; // claimed: a second pass skips them
  const missing = [...new Set(cards.map((c) => statusKey(c._item)))].filter((k) => !watchStatus.has(k));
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
  for (const c of cards) applyStatus(c, watchStatus.get(statusKey(c._item)));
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
    const eps = [];
    for (let e = 1; e <= airedCount(d, season); e++) if (!isEpWatched(wm, season, e)) eps.push(e);
    await setEpisodesWatched(d, wm, season, eps, true);
  } else {
    await postWatch("/watch/uncomplete", { title_id: d.id, type: "tv", season, whole_season: true });
    delete wm[season];
    progressChanged();
  }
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

// ---- context menu ----
// One menu at a time, on <body>. Items: {label, action, disabled} or
// {separator: true}. `items` is an array, or a function returning one (or a
// promise of one: "Loading..." shows until it resolves). `at` is {x, y} for
// the mouse, or an element for the keyboard (the menu opens over it).
// Opened by right-click, the Menu key / Shift+F10, or holding Enter for
// HOLD_MS on a card (Kodi-style); a short Enter press still activates.
const HOLD_MS = 1400;
// The hold bar's fill time (styles.css) reads this, so the two can't drift.
document.documentElement.style.setProperty("--hold-ms", HOLD_MS + "ms");
let ctxMenuEl = null;
let ctxReturnFocus = null;

function closeContextMenu(restoreFocus = true) {
  if (!ctxMenuEl) return;
  ctxMenuEl.remove();
  ctxMenuEl = null;
  window.removeEventListener("resize", onCtxDismiss);
  window.removeEventListener("blur", onCtxDismiss);
  document.removeEventListener("scroll", onCtxDismiss, true);
  document.removeEventListener("mousedown", onCtxOutside, true);
  const r = ctxReturnFocus;
  ctxReturnFocus = null;
  if (restoreFocus && r && r.isConnected && typeof r.focus === "function") r.focus({ preventScroll: true });
}

function onCtxDismiss() { closeContextMenu(); }
function onCtxOutside(e) { if (ctxMenuEl && !ctxMenuEl.contains(e.target)) closeContextMenu(false); }

async function openContextMenu(items, at) {
  closeContextMenu(false);
  const active = document.activeElement;
  ctxReturnFocus = active && active !== document.body ? active : null;
  const menu = el("div", "ctx-menu");
  menu.setAttribute("role", "menu");
  menu.tabIndex = -1;
  ctxMenuEl = menu;
  document.body.appendChild(menu);

  const place = () => {
    const pad = 8;
    const fromEl = at && at.nodeType === 1;
    let x, y;
    if (fromEl) {
      const r = at.getBoundingClientRect();
      x = r.left + Math.min(24, r.width / 4);
      y = r.top + Math.min(24, r.height / 4);
    } else {
      x = at ? at.x : pad;
      y = at ? at.y : pad;
    }
    const w = menu.offsetWidth, h = menu.offsetHeight;
    // Flip left/up at the window edge for the mouse; clamp for an element.
    if (x + w > innerWidth - pad) x = fromEl ? innerWidth - pad - w : x - w;
    if (y + h > innerHeight - pad) y = fromEl ? innerHeight - pad - h : y - h;
    menu.style.left = Math.max(pad, x) + "px";
    menu.style.top = Math.max(pad, y) + "px";
  };

  const render = (list) => {
    menu.innerHTML = "";
    const clean = (list || []).filter(Boolean)
      .filter((it, i, a) => !(it.separator && (i === 0 || i === a.length - 1 || a[i - 1].separator)));
    for (const it of clean) {
      if (it.separator) { menu.appendChild(el("div", "ctx-sep")); continue; }
      const b = el("div", "ctx-item" + (it.disabled ? " disabled" : ""), it.label);
      b.setAttribute("role", "menuitem");
      b.tabIndex = -1;
      if (it.disabled) b.setAttribute("aria-disabled", "true");
      else b._action = it.action;
      b.addEventListener("mouseenter", () => { if (!it.disabled) b.focus({ preventScroll: true }); });
      b.addEventListener("click", (e) => { e.stopPropagation(); if (!it.disabled) runCtxItem(b); });
      menu.appendChild(b);
    }
    place();
    const first = menu.querySelector(".ctx-item:not(.disabled)");
    (first || menu).focus({ preventScroll: true });
  };

  menu.addEventListener("keydown", onCtxKey);
  menu.addEventListener("contextmenu", (e) => e.preventDefault());
  window.addEventListener("resize", onCtxDismiss);
  window.addEventListener("blur", onCtxDismiss);
  document.addEventListener("scroll", onCtxDismiss, true);
  document.addEventListener("mousedown", onCtxOutside, true);

  let list = items;
  if (typeof list === "function" || (list && typeof list.then === "function")) {
    render([{ label: "Loading…", disabled: true }]);
    try {
      if (typeof list === "function") list = list();
      list = await list;
    } catch (e) {
      list = [{ label: "Couldn't load options", disabled: true }];
    }
    if (ctxMenuEl !== menu) return; // closed (or replaced) while loading
  }
  render(list && list.length ? list : [{ label: "No options", disabled: true }]);
}

function onCtxKey(e) {
  // The menu owns the keyboard while open: nothing reaches the page.
  e.stopPropagation();
  if (!ctxMenuEl) return;
  const items = [...ctxMenuEl.querySelectorAll(".ctx-item:not(.disabled)")];
  const i = items.indexOf(document.activeElement);
  const go = (n) => { if (items.length) items[(n + items.length) % items.length].focus({ preventScroll: true }); };
  switch (e.key) {
    case "ArrowDown": e.preventDefault(); go(i + 1); break;
    case "ArrowUp": e.preventDefault(); go(i === -1 ? -1 : i - 1); break;
    case "Home": e.preventDefault(); go(0); break;
    case "End": e.preventDefault(); go(-1); break;
    case "Enter": case " ": case "Spacebar":
      e.preventDefault();
      // Repeats are the Enter still held from opening the menu by holding it.
      if (!e.repeat && i !== -1) runCtxItem(items[i]);
      break;
    case "Escape": case "Backspace": case "ContextMenu":
      e.preventDefault(); closeContextMenu(); break;
    case "F10":
      if (e.shiftKey) { e.preventDefault(); closeContextMenu(); }
      break;
    case "Tab": case "ArrowLeft": case "ArrowRight":
      e.preventDefault(); break;
  }
}

async function runCtxItem(b) {
  const action = b._action;
  closeContextMenu();
  if (!action) return;
  try {
    await action();
  } catch (err) {
    alert("Couldn't do that: " + err.message);
  }
}

// The card a keyboard menu/Enter-hold applies to: a card with real focus
// (episode cards), else the focus-map card (Home rows and grids), unless the
// keyboard is in a control that handles Enter itself.
function ctxKeyTarget() {
  if (document.querySelector(".overlay")) return null;
  const a = document.activeElement;
  // Episode cards move real focus (the grid's own arrow handling).
  const ep = a && a.closest && a.closest(".ep-card");
  if (ep) return ep._ctxMenu ? ep : null;
  if (a && a !== document.body && a.matches &&
      a.matches("input, textarea, select, [contenteditable], .ep-picker *, .np-controls *, .season-list, .season-list *")) {
    return null;
  }
  // Poster cards: the keyboard highlight (focus map) is what Enter acts on,
  // even when a click left real focus on another card.
  const f = currentFocus();
  return f && f._ctxMenu ? f : null;
}

let enterHold = null;

function cancelEnterHold() {
  if (!enterHold) return;
  clearTimeout(enterHold.timer);
  enterHold.card.classList.remove("holding");
  enterHold = null;
}

// Capture phase, so a card's Enter never reaches the page's own handlers:
// a tap activates on release; holding opens the menu.
document.addEventListener("keydown", (e) => {
  if (ctxMenuEl) return; // the menu handles its own keys
  if (enterHold && e.key !== "Enter") cancelEnterHold();
  const menuKey = e.key === "ContextMenu" || (e.key === "F10" && e.shiftKey);
  if (!menuKey && e.key !== "Enter") return;
  const card = ctxKeyTarget();
  if (!card) return;
  e.preventDefault();
  e.stopPropagation();
  if (menuKey) { cancelEnterHold(); card._ctxMenu(card, null); return; }
  if (e.repeat || enterHold) return;
  const hold = { card, fired: false };
  card.classList.add("holding");
  hold.timer = setTimeout(() => {
    hold.fired = true;
    card.classList.remove("holding");
    card._ctxMenu(card, null);
  }, HOLD_MS);
  enterHold = hold;
}, true);

document.addEventListener("keyup", (e) => {
  if (e.key !== "Enter" || !enterHold) return;
  const h = enterHold;
  enterHold = null;
  clearTimeout(h.timer);
  h.card.classList.remove("holding");
  e.preventDefault();
  e.stopPropagation();
  if (!h.fired && h.card.isConnected) h.card.click();
}, true);

window.addEventListener("blur", cancelEnterHold);

document.addEventListener("contextmenu", (e) => {
  const card = e.target.closest && e.target.closest(".card, .ep-card");
  if (!card || !card._ctxMenu) return;
  e.preventDefault();
  cancelEnterHold();
  card._ctxMenu(card, { x: e.clientX, y: e.clientY });
});

// Menu for a poster card (Home rows, search): whole-title options. A show
// card acts on the whole show; episode options live on the show's page.
async function posterMenuItems(item, inContinue) {
  const type = item.type === "tv" ? "tv" : "movie";
  const open = (autoplay, pick) => navPush("detail", {
    id: item.id, type, season: item.season, episode: item.episode, autoplay, pick: pick || false,
  });
  const choose = { label: "Choose source\u2026", action: () => open(false, true) };
  const download = { label: "Download", action: () => open(false, "download") };
  const items = [];
  if (type === "movie") {
    const watched = await movieWatched(item.id);
    items.push(
      { label: "Play", action: () => open(true) },
      choose,
      download,
      { label: "Open details", action: () => open(false) },
      { separator: true },
      {
        label: watched ? "Unmark watched" : "Mark watched",
        action: async () => { await setMovieWatched(item.id, !watched); await refreshContinueWatching(); },
      },
    );
  } else {
    const [d, wm] = await Promise.all([titleDetails(item.id, "tv"), fetchWatchedMap(item.id)]);
    if (inContinue && item.season != null && item.episode != null) {
      items.push({ label: `Play S${item.season} E${item.episode}`, action: () => open(true) }, choose, download);
    }
    const done = showAllWatched(d, wm);
    items.push(
      { label: "Open details", action: () => open(false) },
      { separator: true },
      {
        label: done ? "Unmark show watched" : "Mark show watched",
        disabled: !airedSeasons(d).length,
        action: async () => { await setShowWatched(d, wm, !done); await refreshContinueWatching(); },
      },
    );
  }
  if (inContinue) {
    items.push({
      label: "Remove from Continue Watching",
      action: async () => {
        await postWatch("/watch/hide", { title_id: item.id, type });
        await refreshContinueWatching();
      },
    });
  }
  return items;
}

// Re-fetch the Continue Watching row in place (Home only), keeping focus on
// the same card or its neighbour.
// With addIfMissing (the Drive pull at launch), a row that wasn't there yet
// is added at the top of Home.
async function refreshContinueWatching(addIfMissing = false) {
  const row = [...app.querySelectorAll(".row")]
    .find((r) => (r.querySelector("h2") || {}).textContent === "Continue Watching");
  if (!row && !addIfMissing) return;
  let watch;
  try { watch = await api("/watch"); } catch (e) { return; }
  if (!history.state || history.state.view !== "home") return;
  continueStale = false;
  const cat = (history.state && history.state.params && history.state.params.category) || "all";
  const cards = row ? [...row.querySelectorAll(".card")] : [];
  const idx = cards.indexOf(currentFocus());
  const fresh = makeRow("Continue Watching", filterByCat(continueItems(watch), cat), { withProgress: true });
  if (!row) {
    const first = app.querySelector(".row");
    if (fresh && first) first.before(fresh);
    return;
  }
  if (fresh) row.replaceWith(fresh); else row.remove();
  if (idx !== -1 && fresh) {
    setTimeout(() => {
      const now = [...fresh.querySelectorAll(".card")];
      const c = now[Math.min(idx, now.length - 1)];
      if (c) focusFromHover(c);
    }, 0);
  }
}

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
    ? ` S${seasonSel.value} E${episodeSel.value}` : "";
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
    ? `Season ${seasonSel.value}, Episode ${episodeSel.value}  -  ${sources.length} sources`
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
// position under 30s (or a completed item) starts from the top.
async function savedStartSeconds(id, season, episode, type) {
  const params = new URLSearchParams();
  if (type === "movie" || type === "tv") params.set("type", type);
  if (season != null) params.set("season", season);
  if (episode != null) params.set("episode", episode);
  const qs = params.toString() ? "?" + params.toString() : "";
  const wp = await api("/watch/progress/" + id + qs).catch(() => null);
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
      body: JSON.stringify({ hash: source.hash, season, episode }),
      signal,
    });
    if (signal && signal.aborted) return { ok: false, cancelled: true };
    if (!resolved.download_url) {
      const error = resolved.error || "Could not get a stream link for this source. Try a cached source.";
      r.fail(error);
      return { ok: false, error };
    }
    r.step("Starting the player\u2026", true);
    const label = (source.title || d.title || d.name) + (episode ? ` S${season}E${episode}` : "");
    const start = await savedStartSeconds(d.id, season, episode, d._type);
    await api("/play", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url: resolved.download_url, file_path: label, start_seconds: start,
                             title_id: d.id, type: d._type, season, episode }),
    });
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
      body: JSON.stringify({ hash: source.hash, season, episode }),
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
    await api("/downloads", {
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
      }),
    });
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

// One-click Play: find sources (cache, in-flight prefetch, or a scrape) and
// play the top one, showing the steps in a small status overlay. Escape
// cancels until the player is starting. On failure: the list with the
// error, or (fallback "next") the next sources first.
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
  for (let i = 0; i < tries; i++) {
    st.setTry(i > 0 ? `Trying source ${i + 1} of ${tries}\u2026` : "");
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
    ? ` S${seasonSel.value} E${episodeSel.value}` : "";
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

// ---- now playing ----
function fmtTime(sec) {
  if (sec == null) return "-:--";
  sec = Math.floor(sec);
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  return (h ? h + ":" + String(m).padStart(2, "0") : m) + ":" + String(s).padStart(2, "0");
}

function renderNowPlaying(d, source, season, episode) {
  progressChanged(); // whatever plays now moves some card's progress
  stopPlayPoll();
  hideHero();
  nowPlaying = { title_id: d.id, type: d._type, season, episode };
  app.innerHTML = "";
  const wrap = el("div", "nowplaying");
  wrap.appendChild(el("div", "np-title", d.title || d.name || "Now playing"));
  if (season != null) wrap.appendChild(el("div", "muted", `Season ${season}, Episode ${episode}`));
  wrap.appendChild(el("div", "muted", [source.quality || "", source.size != null ? source.size + " GB" : "", source.provider || ""].filter(Boolean).join(" \u00b7 ")));

  const bar = el("div", "np-bar");
  const fill = el("i");
  bar.appendChild(fill);
  wrap.appendChild(bar);

  const times = el("div", "np-times");
  const cur = el("span", null, "0:00");
  const sep = el("span", null, " / ");
  const dur = el("span", null, "0:00");
  times.appendChild(cur);
  times.appendChild(sep);
  times.appendChild(dur);
  wrap.appendChild(times);

  const controls = el("div", "np-controls");
  const quitBtn = el("button", "btn btn-danger", "Stop");
  controls.appendChild(quitBtn);
  wrap.appendChild(controls);
  app.appendChild(wrap);

  // The backend's playback watcher saves progress (every 10 s, on pause, at
  // the end and on quit) and notices when the file ends; this screen only
  // shows where playback is. It used to do the saving itself, which stopped
  // whenever another screen was opened.
  quitBtn.addEventListener("click", async () => {
    stopPlayPoll();
    nowPlaying = null;
    try {
      await api("/play/quit", { method: "POST" }); // saves, then stops mpv
    } catch (e) {
      console.error("[nowplaying] stop failed:", e);
    }
    navBack();
  });

  function showPlayError(msg) {
    // A file that never started (mpv went idle after a failed load). Say so
    // instead of silently going back, and wait for the user.
    stopPlayPoll();
    nowPlaying = null;
    bar.remove();
    times.remove();
    wrap.insertBefore(el("p", "np-error", msg), controls);
    quitBtn.textContent = "Back";
    quitBtn.className = "btn";
    quitBtn.focus();
  }

  playPollTimer = setInterval(async () => {
    try {
      const p = await api("/play/position");
      if (p.error) { showPlayError(p.error); return; }
      if (!p.playing || p.ended) {
        // Finished by itself, or mpv was closed with its own keys (q, or
        // its window's X): the backend already saved. Leave like Stop.
        stopPlayPoll();
        nowPlaying = null;
        navBack();
        return;
      }
      cur.textContent = fmtTime(p.time_pos);
      dur.textContent = fmtTime(p.duration);
      if (p.duration && p.time_pos != null) {
        fill.style.width = Math.min(100, (p.time_pos / p.duration) * 100) + "%";
      }
    } catch (e) {
      // A transient poll error (backend busy); the next tick retries.
      console.warn("[nowplaying] position poll failed:", e);
    }
  }, 2000);
}

async function renderSearch(q, category) {
  stopPlayPoll();
  hideHero();
  category = category || "all";
  // Empty query: show a prompt and focus the search box; no API call.
  if (!q) {
    app.innerHTML = "";
    const box = el("div", "boot");
    box.appendChild(el("p", "muted", "Search for a movie or show to add it to your library."));
    app.appendChild(box);
    if (searchInput) searchInput.focus();
    window.scrollTo(0, 0);
    return;
  }
  const key = "search:" + q;
  let res = cacheGet(key);
  if (!res) { res = await api(`/tmdb/search?q=${encodeURIComponent(q)}`); cacheSet(key, res); }
  renderSearchGrid(q, res, category);
}

function renderSearchGrid(q, res, category) {
  app.innerHTML = "";
  const tabs = el("div", "cat-tabs");
  for (const [val, label] of [["all", "All"], ["movie", "Movies"], ["tv", "TV"]]) {
    const t = el("button", "cat-tab" + (val === category ? " active" : ""), label);
    t.addEventListener("click", () => {
      history.replaceState({ view: "search", params: { query: q, category: val }, scroll: 0 }, "", "");
      renderSearchGrid(q, res, val);
    });
    tabs.appendChild(t);
  }
  app.appendChild(tabs);
  let items = [];
  if (category === "all" || category === "movie") items = items.concat((res.movie || []).map(m => ({...m, type: "movie"})));
  if (category === "all" || category === "tv") items = items.concat((res.tv || []).map(t => ({...t, type: "tv"})));
  if (!items.length) { app.appendChild(el("p", "muted", `No results for "${q}".`)); return; }
  const grid = el("div", "grid");
  for (const it of items) grid.appendChild(makeCard(it));
  app.appendChild(grid);
}

let searchTimer = null;
searchInput.addEventListener("input", () => {
  clearTimeout(searchTimer);
  const q = searchInput.value.trim();
  if (!q) { navHome(); return; }
  searchTimer = setTimeout(() => {
    const st = history.state;
    if (st && st.view === "search") {
      // Refine the current search in place - don't flood the back-stack.
      const cat = (st.params && st.params.category) || "all";
      history.replaceState({ view: "search", params: { query: q, category: cat }, scroll: 0 }, "", "");
      renderSearch(q, cat);
      updateBackButton();
    } else {
      navPush("search", { query: q, category: "all" });
    }
  }, 300);
});

// ---- keyboard / focus navigation (10-foot / TV UI) ----
// One item is focused at a time. Arrows move within/between rows, Enter
// activates, Esc goes back, "/" focuses search. A visible .focused ring
// marks the current item.
let focusRows = [];
let focusRow = 0;
let focusCol = 0;
// Pointer-moved discriminator: a card only grabs focus on hover if the mouse
// physically moved there. When a row scrolls into view, a different card ends
// up under the stationary cursor; without this guard that card's mouseenter
// would re-focus and re-scroll, chaining into a jitter loop. A short scroll
// lock swallows any spurious hover fired in the same frame as a programmatic
// scroll (touchpad drift, etc.).
let pointerMoved = false;
let scrollLockUntil = 0;

function focusables() {
  const overlay = document.querySelector(".overlay");
  // An overlay (source list, play status) moves real focus and handles its
  // own keys, so the page's focus map is empty while one is open.
  if (overlay) return [];
  // Settings moves real DOM focus itself (settingsKeydown); the global map
  // would fight it on every DOM change.
  if (app.querySelector(".settings")) return [];
  return [...app.querySelectorAll(".card, .btn, .src-row, select")];
}

function buildFocusMap() {
  // Preserve the currently focused element across rebuilds. The MutationObserver
  // fires on every DOM change (lazy image loads, progress bars, the Continue
  // Watching row updating) - each of those used to yank focus back to the first
  // card mid-navigation, so Up "went nowhere".
  const prev = currentFocus();
  const els = focusables();
  const rows = [];
  const inGrid = new Set();
  // Vertical grids: group cards by their visual row (shared offsetTop) so
  // arrows navigate 2D across and along the grid. offsetTop forces layout,
  // so this is reliable even right after the DOM update.
  for (const g of app.querySelectorAll(".grid")) {
    const cards = [...g.querySelectorAll(":scope > .card")];
    const byTop = new Map();
    for (const c of cards) {
      const top = c.offsetTop;
      if (!byTop.has(top)) byTop.set(top, []);
      byTop.get(top).push(c);
    }
    for (const [top, rowCards] of [...byTop.entries()].sort((a, b) => a[0] - b[0])) {
      rows.push(rowCards);
      for (const c of rowCards) inGrid.add(c);
    }
  }
  // Everything else: one focus row per container (.cards/.info/.np-controls/.ep-picker).
  const byRow = new Map();
  for (const e of els) {
    if (inGrid.has(e)) continue;
    const rowEl = e.closest(".cards, .info, .np-controls, .ep-picker") || e;
    if (!byRow.has(rowEl)) byRow.set(rowEl, []);
    byRow.get(rowEl).push(e);
  }
  // Category tabs lead the map so Up from the top card row reaches them, then
  // Down enters the grid. (The search bar stays reachable via "/" only.)
  const top = [];
  const tabs = [...app.querySelectorAll(".cat-tab")];
  if (tabs.length) top.push(tabs);
  // Drop empty rows so Up from the first populated row reaches the tabs (an
  // empty "Continue Watching" row used to swallow the keypress).
  focusRows = top.concat(rows).concat([...byRow.values()]).filter((r) => r.length > 0);
  // Restore focus to the previous element if it's still in the map; else default.
  let restore = null;
  if (prev) {
    for (let r = 0; r < focusRows.length; r++) {
      const c = focusRows[r].indexOf(prev);
      if (c !== -1) { restore = [r, c]; break; }
    }
  }
  focusRow = 0;
  focusCol = 0;
  if (restore) setFocus(restore[0], restore[1]);
  else setFocus(0, 0); // default focus: tabs at the top
}

function setFocus(row, col) {
  if (!focusRows.length) return null;
  focusRow = Math.max(0, Math.min(row, focusRows.length - 1));
  const r = focusRows[focusRow] || [];
  focusCol = Math.max(0, Math.min(col, r.length - 1));
  document.querySelectorAll(".focused").forEach((n) => n.classList.remove("focused"));
  const el = r[focusCol];
  if (el) {
    el.classList.add("focused");
    // Any focus change (keyboard or hover) scrolls the page. Arm a short scroll
    // lock and clear the pointer-moved flag so the next hover only re-focuses if
    // the mouse genuinely moves again (breaks the hover/scroll feedback loop).
    scrollLockUntil = Date.now() + 120;
    pointerMoved = false;
    if (el.tagName === "INPUT") el.focus(); // real focus so the search bar accepts typing
    el.scrollIntoView({ block: "nearest", inline: "nearest" });
    // Scroll so the row's header sits just below the hero banner. This keeps
    // the category name in view as you navigate through rows, and prevents the
    // hero from clipping the top of the cards.
    const row = el.closest(".row");
    const epGrid = el.closest(".ep-grid");
    const heroH = (heroEl && heroEl.style.display !== "none" && !heroEl.classList.contains("full")) ? heroEl.offsetHeight : 0;
    if (heroH || epGrid) {
      if (row) {
        const header = row.querySelector("h2");
        if (header) {
          window.scrollBy(0, header.getBoundingClientRect().top - heroH);
        }
      } else if (epGrid) {
        // Episode grid: scroll so the picker row sits just below the topbar.
        // Use absolute scrollTo (not relative scrollBy) so the result is
        // exact regardless of where scrollIntoView left the page.
        const picker = epGrid.closest(".detail")?.querySelector(".ep-picker");
        if (picker) {
          const topbar = document.querySelector(".topbar");
          const top = (topbar ? topbar.offsetHeight : 0) + 40;
          const pickerPageY = picker.getBoundingClientRect().top + window.scrollY;
          window.scrollTo(0, pickerPageY - top);
        }
      } else {
        // No row (tabs, etc.): scroll so the element sits just below the hero.
        window.scrollBy(0, el.getBoundingClientRect().top - heroH - 8);
      }
    }
    // If the card's bottom is still cut off at the page edge, scroll down.
    const rect = el.getBoundingClientRect();
    if (rect.bottom > window.innerHeight) {
      window.scrollBy(0, rect.bottom - window.innerHeight);
    }
    if (el._item) showBackdrop(el._item); // update the hero backdrop to match focus
  }
  return el;
}

function currentFocus() { return (focusRows[focusRow] || [])[focusCol] || null; }

// Move focus to a card when the mouse hovers it, so keyboard nav picks up
// from there. Looks the card up in the focus map and calls setFocus.
function focusFromHover(cardEl) {
  for (let r = 0; r < focusRows.length; r++) {
    const c = focusRows[r].indexOf(cardEl);
    if (c !== -1) { setFocus(r, c); return; }
  }
}

function activate() { const el = currentFocus(); if (el) el.click(); }

function goBack() {
  const overlay = document.querySelector(".overlay");
  if (overlay) { closeOverlay(overlay); return; }
  navBack();
}

function stepSelect(el, delta) {
  const idx = el.selectedIndex + delta;
  if (idx < 0 || idx >= el.options.length) return;
  el.selectedIndex = idx;
  el.dispatchEvent(new Event("change", { bubbles: true }));
}

/* Settings: a rail of categories and one category's sections at a time.
   Only the open category's loaders run, so opening Settings no longer walks
   the poster folder or calls every service. Each loader looks its panel up
   by id and does nothing when the panel isn't on screen. */
const SETTINGS = [
  { id: "playback", title: "Playback", sections: [
    { id: "playbutton-panel", title: "Play button", load: () => loadPlayButtonPanel() },
    { id: "playback-panel", title: "Fullscreen mode", load: () => loadPlaybackStatus() },
    { id: "hdr-panel", title: "HDR", load: () => loadHdrPanel() },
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
const CAT_SVC = { tmdb: "accounts", torbox: "accounts", trakt: "accounts", drive: "accounts" };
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

// PUT one or more settings; returns the refreshed settings view.
function putSettings(body) {
  return api("/settings", { method: "PUT", headers: { "Content-Type": "application/json" },
                            body: JSON.stringify(body) });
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

/* Settings: app updates (Tauri updater via GitHub Releases). */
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
  panel.innerHTML =
    '<h2>Updates</h2>' +
    '<p class="muted">Current version: ' + (current ? esc(current) : "unknown") + '</p>' +
    '<button class="btn" id="upd-check">Check for updates</button>' +
    '<p class="muted" id="upd-status"></p>' +
    '<button class="btn" id="upd-install" style="display:none">Install update &amp; restart</button>';
  panel.querySelector("#upd-check").addEventListener("click", () => checkForUpdate(panel));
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
    let dismissed = false;
    try { dismissed = !!(await api("/settings")).trakt_dot_dismissed; } catch (e) { /* keep default */ }
    panel.innerHTML = '<h2>Trakt</h2>' +
      '<p class="muted">Not connected. Sign in to import your Trakt watch history one time.</p>' +
      '<button class="btn" id="trakt-signin">Sign in with Trakt</button>' +
      (dismissed
        ? '<p class="muted">The top-bar reminder is hidden.</p>' +
          '<button class="btn btn-ghost" id="trakt-remind">Show the Trakt reminder again</button>'
        : '<button class="btn btn-ghost" id="trakt-dismiss">Don\'t use Trakt (hide the reminder)</button>') +
      '<div class="trakt-auth-flow" id="trakt-auth-flow"></div>';
    const b = document.getElementById("trakt-signin");
    if (b) b.addEventListener("click", startTraktAuth);
    const r = document.getElementById("trakt-remind");
    if (r) r.addEventListener("click", () => setTraktDotDismissed(false));
    const x = document.getElementById("trakt-dismiss");
    if (x) x.addEventListener("click", () => setTraktDotDismissed(true));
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
  // client id has been set. The link below re-opens it any time.
  const credsOpen = !s.drive_client_id;
  html += '<p><a href="#" id="sync-drive-creds-toggle" class="creds-toggle">Drive credentials</a></p>';
  html +=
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
    let lastLine = "Last sync: " + (lastSync.last_sync_at ? esc(lastSync.last_sync_at) : "");
    if (lastSync.last_push_at) lastLine += " &mdash; pushed: " + esc(lastSync.last_push_at);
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
    try { await api("/drive/disconnect", { method: "POST" }); } catch (_) {}
    stopPoll();
    await loadSyncStatus();
    refreshSvcStatus();
  });

  // Sync now
  const syncBtn = document.getElementById("sync-now");
  if (syncBtn) syncBtn.addEventListener("click", async () => {
    const msg = document.getElementById("sync-now-msg");
    syncBtn.disabled = true;
    if (msg) msg.textContent = "Syncing\u2026";
    try {
      const res = await api("/sync", { method: "POST" });
      if (res.error) {
        if (msg) msg.textContent = res.error;
      } else {
        if (msg) msg.textContent = "Synced: " + (res.pushed || 0) + " pushed, " + (res.pulled || 0) + " pulled";
        if (res.pulled) progressChanged();
      }
    } catch (e) {
      if (msg) msg.textContent = "Sync failed: " + e.message;
    }
    syncBtn.disabled = false;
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
  } catch (e) { /* ignore */ }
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
  } catch (e) { /* ignore */ }
}

document.addEventListener("keydown", (e) => {
  const search = document.getElementById("search");
  const inSearch = document.activeElement === search;
  if (inSearch) {
    // Pass text editing through (typing, backspace, delete, punctuation);
    // only hand off to grid navigation for arrows / enter / escape.
    const nav = ["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Enter", "Escape"].includes(e.key);
    if (!nav) return;
    search.blur();
  }
  if (e.key === "/") { e.preventDefault(); search.focus(); return; }
  if (!inSearch && e.key === "s") { e.preventDefault(); navPush("settings", {}); return; }
  // Settings handles its own keys once focus is inside it (settingsKeydown);
  // a key pressed with focus elsewhere (after a mouse click, or leaving the
  // search box) brings focus back to the rail.
  const settingsRoot = app.querySelector(".settings");
  if (settingsRoot && !settingsRoot.contains(document.activeElement) &&
      ["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Enter", " "].includes(e.key)) {
    e.preventDefault();
    focusSettingsRail();
    return;
  }

  const cur = currentFocus();
  if (cur && cur.tagName === "SELECT") {
    if (e.key === "ArrowRight" || e.key === "ArrowDown") { e.preventDefault(); stepSelect(cur, 1); return; }
    if (e.key === "ArrowLeft" || e.key === "ArrowUp") { e.preventDefault(); stepSelect(cur, -1); return; }
    if (e.key === "Enter" || e.key === " ") { e.preventDefault(); return; }
  }

  switch (e.key) {
    case "ArrowLeft":  e.preventDefault(); setFocus(focusRow, focusCol - 1); break;
    case "ArrowRight": e.preventDefault(); setFocus(focusRow, focusCol + 1); break;
    case "ArrowUp":    e.preventDefault(); setFocus(focusRow - 1, focusCol); break;
    case "ArrowDown":  e.preventDefault(); setFocus(focusRow + 1, focusCol); break;
    case "Enter":
    case " ":          e.preventDefault(); activate(); break;
    case "Backspace": {
      // Back acts as "back" (close an overlay, else navigate back) - but never
      // while typing in a field, where it should delete a character.
      const t = document.activeElement;
      const typing = t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.tagName === "SELECT" || t.isContentEditable);
      if (!typing) { e.preventDefault(); goBack(); }
      break;
    }
    case "Escape": {
      // Escape closes open menus (season dropdown, source picker) rather than
      // navigating back - that's now Backspace's job.
      e.preventDefault();
      const openList = document.querySelector(".season-list.open");
      if (openList) {
        openList.classList.remove("open");
        const a = openList.querySelector(".season-item.active");
        if (a) a.classList.remove("active");
      } else {
        const overlay = document.querySelector(".overlay");
        if (overlay) closeOverlay(overlay);
      }
      break;
    }
  }
});

// Track physical pointer movement so hover-to-focus can be told apart from a
// card that merely scrolled under a stationary cursor (see the mouseenter
// guard in the card builder). A real move re-arms pointerMoved.
document.addEventListener("mousemove", () => { pointerMoved = true; });

// Clicking outside an open season dropdown closes it (dismiss the menu without
// re-clicking the season button).
document.addEventListener("click", (e) => {
  const openList = document.querySelector(".season-list.open");
  if (openList) {
    const picker = openList.closest(".ep-picker");
    if (picker && !picker.contains(e.target)) {
      openList.classList.remove("open");
      const a = openList.querySelector(".season-item.active");
      if (a) a.classList.remove("active");
    }
  }
});

// Rebuild the focus map whenever the app DOM changes (after each render).
new MutationObserver(() => {
  buildFocusMap();
  scheduleDecorate();
}).observe(app, { childList: true, subtree: true });

// ---- startup grace ----
// The desktop webview loads before the sidecar binds :8790, so poll /health
// until the backend is up (or time out) before rendering. This turns the
// "frontend loads first" race into a brief "Starting..." state instead of a
// dead-end error screen.
async function ensureBackend(timeoutMs = 20000) {
  const started = Date.now();
  while (Date.now() - started < timeoutMs) {
    try {
      const res = await fetch(API + "/health");
      if (res.ok) return;
    } catch (_) {
      // not up yet
    }
    // Short: the backend is usually up within half a second, so a long
    // wait here was most of the "Starting..." time.
    await new Promise((r) => setTimeout(r, 150));
  }
  throw new Error("backend timeout");
}

// The Drive pull at launch runs in the background on the backend. When it
// brings in changes (progress from the other PC), refresh Continue Watching
// once, if Home is still showing. Gives up after ~30 s.
async function watchStartupSync() {
  for (let i = 0; i < 30; i++) {
    await new Promise((r) => setTimeout(r, 1000));
    let st;
    try { st = await api("/sync/startup"); } catch (_) { continue; }
    if (!st.done) continue;
    if (st.changed > 0) {
      progressChanged();
      refreshContinueWatching(true);
    }
    return;
  }
}

// One line in backend.log per launch: how long until the backend answered and
// until Home's rows were drawn (ms since the page started loading).
function reportStartupTiming(backendMs, homeMs) {
  fetch(API + "/startup-timing", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ backend_ms: Math.round(backendMs), home_ms: Math.round(homeMs) }),
  }).catch(() => {});
}

function bootScreen(lines) {
  app.innerHTML = "";
  const box = el("div", "boot");
  for (const t of lines) box.appendChild(el("p", "muted pulse", t));
  app.appendChild(box);
  return box;
}

function showBackendDown(retryFn) {
  const box = bootScreen(["Backend didn't start."]);
  const btn = el("button", "btn", "Retry");
  btn.addEventListener("click", retryFn);
  box.appendChild(btn);
}

async function boot() {
  history.replaceState({ view: "home", params: {}, scroll: 0 }, "", "");
  bootScreen(["Starting..."]);
  try {
    await ensureBackend();
  } catch (_) {
    showBackendDown(boot);
    updateBackButton();
    return;
  }
  const backendMs = performance.now();
  const home = renderHome();
  updateBackButton();
  startBadgePoll();
  checkForUpdateOnStartup();
  watchStartupSync();
  // renderHome resolves after the status dots; the rows are drawn before
  // that, so time the first .row appearing instead.
  waitForHomeRows().then((homeMs) => reportStartupTiming(backendMs, homeMs));
  home.catch(() => {});
}

function waitForHomeRows(limitMs = 30000) {
  return new Promise((resolve) => {
    const started = performance.now();
    const check = () => {
      if (app.querySelector(".row, .boot, .svc-note") || performance.now() - started > limitMs) {
        resolve(performance.now());
      } else {
        setTimeout(check, 20);
      }
    };
    check();
  });
}

boot();
