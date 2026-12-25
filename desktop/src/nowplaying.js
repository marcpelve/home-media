// nowplaying.js - The Now Playing screen.

// ---- now playing ----
function fmtTime(sec) {
  if (sec == null) return "-:--";
  sec = Math.floor(sec);
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  return (h ? h + ":" + String(m).padStart(2, "0") : m) + ":" + String(s).padStart(2, "0");
}

// When play next moved on: the show, the episodes it left behind ("s:e") and
// the one it got to. openDetail (detail.js) opens the show's page on that one
// instead of the episode it was opened with. Cleared by the next play.
let playedOn = null;

function renderNowPlaying(d, source, season, episode) {
  playedOn = null;
  progressChanged(); // whatever plays now moves some card's progress
  stopPlayPoll();
  hideHero();
  nowPlaying = { title_id: d.id, type: d._type, season, episode };
  app.innerHTML = "";
  const wrap = el("div", "nowplaying");
  wrap.appendChild(el("div", "np-title", d.title || d.name || "Now playing"));
  const epLine = el("div", "muted");
  const srcLine = el("div", "muted");
  function showEpisode(s, e, src) {
    if (s != null) {
      const shown = shownSE(d, s, e);
      epLine.textContent = `Season ${shown.season}, Episode ${shown.episode}`;
    }
    srcLine.textContent = [src.quality || "", src.size != null ? src.size + " GB" : "", src.provider || ""].filter(Boolean).join(" \u00b7 ");
  }
  showEpisode(season, episode, source || {});
  if (season != null) wrap.appendChild(epLine);
  wrap.appendChild(srcLine);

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
  // The next episode (backend/app/play_next.py): shown once there is one.
  // In the page only then: the arrow keys count hidden buttons too.
  const nextBtn = el("button", "btn np-next", "Next episode");
  wrap.appendChild(controls);
  const nextNote = el("p", "muted np-next-note");
  wrap.appendChild(nextNote);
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

  nextBtn.addEventListener("click", async () => {
    nextBtn.disabled = true;
    nextNote.textContent = "Getting the next episode\u2026";
    try {
      await api("/play/next", { method: "POST" });
    } catch (e) {
      nextBtn.disabled = false;
      nextNote.textContent = "Couldn't start the next episode: " + e.message;
    }
  });

  // The backend went on to another episode of this show (its countdown, a
  // press in mpv, or the button here): follow it.
  function follow(p) {
    const now = p.playing_now;
    if (now && nowPlaying && now.title_id === nowPlaying.title_id
        && (now.season !== nowPlaying.season || now.episode !== nowPlaying.episode)) {
      const left = playedOn ? playedOn.left : new Set();
      left.add(nowPlaying.season + ":" + nowPlaying.episode);
      playedOn = { id: d.id, type: d._type, left, season: now.season, episode: now.episode };
      nowPlaying = { ...nowPlaying, season: now.season, episode: now.episode };
      progressChanged();
      showEpisode(now.season, now.episode, p.source || {});
      nextNote.textContent = "";
      // Back and forward come to what plays now, not to the first episode.
      if (history.state && history.state.view === "nowplaying") {
        history.replaceState({ ...history.state, params: { ...history.state.params,
          season: now.season, episode: now.episode, source: p.source || {} } }, "", "");
      }
    }
    const next = p.next;
    const show = !!(next && next.label);
    if (show !== nextBtn.isConnected) {
      if (show) controls.appendChild(nextBtn);
      else nextBtn.remove();
    }
    nextBtn.disabled = !!(next && next.starting);
    if (next && next.label) nextBtn.textContent = `Next episode (${next.label})`;
    if (next && next.starting) nextNote.textContent = next.label ? `Starting ${next.label}\u2026` : "";
    else if (next && next.error) nextNote.textContent = `Couldn't get ${next.label || "the next episode"}: ${next.error}`;
  }

  function showPlayError(msg) {
    // A file that never started (mpv went idle after a failed load). Say so
    // instead of silently going back, and wait for the user.
    stopPlayPoll();
    nowPlaying = null;
    bar.remove();
    times.remove();
    nextBtn.remove();
    nextNote.remove();
    wrap.insertBefore(el("p", "np-error", msg), controls);
    quitBtn.textContent = "Back";
    quitBtn.className = "btn";
    quitBtn.focus();
  }

  const poll = setInterval(async () => {
    try {
      const p = await api("/play/position");
      // Left meanwhile. After the backend was away, several answers come at
      // once, and each would go back a page.
      if (playPollTimer !== poll) return;
      if (p.error) { showPlayError(p.error); return; }
      if (!p.playing || p.ended) {
        // Finished by itself, or mpv was closed with its own keys (q, or
        // its window's X): the backend already saved. Leave like Stop.
        stopPlayPoll();
        nowPlaying = null;
        navBack();
        return;
      }
      follow(p);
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
  playPollTimer = poll;
}
