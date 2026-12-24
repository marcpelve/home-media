"""Play next (v0.5.0): when the next episode is offered, what each answer
does, and the hand-over from one episode to the next.

The watcher is the real one, driven one tick at a time like in
test_playback.py; mpv, the lookup and /play's part are fakes.
"""
import asyncio
import json
import re
import threading
import time
from concurrent.futures import wait
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import mpv as mpv_mod
from app import play_next as pn
from app import watch
from app.db import init_db
from app.hdr import HdrState, HdrSwitcher
from app.main import app
from app.play_next import NextEpisode, PlayNext, Prepared, offer_times
from app.playback import PlaybackSession, PlaybackWatcher

EP = PlaybackSession(title_id=247718, type="tv", season=2, episode=3)
NEXT = NextEpisode(247718, 2, 4, "S2 E4")
LINK = Prepared("https://cdn/e4.mkv", {"quality": "1080p", "size": 3.1, "provider": "x"})


# --- When -------------------------------------------------------------------

@pytest.mark.parametrize("chapters,duration,want", [
    # No chapters, or none that say: the button from 88%, a countdown at the end.
    ([], 2700, (2376, 2688)),
    ([{"title": "Chapter 7", "time": 2600}], 2700, (2376, 2688)),
    ([{"title": "Part 2", "time": 1200}, {"title": "End Credits", "time": 2580}], 2700, (2376, 2580)),
    ([{"title": "Credits", "time": 2580}], 2700, (2376, 2580)),
    ([{"title": "Credits", "time": 2200}], 2700, (2200, 2200)),
    # An opening's credits, and a word that only contains "ed".
    ([{"title": "Opening Credits", "time": 60}, {"title": "Wedding", "time": 2000}], 2700, (2376, 2688)),
    # Anime: a preview after the ending is skipped, a scene isn't.
    ([{"title": "ED", "time": 1290}, {"title": "Preview", "time": 1380}], 1420, (1249.6, 1290)),
    ([{"title": "ED", "time": 1240}, {"title": "Part C", "time": 1330}], 1420, (1249.6, 1408)),
    ([{"title": "ED", "time": 1290}, {"title": "End", "time": 1410}], 1420, (1249.6, 1290)),
    # Both ends marked: nothing, or a scene, after the ending.
    ([{"title": "Ending Start", "time": 1320}, {"title": "Ending End", "time": 1410}], 1420, (1249.6, 1320)),
    ([{"title": "Ending Start", "time": 1270}, {"title": "Ending End", "time": 1360}], 1420, (1249.6, 1408)),
    ([{"title": "End Credits Start", "time": 2580}], 2700, (2376, 2580)),
    # Scenes named after the credits aren't credits.
    ([{"title": "End Credits", "time": 2500}, {"title": "Post-Credits Scene", "time": 2600}], 2700, (2376, 2688)),
    ([{"title": "Credits", "time": 2500}, {"title": "Mid-Credits Scene", "time": 2560},
      {"title": "Credits", "time": 2600}], 2700, (2376, 2600)),
    ([{"title": "Post Credits", "time": 2600}], 2700, (2376, 2688)),
])
def test_when_to_offer(chapters, duration, want):
    assert offer_times(chapters, duration) == pytest.approx(want)


# --- A whole episode, tick by tick --------------------------------------------

class Mpv:
    def __init__(self):
        self.alive, self.state, self.events, self.sent, self.chapters = True, {}, [], [], []

    def is_alive(self):
        return self.alive

    def read_state(self):
        ev, self.events = self.events, []
        return {"time_pos": None, "duration": 2700.0, "pause": False, "idle": False,
                **self.state, "events": ev}

    def get_property(self, name):
        return self.chapters if name == "chapter-list" else None

    def command(self, cmd):
        self.sent.append(cmd)
        return {}

    def offers(self):
        return [json.loads(c[2]) for c in self.sent if c[1] == "hm-offer"]

    def button(self):
        """The mouse button mpv has now, or None."""
        last = [c for c in self.sent if c[1] in ("hm-button", "hm-button-off")][-1:]
        return json.loads(last[0][2]) if last and last[0][1] == "hm-button" else None


