"""Phase 10 part 4: the organization backup, format and export (plan §6.1 to §6.3, §6.10).

The format: a round trip; a truncated, damaged, newer, oversized or path-escaping file is refused whole
and changes nothing. The export: a job that changes no file and no setting, writes no media bytes and
no secret, and whose header counts equal the database's rows. Generated files under tmp_path (Linux)."""

from __future__ import annotations

import gzip
import hashlib
import json
from pathlib import Path

import pytest
from mediamaster.activity.runner import runner
from mediamaster.backup import format as F
from mediamaster.backup.install import install_id
from mediamaster.config import get_settings
from mediamaster.db import new_session
from mediamaster.filemgr.locks import set_file_lock, set_folder_lock
from mediamaster.models import (
    Identity,
    JournalOp,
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
from mediamaster.settings_store import get_setting, set_setting
from p10_fixtures import make_file, tree_hashes
from sqlalchemy import func, select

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
    assert got == {k: v for k, v in matched.items() if k != "type"}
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
    assert by_name["Show - S01E01.mkv"]["match"]["episodes"] == [1]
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
