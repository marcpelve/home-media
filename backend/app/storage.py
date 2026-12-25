"""Per-title storage adapter: one JSON doc per title, swappable backend.

Used by the cloud-sync migration (P-M2+). The local peer writes through
LocalFolderBackend; a cloud peer (P-M2b) will use a Drive backend behind the
same StorageBackend interface.

Doc format: versioned JSON, one file per title.
Local path layout: <root>/movies/{tmdb_id}.json, <root>/shows/{tmdb_id}.json
"""

from __future__ import annotations

import abc
import json
import logging
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

from app import tls

log = logging.getLogger("app.storage")

DOC_VERSION = 1

# ---------------------------------------------------------------------------
# Per-title writer locks (process-wide)
# ---------------------------------------------------------------------------

# A debounced progress push and a manual sync each use their OWN
# DriveBackend instance (the factory builds a fresh one for token
# freshness), so instance-level state — e.g. the listing cache — cannot
# serialize them. Drive's index is eventually consistent, so an
# interleaved replace (find -> create -> delete) can resolve an id that a
# concurrent writer already deleted (404) and leave two same-name files
# behind. A process-wide lock per storage key serializes the whole
# replace for that title.
_WRITER_LOCKS: dict[str, threading.Lock] = {}
_WRITER_LOCKS_GUARD = threading.Lock()


def _writer_lock(key: str) -> threading.Lock:
    """Per-key writer lock shared across all backend instances."""
    with _WRITER_LOCKS_GUARD:
        return _WRITER_LOCKS.setdefault(key, threading.Lock())


# ---------------------------------------------------------------------------
# Key helpers
# ---------------------------------------------------------------------------

def make_key(t_type: str, tmdb_id: int) -> str:
    """Build a storage key: ``"movie:603"``."""
    return f"{t_type}:{tmdb_id}"


def parse_key(key: str) -> tuple[str, int]:
    """Split ``"movie:603"`` -> ``("movie", 603)``.

    Raises ValueError if the key has no colon or a non-integer id.
    """
    if ":" not in key:
        raise ValueError(f"malformed key (no ':'): {key!r}")
    t_type, _, id_str = key.partition(":")
    try:
        tmdb_id = int(id_str)
    except ValueError:
        raise ValueError(f"malformed key (non-integer id): {key!r}") from None
    return t_type, tmdb_id


# ---------------------------------------------------------------------------
# Doc helpers
# ---------------------------------------------------------------------------

def now_iso() -> str:
    """UTC timestamp in canonical ISO 8601 with 'Z' suffix.

    WHY "Z" (not space-separated, no offset): cloud docs use one canonical
    UTC format so LWW timestamp comparison (P-M3) is a plain lexicographic
    compare. The DB uses SQLite's datetime('now') (space, no Z); P-M3
    normalizes DB<->doc timestamps -- do not reconcile here.
    """
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def build_doc(
    *,
    tmdb_id: int,
    type: str,
    title: dict,
    watch: list[dict],
    device: str | None,
) -> dict:
    """Assemble a versioned per-title doc for storage."""
    return {
        "version": DOC_VERSION,
        "key": make_key(type, tmdb_id),
        "tmdb_id": tmdb_id,
        "type": type,
        "title": title,
        "watch": watch,
        "updated_at": now_iso(),
    }


def doc_is_valid(doc: dict) -> bool:
    """True iff *doc* is a dict with ``version == DOC_VERSION``."""
    return isinstance(doc, dict) and doc.get("version") == DOC_VERSION


