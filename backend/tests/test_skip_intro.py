"""Skip intro (app/skip_intro.py, 0.5.0). The button itself is mpv's
(home_media.lua): backend/check_mpv.py presses it in the real mpv."""
import asyncio
import json
import threading
import time

import pytest

from app import mpv as mpv_mod
from app.mpv import MpvError
from app.playback import PlaybackSession, PlaybackWatcher
from app.skip_intro import SkipIntro, intro_times, recap_times

EP = PlaybackSession(title_id=5, type="tv", season=1, episode=2)


def ch(spec):
    """"0=Intro; 90=Part A" as mpv's chapter-list."""
    return [{"time": float(t), "title": title}
            for t, _, title in (c.strip().partition("=") for c in spec.split(";"))]


@pytest.mark.parametrize("spec,duration,anime,want", [
    ("0=OP; 90=Part A; 1300=ED", 1420, True, (0, 90)),
    ("0=Opening; 92=A Part; 1345=Ending", 1450, True, (0, 92)),
    ("0=Avant; 133=OP; 223=Part A", 1420, True, (133, 223)),
    # "Intro" is the story before the opening here.
    ("0=Intro; 133=OP; 223=Part A", 1422, True, (133, 223)),
    ("4.8=OP; 83.1=Intro; 310=Part A", 1380, True, (4.8, 83.1)),
    ("0=1. Intro; 60=2. Part A; 400=3. Opening; 490=4. Part B", 1420, True, (400, 490)),
    ("0=Prologue; 60=Opening - Blue Sky; 150=Part A", 1420, True, (60, 150)),
    ("0=Episode; 95=Intro; 185=Episode; 1300=Credits", 1420, True, (95, 185)),
    ("0=Intro; 31=Part A", 1420, True, None),
    ("0=Intro; 227=Part A", 1420, True, None),
    ("0=Chapter 1; 149.96=Intro; 226.92=Chapter 2", 3000, False, (149.96, 226.92)),
    ("0=Studio Logo; 5=Recap; 90=Scene 01; 400=Intro; 477=Scene 02", 3000, False, (400, 477)),
    ("0=Prologue; 127.96=Opening; 159.83=Part 1", 1321, False, (127.96, 159.83)),
    ("0=Studio Logo; 8=Opening Theme; 52=Episode Title; 54=Opening Credits; "
     "63=Introduction to the House; 133=Scene", 1410, False, (8, 52)),
    ("0=Chapter 1; 60=Intro start; 88=Intro end; 1240=Credits", 1290, False, (60, 88)),
    ("0=Pre-Opening Credits Scene; 40=Scene; 120=Opening Credits; 150=Act 1", 1300, False, (120, 150)),
    # Too short, too long, too late, two of them, the last chapter.
    ("0=Chapter 1; 30=Intro; 37=Chapter 2", 1600, False, None),
    ("0=Chapter 1; 30=Intro; 155.8=Chapter 2", 1600, False, None),
    ("0=Chapter 1; 1500=Intro; 1560=Chapter 2", 2600, False, None),
    ("0=Part A; 1100=OP; 1190=Epilogue", 1420, True, None),
    ("0=Intro; 60=Act 1; 300=Intro; 360=Act 2", 2600, False, None),
    ("0=Episode; 600=Opening", 1420, True, None),
    # Words in a scene's name.
    ("0=Title Card; 12=Scene; 600=She rehearses for opening night; 700=Scene", 1200, False, None),
    ("0=Act 1; 400=Opening (Ceremony); 700=Act 2", 1300, False, None),
    ("0=Opening; 300=The Heist", 1800, False, None),
    ("0=Op is hurt; 90=Opera; 180=Operation; 300=Open", 1420, False, None),
    ("0=Recap; 60=Cold Open; 150=Act 1", 2600, False, None),
    ("0=Chapter 1; 90=Chapter 2; 700=Chapter 3", 1420, True, None),
])
def test_which_chapter_is_the_intro(spec, duration, anime, want):
    assert intro_times(ch(spec), duration, anime) == want


@pytest.mark.parametrize("chapters", [None, [], [{"title": "OP"}], [{"time": None, "title": "OP"}, {"time": 90}]])
def test_odd_chapters(chapters):
    assert intro_times(chapters, 1420) is None


class Mpv:
    def __init__(self, chapters):
        self.chapters, self.sent = chapters, []

    def get_property(self, name):
        assert name == "chapter-list"
        if isinstance(self.chapters, Exception):
            raise self.chapters
        return self.chapters

    def command(self, cmd):
        self.sent.append(cmd)
        return {}


@pytest.fixture
def loop():
    lp = asyncio.new_event_loop()
    t = threading.Thread(target=lp.run_forever, daemon=True)
    t.start()
    yield lp
    lp.call_soon_threadsafe(lp.stop)
    t.join(5)


