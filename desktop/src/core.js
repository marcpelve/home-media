// home-media frontend - vanilla JS, no bundler.
// Talks to the local backend on 127.0.0.1:8790.
//
// core.js - loaded first: the API and shell calls, element helpers, the hero
// backdrop and posters.
//
// The files are classic scripts that share one global scope, loaded in the
// order index.html lists them (one main.js until v0.4.5). Functions can use
// anything from any file. Code that runs while a file loads can only use what
// an earlier file defined. The order also decides which key handler runs
// first, so keep it.

const API = "http://127.0.0.1:8790";
const app = document.getElementById("app");
const searchInput = document.getElementById("search");

let playPollTimer = null;
let nowPlaying = null; // /play/progress body of the current playback: { title_id, type, season, episode }
let homeStash = null; // detached live home DOM while we're away from home
let booted = false; // the backend has answered once (main.js)

async function api(path, opts) {
  let res;
  try {
    res = await fetch(API + path, opts);
  } catch (err) {
    // No answer at all. If the backend died, the shell starts it again
    // (backend.rs), and backendBack (main.js) waits for that. A question is
    // then asked once more. Anything else may have been carried out before
    // the connection broke, so that's up to whoever asked.
    if (!booted || leaving || (opts && opts.signal && opts.signal.aborted)) throw err;
    const back = backendBack();
    if (opts && opts.method && opts.method !== "GET") throw err;
    if (!(await back)) throw err;
    res = await fetch(API + path, opts);
  }
  if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
  return res.json();
}

// POST /play. 503 means the player itself is missing, and the backend says
// what to do about it.
async function apiPlay(body) {
  const res = await fetch(API + "/play", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  if (res.ok) return res.json();
  const said = res.status === 503 ? await res.json().catch(() => null) : null;
  throw new Error((said && said.detail) || `${res.status} ${res.statusText}`);
}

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
    p.catch(err => console.error("[openExternal] FAILED:", err));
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

// The backdrop and details follow the highlight once it has rested on a card:
// with an arrow key held down, every card passed loaded a large picture and
// asked for its details. A single step onto a card whose details are already
// here shows it at once, and so does a title's own page (the "full" hero).
const BACKDROP_REST_MS = 150;
let backdropRestTimer = null;
let backdropKey = null; // the title shown, or about to be
let backdropAskedAt = -Infinity;

function showBackdrop(item) {
  if (!item || !item.id) return;
  const mt = item._type || item.type;
  const key = item.id + "-" + (mt || "");
  const full = heroEl.classList.contains("full");
  // A hover asks twice (the hover, then the highlight it moves).
  if (key === backdropKey && !full) return;
  const moving = performance.now() - backdropAskedAt < BACKDROP_REST_MS;
  backdropAskedAt = performance.now();
  backdropKey = key;
  clearTimeout(backdropRestTimer);
  if (full || (titleCache[key] && !moving)) loadBackdrop(item, mt, key);
  else backdropRestTimer = setTimeout(() => loadBackdrop(item, mt, key), BACKDROP_REST_MS);
}

function loadBackdrop(item, mt, key) {
  if (backdropHideTimer) { clearTimeout(backdropHideTimer); backdropHideTimer = null; }
  const t = (mt === "movie" || mt === "tv") ? "?type=" + mt : "";
  heroBackdrop.querySelector("img").src = API + "/tmdb/backdrop/" + item.id + t + "&size=w1920";
  heroBackdrop.classList.add("show");
  if (titleCache[key]) {
    heroInfo.querySelector(".hero-title").textContent = titleCache[key].title;
    heroInfo.querySelector(".hero-synopsis").textContent = titleCache[key].overview;
  } else {
    api("/tmdb/title/" + item.id + (t ? t : ""))
      .then((d) => {
        const info = { title: d.title || d.name || "", overview: d.overview || "" };
        titleCache[key] = info;
        // Not when the highlight has moved on: that card's text is there.
        if (key === backdropKey && heroBackdrop.classList.contains("show")) {
          heroInfo.querySelector(".hero-title").textContent = info.title;
          heroInfo.querySelector(".hero-synopsis").textContent = info.overview;
        }
      })
      .catch(() => {});
  }
}

function hideBackdrop() {
  forgetBackdrop();
  if (backdropHideTimer) clearTimeout(backdropHideTimer);
  heroEl.classList.remove("full");
  backdropHideTimer = setTimeout(() => {
    heroBackdrop.classList.remove("show");
    backdropHideTimer = null;
  }, 250);
}

function forgetBackdrop() {
  clearTimeout(backdropRestTimer);
  backdropKey = null;
}

function hideHero() {
  forgetBackdrop();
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