def _is_num(value) -> bool:
    # bool counts: completed has always been read as 0/1 or true/false.
    return isinstance(value, (int, float))


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def doc_problem(doc) -> str | None:
    """Why sync must leave *doc* alone, or None when it can be merged.

    A field that isn't there is fine, and so is one we don't know: both
    happen between versions of the app. The wrong kind of value is not:
    merging would fail halfway, and writing our own doc over it would lose
    what it holds."""
    if not isinstance(doc, dict):
        return "not a doc (no object at the top)"
    version = doc.get("version")
    if version is not None:
        if not _is_num(version) or isinstance(version, bool):
            return "its version isn't a number"
        if version > DOC_VERSION:
            return ("written by a newer version of Home Media (format "
                    f"{version}, this one reads {DOC_VERSION}): update this PC")
    if not _is_int(doc.get("tmdb_id")):
        return "tmdb_id isn't a number"
    title = doc.get("title")
    if title is not None and not isinstance(title, dict):
        return "title isn't an object"
    title = title or {}
    if (doc.get("type") or title.get("type")) not in ("movie", "tv"):
        return "type isn't movie or tv"
    for name in ("title", "year", "imdb_id", "overview", "poster_path",
                 "backdrop_path", "device"):
        if isinstance(title.get(name), (dict, list)):
            return f"title.{name} isn't text or a number"
    if not isinstance(title.get("updated_at"), (str, type(None))):
        return "title.updated_at isn't text"
    watch = doc.get("watch")
    if watch is not None and not isinstance(watch, list):
        return "watch isn't a list"
    for w in watch or []:
        if not isinstance(w, dict):
            return "a watch entry isn't an object"
        for name in ("season", "episode"):
            if w.get(name) is not None and not _is_int(w[name]):
                return f"a watch entry's {name} isn't a whole number"
        for name in ("position_ms", "duration_ms", "completed"):
            if not _is_num(w.get(name, 0)):
                return f"a watch entry's {name} isn't a number"
        for name in ("completed_at", "device", "updated_at"):
            if not isinstance(w.get(name), (str, type(None))):
                return f"a watch entry's {name} isn't text"
    if not isinstance(doc.get("hidden_at"), (str, type(None))):
        return "hidden_at isn't text"
    layout = doc.get("season_layout")
    if layout is not None:
        if not isinstance(layout, dict):
            return "season_layout isn't an object"
        for name in ("choice", "chosen_at"):
            if not isinstance(layout.get(name), (str, type(None))):
                return f"season_layout.{name} isn't text"
    return None


# ---------------------------------------------------------------------------
# Backend interface
# ---------------------------------------------------------------------------

class StorageBackend(abc.ABC):
    """One per-title doc behind a swappable transport (local folder, Drive)."""

    # Names where the docs live (the Drive folder) for sync's record of the
    # versions it has read. None: versions aren't tracked, every doc is read.
    seen_scope: str | None = None

    def list_versions(self) -> dict[str, str] | None:
        """{key: version} for every stored doc, where a version changes
        whenever the doc is written; None when the backend can't tell, and
        then sync reads every doc."""
        return None

    def title_version(self, key: str) -> str | None:
        """list_versions()[key], or None when there is no doc (or the
        backend doesn't track versions)."""
        return None

    def duplicates(self) -> set[str]:
        """Keys stored more than once (only possible on Drive)."""
        return set()

    def read_copies(self, key: str, *, missing_ok: bool = False) -> list[dict]:
        """Every stored copy of *key*'s doc, oldest first; [] when absent."""
        doc = self.read_title(key)
        return [] if doc is None else [doc]

    @abc.abstractmethod
    def list_titles(self) -> list[str]:
        """Return all stored keys."""
        ...

    @abc.abstractmethod
    def read_title(self, key: str) -> dict | None:
        """Return the doc dict for *key*, or None if not present."""
        ...

    @abc.abstractmethod
    def write_title(self, key: str, data: dict, *,
                    deadline: float | None = None) -> str | None:
        """Atomically persist *data* under *key*. Returns the new doc's
        version, as list_versions will show it, or None when not known.

        *deadline* (a time.monotonic() value) is for writes made while the
        app closes: a backend whose write can't be cut short safely raises
        WriteSkipped, having changed nothing, when too little time is left
        to finish it.
        """
        ...

    @abc.abstractmethod
    def delete_title(self, key: str) -> None:
        """Remove *key*; no-op if absent."""
        ...


# ---------------------------------------------------------------------------
# Local folder backend
# ---------------------------------------------------------------------------

