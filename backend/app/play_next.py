"""Play next (v0.5.0): the next episode, offered over the video.

The playback watcher (app/playback.py) calls in on every poll of an episode;
this decides what to show, and mpv_scripts/home_media.lua shows it:

1. As the episode starts: which one is next (TMDB's next aired episode; none
   after the last one, for specials and for movies).
2. PREPARE_AT of the way through, or a minute before the credits: get it
   ready, so it starts at once. A downloaded file if there is one, else the
   source list and Torbox, like one-click Play (cached first, MAX_TRIES).
3. From BUTTON_AT to the end: a Play next button that shows only while the
   mouse moves, as often as it does. It can be too early for the episode, so
   it never comes up by itself (the user's choice, 2026-12-24).
4. The countdown, COUNTDOWN_S long, at the credits chapter if the file has
   one. Without one, over the last seconds: nothing says where the credits
   start, and too early would cut the episode off. The same when something
   follows the credits (a scene after an anime's ending).
5. Countdown over, or the file ended: the next one plays, marked watched as
   with a press. After ASK_AFTER episodes in a row that nobody touched, it
   asks "Still watching?" and waits.

"Cancel" stops the countdown for this episode; the mouse button stays. With
auto-play off (Settings > Playback) the buttons come without a countdown.

Threads: on_tick/on_eof run on the watcher's thread, under its lock, so they
never wait. Finding sources is async code: it runs on the app's event loop.
Starting the next file takes seconds, so it gets a thread of its own.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable

from app.mpv import MpvError

log = logging.getLogger("app.play")

PREPARE_AT = 0.80
BUTTON_AT = 0.88
# Ready at least this long before the button is due.
PREPARE_LEAD_S = 60.0
COUNTDOWN_S = 10
# Without a credits chapter the countdown starts this long before the end.
END_LEAD_S = 12.0
ASK_AFTER = 2
MAX_TRIES = 3
# How long a file that ended waits for a next episode still being prepared
# (someone skipped to the end).
EOF_WAIT_S = 20.0
# A file that stops with more than this left didn't get to its end.
EOF_LEFT_S = 30.0
# A link this old may have expired (paused for hours near the end).
LINK_GOOD_S = 2 * 3600.0

_CREDITS = re.compile(r"\b(credits?|outro|ending|closing|ed)\b", re.I)
_NOT_CREDITS = re.compile(r"\b(opening|intro|op)\b", re.I)
# Some files mark both ends: "Ending Start" and "Ending End". What follows the
# second is a chapter of its own.
_CREDITS_END = re.compile(r"\b(credits?|outro|ending|closing|ed)\W+end\W*$", re.I)
_PREVIEW = re.compile(r"\b(preview|next|trailer|teaser)\b", re.I)
# "Post-Credits Scene": a scene, not credits.
_SCENE = re.compile(r"\b(?:post|mid|after)\W*(?:end\W*)?credits?\b|\bscene\b", re.I)
# A chapter after the credits shorter than this isn't a scene.
_SCENE_S = 20.0


@dataclass(frozen=True)
class NextEpisode:
    title_id: int
    season: int      # TMDB's numbers
    episode: int
    label: str       # as shown: "S2 E4" (an anime's real season)


@dataclass(frozen=True)
class Prepared:
    """What to hand to /play: a stream link or a file, and where it's from."""
    target: str
    source: dict     # for Now Playing: {"quality", "size", "provider"}


def _is_credits(title: str) -> bool:
    return bool(_CREDITS.search(title)) and not (
        _NOT_CREDITS.search(title) or _CREDITS_END.search(title) or _SCENE.search(title))


def offer_times(chapters: list[dict] | None, duration: float) -> tuple[float, float]:
    """(from when the mouse brings up the button, when to start the
    countdown), in seconds."""
    end = max(0.0, duration - END_LEAD_S)
    chapters = [c for c in chapters or [] if isinstance(c.get("time"), (int, float))]
    for i, c in enumerate(chapters):
        title = c.get("title") or ""
        # An opening's credits come early; the end's are in the last third.
        if c["time"] < 0.66 * duration or c["time"] > end:
            continue
        if not _is_credits(title):
            continue
        for j in range(i + 1, len(chapters)):
            until = chapters[j + 1]["time"] if j + 1 < len(chapters) else duration
            after = chapters[j].get("title") or ""
            if (until - chapters[j]["time"] >= _SCENE_S
                    and not _PREVIEW.search(after) and not _is_credits(after)):
                break  # a scene after these credits: don't skip it
        else:
            return min(BUTTON_AT * duration, c["time"]), c["time"]
        # There may be more credits after that scene.
    return min(BUTTON_AT * duration, end), end


