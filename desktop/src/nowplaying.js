// nowplaying.js - The Now Playing screen.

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
  if (season != null) {
    const shown = shownSE(d, season, episode);
    wrap.appendChild(el("div", "muted", `Season ${shown.season}, Episode ${shown.episode}`));
  }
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
