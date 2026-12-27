"""The Security tab (user request 2026-11-30): find suspicious or disguised files in a media
library, show where they are and when they arrived, then Remove (to quarantine) or Force delete
(for good, only after a confirmed preview).

Heuristics only, no signature database: these tests pin the rules, the dates the tab shows, and
that nothing is ever deleted without the say-so token. Files live under pytest's tmp_path.
"""

from __future__ import annotations

import os
import zipfile
from pathlib import Path

import pytest

from dup_util import setup_library, write

MKV = b"\x1a\x45\xdf\xa3" + b"m" * 500  # a real Matroska head
JPG = b"\xff\xd8\xff\xe0" + b"j" * 500
MP3 = b"ID3\x04" + b"a" * 500
EXE = b"MZ\x90\x00" + b"p" * 500


@pytest.fixture
def lib(client, tmp_path):
    return setup_library(client, tmp_path)


def items(client, **q) -> list[dict]:
    qs = "&".join(f"{k}={v}" for k, v in q.items())
    r = client.get(f"/api/v1/suspicious?{qs}" if qs else "/api/v1/suspicious")
    assert r.status_code == 200, r.text
    return r.json()["items"]


def scan(client) -> dict:
    r = client.post("/api/v1/suspicious/scan")
    assert r.status_code == 200, r.text
    return r.json()["job"]


def by_name(client) -> dict[str, dict]:
    return {i["name"]: i for i in items(client, limit=200)}


# --- what is flagged, and what is left alone ---------------------------------------------------


def test_real_media_and_sidecars_are_not_flagged(client, lib):
    root = lib["movies"]
    write(root / "Film (2001)" / "Film (2001).mkv", MKV)
    write(root / "Film (2001)" / "Film (2001).en.srt", b"1\n00:00\nhi\n")
    write(root / "Film (2001)" / "poster.jpg", JPG)
    write(root / "Album" / "Song.mp3", MP3)
    scan(client)
    assert items(client) == []


def test_a_program_in_the_library_is_flagged(client, lib):
    p = write(lib["movies"] / "Film (2001)" / "setup.exe", EXE)
    scan(client)
    row = by_name(client)["setup.exe"]
    assert row["severity"] == "high" and row["rule"] == "program"
    assert row["folder"] == str(p.parent) and row["path"] == str(p)
    assert "program or script" in row["why"]


def test_a_double_extension_is_called_out(client, lib):
    write(lib["movies"] / "Film (2001)" / "Film (2001).mp4.exe", EXE)
    scan(client)
    row = by_name(client)["Film (2001).mp4.exe"]
    assert row["rule"] == "double_extension" and row["severity"] == "high"
    assert ".mp4" in row["why"] and "run it" in row["why"]


def test_a_program_wearing_a_video_name_is_flagged(client, lib):
    write(lib["movies"] / "Film (2001)" / "Film (2001).mkv", EXE)  # .mkv name, program inside
    scan(client)
    row = by_name(client)["Film (2001).mkv"]
    assert row["rule"] == "program_content" and row["severity"] == "high"


def test_content_that_does_not_match_the_name_is_flagged(client, lib):
    write(lib["movies"] / "Odd" / "Film.mkv", b"not a matroska file at all" * 10)
    scan(client)
    row = by_name(client)["Film.mkv"]
    assert row["rule"] == "wrong_content" and row["severity"] == "medium"


def test_a_name_that_hides_its_type_is_flagged(client, lib):
    write(lib["movies"] / "Odd" / "Film\u202egpj.exe", EXE)
    scan(client)
    row = next(iter(by_name(client).values()))
    assert row["rule"] == "hidden_name" and row["severity"] == "high"


def test_an_archive_holding_a_program_is_flagged(client, lib):
    z = lib["movies"] / "Pack" / "Film.zip"
    z.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("readme.txt", "hi")
        zf.writestr("install.exe", "MZ fake")
    scan(client)
    row = by_name(client)["Film.zip"]
    assert row["rule"] == "archive_program" and row["severity"] == "high"
    assert "install.exe" in row["why"]


def test_a_plain_archive_and_a_macro_document_are_lower(client, lib):
    z = lib["movies"] / "Pack" / "Extras.zip"
    z.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("notes.txt", "hi")
    write(lib["movies"] / "Pack" / "Notes.docm", b"PK\x03\x04macro")
    scan(client)
    rows = by_name(client)
    assert rows["Extras.zip"]["severity"] == "low" and rows["Extras.zip"]["rule"] == "archive"
    assert rows["Notes.docm"]["severity"] == "medium"
    assert [i["name"] for i in items(client, severity="medium")] == ["Notes.docm"]


