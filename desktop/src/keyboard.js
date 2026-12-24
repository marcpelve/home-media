// keyboard.js - The focus map: what the arrow keys move between.

// ---- keyboard / focus navigation (10-foot / TV UI) ----
// One item is focused at a time. Arrows move within/between rows, Enter
// activates, Esc goes back, "/" focuses search. A visible .focused ring
// marks the current item.
let focusRows = [];
let focusRow = 0;
let focusCol = 0;
// The page whose highlighted item went away with nothing highlighted in its
// place: Enter does nothing until an arrow key picks what's next to the gap.
// focusRow is then the row that moved up into it.
let focusGap = null;
// Set by a page about to change under a highlight that is out of view: the
// next rebuild keeps the highlight without scrolling to it.
let focusNoScroll = false;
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
  const noScroll = focusNoScroll;
  focusNoScroll = false;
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
  // Under Anime there are two tab rows (the categories, then All / Shows /
  // Movies): each is its own focus row, so Down goes from one to the next.
  const top = [];
  for (const tabRow of app.querySelectorAll(".cat-tabs")) {
    const tabs = [...tabRow.querySelectorAll(".cat-tab")];
    if (tabs.length) top.push(tabs);
  }
  // Drop empty rows so Up from the first populated row reaches the tabs (an
  // empty "Continue Watching" row used to swallow the keypress).
  focusRows = top.concat(rows).concat([...byRow.values()]).filter((r) => r.length > 0);
  if (focusGap && focusGap.isConnected) {
    focusRow = Math.min(focusRow, focusRows.length);
    return;
  }
  focusGap = null;
  // Restore focus to the previous element if it's still in the map; else default.
  let restore = null;
  if (prev) {
    for (let r = 0; r < focusRows.length; r++) {
      const c = focusRows[r].indexOf(prev);
      if (c !== -1) { restore = [r, c]; break; }
    }
  }
  // A picked tab redraws the page, so the button that had focus is gone:
  // focus its replacement (same row, same value) rather than the first tab.
  if (!restore && prev && prev.classList && prev.classList.contains("cat-tab") && !prev.isConnected) {
    const again = app.querySelector(`.cat-tab[data-level="${prev.dataset.level}"][data-val="${prev.dataset.val}"]`);
    for (let r = 0; again && r < focusRows.length; r++) {
      const c = focusRows[r].indexOf(again);
      if (c !== -1) { restore = [r, c]; break; }
    }
  }
  if (restore && noScroll) {
    [focusRow, focusCol] = restore;
    return;
  }
  focusRow = 0;
  focusCol = 0;
  if (restore) setFocus(restore[0], restore[1]);
  else setFocus(0, 0); // default focus: tabs at the top
}

function setFocus(row, col) {
  if (!focusRows.length) return null;
  if (focusGap) {
    if (row > focusRow) row--; // Down: the row right after the gap
    focusGap = null;
  }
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

function currentFocus() { return focusGap ? null : (focusRows[focusRow] || [])[focusCol] || null; }

// For a page about to remove the highlighted item, when the default (the
// first item on the page) would be the wrong thing to press next.
function leaveFocusGap(page) { focusGap = page; }

// Move focus to a card when the mouse hovers it, so keyboard nav picks up
// from there. Looks the card up in the focus map and calls setFocus.
function focusFromHover(cardEl) {
  for (let r = 0; r < focusRows.length; r++) {
    const c = focusRows[r].indexOf(cardEl);
    if (c !== -1) { focusGap = null; setFocus(r, c); return; } // a place, not a step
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