class Env:
    """An episode playing, with the next one found by plan and prepare."""

    def __init__(self, tmp_path, loop, plan=NEXT, prepare=LINK, autoplay=True, hdr=None):
        self.others = set(threading.enumerate())  # a test before may have left some
        self.db = str(tmp_path / "t.db")
        init_db(self.db)
        self.mpv, self.played, self.prepares, self.loop = Mpv(), [], 0, loop
        self.autoplay, self.prepare, self.play_error = autoplay, prepare, None
        self.found = threading.Event()  # ends a lookup that hangs (prepare=None)

        async def do_plan(session):
            return plan

        async def do_prepare(nxt):
            self.prepares += 1
            if isinstance(self.prepare, Exception):
                raise self.prepare
            if self.prepare is None:
                while not self.found.is_set():
                    await asyncio.sleep(0.01)
                return LINK
            return self.prepare

        def play(nxt, prepared, cancelled):
            if self.play_error:
                raise self.play_error
            self.played.append((nxt, prepared))
            self.w.start(PlaybackSession(nxt.title_id, "tv", nxt.season, nxt.episode))

        self.nxt = PlayNext(self.mpv, loop, do_plan, do_prepare, play, lambda: self.autoplay)
        self.w = PlaybackWatcher(self.mpv, self.db, poll_s=3600, hdr=hdr, play_next=self.nxt)
        self.nxt.watcher = self.w
        self.w.start(EP)

    def tick(self, tp=None, answer=None, settle=True, to=None, **state):
        if tp is not None:
            state["time_pos"] = tp
        self.mpv.state = state
        if answer:
            self.mpv.events.append({"event": "client-message", "args": [
                "hm-choice", str((to or self.mpv.offers()[-1])["id"]), *answer]})
        with self.w._lock:
            if self.w._session is not None:
                self.w._tick(self.w._session)
        if settle:
            self.settle()

    def settle(self):
        """Until the other threads have done what the last tick asked for: the
        lookups, and starting the next episode. A lookup that is meant to
        hang (prepare=None) is left alone."""
        hangs = self.prepare is None and not self.found.is_set()
        run = self.nxt._run
        if run is not None:
            wait([f for f in (run.planning, None if hangs else run.preparing) if f], 10)
        for t in set(threading.enumerate()) - self.others:
            if t.name == "play-next" and not hangs:
                t.join(10)

    def ended_at(self, tp):
        """mpv says the file is over, and home_media.lua where it was."""
        self.mpv.events += [{"event": "client-message", "args": ["hm-ended", str(tp)]},
                            {"event": "end-file", "reason": "eof"}]
        self.tick(None, idle=True)

    def to_the_end(self, tp=2689):
        self.tick(100)
        self.tick(2170)  # 80%: getting it ready
        self.tick(2180)
        self.tick(tp)

    def wait_played(self, n=1):
        end = time.monotonic() + 10
        while len(self.played) < n and time.monotonic() < end:
            time.sleep(0.02)
        assert len(self.played) == n
        self.settle()

    def row(self, s=EP):
        return watch.get_progress(self.db, s.title_id, s.season, s.episode, "tv")


@pytest.fixture
def loop():
    lp = asyncio.new_event_loop()
    t = threading.Thread(target=lp.run_forever, daemon=True)
    t.start()
    yield lp
    lp.call_soon_threadsafe(lp.stop)
    t.join(5)