def test_quarantined_files_are_not_scanned(client, lib):
    write(lib["data"] / ".mediamaster-trash" / "2026-01-01" / "old.exe", EXE)
    scan(client)
    assert items(client) == []


def test_the_worst_comes_first_with_the_counts(client, lib):
    write(lib["movies"] / "A" / "Film.mkv", b"junk" * 10)       # medium
    write(lib["movies"] / "A" / "run.exe", EXE)                  # high
    z = lib["movies"] / "A" / "Extras.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("n.txt", "hi")                               # low
    out = scan(client)
    assert out["status"] == "done", out
    assert [i["severity"] for i in items(client)] == ["high", "medium", "low"]
    counts = client.get("/api/v1/suspicious").json()["counts"]
    assert counts == {"high": 1, "medium": 1, "low": 1, "total": 3}


def test_the_dates_the_tab_shows(client, lib):
    p = write(lib["movies"] / "A" / "run.exe", EXE)
    for lb in client.get("/api/v1/libraries").json()["libraries"]:
        client.post(f"/api/v1/libraries/{lb['id']}/scan?wait=true")
    scan(client)
    row = by_name(client)["run.exe"]
    assert row["file_changed_at"] and row["file_created_at"] and row["found_at"]
    # mediaMaster first saw this file in the library scan above, so the tab can show that date too
    assert row["first_seen_at"], row
    assert row["size"] == p.stat().st_size


def test_a_file_that_is_gone_or_fixed_leaves_the_list(client, lib):
    p = write(lib["movies"] / "A" / "run.exe", EXE)
    scan(client)
    assert len(items(client)) == 1
    p.unlink()
    out = scan(client)
    assert out["result"]["cleared"] == 1
    assert items(client) == []


# --- Remove (to quarantine) and Force delete (for good) ----------------------------------------


def trash_files(lib) -> list[Path]:
    return sorted((lib["data"] / ".mediamaster-trash").rglob("*.exe"))


def test_remove_moves_the_file_to_quarantine(client, lib):
    p = write(lib["movies"] / "A" / "run.exe", EXE)
    scan(client)
    rid = items(client)[0]["id"]
    r = client.post("/api/v1/suspicious/remove", json={"ids": [rid]})
    assert r.status_code == 200, r.text
    assert r.json()["moved"] == 1 and r.json()["refused"] == []
    assert not p.exists()
    assert [q.read_bytes() for q in trash_files(lib)] == [EXE]
    assert items(client) == []
    # it is in the Quarantine view, so it can be restored
    q = client.get("/api/v1/quarantine?limit=50").json()["items"]
    assert [Path(i["quarantine_path"]).name for i in q] == ["run.exe"]


def test_remove_in_preview_mode_changes_nothing_until_applied(client, lib):
    """Preview mode covers Remove too (SPEC §17.1): the first answer is the list of moves; nothing is
    moved, journaled or dropped from the list until the same request comes back with that token."""
    p = write(lib["movies"] / "A" / "run.exe", EXE)
    scan(client)
    assert client.patch("/api/v1/settings", json={"dry_run": True}).status_code == 200
    rid = items(client)[0]["id"]
    body = {"ids": [rid]}
    changes_before = client.get("/api/v1/history?limit=50").json()
    prev = client.post("/api/v1/suspicious/remove", json=body).json()
    assert prev["preview"] is True and prev["count"] == 1
    assert prev["ops"][0]["op"] == "quarantine" and prev["ops"][0]["src"] == str(p)
    assert p.exists() and trash_files(lib) == [] and len(items(client)) == 1
    assert client.get("/api/v1/history?limit=50").json() == changes_before, "no change row in preview"
    r = client.post("/api/v1/suspicious/remove?preview=false", json=body)
    assert r.status_code == 409 and p.exists(), "no token, no move"
    r = client.post("/api/v1/suspicious/remove?preview=false&preview_token=wrong", json=body)
    assert r.status_code == 409 and p.exists()
    r = client.post(f"/api/v1/suspicious/remove?preview=false&preview_token={prev['preview_token']}", json=body)
    assert r.status_code == 200 and r.json()["moved"] == 1, r.text
    assert not p.exists() and [q.read_bytes() for q in trash_files(lib)] == [EXE]


