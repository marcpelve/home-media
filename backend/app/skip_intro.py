"""Skip intro and Skip recap (v0.5.0): a button over the video while an
episode's intro or its "Previously on" runs.

Only when the times are known, never guessed: the file's own chapters
(intro_times, recap_times). AniSkip, a community database for anime, was
looked at and left out: where two people had submitted an opening, only half
agreed. mpv_scripts/home_media.lua gets the times once per file and does the
rest inside mpv: it shows the button when the part starts and jumps to its
end. So nothing here has to keep up with the position.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Awaitable, Callable

from app import seasons
from app.mpv import MpvError

log = logging.getLogger("app.play")

# The button shows by itself for this long, then on mouse movement.
SHOW_S = 8

# Whole titles only: "Opening" is an opening, "She rehearses for opening
# night" a scene. A named song may follow ("OP - Blue Sky", "Opening: ...").
_NUMBER = re.compile(r"^\d{1,3}\s*[.):\-]\s*")
_SONG = r"(?P<song>\s*(?:[:~(|\"「『“]|-\s).*)?$"
_OP = re.compile(r"^(?:NC)?OP ?\d{0,2}" + _SONG)  # upper case only
_OPENING = re.compile(
    r"^(?:opening(?: (?:credits?|titles?|theme|song|sequence))?(?: ?\d{1,2})?"
    r"|main titles?|title sequence|(?:main )?theme(?: song)?)" + _SONG, re.I)
_INTRO = re.compile(r"^intro(?:duction)?(?: start)?$", re.I)
_RECAP = re.compile(r"^(?:(?:series|season|episode|story) )?recap$|^previously(?: on\b.*)?$", re.I)


def _title(chapter: dict) -> str:
    title = re.sub(r"[\u2010-\u2015\u2212]", "-", (chapter.get("title") or "").lstrip("\ufeff"))
    return _NUMBER.sub("", " ".join(title.split()))


def _in_order(chapters: list[dict] | None) -> list[dict]:
    return sorted((c for c in chapters or [] if isinstance(c.get("time"), (int, float))),
                  key=lambda c: c["time"])


def recap_times(chapters: list[dict] | None, duration: float) -> tuple[float, float] | None:
    """(start, end) of "Previously on" in seconds, or None. Only one, near the
    start and of a recap's length: a whole recap episode is no recap to skip."""
    ch, found = _in_order(chapters), []
    for c in ch:
        end = next((x["time"] for x in ch if x["time"] > c["time"]), None)
        if (_RECAP.match(_title(c).rstrip(" .:")) and end and duration
                and 10 <= end - c["time"] <= 240 and c["time"] <= 0.35 * duration):
            found.append((c["time"], end))
    return found[0] if len(found) == 1 else None


def intro_times(chapters: list[dict] | None, duration: float,
                anime: bool = False) -> tuple[float, float] | None:
    """(start, end) of the intro in seconds, or None when the chapters don't
    say.

    "Intro" is the unsure one: often the opening, but in some files the story
    before it. So it counts only when no chapter names the opening itself, and
    within tighter limits, tightest for anime, whose openings all last about
    90 s. The rule offered 106 of 110 openings in 145 real episodes, and
    nothing that was story (2026-12-24, STATE.md).
    """
    ch = _in_order(chapters)
    if not duration or len(ch) < 2:
        return None
    named, plain, has_opening = [], [], False
    for c in ch:
        title = _title(c)
        start = c["time"]
        # The last chapter has no end here, and is no intro either.
        end = next((x["time"] for x in ch if x["time"] > start), None)
        opening = _OP.match(title) or _OPENING.match(title)
        if opening:
            has_opening = True
            low, high = (60, 120) if opening["song"] else (10, 150)
            if end and low <= end - start <= high and start <= 0.5 * duration:
                named.append((start, end))
        elif _INTRO.match(title):
            low, high = (75, 105) if anime else (10, 120)
            if end and low <= end - start <= high and start <= 0.35 * duration:
                plain.append((start, end))
    if has_opening:
        return named[0] if named else None
    return plain[0] if len(plain) == 1 else None


class SkipIntro:
    """Called by the playback watcher, on its thread and under its lock.

    is_anime: a coroutine function (title_id -> bool). It's TMDB data, so it
    runs on the app's event loop, and only when it makes a difference.
    """

    def __init__(self, client, loop: asyncio.AbstractEventLoop,
                 is_anime: Callable[[int], Awaitable[bool]]) -> None:
        self._client, self._loop, self._is_anime = client, loop, is_anime
        self._title_id: int | None = None  # set while its intro is to be found
        self._chapters: list[dict] | None = None
        self._asked = None

    def on_start(self, session) -> None:
        # Films have opening credits over the story; nothing to skip.
        tv = getattr(session, "type", None) == "tv"
        self._title_id = session.title_id if tv else None
        self._chapters = self._asked = None

    def on_tick(self, st: dict) -> bool:
        """One poll, once the file plays. True: the button was just used."""
        used = False
        for e in st.get("events") or []:
            args = e.get("args") or []
            if e.get("event") == "client-message" and args[:1] == ["hm-skipped"]:
                used = True
                how, what = (args[1:] + ["?", "?"])[:2]
                log.info("skip intro: %s, by %s", what, how)
        if (self._title_id is not None and st.get("time_pos") is not None
                and st.get("duration")):
            self._find(st["duration"])
        return used

    def _find(self, duration: float) -> None:
        if self._chapters is None:
            try:
                self._chapters = self._client.get_property("chapter-list") or []
            except MpvError:
                self._chapters = []
        times = intro_times(self._chapters, duration)
        if times != intro_times(self._chapters, duration, anime=True):
            if self._asked is None:
                self._asked = asyncio.run_coroutine_threadsafe(
                    self._is_anime(self._title_id), self._loop)
            if not self._asked.done():
                return  # the next poll
            try:
                anime = self._asked.result()
            except Exception as e:  # offline, no key: then rather no button
                log.info("skip intro: is it anime? %s", type(e).__name__)
                anime = True
            times = intro_times(self._chapters, duration, anime)
        chapters, self._title_id = self._chapters, None
        recap = recap_times(chapters, duration)
        if times is None:
            log.info("skip intro: no intro among the chapters: %s", ", ".join(
                f"{c.get('title') or '?'} at {c.get('time') or 0:.0f} s"
                for c in chapters[:6]) or "none")
        parts = []
        for name, part in (("recap", recap), ("intro", times)):
            if part:
                log.info("skip intro: %s, %.0f s to %.0f s", name, *part)
                parts.append({"from": part[0], "to": part[1], "text": f"Skip {name}", "show": SHOW_S})
        if not parts:
            return
        try:
            self._client.command(["script-message", "hm-skip", json.dumps(parts)])
        except MpvError as e:
            log.warning("skip intro: the times didn't reach mpv: %s", e)


def make_is_anime(app):
    async def is_anime(title_id: int) -> bool:
        return seasons.is_anime(await app.state.tmdb_client.title_typed(title_id, "tv"))
    return is_anime
