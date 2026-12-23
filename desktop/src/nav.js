// nav.js - Screens, the back stack and the top bar's buttons.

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

// Which screen is open, as a number that goes up with every change. A screen
// that waits for data takes it first and draws only if it's still the same:
// otherwise a slow answer replaced the screen you had moved on to.
let viewGen = 0;

function renderView(view, params) {
  viewGen++;
  if (sourcePrefetchTimer) { clearTimeout(sourcePrefetchTimer); sourcePrefetchTimer = null; }
  if (view !== "detail") abortStalePrefetch(null);
  if (view === "search") return renderSearch(params.query, params.category, params.sub);
  if (view === "detail") {
    if ((params.autoplay || params.pick) && history.state && history.state.view === "detail") {
      // One-shot: going back to this entry must not start playback (or
      // open the source list) again.
      history.replaceState({ ...history.state, params: { ...params, autoplay: false, pick: false } }, "", "");
    }
    return openDetail(params.id, params.type, params.season, params.episode, params.autoplay, params.pick);
  }
  if (view === "settings") return renderSettings(params);
  if (view === "library") return renderLibrary(params && params.category, params && params.sub);
  if (view === "librarytitle") return openLibraryTitle(params.id, params.type);
  if (view === "downloads") return renderDownloads();
  if (view === "nowplaying") {
    // Fall back to the id/type from the navigation so progress still saves
    // (with the right title) even if the detail cache has no entry.
    const key = detailKey(params.id, params.type);
    const d = cacheGet(key) || localTitles.get(key) || { id: params.id, _type: params.type };
    renderNowPlaying(d, params.source, params.season, params.episode);
    return;
  }
  return renderHome(params && params.category, params && params.sub);
}

function navPush(view, params) {
  if (view === "home") { viewGen++; renderHome(params && params.category, params && params.sub); updateBackButton(); return; }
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
    const hp = history.state.params || {};
    history.replaceState({
      view: "home",
      params: { category: hp.category || "all", sub: hp.sub || "all" },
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
    viewGen++;
    renderHome();
  } else {
    window.scrollTo(0, 0);
  }
  updateBackButton();
}

window.addEventListener("popstate", (e) => {
  const s = e.state;
  if (!s || s.view === "home") {
    viewGen++;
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
      renderHome(s && s.params && s.params.category, s && s.params && s.params.sub);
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
// quit.js loads later, so not a direct reference.
document.getElementById("power").addEventListener("click", () => exitAndSync());