class LocalFolderBackend(StorageBackend):
    """Per-title JSON on disk: ``root/movies/{id}.json``, ``root/shows/{id}.json``."""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        # Create both type subdirs up front so list_titles can glob safely.
        (self.root / "movies").mkdir(parents=True, exist_ok=True)
        (self.root / "shows").mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        t_type, tmdb_id = parse_key(key)
        subdir = "movies" if t_type == "movie" else "shows"
        return self.root / subdir / f"{tmdb_id}.json"

    def list_titles(self) -> list[str]:
        keys: list[str] = []
        for subdir, t_type in (("movies", "movie"), ("shows", "tv")):
            for p in sorted((self.root / subdir).glob("*.json")):
                keys.append(make_key(t_type, int(p.stem)))
        return keys

    def read_title(self, key: str) -> dict | None:
        path = self._path(key)
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def write_title(self, key: str, data: dict, *,
                    deadline: float | None = None) -> str | None:
        # A local write is instant, so *deadline* never stops it.
        # Atomic: write to .tmp then os.replace so a crash never leaves a
        # truncated title file.
        path = self._path(key)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(str(tmp), str(path))
        return None

    def delete_title(self, key: str) -> None:
        path = self._path(key)
        path.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# Drive backend (Google Drive API v3)
# ---------------------------------------------------------------------------

# httpx's default is 5 s for every phase. Drive sometimes takes longer to
# send a small doc: on 2026-12-09 and 2026-12-10 a sync lost 1 and then 4
# titles to "ReadTimeout: The read operation timed out".
DRIVE_TIMEOUT = httpx.Timeout(15.0, connect=10.0)
# A GET that times out is tried once more (reads change nothing on Drive).
# Writes are not retried: a create that timed out may still have landed.
DRIVE_GET_TRIES = 2
# A title with this many files or more has deletes that keep failing: each
# further push would add one, so then the older ones have to go first.
MAX_COPIES = 4


class WriteSkipped(Exception):
    """A write wasn't started because its deadline was too close: nothing
    was changed, and the title is pushed by a later sync."""