def test_mouse_button_then_countdown_then_the_next_episode(tmp_path, loop):
    env = Env(tmp_path, loop)
    env.tick(100)
    env.tick(2000)
    assert env.prepares == 0
    env.tick(2170)
    env.tick(2200)
    assert env.prepares == 1 and env.mpv.button() is None
    env.tick(2370)
    assert env.mpv.button() is None
    env.tick(2380)  # 88%
    button = env.mpv.button()
    assert button["caption"] == "Next: S2 E4" and env.mpv.offers() == []
    assert env.w._wait_s() == 0.25  # a press is answered at once
    env.tick(2500)
    assert env.mpv.button() == button  # one, and it stays to the end
    env.tick(2689)
    last = env.mpv.offers()[-1]
    assert last["seconds"] == 10 and last["dismiss"] == "Cancel" and env.played == []
    env.tick(2699, answer=("next", "countdown"))
    env.wait_played()
    assert env.played == [(NEXT, LINK)]
    assert env.row()["completed"] == 1
    assert env.w.session.episode == 4 and env.nxt.info()["source"] == LINK.source
    assert env.prepares == 1


def test_the_mouse_button_plays_the_next_one(tmp_path, loop):
    env = Env(tmp_path, loop)
    env.to_the_end(2400)
    env.tick(2410, answer=("next", "mouse"), to=env.mpv.button())
    env.wait_played()
    assert env.row()["completed"] == 1 and env.mpv.offers() == []


def test_the_mouse_button_comes_back_after_seeking_and_cancelling(tmp_path, loop):
    """It used to show once per episode (dev PC, 2026-12-24)."""
    env = Env(tmp_path, loop)
    env.to_the_end(2400)
    env.tick(1000)
    assert env.mpv.button() is None and not env.nxt.quick
    env.tick(2400)
    assert env.mpv.button() is not None
    env.tick(2689)
    env.tick(2690, answer=("dismiss", "key"))
    env.tick(2500)
    env.tick(2692)
    assert len(env.mpv.offers()) == 1  # no second countdown
    env.tick(2693, answer=("next", "mouse"), to=env.mpv.button())
    env.wait_played()


def test_a_file_that_doesnt_mark_its_credits_says_so_in_the_log(tmp_path, loop, caplog):
    env = Env(tmp_path, loop)
    env.mpv.chapters = [{"title": "Chapter 7", "time": 2400.0}, {"time": 2620.0}]
    with caplog.at_level("INFO"):
        env.tick(100)
        env.tick(102)
    assert "no credits chapter; the last ones: Chapter 7 at 2400 s, ? at 2620 s" in caplog.text


def test_pressing_next_early_counts_as_watched(tmp_path, loop):
    """At a credits chapter before 90%, where the position alone wouldn't."""
    env = Env(tmp_path, loop)
    env.mpv.chapters = [{"title": "Credits", "time": 2350}]
    env.tick(100)
    env.tick(2295)
    env.tick(2351)
    assert env.mpv.offers()[-1]["seconds"] == 10
    env.tick(2353, answer=("next", "key"))
    env.wait_played()
    assert env.row()["completed"] == 1 and env.row()["position_ms"] == 2_353_000


def test_cancel_lets_the_episode_end_as_before(tmp_path, loop):
    env = Env(tmp_path, loop)
    env.to_the_end()
    env.tick(2690, answer=("dismiss", "key"))
    env.tick(2695)
    env.tick(None, idle=True)
    assert env.played == [] and len(env.mpv.offers()) == 1
    st = env.w.state()
    assert st["ended"] and not st["playing"]


def test_an_answer_to_an_older_offer_does_nothing(tmp_path, loop):
    env = Env(tmp_path, loop)
    env.to_the_end()
    env.mpv.events.append({"event": "client-message", "args": ["hm-choice", "999", "next", "key"]})
    env.tick(2690)
    assert env.played == []


def test_the_file_ending_first_also_moves_on(tmp_path, loop):
    env = Env(tmp_path, loop)
    env.to_the_end()
    env.tick(None, idle=True)
    env.wait_played()
    assert env.played == [(NEXT, LINK)] and env.row()["completed"] == 1


