// search.js - Search.

async function renderSearch(q, category, sub) {
  const gen = viewGen;
  stopPlayPoll();
  hideHero();
  if (!category) {
    const saved = savedTabs("search");
    category = saved.cat;
    sub = saved.sub;
    if (history.state && history.state.view === "search") {
      history.replaceState({ ...history.state, params: { ...(history.state.params || {}), category, sub } }, "", "");
    }
  }
  sub = sub || "all";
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
  if (gen !== viewGen) return;
  renderSearchGrid(q, res, category, sub);
}

function renderSearchGrid(q, res, category, sub) {
  sub = sub || "all";
  app.innerHTML = "";
  app.appendChild(catTabsEl("search", category, sub, (cat, s) => {
    history.replaceState({ view: "search", params: { query: q, category: cat, sub: s }, scroll: 0 }, "", "");
    renderSearchGrid(q, res, cat, s);
  }));
  const all = [
    ...(res.movie || []).map((m) => ({ ...m, type: "movie", anime: tmdbIsAnime(m) })),
    ...(res.tv || []).map((t) => ({ ...t, type: "tv", anime: tmdbIsAnime(t) })),
  ];
  const items = filterByCat(all, category, sub);
  if (!items.length) {
    const where = category === "all" ? "" : " under this tab";
    app.appendChild(el("p", "muted", `No results for "${q}"${where}.`));
    return;
  }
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
      const sub = (st.params && st.params.sub) || "all";
      history.replaceState({ view: "search", params: { query: q, category: cat, sub }, scroll: 0 }, "", "");
      renderSearch(q, cat, sub);
      updateBackButton();
    } else {
      // No category: a new search opens on the tab last picked there.
      navPush("search", { query: q });
    }
  }, 300);
});