@dataclass
class _Run:
    """One episode being watched."""
    session: object
    next: NextEpisode | None = None
    planning: object | None = None     # Future -> NextEpisode | None
    preparing: object | None = None    # Future -> Prepared (or raises)
    prepared: Prepared | None = None
    prepared_at: float = 0.0
    error: str | None = None
    times: tuple[float, float] | None = None
    offer: str | None = None           # None | "countdown" | "ask"
    offer_id: int = 0
    button_id: int = 0                 # the mouse button's; 0: not there
    dismissed: bool = False
    asked_for: bool = False            # a press: as soon as it's ready
    cancelled: threading.Event = field(default_factory=threading.Event)


class PlayNext:
    """plan(session) -> NextEpisode | None and prepare(next) -> Prepared are
    coroutines; play(next, prepared, cancelled) starts the file (blocking);
    autoplay() reads the setting. The app's are made in build() below."""

    def __init__(self, client, loop: asyncio.AbstractEventLoop | None,
                 plan: Callable[[object], Awaitable[NextEpisode | None]],
                 prepare: Callable[[NextEpisode], Awaitable[Prepared]],
                 play: Callable[[NextEpisode, Prepared, threading.Event], None],
                 autoplay: Callable[[], bool]) -> None:
        self._client = client
        self._loop = loop
        self._plan, self._prepare, self._play = plan, prepare, play
        self._autoplay = autoplay
        self._ids = itertools.count(1)
        self._run: _Run | None = None
        self._in_a_row = 0      # episodes started by themselves, untouched since
        self._source: dict | None = None  # what's playing now, if we started it
        self._starting: _Run | None = None
        self.watcher = None     # set by main.py; both need each other

    # -- from the watcher (its thread, under its lock) -----------------------

    def on_start(self, session) -> None:
        self._run = _Run(session) if (
            getattr(session, "type", None) == "tv" and session.season
            and session.episode is not None) else None

    def on_end(self) -> None:
        """The session is over (stopped, closed, or another title started)."""
        run, self._run = self._run, None
        if run is not None:
            for f in (run.planning, run.preparing):
                if f is not None and not f.done():
                    f.cancel()

    @property
    def quick(self) -> bool:
        """Poll often: buttons are up, so an answer can come any moment."""
        run = self._run
        return run is not None and (run.offer is not None or run.asked_for
                                    or run.button_id != 0)

    def on_tick(self, st: dict) -> bool:
        """One poll. True: the next episode should start now."""
        run = self._run
        if run is None:
            return False
        answer = self._answer(run, st.get("events") or [])
        tp, duration = st.get("time_pos"), st.get("duration")
        if st.get("pause"):
            self._in_a_row = 0  # someone is there
        if run.planning is None:
            run.planning = self._submit(self._plan(run.session))
        if run.next is None:
            run.next = self._result(run.planning, "finding the next episode")
            if run.next is None:
                if run.planning.done() and run.asked_for:
                    run.asked_for, run.error = False, "There's no next episode yet"
                return False
        if run.prepared is None and run.preparing is not None and run.preparing.done():
            self._take_prepared(run)
        now = time.monotonic()
        if run.prepared is not None and now - run.prepared_at > LINK_GOOD_S:
            run.prepared = run.preparing = None
        if answer == "dismiss":
            run.dismissed, run.offer, run.asked_for = True, None, False
            log.info("play next: dismissed %s", run.next.label)
        elif answer in ("next", "countdown"):
            run.offer = None
            self._in_a_row = self._in_a_row + 1 if answer == "countdown" else 0
            run.asked_for = True
        if run.asked_for:
            if run.prepared is not None:
                return True
            if run.preparing is None:
                run.preparing = self._submit(self._prepare(run.next))
            return False
        if tp is None or not duration:
            return False
        if run.times is None:
            chapters = self._chapters()
            run.times = offer_times(chapters, duration)
            log.info("play next: %s, button from %.0f s, countdown at %.0f s of %.0f s",
                     run.next.label, *run.times, duration)
            if run.times[1] >= duration - END_LEAD_S:
                # Why it isn't at the credits: what the file does say.
                log.info("play next: no credits chapter; the last ones: %s", ", ".join(
                    f"{c.get('title') or '?'} at {c.get('time') or 0:.0f} s"
                    for c in chapters[-3:]) or "none")
        button_at, countdown_at = run.times
        if (run.preparing is None and run.error is None
                and tp >= min(PREPARE_AT * duration, button_at - PREPARE_LEAD_S)):
            run.preparing = self._submit(self._prepare(run.next))
        if tp < countdown_at - 2:
            self._clear(run)  # sought back
        if (tp >= button_at and run.prepared is not None) != (run.button_id != 0):
            self._mouse_button(run, run.button_id == 0)
        if (tp >= countdown_at and run.prepared is not None and run.offer is None
                and not run.dismissed):
            self._offer_end(run, duration - tp)
        return False

    def on_eof(self, time_pos: float | None = None, duration: float | None = None) -> bool:
        """The file ended by itself, last seen at time_pos. True: the next
        one takes over."""
        run = self._run
        if run is None or run.next is None:
            return False
        if run.prepared is None and (run.error or run.preparing is None):
            return False
        if run.asked_for:
            return True  # Next episode was pressed while it was on its way
        if (run.dismissed or run.offer == "ask" or not self._autoplay()
                or self._in_a_row >= ASK_AFTER):
            return False
        # mpv also says "eof" when the connection is lost and what it had
        # loaded has played. That isn't the end: keep the place instead.
        if not time_pos or not duration or time_pos < min(
                duration - EOF_LEFT_S, run.times[1] if run.times else duration):
            log.warning("play next: the file stopped at %.0f s of %.0f s; not going on",
                        time_pos or 0, duration or 0)
            return False
        self._in_a_row += 1
        return True

    def start_next(self) -> None:
        """After on_tick/on_eof said so and the watcher let go of the file."""
        run, self._run = self._run, None
        self._starting = run
        threading.Thread(target=self._switch, args=(run,), name="play-next",
                         daemon=True).start()

    # -- from the API ----------------------------------------------------------

    def press(self) -> bool:
        """Now Playing's Next episode. False when nothing is playing that has
        a next one."""
        run = self._run
        if run is None or (run.next is None and run.planning is not None
                           and run.planning.done()):
            return False
        self._in_a_row = 0
        run.error = None
        done = run.preparing
        if run.prepared is None and done is not None and done.done() and (
                done.cancelled() or done.exception()):
            run.preparing = None  # failed before: try again
        run.asked_for = True
        return True

    def cancel(self) -> None:
        """The user started or stopped something: whatever is on its way
        doesn't start, and the count of untouched episodes begins again."""
        self._in_a_row = 0
        self._source = None
        run = self._starting
        if run is not None:
            run.cancelled.set()

    def someone_is_there(self) -> None:
        """A button was used: "Still watching?" starts counting again."""
        self._in_a_row = 0

    def info(self) -> dict:
        """For GET /play/position."""
        run = self._run
        out: dict = {"source": self._source, "next": None}
        if run is not None and run.next is not None:
            out["next"] = {"season": run.next.season, "episode": run.next.episode,
                           "label": run.next.label, "starting": run.asked_for,
                           "error": run.error}
        elif self._starting is not None:
            n = self._starting.next
            out["next"] = {"season": n.season, "episode": n.episode, "label": n.label,
                           "starting": True, "error": None}
        elif run is not None and run.error:
            out["next"] = {"season": None, "episode": None, "label": None,
                           "starting": False, "error": run.error}
        return out

    # -- internals ---------------------------------------------------------------

    def _submit(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self._loop)

    @staticmethod
    def _result(future, what: str):
        if not future.done():
            return None
        try:
            return future.result()
        except Exception as e:  # offline, no key, cancelled
            log.info("play next: %s failed (%s)", what, type(e).__name__)
            return None

    def _take_prepared(self, run: _Run) -> None:
        try:
            run.prepared = run.preparing.result()
            run.prepared_at = time.monotonic()
            log.info("play next: %s is ready (%s)", run.next.label,
                     run.prepared.source.get("provider") or run.prepared.source.get("quality"))
        except Exception as e:
            if run.error is None:
                run.error = str(e) or type(e).__name__
                log.warning("play next: couldn't get %s: %s", run.next.label, run.error)
            if run.asked_for:
                run.asked_for = False
                self._send("hm-clear")  # "Starting ..." is still on the video

    def _chapters(self) -> list[dict]:
        try:
            return self._client.get_property("chapter-list") or []
        except MpvError:
            return []

    def _answer(self, run: _Run, events: list[dict]) -> str | None:
        for ev in events:
            args = ev.get("args") or []
            if (ev.get("event") == "client-message" and len(args) == 4
                    and args[0] == "hm-choice"
                    and args[1] in (str(run.offer_id), str(run.button_id))):
                log.info("play next: %s by %s", args[2], args[3])
                if args[2] == "next":
                    return "countdown" if args[3] == "countdown" else "next"
                return "dismiss"
        return None

    def _offer_end(self, run: _Run, left_s: float) -> None:
        caption = f"Next: {run.next.label}"
        if self._autoplay() and self._in_a_row >= ASK_AFTER:
            self._offer(run, "ask", {"caption": f"Still watching? {caption}",
                                     "next": "Keep watching", "dismiss": "No"})
        elif self._autoplay():
            # Never past the end of the file: its window would close first.
            seconds = max(1, min(COUNTDOWN_S, int(left_s) - 1))
            self._offer(run, "countdown", {"caption": caption, "next": "Play next",
                                           "dismiss": "Cancel", "seconds": seconds})
        else:
            self._offer(run, "ask", {"caption": caption, "next": "Play next",
                                     "dismiss": "Cancel"})

    def _offer(self, run: _Run, kind: str, body: dict) -> None:
        run.offer, run.offer_id = kind, next(self._ids)
        log.info("play next: offering %s (%s)", run.next.label, kind)
        self._send("hm-offer", {"id": run.offer_id, "busy": self._busy(run), **body})

    def _mouse_button(self, run: _Run, on: bool) -> None:
        run.button_id = next(self._ids) if on else 0
        log.info("play next: mouse button %s", "on" if on else "off")
        if on:
            self._send("hm-button", {"id": run.button_id, "busy": self._busy(run),
                                     "caption": f"Next: {run.next.label}", "next": "Play next"})
        else:
            self._send("hm-button-off")

    @staticmethod
    def _busy(run: _Run) -> str:
        return f"Starting {run.next.label}\u2026"

    def _clear(self, run: _Run) -> None:
        if run.offer is not None:
            run.offer = None
            self._send("hm-clear")

    def _send(self, name: str, body: dict | None = None) -> None:
        try:
            self._client.command(["script-message", name] + (
                [json.dumps(body)] if body is not None else []))
        except MpvError as e:
            log.warning("play next: %s didn't reach mpv: %s", name, e)

    def _switch(self, run: _Run) -> None:
        error = None
        try:
            if run.prepared is None:  # the file ended while it was on its way
                run.prepared = run.preparing.result(timeout=EOF_WAIT_S)
            if not run.cancelled.is_set():
                self._play(run.next, run.prepared, run.cancelled)
        except Exception as e:
            error = str(e) or type(e).__name__
            log.warning("play next: %s didn't start: %s", run.next.label, error)
        finally:
            # cancel() may have moved on to something else meanwhile.
            if self._starting is run:
                self._starting = None
        if run.cancelled.is_set():
            return
        if error is None:
            self._source = run.prepared.source
        elif self.watcher is not None:
            self.watcher.handover_failed(f"Couldn't start {run.next.label}: {error}")


