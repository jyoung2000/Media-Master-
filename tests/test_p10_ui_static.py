"""Phase 10 part 5 static checks (UI_SPEC v4; docs/plans/phase10-ui-part5.md §K).

These read the source tree and the built bundle. They prove the shape of the screens (header links,
no job-starting button in the bar, the list header or the pane, no polling, the redirects, the polish
rule in the shared styles) and the first-load budget. They do not click anything: the browser check
is Part 6's job."""

from __future__ import annotations

import gzip
import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = ROOT / "frontend" / "src"
DIST = ROOT / "frontend" / "dist"


def read(rel: str) -> str:
    return (SRC / rel).read_text(encoding="utf-8")


def all_sources() -> list[pathlib.Path]:
    return sorted(p for p in SRC.rglob("*") if p.suffix in (".ts", ".tsx"))


# --- the header ------------------------------------------------------------------------------


def test_logo_links_to_unfiltered_all_files():
    assert "<Brand />" in read("components/Shell.tsx")
    brand = read("components/Brand.tsx")
    assert '<Link className="brand" to="/?view=all"' in brand
    assert 'title="All files"' in brand


def test_header_links_are_inline_and_include_shared_links():
    src = read("components/HeaderLinks.tsx")
    assert "PreviewSwitch" not in read("components/Shell.tsx")
    assert "Preview mode" not in src
    fn = src[src.index("export function HeaderLinks") :]
    links = re.findall(r'<NavLink to="([^"]+)"[^>]*>([^<]+)</NavLink>', fn)
    assert links == [("/", "Files"), ("/history", "History"), ("/shares", "Shared Links"), ("/settings", "Settings")]
    assert "compress" not in fn.lower(), "the header links must not name Compress"
    assert "quarantine" not in fn.lower(), "the header links must not name Quarantine"
    css = read("styles.css")
    assert ".app-header .header-links { margin-left: auto; }" in css
    assert ".header-links { display: flex; flex-wrap: nowrap;" in css
    assert 'path="shares" element={<SharedLinks />}' in read("App.tsx")


def test_quarantine_is_not_repeated_in_the_shell_header_but_stays_in_sidebar():
    subheader = read("components/SubHeader.tsx")
    sidebar = read("components/files/Sidebar.tsx")
    assert 'key: "quarantine"' not in subheader
    assert '<h2 className="side-h">Quarantine</h2>' in sidebar
    assert 'formatSize(q?.bytes ?? 0)' in sidebar


def test_files_search_debounces_live_url_updates():
    src = read("components/files/FilesList.tsx")
    assert 'window.setTimeout(() => p.onSetParam("q", search), 250)' in src
    assert "total >= BULK_LIMIT" in src and "window.setTimeout(searchNow," in src
    assert 'if (await p.onSetParam("q", search) === false) setSearch(f.q)' in src
    assert "return () => window.clearTimeout(timer)" in src
    assert 'onChange={(e) => setSearch(e.target.value)}' in src
    assert 'setSp(next, { replace: k === "q" })' in read("pages/Browse.tsx")


def test_no_compress_link_in_any_header_component():
    for rel in ("components/Shell.tsx", "components/HeaderLinks.tsx"):
        assert 'to="/compress"' not in read(rel) and "to='/compress'" not in read(rel), rel


# --- no button that starts a job in the bar, the list header or the pane -----------------------

# Labels a button may carry in these three components. Each one controls a bar, a selection or the
# list's own view; none starts a file change (UI_SPEC v4 §2.2, §2.4, §2.5).
ALLOWED_LABELS = {
    "Pause", "Resume", "Stop", "Jobs", "Keep going", "Actions", "Done", "More", "Dismiss",
    "Clear filters", "Close", "Previous", "Next", "Open in the side pane", "Views and folders",
    "Hide views and folders", "Remove filter", "Watch", "×", "⋯", "▶", "Name", "Status", "Size", "Changed", "Saving",
    "Scan",  # the sidebar's "Scan" (not in GUARDED's bar; kept for the list's empty state only)
}
GUARDED = ("components/ActivityBar.tsx", "components/files/FilesList.tsx", "components/files/Pane.tsx")


def button_labels(src: str) -> list[str]:
    """The visible text of every <button> in a JSX source. The opening tag is read by brace depth,
    so an arrow function in an attribute does not end it; expressions in the text are dropped."""
    labels = []
    pos = 0
    while True:
        start = src.find("<button", pos)
        if start < 0:
            break
        i, depth = start + len("<button"), 0
        while i < len(src):
            ch = src[i]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
            elif ch == ">" and depth == 0:
                break
            i += 1
        end = src.find("</button>", i)
        body = src[i + 1 : end]
        pos = end + len("</button>")
        while True:  # drop expressions, innermost first, until none is left
            reduced = re.sub(r"\{[^{}]*\}", " ", body)
            if reduced == body:
                break
            body = reduced
        body = re.sub(r"<[^>]+>", " ", body)
        text = " ".join(body.split())
        if text:
            labels.append(text)
    return labels


