"""The build version in Settings > About (v0.4.5).

Two parts: scripts/build.cjs stamps the app and the staged backend (run with
node on a copy of desktop/ in a throwaway git repo), and About shows it, with
a warning when the backend comes from another build.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from html import unescape
from pathlib import Path

from playwright.sync_api import sync_playwright

from hm_fakes import settle, wait_for_home

FRONTEND = os.environ.get("HM_FRONTEND", "http://127.0.0.1:5199/index.html")
DESKTOP = Path(__file__).resolve().parents[1]
PIN = json.loads((DESKTOP.parent / "backend" / "app" / "mpv_pin.json").read_text(encoding="utf-8"))
STUB = """
window.__TAURI_INTERNALS__ = {
  invoke: (cmd) => Promise.resolve(cmd === "app_get_version" ? "0.4.4" : null),
};
"""
TEST = {"version": "0.4.4", "kind": "test", "branch": "v0.4.5/round-1", "commit": "b0b98a3",
        "changed": False, "built": "2026-12-23T06:57:04.000Z"}
RELEASE = dict(TEST, kind="release", branch="", commit="d41c7e2")
OLDER = dict(TEST, commit="6b6a083", built="2026-12-23T06:20:00.000Z")
results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""))


# --- the build script ---------------------------------------------------------

def stamping():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        repo = Path(tmp) / "repo"
        desk = repo / "desktop"
        shutil.copytree(DESKTOP / "src", desk / "src")
        shutil.copytree(DESKTOP / "scripts", desk / "scripts")
        (desk / "src-tauri").mkdir()
        (desk / "src-tauri" / "tauri.conf.json").write_text('{"version": "9.8.7"}')
        (desk / "package.json").write_text('{"type": "module"}')
        (repo / ".gitignore").write_text("dist/\nresources/\n.mpv/\n")
        # A small stand-in for mpv, already downloaded, so nothing is fetched.
        exe, dll = b"the pinned mpv", b"the dll"
        sha = lambda b: hashlib.sha256(b).hexdigest()  # noqa: E731
        pin = {"build": "20990101", "commit": "abc1234567", "url": "http://127.0.0.1:9/x/mpv.7z",
               "sha256": "0" * 64, "files": {"mpv.exe": sha(exe), "d3dcompiler_43.dll": sha(dll)}}
        (repo / "backend" / "app").mkdir(parents=True)
        (repo / "backend" / "app" / "mpv_pin.json").write_text(json.dumps(pin))
        cache = desk / ".mpv" / "20990101-abc1234567"
        cache.mkdir(parents=True)
        (cache / "mpv.exe").write_bytes(exe)
        (cache / "d3dcompiler_43.dll").write_bytes(dll)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "GITHUB_", "DRIVE_"))}

        def git(*args):
            return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=repo,
                                  env=env, check=True, capture_output=True, text=True).stdout.strip()

        output = []

        def build(**extra):
            output.append(subprocess.run(["node", "scripts/build.cjs"], cwd=desk, env=dict(env, **extra),
                                         check=True, capture_output=True, text=True).stdout)
            html = (desk / "dist" / "index.html").read_text(encoding="utf-8")
            tag = re.search(r'<meta name="hm-build" content="([^"]*)" />', html)
            return json.loads(unescape(tag.group(1))) if tag else None

        git("init", "-q", "-b", "main")
        git("add", "-A")
        git("commit", "-q", "-m", "one")
        sha = git("rev-parse", "--short=7", "HEAD")

        got = build()
        check("no staged backend: the app is still stamped",
              got and (got["version"], got["kind"], got["branch"], got["commit"], got["changed"])
              == ("9.8.7", "test", "main", sha, False), got)

        # As build-test.bat leaves it: detached at origin/<branch>, with main there too.
        git("update-ref", "refs/remotes/origin/main", "HEAD")
        git("update-ref", "refs/remotes/origin/v0.4.5/round-1", "HEAD")
        git("checkout", "-q", "--detach", "HEAD")
        staged = desk / "src-tauri" / "resources" / "home-media"
        staged.mkdir(parents=True)
        got = build()
        check("a detached checkout finds its branch", got["branch"] == "v0.4.5/round-1", got)
        check("the staged backend has the same stamp",
              json.loads((staged / "build.json").read_text()) == got)

        # The pinned mpv goes next to the backend (0.5.0).
        check("the pinned mpv is bundled", (staged / "mpv.exe").read_bytes() == exe
              and (staged / "d3dcompiler_43.dll").read_bytes() == dll and "20990101" in output[-1])
        (staged / "mpv.exe").write_bytes(b"some other mpv")  # as an older build-test.bat stages
        build()
        check("another mpv there is replaced", (staged / "mpv.exe").read_bytes() == exe)
        (staged / "mpv.exe").write_bytes(b"some other mpv")
        (cache / "mpv.exe").write_bytes(b"half a download")
        failed = subprocess.run(["node", "scripts/build.cjs"], cwd=desk, env=env, capture_output=True, text=True)
        check("no pinned mpv to be had: the build fails and says why",
              failed.returncode != 0 and "no mpv for this build" in failed.stderr
              and "127.0.0.1:9" in failed.stderr, failed.stderr[-300:])
        (cache / "mpv.exe").write_bytes(exe)

        # The Google client for Drive sign-in, from the environment (v0.4.5).
        client = staged / "drive-client.json"
        check("no Drive client without the variables", not client.exists())
        build(DRIVE_CLIENT_ID=" the-id\n", DRIVE_CLIENT_SECRET="the-secret\n")
        check("the Drive client goes next to the backend", client.exists() and json.loads(client.read_text())
              == {"client_id": "the-id", "client_secret": "the-secret"})
        check("its values aren't printed or in the page",
              "built in" in output[-1] and "the-id" not in output[-1] and "the-secret" not in output[-1]
              and "the-secret" not in (desk / "dist" / "index.html").read_text(encoding="utf-8"))
        build(DRIVE_CLIENT_ID="the-id")
        check("a later build without it removes it", not client.exists())

        got = build(GITHUB_REF_TYPE="tag")
        check("built from a tag: a release, no branch",
              (got["kind"], got["branch"]) == ("release", ""), got)

        # A Tauri build on Windows rewrites its schemas with LF: git status
        # lists them, but nothing changed (the user's first test build).
        gen = desk / "src-tauri" / "gen" / "schemas"
        gen.mkdir(parents=True)
        other = desk / "src-tauri" / "other.json"
        for f in (gen / "windows-schema.json", other):
            f.write_bytes(b"{\n}\n")
        git("add", "-A")
        git("commit", "-q", "-m", "two")
        git("config", "core.autocrlf", "true")
        for f in (gen / "windows-schema.json", other):
            f.unlink()
        git("checkout", "--", ".")
        crlf = other.read_bytes() == b"{\r\n}\r\n"
        for f in (gen / "windows-schema.json", other):
            f.write_bytes(b"{\n}\n")
        check("line endings only: git status lists them",
              crlf and "other.json" in git("status", "--porcelain"), git("status", "--porcelain"))
        check("line endings only: not a change", build()["changed"] is False)
        (gen / "windows-schema.json").write_bytes(b"{1}\n")
        check("a generated schema isn't a change", build()["changed"] is False)

        (desk / "src" / "detail.js").write_text("// edited\n")
        check("uncommitted changes are noted", build()["changed"] is True)


# --- Settings > About ---------------------------------------------------------

def open_app(browser):
    """One page for every case: About reads the build and the backend afresh
    each time it's drawn. `answers` is what the backend says."""
    page = browser.new_page(viewport={"width": 1920, "height": 1080}, timezone_id="America/New_York")
    answers, errors = {}, []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.add_init_script(STUB)

    def route(r):
        path = r.request.url.split("8790", 1)[1].split("?")[0]
        if path == "/health":
            return r.fulfill(json=answers.get("health") or {"status": "ok"})
        if path == "/mpv":
            mpv = answers.get("mpv")
            return r.fulfill(json=mpv) if mpv else r.fulfill(status=404, json={"detail": "Not Found"})
        if path in ("/tmdb/status", "/sources/status"):
            return r.fulfill(json={"configured": True})
        if path in ("/tmdb/popular", "/tmdb/latest"):
            return r.fulfill(json={"movie": [], "tv": []})
        if path in ("/watch", "/library"):
            return r.fulfill(json={"items": []})
        return r.fulfill(json={})

    page.route("http://127.0.0.1:8790/**", route)
    page.goto(FRONTEND)
    wait_for_home(page)
    return page, answers, errors