def test_still_watching_after_two_that_nobody_touched(tmp_path, loop):
    env = Env(tmp_path, loop)
    for n in (1, 2):
        env.to_the_end()
        assert env.mpv.offers()[-1].get("seconds") == 10
        env.tick(2699, answer=("next", "countdown"))
        env.wait_played(n)
    env.to_the_end()
    ask = env.mpv.offers()[-1]
    assert ask["caption"].startswith("Still watching?") and "seconds" not in ask
    # Nobody answers: the file ends and nothing plays.
    env.tick(None, idle=True)
    assert len(env.played) == 2 and env.w.state()["ended"]


def test_keep_watching_and_a_pause_start_the_count_again(tmp_path, loop):
    env = Env(tmp_path, loop)
    env.nxt._in_a_row = 2
    env.to_the_end()
    env.tick(2690, answer=("next", "key"))
    env.wait_played()
    assert env.nxt._in_a_row == 0
    env.nxt._in_a_row = 2
    env.tick(100, pause=True)
    assert env.nxt._in_a_row == 0


def test_autoplay_off_offers_without_a_countdown(tmp_path, loop):
    env = Env(tmp_path, loop, autoplay=False)
    env.to_the_end()
    assert "seconds" not in env.mpv.offers()[-1]
    env.tick(None, idle=True)
    assert env.played == [] and env.w.state()["ended"]


def test_seeking_back_takes_the_buttons_away(tmp_path, loop):
    env = Env(tmp_path, loop)
    env.to_the_end()
    env.tick(1000)
    assert ["script-message", "hm-clear"] in env.mpv.sent and not env.nxt.quick
    env.tick(2689)
    assert len(env.mpv.offers()) == 2 and env.prepares == 1


@pytest.mark.parametrize("plan,prepare", [(None, LINK), (NEXT, LookupError("no sources found"))])
def test_without_a_next_one_nothing_is_offered(tmp_path, loop, plan, prepare):
    env = Env(tmp_path, loop, plan=plan, prepare=prepare)
    env.to_the_end()
    env.tick(None, idle=True)
    assert env.mpv.offers() == [] and env.mpv.button() is None and env.w.state()["ended"]


@pytest.mark.parametrize("session", [
    PlaybackSession(872585, "movie"), PlaybackSession(1399, "tv", 0, 3), PlaybackSession(1399, "tv")])
def test_movies_and_specials_have_no_next(tmp_path, loop, session):
    env = Env(tmp_path, loop)
    env.w.start(session)
    env.to_the_end()
    assert env.mpv.offers() == [] and not env.nxt.press()


def test_now_playings_button_waits_until_its_ready(tmp_path, loop):
    env = Env(tmp_path, loop)
    env.tick(100)
    env.tick(102)
    assert env.nxt.press() and env.nxt.quick
    env.tick(104)
    assert env.nxt.info()["next"]["starting"] and env.prepares == 1
    env.tick(105)
    env.wait_played()
    assert env.row()["completed"] == 1


def test_a_failed_press_says_why_and_can_be_tried_again(tmp_path, loop):
    env = Env(tmp_path, loop, prepare=LookupError("no sources found"))
    env.tick(100)
    env.tick(102)
    env.nxt.press()
    env.tick(103)
    env.tick(104)
    info = env.nxt.info()["next"]
    assert info["error"] == "no sources found" and not info["starting"]
    assert env.w.session is not None  # still playing this one
    env.prepare = LINK
    env.nxt.press()
    env.tick(105)
    env.tick(106)
    env.wait_played()


def test_stop_while_the_next_one_is_on_its_way(tmp_path, loop):
    """Someone skipped to the end; the source lookup is still running."""
    env = Env(tmp_path, loop, prepare=None)
    env.tick(100)
    env.tick(2650)
    env.ended_at(2699.9)
    st = env.w.state()
    assert st["playing"] and not st["ended"] and env.nxt.info()["next"]["starting"]
    env.nxt.cancel()
    env.w.end()
    env.found.set()  # too late: it mustn't play now
    env.settle()
    assert not env.w.state()["playing"] and env.played == []


