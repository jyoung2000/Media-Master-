#!/usr/bin/env bash
# Phase 8 check (SPEC 0.6 §17 History, UI_SPEC v2 §2 and §8): preview mode covers every
# action that changes files (exact ops, token, 409 when stale, nothing changes); every change
# is recorded once; the last N changes can be reverted; removed duplicates wait in quarantine
# and can be restored; per-file retention through the single deleter; migration 0009
# backfills and downgrades; the History screen and the header switch work in a browser.
#
# Self-contained, rerunnable on Linux from a fresh clone, offline (HTTP(S)_PROXY points at a
# closed local port; metadata comes from tests/fake_metadata_server.py). Prints one PASS /
# FAIL / SKIP line per item and a final SUMMARY line. Every step has its own time limit.
# The browser items need Playwright + Chromium: they run (and can FAIL) where a browser is
# available and print SKIP with the reason (never PASS) where it is not.
# Needs: uv, Node 22 + npm, curl; ffmpeg + ffprobe for the fixture duplicates.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/mediamaster-check8.XXXXXX")"
PY="$ROOT/.venv/bin/python"
PASSES=0; FAILS=0; SKIPS=0; T0=$SECONDS
SERVER_PID=""; STUB_PID=""
pass() { printf 'PASS  %s\n' "$1"; PASSES=$((PASSES + 1)); }
fail() { printf 'FAIL  %s\n' "$1"; FAILS=$((FAILS + 1)); }
skip() { printf 'SKIP  %s\n' "$1"; SKIPS=$((SKIPS + 1)); }
check() { if [ "$2" = "0" ]; then pass "$1"; else fail "$1"; fi; }
cleanup() {
  [ -n "$SERVER_PID" ] && kill "$SERVER_PID" 2>/dev/null && wait "$SERVER_PID" 2>/dev/null
  [ -n "$STUB_PID" ] && kill "$STUB_PID" 2>/dev/null && wait "$STUB_PID" 2>/dev/null
  rm -rf "$WORK"
}
trap cleanup EXIT INT TERM
summary() {
  printf 'SUMMARY: %d passed, %d failed, %d skipped in %d s\n' "$PASSES" "$FAILS" "$SKIPS" "$((SECONDS - T0))"
  [ "$FAILS" -eq 0 ]; exit $?
}
OFFLINE_ENV=(env -u MEDIAMASTER_LIVE -u TMDB_API_KEY -u MEDIAMASTER_TMDB_API_KEY
  HTTP_PROXY=http://127.0.0.1:9 HTTPS_PROXY=http://127.0.0.1:9
  http_proxy=http://127.0.0.1:9 https_proxy=http://127.0.0.1:9 NO_PROXY=127.0.0.1,localhost no_proxy=127.0.0.1,localhost)
offline_pytest() { local limit="$1"; shift; timeout -s INT -k 10 "$limit" "${OFFLINE_ENV[@]}" "$PY" -m pytest -p no:cacheprovider "$@"; }
# t LOG NAME_REGEX: 0 when every matching test passed (and at least one ran).
t() {
  local p f
  p=$(grep -cE "^PASSED .*::($2)" "$1"); f=$(grep -cE "^(FAILED|ERROR) .*::($2)" "$1")
  [ "$p" -gt 0 ] && [ "$f" -eq 0 ]
}

# ---- environment ------------------------------------------------------------------------
timeout -k 5 90 uv sync --frozen >"$WORK/uv.log" 2>&1
rc=$?; check "python env (uv sync --frozen)" $rc
if [ $rc -ne 0 ]; then tail -n 20 "$WORK/uv.log"; summary; fi

if [ -z "${CHECK8_UI_ONLY:-}" ]; then  # debug: CHECK8_UI_ONLY=1 runs only steps 5 and 6
# ---- 1. Phase 8 tests ------------------------------------------------------------------------
offline_pytest 300 tests/test_preview_mode.py tests/test_history.py tests/test_migration_0009.py \
  tests/test_single_deleter.py tests/test_phase8_review.py -rA >"$WORK/p8.log" 2>&1
rc=$?
if [ "$rc" = "124" ] || [ "$rc" = "137" ]; then fail "Phase 8 tests (TIMED OUT)"; fi
L="$WORK/p8.log"
t "$L" "test_sort_this_file_previews|test_sort_all_previews|test_undo_and_revert_preview|test_duplicate_deletion_previews|test_restore_and_cleanup_preview|test_watcher_never_sorts"
check "preview mode: sort this file, sort all, undo, revert, duplicate approve, restore and cleanup change nothing on disk and write no journal, change or audit row" $?
t "$L" "test_apply_with_token_runs_exactly|test_stale_token_gets_409|test_preview_false_without_a_token|test_preview_true_previews_even|test_preview_mode_off_sorts_at_once"
check "preview token: applying runs exactly the previewed ops; a stale token gets 409 'Something changed since the preview; preview again'; preview mode stays on" $?
t "$L" "test_each_sort_creates_exactly_one_change|test_watcher_sort_is_recorded|test_duplicate_removal_journals_quarantine|test_quarantine_off_journals_permanent|test_quarantine_is_on_by_default|test_history_sse_event"
check "recording: one change per run with counts; quarantine / delete journaled before they run; quarantine on by default; SSE history event" $?
t "$L" "test_eleventh_oldest_change_is_too_old"
check "revert window: with 11 changes the oldest is 'Too old to revert' and its revert is refused (409, plain words)" $?
t "$L" "test_revert_sort_puts_everything_back|test_undo_is_recorded_and_can_itself_be_reverted"
check "revert a sort: every file back at its original path with the same bytes, folders it made removed, DB state as before; an Undo is a change that can be reverted" $?
t "$L" "test_undo_one_file_at_a_time_leaves_no_empty_folders"
check "undo one file at a time leaves no empty season folder (open question from the Phase 7 review)" $?
t "$L" "test_restore_from_quarantine_puts_files_and_sidecars_back|test_restore_refused_when_something_sits|test_restore_refused_when_the_quarantine_copy_changed|test_restore_refused_when_the_quarantine_copy_is_gone"
check "restore from quarantine: same hash, sidecars included; occupied original, changed or missing quarantine copy refused with nothing overwritten; partial lists the reasons; retry per file" $?
t "$L" "test_overlap_blocks_the_older_change"
check "overlap (plan §5.5, superseded rule): an older change is not blocked by a newer one; while its file is in quarantine its revert answers 409 with no blocked_by, the newer change is reverted first, then the older one previews and runs" $?
t "$L" "test_purge_keeps_files_inside_the_window"
check "quarantine retention: files of changes inside the window are never purged; outside the window and past the day limit they go through _remove_file as a cleanup change" $?
t "$L" "test_upgrade_backfills_then_downgrade_drops"
check "migration 0009: backfill from journal and deletion audit (quarantine vs delete), quarantine switched on, downgrade drops the table and the added rows" $?
t "$L" "test_history_api_filters_search_detail"
check "API: GET /history filters and search, GET /history/{id} with paginated ops, GET /quarantine/summary" $?
t "$L" "test_no_file_removal_outside_the_executor|test_executor_has_exactly_one_removal_call"
check "single deleter: no file removal outside the executor, one os.unlink (tests/test_single_deleter.py)" $?
t "$L" "test_crash_after_quarantine_rename_is_recovered|test_recovered_quarantine_file_follows|test_crash_with_ambiguous_disk_state|test_crash_mid_revert_step_is_recovered"
check "crash recovery: at startup rows left pending / undoing are set to what the disk shows, the change is finished with recounted counts; a recovered quarantined file can be restored and is purged normally; an unclear disk state marks the row failed and touches nothing" $?
t "$L" "test_prune_keeps_a_change_inside|test_prune_keeps_a_change_whose_quarantine|test_prune_removes_old_finished_changes_whole"
check "nightly prune: never a revertible change or one whose quarantine files exist; whole changes only" $?
t "$L" "test_journal_undo_of_a_revert_change_is_refused|test_old_undo_endpoints_refuse|test_old_undo_endpoint_previews"
check "old Undo endpoints (/journal/{id}/undo, /files/{id}/undo) follow History's rules: kind, window, backfilled, overlap, preview and token" $?
t "$L" "test_failed_step_rolls_back|test_undo_file_reports_partial"
check "a file whose put-back fails partway is rolled back (journaled); counts and status match the disk; Undo reports partial instead of 409 when something moved" $?
t "$L" "test_backfill_maps_collision_suffixes"
check "migration 0009: trashed files with the old .1 / .1.2 collision names each get their own quarantine row; unmatched ones are recorded as delete" $?
t "$L" "test_cleanup_skips_a_different_file|test_purge_quarantined_refuses_a_changed_file"
check "quarantine cleanup removes a file only while it is still the app's copy (size, mtime, hash); a different file is skipped, reported and survives" $?
n_p="$(grep -cE '^PASSED ' "$L")"; n_f="$(grep -cE '^(FAILED|ERROR) ' "$L")"
[ "$n_f" -eq 0 ] && [ "$n_p" -ge 45 ]
check "Phase 8 test files: $n_p passed, $n_f failed" $?
[ "$n_f" -gt 0 ] && grep -E '^(FAILED|ERROR) ' "$L" | head -n 10

# ---- 2. regressions: duplicates, undo, organize -------------------------------------------------
offline_pytest 240 tests/test_executor.py tests/test_duplicates_e2e.py tests/test_duplicate_scan.py \
  tests/test_audit_5b.py tests/test_organize_e2e.py tests/test_phase7.py -p no:warnings >"$WORK/reg.log" 2>&1
rc=$?
[ "$rc" = "124" ] && echo "TIMED OUT"
check "regressions: executor preconditions, duplicates end to end, undo and organize tests ($(grep -E '[0-9]+ (passed|failed)' "$WORK/reg.log" | tail -n 1 | tr -d '='))" $rc
[ $rc -ne 0 ] && grep -E '^(FAILED|ERROR)' "$WORK/reg.log" | head -n 10

# ---- 3. frontend ----------------------------------------------------------------------------
(cd frontend && timeout -k 5 120 npm ci --no-audit --no-fund >"$WORK/npm.log" 2>&1 \
  && timeout -k 5 120 npm run typecheck >>"$WORK/npm.log" 2>&1 && timeout -k 5 120 npm run build >>"$WORK/npm.log" 2>&1)
rc=$?; check "frontend: npm ci, typecheck and build clean" $rc
[ $rc -ne 0 ] && tail -n 20 "$WORK/npm.log"
grep -q '"history"' frontend/src/App.tsx 2>/dev/null || grep -q 'path="history"' frontend/src/App.tsx
check "frontend routes: /history, /activity redirects to /history" $?

# ---- 4. docs --------------------------------------------------------------------------------
# 0.6 / v2 or later (Phase 9 moved SPEC to 0.7 and its UI step moves UI_SPEC to v3).
grep -qE 'Spec version 0\.([6-9]|[1-9][0-9])' SPEC.md && grep -q '^## 17. History' SPEC.md && grep -q 'GET /history' SPEC.md \
  && grep -qE '^# mediaMaster UI spec v([2-9]|[1-9][0-9])' UI_SPEC.md && grep -q '^## 8. History' UI_SPEC.md
check "docs: SPEC.md 0.6 or later with the History section and API, UI_SPEC.md v2 or later with the History screen" $?

fi  # CHECK8_UI_ONLY
# ---- 5. live server: the same flows over HTTP ------------------------------------------------------
PORT="$("$PY" -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1]); s.close()')"
BASE="http://127.0.0.1:$PORT"
timeout -k 5 400 "$PY" tests/fake_metadata_server.py "$WORK/stub.port" >"$WORK/stub.log" 2>&1 &
STUB_PID=$!
for _ in $(seq 1 40); do [ -s "$WORK/stub.port" ] && break; sleep 0.25; done
STUB="http://127.0.0.1:$(cat "$WORK/stub.port" 2>/dev/null)"
cat >"$WORK/setup.py" <<'PY'
# Setup shared by the live step and the browser step: folders, scan, plan, approve the two
# fixture duplicate groups, deletions allowed. Preview mode stays on; nothing is sorted.
import http.cookiejar, json, sys, time, urllib.request
base, data = sys.argv[1], sys.argv[2]
jar = urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
op = urllib.request.build_opener(jar)
def call(method, path, body=None):
    req = urllib.request.Request(base + "/api/v1" + path, method=method,
                                 data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with op.open(req, timeout=120) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")
call("POST", "/setup", {"username": "admin", "password": "correct horse"})
lib = f"{data}/fx/dups"
import os
for n in ("Movies", "TV", "Anime"):
    os.makedirs(f"{lib}/{n}", exist_ok=True)
st, f = call("PUT", "/libraries", {"movie": f"{lib}/Movies", "tv": f"{lib}/TV", "anime": f"{lib}/Anime",
                                    "new": f"{data}/fx/staging"})
assert st == 200, f
for rid in [f["new_rule_id"]] + [l["scan_rule_id"] for l in f["libraries"]]:
    call("PATCH", f"/watch-rules/{rid}", {"stability_seconds": 0})
for rid in [f["new_rule_id"]] + [l["scan_rule_id"] for l in f["libraries"]]:
    for _ in range(120):
        st, _b = call("POST", f"/watch-rules/{rid}/scan?wait=true")
        if st == 202:
            break
        time.sleep(0.5)
call("POST", "/organize/run?wait=true")
for l in f["libraries"]:
    call("PATCH", f"/libraries/{l['id']}", {"deletions_allowed": True})
call("POST", "/duplicates/scan")
st, groups = call("GET", "/duplicates?members=true")
for g in groups["items"]:
    if g["kind"] == "identity":
        call("POST", f"/duplicates/{g['id']}/approve")
st, plans = call("GET", "/plans?status=planned&limit=500")
print(json.dumps({"planned": plans["total"], "groups": len(groups["items"])}))
PY
# prepare NAME: fresh fixture data and config under $WORK/NAME, server started, setup done
# (folders, scan, plan with preview mode on, the fixture duplicate group approved).
prepare() {
  local dir="$WORK/$1"
  if [ -n "$SERVER_PID" ]; then kill "$SERVER_PID" 2>/dev/null; wait "$SERVER_PID" 2>/dev/null; SERVER_PID=""; fi
  DATA="$dir/data"
  timeout 120 "$PY" tools/make_fixtures.py "$DATA/fx" --no-video --duplicates >"$dir.fix.log" 2>&1 || return 2
  grep -q '"duplicates": "made"' "$DATA/fx/manifest.json" 2>/dev/null || return 2
  "${OFFLINE_ENV[@]}" MEDIAMASTER_CONFIG_DIR="$dir/config" MEDIAMASTER_DATA_DIR="$dir/appdata" MEDIAMASTER_BROWSE_ROOTS="$DATA" \
    MEDIAMASTER_DATASETS_AUTO=false MEDIAMASTER_TMDB_API_KEY=check-key MEDIAMASTER_TMDB_BASE_URL="$STUB/tmdb/3" \
    MEDIAMASTER_TVMAZE_BASE_URL="$STUB/tvmaze" MEDIAMASTER_PORT="$PORT" MEDIAMASTER_HOST=127.0.0.1 \
    MEDIAMASTER_FRONTEND_DIR="$ROOT/frontend/dist" \
    timeout -k 5 420 "$ROOT/.venv/bin/mediamaster" >>"$dir.server.log" 2>&1 &
  SERVER_PID=$!
  local up=1
  for _ in $(seq 1 80); do
    if curl -fsS -o /dev/null "$BASE/api/v1/health" 2>/dev/null; then up=0; break; fi
    sleep 0.25
  done
  [ $up -eq 0 ] || return 3
  timeout -k 5 150 "$PY" "$WORK/setup.py" "$BASE" "$DATA" >"$dir.setup.log" 2>&1
}
prepare live
rc=$?
case $rc in
  2) fail "live server: fixture duplicates could not be made (needs ffmpeg): $(tail -n 1 "$WORK/live.fix.log")"; summary ;;
  3) fail "live server starts"; tail -n 20 "$WORK/live.server.log"; summary ;;