def test_force_delete_needs_a_confirmed_preview(client, lib):
    p = write(lib["movies"] / "A" / "run.exe", EXE)
    scan(client)
    rid = items(client)[0]["id"]
    body = {"ids": [rid]}
    r = client.post("/api/v1/suspicious/delete?preview=false", json=body)
    assert r.status_code == 409 and "Confirm first" in r.json()["detail"]
    r = client.post("/api/v1/suspicious/delete?preview=false&preview_token=wrong", json=body)
    assert r.status_code == 409
    assert p.exists(), "nothing is deleted without the dialog's say-so"
    assert client.post("/api/v1/suspicious/delete", json={"ids": []}).status_code == 400


def test_legacy_force_delete_uses_recoverable_quarantine(client, lib):
    p = write(lib["movies"] / "A" / "run.exe", EXE)
    keep = write(lib["movies"] / "A" / "Film.mkv", MKV)
    scan(client)
    rid = items(client)[0]["id"]
    body = {"ids": [rid]}
    prev = client.post("/api/v1/suspicious/delete?preview=true", json=body).json()
    assert prev["preview"] is True and prev["count"] == 1
    assert p.exists(), "a preview changes nothing"
    r = client.post(f"/api/v1/suspicious/delete?preview=false&preview_token={prev['preview_token']}",
                    json=body)
    assert r.status_code == 200, r.text
    assert r.json()["deleted"] == 0 and r.json()["moved"] == 1
    assert not p.exists() and keep.exists()
    assert any(f.read_bytes() == EXE for f in (lib["data"] / ".mediamaster-trash").rglob("*.exe"))
    assert items(client) == []


def test_remove_is_refused_when_deletions_are_switched_off(client, tmp_path):
    lib = setup_library(client, tmp_path, deletions=False)
    p = write(lib["movies"] / "A" / "run.exe", EXE)
    scan(client)
    rid = items(client)[0]["id"]
    out = client.post("/api/v1/suspicious/remove", json={"ids": [rid]}).json()
    assert out["moved"] == 0
    assert "deletions allowed" in out["refused"][0]["reason"]
    assert p.exists()


def test_a_file_outside_the_library_is_never_removed(client, lib, tmp_path, db=None):
    from mediamaster.db import new_session
    from mediamaster.models import SuspiciousFile

    outside = write(tmp_path / "elsewhere" / "run.exe", EXE)
    st = outside.stat()
    with new_session() as s:
        s.add(SuspiciousFile(path=str(outside), size=st.st_size, mtime=st.st_mtime,
                             ctime=st.st_ctime, rule="program", severity="high",
                             why="A program or script (.exe) in your media library.",
                             status="open"))
        s.commit()
    rid = items(client)[0]["id"]
    out = client.post("/api/v1/suspicious/remove", json={"ids": [rid]}).json()
    assert out["moved"] == 0 and "outside your folders" in out["refused"][0]["reason"]
    prev = client.post("/api/v1/suspicious/delete?preview=true", json={"ids": [rid]}).json()
    assert prev["count"] == 0 and prev["refused_count"] == 1
    r = client.post(f"/api/v1/suspicious/delete?preview=false&preview_token={prev['preview_token']}",
                    json={"ids": [rid]})
    assert r.status_code == 200 and r.json()["deleted"] == 0
    assert outside.exists()


def test_a_file_changed_since_the_scan_is_left_in_place(client, lib):
    p = write(lib["movies"] / "A" / "run.exe", EXE)
    scan(client)
    rid = items(client)[0]["id"]
    p.write_bytes(EXE + b"more")
    os.utime(p, (p.stat().st_atime, p.stat().st_mtime + 30))
    out = client.post("/api/v1/suspicious/remove", json={"ids": [rid]}).json()
    assert out["moved"] == 0 and "changed since the scan" in out["refused"][0]["reason"]
    assert p.exists()


def test_the_executable_bit_alone_is_not_a_finding(client, lib):
    """A library on NTFS, exFAT or a network share shows every file as executable: that must not
    flag the whole library (seen on Docker for Windows)."""
    p = write(lib["movies"] / "Film (2001)" / "Film (2001).mkv", MKV)
    os.chmod(p, 0o777)
    write(lib["movies"] / "Film (2001)" / "poster.jpg", JPG).chmod(0o777)
    scan(client)
    assert items(client) == []