def about(app, app_build, health, mpv=None, player=None):
    """(heading, build line, backend warning, its page errors). player: a
    list that gets the video player line and whether it's a warning."""
    page, answers, errors = app
    answers.update(health=health, mpv=mpv)
    # The build is where scripts/build.cjs stamps it: a meta tag in the page.
    page.evaluate("""async (build) => {
      document.querySelector('meta[name="hm-build"]')?.remove();
      if (build) {
        const meta = document.createElement("meta");
        meta.name = "hm-build"; meta.content = JSON.stringify(build);
        document.head.appendChild(meta);
      }
      const d = document.createElement("div"); d.id = "updates-panel";
      document.body.replaceChildren(d); await loadUpdatesStatus(); }""", app_build)
    settle(page)
    line = page.query_selector("#upd-build")
    warn = page.query_selector("#upd-backend")
    if player is not None:
        box = page.query_selector("#upd-mpv")
        player += [box.inner_text(), "muted" not in box.get_attribute("class")] if box.is_visible() else [None, False]
    out = (page.inner_text("#updates-panel h2"), line.inner_text() if line else None,
           warn.inner_text() if warn.is_visible() else None, list(errors))
    errors.clear()
    return out


def main():
    stamping()
    with sync_playwright() as p:
        browser = p.chromium.launch()
        app = open_app(browser)

        h, line, warn, err = about(app, RELEASE, {"build": RELEASE})
        check("release: heading", h == "Home Media 0.4.4", h)
        check("release: lines", line == "Release at d41c7e2\nDec 23, 2026", line)
        check("release: no warning", warn is None and not err, (warn, err))

        h, line, warn, err = about(app, TEST, {"build": TEST})
        check("test build: heading", h == "Home Media 0.4.4 \u00b7 Test build", h)
        check("test build: branch and commit, changes, local time",
              line.replace("\u202f", " ") == "v0.4.5/round-1 at b0b98a3\nNo uncommitted changes\n"
                                             "Dec 23, 2026, 1:57 AM", line)
        check("test build: no warning", warn is None and not err, (warn, err))

        _, line, _, _ = about(app, dict(TEST, changed=True), {"build": None})
        check("uncommitted changes shown", line.split("\n")[1] == "Has uncommitted changes", line)

        _, _, warn, _ = about(app, TEST, {"build": OLDER})
        check("another backend: warned, with its build",
              warn and "from another build" in warn and "6b6a083" in warn and "1:20" in warn, warn)
        check("the advice works for a reused backend", warn and "Task Manager" in warn, warn)

        _, _, warn, _ = about(app, dict(TEST, built="2026-12-23T09:00:00.000Z"), {"build": TEST})
        check("same commit, built again: still another build", warn, warn)

        _, _, warn, _ = about(app, TEST, {"status": "ok"})
        check("a backend without a stamp: warned", warn and "older than 0.4.5" in warn, warn)

        h, line, warn, err = about(app, None, {"build": TEST})
        check("from source: Development build, no line or warning",
              h.endswith("Development build") and line is None and warn is None and not err, (h, line, warn, err))

        name = f"mpv {PIN['build']} ({PIN['commit']})"
        for state, want in (("pinned", f"Video player: {name}"), ("other", "Playback may differ"),
                            ("missing", "is missing. Reinstall"), (None, None)):
            got = []
            st = state and {"state": state, "build": PIN["build"], "commit": PIN["commit"], "path": "x"}
            _, _, _, err = about(app, TEST, {"build": TEST}, mpv=st, player=got)
            check(f"video player, {state or 'an older backend'}",
                  (got[0] is None if want is None else want in got[0]) and not err
                  and got[1] is (state in ("other", "missing")), (got, err))

        nasty = dict(TEST, branch="<img src=x onerror=boom()>&\"'")
        _, line, _, err = about(app, nasty, {"build": nasty})
        check("a branch name is shown as text", line.startswith("<img src=x") and not err, (line, err))
        browser.close()
    failed = [r for r in results if not r[1]]
    print(f"{len(results) - len(failed)}/{len(results)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