def test_a_lost_connection_is_not_the_end(tmp_path, loop):
    """mpv plays what it has loaded and then says "eof". The episode was
    marked watched and the next one started, with minutes left."""
    env = Env(tmp_path, loop)
    env.to_the_end(2280)  # 84%, and the next one is ready
    assert env.prepares == 1
    env.ended_at(2290)
    st, row = env.w.state(), env.row()
    assert st["ended"] and not st["playing"] and env.played == []
    assert row["completed"] == 0 and row["position_ms"] == 2290_000  # can be resumed


def test_jumping_to_the_end_is_the_end(tmp_path, loop):
    """The last look at the position was before the jump."""
    env = Env(tmp_path, loop)
    env.tick(100)
    env.tick(2170)
    env.tick(2180)
    env.ended_at(2699.9)
    env.wait_played()
    assert env.row()["completed"] == 1


def test_a_press_counts_when_the_file_ends_first(tmp_path, loop):
    """With auto-play off, Next episode pressed just before the end was lost."""
    env = Env(tmp_path, loop, prepare=None, autoplay=False)
    env.tick(100)
    env.tick(2690)
    assert env.nxt.press()
    env.ended_at(2699.9)
    assert env.w.state()["playing"] and env.nxt.info()["next"]["starting"]
    env.nxt.cancel()


def test_a_press_when_its_ready_doesnt_look_again(tmp_path, loop):
    env = Env(tmp_path, loop)
    env.tick(100)
    env.tick(2170)  # asked for, and ready before the next poll
    assert env.nxt.press()
    env.tick(2172)
    env.wait_played()
    assert env.prepares == 1


def test_stop_in_the_moment_of_the_hand_over(tmp_path, loop):
    """Stop's own cancel() came while the tick that starts the next episode
    was still running: nothing to cancel yet, and it played after the Stop."""
    env = Env(tmp_path, loop)
    env.to_the_end()
    seen = []
    env.nxt._play = lambda n, p, cancelled: (time.sleep(0.2), seen.append(cancelled.is_set()))
    env.nxt.cancel()
    env.tick(2699, answer=("next", "countdown"), settle=False)
    env.w.end()
    env.settle()
    assert seen in ([], [True]) and not env.w.state()["playing"]


def test_a_failed_lookup_takes_the_message_away(tmp_path, loop):
    """The link was too old, and the new lookup failed after the press."""
    env = Env(tmp_path, loop)
    env.to_the_end()
    env.nxt._run.prepared_at -= pn.LINK_GOOD_S + 1
    env.prepare = RuntimeError("no sources")
    env.tick(2690, answer=("next", "key"))
    env.tick(2691)
    env.tick(2692)
    assert env.nxt.info()["next"]["error"] == "no sources"
    assert [c[1] for c in env.mpv.sent if c[1].startswith("hm-")][-1] in ("hm-clear", "hm-button-off")
    assert "hm-clear" in [c[1] for c in env.mpv.sent]


def test_a_next_episode_that_wont_start_says_so(tmp_path, loop):
    env = Env(tmp_path, loop)
    env.play_error = RuntimeError("mpv is gone")
    env.to_the_end()
    env.tick(2699, answer=("next", "countdown"))
    end = time.monotonic() + 10
    while env.w.state()["error"] is None and time.monotonic() < end:
        time.sleep(0.02)
    st = env.w.state()
    assert st["ended"] and not st["playing"] and "S2 E4" in st["error"] and "mpv is gone" in st["error"]


# --- HDR between two episodes ---------------------------------------------------

class Display:
    def __init__(self):
        self.on, self.sets = {"D1": False, "D2": False}, []

    def hdr_state(self, d):
        return HdrState(supported=True, enabled=self.on[d], api="24H2", raw=0)

    def set_hdr(self, d, on, api=None):
        self.on[d] = on
        self.sets.append((d, on))
        return True


