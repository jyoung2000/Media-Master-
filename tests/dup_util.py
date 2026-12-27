"""Helpers for the duplicate / delete-executor tests (SPEC §8). Fixtures only, in tmp_path."""

from __future__ import annotations

import os
from pathlib import Path

from sqlalchemy import select

LIVE = {"duration": 60.0, "has_video": True, "audio_langs": ["eng"], "audio_codecs": ["aac"]}


def fake_probe(_path: str) -> dict:
    """Stands in for ffprobe: every keeper plays for a minute (P3 is tested with real ffprobe)."""
    return dict(LIVE)


def setup_library(client, tmp_path: Path, *, deletions: bool = True, dry_run: bool = False) -> dict:
    """Admin, Movies / TV / Anime folders under tmp_path/data, deletions switch, preview mode."""
    r = client.post("/api/v1/setup", json={"username": "admin", "password": "correct horse"})
    assert r.status_code == 201, r.text
    data = tmp_path / "data"
    paths = {k: data / k.capitalize() for k in ("movies", "tv", "anime")}
    for p in paths.values():
        p.mkdir(parents=True, exist_ok=True)
    r = client.put("/api/v1/libraries", json={"movie": str(paths["movies"]), "tv": str(paths["tv"]),
                                              "anime": str(paths["anime"]), "new": ""})
    assert r.status_code == 200, r.text
    for lib in r.json()["libraries"]:
        rr = client.patch(f"/api/v1/libraries/{lib['id']}", json={"deletions_allowed": deletions})
        assert rr.status_code == 200, rr.text
    rr = client.patch("/api/v1/settings", json={"dry_run": dry_run})
    assert rr.status_code == 200, rr.text
    return {k: v.resolve() for k, v in paths.items()} | {"data": data.resolve()}


def write(path: Path, content: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def add_file(db, path: Path):
    from mediamaster.models import MediaFile

    st = os.lstat(path)
    if os.path.islink(path):
        st = os.stat(path)
    m = MediaFile(path=str(path), unit_path=str(path), unit_kind="file", role="video",
                  dev=st.st_dev, inode=st.st_ino, size=st.st_size, mtime=st.st_mtime,
                  state="applied", category="movie")
    db.add(m)
    db.flush()
    return m


def make_group(db, files: list[Path], keeper: Path, *, status: str = "approved") -> int:
    """A group as the scan records it, then approved by the user (SPEC §8.4)."""
    from mediamaster.duplicates.hashing import fingerprint
    from mediamaster.models import DuplicateGroup, DuplicateMember

    g = DuplicateGroup(key=f"test:{keeper}", kind="identity", category="movie", label="Test movie",
                       status=status)
    db.add(g)
    db.flush()
    for p in files:
        m = add_file(db, p)
        link = os.readlink(p) if os.path.islink(p) else None
        st = os.stat(p)
        db.add(DuplicateMember(group_id=g.id, media_file_id=m.id, path=str(p), size=st.st_size,
                               mtime=st.st_mtime, dev=st.st_dev, inode=st.st_ino,
                               fingerprint=fingerprint(p), link_target=link,
                               action="keep" if p == keeper else "delete"))
        if p == keeper:
            g.keeper_id = m.id
    db.commit()
    return g.id


def group(db, gid: int):
    from mediamaster.models import DuplicateGroup

    db.expire_all()
    return db.get(DuplicateGroup, gid)


def audit_rows(db) -> list:
    from mediamaster.models import DeletionAudit

    db.expire_all()
    return list(db.scalars(select(DeletionAudit).order_by(DeletionAudit.id)))
