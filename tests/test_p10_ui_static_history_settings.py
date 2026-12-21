"""Phase 10 part 5 (second half): static checks of the History tab and the Settings cards.

They read the source tree only (no browser, no server). The shell's checks (header links, the
activity bar, routes, the bundle size) are in tests/test_p10_ui_static.py, the other run's file."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from mediamaster.db import new_session
from mediamaster.models import (EpisodeRow, Identity, LibraryRoot, Match, MediaFile, ParsedNameRow,
                                SeriesGroup, utcnow)

ROOT = Path(__file__).resolve().parents[1]
FE = ROOT / "frontend" / "src"


def read(rel: str) -> str:
    return (FE / rel).read_text(encoding="utf-8")


def section(text: str, name: str) -> str:
    """The source of one exported component: from its `function` line to the next top-level export."""
    m = re.search(rf"^export (?:default )?function {name}\b", text, re.M)
    assert m, f"{name} is not in this file"
    nxt = re.search(r"^(?:export |function |const |/\*\*)", text[m.end():], re.M)
    return text[m.start(): m.end() + (nxt.start() if nxt else len(text))]


def all_frontend_source() -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in FE.rglob("*") if p.suffix in (".ts", ".tsx", ".css"))


def test_activity_card_is_gone():
    settings_cards = read("components/SettingsCards.tsx")
    settings_page = read("pages/Settings.tsx")
    assert "ActivityCard" not in settings_cards
    assert "ActivityCard" not in settings_page
    assert "All changes are on the History page" not in settings_cards


def test_advanced_card_has_no_history_number_or_quarantine_controls():
    adv = section(read("components/SettingsCards.tsx"), "AdvancedCard")
    for word in ("history_keep", "history-keep", "duplicate_trash", "trash-days", "aria-label=\"Quarantine\"",
                 "How many recent changes you can undo", "Switch quarantine off"):
        assert word not in adv, f"AdvancedCard still has {word!r}"
    # What stays on the card is the card's own switches.
    assert "Preview mode" not in adv and "dry_run" not in adv
    assert "Require typed confirmation" in adv and "bulk_confirm: form.bulk_confirm" in adv
    assert "hardlink_fallback" in adv and "anime_layout" in adv


def test_history_and_quarantine_cards_are_on_the_page_with_anchors():
    page = read("pages/Settings.tsx")
    assert "<HistoryCard" in page and "<QuarantineCard" in page
    cards = read("components/HistoryCards.tsx")
    assert 'id="history"' in cards and 'id="quarantine"' in cards
    assert 'id="folders"' in read("components/FoldersCard.tsx")
    assert 'id="compress"' in read("components/CompressCard.tsx")
    # The anchor scroll finds the card by its id (and the older h- ids).
    assert "getElementById(id)" in page and "getElementById(`h-${id}`)" in page


def test_quarantine_clear_and_purge_are_confirmed_and_run_as_jobs():
    cards = read("components/HistoryCards.tsx")
    compress = read("components/CompressCard.tsx")
    assert '"/quarantine/cleanup?async=true"' in cards
    assert "ConfirmDialog" in cards and "Clear old files from quarantine" in cards
    assert '"/compress/purge?async=true"' in compress  # the route is /api/v1/compress/purge (losses D1)
    assert "Purge now" in compress and "Saved so far" in compress
    assert "saySo" in compress  # the preview dialog (preview mode) runs first


def test_import_sends_the_raw_body_as_octet_stream():
    lib = read("lib/api_history_settings.ts")
    upload = lib[lib.index("export async function uploadBackup"):]
    upload = upload[: upload.index("\n}\n") + 3]
    assert '"Content-Type": "application/octet-stream"' in upload
    assert "body: file" in upload
    assert "FormData" not in upload and "multipart" not in upload.lower()
    assert 'fetch("/api/v1/backup/import"' in upload


def test_import_uses_plan_and_apply_with_the_plan_shapes():
    lib = read("lib/api_history_settings.ts")
    assert "`/backup/import/${planJobId}/plan`" in lib
    assert '"/backup/import/apply"' in lib
    assert "plan_job_id: planJobId" in lib and "preview_token: token" in lib
    preview = read("components/ImportPreview.tsx")
    for word in ("EXPIRED_WORDS", "CHANGED_WORDS"):
        assert word in preview
    assert "e.status === 404" in preview and "e.status === 409" in preview


def test_export_is_confirmed_and_downloads_the_job_result():
    hist = read("pages/History.tsx")
    assert "Export a backup of how your content is organized? It holds names, folders, matches and rules. No media." in hist
    assert "Download the backup" in hist and "backupDownloadPath" in hist


def test_no_polling_in_the_files_this_part_owns():
    owned = [
        "lib/api_history_settings.ts", "pages/History.tsx", "pages/Settings.tsx",
        "components/SettingsCards.tsx", "components/FoldersCard.tsx", "components/CompressCard.tsx",
        "components/HistoryCards.tsx", "components/HistoryPane.tsx", "components/ImportPreview.tsx",
    ]
    for rel in owned:
        text = read(rel)
        assert "setInterval" not in text, rel
        assert "refetchInterval" not in text, rel


def test_no_setinterval_anywhere_in_the_frontend():
    assert "setInterval" not in all_frontend_source()


def test_no_refetch_interval_anywhere_in_the_frontend():
    assert "refetchInterval" not in all_frontend_source()


def test_history_routes_read_the_query_parameters_the_shell_gives():
    hist = read("pages/History.tsx")
    for name in ('"kind"', '"file"', '"folder"', '"q"'):
        assert f"params.get({name})" in hist, name
    assert "?view=quarantine" in hist + read("components/ImportPreview.tsx")


@pytest.mark.parametrize("label", ["Export backup", "Import backup", "Revert this change", "Restore this file"])
def test_history_has_its_labels(label: str):
    assert label in read("pages/History.tsx") + read("components/HistoryPane.tsx") + read("components/ImportPreview.tsx")


def test_shared_styles_are_not_edited_by_this_part():
    """This part's styles live in its own file; the shared rules belong to the other run."""
    own = read("styles_history_settings.css")
    assert ".hs-" in own
    assert "import \"../styles_history_settings.css\"" in read("pages/History.tsx")
    assert "import \"../styles_history_settings.css\"" in read("pages/Settings.tsx")