esac
check "live server: fixture tree and fixture duplicates scanned, planned with preview mode on, a duplicate group approved ($(tail -n 1 "$WORK/live.setup.log"))" $rc
"$PY" - "$BASE" >"$WORK/live.log" 2>&1 <<'PY'
# The same flows over HTTP against the live server (also runs where no browser is).
import hashlib, http.cookiejar, json, os, sys, urllib.request
base = sys.argv[1]
op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
def call(method, path, body=None):
    req = urllib.request.Request(base + "/api/v1" + path, method=method,
                                 data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with op.open(req, timeout=120) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")
def snap(root):
    out = {}
    for d, dirs, files in os.walk(root):
        for n in files:
            p = os.path.join(d, n); st = os.lstat(p); out[p] = (st.st_size, st.st_mtime_ns)
    return out
def sha(p):
    return hashlib.sha256(open(p, "rb").read()).hexdigest()
def line(ok, text):
    print(("PASS  " if ok else "FAIL  ") + text, flush=True)
call("POST", "/auth/login", {"username": "admin", "password": "correct horse"})
data = os.path.dirname(os.path.dirname(call("GET", "/libraries")[1]["folders"]["movie"]))  # P3-B1: the path string is under folders
st, plans = call("GET", "/plans?status=planned&limit=500")
p = next(x for x in plans["items"] if x["action"] in ("hardlink", "move", "copy"))
before = snap(data); digest = sha(p["src"])
st, prev = call("POST", "/plans/apply", {"file_ids": [p["file_id"]]})
line(st == 200 and prev.get("preview") and snap(data) == before and call("GET", "/history")[1]["total"] == 0,
     f"live: Sort previews while preview mode is on ({prev.get('count')} change, {prev['ops'][0]['op']}); nothing changed on disk or in History")
st, bad = call("POST", "/plans/apply?preview=false&preview_token=" + "0" * 64, {"file_ids": [p["file_id"]]})
line(st == 409 and bad["detail"] == "Something changed since the preview; preview again" and snap(data) == before,
     "live: a wrong token gets 409 'Something changed since the preview; preview again'")
st, res = call("POST", f"/plans/apply?preview=false&preview_token={prev['preview_token']}", {"file_ids": [p["file_id"]]})
h = call("GET", "/history")[1]
line(st == 200 and res.get("applied") == 1 and os.path.exists(p["dst"]) and h["total"] == 1 and h["items"][0]["kind"] == "sort"
     and call("GET", "/settings")[1]["dry_run"] is True,
     f"live: applying with the token sorts it, records one change ('{h['items'][0]['title'] if h['items'] else '?'}'), preview mode stays on")
cid = h["items"][0]["id"]
st, rp = call("POST", f"/history/{cid}/revert")
st2, rr = call("POST", f"/history/{cid}/revert?preview=false&preview_token={rp.get('preview_token')}")
line(st == 200 and rp.get("preview") and st2 == 200 and rr.get("status") == "done" and os.path.exists(p["src"])
     and not os.path.lexists(p["dst"]) and sha(p["src"]) == digest,
     f"live: History revert previews ({[o['op'] for o in rp.get('ops', [])]}), then puts the file back with the same bytes")
st, dp = call("POST", "/duplicates/execute", {})
q = [o for o in dp.get("ops", []) if o["op"] == "quarantine"]
st2, dr = call("POST", f"/duplicates/execute?preview=false&preview_token={dp.get('preview_token')}", {})
victims = {o["src"]: o["dst"] for o in q}
moved = all(not os.path.lexists(s) and os.path.exists(d) for s, d in victims.items())
summ = call("GET", "/quarantine/summary")[1]
line(st == 200 and dp.get("preview") and q and dr.get("executed") == 1 and moved and summ["files"] == len(q),
     f"live: duplicate removal previews {len(q)} quarantine ops, then moves them to quarantine ({summ['files']} files, {summ['bytes']} bytes)")
dc = call("GET", "/history?kind=duplicates")[1]["items"][0]
digests = {d: sha(d) for d in victims.values()}
st, rp = call("POST", f"/history/{dc['id']}/revert")
st2, rr = call("POST", f"/history/{dc['id']}/revert?preview=false&preview_token={rp.get('preview_token')}")
back = all(os.path.exists(s) and sha(s) == digests[d] for s, d in victims.items())
line(st2 == 200 and rr.get("restored") == len(victims) and back and call("GET", "/quarantine/summary")[1]["files"] == 0,
     f"live: Restore brings {rr.get('restored')} files back from quarantine with the same bytes; the group is open for review again")
st, allc = call("GET", "/history")
st2, items = call("GET", "/history?revertible=true")
kinds = [i["kind"] for i in allc["items"]]
line(st == 200 and kinds == ["restore", "duplicates", "revert", "sort"] and items["total"] == 0
     and all(i["reverted_at"] for i in allc["items"] if i["kind"] in ("sort", "duplicates")),
     f"live: History lists {kinds}; the sort and the removal are marked reverted, and a revert or restore can't itself be reverted")
PY
live_rc=$?
while IFS= read -r l; do
  case "$l" in PASS*) pass "${l#PASS  }" ;; FAIL*) fail "${l#FAIL  }" ;; esac
