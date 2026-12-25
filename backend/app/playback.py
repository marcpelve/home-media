"""Playback watcher: saves watch progress from the backend while mpv plays.

Started by POST /play when the request names the title (routers/play.py).
Progress used to be saved only by the Now Playing screen's poll, which every
other screen stops, so browsing during playback stopped all saving, and an
episode that finished by itself never left Now Playing (mpv runs with --idle,
so its process outlives the file and looked "still playing").

One PlaybackWatcher lives on app.state. Each play starts a session with its
own daemon thread that polls mpv every POLL_S seconds through
MpvClient.read_state() (mpv only hands events over while a command waits for
a reply, so a poll is how end-file arrives). It saves:
- every SAVE_EVERY_S seconds of movement,
- when playback pauses,
- when the file ends (end-file eof, or mpv goes idle after playing),
- when mpv's process exits (closed with q or the window's X),
- when the session is ended by a new play or by /play/quit.
Watched = COMPLETE_FRACTION of the duration, as before, or moving on to the
next episode (app/play_next.py, which gets a call on every poll). In between
the two episodes state() stays "playing", so Now Playing waits for the next. The Now Playing
screen only reads state() through /play/position; it no longer saves.

When saving fails SAVE_FAILS_BEFORE_NOTICE times in a row, mpv says so over the
video, once per file: the app's own page is behind it, in fullscreen.
"""

from __future__ import annotations

import logging
import shutil
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from app import hdr_lowspec, watch
from app.mpv import MpvClient, MpvError
from app.sync import push_key_for

log = logging.getLogger("app.playback")

POLL_S = 2.0
# While play next's buttons are up, so a press is answered at once.
QUICK_POLL_S = 0.25
# hdr_lowspec.FallbackWatch counts normal polls (a little early is fine).
LATE_CHECK_S = POLL_S * 0.9
SAVE_EVERY_S = 10.0
# Once can be a moment's lock; it is tried again on the next poll.
SAVE_FAILS_BEFORE_NOTICE = 2
NOTICE_MS = 10_000
# Less free than this: that's why. SQLite's own error is often another one.
DISK_FULL_BYTES = 16 * 1024 ** 2
COMPLETE_FRACTION = 0.90
# Playing something already watched (it starts from the beginning) turns it
# back into "in progress" once this much has played, so a rewatch stopped
# halfway resumes there and shows its own progress (the user, 2026-12-09).
# Opening it for a moment to check a scene doesn't un-watch it.
REWATCH_RESET_MS = 120_000
# A file that never starts playing: mpv goes back to idle after a failed
# load. Before giving up on a silent load (no end-file error seen), wait this
# long, since slow remote streams can take a while to open.
LOAD_GIVE_UP_S = 45.0


@dataclass(frozen=True)
class PlaybackSession:
    title_id: int
    type: str | None = None
    season: int | None = None
    episode: int | None = None


