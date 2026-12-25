// menus.js - The context menu and what's in it for a card.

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
    // Only the watched item needs TMDB: without it (offline, no key yet) the
    // rest of the menu still works.
    const [d, wm] = await Promise.all([
      titleDetails(item.id, "tv").catch((e) => { console.warn("[menu] no TMDB details:", e); return null; }),
      fetchWatchedMap(item.id),
    ]);
    if (inContinue && item.season != null && item.episode != null) {
      const se = { season: item.display_season ?? item.season, episode: item.display_episode ?? item.episode };
      items.push({ label: `Play S${se.season} E${se.episode}`, action: () => open(true) }, choose, download);
    }
    const done = !!d && showAllWatched(d, wm);
    items.push(
      { label: "Open details", action: () => open(false) },
      { separator: true },
      {
        label: done ? "Unmark show watched" : "Mark show watched",
        disabled: !d || !airedSeasons(d).length,
        action: async () => {
          if (done && !confirmUnmark(d.name || "this show", watchedCount(wm))) return;
          await setShowWatched(d, wm, !done);
          await refreshContinueWatching();
        },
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

// Re-fetch the Continue Watching row and change what differs (Home only). The
// cards that stay are left alone, so the highlight stays on its card and in
// its place on the screen: Enter must not open another title because the row
// moved. If its card went, the highlight goes to the one next to it.
// With addIfMissing (new data that the user didn't ask for), a row that
// wasn't there yet is added at the top of Home.
async function refreshContinueWatching(addIfMissing = false, follow = true) {
  const findRow = () => [...app.querySelectorAll(".row")]
    .find((r) => (r.querySelector("h2") || {}).textContent === "Continue Watching");
  if (!findRow() && !addIfMissing) return;
  let watch;
  try { watch = await api("/watch"); } catch (e) { return; }
  if (follow) followSavedAnswers(watch);
  if (!history.state || history.state.view !== "home") return;
  continueStale = false;
  const all = continueItems(watch);
  keepContinueItems(all);
  const hp = history.state.params || {};
  const items = filterByCat(all, hp.category || "all", hp.sub);
  const row = findRow(); // now: another tab may have been picked meanwhile
  const cur = currentFocus();
  const idx = row ? [...row.querySelectorAll(".card")].indexOf(cur) : -1;
  const before = cur && cur.getBoundingClientRect();
  if (row && items.length) {
    if (!updateCards(row.querySelector(".cards"), items)) return;
  } else if (row) {
    row.remove();
  } else {
    const first = app.querySelector(".row");
    const fresh = first && makeRow("Continue Watching", items, { withProgress: true });
    if (!fresh) return;
    first.before(fresh);
  }
  if (cur && cur.isConnected) {
    focusNoScroll = true;
    const after = cur.getBoundingClientRect();
    if (idx !== -1) cur.parentElement.scrollLeft += after.left - before.left;
    window.scrollBy(0, after.top - before.top);
    // As in setFocus: a card that slid under a resting mouse isn't hovered.
    scrollLockUntil = Date.now() + 120;
    pointerMoved = false;
  } else if (idx !== -1 && items.length) {
    setTimeout(() => {
      const now = [...row.querySelectorAll(".card")];
      const c = now[Math.min(idx, now.length - 1)];
      if (c) focusFromHover(c);
    }, 0);
  }
}

// Make a row's cards show `items`, keeping the cards of titles already there.
// Returns whether anything on the page changed.
function updateCards(box, items) {
  let changed = false;
  const wanted = new Set(items.map(statusKey));
  const have = new Map();
  for (const c of [...box.children]) {
    if (wanted.has(statusKey(c._item))) have.set(statusKey(c._item), c);
    else { c.remove(); changed = true; }
  }
  let at = box.firstElementChild;
  for (const it of items) {
    let c = have.get(statusKey(it));
    if (c) {
      Object.assign(c._item, it); // its click and menu read the episode from this
      const title = c.querySelector(".title");
      if (title.textContent !== (it.title || "")) { title.textContent = it.title || ""; changed = true; }
    } else {
      c = makeCard(it, { withProgress: true });
    }
    if (c === at) { at = at.nextElementSibling; continue; }
    box.insertBefore(c, at);
    changed = true;
  }
  return changed;
}
