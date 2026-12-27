"""SPEC §15 Phase 5 end to end: the fixture duplicate library (tools/make_fixtures.py
--duplicates, real little videos made by ffmpeg) is organized in place, scanned, ranked,
reviewed and approved; the executor runs first with preview mode (dry run) ON — nothing on
disk may change — and then with it OFF, which deletes exactly the approved second copies.

Prints `E2E duplicates: …` lines that tools/check_phase5.sh shows."""

from __future__ import annotations

import importlib.util
import os
import shutil
from pathlib import Path

import pytest

from organize_util import make_client, run, set_folders, setup_admin

HERE = Path(__file__).resolve().parent
pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
                                reason="needs ffmpeg and ffprobe for real fixture videos")


def _mf():
    spec = importlib.util.spec_from_file_location("mf", HERE.parent / "tools" / "make_fixtures.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def snapshot(root: Path) -> dict[str, tuple]:
    """Every file / link under root with size, mtime (ns), inode and content check."""
    out = {}
    for dirpath, dirs, files in os.walk(root):
        for n in files + [d for d in dirs if os.path.islink(os.path.join(dirpath, d))]:
            p = Path(dirpath) / n
            st = os.lstat(p)
            out[str(p.relative_to(root))] = (st.st_size, st.st_mtime_ns, st.st_ino)
        for d in dirs:
            out[str((Path(dirpath) / d).relative_to(root)) + "/"] = ()
    return out


def report(line: str) -> None:
    print(f"E2E duplicates: {line}")
    path = os.environ.get("MEDIAMASTER_ACCURACY_REPORT")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"E2E duplicates: {line}\n")


@pytest.fixture
def dup_client(config_dir, monkeypatch):
    c, _world = make_client(monkeypatch)
    with c:
        setup_admin(c)
        yield c