# -- the app's own plan and prepare ------------------------------------------------


def make_plan(app):
    """The next aired episode, numbered as the app shows it."""
    from app import seasons
    from app.routers.library import next_aired_episode

    async def plan(session) -> NextEpisode | None:
        client = app.state.tmdb_client
        details = await client.title_typed(session.title_id, "tv")
        found = next_aired_episode(details, session.season, session.episode)
        if found is None:
            return None
        layout = None
        if seasons.is_anime(details):
            layout = (await seasons.season_layout(client, app.state.db_path, details))["layout"]
        s, e = seasons.to_display(layout, *found) or found
        return NextEpisode(session.title_id, *found, label=f"S{s} E{e}")

    return plan


def make_prepare(app):
    """A downloaded file, else the best source that gives a link."""
    from types import SimpleNamespace

    from app import library

    async def prepare(nxt: NextEpisode) -> Prepared:
        from app.routers.sources import SourceQuery, get_sources
        from app.routers.torbox import ResolveRequest, resolve

        local = await asyncio.to_thread(library.local_file_for, app.state.db_path,
                                        nxt.title_id, nxt.season, nxt.episode, "tv")
        if local:
            return Prepared(local, {"quality": "Local", "size": None, "provider": None})
        request = SimpleNamespace(app=app)  # all the two routes use of it
        found = await get_sources(nxt.title_id, SourceQuery(
            season=nxt.season, episode=nxt.episode, media_type="tv"), request)
        # Torbox's cached ones first, as Play does (play.js playOrder).
        sources = sorted(found["sources"], key=lambda s: not s.get("cached"))
        if not sources:
            raise LookupError("no sources found")
        error = None
        for src in sources[:MAX_TRIES]:
            res = await resolve(ResolveRequest(hash=src["hash"], season=nxt.season,
                                               episode=nxt.episode, title_id=nxt.title_id,
                                               type="tv"), request)
            if res.get("download_url"):
                return Prepared(res["download_url"], {
                    k: src.get(k) for k in ("quality", "size", "provider")})
            error = res.get("error")
        raise LookupError(error or "no link for any source")

    return prepare