# --- the pane payload (UI_SPEC v4 §2.7; part 5) ------------------------------------------


def _mf(path, now):
    return MediaFile(path=str(path), unit_path=str(path), unit_kind="file", role="video",
                     dev=path.stat().st_dev, inode=path.stat().st_ino, size=path.stat().st_size,
                     mtime=path.stat().st_mtime, state="applied", first_seen_at=now, last_seen_at=now,
                     updated_at=now)


@pytest.fixture
def show(client, admin, tmp_path):
    root = tmp_path / "TV"
    show_dir = root / "Show (2001)" / "Season 01"
    show_dir.mkdir(parents=True)
    ep1 = show_dir / "Show (2001) - S01E01.mkv"
    ep2 = show_dir / "Show (2001) - S01E02.mkv"
    ep1.write_bytes(b"a" * 100)
    ep2.write_bytes(b"b" * 100)
    now = utcnow()
    with new_session() as s:
        s.add(LibraryRoot(category="tv", path=str(root), organize_in_place=True, deletions_allowed=False))
        ident = Identity(category="tv", kind="series", source="tmdb", ext_id="1396", title="Show", year=2001,
                         external_ids="{}", episodes_loaded=True, updated_at=now)
        s.add(ident)
        s.flush()
        s.add_all([
            EpisodeRow(identity_id=ident.id, season=1, episode=1, absolute=1, title="Pilot", air_date="2001-03-02"),
            EpisodeRow(identity_id=ident.id, season=1, episode=2, absolute=2, title="Two", air_date="2001-03-09"),
            EpisodeRow(identity_id=ident.id, season=2, episode=1, absolute=3, title="Next", air_date="2002-01-01"),
        ])
        s.add(SeriesGroup(key="g1", memo_key="tv|Show|2001", category="tv", title="Show", year=2001,
                          folder=str(root / "Show (2001)"), status="matched", identity_id=ident.id))
        m1 = _mf(ep1, now)
        m2 = _mf(ep2, now)
        s.add_all([m1, m2])
        s.flush()
        s.add(Match(media_file_id=m1.id, identity_id=ident.id, season=1, episodes="[1]", episode_title="Pilot",
                    score=100, method="rule", decided_by="auto", note=None))
        # an anime-style file: absolute episode 13 counted from the start, converted to season 2 episode 1
        s.add(ParsedNameRow(media_file_id=m2.id, parser_version=1, title="Show", year=2001, season=None,
                            data=json.dumps({"title": "Show", "absolute_episode": 3, "episodes": [],
                                             "season": None})))
        s.add(Match(media_file_id=m2.id, identity_id=ident.id, season=2, episodes="[1]", episode_title="Next",
                    score=90, method="rule", decided_by="auto",
                    note="Episode 3 counted from the start of the show is season 2 episode 1."))
        s.commit()
        ids = {"ep1": m1.id, "ep2": m2.id}
    return {"ids": ids, "root": root, "show": root / "Show (2001)", "season": root / "Show (2001)" / "Season 01"}