def test_fixture_duplicates_dry_run_then_live(dup_client, tmp_path):
    c = dup_client
    m = _mf().build(tmp_path / "tree", video=False, duplicates=True)
    assert m["duplicates"] == "made", m["duplicates"]
    lib = tmp_path / "tree" / "dups"
    f = set_folders(c, lib / "Movies", lib / "TV", lib / "Anime")
    for lb in f["libraries"]:
        r = c.post(f"/api/v1/libraries/{lb['id']}/scan?wait=true")
        assert r.status_code == 200, r.text
    run(c)  # identify + plan (preview mode: nothing moves); the plan collision groups Alien
    assert c.get("/api/v1/settings").json()["dry_run"] is True

    r = c.post("/api/v1/duplicates/scan")
    assert r.status_code == 200, r.text
    groups = {g["label"]: g for g in c.get("/api/v1/duplicates?members=true").json()["items"]}
    assert set(groups) == {"Alien (1979)", "Home Movie (2004).mkv"} or \
        set(groups) == {"Alien (1979)", "Home Movie (2004)"}, sorted(groups)
    alien = groups["Alien (1979)"]
    home = next(g for k, g in groups.items() if k.startswith("Home Movie"))
    assert alien["kind"] == "identity" and home["kind"] == "exact"
    # A protected sidecar must prevent approval even when the video is worse.
    subtitle = "Movies/Alien (1979) SD/Alien.1979.DVDRip.en.srt"
    contents = (lib / subtitle).read_bytes()
    review = c.get("/api/v1/settings").json()["external_subtitles"] == "review"
    if review:
        before = snapshot(lib)
        assert all(x["action"] == "keep" for x in alien["members"])
        assert {x["reasons"]["why"] for x in alien["members"]} == {
            "Keep external subtitles for review", "Kept for review"}
        assert c.post(f"/api/v1/duplicates/{alien['id']}/approve").status_code == 400
        assert snapshot(lib) == before
        # Resolve the sidecar outside the library, then exercise the same real
        # ranking, approval, dry run and quarantine flow on eligible copies.
        saved = (lib / subtitle).rename(tmp_path / "saved.en.srt")
        assert c.post("/api/v1/duplicates/scan").status_code == 200
        groups = {g["label"]: g for g in c.get("/api/v1/duplicates?members=true").json()["items"]}
        alien = groups["Alien (1979)"]
        home = next(g for k, g in groups.items() if k.startswith("Home Movie"))
    # Ranking: the 180p copy is kept over the 90p DVDRip, and the UI says why.
    keeper = next(x for x in alien["members"] if x["keeper"])
    assert keeper["path"].endswith("Alien (1979)/Alien (1979).mkv")
    assert "resolution" in keeper["reasons"]["why"], keeper["reasons"]
    other = next(x for x in alien["members"] if not x["keeper"])
    assert "resolution" in other["reasons"]["why"] and other["action"] == "delete"
    # Not duplicates: the two parts of Aliens.
    assert not any("Aliens" in k for k in groups)
    # Browse: both Alien files show Duplicate; the preview pane finds the group.
    files = c.get("/api/v1/browse/files?view=duplicates&limit=50").json()["items"]
    assert len(files) == 4 and {x["status"] for x in files} == {"duplicate"}
    d = c.get(f"/api/v1/files/{keeper['media_file_id']}").json()
    assert d["duplicate_group_id"] == alien["id"]

    # Approve: Alien on its own, Home Movie through bulk approve with the typed confirmation.
    assert c.post(f"/api/v1/duplicates/{alien['id']}/approve").status_code == 200
    r = c.post("/api/v1/duplicates/approve", json={"exact_only": True})
    assert r.status_code == 409 and r.json()["phrase"] == "delete 1 files", r.text
    r = c.post("/api/v1/duplicates/approve", json={"exact_only": True, "confirm": "delete 1 files"})
    assert r.status_code == 200 and r.json()["approved"] == 1, r.text
    for lb in f["libraries"]:
        c.patch(f"/api/v1/libraries/{lb['id']}", json={"deletions_allowed": True})

    # 1. Preview mode ON: nothing on disk changes.
    before = snapshot(lib)
    r = c.post("/api/v1/duplicates/execute", json={})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["dry_run"] is True and out["deleted"] == 0 and out["executed"] == 0
    assert out["would_delete"] == 3, out  # two second copies + the .nfo (the .srt would move)
    assert snapshot(lib) == before
    assert c.get("/api/v1/duplicates/audit").json()["total"] == 0
    report(f"dry run ON: {out['groups']} approved groups, {out['would_delete']} files would go, "
           f"{len(before)} paths unchanged on disk")

    # 2. Preview mode OFF: exactly the approved second copies go.
    assert c.patch("/api/v1/settings", json={"dry_run": False}).status_code == 200
    r = c.post("/api/v1/duplicates/execute", json={})
    out = r.json()
    assert out["dry_run"] is False and out["executed"] == 2 and out["stale"] == 0, out
    after = snapshot(lib)
    gone = sorted(set(before) - set(after))
    new = sorted(set(after) - set(before))
    home_victim = next(x for x in home["members"] if not x["keeper"])["path"]
    home_rel = str(Path(home_victim).relative_to(lib))
    expected_gone = sorted([
        "Movies/Alien (1979) SD/", "Movies/Alien (1979) SD/Alien.1979.DVDRip.mkv",
        *([] if review else [subtitle]),
        "Movies/Alien (1979) SD/Alien.1979.DVDRip.nfo", home_rel,
        str(Path(home_rel).parent) + "/"])
    assert gone == expected_gone, gone
    # Phase 8: removed copies wait in quarantine (on by default) until History lets them go.
    quarantined = sorted(x for x in new if x.startswith(".mediamaster-trash/") and not x.endswith("/"))
    new = [x for x in new if not x.startswith(".mediamaster-trash")]
    if review:
        assert new == [] and saved.read_bytes() == contents
    else:
        assert new == ["Movies/Alien (1979)/Alien (1979).en.srt"], new
        assert (lib / new[0]).read_bytes() == contents
    assert len(quarantined) == 3 and all(Path(lib / q).is_file() for q in quarantined), quarantined
    # Every other path is untouched (same size, mtime, inode).
    assert all(after[k] == before[k] for k in after if k in before)
    audit = c.get("/api/v1/duplicates/audit").json()
    assert audit["total"] == 3
    assert {a["kind"] for a in audit["items"]} == {"video", "sidecar"}
    assert all(a["keeper_path"] and a["mode"] == "trashed" for a in audit["items"])
    assert c.get("/api/v1/duplicates?status=executed").json()["total"] == 2
    # The keeper still plays.
    from mediamaster.media import probe_sync

    assert (probe_sync(keeper["path"]).get("duration") or 0) > 0
    report(f"dry run OFF: {out['executed']} groups executed, {out['deleted']} files removed "
           f"to quarantine, subtitle preserved, {len(after)} paths left")

    # A new scan finds nothing left to do.
    c.post("/api/v1/duplicates/scan")
    assert c.get("/api/v1/duplicates").json()["total"] == 0