def test_hdr_stays_on_for_the_next_hdr_episode(tmp_path, loop):
    db = str(tmp_path / "h.db")
    init_db(db)
    disp = Display()
    hdr = HdrSwitcher(db, disp)
    env = Env(tmp_path, loop, hdr=hdr)
    env.w._hdr_checked = True
    assert hdr.video_loaded("pq", "D1") is True
    env.to_the_end()
    env.tick(2699, answer=("next", "countdown"))
    env.wait_played()
    assert disp.sets == [("D1", True)]
    assert hdr.video_loaded("pq", "D1") is False and disp.sets == [("D1", True)]
    # The one after is SDR, and on the other screen it's HDR again.
    assert hdr.video_loaded("bt.1886", "D1") is False and disp.sets[-1] == ("D1", False)
    hdr.video_loaded("pq", "D1")
    assert hdr.video_loaded("pq", "D2") is True
    assert disp.sets[-2:] == [("D1", False), ("D2", True)]
    env.w.end()
    assert disp.on == {"D1": False, "D2": False}


# --- The app's own parts ----------------------------------------------------------

def test_mpv_gets_the_script_and_both_sides_use_the_same_messages():
    lua = Path(mpv_mod.SCRIPT).read_text(encoding="utf-8")
    assert f"--script={mpv_mod.SCRIPT}" in mpv_mod.MpvClient(mpv_path="mpv").launch_args()
    for name in ("hm-offer", "hm-clear", "hm-button", "hm-button-off", "hm-choice"):
        assert f'"{name}"' in lua and f'"{name}"' in Path(pn.__file__).read_text(encoding="utf-8")
    spec = (Path(mpv_mod.SCRIPT).parents[2] / "backend.spec").read_text(encoding="utf-8")
    assert re.search(r'"app", "mpv_scripts"\), os\.path\.join\("app", "mpv_scripts"\)', spec)


def _details(**kw):
    return {"id": 247718, "_type": "tv", "genres": [], "seasons": [
        {"season_number": 0, "episode_count": 3}, {"season_number": 1, "episode_count": 10},
        {"season_number": 2, "episode_count": 10}],
        "last_episode_to_air": {"season_number": 2, "episode_number": 4}, **kw}


def test_plan_and_prepare_use_what_play_uses(tmp_path, monkeypatch):
    from app.routers import sources, torbox
    db = str(tmp_path / "p.db")
    init_db(db)

    class Tmdb:
        async def title_typed(self, tid, kind, need_imdb=True):
            return _details()

    asked = []

    async def get_sources(tid, q, request):
        assert (q.season, q.episode, q.media_type) == (2, 4, "tv")
        return {"sources": [{"hash": "a"}, {"hash": "b", "cached": True},
                            {"hash": "c", "cached": True, "quality": "4K", "size": 9, "provider": "p"}]}

    async def resolve(req, request):
        asked.append(req.hash)
        return {"download_url": "https://cdn/c" if req.hash == "c" else None, "error": "no"}

    monkeypatch.setattr(sources, "get_sources", get_sources)
    monkeypatch.setattr(torbox, "resolve", resolve)
    with TestClient(app):
        app.state.db_path, app.state.tmdb_client = db, Tmdb()
        plan, prepare = pn.make_plan(app), pn.make_prepare(app)
        assert asyncio.run(plan(EP)) == NEXT
        assert asyncio.run(plan(PlaybackSession(1, "tv", 1, 10))).label == "S2 E1"
        assert asyncio.run(plan(PlaybackSession(1, "tv", 2, 4))) is None  # not aired yet
        got = asyncio.run(prepare(NEXT))
        assert asked == ["b", "c"]
        assert got == Prepared("https://cdn/c", {"quality": "4K", "size": 9, "provider": "p"})
        # A downloaded file wins, without asking anyone.
        f = tmp_path / "e4.mkv"
        f.write_bytes(b"x")
        import sqlite3
        conn = sqlite3.connect(db)
        conn.execute("INSERT INTO downloads (title_id, type, season, episode, hash, file_path, status) "
                     "VALUES (247718, 'tv', 2, 4, 'h', ?, 'done')", (str(f),))
        conn.commit()
        conn.close()
        assert asyncio.run(prepare(NEXT)).target == str(f) and len(asked) == 2