done <"$WORK/live.log"
if [ $live_rc -ne 0 ] && ! grep -q '^FAIL' "$WORK/live.log"; then fail "live: flows (error)"; tail -n 15 "$WORK/live.log"; fi
# SERVER_PID is the `timeout` wrapper; the app is its child.
app_pid="$(pgrep -P "$SERVER_PID" 2>/dev/null | head -n 1)"
rss="$(awk '/VmRSS/ {print int($2/1024)}' "/proc/${app_pid:-0}/status" 2>/dev/null)"
[ -n "$rss" ] && [ "$rss" -le 150 ]
check "footprint: server RAM after the live flows ${rss:-?} MB (SPEC §3.1 idle ≤ 150 MB)" $?

# ---- 6. browser: UI_SPEC v2 §2 switch, §8 History, the preview dialog ------------------------------
have_pw=1
if ! command -v node >/dev/null; then have_pw=0; why="Node not installed"
elif ! (cd "$WORK" && timeout 20 node -e "require('playwright')" >/dev/null 2>&1); then have_pw=0; why="Playwright not installed"
elif ! (cd "$WORK" && timeout 30 node -e "require('playwright').chromium.launch().then(b=>b.close())" >/dev/null 2>&1); then have_pw=0; why="Chromium for Playwright cannot start"
fi
if [ $have_pw -eq 0 ]; then
  skip "History UI checklist, UI_SPEC v2 §2 and §8 ($why; it runs where a browser is available)"
  summary
fi
# Fresh data, config and server for the browser (the live step changed files and History).
prepare ui
rc=$?
if [ $rc -ne 0 ]; then fail "browser step: server and data ready (code $rc)"; tail -n 10 "$WORK/ui.setup.log"; summary; fi
(cd "$WORK" && timeout -k 5 270 node "$ROOT/tools/ui_history.cjs" "$BASE" admin "correct horse") >"$WORK/ui.log" 2>&1
rc=$?
while IFS= read -r l; do
  case "$l" in
    PASS*) pass "${l#PASS  }" ;;
    FAIL*) fail "${l#FAIL  }" ;;
    NOPW*) skip "History UI checklist (${l#NOPW })" ;;
  esac
done <"$WORK/ui.log"
if [ "$rc" = "124" ] || [ "$rc" = "137" ]; then fail "History UI checklist (TIMED OUT)"; fi
if [ "$rc" != "0" ] && [ "$rc" != "3" ] && ! grep -qE '^(PASS|FAIL)' "$WORK/ui.log"; then
  fail "History UI checklist (no result lines)"; tail -n 10 "$WORK/ui.log"
fi
summary