def test_bar_list_header_and_pane_start_no_job():
    offenders = []
    for rel in GUARDED:
        for label in button_labels(read(rel)):
            if not any(label == a or label.startswith(a) for a in ALLOWED_LABELS):
                offenders.append(f"{rel}: {label!r}")
    assert not offenders, offenders


def test_bar_has_no_start_words_in_its_labels():
    labels = " ".join(button_labels(read("components/ActivityBar.tsx")))
    for word in ("Scan", "Sort", "Compress", "Optimize", "Test", "Delete", "Rename", "Restore", "Export", "Import"):
        assert word not in labels, word


def test_f8_moves_focus_to_the_bar():
    src = read("components/ActivityBar.tsx")
    assert 'e.key !== "F8"' in src and "barRef.current?.focus()" in src


# --- nothing polls ---------------------------------------------------------------------------

# setTimeout is allowed only where it is a debounce of an event, a long press, a focus after a close
# or a sheet's timing, never a poll. Every other file of the screens must not use it.
SET_TIMEOUT_OK = {
    "lib/events.ts",
    "components/ContextMenu.tsx",
    "components/files/FilesList.tsx",
}


def test_no_interval_anywhere_in_the_frontend():
    hits = [str(p.relative_to(ROOT)) for p in all_sources() if "setInterval" in p.read_text(encoding="utf-8")]
    assert not hits, hits


def test_no_refetch_interval_anywhere():
    hits = [str(p.relative_to(ROOT)) for p in all_sources() if "refetchInterval" in p.read_text(encoding="utf-8")]
    assert not hits, hits


def test_settimeout_only_where_it_is_not_polling():
    owned = [
        "components/ActivityBar.tsx", "components/SubHeader.tsx", "components/Shell.tsx", "lib/activity.ts",
        "pages/Browse.tsx", "components/files/Sidebar.tsx", "components/files/Pane.tsx", "components/files/Player.tsx",
        "components/files/menu.ts", "components/files/model.ts", "components/files/selection.ts", "components/files/Thumb.tsx",
        "components/files/FilesList.tsx", "components/ContextMenu.tsx", "lib/events.ts",
    ]
    hits = [rel for rel in owned if "setTimeout" in read(rel) and rel not in SET_TIMEOUT_OK]
    assert not hits, hits


def test_live_events_are_read_without_refetch_on_every_event():
    src = read("lib/events.ts")
    assert "resync" in src and "epoch" in src and "seq" in src
    assert "putJob(qc, d)" in src and "mergeSizes" in src


# --- routes and redirects --------------------------------------------------------------------


def test_redirects_are_in_the_router():
    src = read("App.tsx")
    assert 'path="compress" element={<CompressRedirect />}' in src
    assert '?view=compress&kind=${kind}' in src and 'params.get("tab") === "images"' in src
    assert 'path="quarantine" element={<Navigate to="/?view=quarantine" replace />}' in src
    assert 'path="activity" element={<Navigate to="/history" replace />}' in src
    assert 'path="sorted" element={<Navigate to="/?view=sorted" replace />}' in src
    assert 'path="duplicates" element={<Navigate to="/?view=duplicates" replace />}' in src


def test_the_compress_screen_is_gone():
    assert not (SRC / "pages" / "Compress.tsx").exists()


def test_history_and_settings_render_in_the_shell():
    src = read("App.tsx")
    assert "<Route element={<Shell />}>" in src
    assert 'path="history" element={<History />}' in src and 'path="settings" element={<Settings />}' in src


# --- the polish rule (UI_SPEC v4 §5) in the shared styles -----------------------------------


def test_polish_rule_is_in_the_shared_stylesheet():
    css = read("styles.css")
    shared = css[css.index("Phase 10 part 5 (UI_SPEC v4)") :]
    assert re.search(r"button,\s*\.btn,\s*\.btn-primary[^{]*\{\s*white-space:\s*nowrap", shared)
    assert re.search(r"\.btn,\s*\.btn-primary\s*\{[^}]*border-style:\s*solid", shared)
    assert "outline: 2px solid var(--ring)" in shared and "focus-visible" in shared
    assert "overflow: hidden" in shared  # chips, figures and menus close their own borders
    assert "min-height: 44px" in shared  # touch targets


def test_no_second_stylesheet_for_the_files_screen():
    assert not list(SRC.glob("styles_files*.css"))


# --- the bundle budget (check_phase9.sh item 20, the same measurement) ---------------------