def test_the_api_follows_from_one_episode_to_the_next(tmp_path, loop):
    env = Env(tmp_path, loop)
    with TestClient(app) as client:
        app.state.watcher, app.state.play_next = env.w, env.nxt
        app.state.play_watched, app.state.mpv, app.state.db_path = True, env.mpv, env.db
        env.mpv.stop = lambda: None
        env.tick(100)
        env.tick(102)
        p = client.get("/play/position").json()
        assert p["playing_now"] == {"title_id": 247718, "type": "tv", "season": 2, "episode": 3}
        assert p["next"]["label"] == "S2 E4" and not p["next"]["starting"]
        assert client.post("/play/next").json() == {"starting": True}
        env.tick(103)
        env.tick(104)
        env.wait_played()
        assert client.get("/play/position").json()["playing_now"]["episode"] == 4
        # The app quits still thinking episode 3 plays: its row stays as it
        # was, and episode 4 gets the position.
        env.mpv.state = {"time_pos": 500.0}
        client.post("/play/progress", json={"title_id": 247718, "type": "tv", "season": 2, "episode": 3})
        assert env.row()["completed"] == 1 and env.row()["position_ms"] == 104_000
        assert env.row(PlaybackSession(247718, "tv", 2, 4))["position_ms"] == 500_000
        client.post("/play/quit")
        assert client.post("/play/next").status_code == 409


def test_the_setting(tmp_path):
    from app.routers import settings
    db = str(tmp_path / "s.db")
    init_db(db)
    assert settings.view(db)["auto_play_next"] is True and settings.auto_play_next(db)
    settings.update(db, {"auto_play_next": ""})
    assert settings.view(db)["auto_play_next"] is False and not settings.auto_play_next(db)
    with pytest.raises(ValueError):
        settings.update(db, {"auto_play_next": "maybe"})


# --- mpv closed (X or q) in the middle of it ---------------------------------------

@pytest.mark.parametrize("when", ["before", "while opening"])
def test_closing_mpv_as_the_next_one_starts(monkeypatch, when):
    """It opened a new mpv, or said the next episode couldn't be started."""
    from types import SimpleNamespace

    from app.routers import play as play_router
    alive, ended, started = [when != "before"], [], []

    def start(*a, **k):
        started.append(a)
        alive[0] = False
        raise mpv_mod.MpvError("failed writing to the mpv IPC pipe")

    monkeypatch.setattr(play_router, "start_playback", start)
    monkeypatch.setattr(play_router, "saved_start_seconds", lambda *a: 0.0)
    state = SimpleNamespace(
        db_path="x", mpv=SimpleNamespace(is_alive=lambda: alive[0], stop=lambda: None),
        watcher=SimpleNamespace(end=lambda save=True: ended.append(save)))
    play_router.play_next_episode(state, NEXT, LINK, threading.Event())
    assert ended == [False] and len(started) == (0 if when == "before" else 1)


def test_a_real_failure_is_still_said(monkeypatch):
    from types import SimpleNamespace

    from app.routers import play as play_router

    def start(*a, **k):
        raise RuntimeError("no disk")

    monkeypatch.setattr(play_router, "start_playback", start)
    monkeypatch.setattr(play_router, "saved_start_seconds", lambda *a: 0.0)
    state = SimpleNamespace(db_path="x", mpv=SimpleNamespace(is_alive=lambda: True),
                            watcher=SimpleNamespace(end=lambda save=True: None))
    with pytest.raises(RuntimeError):
        play_router.play_next_episode(state, NEXT, LINK, threading.Event())
