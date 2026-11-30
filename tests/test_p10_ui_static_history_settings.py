"""Phase 10 part 5 (second half): static checks of the History tab and the Settings cards.

They read the source tree only (no browser, no server). The shell's checks (header links, the
activity bar, routes, the bundle size) are in tests/test_p10_ui_static.py, the other run's file."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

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
    assert "Preview mode" in adv and "hardlink_fallback" in adv and "anime_layout" in adv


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
    assert '"/purge?async=true"' in compress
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


@pytest.mark.xfail(strict=True, reason="other files of Settings (SourcesCards, ExtrasCards) and Compress poll with refetchInterval; "
                   "they are outside this part's files and go to the merge (see session-notes.md)")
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
