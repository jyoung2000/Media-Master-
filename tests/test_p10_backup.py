"""Phase 10 part 4: the organization backup, format and export (plan §6.1 to §6.3, §6.10).

The format: a round trip; a truncated, damaged, newer, oversized or path-escaping file is refused whole
and changes nothing. The export: a job that changes no file and no setting, writes no media bytes and
no secret, and whose header counts equal the database's rows. Generated files under tmp_path (Linux)."""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import uuid
from pathlib import Path

import compress_util as cu
import pytest
from mediamaster.activity import runner as RUN
from mediamaster.activity.runner import runner
from mediamaster.backup import apply as IM
from mediamaster.backup import export as EX
from mediamaster.backup import format as F
from mediamaster.backup import plan as P
from mediamaster.backup.install import install_id
from mediamaster.config import get_settings
from mediamaster.db import new_session
from mediamaster.filemgr import identity as IDENT
from mediamaster.filemgr.locks import set_file_lock, set_folder_lock
from mediamaster.filemgr.rename import move_rows
from mediamaster.history import Change, ChangeSet
from mediamaster.models import (
    Identity,
    JournalOp,
    Lock,
    LibraryRoot,
    Match,
    MediaFile,
    Setting,
    SourceCredential,
    User,
    UserSession,
    WatchRule,
    utcnow,
)
from mediamaster.organize.apply import rename_noreplace
from mediamaster.settings_store import get_setting, set_setting
from p10_fixtures import make_file, tree_hashes
from sqlalchemy import delete, func, select

UID_A = "a" * 32
UID_B = "b" * 32
FP = "c" * 64


def _roots(movies: Path, tv: Path) -> list[dict]:
    return [
        {"category": "movie", "path": str(movies), "new_titles": False, "organize_in_place": True,
         "deletions_allowed": False, "checked_at": None},
        {"category": "tv", "path": str(tv), "new_titles": True, "organize_in_place": True,
         "deletions_allowed": False, "checked_at": "2026-11-29T10:00:00.000Z"},
    ]


def _file(root: Path, rel: str, uid: str = UID_A, **kw) -> dict:
    rec = {
        "type": "file", "uid": uid, "parent_uid": None, "name": rel.rsplit("/", 1)[-1], "category": "movie",
        "root": str(root), "rel": rel, "status": "applied", "match": None, "size": 1234,
        "mtime": 1700000000.5, "fingerprint": FP, "dev": 2049, "inode": 4242, "locked": False,
        "locked_by": None,
    }
    rec.update(kw)
    return rec


def _rules() -> list[dict]:
    return [
        {"type": "rule", "key": "naming", "value": {"preset": "plain", "movie": None, "tv": None, "colon": " - "}},
        {"type": "rule", "key": "folder_locks", "value": []},
    ]


def _json(obj) -> bytes:
    return json.dumps(obj, separators=(",", ":")).encode("utf-8") + b"\n"


def _header(roots: list[dict], *, files: int, rules: int, **kw) -> dict:
    h = {"type": "header", "format": "mediamaster-backup", "version": 1,
         "created_at": "2026-11-30T00:00:00.000Z", "app_version": "0.0.1", "install_id": "abcdef0123",
         "counts": {"files": files, "rules": rules}, "roots": roots}
    h.update(kw)
    return h


def _raw(path: Path, objs: list, *, trailer_sha: str | None = None, trailer_lines: int | None = None,
         trailer: bool = True) -> Path:
    """Write a gzip backup from raw records (no writer checks): the trailer is correct unless told not to."""
    lines = [_json(o) for o in objs]
    digest = hashlib.sha256(b"".join(lines)).hexdigest()
    data = b"".join(lines)
    if trailer:
        tr = {"type": "trailer", "lines": len(lines) if trailer_lines is None else trailer_lines,
              "sha256": digest if trailer_sha is None else trailer_sha}
        data += _json(tr)
    path.write_bytes(gzip.compress(data, mtime=0))
    return path


def _refused(path: Path) -> str:
    with pytest.raises(F.BackupRefused) as exc:
        F.read_backup(path)
    return str(exc.value)


def test_format_round_trip(tmp_path):
    movies, tv = tmp_path / "Movies", tmp_path / "TV"
    roots = _roots(movies, tv)
    matched = _file(movies, "Film (2001)/Film (2001).mkv", match={
        "source": "tmdb", "external_ids": {"tmdb": "603", "imdb": "tt0133093"}, "title": "Film",
        "year": 2001, "season": None, "episodes": [], "absolute": None})
    side = _file(movies, "Film (2001)/Film (2001).nfo", uid=UID_B, parent_uid=UID_A, size=300,
                 fingerprint=None, dev=None, inode=None, locked=True, locked_by=str(movies / "Film (2001)"))
    rules = [
        {"type": "rule", "key": "naming", "value": {"preset": "plain", "movie": None, "tv": None, "colon": " - "}},
        {"type": "rule", "key": "routing_rules", "value": [{"if": {"genre": "Anime"}, "to": "anime"}]},
        {"type": "rule", "key": "files_prefs", "value": {"columns": ["name", "size"]}},
        {"type": "rule", "key": "folder_locks", "value": [str(movies / "Film (2001)")]},
    ]
    dest = F.write_backup(tmp_path / "round.mmbackup", created_at="2026-11-30T00:00:00.000Z",
                          app_version="0.0.1", install_id="0f1e2d3c", roots=roots,
                          files=[matched, side], rules=rules)
    assert not (tmp_path / "round.mmbackup.part").exists()  # the spool is removed
    first = json.loads(gzip.decompress(dest.read_bytes()).split(b"\n", 1)[0])
    assert first["type"] == "header" and first["counts"] == {"files": 2, "rules": 4}

    back = F.read_backup(dest)
    assert back.header["install_id"] == "0f1e2d3c"
    assert back.header["roots"] == roots
    assert [r["path"] for r in back.files] == [str(movies / "Film (2001)/Film (2001).mkv"),
                                               str(movies / "Film (2001)/Film (2001).nfo")]
    got = {k: v for k, v in back.files[0].items() if k not in ("path", "type")}
    want = {k: v for k, v in matched.items() if k != "type"}
    want["match"] = {**want["match"], "episodes": tuple(want["match"]["episodes"])}  # held as a tuple (R3-M5)
    assert got == want
    assert back.files[1]["locked_by"] == str(movies / "Film (2001)")
    assert back.rules == rules


