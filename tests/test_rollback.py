"""Permanent History and its fixed seven-day rollback policy. Only temporary library files."""
from datetime import timedelta
from pathlib import Path

from sqlalchemy import event, select

from history_util import changes, say_so
from mediamaster import history
from mediamaster.db import new_session
from mediamaster.maintenance import prune
from mediamaster.models import ChangeSet, JournalOp, LibraryRoot, MediaFile, Setting, utcnow
from p10_fixtures import make_file


def test_cutoff_from_completion_and_page_cost(client, admin):
    now = utcnow()
    old = now - timedelta(days=400)
    with new_session() as db:
        for i in range(275):
            db.add(ChangeSet(batch=f"batch{i}", kind="sort", trigger="user", title=f"Change {i}",
                             created_at=old, finished_at=old if i == 0 else now, status="done"))
        db.add_all(JournalOp(batch="batch0", op="move", src=f"/old/{i}", dst=f"/new/{i}",
                             created_at=old, status="done") for i in range(511))
        db.commit()
        first = db.scalar(select(ChangeSet).where(ChangeSet.batch == "batch1"))
        end = now + timedelta(days=7)
        assert history.why_not(first, now=end - timedelta(microseconds=1)) is None
        assert history.why_not(first, now=end) == history.TOO_OLD
        assert first.id not in history.window_ids(db, end)
        assert first.id in history.window_ids(db, end - timedelta(microseconds=1))
        assert prune(db)["changes"] == 0
        counts = []
        def count(*args):
            counts.append(1)
        conn = db.connection()
        event.listen(conn, "before_cursor_execute", count)
        page = history.list_changes(db, revertible=True, limit=100, offset=150)
        event.remove(conn, "before_cursor_execute", count)
        assert len(counts) <= 3
        assert page["total"] == 274 and len(page["items"]) == 100
    page = client.get("/api/v1/history?offset=250&limit=50").json()
    assert page["total"] == 275 and page["rollback_days"] == 7
    last = page["items"][-1]
    assert last["title"] == "Change 0" and last["rollback_until"] is None
    detail = client.get(f"/api/v1/history/{last['id']}?offset=500&limit=100").json()
    assert detail["ops_total"] == 511 and len(detail["ops"]) == 11
    assert not any(o["can_revert"] for o in detail["ops"])
    assert changes(client, revertible="false") == [last]
    assert changes(client, q="/new/510") == [last]


def test_setting_changes_noop_conflict_and_per_step_rollback(client, admin):
    url = "/api/v1/settings"
    before = client.get(url).json()
    settings = {"duplicate_trash_days": 45, "compress_min_saving": 23}
    for _ in range(2):
        assert client.patch(url, json=settings).status_code == 200
    log = changes(client, kind="settings")
    assert len(log) == 1 and log[0]["counts"]["setting"] == 2
    cid = log[0]["id"]
    detail = client.get(f"/api/v1/history/{cid}").json()
    op = next(o for o in detail["ops"] if o["dst"].startswith("duplicate_trash_days"))
    result = say_so(client, f"/api/v1/history/ops/{op['id']}/revert")
    assert result.status_code == 200 and result.json()["put_back"] == 1, result.text
    assert client.get(url).json()["duplicate_trash_days"] == before["duplicate_trash_days"]
    assert client.get(url).json()["compress_min_saving"] == 23
    assert client.patch(url, json={"compress_min_saving": 34}).status_code == 200
    res = say_so(client, f"/api/v1/history/{cid}/revert")
    assert res.status_code == 409, res.text
    assert client.get(url).json()["compress_min_saving"] == 34
    newest = changes(client, kind="settings")[0]
    assert say_so(client, f"/api/v1/history/{newest['id']}/revert").status_code == 200
    assert client.get(url).json()["compress_min_saving"] == 23


def test_old_short_retention_and_manual_only(client, admin):
    with new_session() as db:
        for key, value in (("duplicate_trash_days", "1"), ("compress_keep_originals_days", "0")):
            db.merge(Setting(key=key, value=value, updated_at=utcnow()))
        db.commit()
    assert client.get("/api/v1/settings").json()["duplicate_trash_days"] == 7
    assert client.get("/api/v1/settings").json()["compress_keep_originals_days"] == 7
    res = client.patch("/api/v1/settings", json={"compress_keep_originals_days": -1})
    assert res.json()["compress_keep_originals_days"] == -1


def test_queued_revert_checks_deadline_again(client, admin, monkeypatch):
    from mediamaster.activity import writer

    url = "/api/v1/settings"
    client.patch(url, json={"duplicate_trash_days": 60})
    change = changes(client, kind="settings")[0]
    revert = f"/api/v1/history/{change['id']}/revert"
    token = client.post(revert).json()["preview_token"]
    submit = writer.start

    def after_expiry(*args, **kwargs):
        with new_session() as s:
            s.get(ChangeSet, change["id"]).finished_at = utcnow() - timedelta(days=8)
            s.commit()
        return submit(*args, **kwargs)

    monkeypatch.setattr(writer, "start", after_expiry)
    response = client.post(revert, params={"preview": False, "preview_token": token})
    assert response.status_code == 409 and "seven-day" in response.json()["detail"]
    assert client.get(url).json()["duplicate_trash_days"] == 60
    assert len(changes(client)) == 1


def test_template_edit_and_rollback(client, admin):
    url = "/api/v1/templates"
    before = client.get(url).json()
    other = next(p["id"] for p in before["presets"] if p["id"] != before["preset"])
    assert client.put(url, json={"preset": other}).json()["preset"] == other
    change = changes(client, kind="settings")[0]
    assert change["title"] == "Updated naming templates"
    result = say_so(client, f"/api/v1/history/{change['id']}/revert")
    assert result.status_code == 200, result.text
    assert client.get(url).json() == before


def test_lock_rollback_then_quarantine_revert_revives_file(client, admin, tmp_path):
    from mediamaster.filemgr import delete
    from mediamaster.filemgr.locks import is_locked

    path = make_file(tmp_path / "Lib" / "Movie.mkv", 300, 7)
    original = path.read_bytes()
    st = path.stat()
    with new_session() as db:
        db.add(LibraryRoot(category="movie", path=str(path.parent), organize_in_place=True,
                           deletions_allowed=True))
        m = MediaFile(path=str(path), unit_path=str(path), unit_kind="file", role="video",
                      dev=st.st_dev, inode=st.st_ino, size=st.st_size, mtime=st.st_mtime, state="applied",
                      first_seen_at=utcnow(), last_seen_at=utcnow(), updated_at=utcnow())
        db.add(m)
        db.commit()
        mid = m.id
    body = {"selection": {"ids": [mid]}, "locked": True}
    for _ in range(2):
        assert client.post("/api/v1/items/lock", json=body).status_code == 200
    log = changes(client, kind="locks")
    assert len(log) == 1
    res = say_so(client, f"/api/v1/history/{log[0]['id']}/revert")
    assert res.status_code == 200, res.text
    with new_session() as db:
        assert is_locked(str(path), db) is None
        ch = history.Change(db, "remove-test", "remove")
        assert delete.run_items(ch, delete.plan_items(db, [mid])) == (1, [])
        cid = ch.finish().id
        assert not path.exists() and db.get(MediaFile, mid).gone_at
    res = say_so(client, f"/api/v1/history/{cid}/revert")
    assert res.status_code == 200 and res.json()["restored"] == 1, res.text
    assert path.read_bytes() == original
    with new_session() as db:
        m = db.get(MediaFile, mid)
        assert Path(m.path) == path and m.gone_at is None
    assert client.post(f"/api/v1/history/{cid}/revert").status_code == 409