class PlaybackWatcher:
    def __init__(
        self,
        client: MpvClient,
        db_path,
        get_pusher: Callable[[], object | None] = lambda: None,
        poll_s: float = POLL_S,
        save_every_s: float = SAVE_EVERY_S,
        load_give_up_s: float = LOAD_GIVE_UP_S,
        hdr=None,
        play_next=None,
    ) -> None:
        self._client = client
        self._db_path = db_path
        self._get_pusher = get_pusher
        self._poll_s = poll_s
        self._save_every_s = save_every_s
        self._load_give_up_s = load_give_up_s
        self._lock = threading.RLock()
        self._session: PlaybackSession | None = None
        self._thread: threading.Thread | None = None
        self._stop_evt: threading.Event | None = None
        self._state: dict = self._blank_state()
        self._seen_playing = False
        self._last_pos: dict | None = None   # last {time_pos, duration}
        self._last_saved_pos: float | None = None
        self._save_fails = 0  # in a row
        self._save_notice_shown = False
        self._paused = False
        self._started_at = 0.0
        # HdrSwitcher (app/hdr.py) or None: switches the display to HDR for
        # an HDR file once it plays, and back when the session ends.
        self._hdr = hdr
        self._hdr_checked = False
        self._slang: list[str] = []
        self._display: str | None = None
        self._rewatch = False
        self._subs_checked = True
        self._hdr_tries = 0
        # Low spec HDR (app/hdr_lowspec.py): whether the setting is on, and
        # once it applies to this file, the late-frame watch that falls
        # back to video-sync=audio.
        self._low_spec = False
        self._fallback = None
        self._late_checked_at = 0.0
        # PlayNext or None (main.py sets it: each needs the other). _handover: this episode is over and it is starting
        # the next one (there's no session, and HDR stays on for it).
        self.play_next = play_next
        self._handover = False
        # SkipIntro (app/skip_intro.py) or None; main.py sets it.
        self.skip_intro = None

    @staticmethod
    def _blank_state() -> dict:
        return {"playing": False, "ended": False, "error": None,
                "time_pos": None, "duration": None, "pause": None}

    # -- public ----------------------------------------------------------

    @property
    def active(self) -> bool:
        with self._lock:
            return self._session is not None

    @property
    def session(self) -> PlaybackSession | None:
        with self._lock:
            return self._session

    def save_now(self) -> None:
        """Save the playing title's position now (POST /play/progress)."""
        with self._lock:
            if self._session is not None:
                self._read_once(self._session)
                self._save(self._session)

    def state(self) -> dict:
        """What Now Playing shows. Never touches the mpv pipe."""
        with self._lock:
            return dict(self._state)

    def start(self, session: PlaybackSession, hdr_checked: bool = False,
              slang: list[str] | None = None, display: str | None = None,
              low_spec: bool = False, low_spec_applied: bool = False) -> None:
        """Begin watching *session*; ends (and saves) any running one first.

        Call it after the new file has been handed to mpv: the previous
        session must be ended *before* loadfile (see end()), or its final
        save would read the new file's position. hdr_checked: /play already
        handed this file to the HDR switcher before unpausing it, so the
        watcher doesn't check again (it still switches back at the end).
        slang: the subtitle languages, for the one-time "full subtitles over
        Signs & Songs" choice once the file plays (_check_subs).
        display: the monitor mpv plays on (display.app_monitor), for the
        HDR check; mpv's display-names is the fallback.
        low_spec: the "Low spec" HDR setting is on (the watcher's own HDR
        check applies it when /play couldn't decide); low_spec_applied:
        /play already applied it, so the late-frame watch starts now.
        """
        with self._lock:
            if self._handover:
                self._handover = False  # the next episode; nothing to end
        self.end(save=True)
        with self._lock:
            self._session = session
            self._state = self._blank_state()
            self._state["playing"] = True
            self._seen_playing = False
            self._last_pos = None
            self._last_saved_pos = None
            self._save_fails = 0
            self._save_notice_shown = False
            self._paused = False
            self._started_at = time.monotonic()
            self._hdr_checked = hdr_checked
            self._hdr_tries = 0
            self._low_spec = low_spec
            self._fallback = hdr_lowspec.FallbackWatch() if low_spec_applied else None
            self._slang = list(slang or [])
            self._display = display
            self._rewatch = self._was_watched(session)
            self._subs_checked = not self._slang
            if self.play_next is not None:
                self.play_next.on_start(session)
            if self.skip_intro is not None:
                self.skip_intro.on_start(session)
            stop_evt = threading.Event()
            self._stop_evt = stop_evt
            self._thread = threading.Thread(
                target=self._run, args=(session, stop_evt),
                name="playback-watcher", daemon=True)
            self._thread.start()
        log.info("watching %s", _describe(session))

    def end(self, save: bool = True) -> None:
        """Stop watching; with *save*, store the last position first."""
        with self._lock:
            session = self._session
            if session is None:
                if self._handover:  # stopped between two episodes
                    if self.play_next is not None:
                        # Its own cancel() may have come too early: before
                        # the tick that started the hand-over was done.
                        self.play_next.cancel()
                    self._end_handover()
                return
            if save:
                self._read_once(session)  # freshest position, if mpv is up
                self._save(session, final=True)
            self._finish(session, playing=False)

    def handover_failed(self, error: str) -> None:
        """The next episode didn't start (PlayNext)."""
        with self._lock:
            if self._handover:
                self._end_handover(ended=True, error=error)

    def _end_handover(self, ended: bool = False, error: str | None = None) -> None:
        self._handover = False
        self._state.update(playing=False, ended=ended, error=error)
        if self._hdr is not None:
            self._hdr.restore()

    # -- internals -------------------------------------------------------

    def _run(self, session: PlaybackSession, stop_evt: threading.Event) -> None:
        while not stop_evt.wait(self._wait_s()):
            try:
                with self._lock:
                    if self._session is not session:
                        return
                    self._tick(session)
            except Exception:  # never let the thread die silently
                log.exception("playback watcher error for %s", _describe(session))

    def _wait_s(self) -> float:
        quick = self.play_next is not None and self.play_next.quick
        return min(self._poll_s, QUICK_POLL_S) if quick else self._poll_s

    def _advance(self, session: PlaybackSession) -> None:
        """This episode is done and the next one starts."""
        self._save(session, final=True, watched=True)
        self._finish(session, playing=True, handover=True)
        self.play_next.start_next()

    def _read_once(self, session: PlaybackSession) -> dict | None:
        """Read mpv state into self._state; None when mpv can't be asked."""
        if not self._client.is_alive():
            return None
        try:
            st = self._client.read_state()
        except MpvError:
            return None
        tp, dur = st.get("time_pos"), st.get("duration")
        if tp is not None:
            self._seen_playing = True
            self._last_pos = {"time_pos": tp, "duration": dur}
            self._state.update(time_pos=tp, duration=dur, pause=st.get("pause"))
        return st

    def _tick(self, session: PlaybackSession) -> None:
        st = self._read_once(session)
        if st is None:
            # mpv's process is gone (closed with q or its window's X): save
            # what was last seen and leave Now Playing.
            if not self._client.is_alive():
                self._save(session, final=True)
                self._finish(session, playing=False)
            return
        events = st.get("events") or []
        end_reasons = [e.get("reason") for e in events if e.get("event") == "end-file"]
        if self._seen_playing and ("eof" in end_reasons or st.get("idle")):
            if "eof" in end_reasons:
                self._take_end_position(events)
            pos = self._last_pos or {}
            if self.play_next is not None and self.play_next.on_eof(
                    pos.get("time_pos"), pos.get("duration")):
                self._advance(session)
                return
            self._save(session, final=True)
            self._finish(session, playing=False, ended=True)
            return
        if not self._seen_playing:
            failed = "error" in end_reasons
            slow = (st.get("idle") and
                    time.monotonic() - self._started_at > self._load_give_up_s)
            if failed or slow:
                log.warning("couldn't play %s (%s)", _describe(session),
                            "load error" if failed else "never started")
                self._finish(session, playing=False, ended=True,
                             error="Couldn't play this file")
            return
        self._check_hdr()
        self._check_late_frames(st)
        self._check_subs()
        paused = bool(st.get("pause"))
        if paused and not self._paused:
            self._save(session)
        self._paused = paused
        tp = (self._last_pos or {}).get("time_pos")
        if tp is not None and (self._last_saved_pos is None
                               or abs(tp - self._last_saved_pos) >= self._save_every_s):
            self._save(session)
        if self.skip_intro is not None and self.skip_intro.on_tick(st) and self.play_next:
            self.play_next.someone_is_there()
        if self.play_next is not None and self.play_next.on_tick(st):
            self._advance(session)

    def _take_end_position(self, events: list[dict]) -> None:
        """Where the file really ended (home_media.lua, hm-ended), sent just
        before its end-file. The last poll was up to 2 s earlier: before a
        jump to the end, for one."""
        said = None
        for e in events:
            args = e.get("args") or []
            if e.get("event") == "client-message" and args[:1] == ["hm-ended"]:
                said = args[1] if len(args) > 1 else None
            elif e.get("event") == "end-file" and e.get("reason") == "eof":
                break
        try:
            tp = float(said)
        except (TypeError, ValueError):
            return
        if self._last_pos is not None:
            self._last_pos = {**self._last_pos, "time_pos": tp}

    def _check_subs(self) -> None:
        """Once per session, after the first frame: full subtitles rather
        than a "Signs & Songs" track when the audio isn't in the subtitle
        language (MpvClient.choose_full_subtitles). Never breaks tracking."""
        if self._subs_checked:
            return
        self._subs_checked = True
        try:
            changed = self._client.choose_full_subtitles(self._slang)
            if changed:
                log.info("subtitles: %s", changed)
        except Exception as e:
            log.info("subtitles: kept mpv's choice (%s)", type(e).__name__)

    def _check_hdr(self) -> None:
        """Once per session, after the first frame: hand the video's transfer
        and mpv's display to the HDR switcher. video-params can lag the first
        position by a poll or two, so a few tries. The transfer is read from
        the whole video-params map (its key is "gamma"; "transfer" is
        accepted too), and the display separately, so one missing property
        can't hide the other. Every outcome is logged."""
        if self._hdr is None or self._hdr_checked:
            return
        self._hdr_tries += 1
        transfer = names = None
        try:
            params = self._client.get_property("video-params") or {}
            transfer = params.get("gamma") or params.get("transfer")
        except MpvError as e:
            params = {"error": str(e)}
        try:
            names = self._client.get_property("display-names") or []
        except MpvError:
            names = []
        if transfer is None and self._hdr_tries < 5:
            return
        self._hdr_checked = True
        display = self._display or (names[0] if names else None)
        if transfer is None:
            log.info("hdr: mpv reported no transfer for this video (video-params keys: %s)",
                     sorted(params)[:20] if isinstance(params, dict) else params)
        try:
            switched = self._hdr.video_loaded(transfer, display)
        except Exception as e:  # never let HDR break progress tracking
            log.warning("hdr check failed: %s", e)
            return
        # /play couldn't decide before the start: low spec now, mid-film
        # (a moment of black), rather than a whole film that stutters.
        if self._low_spec and hdr_lowspec.maybe_apply(
                self._client, self._hdr, transfer, display, switched):
            self._fallback = hdr_lowspec.FallbackWatch()

    def _check_late_frames(self, st: dict) -> None:
        """Low spec only: fall back to video-sync=audio for the rest of the
        file once frames keep coming late (hdr_lowspec.FallbackWatch, which
        ignores pauses, seeks and the start). Two property reads per poll,
        and only while low spec is on."""
        fb = self._fallback
        if fb is None or fb.done:
            return
        # It counts polls of POLL_S. While a button is up they come 8 times
        # as often, and one short hitch would look like a long one.
        now = time.monotonic()
        if now - self._late_checked_at < LATE_CHECK_S:
            return
        self._late_checked_at = now
        late = hdr_lowspec.late_frames(self._client)
        if late is not None and fb.update(late, paused=bool(st.get("pause")),
                                          time_pos=st.get("time_pos")):
            hdr_lowspec.fall_back(self._client, fb.summary())

    def _was_watched(self, session: PlaybackSession) -> bool:
        try:
            row = watch.get_progress(self._db_path, session.title_id, session.season,
                                     session.episode, session.type)
        except Exception:
            return False
        return bool(row and row.get("completed"))

    def _save(self, session: PlaybackSession, final: bool = False,
              watched: bool = False) -> None:
        pos = self._last_pos
        if not pos or pos.get("time_pos") is None:
            if final:
                log.info("session end %s: closed before a position was read", _describe(session))
            return  # nothing played: don't overwrite a saved resume point
        position_ms = int(pos["time_pos"] * 1000)
        duration_ms = int((pos.get("duration") or 0) * 1000)
        # Unknown duration (a stalled stream): never mark watched.
        # watched: moved on to the next episode, wherever the credits began.
        completed = watched or (duration_ms > 0
                                and position_ms >= COMPLETE_FRACTION * duration_ms)
        restart = self._rewatch and not completed and position_ms >= REWATCH_RESET_MS
        try:
            row = watch.upsert_progress(
                self._db_path, session.title_id, position_ms, duration_ms,
                completed=completed, season=session.season,
                episode=session.episode, media_type=session.type, restart=restart,
            )
        except Exception as e:
            log.warning("saving progress for %s failed: %s", _describe(session), e)
            self._save_fails += 1
            if self._save_fails >= SAVE_FAILS_BEFORE_NOTICE and not final:
                self._notice_unsaved()
            return
        self._save_fails = 0
        if restart:
            self._rewatch = False
            log.info("rewatch: %s is in progress again", _describe(session))
        self._last_saved_pos = pos["time_pos"]
        log.debug("saved %s pos=%.0fs/%.0fs", _describe(session),
                  pos["time_pos"], pos.get("duration") or 0)
        if final:
            log.info("session end %s at %.0fs/%.0fs%s", _describe(session),
                     pos["time_pos"], pos.get("duration") or 0,
                     " (watched)" if completed else "")
        pusher = self._get_pusher()
        if pusher is not None:
            try:
                key = push_key_for(self._db_path, session.title_id, row.get("type"))
                if key:
                    pusher.schedule(key)
            except Exception as e:
                log.warning("scheduling the push for %s failed: %s",
                            _describe(session), e)

    def _notice_unsaved(self) -> None:
        if self._save_notice_shown:
            return
        try:
            full = shutil.disk_usage(Path(self._db_path).parent).free < DISK_FULL_BYTES
        except OSError:
            full = False
        text = "Home Media can't save how far you are" + (
            ": the disk is full." if full else " right now.")
        try:
            self._client.command(["show-text", text, NOTICE_MS])
            self._save_notice_shown = True
        except MpvError as e:
            log.warning("the notice about saving didn't reach mpv: %s", e)

    def _finish(self, session: PlaybackSession, playing: bool,
                ended: bool = False, error: str | None = None,
                handover: bool = False) -> None:
        if self._session is not session:
            return
        self._session = None
        self._handover = handover
        if self._stop_evt is not None:
            self._stop_evt.set()
        self._state.update(playing=playing, ended=ended, error=error)
        if handover:
            return  # HDR stays on: the next file decides (HdrSwitcher.video_loaded)
        if self.play_next is not None:
            self.play_next.on_end()
        if self._hdr is not None:
            self._hdr.restore()  # only undoes a switch this app made


def _describe(s: PlaybackSession) -> str:
    if s.episode is not None:
        return f"{s.type or '?'}:{s.title_id} S{s.season}E{s.episode}"
    return f"{s.type or '?'}:{s.title_id}"