def test_truncated_wrong_version_oversized_absolute_dotdot_refused_whole(tmp_path, monkeypatch):
    movies, tv = tmp_path / "Movies", tmp_path / "TV"
    movies.mkdir()
    make_file(movies / "keep.mkv", 2000, 7)  # a file the refusals must not touch
    roots = _roots(movies, tv)
    good = F.write_backup(tmp_path / "good.mmbackup", created_at="2026-11-30T00:00:00.000Z",
                          app_version="0.0.1", install_id="abc123", roots=roots,
                          files=[_file(movies, "Film/Film.mkv")], rules=_rules())
    assert F.read_backup(good).files[0]["path"] == str(movies / "Film" / "Film.mkv")
    whole = good.read_bytes()
    bad = tmp_path / "bad"
    bad.mkdir()
    one = _file(movies, "Film/Film.mkv")
    refusals: dict[str, tuple[Path, str]] = {}
    (bad / "truncated.mmbackup").write_bytes(whole[: len(whole) // 2])
    refusals["truncated"] = (bad / "truncated.mmbackup", F.INCOMPLETE)
    refusals["no trailer"] = (_raw(bad / "no-trailer.mmbackup", [_header(roots, files=1, rules=2), one, *_rules()],
                                   trailer=False), F.INCOMPLETE)
    refusals["wrong trailer"] = (_raw(bad / "wrong-trailer.mmbackup",
                                      [_header(roots, files=1, rules=2), one, *_rules()],
                                      trailer_sha="0" * 64), F.INCOMPLETE)
    refusals["wrong line count"] = (_raw(bad / "lines.mmbackup", [_header(roots, files=1, rules=2), one, *_rules()],
                                         trailer_lines=99), F.INCOMPLETE)
    refusals["newer version"] = (_raw(bad / "newer.mmbackup", [_header(roots, files=1, rules=2, version=2),
                                                               one, *_rules()]),
                                 "This backup was made by a newer mediaMaster. Update mediaMaster to import it.")
    refusals["absolute path"] = (_raw(bad / "absolute.mmbackup", [
        _header(roots, files=1, rules=2), _file(movies, "/etc/passwd"), *_rules()]), F.BAD_PATH)
    refusals["dotdot path"] = (_raw(bad / "dotdot.mmbackup", [
        _header(roots, files=1, rules=2), _file(movies, "Film/../../escape.mkv"), *_rules()]), F.BAD_PATH)
    refusals["oversized line"] = (_raw(bad / "long.mmbackup", [
        _header(roots, files=1, rules=2), one,
        {"type": "rule", "key": "naming", "value": {"x": "y" * (F.MAX_LINE + 10)}}, _rules()[1]]), F.TOO_LARGE)
    refusals["long string"] = (_raw(bad / "string.mmbackup", [
        _header(roots, files=1, rules=2), one,
        {"type": "rule", "key": "naming", "value": "z" * (F.MAX_STRING + 1)}, _rules()[1]]), F.TOO_LARGE)
    before = tree_hashes(tmp_path)
    for name, (path, words) in refusals.items():
        assert _refused(path) == words, name
    monkeypatch.setattr(F, "MAX_FILE", 100)  # the whole file over the size limit
    assert _refused(good) == F.TOO_LARGE
    monkeypatch.undo()
    assert F.read_backup(good).files  # the good file still reads
    assert tree_hashes(tmp_path) == before  # nothing refused was changed, and nothing was written


def test_writer_refuses_a_bad_path_and_an_unknown_root(tmp_path):
    movies, tv = tmp_path / "Movies", tmp_path / "TV"
    w = F.BackupWriter(tmp_path / "w.mmbackup", created_at="2026-11-30T00:00:00.000Z", app_version="0.0.1",
                       install_id="abc", roots=_roots(movies, tv))
    with pytest.raises(F.RecordError) as exc:
        w.add_file(_file(movies, "../escape.mkv"))
    assert exc.value.kind == "path"
    with pytest.raises(F.RecordError):
        w.add_file(_file(tmp_path / "Elsewhere", "Film.mkv"))  # not one of the backup's folders
    assert F.rebuild_path(str(movies), "Film/Film.mkv") == str(movies / "Film" / "Film.mkv")
    for bad in ("/abs", "a/../b", "C:/x", "a\x01b", "a//b", "a/./b", "a\\b", "x" * 256):
        with pytest.raises(F.RecordError):
            F.check_rel(bad)


def test_install_id_is_made_once(client, admin):
    with new_session() as db:
        first = install_id(db)
        assert first and len(first) == 32
        assert install_id(db) == first
        assert get_setting(db, "install_id") == first


def _library(tmp_path: Path) -> None:
    movies, tv = tmp_path / "Movies", tmp_path / "TV"
    film = make_file(movies / "Film (2001)" / "Film (2001).mkv", 4000, 11)
    nfo = make_file(movies / "Film (2001)" / "Film (2001).nfo", 300, 12)
    ep = make_file(tv / "Show" / "Season 01" / "Show - S01E01.mkv", 2500, 13)
    gone = make_file(movies / "Old" / "Old.mkv", 900, 14)
    with new_session() as db:
        mr = LibraryRoot(category="movie", path=str(movies), organize_in_place=True, deletions_allowed=False)
        tr = LibraryRoot(category="tv", path=str(tv), organize_in_place=True, deletions_allowed=False,
                         new_titles=True)
        db.add_all([mr, tr])
        db.commit()
        db.add(WatchRule(path=str(tv), include_extensions="[]", ignore_patterns="[]", library_id=tr.id,
                         last_scan_at=utcnow()))
        def row(path: Path, role: str, size: int, **kw) -> MediaFile:
            st = path.stat()
            m = MediaFile(path=str(path), unit_path=str(path.parent), unit_kind="folder", role=role,
                          dev=st.st_dev, inode=st.st_ino, size=st.st_size, mtime=st.st_mtime,
                          state="applied", first_seen_at=utcnow(), last_seen_at=utcnow(), updated_at=utcnow(),
                          **kw)
            db.add(m)
            db.flush()
            return m

        mv = row(film, "video", 4000, category="movie")
        row(nfo, "sidecar", 300, category="movie", parent_uid=mv.uid)
        tvrow = row(ep, "video", 2500, category="tv", fingerprint=FP)
        gr = row(gone, "video", 900, category="movie")
        gr.gone_at = utcnow()  # quarantined or deleted: not exported
        db.commit()
        ident = Identity(category="tv", kind="series", source="tmdb", ext_id="123", title="Show", year=2020,
                         external_ids=json.dumps({"tmdb": "123", "tvdb": 456}), updated_at=utcnow())
        db.add(ident)
        db.flush()
        db.add(Match(media_file_id=tvrow.id, identity_id=ident.id, season=1, episodes="[1]", score=90,
                     method="title", decided_by="auto"))
        set_setting(db, "naming", {"preset": "plain", "movie": None, "tv": None, "colon": " - "})
        set_setting(db, "files_prefs", {"columns": ["name", "size"]})
        # Secrets and private data the export must never read: they must not show up in the file.
        set_setting(db, "api_key_hash", "APIHASH-7f3c9e51-never-exported")
        set_setting(db, "provider_keys", {"tmdb": "TMDBKEY-plain-never-exported"})
        db.add(SourceCredential(source_id="SRC", data="FERNET-CREDENTIAL-never-exported", updated_at=utcnow()))
        db.add(JournalOp(batch="batch-never-exported", op="move", src=str(film), dst=str(gone), status="done",
                         created_at=utcnow()))
        db.commit()
        set_folder_lock(db, str(tv / "Show"), True)
        set_file_lock(db, str(film), True)
        db.commit()


def _settings_snapshot() -> dict[str, str]:
    with new_session() as db:
        return {s.key: s.value for s in db.scalars(select(Setting))}


def test_export_changes_nothing_and_holds_no_secret(client, admin, tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("MEDIAMASTER_DATA_DIR", str(data))
    get_settings.cache_clear()
    _library(tmp_path)  # every setting and row the export must not copy is written before the snapshot
    with new_session() as db:
        install_id(db)  # made on first need, so it is part of the state before the export
        user_id = db.scalar(select(User.id).order_by(User.id).limit(1))
        db.add(UserSession(token_hash="SESSION-TOKEN-HASH-never-exported", user_id=user_id,
                           expires_at=utcnow()))
        db.commit()
    movies, tv = tmp_path / "Movies", tmp_path / "TV"
    before_tree = {"movies": tree_hashes(movies), "tv": tree_hashes(tv)}
    before_settings = _settings_snapshot()

    r = client.post("/api/v1/backup/export")
    assert r.status_code == 202, r.text
    job_id = r.json()["job"]["id"]
    job = runner.wait(job_id, timeout=120)
    assert job["status"] == "done", job
    assert job["result"]["files"] == 3 and job["result"]["rules"] == 3

    got = client.get(f"/api/v1/backup/export/{job_id}/download")
    assert got.status_code == 200, got.text
    out = tmp_path / "exported.mmbackup"
    out.write_bytes(got.content)
    plain = gzip.decompress(got.content)

    # no media bytes, no credential, key, session or journal value
    for media in (movies / "Film (2001)" / "Film (2001).mkv", tv / "Show" / "Season 01" / "Show - S01E01.mkv"):
        assert media.read_bytes()[:256] not in plain
    for secret in ("APIHASH-7f3c9e51", "TMDBKEY-plain", "FERNET-CREDENTIAL", "SESSION-TOKEN-HASH",
                   "batch-never-exported", "api_key_hash", "provider_keys", "SourceCredential"):
        assert secret.encode() not in plain, secret

    # the header counts equal the database's rows, and the records carry the match and the locks
    backup = F.read_backup(out)
    with new_session() as db:
        rows = db.scalar(select(func.count()).select_from(MediaFile).where(
            MediaFile.gone_at.is_(None), MediaFile.role.in_(("video", "sidecar"))))
    assert backup.header["counts"] == {"files": rows, "rules": 3} == {"files": 3, "rules": 3}
    assert len(backup.files) == rows
    assert {r["key"] for r in backup.rules} == {"naming", "files_prefs", "folder_locks"}
    by_name = {r["name"]: r for r in backup.files}
    assert by_name["Show - S01E01.mkv"]["match"]["external_ids"] == {"tmdb": "123", "tvdb": 456}
    assert list(by_name["Show - S01E01.mkv"]["match"]["episodes"]) == [1]
    assert by_name["Show - S01E01.mkv"]["locked"] is True
    assert by_name["Show - S01E01.mkv"]["locked_by"] == str(tv / "Show")
    assert by_name["Film (2001).mkv"]["locked"] is True
    assert by_name["Film (2001).nfo"]["parent_uid"] == by_name["Film (2001).mkv"]["uid"]
    assert all(r["fingerprint"] and len(r["fingerprint"]) == 64 for r in backup.files)
    assert backup.header["roots"][1]["checked_at"] is not None

    # nothing changed: the library trees and the settings are as they were
    assert {"movies": tree_hashes(movies), "tv": tree_hashes(tv)} == before_tree
    after_settings = _settings_snapshot()
    assert after_settings == before_settings
    assert not any(p.name.startswith("export-") for p in (data / ".mediamaster-tmp").glob("*"))  # removed on download


# --- import (plan §6.4 to §6.8): the plan, the preview, the apply, and History --------------------
#
# Each test builds its library with the app's own writers (scan, Change.journal, rename_noreplace,
# move_rows) on generated files under tmp_path, and runs the import through the routes.

OCTET = {"content-type": "application/octet-stream"}


@pytest.fixture
def lib(client, admin, tmp_path):
    base = cu.library(client, tmp_path)
    with new_session() as db:
        base["ids"] = {r.category: r.id for r in db.scalars(select(LibraryRoot))}
    return base


def _scan(client, lib: dict, cat: str = "movie") -> None:
    r = client.post(f"/api/v1/libraries/{lib['ids'][cat]}/scan?wait=true")
    assert r.status_code == 200, r.text


def _export(client) -> bytes:
    job = runner.wait(client.post("/api/v1/backup/export").json()["job"]["id"], timeout=120)
    assert job["status"] == "done", job
    got = client.get(f"/api/v1/backup/export/{job['id']}/download")
    assert got.status_code == 200, got.text
    return got.content


def _plan(client, data: bytes) -> dict:
    r = client.post("/api/v1/backup/import", content=data, headers=OCTET)
    assert r.status_code == 202, r.text
    job = runner.wait(r.json()["job"]["id"], timeout=120)
    assert job["status"] == "done", (job["status"], job.get("reason"))
    return job


def _replan(client, plan_id: int, **body) -> dict:
    r = client.post(f"/api/v1/backup/import/{plan_id}/plan", json=body)
    assert r.status_code == 202, r.text
    job = runner.wait(r.json()["job"]["id"], timeout=120)
    assert job["status"] == "done", (job["status"], job.get("reason"))
    return job


def _apply_body(plan: dict, rules=None, folder_map=None, choices=None, token=None) -> dict:
    res = plan["result"]
    ticked = [s["key"] for s in res["sections"] if s["ticked"]]
    return {"plan_job_id": res["upload_job"], "preview_token": token or res["preview_token"],
            "rules": ticked if rules is None else rules, "folder_map": folder_map or {}, "choices": choices or {}}


def _apply(client, plan: dict, expect: int = 202, **kw) -> dict:
    r = client.post("/api/v1/backup/import/apply", json=_apply_body(plan, **kw))
    assert r.status_code == expect, r.text
    if expect != 202:
        return r.json()
    return runner.wait(r.json()["job"]["id"], timeout=120)


def _items(client, job_id: int, outcome: str) -> list[dict]:
    r = client.get(f"/api/v1/jobs/{job_id}/items?outcome={outcome}&limit=500")
    assert r.status_code == 200, r.text
    return r.json()["items"]


def _sha(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _live(db) -> dict[str, MediaFile]:
    return {m.uid: m for m in db.scalars(select(MediaFile).where(MediaFile.gone_at.is_(None)))}


def _settings() -> dict[str, str]:
    with new_session() as db:
        return {s.key: s.value for s in db.scalars(select(Setting))}


def _set_naming(preset: str) -> None:
    with new_session() as db:
        set_setting(db, "naming", {"preset": preset, "movie": None, "tv": None, "colon": " - "})
        db.commit()


def _journal_move(db, kind: str, m: MediaFile, dst: Path) -> JournalOp:
    """One move as the app makes it: the row first (with the file's identity), then the rename."""
    ch = Change(db, uuid.uuid4().hex, kind, "user", None)
    ch.ensure()
    row = ch.journal(m.id, "move", m.path, str(dst), m.size, m.mtime)
    dst.parent.mkdir(parents=True, exist_ok=True)
    rename_noreplace(Path(m.path), dst)
    row.status = "done"
    m.path, m.unit_path = str(dst), str(dst)
    db.commit()
    ch.finish()
    return row


def _rename_folder(db, old: Path, new: Path) -> None:
    ch = Change(db, uuid.uuid4().hex, "rename", "user", None)
    ch.ensure()
    mv = ch.journal(None, "movedir", str(old), str(new))
    os.rename(old, new)
    mv.status = "done"
    move_rows(db, str(old), str(new))
    db.commit()
    ch.finish()


def _quarantine(db, m: MediaFile, trash: Path) -> None:
    ch = Change(db, uuid.uuid4().hex, "remove", "user", None)
    ch.ensure()
    row = ch.journal(m.id, "quarantine", m.path, str(trash), m.size, m.mtime)
    trash.parent.mkdir(parents=True, exist_ok=True)
    rename_noreplace(Path(m.path), trash)
    row.status = "done"
    m.gone_at = utcnow()
    db.commit()
    ch.finish()


def _match(db, m: MediaFile, ext: str = "603", title: str = "Film") -> None:
    ident = Identity(category="movie", kind="movie", source="tmdb", ext_id=ext, title=title, year=2001,
                     external_ids=json.dumps({"tmdb": ext}), updated_at=utcnow())
    db.add(ident)
    db.flush()
    db.add(Match(media_file_id=m.id, identity_id=ident.id, season=None, episodes="[]", score=90,
                  method="title", decided_by="auto"))
    db.commit()


def _row_at(db, path: Path) -> MediaFile:
    return db.scalar(select(MediaFile).where(MediaFile.path == str(path)))


def _forget(db) -> None:
    """Make this database a stranger to the backup: its files, rows and journal are gone, and the
    install is another one (so no device or inode is trusted)."""
    db.execute(delete(Match))
    db.execute(delete(JournalOp))
    db.execute(delete(MediaFile))
    set_setting(db, "install_id", "0" * 32)
    db.commit()


def _backup_records(data: bytes, tmp_path: Path) -> list[dict]:
    p = tmp_path / "inspect.mmbackup"
    p.write_bytes(data)
    return F.read_backup(p).files


def test_round_trip_rename_resort_folder_pattern_outside_move(client, admin, lib, tmp_path):
    movies, tv = lib["movie"], lib["tv"]
    a = make_file(movies / "Film A (2001)" / "Film A (2001).mkv", 3000, 1)
    make_file(movies / "Film A (2001)" / "Film A (2001).nfo", 300, 2)
    b = make_file(movies / "Film B (2002)" / "Film B (2002).mkv", 3100, 3)
    make_file(movies / "Film C (2003)" / "Film C (2003).mkv", 3200, 4)
    d = make_file(movies / "Film D (2004)" / "Film D (2004).mkv", 3300, 5)
    _scan(client, lib)
    _set_naming("plain")
    with new_session() as db:
        _match(db, _row_at(db, a))
    data = _export(client)
    backup = {r["uid"]: r for r in _backup_records(data, tmp_path)}
    sha_before = {uid: _sha(r["path"]) for uid, r in backup.items()}
    with new_session() as db:
        _journal_move(db, "sort", _row_at(db, b), tv / "Film B (2002)" / "Film B (2002).mkv")  # re-sorted
        _rename_folder(db, movies / "Film C (2003)", movies / "Film C renamed (2003)")  # a folder rename
        row_a = _row_at(db, a)
        _journal_move(db, "rename", row_a, movies / "Film A (2001)" / "Film A [1080p] (2001).mkv")  # a rename
        db.execute(delete(Match))  # the match the backup holds is no longer here
        db.commit()
        _set_naming("dotted")  # a rule changed since the backup
    (movies / "Elsewhere").mkdir()
    os.rename(d, movies / "Elsewhere" / "D moved.mkv")  # moved and renamed outside the app
    _scan(client, lib)
    _scan(client, lib, "tv")

    with new_session() as db:
        now = {m.uid: m.path for m in _live(db).values()}
    expected = {now[uid]: r["path"] for uid, r in backup.items() if uid in now and now[uid] != r["path"]}
    assert len(expected) == 4, expected

    plan = _plan(client, data)
    res = plan["result"]
    assert res["counts"]["move"] == 4 and res["counts"]["not_found"] == 0, res["counts"]
    assert {it["path"]: it["move_to"] for it in res["pages"]["move"]} == expected
    assert [s["key"] for s in res["sections"]] == ["naming"]

    done = _apply(client, plan)
    assert done["status"] == "done", done
    # four moves, the match the app deleted (put back), and the naming rule
    assert done["result"]["done"] == 6 and done["result"]["failed"] == 0 and done["result"]["stale"] == 0
    with new_session() as db:
        change = db.scalar(select(ChangeSet).where(ChangeSet.kind == "import"))
        moved = {(j.src, j.dst) for j in db.scalars(select(JournalOp).where(
            JournalOp.batch == change.batch, JournalOp.op == "move", JournalOp.status == "done"))}
        assert moved == set(expected.items())
        live = _live(db)
        for uid, r in backup.items():
            m = live[uid]
            assert m.path == r["path"] and Path(r["path"]).exists(), uid
            assert _sha(r["path"]) == sha_before[uid]
        sidecar = db.scalar(select(MediaFile).where(MediaFile.role == "sidecar"))
        assert sidecar.path == str(movies / "Film A (2001)" / "Film A (2001).nfo")
        assert sidecar.parent_uid == live[backup_uid_of(backup, a)].uid
        assert match_key_of(db, live[backup_uid_of(backup, a)]) == match_key_of_backup(backup, a)
        assert get_setting(db, "naming")["preset"] == "plain"


def backup_uid_of(backup: dict, path: Path) -> str:
    return next(uid for uid, r in backup.items() if r["name"] == path.name)


def match_key_of(db, m: MediaFile) -> str:
    from mediamaster.backup import rules as R

    return R.match_key(R.match_now(db, m.id))


def match_key_of_backup(backup: dict, path: Path) -> str:
    from mediamaster.backup import rules as R

    return R.match_key(backup[backup_uid_of(backup, path)]["match"])


def test_plan_changes_nothing_and_outcomes_are_exact(client, admin, lib, tmp_path):
    movies = lib["movie"]
    make_file(movies / "X (2001)" / "X (2001).mkv", 2000, 1)
    y = make_file(movies / "Y (2002)" / "Y (2002).mkv", 2100, 2)
    z = make_file(movies / "Z (2003)" / "Z (2003).mkv", 2200, 3)
    _scan(client, lib)
    data = _export(client)
    os.rename(y, movies / "Y (2002)" / "Y moved.mkv")
    os.remove(z)
    make_file(movies / "W (2004)" / "W (2004).mkv", 2300, 4)  # added since the backup
    _scan(client, lib)
    with new_session() as db:
        snapshot = (tree_hashes(movies), _settings(),
                    sorted((m.path, m.size, m.gone_at is None) for m in db.scalars(select(MediaFile))),
                    db.scalar(select(func.count()).select_from(JournalOp)))
    plan = _plan(client, data)
    res = plan["result"]
    counts = {k: v for k, v in res["counts"].items() if k in P.OUTCOMES and v}
    assert counts == {"already": 1, "move": 1, "not_found": 1, "not_in_backup": 1}, counts
    assert res["counts"]["left_out"] == 0 and res["counts"]["waiting"] == 0
    assert res["pages"]["not_found"][0]["words"] == P.NOT_FOUND
    assert res["pages"]["not_in_backup"][0]["path"] == str(movies / "W (2004)" / "W (2004).mkv")
    with new_session() as db:
        after = (tree_hashes(movies), _settings(),
                 sorted((m.path, m.size, m.gone_at is None) for m in db.scalars(select(MediaFile))),
                 db.scalar(select(func.count()).select_from(JournalOp)))
    assert after == snapshot  # no file, setting, row or journal row changed by the plan


def test_not_found_and_not_in_backup_untouched(client, admin, lib, tmp_path):
    movies = lib["movie"]
    y = make_file(movies / "Y (2002)" / "Y (2002).mkv", 2100, 2)
    z = make_file(movies / "Z (2003)" / "Z (2003).mkv", 2200, 3)
    _scan(client, lib)
    data = _export(client)
    os.rename(y, movies / "Y (2002)" / "Y moved.mkv")
    os.remove(z)
    w = make_file(movies / "W (2004)" / "W (2004).mkv", 2300, 4)
    _scan(client, lib)
    plan = _plan(client, data)
    assert [i["path"] for i in _items(client, plan["id"], "not_found")] == [str(movies / "Z (2003)" / "Z (2003).mkv")]
    w_sha = _sha(w)
    done = _apply(client, plan)
    assert done["status"] == "done", done
    assert w.exists() and _sha(w) == w_sha  # W is not in the backup: left as it is
    assert not any(j.src == str(w) or j.dst == str(w) for j in _journal_rows())
    assert not (movies / "Z (2003)" / "Z (2003).mkv").exists()  # Z is not put back: nothing to put
    assert y.exists() and not (movies / "Y (2002)" / "Y moved.mkv").exists()  # Y, which was found, went back


def _journal_rows() -> list[JournalOp]:
    with new_session() as db:
        return list(db.scalars(select(JournalOp)))


def test_target_occupied_refused_others_placed(client, admin, lib, tmp_path):
    movies = lib["movie"]
    p = make_file(movies / "P (2001)" / "P (2001).mkv", 2000, 1)
    q = make_file(movies / "Q (2002)" / "Q (2002).mkv", 2100, 2)
    _scan(client, lib)
    data = _export(client)
    os.rename(p, movies / "P (2001)" / "P away.mkv")
    os.rename(q, movies / "Q (2002)" / "Q away.mkv")
    make_file(movies / "P (2001)" / "P (2001).mkv", 1500, 9)  # a different file now sits at P's place
    occupant = _sha(movies / "P (2001)" / "P (2001).mkv")
    _scan(client, lib)
    plan = _plan(client, data)
    refused = _items(client, plan["id"], "refused_target")
    assert [i["path"] for i in refused] == [str(movies / "P (2001)" / "P away.mkv")]
    assert "not overwritten" in refused[0]["reason"]
    done = _apply(client, plan)
    assert done["status"] == "done" and done["result"]["done"] == 1
    assert _sha(movies / "P (2001)" / "P (2001).mkv") == occupant  # nothing overwritten
    assert (movies / "P (2001)" / "P away.mkv").exists()
    assert (movies / "Q (2002)" / "Q (2002).mkv").exists()  # the other file was placed


def test_two_places_two_copies_placed_three_copies_two_places_user_picks(client, admin, lib, tmp_path):
    movies = lib["movie"]
    p1 = make_file(movies / "A" / "Copy.mkv", 2000, 7)
    p2 = make_file(movies / "B" / "Copy.mkv", 2000, 7)  # the same bytes: copies
    _scan(client, lib)
    data = _export(client)
    digest = _sha(p1)
    tmp_copies = movies / "Tmp"
    tmp_copies.mkdir()
    # two copies, two places: the plan pairs them, and both are placed
    os.rename(p1, tmp_copies / "c1.mkv")
    os.rename(p2, tmp_copies / "c2.mkv")
    with new_session() as db:
        _forget(db)  # the backup's uids are not in this database: only the copies can match
    _scan(client, lib)
    plan = _plan(client, data)
    moves = {i["path"]: i["move_to"] for i in plan["result"]["pages"]["move"]}
    assert sorted(moves.values()) == sorted([str(p1), str(p2)])
    assert plan["result"]["counts"]["move"] == 2
    done = _apply(client, plan)
    assert done["result"]["done"] == 2 and done["result"]["failed"] == 0
    assert _sha(p1) == digest and _sha(p2) == digest
    assert not (tmp_copies / "c1.mkv").exists() and not (tmp_copies / "c2.mkv").exists()

    # three copies, two places: nothing is paired for the user; the user picks, and the picks are placed
    tmp_copies.mkdir(exist_ok=True)  # the apply removed the empty folder it emptied
    os.rename(p1, tmp_copies / "d1.mkv")
    os.rename(p2, tmp_copies / "d2.mkv")
    make_file(tmp_copies / "d3.mkv", 2000, 7)
    with new_session() as db:
        _forget(db)
    _scan(client, lib)
    plan = _plan(client, data)
    res = plan["result"]
    amb = res["pages"]["ambiguous"]
    assert res["counts"]["ambiguous"] == 2 and len(amb) == 2, res["counts"]
    assert all(len(i["candidates"]) == 3 for i in amb), amb
    ids = {c["path"]: c["id"] for c in amb[0]["candidates"]}
    choices = {amb[0]["uid"]: ids[str(tmp_copies / "d1.mkv")], amb[1]["uid"]: ids[str(tmp_copies / "d3.mkv")]}
    replan = _replan(client, plan["result"]["upload_job"], rules=None, folder_map={}, choices=choices)
    rm = {i["path"]: i["move_to"] for i in replan["result"]["pages"]["move"]}
    assert rm == {str(tmp_copies / "d1.mkv"): str(p1), str(tmp_copies / "d3.mkv"): str(p2)}
    done = _apply(client, replan, choices=choices)
    assert done["result"]["done"] == 2 and _sha(p1) == digest and _sha(p2) == digest


def test_compressed_since_backup_recognised_through_journal(client, admin, lib, tmp_path):
    movies = lib["movie"]
    f = make_file(movies / "Compressed (2001)" / "Compressed (2001).mkv", 4000, 5)
    _scan(client, lib)
    with new_session() as db:
        uid = _row_at(db, f).uid
    data = _export(client)
    part = f.with_name(".Compressed (2001).mkv.mm-compress.part")
    make_file(part, 1500, 6)
    with new_session() as db:  # the file is compressed after the backup: new bytes, a swap row with its identity
        m = _row_at(db, f)
        ch = Change(db, uuid.uuid4().hex, "compress", "user", None)
        ch.ensure()
        st = part.stat()
        row = ch.journal(m.id, "swap_in", str(part), str(f), st.st_size, st.st_mtime, uid=uid)
        os.replace(part, f)
        row.status = "done"
        db.commit()
        ch.finish()
    assert f.stat().st_size == 1500
    _scan(client, lib)  # the folder is checked again: the row is updated, its uid kept
    plan = _plan(client, data)
    assert plan["result"]["counts"]["already"] == 1, plan["result"]["pages"]
    assert plan["result"]["counts"]["not_found"] == 0
    assert plan["result"]["counts"]["move"] == 0


def test_quarantine_reported_and_stays(client, admin, lib, tmp_path):
    movies = lib["movie"]
    q = make_file(movies / "Gone (2001)" / "Gone (2001).mkv", 2000, 3)
    _scan(client, lib)
    data = _export(client)
    trash = lib["lib"] / ".mediamaster-trash" / "batch" / "Gone (2001).mkv"
    with new_session() as db:
        _quarantine(db, _row_at(db, q), trash)
    plan = _plan(client, data)
    assert [i["path"] for i in _items(client, plan["id"], "in_quarantine")] == [str(trash)]
    assert plan["result"]["pages"]["in_quarantine"][0]["words"] == P.IN_QUARANTINE
    done = _apply(client, plan)
    assert done["result"]["done"] == 0 and done["status"] == "done"
    assert trash.exists() and not q.exists()  # the import does not take files out of quarantine


def test_locked_refused_and_stale_when_locked_or_moved(client, admin, lib, tmp_path):
    movies = lib["movie"]
    l1 = make_file(movies / "L1 (2001)" / "L1 (2001).mkv", 2000, 1)
    mm = make_file(movies / "M (2002)" / "M (2002).mkv", 2100, 2)
    nn = make_file(movies / "N (2003)" / "N (2003).mkv", 2200, 3)
    _scan(client, lib)
    data = _export(client)
    for src in (l1, mm, nn):
        os.rename(src, src.with_name(src.stem + " away.mkv"))
    _scan(client, lib)
    with new_session() as db:
        set_file_lock(db, str(l1.with_name("L1 (2001) away.mkv")), True)
        db.commit()
    plan = _plan(client, data)
    assert [i["path"] for i in _items(client, plan["id"], "refused_locked")] == [str(l1.with_name("L1 (2001) away.mkv"))]
    assert {i["path"] for i in _items(client, plan["id"], "move")} == {
        str(mm.with_name("M (2002) away.mkv")), str(nn.with_name("N (2003) away.mkv"))}
    # after the preview: M is locked, N is moved again; the preview's token still names the inputs
    with new_session() as db:
        set_file_lock(db, str(mm.with_name("M (2002) away.mkv")), True)
        db.commit()
    nn_now = nn.with_name("N (2003) away.mkv")
    os.rename(nn_now, nn_now.with_name("N moved again.mkv"))
    _scan(client, lib)
    done = _apply(client, plan)
    assert done["status"] == "done", done
    stale = {i["path"]: i["reason"] for i in _items(client, done["id"], "stale")}
    # the step is named by the place the preview showed; both steps changed since then
    assert set(stale) == {str(mm.with_name("M (2002) away.mkv")), str(nn.with_name("N (2003) away.mkv"))}, stale
    assert done["result"]["stale"] == 2 and done["result"]["done"] == 0, done["result"]
    assert all(r == "This file changed since the preview. Preview again to include it." for r in stale.values())
    assert (mm.with_name("M (2002) away.mkv")).exists() and not mm.exists()  # locked, so not moved
    assert l1.with_name("L1 (2001) away.mkv").exists()


def test_stale_step_refused_alone(client, admin, lib, tmp_path):
    movies = lib["movie"]
    p = make_file(movies / "P (2001)" / "P (2001).mkv", 2000, 1)
    q = make_file(movies / "Q (2002)" / "Q (2002).mkv", 2100, 2)
    _scan(client, lib)
    data = _export(client)
    os.rename(p, p.with_name("P away.mkv"))
    os.rename(q, q.with_name("Q away.mkv"))
    _scan(client, lib)
    plan = _plan(client, data)
    assert plan["result"]["counts"]["move"] == 2
    os.rename(q.with_name("Q away.mkv"), q.with_name("Q elsewhere.mkv"))  # Q changes after the preview
    _scan(client, lib)
    done = _apply(client, plan)
    assert done["result"]["done"] == 1 and done["result"]["stale"] == 1, done["result"]
    assert p.exists() and not p.with_name("P away.mkv").exists()  # P placed
    assert q.with_name("Q elsewhere.mkv").exists() and not q.exists()  # Q left where it is
    stale = _items(client, done["id"], "stale")
    assert [i["path"] for i in stale] == [str(q.with_name("Q away.mkv"))]


def test_rules_ticked_equal_backup_unticked_changes_nothing(client, admin, lib, tmp_path):
    movies = lib["movie"]
    p = make_file(movies / "P (2001)" / "P (2001).mkv", 2000, 1)
    _scan(client, lib)
    _set_naming("plain")
    data = _export(client)
    plan = _plan(client, data)
    assert plan["result"]["sections"] == [] and plan["result"]["counts"]["rules"] == 0
    before = (tree_hashes(movies), _settings())
    done = _apply(client, plan, rules=[])
    assert done["status"] == "done" and done["result"]["done"] == 0
    assert (tree_hashes(movies), _settings()) == before
    # a rule that differs: unticked, it changes nothing
    _set_naming("dotted")
    plan = _plan(client, data)
    sec = plan["result"]["sections"]
    assert [s["key"] for s in sec] == ["naming"] and sec[0]["ticked"] is True
    assert sec[0]["note"] == "The next tidy may rename the files again"
    replan = _replan(client, plan["id"], rules=[], folder_map={}, choices={})
    assert replan["result"]["counts"]["rules"] == 0
    before = (tree_hashes(movies), _settings())
    done = _apply(client, replan, rules=[])
    assert done["status"] == "done"
    assert (tree_hashes(movies), _settings()) == before
    with new_session() as db:
        assert get_setting(db, "naming")["preset"] == "dotted"
    assert p.exists()


def test_tv_folder_not_configured_asks_then_places_or_leaves_out(client, admin, lib, tmp_path):
    tv = lib["tv"]
    e = make_file(tv / "Show" / "Season 01" / "Show - S01E01.mkv", 2500, 13)
    _scan(client, lib, "tv")
    data = _export(client)
    # a backup from another install: its TV folder is not one of this install's folders
    records = _backup_records(data, tmp_path)
    away = "/mnt/elsewhere/TV"
    for r in records:
        r["root"] = away
    roots = [{"category": "tv", "path": away, "new_titles": True, "organize_in_place": True,
              "deletions_allowed": False, "checked_at": None}]
    foreign = tmp_path / "foreign.mmbackup"
    F.write_backup(foreign, created_at="2026-11-30T00:00:00.000Z", app_version="0.0.1", install_id="e" * 32,
                   roots=roots, files=[{k: v for k, v in r.items() if k != "path"} for r in records], rules=[])
    plan = _plan(client, foreign.read_bytes())
    q = plan["result"]["questions"]
    assert len(q) == 1 and q[0]["backup_path"] == away and q[0]["options"][0]["path"] == str(tv)
    assert q[0]["question"] == f"The backup's TV folder {away} is not one of your folders. Use which folder?"
    assert plan["result"]["counts"]["waiting"] == 1
    left = _replan(client, plan["id"], folder_map={away: None})
    assert left["result"]["counts"]["left_out"] == 1 and left["result"]["counts"]["items"] == 0
    # the file moved outside the app; the answer places it
    os.rename(e, e.with_name("E away.mkv"))
    _scan(client, lib, "tv")
    placed = _replan(client, plan["id"], folder_map={away: lib["ids"]["tv"]})
    assert [i["move_to"] for i in placed["result"]["pages"]["move"]] == [str(e)]
    assert _apply(client, placed, folder_map={away: lib["ids"]["tv"]})["result"]["done"] == 1
    assert e.exists()


def test_import_is_one_change_and_revert_restores_all(client, admin, lib, tmp_path):
    movies = lib["movie"]
    files = [make_file(movies / f"F{i} (200{i})" / f"F{i} (200{i}).mkv", 2000 + i, 20 + i) for i in range(3)]
    _scan(client, lib)
    with new_session() as db:
        _match(db, _row_at(db, files[0]))
    _set_naming("plain")
    data = _export(client)
    with new_session() as db:
        db.execute(delete(Match))
        db.commit()
    _set_naming("dotted")
    homes = {f: f.with_name(f.stem + " away.mkv") for f in files}
    for f, h in homes.items():
        os.rename(f, h)
    _scan(client, lib)
    before_import = {f.name: _sha(h) for f, h in homes.items()}
    plan = _plan(client, data)
    done = _apply(client, plan)
    assert done["status"] == "done" and done["result"]["done"] == 5, done["result"]  # 3 moves, 1 match, 1 rule
    with new_session() as db:
        imports = list(db.scalars(select(ChangeSet).where(ChangeSet.kind == "import")))
        assert len(imports) == 1 and "3 files renamed or moved" in imports[0].title
        change_id = imports[0].id
    assert all(f.exists() for f in files)
    cu.preview_off(client)
    r = client.post(f"/api/v1/history/{change_id}/revert?preview=false")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "done", r.json()
    for f, h in homes.items():
        assert h.exists() and _sha(h) == before_import[f.name]
        assert not f.exists()
    with new_session() as db:
        assert get_setting(db, "naming")["preset"] == "dotted"
        assert db.scalar(select(func.count()).select_from(Match)) == 0


def test_stop_halfway_then_second_import_finishes(client, admin, lib, tmp_path, monkeypatch):
    movies = lib["movie"]
    files = [make_file(movies / f"S{i} (200{i})" / f"S{i} (200{i}).mkv", 2000 + i, 30 + i) for i in range(3)]
    _scan(client, lib)
    data = _export(client)
    homes = {f: f.with_name(f.stem + " away.mkv") for f in files}
    for f, h in homes.items():
        os.rename(f, h)
    _scan(client, lib)
    plan = _plan(client, data)
    real = IM._step
    calls = {"n": 0}

    def stop_on_second(*a, **k):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RUN.Stopped()  # the same exception the runner raises at a safe point
        return real(*a, **k)

    monkeypatch.setattr(IM, "_step", stop_on_second)
    r = client.post("/api/v1/backup/import/apply", json=_apply_body(plan))
    assert r.status_code == 202, r.text
    job = runner.wait(r.json()["job"]["id"], timeout=120)
    monkeypatch.setattr(IM, "_step", real)
    assert job["status"] == "stopped", job["status"]
    placed = [f for f in files if f.exists()]
    assert len(placed) == 1  # the first move ran; the rest are untouched
    second = _plan(client, data)  # the second import (its upload is kept only until its apply)
    assert second["result"]["counts"]["already"] == 1 and second["result"]["counts"]["move"] == 2
    done = _apply(client, second)
    assert done["status"] == "done" and done["result"]["done"] == 2
    assert all(f.exists() for f in files)


def test_import_twice_reports_already_and_changes_nothing(client, admin, lib, tmp_path):
    movies = lib["movie"]
    files = [make_file(movies / f"T{i} (200{i})" / f"T{i} (200{i}).mkv", 2000 + i, 40 + i) for i in range(2)]
    _scan(client, lib)
    data = _export(client)
    for f in files:
        os.rename(f, f.with_name(f.stem + " away.mkv"))
    _scan(client, lib)
    plan = _plan(client, data)
    assert _apply(client, plan)["result"]["done"] == 2
    with new_session() as db:
        changes = db.scalar(select(func.count()).select_from(ChangeSet))
    before = tree_hashes(movies)
    again = _plan(client, data)
    assert again["result"]["counts"]["already"] == 2 and again["result"]["counts"]["move"] == 0
    assert again["result"]["counts"]["items"] == 2
    done = _apply(client, again)
    assert done["status"] == "done" and done["result"]["done"] == 0
    assert tree_hashes(movies) == before
    with new_session() as db:
        assert db.scalar(select(func.count()).select_from(ChangeSet)) == changes


def test_kill_between_journal_and_move_during_apply_recovers(client, admin, lib, tmp_path, monkeypatch):
    from mediamaster.history import recover_interrupted

    movies = lib["movie"]
    f = make_file(movies / "K (2001)" / "K (2001).mkv", 2000, 50)
    _scan(client, lib)
    data = _export(client)
    away = f.with_name("K away.mkv")
    os.rename(f, away)
    _scan(client, lib)
    plan = _plan(client, data)
    body = _apply_body(plan)
    steps = plan["result"]["steps"]  # the steps the preview fixed

    class Stub:
        job_id = -1

        def items(self):
            for i, _s in enumerate(steps):
                yield {"id": i, "seq": i}

        def done(self, *a, **k):
            pass

        def set_batch(self, *a):
            pass

        def set_result(self, *a):
            pass

    params = {"plan_job": plan["id"], "upload_job": plan["id"], "rules": body["rules"], "folder_map": {},
              "choices": {}, "steps": steps}
    import mediamaster.organize.apply as AP

    def killed(src, dst):
        raise KeyboardInterrupt  # a stop between the journal row and the move

    monkeypatch.setattr(AP, "rename_noreplace", killed)
    with pytest.raises(KeyboardInterrupt):
        IM._run(Stub(), params)
    monkeypatch.undo()
    with new_session() as db:
        recover_interrupted(db)
        assert db.scalars(select(JournalOp).where(JournalOp.status == "pending")).all() == []
    assert away.exists() and not f.exists()  # nothing moved
    second = _plan(client, data)
    done = _apply(client, second)
    assert done["result"]["done"] == 1 and f.exists()


def test_plan_of_scale_fixture_lists_no_directory(client, admin, lib, tmp_path, monkeypatch):
    movies = lib["movie"]
    for i in range(200):
        make_file(movies / f"Scale {i:03d} (2000)" / f"Scale {i:03d} (2000).mkv", 300, 1000 + i)
    _scan(client, lib)
    data = _export(client)

    def no_listing(*a, **k):
        raise AssertionError("the plan listed a directory")

    monkeypatch.setattr(os, "scandir", no_listing)
    plan = _plan(client, data)
    monkeypatch.undo()
    assert plan["result"]["counts"]["already"] == 200 and plan["result"]["counts"]["items"] == 200


def test_fingerprint_computed_at_most_once_per_file(client, admin, lib, tmp_path, monkeypatch):
    movies = lib["movie"]
    f = make_file(movies / "Fp (2001)" / "Fp (2001).mkv", 2000, 60)
    _scan(client, lib)
    data = _export(client)
    os.utime(f, (1_000_000_000, 1_000_000_000))  # the mtime changed: the proof needs the fingerprint
    with new_session() as db:
        _row_at(db, f).fingerprint = None
        db.commit()
    counts: dict[str, int] = {}
    real = IDENT._fingerprint

    def counting(path, *a, **k):
        counts[str(path)] = counts.get(str(path), 0) + 1
        return real(path, *a, **k)

    monkeypatch.setattr(IDENT, "_fingerprint", counting)
    first = _plan(client, data)
    _replan(client, first["id"], rules=None, folder_map={}, choices={})  # a re-plan reads the stored fingerprint
    monkeypatch.undo()
    assert counts.get(str(f)) == 1, counts
    assert first["result"]["counts"]["already"] == 1


def test_setting_revert_refused_after_user_change(client, admin, lib, tmp_path):
    movies = lib["movie"]
    f = make_file(movies / "R (2001)" / "R (2001).mkv", 2000, 70)
    _scan(client, lib)
    _set_naming("plain")
    data = _export(client)
    os.rename(f, f.with_name("R away.mkv"))
    _scan(client, lib)
    _set_naming("dotted")
    plan = _plan(client, data)
    done = _apply(client, plan)
    assert done["result"]["done"] == 2
    with new_session() as db:
        change = db.scalar(select(ChangeSet).where(ChangeSet.kind == "import"))
        change_id = change.id
    _set_naming("custom")  # the user changes the pattern after the import
    cu.preview_off(client)
    r = client.post(f"/api/v1/history/{change_id}/revert?preview=false")
    assert r.status_code == 200, r.text
    words = [x["reason"] for x in r.json()["refused"]]
    assert "This setting was changed after the import, so it is left as it is" in words, r.json()
    with new_session() as db:
        assert get_setting(db, "naming")["preset"] == "custom"
    assert f.with_name("R away.mkv").exists() and not f.exists()  # the file part is put back


def test_rules_only_import_is_not_marked_reverted_at_once(client, admin, lib, tmp_path):
    movies = lib["movie"]
    make_file(movies / "O (2001)" / "O (2001).mkv", 2000, 80)
    _scan(client, lib)
    _set_naming("plain")
    data = _export(client)
    _set_naming("dotted")
    plan = _plan(client, data)
    assert _apply(client, plan)["result"]["done"] == 1
    with new_session() as db:
        change = db.scalar(select(ChangeSet).where(ChangeSet.kind == "import"))
        assert change.reverted_at is None  # a rule changed: the change is still in effect
        change_id = change.id
    cu.preview_off(client)
    r = client.post(f"/api/v1/history/{change_id}/revert?preview=false")
    assert r.status_code == 200 and r.json()["status"] == "done", r.text
    with new_session() as db:
        assert get_setting(db, "naming")["preset"] == "dotted"
        assert db.get(ChangeSet, change_id).reverted_at is not None


def test_replan_then_apply_uses_new_token(client, admin, lib, tmp_path):
    movies = lib["movie"]
    f = make_file(movies / "Rp (2001)" / "Rp (2001).mkv", 2000, 90)
    _scan(client, lib)
    _set_naming("plain")
    data = _export(client)
    os.rename(f, f.with_name("Rp away.mkv"))
    _scan(client, lib)
    _set_naming("dotted")
    plan = _plan(client, data)
    old_token = plan["result"]["preview_token"]
    assert [s["key"] for s in plan["result"]["sections"]] == ["naming"]
    replan = _replan(client, plan["result"]["upload_job"], rules=[], folder_map={}, choices={})
    new_token = replan["result"]["preview_token"]
    assert new_token != old_token
    refused = _apply(client, plan, expect=409, rules=[], token=old_token)  # the old inputs are not these
    assert refused["detail"] == "Something changed since the preview. Preview again."
    done = _apply(client, replan, rules=[], token=new_token)
    assert done["status"] == "done" and done["result"]["done"] == 1
    assert f.exists() and not f.with_name("Rp away.mkv").exists()
    with new_session() as db:
        assert get_setting(db, "naming")["preset"] == "dotted"


def test_apply_after_upload_expired_404(client, admin, lib, tmp_path):
    movies = lib["movie"]
    f = make_file(movies / "Ex (2001)" / "Ex (2001).mkv", 2000, 95)
    _scan(client, lib)
    data = _export(client)
    os.rename(f, f.with_name("Ex away.mkv"))
    _scan(client, lib)
    plan = _plan(client, data)
    P.upload_path(plan["id"]).unlink()  # the day is over
    gone = _apply(client, plan, expect=404)
    assert gone["detail"] == "This preview has expired. Upload the backup again."
    r = client.post(f"/api/v1/backup/import/{plan['id']}/plan", json={})
    assert r.status_code == 404 and r.json()["detail"] == "This preview has expired. Upload the backup again."
    assert f.with_name("Ex away.mkv").exists()


def test_revert_of_import(client, admin, lib, tmp_path):
    movies = lib["movie"]
    a = make_file(movies / "V1 (2001)" / "V1 (2001).mkv", 2000, 100)
    b = make_file(movies / "V2 (2002)" / "V2 (2002).mkv", 2100, 101)
    _scan(client, lib)
    with new_session() as db:
        _match(db, _row_at(db, a))
        set_file_lock(db, str(b), True)
        db.commit()
    data = _export(client)
    with new_session() as db:
        db.execute(delete(Match))
        set_file_lock(db, str(b), False)
        db.commit()
    os.rename(a, a.with_name("V1 away.mkv"))
    _scan(client, lib)
    plan = _plan(client, data)
    assert plan["result"]["counts"]["move"] == 1
    assert plan["result"]["counts"]["already"] == 1  # B is already in place; its lock is put back as a step
    done = _apply(client, plan)
    assert done["result"]["done"] == 3, done["result"]  # the move, the match, and B's lock
    with new_session() as db:
        change_id = db.scalar(select(ChangeSet.id).where(ChangeSet.kind == "import"))
        assert db.scalar(select(Match.media_file_id).where(Match.media_file_id == _row_at(db, a).id)) is not None
        assert db.scalar(select(Lock.id).where(Lock.path == str(b))) is not None
    cu.preview_off(client)
    r = client.post(f"/api/v1/history/{change_id}/revert?preview=false")
    assert r.status_code == 200 and r.json()["status"] == "done", r.text
    assert a.with_name("V1 away.mkv").exists() and not a.exists()  # the move is taken back
    with new_session() as db:
        assert db.scalar(select(func.count()).select_from(Match)) == 0
        assert db.scalar(select(Lock.id).where(Lock.path == str(b))) is None  # B's lock is taken back
        assert db.scalar(select(Lock.id).where(Lock.path == str(b))) is None


# --- R2-I1: reading a backup holds only what the format defines (review 2, plan §6.4) ------------


def _roots_for(tmp_path: Path) -> tuple[Path, list[dict]]:
    movies, tv = tmp_path / "Movies", tmp_path / "TV"
    movies.mkdir(exist_ok=True)
    tv.mkdir(exist_ok=True)
    return movies, _roots(movies, tv)


def test_r2_i1_unknown_keys_are_dropped_as_read_and_little_memory_is_held(tmp_path):
    """200 records, each with about 45 KB of unknown JSON (`"x": [[], [], ...]`). The import holds the
    records with the format's keys only: no `x`, and about 2 KB of memory per record at most, where the
    review measured 786 MiB for 546 such records before the fix."""
    import tracemalloc

    movies, roots = _roots_for(tmp_path)
    recs = []
    for i in range(200):
        rec = _file(movies, f"a/f{i:06d}.mkv", uid=uuid.uuid4().hex)
        rec["x"] = [[] for _ in range(15000)]
        recs.append(rec)
    path = _raw(tmp_path / "junk.mmbackup", [_header(roots, files=200, rules=0), *recs])
    tracemalloc.start()
    try:
        backup = F.read_backup(path)
        held, _peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert len(backup.files) == 200
    assert all("x" not in r for r in backup.files)
    assert set(backup.files[0]) <= set(F.FILE_KEYS) | {"path"}
    assert held < 200 * 2048 + 2 * 2**20, f"{held} bytes held for 200 records"


def test_r2_i1_long_paths_are_held_once_per_field(tmp_path):
    """1,500 records of about 3.8 KB of path each (the longest a path may be). The memory held is at most
    twice the path bytes (`rel` and the rebuilt `path`) plus 2 KB per record."""
    import tracemalloc

    movies, roots = _roots_for(tmp_path)
    part = "p" * 200
    recs = []
    for i in range(1500):
        rel = "/".join([part] * 18) + f"/f{i:05d}.mkv"  # 3,800 bytes
        recs.append(_file(movies, rel, uid=uuid.uuid4().hex, name=f"f{i:05d}.mkv"))
    path = _raw(tmp_path / "long.mmbackup", [_header(roots, files=1500, rules=0), *recs])
    tracemalloc.start()
    try:
        backup = F.read_backup(path)
        held, _peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    path_bytes = sum(len(r["rel"]) + len(r["path"]) for r in backup.files)
    assert held < path_bytes + 1500 * 2048 + 2 * 2**20, f"{held} bytes held"


def test_r2_i1_a_rule_with_too_many_values_is_refused(tmp_path):
    movies, roots = _roots_for(tmp_path)
    rule = {"type": "rule", "key": "naming", "value": [[] for _ in range(F.MAX_RULE_NODES + 1)]}
    path = _raw(tmp_path / "nodes.mmbackup", [_header(roots, files=0, rules=1), rule])
    assert _refused(path) == F.TOO_LARGE


def test_r2_i1_the_rules_together_have_a_total_value_budget(tmp_path):
    movies, roots = _roots_for(tmp_path)
    rules = [{"type": "rule", "key": "naming", "value": [[] for _ in range(4000)]}
             for _ in range(F.MAX_RULE_NODES_TOTAL // 4000 + 1)]
    path = _raw(tmp_path / "total.mmbackup", [_header(roots, files=0, rules=len(rules)), *rules])
    assert _refused(path) == F.TOO_LARGE


def test_r2_i1_nesting_deeper_than_the_format_is_refused(tmp_path):
    movies, roots = _roots_for(tmp_path)
    shallow = []
    for _ in range(F.MAX_DEPTH + 4):
        shallow = [shallow]
    path = _raw(tmp_path / "depth.mmbackup",
                [_header(roots, files=0, rules=1), {"type": "rule", "key": "naming", "value": shallow}])
    assert _refused(path) == F.TOO_LARGE
    deep = []
    for _ in range(5000):  # past the decoder's own limit: refused as a damaged line
        deep = [deep]
    path = _raw(tmp_path / "deeper.mmbackup",
                [_header(roots, files=0, rules=1), {"type": "rule", "key": "naming", "value": deep}])
    assert _refused(path) in (F.TOO_LARGE, F.INCOMPLETE)


def test_r2_i1_a_record_beyond_the_header_count_is_refused_before_it_is_held(tmp_path):
    movies, roots = _roots_for(tmp_path)
    recs = [_file(movies, f"a/f{i}.mkv", uid=uuid.uuid4().hex) for i in range(3)]
    path = _raw(tmp_path / "count.mmbackup", [_header(roots, files=2, rules=0), *recs])
    assert _refused(path) == F.INCOMPLETE


def test_r2_i1_a_match_with_too_many_external_ids_is_refused(tmp_path):
    movies, roots = _roots_for(tmp_path)
    match = {"source": "tmdb", "external_ids": {f"k{i}": i for i in range(F.MAX_EXTERNAL_IDS + 1)},
             "title": "t", "year": None, "season": None, "absolute": None, "episodes": None}
    path = _raw(tmp_path / "ids.mmbackup", [_header(roots, files=1, rules=0),
                                            _file(movies, "a/x.mkv", match=match)])
    assert _refused(path) == F.TOO_LARGE


def test_r2_i1_a_title_is_at_most_1024_bytes(tmp_path):
    movies, roots = _roots_for(tmp_path)

    def match(title: str) -> dict:
        return {"source": "tmdb", "external_ids": {}, "title": title, "year": None, "season": None,
                "absolute": None, "episodes": None}

    ok = _raw(tmp_path / "ok.mmbackup", [_header(roots, files=1, rules=0),
                                         _file(movies, "a/x.mkv", match=match("t" * 1024))])
    assert len(F.read_backup(ok).files) == 1
    long = _raw(tmp_path / "long.mmbackup", [_header(roots, files=1, rules=0),
                                             _file(movies, "a/x.mkv", match=match("t" * 1025))])
    assert _refused(long) == F.TOO_LARGE


def test_r3_m3_an_export_over_the_rule_budget_is_refused_when_written(tmp_path):
    """The writer applies the reader's budgets. Rules together over MAX_RULE_NODES_TOTAL are refused when
    the rule is added: no file is left that the import would refuse. The rules that fit are written and
    read back (each rule has its own per-rule budget, R3-M3)."""
    movies, tv = tmp_path / "Movies", tmp_path / "TV"
    movies.mkdir()
    tv.mkdir()
    roots = _roots(movies, tv)
    one = {"type": "rule", "key": "naming", "value": [[] for _ in range(4000)]}  # 4,001 values each
    fits = F.MAX_RULE_NODES_TOTAL // 4001  # 49 rules: 196,049 values
    write = dict(created_at="2026-11-30T00:00:00.000Z", app_version="0.0.1", install_id="abcdef0123", roots=roots,
                 files=[])
    over = tmp_path / "over.mmbackup"
    with pytest.raises(F.RecordError) as exc:
        F.write_backup(over, rules=[one] * (fits + 1), **write)
    assert exc.value.kind == "size"
    assert not over.exists()
    ok = F.write_backup(tmp_path / "ok.mmbackup", rules=[one] * fits, **write)
    assert len(F.read_backup(ok).rules) == fits


def test_r3_m5_episode_numbers_are_capped_per_import_and_a_normal_backup_reads(tmp_path):
    """The import holds at most MAX_EPISODES episode numbers in all its matches (as a tuple, not a list).
    Exactly the cap reads; one more is refused as too large. The writer refuses the record that would pass
    the cap and changes nothing, so the file it wrote still reads (R3-M5)."""
    movies, roots = _roots_for(tmp_path)

    def rec(i: int, eps: list[int]) -> dict:
        match = {"source": "tmdb", "external_ids": {}, "title": "t", "year": None, "season": 1,
                 "absolute": None, "episodes": eps}
        return _file(movies, f"a/f{i:06d}.mkv", uid=uuid.uuid4().hex, match=match)

    per = F.MAX_EPISODES // 1000
    recs = [rec(i, list(range(1000))) for i in range(per)]
    ok = _raw(tmp_path / "cap.mmbackup", [_header(roots, files=per, rules=0), *recs])
    backup = F.read_backup(ok)
    assert len(backup.files) == per
    assert backup.files[-1]["match"]["episodes"] == tuple(range(1000))

    extra = rec(per, [0])
    over = _raw(tmp_path / "over.mmbackup", [_header(roots, files=per + 1, rules=0), *recs, extra])
    assert _refused(over) == F.TOO_LARGE

    w = F.BackupWriter(tmp_path / "w.mmbackup", created_at="2026-11-30T00:00:00.000Z", app_version="0.0.1",
                       install_id="abcdef0123", roots=roots)
    for r in recs:
        w.add_file({k: v for k, v in r.items() if k != "type"})
    with pytest.raises(F.RecordError) as exc:
        w.add_file({k: v for k, v in extra.items() if k != "type"})
    assert exc.value.kind == "size"
    assert w.files == per
    written = F.read_backup(w.finish())
    assert len(written.files) == per


# --- temporary folder: fallback and plain-words failure (plan §6.3) --------------------------------


def _unusable_tmp_folders(data: Path, config: Path) -> None:
    """A regular file where each temporary folder should be: neither can be made a folder, even as root."""
    data.mkdir(parents=True, exist_ok=True)
    (data / ".mediamaster-tmp").write_bytes(b"not a folder")
    config.mkdir(parents=True, exist_ok=True)
    (config / "tmp").write_bytes(b"not a folder")


def test_no_temporary_folder_fails_the_export_in_plain_words(client, admin, data_folder, config_dir):
    _unusable_tmp_folders(data_folder, config_dir)
    r = client.post("/api/v1/backup/export")
    assert r.status_code == 202, r.text  # the job starts; it fails with the reason
    job = runner.wait(r.json()["job"]["id"], timeout=120)
    assert job["status"] == "failed", job
    assert job["reason"] == EX.TMP_UNAVAILABLE
    assert "Traceback" not in job["reason"] and "Errno" not in job["reason"]


def test_no_temporary_folder_answers_the_upload_in_plain_words(client, admin, data_folder, config_dir):
    _unusable_tmp_folders(data_folder, config_dir)
    r = client.post("/api/v1/backup/import", content=b"not a backup",
                    headers={"content-type": "application/octet-stream"})
    assert r.status_code == 503, r.text
    assert r.json() == {"detail": EX.TMP_UNAVAILABLE}


def test_temporary_folder_falls_back_to_the_config_folder(client, admin, data_folder, config_dir):
    data_folder.mkdir(parents=True, exist_ok=True)
    (data_folder / ".mediamaster-tmp").write_bytes(b"not a folder")  # the data folder's cannot be used
    job = runner.wait(client.post("/api/v1/backup/export").json()["job"]["id"], timeout=120)
    assert job["status"] == "done", job
    assert (config_dir / "tmp" / f"export-{job['id']}.mmbackup").is_file()
    assert client.get(f"/api/v1/backup/export/{job['id']}/download").status_code == 200


def test_r4_m4_an_import_moves_the_file_under_its_own_uid_when_the_record_uid_is_not_here(tmp_path):
    """Review 4, R4-M4 (fix pass F): a record from another install carries a uid this database does not have.
    The import's move keeps the file's own row and uid: the row goes on at the target, the uid is the file's own."""
    from mediamaster.backup import apply as A
    from mediamaster.backup import plan as P
    from mediamaster.db import dispose_db, init_db, new_session
    from mediamaster.history import Change
    from mediamaster.models import MediaFile
    from sqlalchemy import select

    init_db(tmp_path / "config" / "r4m4.db")
    try:
        lib = tmp_path / "lib" / "Movies"
        lib.mkdir(parents=True)
        src = lib / "incoming" / "x.mkv"
        make_file(src, 600, 71)
        target = lib / "X (2001)" / "x.mkv"
        with new_session() as s:
            m = MediaFile(path=str(src), unit_path=str(src), unit_kind="file", role="video", dev=src.stat().st_dev,
                          inode=src.stat().st_ino, size=600, mtime=src.stat().st_mtime, state="planned")
            s.add(m)
            s.commit()
            own_uid, fid = m.uid, m.id
            foreign = "f0" * 16  # the backup's uid for this file: this database has no row with it
            ch = Change(s, "b-" + uuid.uuid4().hex, "import", "user", None)
            ch.ensure()
            item = P.Item(kind="record", outcome="move", words="", path=str(src), fid=fid, uid=foreign, size=600,
                          mtime=src.stat().st_mtime, move_to=str(target))
            state, error, _ = A._move_step(s, ch, 0, item, [lib], {})
            s.commit()
            assert state == "done", error
            row = s.scalar(select(MediaFile).where(MediaFile.id == fid))
            assert row.path == str(target) and row.uid == own_uid
            assert target.exists() and not src.exists()
    finally:
        dispose_db()