def run(loop, chapters, anime=False, session=EP, ticks=4):
    asked, client = [], Mpv(chapters)

    async def is_anime(title_id):
        asked.append(title_id)
        if isinstance(anime, Exception):
            raise anime
        return anime

    skip = SkipIntro(client, loop, is_anime)
    skip.on_start(session)
    skip.on_tick({"time_pos": None, "duration": None})
    assert client.sent == []
    for _ in range(ticks):
        skip.on_tick({"time_pos": 1.0, "duration": 1420.0})
        time.sleep(0.02)
    return [p for c in client.sent if c[1] == "hm-skip" for p in json.loads(c[2])], asked


def test_mpv_gets_the_times_once(loop):
    sent, asked = run(loop, ch("0=OP; 90=Part A"))
    assert sent == [{"from": 0, "to": 90, "text": "Skip intro", "show": 8}]
    assert asked == []  # clear without asking TMDB


@pytest.mark.parametrize("anime,shown", [(False, True), (True, False), (RuntimeError("offline"), False)])
def test_a_short_intro_counts_only_outside_anime(loop, anime, shown):
    sent, asked = run(loop, ch("0=Cold open; 100=Intro; 140=Scene"), anime)
    assert asked == [5] and bool(sent) is shown


# The first two are Dexter: Resurrection and House of the Dragon as played on
# 2026-12-24; the second one's chapters are an hour off.
@pytest.mark.parametrize("spec,duration,want", [
    ("0=Scene 1; 11=Recap; 112=Scene 2; 2735=Credits", 2801, (11, 112)),
    ("3600=Scene 01; 3779=Intro; 3877=Scene 02; 7906=Credits", 4207, None),
    ("0=Previously on The Show; 60=Act 1", 2600, (0, 60)),
    ("0=01. Previously...; 60=Act 1", 2600, (0, 60)),
    ("0=Season Recap; 90=Act 1", 2600, (0, 90)),
    ("0=Recap; 5=Act 1", 2600, None),
    ("0=Recap; 900=Act 1", 2600, None),
    ("0=Act 1; 1500=Recap; 1560=Act 2", 2600, None),
    ("0=Recap; 60=Act 1; 300=Recap; 360=Act 2", 2600, None),
    ("0=Act 1; 60=Recap", 2600, None),
    ("0=Recapture; 60=Previously Unseen; 120=The recap; 180=Act 1", 2600, None),
])
def test_which_chapter_is_the_recap(spec, duration, want):
    assert recap_times(ch(spec), duration) == want
    assert intro_times(ch(spec), duration) is None


def test_recap_and_intro_both(loop):
    sent, _ = run(loop, ch("0=Recap; 60=Cold open; 200=Opening; 290=Act 1"))
    assert [(p["from"], p["to"], p["text"]) for p in sent] == [
        (0, 60, "Skip recap"), (200, 290, "Skip intro")]


def test_a_recap_alone_and_the_log(loop, caplog):
    caplog.set_level("INFO", "app.play")
    sent, _ = run(loop, ch("0=Scene 1; 11=Recap; 112=Scene 2"))
    assert [p["text"] for p in sent] == ["Skip recap"]
    assert "recap, 11 s to 112 s" in caplog.text and "no intro among" in caplog.text
    s = SkipIntro(Mpv([]), loop, None)
    assert s.on_tick({"events": [{"event": "client-message", "args": ["hm-skipped", "mouse", "Skip recap"]}]})
    assert "Skip recap, by mouse" in caplog.text


def test_not_for_films_or_without_chapters(loop):
    assert run(loop, ch("0=OP; 90=Part A"), session=PlaybackSession(9, "movie"))[0] == []
    assert run(loop, [])[0] == []
    assert run(loop, MpvError("gone"))[0] == []


def test_using_it_counts_as_being_there(tmp_path, loop):
    """"Still watching?" starts counting again."""
    class Next:
        quick, there = False, 0
        def on_start(self, s): pass
        def on_end(self): pass
        def on_tick(self, st): return False
        def someone_is_there(self): self.there += 1

    async def no(_):
        return False

    from app.db import init_db
    db = str(tmp_path / "t.db")
    init_db(db)
    client = Mpv([])
    client.is_alive = lambda: True
    client.read_state = lambda: {"time_pos": 91.0, "duration": 1420.0, "pause": False, "idle": False, "events": [
        {"event": "client-message", "args": ["hm-skipped", "key"]}]}
    client.choose_full_subtitles = lambda s: None
    w = PlaybackWatcher(client, db, poll_s=3600, play_next=Next())
    w.skip_intro = SkipIntro(client, loop, no)
    w.start(EP)
    with w._lock:
        w._tick(w._session)
    assert w.play_next.there == 1
    w.end()


def test_the_script_knows_the_messages():
    lua = open(mpv_mod.SCRIPT, encoding="utf-8").read()
    assert '"hm-skip"' in lua and '"hm-skipped"' in lua
