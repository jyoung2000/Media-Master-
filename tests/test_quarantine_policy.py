"""Exercise deletion policy on isolated libraries, including the irreversible opt-out."""
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from dup_util import add_file, make_group, setup_library, write
from history_util import changes, say_so
from mediamaster import history
from mediamaster.db import new_session
from mediamaster.duplicates import executor
from mediamaster.maintenance import nightly
from mediamaster.models import ChangeSet, DuplicateGroup, JournalOp, utcnow

SETTINGS = "/api/v1/settings"
DELETE = "/api/v1/items/delete"
DUPS = "/api/v1/duplicates/execute"


def switch(client, enabled):
    r = client.patch(SETTINGS, json={"quarantine_enabled": enabled})
    assert r.status_code == 200, r.text
    assert r.json()["quarantine_enabled"] is enabled
    assert client.get(SETTINGS).json()["duplicate_trash"] is enabled


@pytest.fixture
def library(client, tmp_path):
    return setup_library(client, tmp_path)["movies"]


def video(library, name):
    path = write(library / name / (name + ".mkv"), b"temporary media" * 200)
    with new_session() as db:
        mid = add_file(db, path).id
        db.commit()
    return path, {"selection": {"ids": [mid]}}


def duplicates(library, monkeypatch):
    monkeypatch.setattr(executor, "_default_probe", lambda _: {
        "duration": 60, "audio_langs": ["eng"], "audio_codecs": ["aac"], "has_video": True,
    })
    keep = write(library / "Keep" / "Example.mkv", b"identical fixture" * 400)
    copy = write(library / "Second" / "Example.mkv", keep.read_bytes())
    with new_session() as db:
        gid = make_group(db, [keep, copy], keep)
        db.get(DuplicateGroup, gid).kind = "exact"
        db.commit()
    return keep, copy, {"group_ids": [gid]}


def recover(client, path, expected):
    found = changes(client, q=str(path), revertible="true")
    assert len(found) == 1 and found[0]["rollback_until"]
    assert say_so(client, f"/api/v1/history/{found[0]['id']}/revert").status_code == 200
    assert path.read_bytes() == expected
    assert not changes(client, q=str(path), revertible="true")


def test_default_duplicate_and_file_undo_even_with_switch_off(client, library, monkeypatch):
    defaults = client.get(SETTINGS).json()
    assert defaults["quarantine_enabled"] is True and defaults["duplicate_trash_days"] == 7
    assert client.patch(SETTINGS, json={"quarantine_enabled": "false"}).status_code == 422
    keep, copy, group = duplicates(library, monkeypatch)
    path, body = video(library, "Test")
    data = path.read_bytes()
    assert client.post(DELETE, json=body).json()["job"]["status"] == "done"
    assert client.post(DUPS, json=group).json()["executed"] == 1
    assert keep.exists() and not copy.exists() and not path.exists()
    switch(client, False)
    q = client.get("/api/v1/quarantine").json()
    assert {i["why"] for i in q["items"]} == {"deleted", "duplicate"}
    for item in q["items"]:
        assert item["purge_after"] == item["protected_until"]
        assert Path(item["quarantine_path"]).is_file()
    recover(client, copy, keep.read_bytes())
    recover(client, path, data)
    assert client.get("/api/v1/quarantine").json()["recorded_total"] == 0


@pytest.mark.parametrize("duplicate", [True, False])
def test_off_requires_consent_and_same_plan(client, library, monkeypatch, duplicate):
    if duplicate:
        url = DUPS
        keeper, path, body = duplicates(library, monkeypatch)
    else:
        url = DELETE
        path, body = video(library, "Permanent")
    before = client.post(url, json={**body, "preview": True}, params={"preview": True}).json()
    switch(client, False)
    def remove(token, consent):
        return client.post(url, params={"preview": False, "confirm_permanent": consent},
                           json={**body, "preview": False, "preview_token": token})
    assert remove(None, True).status_code == 409
    assert remove(before["preview_token"], True).status_code == 409
    plan = client.post(url, json={**body, "preview": True}, params={"preview": True}).json()
    assert plan["ops"][0]["op"] == "delete"
    token = plan["preview_token"]
    assert remove(token, False).status_code == 409
    switch(client, True)
    assert remove(token, True).status_code == 409 and path.exists()
    switch(client, False)
    assert remove(token, True).status_code == 200
    assert not path.exists()
    if duplicate:
        assert keeper.exists()
    entry = changes(client, q=str(path))[0]
    assert entry["permanent"] and not entry["revertible"]
    assert changes(client, q=str(path), revertible="true") == []


def test_nightly_cleanup_respects_completion_deadline_and_preserves_log(client, library):
    path, body = video(library, "Expiry")
    assert client.post(DELETE, json=body).json()["job"]["status"] == "done"
    with new_session() as db:
        row = db.scalar(select(JournalOp).where(JournalOp.op == "quarantine"))
        change = db.scalar(select(ChangeSet).where(ChangeSet.batch == row.batch))
        dest = Path(row.dst)
        # The first file may have been moved long before a large batch ended.
        row.created_at = utcnow() - timedelta(days=2)
        db.commit()
        end = history.rollback_until(change)
        assert nightly(db, now=end - timedelta(microseconds=1))["quarantine"]["deleted"] == 0
        assert dest.exists()
        assert nightly(db, now=end + timedelta(seconds=1))["quarantine"]["deleted"] == 1
        assert not dest.exists()
        db.expire_all()
        assert db.get(ChangeSet, change.id) is not None


def test_reenable_during_confirmation_leaves_media_in_place(client, library, monkeypatch):
    path, body = video(library, "Queued")
    switch(client, False)
    plan = client.post(DELETE, json={**body, "preview": True}).json()
    original = executor.check_permanent

    def reenable(db, *args):
        from mediamaster.settings_store import set_setting
        with new_session() as other:
            set_setting(other, "quarantine_enabled", True)
            other.commit()
        original(db, *args)

    monkeypatch.setattr(executor, "check_permanent", reenable)
    result = client.post(DELETE + "?confirm_permanent=true",
                         json={**body, "preview": False, "preview_token": plan["preview_token"]})
    assert result.status_code == 200 and path.exists()
    assert result.json()["job"]["result"], result.json()["job"]
    assert "Quarantine was switched on" in result.json()["job"]["result"]["refused"][0]["reason"]
    assert not changes(client, q=str(path), revertible="true")


def test_suspicious_alias_defaults_to_quarantine_and_checks_consent(client, library):
    from test_suspicious import EXE, items, scan
    path = write(library / "A" / "run.exe", EXE)
    scan(client)
    body = {"ids": [items(client)[0]["id"]]}
    url = "/api/v1/suspicious/remove"
    switch(client, False)
    prev = client.post(url + "?preview=true", json=body).json()
    assert prev["ops"][0]["op"] == "delete"
    token = prev["preview_token"]
    for route in (url, "/api/v1/suspicious/delete"):
        assert client.post(route + "?preview=false&preview_token=" + token, json=body).status_code == 409
    assert path.exists()
    switch(client, True)
    assert client.post(url, json=body).json()["moved"] == 1
    recover(client, path, EXE)
