// sources.js - The source lists behind Play: fetched ahead of time and kept 30 minutes.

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