def test_episode_payload_has_air_date_and_episode_count(client, show):
    d = client.get(f"/api/v1/files/{show['ids']['ep1']}").json()
    m = d["match"]
    assert m["air_date"] == "2001-03-02"
    assert m["absolute_episode"] == 1
    assert m["absolute_converted"] is False
    assert m["conversion_note"] is None
    assert m["series_episode_count"] == 3


def test_converted_anime_episode_says_how(client, show):
    d = client.get(f"/api/v1/files/{show['ids']['ep2']}").json()
    m = d["match"]
    assert m["absolute_episode"] == 3
    assert m["absolute_converted"] is True
    assert m["conversion_note"].startswith("Episode 3 counted from the start")
    assert m["air_date"] == "2002-01-01"


def test_series_folder_says_n_of_m(client, show):
    r = client.get("/api/v1/folders/series", params={"path": str(show["show"])})
    assert r.status_code == 200
    s = r.json()["series"]
    assert s["title"] == "Show" and s["here"] == 2 and s["episodes"] == 3 and s["season"] is None


def test_season_folder_counts_its_own_episodes(client, show):
    s = client.get("/api/v1/folders/series", params={"path": str(show["season"])}).json()["series"]
    assert s["season"] == 1 and s["here"] == 1 and s["episodes"] == 2


def test_series_folder_counts_distinct_episodes_not_files(client, show):
    with new_session() as db:
        first = db.get(Match, show["ids"]["ep1"])
        first.episodes = "[1, 2]"
        second = db.get(Match, show["ids"]["ep2"])
        second.season = 1
        second.episodes = "[2]"
        db.commit()
    for path in [show["show"], show["season"]]:
        series = client.get("/api/v1/folders/series", params={"path": str(path)}).json()["series"]
        assert series["here"] == 2


def test_unrelated_folder_has_no_series(client, show, tmp_path):
    other = tmp_path / "Movies"
    other.mkdir()
    assert client.get("/api/v1/folders/series", params={"path": str(other)}).json() == {"series": None}


# --- part 5 rows built in this part (UI_SPEC v4 §2, §2.5, §2.7, §8, §8.1, §10) -----------------

def test_pane_is_a_sheet_at_phone_width_and_has_a_close_control():
    css = read("styles_pane.css")
    assert "@media (max-width: 760px)" in css and ".pane.pane-sheet" in css
    assert "position: fixed" in css and "bottom: 0" in css
    pane = read("components/files/Pane.tsx")
    assert 'import "../../styles_pane.css"' in pane
    assert 'cls = n > 0 ? "pane pane-sheet" : "pane"' in pane
    assert "Close details" in pane


def test_pane_facts_show_matched_by_and_confidence():
    pane = read("components/files/Pane.tsx")
    assert "Matched by" in pane and "confidence {d.match.score} %" in pane


def test_pane_matched_block_shows_air_date_absolute_episode_and_conversion():
    pane = read("components/files/Pane.tsx")
    assert "Aired {m.air_date}" in pane
    assert "Absolute episode {m.absolute_episode}" in pane
    assert "How it was converted" in pane
    assert "episodes here" in pane and "/folders/series?path=" in pane


def test_history_export_says_when_libraries_were_checked_and_offers_scan_first():
    h = read("pages/History.tsx")
    assert "Last checked:" in h and "Scan first" in h
    assert "/items/scan?wait=false" in h


def test_history_result_summary_and_refused_candidates_are_named():
    h = read("pages/History.tsx")
    assert "put back ${num(\"put_back\")}, restored" in h and "refused ${refused}" in h
    # the candidates are named by the refusal's words (plan §5.8) and each one can be picked (part 6a)
    assert "Restore this one" in h and "pick" in h


def test_history_pane_has_name_and_place_restore_and_not_finished_box():
    p = read("components/HistoryPane.tsx")
    assert "Restore this name and place" in p and "/restore?async=true" in p
    assert "Not finished" in p and "Restore this file" in p
    assert "it is whole in quarantine" in p


def test_history_banner_links_originals_to_the_files_compress_view_and_empty_state():
    h = read("pages/History.tsx")
    assert "Originals of compressed videos and optimized images are not in this count" in h
    assert 'to="/?view=compress&kind=video"' in h
    assert "Nothing has been compressed yet. Compressed videos and optimized images will show up here." in h


def test_encoder_chips_and_disabled_video_follow_one_helper():
    e = read("lib/encoder.ts")
    assert '"CPU mode: slow"' in e and '"No video encoder"' in e
    assert "canEncodeVideo" in e and "Checking what this machine can encode with" in e
    c = read("components/CompressCard.tsx")
    assert 'from "../lib/encoder"' in c and "encoderView(c)" in c
    assert '"/compress/capabilities/redetect"' in c and 'caps.data?.state !== "unknown"' in c