def first_load_kb() -> float:
    """The same measurement as tools/check_phase9.sh item 20 (copied, not rewritten)."""
    dist = DIST
    html = (dist / "index.html").read_text()
    srcs = set(re.findall(r'<script[^>]+type="module"[^>]+src="([^"]+\.js)"', html))
    srcs |= set(re.findall(r'<link[^>]+rel="modulepreload"[^>]+href="([^"]+\.js)"', html))
    return round(sum(len(gzip.compress((dist / s.lstrip("/")).read_bytes(), 9)) for s in srcs) / 1024, 1)


def test_first_load_javascript_is_within_300_kb():
    if not (DIST / "index.html").exists():
        pytest.fail("frontend/dist is not built (run npm run build first)")
    kb = first_load_kb()
    assert kb <= 300, f"{kb} KB gzipped"


# --- the compare table matches the kind of file (music and photos, not only video) ----------


def test_compare_rows_are_chosen_by_the_kind_of_file():
    src = read("components/DuplicateCompare.tsx")
    for word in ("ROWS_BY_KIND", "rowsFor(members)", "Picture size"):
        assert word in src, f"DuplicateCompare.tsx no longer has {word!r}"
    image = src[src.index("image: ["):src.index("audio: [")]
    for gone in ("Subtitles", "Quality", "BITRATE", "LENGTH"):
        assert gone not in image, f"a photo must not be compared on {gone!r}"
    audio = src[src.index("audio: ["):src.index("video: [")]
    for gone in ("Subtitles", "Quality", '"Video"'):
        assert gone not in audio, f"a song must not be compared on {gone!r}"


# --- the Suspicious files tab (user request 2026-11-30) ---------------------------------------


def test_the_suspicious_tab_is_in_the_sidebar_and_the_view_list():
    """The tab is reachable: a sidebar entry with its count, and a label for the view."""
    side = read("components/files/Sidebar.tsx")
    assert '"/?view=suspicious"' in side and "s?.suspicious" in side
    assert 'suspicious: "Suspicious"' in read("components/files/model.ts")
    browse = read("pages/Browse.tsx")
    assert 'f.view === "suspicious" ? <SuspiciousFiles />' in browse, "the view must swap in the tab"


def test_the_suspicious_tab_offers_both_removals_and_asks_before_the_final_one():
    """Remove goes to quarantine; Force delete asks first and says it cannot be undone."""
    s = read("components/SuspiciousFiles.tsx")
    assert ">\n                    Remove\n" in s or ">Remove<" in s or "Remove\n" in s
    assert "Force delete…" in s
    assert 'title="Delete permanently?"' in s or 'title="Delete permanently?"'.replace('"', '"') in s
    assert "no copy in quarantine" in s and "cannot be restored" in s
    # the confirmed delete must carry the preview's token, so nothing is deleted without the dialog
    assert "preview=true" in s and "preview_token=${encodeURIComponent" in s
    # and a refusal from the server is shown in its own words
    assert "prev.ops?.[0]?.reason" in s


def test_the_suspicious_rows_keep_the_touch_target_at_phone_width():
    css = (SRC / "styles.css").read_text(encoding="utf-8")
    assert ".sus-do .btn, .sus-do .btn-danger, .sus-top .btn { min-height: 44px; }" in css
    assert "th.sus-name" in css, "the badge keeps its own line above the file name on a phone"


# --- Settings > Sign-in (user request 2026-11-30) ---------------------------------------------


def test_settings_has_the_sign_in_card():
    assert "<AccountCard />" in read("pages/Settings.tsx")
    card = read("components/AccountCard.tsx")
    assert 'api<{ username: string }>("/auth/account"' in card and '"PATCH"' in card
    assert "current_password" in card, "the current password is always sent"
    assert "autoComplete=\"new-password\"" in card and "autoComplete=\"current-password\"" in card
    assert "Save sign-in" in card


def test_the_default_sign_in_is_called_out_until_it_is_changed():
    card = read("components/AccountCard.tsx")
    assert "status.data?.default_credentials" in card
    assert "<strong>admin</strong>" in card
    assert "default_credentials" in read("pages/Login.tsx"), "the sign-in page says the default once"
    assert "default_credentials: boolean" in read("lib/api.ts")


def test_the_sign_in_boxes_keep_the_touch_target():
    css = (SRC / "styles_history_settings.css").read_text(encoding="utf-8")
    # styles.css gives card inputs `flex: 1 1 260px`, which outranks a plain `.mm-input`
    # rule and stretched every box to 260 px; the selector has to beat it.
    assert ".mm-cards .mm-account input.mm-input { flex: 0 0 auto; height: 44px;" in css
    assert ".mm-account-do .btn-primary { min-height: 44px; }" in css
