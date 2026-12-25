"""A push creates the new doc before it deletes the old one (v0.5.1).

It was the other way round: with Drive full, every title that changed lost
its doc until there was room again. Now a push that stops halfway leaves the
old doc, or two docs that the next sync merges.
"""
import httpx
import pytest

from app import storage
from app.sync import push_title
from tests.test_storage_drive import (BASE_URL, ROOT, TOKEN, UPLOAD_BASE_URL)
from tests.test_sync_changed_only import _backend, _position, _set_position, _sync, _two_pcs
from tests.test_sync_two_docs import _docs

KEY, NAME = "movie:372058", "372058.json"


def _failing(drv, method, status=403):
    """A backend on *drv* whose *method* requests are refused."""
    def handler(request):
        if request.method == method:
            return httpx.Response(status, json={"error": "refused"})
        return drv.handler(request)

    transport = httpx.MockTransport(handler)
    return storage.DriveBackend(
        TOKEN, ROOT,
        client=httpx.Client(base_url=BASE_URL, transport=transport),
        upload_client=httpx.Client(base_url=UPLOAD_BASE_URL, transport=transport))


def _change(db, position_ms, minute):
    _set_position(db, 372058, position_ms, f"2026-12-20 20:{minute:02d}:00")


def test_a_refused_create_leaves_the_old_doc(tmp_path):
    drv, a, b = _two_pcs(tmp_path)
    before = _docs(drv, NAME)
    _change(a, 1_000_000, 0)
    with pytest.raises(RuntimeError, match="403"):
        push_title(_failing(drv, "POST"), a, KEY)
    assert _docs(drv, NAME) == before
    # Room again: the change goes out.
    assert _sync(drv, a)[0]["pushed"] == 1
    assert [d["watch"][0]["position_ms"] for d in _docs(drv, NAME)] == [1_000_000]


def test_the_new_doc_is_there_before_the_old_one_goes(tmp_path):
    drv, a, b = _two_pcs(tmp_path)
    _change(a, 1_000_000, 0)
    sent = len(drv.requests)
    push_title(_backend(drv), a, KEY)
    assert [m for m, _ in drv.requests[sent:] if m != "GET"] == ["POST", "PUT", "DELETE"]
    assert len(_docs(drv, NAME)) == 1


@pytest.mark.parametrize("then", ["full sync", "push", "other PC"])
def test_a_failed_delete_is_tidied_up_by_the_next_sync(tmp_path, then):
    drv, a, b = _two_pcs(tmp_path)
    _change(a, 1_000_000, 0)
    assert push_title(_failing(drv, "DELETE", 503), a, KEY) is True
    assert len(_docs(drv, NAME)) == 2
    if then == "full sync":
        assert _sync(drv, a)[0]["error"] is None
    elif then == "push":
        _change(a, 1_100_000, 5)
        push_title(_backend(drv), a, KEY)
    else:
        assert _sync(drv, b)[0]["error"] is None
    assert len(_docs(drv, NAME)) == 1
    _sync(drv, a)
    _sync(drv, b)
    want = 1_100_000 if then == "push" else 1_000_000
    assert _position(a, 372058) == _position(b, 372058) == want
    # Settled.
    for db in (a, b, a):
        result, downloads = _sync(drv, db)
        assert (result["pushed"], result["error"]) == (0, None)
    assert downloads == 0


def test_deletes_that_keep_failing_dont_pile_up_files(tmp_path):
    drv, a, b = _two_pcs(tmp_path)
    refused = []
    for i in range(10):
        _change(a, 1_000_000 + i, i)
        try:
            push_title(_failing(drv, "DELETE"), a, KEY)
        except RuntimeError as e:
            refused.append(str(e))
    assert refused and len(_docs(drv, NAME)) == storage.MAX_COPIES
    # Once deleting works, one doc is left, with the newest position.
    _sync(drv, a)
    assert [d["watch"][0]["position_ms"] for d in _docs(drv, NAME)] == [1_000_009]