class DriveBackend(StorageBackend):
    """Per-title JSON on Google Drive, same layout as LocalFolderBackend:
    a root folder containing ``movies/`` and ``shows/`` subfolders, one
    JSON file per title (``<tmdb_id>.json``).

    The root folder MUST contain both subfolders; a missing subfolder
    raises RuntimeError on first use.

    The backend takes a ready access token (the OAuth connect/refresh
    flow is P-M4) and sends ``Authorization: Bearer <token>`` on every
    request.
    """

    def __init__(self, access_token: str, root_folder_id: str,
                 *, base_url: str = "https://www.googleapis.com/drive/v3",
                 upload_base_url: str = "https://www.googleapis.com/upload/drive/v3",
                 client: httpx.Client | None = None,
                 upload_client: httpx.Client | None = None,
                 timeout: httpx.Timeout = DRIVE_TIMEOUT,
                 get_tries: int = DRIVE_GET_TRIES):
        self.access_token = access_token
        self.root_folder_id = root_folder_id
        # The full sync and the startup pull use the defaults (15 s, one
        # retry). Closing the app uses a short timeout and no retry (see
        # make_cloud_backend(timeout=...)): the frontend gives the quit sync
        # 15 s, and the shell kills the backend 5 s after asking it to stop.
        self._get_tries = max(1, get_tries)
        # A replace is create (POST + PUT), then delete. While the app
        # closes, a write is only started when the two create requests fit
        # before the deadline: a create that's cut off is wasted.
        self._write_reserve_s = 2 * (timeout.read or DRIVE_TIMEOUT.read)
        self.client = (
            client if client is not None
            else httpx.Client(verify=tls.context(), base_url=base_url, timeout=timeout)
        )
        # File CONTENT goes to the upload endpoint (upload/drive/v3); the
        # plain drive/v3 endpoint only does metadata and cannot parse a
        # multipart body (it answers "Parse Error").
        self.upload_client = (
            upload_client if upload_client is not None
            else httpx.Client(verify=tls.context(), base_url=upload_base_url, timeout=timeout)
        )
        # Folder ids are stable for the app's lifetime; caching them spares
        # a lookup request on every title operation.
        self._folders: dict[str, str] = {}
        # Per-subfolder file listing (subfolder id -> {name: file dict}),
        # cached so a sync pass lists each subfolder once instead of running
        # a Drive search per title. Guarded by _files_lock: parallel sync
        # workers may race the first listing of a subfolder.
        self._files_cache: dict[str, dict[str, dict]] = {}
        self._files_lock = threading.Lock()
        self.seen_scope = f"drive:{root_folder_id}"

    # -- transport helpers --------------------------------------------------

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.access_token}"}

    def _check(self, resp: httpx.Response) -> None:
        # Surface 4xx/5xx loudly instead of swallowing: P-M4 reports sync
        # status from this exception.
        if resp.status_code >= 400:
            raise RuntimeError(f"Drive API {resp.status_code}: {resp.text[:200]}")

    def _get(self, path: str, *, params: dict | None = None) -> httpx.Response:
        for attempt in range(1, self._get_tries + 1):
            try:
                resp = self.client.get(path, params=params,
                                       headers=self._headers())
                break
            except httpx.TimeoutException:
                if attempt == self._get_tries:
                    raise
        self._check(resp)
        return resp

    # -- folder + file lookups ----------------------------------------------

    def _subfolder(self, name: str) -> str:
        """Resolve (and cache) the id of the root's ``name`` subfolder."""
        cached = self._folders.get(name)
        if cached is not None:
            return cached
        q = (f"'{self.root_folder_id}' in parents and "
             f"mimeType='application/vnd.google-apps.folder' and name='{name}'")
        resp = self._get("/files", params={"q": q, "fields": "files(id,name)"})
        files = resp.json().get("files", [])
        if not files:
            raise RuntimeError(
                f"Drive root {self.root_folder_id!r} has no {name!r} subfolder")
        self._folders[name] = files[0]["id"]
        return self._folders[name]

    @staticmethod
    def _subdir_for(t_type: str) -> str:
        return "movies" if t_type == "movie" else "shows"

    def _list_subfolder(self, subfolder_id: str) -> dict[str, dict]:
        """The subfolder's files as ``{name: [{"id", "name",
        "modifiedTime"}, ...]}``, oldest first, cached. Nearly always one
        file per name; Drive allows several, and a write whose listing
        didn't show the newest file yet leaves two (2026-12-23).

        One listing request per subfolder per backend instance: every
        per-title operation resolves its file from this map instead of a
        per-call Drive search. Double-checked under the lock so parallel
        sync workers don't race a redundant first listing.
        """
        cached = self._files_cache.get(subfolder_id)
        if cached is not None:
            return cached
        with self._files_lock:
            cached = self._files_cache.get(subfolder_id)
            if cached is not None:
                return cached
            files: dict[str, list[dict]] = {}
            page_token: str | None = None
            while True:
                q = (f"'{subfolder_id}' in parents and "
                     f"mimeType='application/json' and trashed=false")
                # modifiedTime comes free with the listing: list_versions
                # uses it so sync downloads only the docs that changed.
                params: dict = {"q": q,
                                "fields": "files(id,name,modifiedTime),nextPageToken"}
                if page_token:
                    params["pageToken"] = page_token
                resp = self._get("/files", params=params)
                data = resp.json()
                for f in data.get("files", []):
                    files.setdefault(f["name"], []).append(
                        {"id": f["id"], "name": f["name"],
                         "modifiedTime": f.get("modifiedTime")})
                page_token = data.get("nextPageToken")
                if not page_token:
                    break
            for copies in files.values():
                copies.sort(key=lambda f: (f["modifiedTime"] or "", f["id"]))
            self._files_cache[subfolder_id] = files
            return files

    def _find_files(self, subfolder_id: str, stem: str) -> list[dict]:
        # Resolve from the cached folder listing (one request per subfolder
        # per instance) instead of a per-call Drive search.
        return self._list_subfolder(subfolder_id).get(stem + ".json", [])

    def _files_of(self, key: str) -> list[dict]:
        t_type, tmdb_id = parse_key(key)
        return self._find_files(self._subfolder(self._subdir_for(t_type)), str(tmdb_id))

    # -- StorageBackend -------------------------------------------------------

    def list_titles(self) -> list[str]:
        keys: list[str] = []
        for subdir, t_type in (("movies", "movie"), ("shows", "tv")):
            fid = self._subfolder(subdir)
            # Reuse the cached listing: no extra requests beyond the one
            # _list_subfolder issues per subfolder.
            for name in self._list_subfolder(fid):
                stem = name.rsplit(".", 1)[0]
                try:
                    keys.append(make_key(t_type, int(stem)))
                except ValueError:
                    continue
        return keys

    @staticmethod
    def _version(copies: list[dict]) -> str:
        """One "id@modifiedTime" per copy."""
        return ",".join(f"{f['id']}@{f.get('modifiedTime') or ''}" for f in copies)

    @staticmethod
    def _version_ids(version: str | None) -> list[str]:
        return [v.split("@", 1)[0] for v in version.split(",")] if version else []

    def list_versions(self) -> dict[str, str] | None:
        """From the cached listing (no extra request after list_titles).
        Every write replaces the file (create + delete), so the id alone
        changes on each write; modifiedTime is kept with it in case a file
        is ever updated in place."""
        out: dict[str, str] = {}
        for subdir, t_type in (("movies", "movie"), ("shows", "tv")):
            fid = self._subfolder(subdir)
            for name, copies in self._list_subfolder(fid).items():
                stem = name.rsplit(".", 1)[0]
                try:
                    key = make_key(t_type, int(stem))
                except ValueError:
                    continue
                out[key] = self._version(copies)
        return out

    def title_version(self, key: str) -> str | None:
        return self._version(self._files_of(key)) or None

    def duplicates(self) -> set[str]:
        return {k for k, v in (self.list_versions() or {}).items()
                if len(self._version_ids(v)) > 1}

    def read_title(self, key: str) -> dict | None:
        """The newest copy."""
        copies = self._files_of(key)
        if not copies:
            return None
        return self._read_file(copies[-1]["id"])

    def _read_file(self, file_id: str) -> dict:
        resp = self._get(f"/files/{file_id}", params={"alt": "media"})
        return json.loads(resp.content)

    def read_copies(self, key: str, *, missing_ok: bool = False) -> list[dict]:
        """A copy that isn't valid JSON is left out while another one is
        fine; ValueError when none is. *missing_ok* leaves out a copy that's
        gone (404) since the listing."""
        docs: list[dict] = []
        corrupt: ValueError | None = None
        for f in self._files_of(key):
            try:
                docs.append(self._read_file(f["id"]))
            except ValueError as e:
                corrupt = e
            except RuntimeError as e:
                if not (missing_ok and "404" in str(e)):
                    raise
        if corrupt is not None and not docs:
            raise corrupt
        return docs

    def write_title(self, key: str, data: dict, *,
                    deadline: float | None = None,
                    replaces: tuple[str | None, ...] | None = None) -> str | None:
        """*replaces*: the versions whose content is in *data*. Only those
        files are deleted, listed or not: a file this PC wrote moments ago
        can be missing from Drive's listing, and one the other PC just wrote
        must stay (the next sync merges the two). None: every listed copy."""
        t_type, tmdb_id = parse_key(key)
        fid = self._subfolder(self._subdir_for(t_type))
        name = f"{tmdb_id}.json"
        content = json.dumps(data, indent=2, sort_keys=True).encode("utf-8")
        meta: dict = {"name": name, "mimeType": "application/json",
                      "parents": [fid]}
        # Serialize the whole replace (find + create + delete) per title:
        # a concurrent writer on a separate backend instance (progress
        # push vs manual sync) could otherwise resolve the same old file,
        # and both would leave their new one.
        with _writer_lock(key):
            if replaces is None:
                old_ids = [f["id"] for f in self._find_files(fid, str(tmdb_id))]
            else:
                old_ids = list(dict.fromkeys(
                    i for v in replaces for i in self._version_ids(v)))
            # Checked after the lookups (a slow one only fails the write).
            # Each delete after the first needs room as well, to keep to
            # the time closing the app may take.
            reserve_s = self._write_reserve_s * (1 + max(0, len(old_ids) - 1) / 2)
            if (deadline is not None
                    and time.monotonic() + reserve_s > deadline):
                raise WriteSkipped(f"{key}: too close to the deadline")
            # Invalidate the cached listing BEFORE mutating: replace-on-
            # update (create + delete) changes the file id, so a stale
            # entry would 404 on the next read.
            self._files_cache.pop(fid, None)
            if len(old_ids) >= MAX_COPIES:
                for old_id in old_ids[:-1]:
                    self._delete_old(old_id)
                old_ids = old_ids[-1:]
            # Update = replace. In-place content updates (PUT /files/{id})
            # are unroutable on this network (HTML 404). The new file comes
            # first: a refusal (Drive full, 5xx) or a kill in between leaves
            # two files, which the next sync merges, and never none.
            created = self._resumable_create(meta, content)
            for old_id in old_ids:
                try:
                    self._delete_old(old_id)
                except (RuntimeError, httpx.HTTPError) as e:
                    # The new doc is there, so the write worked.
                    log.warning("drive: the old file of %s wasn't deleted; the next "
                                "sync tidies up: %s", key, e)
        # Without both, the version can't match the listing's.
        if created.get("id") and created.get("modifiedTime"):
            return self._version([created])
        return None

    def _delete_old(self, fid: str) -> None:
        """Delete a replaced file. A 404 is fine: another writer, or a
        delete by hand, already removed it."""
        try:
            self._delete_file(fid)
        except RuntimeError as e:
            if "404" not in str(e):
                raise

    def _delete_file(self, fid: str) -> None:
        resp = self.client.delete(f"/files/{fid}", headers=self._headers())
        self._check(resp)

    def _resumable_create(self, meta: dict, content: bytes) -> dict:
        """Create a file via the resumable protocol: POST the metadata to
        open a session, then PUT the raw media to the session URL from the
        ``Location`` header. Returns the created file's id and
        modifiedTime ({} if the answer can't be read: the file is there).

        Multipart/related uploads were silently dropping the media part on
        this network (file created, size 0), so uploads use the resumable
        protocol -- the same one the official clients use for big files.
        """
        headers = self._headers()
        resp = self.upload_client.post("/files",
                                       params={"uploadType": "resumable",
                                               "fields": "id,modifiedTime"},
                                       headers=headers, json=meta)
        self._check(resp)
        session = resp.headers.get("Location")
        if not session:
            raise RuntimeError("Drive upload: response missing Location")
        resp = self.upload_client.put(session, headers=headers,
                                      content=content)
        self._check(resp)
        try:
            created = resp.json()
        except ValueError:
            return {}
        return created if isinstance(created, dict) else {}

    def delete_title(self, key: str) -> None:
        t_type, tmdb_id = parse_key(key)
        fid = self._subfolder(self._subdir_for(t_type))
        copies = self._find_files(fid, str(tmdb_id))
        if not copies:
            return
        # Invalidate the cached listing before deleting: a concurrent read
        # must re-list and see the file gone, not the stale id.
        self._files_cache.pop(fid, None)
        for f in copies:
            self._delete_file(f["id"])


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------

def create_backend(settings: dict,
                   timeout: httpx.Timeout | None = None) -> StorageBackend:
    """Pick a StorageBackend from app settings.

    ``settings["storage_backend"]`` selects the transport:
    - ``"local"`` (default) -> LocalFolderBackend
    - ``"drive"``           -> DriveBackend (needs ``drive_access_token``
      and ``drive_root_folder_id``; OAuth acquisition is P-M4)

    *timeout* replaces Drive's default (15 s, one retry for reads) with a
    short one and no retry: for the pushes made while the app closes.
    """
    backend_name = settings.get("storage_backend", "local")
    if backend_name == "local":
        root = settings.get("storage_local_root", "data/storage")
        return LocalFolderBackend(root)
    if backend_name == "drive":
        if timeout is not None:
            return DriveBackend(settings["drive_access_token"],
                                settings["drive_root_folder_id"],
                                timeout=timeout, get_tries=1)
        return DriveBackend(settings["drive_access_token"],
                            settings["drive_root_folder_id"])
    raise ValueError(f"unknown storage_backend: {backend_name!r}")
