import type { MenuEntry } from "../ContextMenu";
import type { ArrMode } from "../../lib/arr";
import type { SaySo } from "../SaySo";
import { filtersOf, folderRow, mediaIdOf, rootOf, type FilesQuery, type Row } from "./model";
import type { Sel } from "./selection";
import type { SideTarget } from "./Sidebar";
import type { EncoderView } from "../../lib/encoder";
import type { PublicSettings } from "../../lib/api";
import { compressVideoDetail } from "../compress/askText";

/** What the menu acts on: the selection, or a sidebar folder / library heading / Quarantine (UI_SPEC v4 §2.6). */
export interface Target {
  f: FilesQuery;
  sel: Sel;
  rows: Row[];
  side?: SideTarget;
  total: number;
  libs: LibInfo;
  /** This machine's video encoder (UI_SPEC v4 §10): with none, Test and Compress video are disabled with its sentence. */
  encoder?: EncoderView;
}

/** The libraries as the menu needs them: each category's folder ids (for the filter), and the paths of
 * the library folders (their Rename and Delete are disabled, UI_SPEC v4 §2.6). */
export interface LibInfo {
  ids: Record<string, string>;
  roots: Map<string, string>; // path → category, used only to label the action
}

/** A question before an action that changes files (UI_SPEC v4 §5: it says what happens and to how many
 * files). `bodies` are the selections to count (their file count and size come from /selection/summary);
 * `count` is a count the caller already has (duplicate groups). `go` runs the action once confirmed. */
export interface Ask {
  title: string;
  verb: string;
  noun: string;
  detail: string;
  /** The detail built from the settings in effect when the question opens (Compress video). */
  detailFor?: (s: PublicSettings) => string;
  confirm: string;
  danger?: boolean;
  bodies: Record<string, unknown>[] | null;
  /** Count the approved duplicate groups from the server (the question then says how many). */
  countDups?: boolean;
  go: () => void;
}

/** What the actions call back into (Browse holds the dialogs and the URL). */
export interface Handlers {
  run: SaySo;
  go: (to: string) => void;
  rename: (row: Row) => void;
  combine: (paths: string[]) => void;
  remove: (selection: Sel, what: string) => void;
  watch: (row: Row) => void;
  /** Share… (jShare built in): a link with a player page and the movie/show info. */
  share: (row: Row) => void;
  releases: (row: Row, mode: ArrMode, itemKey?: string) => void;
  restoreTo: (rows: Row[]) => void;
  setFilter: (param: string, value: string) => void;
  clearFilters: () => void;
  lock: (t: Target, locked: boolean) => void;
  done: (text: string) => void;
  /** A run that answered with a job: show its progress bar above the list (removals). */
  track: (answer: unknown) => void;
  /** Shows the reason. A `fix` is offered beside it (a refused restore: Restore to…, UI_SPEC v4 §2.8). */
  fail: (e: unknown, fix?: { label: string; go: () => void }) => void;
  scan: (path: string) => void;
  ask: (a: Ask) => void;
  changeMatch: (row: Row) => void;
  leave: (row: Row) => void;
  /** A plain request that changes no file (Try again): no preview, no question. */
  plain: (path: string, label: string) => void;
  /** Show history of one file: by its uid (History's ?file=), read from the file's detail. */
  showHistory: (row: Row) => void;
}

const LOCKED = "Locked: unlock it first";
const LIB_NAME: Record<string, string> = { tv: "TV", movie: "Movies", anime: "Anime", mixed: "Mixed", new: "New files" };
const MATCHABLE = new Set(["ready", "sorted", "needs_you"]);

/** The selection as the server's resolver takes it (plan §8.5): explicit ids for files and pictures, a
 * folder, a library (its folder ids as a filter), or the whole view less the rows left out. */
export function selectionOf(t: Target): Record<string, unknown> | null {
  if (t.side?.library) {
    // A library by its folder ids; New files (watch rules, no library folder ids) by its one folder.
    const lib = t.side.library;
    if (lib.ids.length) return { view: "all", filters: { library: lib.ids.join(",") } };
    return lib.paths.length === 1 ? { folder: lib.paths[0], view: "all" } : null;
  }
  if (t.side?.row?.kind === "folder" && !t.side.row.id) return { folder: t.side.row.path, view: "all" };
  if (t.sel.all) {
    const except_folders = t.sel.except.filter((k) => k.startsWith("d:")).map((k) => k.slice(2));
    const except_candidates = t.sel.except.filter((k) => k.startsWith("c:")).map((k) => Number(k.slice(2)));
    const except = t.sel.except.map(mediaIdOf).filter((x): x is number => x !== null);
    // a series group left out (UI_SPEC v4 §2.4): its key, without the "G:" of the row key
    const exceptGroups = t.sel.except.filter((k) => k.startsWith("G:")).map((k) => k.slice(2));
    return { view: t.f.view === "compress" ? "compress" : t.f.view, q: t.f.q || undefined, folder: t.f.folder ?? undefined, filters: filtersOf(t.f), except, except_folders, except_candidates, ...(exceptGroups.length ? { except_groups: exceptGroups } : {}) };
  }
  const rows = t.rows;
  if (rows.length === 1 && rows[0].kind === "folder") return { folder: rows[0].path, view: "all" };
  // A series group row stands for all its files (FILE_MANAGER_PROMPT, selection); the files of a selected
  // group are left out of `ids`, which the server would only dedupe.
  const groups = rows.filter((r) => r.kind === "group" && r.groupKey).map((r) => r.groupKey as string);
  const groupSet = new Set(groups);
  const ids = rows.filter((r) => r.kind === "file" && !(r.groupKey && groupSet.has(r.groupKey))).map((r) => mediaIdOf(r.key)).filter((x): x is number => x !== null);
  const pics = rows.filter((r) => r.kind === "image" && r.candidateId != null).map((r) => r.candidateId as number);
  if (pics.length) return { candidate_ids: pics };
  if (groups.length) return { view: t.f.view, q: t.f.q || undefined, filters: filtersOf(t.f), groups, ids };
  return ids.length ? { ids } : null;
}

/** One selection per request. A selection of several folders is one request per folder (the server
 * resolves one folder at a time); files and pictures go in one request. Null when nothing is selected. */
export function bodiesOf(t: Target): Record<string, unknown>[] | null {
  if (t.side || t.sel.all || t.rows.length === 0) {
    const one = selectionOf(t);
    return one ? [one] : null;
  }
  const folders = t.rows.filter((r) => r.kind === "folder");
  const files = t.rows.filter((r) => r.kind !== "folder");
  if (folders.length === 0) {
    const one = selectionOf(t);
    return one ? [one] : null;
  }
  const out: Record<string, unknown>[] = folders.map((r) => ({ folder: r.path, view: "all" }));
  if (files.length) {
    const rest = selectionOf({ ...t, rows: files });
    if (rest) out.push(rest);
  }
  return out;
}

/** Entries for the menu of a selection, a folder, a heading or a quarantine row (plan §9.4 order). */
export function entriesFor(t: Target, h: Handlers): MenuEntry[] {
  const side = t.side;
  if (side?.quarantine) return [
    { id: "open", label: "Open Quarantine", onSelect: () => h.go("/?view=quarantine") },
    { id: "settings", label: "Quarantine settings", onSelect: () => h.go("/settings#quarantine") },
  ];
  if (side?.library) return libraryEntries(t, h);
  const rows = t.rows;
  if (rows.length === 0 && !t.sel.all) return [];
  if (rows.length > 0 && rows.every((r) => r.kind === "quarantine")) return quarantineEntries(t, h);

  const one = !t.sel.all && rows.length === 1;
  const row = one ? rows[0] : undefined;
  const folder = !!row && row.kind === "folder";
  const libraryFolder = folder && !!row && row.id === null && isLibraryFolder(t, row.path);
  const file = !!row && row.kind === "file";
  const anyLocked = rows.some((r) => r.locked);
  const bodies = bodiesOf(t);
  const noSel = !bodies;
  const off = (reason?: string) => ({ disabled: !!reason, reason });
  const lockedWhy = anyLocked ? LOCKED : undefined;
  const readyRows = rows.filter((r) => r.status === "ready").length;
  const firstPath = rows[0]?.path ?? "";
  const folderPath = folder && row ? row.path : firstPath;
  const scanFolders = rows.filter((r) => r.kind === "folder").map((r) => r.path);
  const scanTargets = scanFolders.length ? scanFolders : [folderPath ? folderPath.replace(/\/[^/]+$/, "") : ""].filter(Boolean);
  const items: MenuEntry[] = [];
  // Combine selected folders before counting and committing changes.
  const runEach = (path: string, label: string, shape: (b: Record<string, unknown>) => Record<string, unknown> = (b) => ({ selection: b })) => {
    const list = bodies ?? [];
    const requests = list.length > 1 && /^\/items\/(sort|rename_pattern)\b/.test(path)
      ? [{ selection: { parts: list.map((b) => shape(b).selection) } }]
      : list.map(shape);
    return Promise.all(requests.map((b) => h.run(path, b))).then((rs) => { if (rs.every((r) => r !== null)) h.done(`${label}: started.`); }).catch(h.fail);
  };
  const act = (id: string, label: string, path: string, reason?: string, shortcut?: string, shape?: (b: Record<string, unknown>) => Record<string, unknown>) => ({
    id, label, shortcut, ...off(reason), onSelect: () => runEach(path, label, shape),
  });
  const readyOf = (b: Record<string, unknown>) => ({ selection: { ...b, filters: { ...((b.filters as object) ?? {}), status: "ready" } } });
  const askRun = (a: Omit<Ask, "go">, path: string, label: string, shape?: (b: Record<string, unknown>) => Record<string, unknown>) =>
    h.ask({ ...a, go: () => { void runEach(path, label, shape); } });

  // 1. What mediaMaster does
  // A series group row has no folder of its own: Scan goes by the selection (its files, as the server resolves them)
  const hasGroup = rows.some((r) => r.kind === "group");
  if (row && (file || folder || (hasGroup && row.groupKey?.startsWith("i")))) {
    const root = folder ? rootOf(row.path, t.libs.roots.keys()) : undefined;
    const label = missingLabel(row.mediaKind, root && t.libs.roots.get(root));
    items.push({ id: "missing", label, onSelect: () => h.releases(row, "missing") });
    if (!libraryFolder) items.push({ id: "upgrades", label: "Find better versions…", ...off(lockedWhy), onSelect: () => h.releases(row, "upgrade") });
  }
  items.push({ id: "scan", label: "Scan", ...off(noSel ? "Choose files or a folder first." : undefined),
    onSelect: () => (hasGroup ? void runEach("/items/scan?wait=false", "Scanning") : scanTargets.forEach((p) => h.scan(p))) });
  if (!t.sel.all && !side && rows.length <= 2 && rows.every((r) => r.kind === "folder" && !isLibraryFolder(t, r.path))) {
    items.push({ id: "combine", label: "Combine folders…", ...off(lockedWhy),
      onSelect: () => h.combine(rows.map((r) => r.path)) });
  }
  const sortWhy = noSel ? "Choose files or a folder first." : lockedWhy;
  if (file) {
    items.push(act("sort", "Sort this file", "/items/sort?wait=false&request_nfo=true", sortWhy));
  } else {
    items.push({
      id: "sort", label: readyRows ? `Sort the ${readyRows} ready files` : "Sort the ready files", ...off(sortWhy),
      onSelect: () => askRun({ title: "Sort the ready files?", verb: "Sort", noun: "ready files",
        detail: "Each ready file moves to its place in your library. Undo puts it back.", confirm: "Sort", bodies: (bodies ?? []).map((b) => readyOf(b).selection) },
        "/items/sort?wait=false&request_nfo=true", "Sorting", readyOf),
    });
  }
  if (file) {
    const matchWhy = !row || !MATCHABLE.has(row.status ?? "") ? "Only a file that is ready, sorted or needs you can change its match"
      : undefined;
    items.push({ id: "match", label: "Change match", ...off(matchWhy), onSelect: () => row && h.changeMatch(row) });
    items.push(act("undo", "Undo", `/files/${row!.id}/undo?async=true`, lockedWhy, undefined, () => ({})));
  }
  if (file && row?.status === "needs_you") {
    items.push({ id: "leave", label: "Leave it here", onSelect: () => h.leave(row) });
  }
  if (file && row?.status === "problem") {
    items.push({ id: "retry", label: "Try again", onSelect: () => h.plain(`/files/${row.id}/reprocess`, "Trying again") });
  }
  if (row && (file || folder)) {
    items.push({
      id: "rename", label: "Rename", shortcut: "F2",
      ...off(libraryFolder ? "This is one of your library folders; change it in Settings" : lockedWhy),
      onSelect: () => h.rename(row),
    });
  } else {
    items.push({ id: "rename", label: "Rename", shortcut: "F2", ...off(rows.length > 1 ? "Rename one item at a time, or use Rename to the naming pattern" : "Choose one item to rename") });
  }
  items.push(act("pattern", "Rename to the naming pattern", "/items/rename_pattern?wait=false", noSel ? "Choose files or a folder first." : undefined));
  items.push(act("dups", "Look for duplicates", "/items/duplicates?wait=false", noSel ? "Choose files or a folder first." : undefined));
  if (rows.some((r) => r.status === "duplicate")) {
    items.push({
      id: "remove-dups", label: "Remove the approved duplicates",
      onSelect: () => h.ask({
        title: "Review approved duplicates", verb: "Review", noun: "approved duplicate groups",
        detail: "Permanent deletion cannot be undone.",
        detailFor: (s) => s.duplicate_permanent === true
          ? "Applying permanently deletes approved copies without quarantine. History cannot restore them. The kept copy stays."
          : "Applying moves approved copies to quarantine for recovery in History. The kept copy stays.",
        confirm: "Check removal", danger: true, bodies: null, countDups: true,
        go: () => { h.run("/duplicates/execute?async=true", {}).then((r) => { if (r !== null) h.track(r); }).catch(h.fail); },
      }),
    });
  }
  items.push({ id: "filter", label: "Filter", submenu: filterEntries(t, h) });
  items.push({ id: "compress", label: "Compress", submenu: compressEntries(t, h, bodies, lockedWhy, noSel, askRun) });

  // 2. The file-browser basics
  items.push({ id: "sep2", sep: true });
  items.push({ id: "watch", label: "Watch", ...off(!file ? (folder ? "Watch works on one file" : "Watch one file at a time") : undefined), onSelect: () => row && h.watch(row) });
  const shareable = rows.length === 1 && row != null && ((row.kind === "file" && row.id != null) || row.kind === "image" || (folder && !libraryFolder));
  items.push({
    id: "share", label: folder ? "Share series…" : "Share…",
    ...off(!shareable ? (folder ? "Choose a series below the library root" : rows.length > 1 ? "Share one file or series at a time" : "Choose a file or folder") : undefined),
    onSelect: () => row && h.share(row),
  });
  const lockLabel = anyLocked && rows.every((r) => r.locked) ? "Unlock" : "Lock";
  const wantLock = lockLabel === "Lock";
  const inherited = rows.some((r) => r.lockedBy);
  items.push({
    id: "lock", label: wantLock ? "Lock" : "Unlock", ...off(inherited ? "Unlock the containing folder first." : noSel ? "Choose files or a folder first." : undefined),
    onSelect: () => h.lock(t, wantLock),
  });
  items.push({
    id: "download", label: "Download", ...off(!file ? (folder ? "Folders can't be downloaded; open the folder and pick a file" : "Download one file at a time") : undefined),
    onSelect: () => row && downloadRow(row),
  });
  items.push({
    id: "history", label: "Show history",
    ...off(rows.length > 1 || row?.kind === "group" ? "Show history for one file or folder at a time" : undefined),
    onSelect: () => {
      if (!row) return;
      if (row.kind === "folder") h.go(`/history?folder=${encodeURIComponent(row.path)}`);
      else h.showHistory(row);
    },
  });
  items.push({
    id: "delete", label: "Delete", shortcut: "Del", danger: true,
    ...off(libraryFolder ? "This is one of your library folders; change it in Settings" : noSel ? "Choose files or a folder first." : lockedWhy),
    onSelect: () => h.remove(t.sel, folder ? "folder" : rows.length === 1 ? "file" : "items"),
  });
  if (rows.length && rows.every((r) => r.kind === "image")) {
    return items.filter((item) => ["share", "filter", "compress", "lock"].includes(item.id ?? ""));
  }
  return items;
}

function isLibraryFolder(t: Target, path: string): boolean {
  return t.libs.roots.has(path);
}

function missingLabel(kind?: Row["mediaKind"], cat?: string) {
  if (kind === "movie" || cat === "movie") return "Find missing movies…";
  if (kind === "series" || cat === "tv" || cat === "anime") return "Find missing episodes…";
  return "Find missing episodes or movies…";
}

function filterEntries(t: Target, h: Handlers): MenuEntry[] {
  const libraryIds = t.libs.ids;
  const opt = (id: string, label: string, param: string, value: string) => ({
    id, label, onSelect: () => h.setFilter(param, value),
  });
  return [
    opt("s-sorted", "Status: Sorted", "status", "sorted"),
    opt("s-ready", "Status: Ready", "status", "ready"),
    opt("s-waiting", "Status: Waiting", "status", "waiting"),
    opt("s-needs", "Status: Needs you", "status", "needs_you"),
    opt("s-dup", "Status: Duplicate", "status", "duplicate"),
    opt("s-left-alone", "Status: Left in place", "status", "left_alone"),
      opt("s-problem", "Status: Problem", "status", "problem"),
    { id: "sep-f1", sep: true },
    opt("k-video", "Kind: Videos", "kind", "video"),
    opt("k-image", "Kind: Pictures", "kind", "image"),
    { id: "sep-f2", sep: true },
    opt("l-yes", "Locked only", "locked", "true"),
    opt("l-no", "Not locked", "locked", "false"),
    { id: "sep-f3", sep: true },
    opt("c-can", "Compress: can be made smaller", "compress", "can_shrink"),
    opt("c-queued", "Compress: in the queue", "compress", "queued"),
    opt("c-done", "Compress: compressed", "compress", "compressed"),
    opt("c-skip", "Compress: skipped", "compress", "skipped"),
    { id: "sep-f4", sep: true },
    ...(["tv", "movie", "anime", "mixed", "other"] as const).map((c) => ({
      id: `lib-${c}`, label: `Library: ${LIB_NAME[c]}`, onSelect: () => h.setFilter("library", libraryIds[c] ?? ""),
      disabled: !libraryIds[c], reason: "No folder of this library yet",
    })),
    { id: "sep-f5", sep: true },
    { id: "clear", label: "Clear filters", disabled: !hasFilter(t.f), reason: "No filter is set", onSelect: () => h.clearFilters() },
  ];
}

function hasFilter(f: FilesQuery) {
  return !!(f.status || f.kind || f.library || f.locked || f.compress || f.q);
}

type AskRun = (a: Omit<Ask, "go">, path: string, label: string, shape?: (b: Record<string, unknown>) => Record<string, unknown>) => void;

function compressEntries(t: Target, h: Handlers, bodies: Record<string, unknown>[] | null, lockedWhy: string | undefined, noSel: boolean, askRun: AskRun): MenuEntry[] {
  const tracked = (path: string) => () => {
    if (!bodies) return;
    Promise.all(bodies.map((b) => h.run(path, { selection: b })))
      .then((rs) => rs.forEach((r) => { if (r !== null) h.track(r); })).catch(h.fail);
  };
  const askTracked = (a: Omit<Ask, "go">, path: string) => h.ask({ ...a, go: tracked(path) });
  const run = (path: string, label: string) => () => {
    if (!bodies) return;
    Promise.all(bodies.map((b) => h.run(path, { selection: b }))).then((rs) => { if (rs.every((r) => r !== null)) h.done(`${label}: started.`); }).catch(h.fail);
  };
  const pictures = t.rows.length > 0 && t.rows.every((r) => r.kind === "image");
  const videos = t.rows.length > 0 && t.rows.some((r) => r.kind === "file");
  const restoreable = t.rows.some((r) => r.compress?.state === "compressed");
  const why = noSel ? "Choose files or a folder first." : undefined;
  // No working video encoder: Test and Compress video say so with the server's sentence (UI_SPEC v4 §10).
  const noEncoder = t.encoder?.state === "none" ? t.encoder.sentence : undefined;
  return [
    { id: "check", label: "Check what can be made smaller", ...{ disabled: !!why, reason: why }, onSelect: run("/items/check_compress", "Checking") },
    { id: "test", label: "Test compression", disabled: !!why || pictures || !!noEncoder, reason: pictures ? "Test is for videos" : noEncoder ?? why, onSelect: tracked("/items/test?wait=false") },
    {
      id: "video", label: "Compress video (audio and subtitles untouched)", disabled: !!why || pictures || !videos || !!lockedWhy || !!noEncoder,
      reason: noEncoder ?? lockedWhy ?? (pictures ? "Pictures are optimized, not compressed" : why),
      onSelect: () => askTracked({
        title: "Compress the selected videos?", verb: "Compress", noun: "files",
        detail: "", detailFor: (s) => compressVideoDetail(t.rows, s),
        confirm: "Compress", bodies,
      }, "/items/compress?wait=false"),
    },
    {
      id: "image", label: "Optimize images (lossless)", disabled: !!why || !!lockedWhy || (!pictures && !t.rows.some((r) => r.kind === "image")), reason: lockedWhy ?? why ?? "Choose pictures first",
      onSelect: () => askTracked({
        title: "Optimize the selected pictures?", verb: "Optimize", noun: "pictures",
        detail: "Each picture is rewritten smaller with identical pixels, and checked before it replaces the original. The original waits in quarantine for 7 days, so you can restore it. Pictures that cannot be made smaller are skipped, with the reason.",
        confirm: "Optimize", bodies,
      }, "/items/optimize?wait=false"),
    },
    {
      id: "restore-orig", label: "Restore original", disabled: !restoreable, reason: "Nothing here is compressed",
      onSelect: () => {
        if (!bodies) return;
        askRun({
          title: "Restore the original of the selected files?", verb: "Restore", noun: "originals",
          detail: "A compressed file is replaced by its original. The compressed copy goes to quarantine.", confirm: "Restore", bodies,
        }, "/items/restore?async=true", "Restoring the originals", (b) => ({ selection: b, originals_only: true, mode: "original" }));
      },
    },
  ];
}

function quarantineEntries(t: Target, h: Handlers): MenuEntry[] {
  const rows = t.rows;
  const one = rows.length === 1 ? rows[0] : null;
  const restore = (mode: "original" | "to_folder", folder?: string) => {
    const ops = rows.map((r) => r.opId).filter((x): x is number => x != null);
    if (ops.length === 0) return;
    h.run("/quarantine/restore?async=true", { op_ids: ops, mode, folder }).then((r) => r !== null && h.done(`Restoring ${ops.length} ${ops.length === 1 ? "file" : "files"}: started.`))
      .catch((e: unknown) => h.fail(e, { label: "Restore to…", go: () => h.restoreTo(rows) }));
  };
  const compressed = rows.some((r) => r.why === "compressed_original");
  const recorded = rows.every((r) => r.recorded !== false);
  const canWatch = !!one?.opId && /\.(mp4|mkv|m4v|webm|mov|avi|mpg|mpeg|wmv|mp3|m4a|wav|ogg|flac|opus)$/i.test(one.name);
  const protectedFiles = rows.some((r) => !r.protectedUntil || Date.parse(r.protectedUntil) > Date.now());
  const forceDelete = () => {
    const op_ids = rows.map((r) => r.opId).filter((x): x is number => x != null);
    const paths = rows.filter((r) => r.opId == null).map((r) => r.path);
    const n = rows.length;
    h.ask({
      title: "Delete permanently?", verb: "Permanently delete", noun: n === 1 ? `file "${rows[0].name}"` : `${n} selected files`,
      detail: "These files are removed from quarantine for good. They can't be restored afterwards.",
      confirm: "Delete permanently", danger: true, bodies: null,
      go: () => {
        const body = { op_ids, paths };
        h.run<{ deleted: number; failed: number; refused: number }>("/quarantine/delete", body)
          .then((r) => r !== null && h.done(`Deleted ${r.deleted} ${r.deleted === 1 ? "file" : "files"} permanently`
            + (r.failed + r.refused ? `; ${r.failed + r.refused} left in quarantine.` : ".")))
          .catch((e: unknown) => h.fail(e));
      },
    });
  };
  return [
    compressed ? {
      id: "restore", label: "Restore original", disabled: !one?.opId, reason: "Choose one compressed original",
      onSelect: () => h.ask({
        title: "Restore original?", verb: "Restore", noun: "original", bodies: null, confirm: "Restore",
        detail: "The original will replace the compressed file after both copies pass verification.",
        go: () => { h.run("/quarantine/restore?async=true", { op_ids: [one?.opId], mode: "original", restore_original: true })
          .then((r) => r !== null && h.done("Restoring the original.")).catch(h.fail); },
      }),
    } : { id: "restore", label: "Restore", disabled: !recorded, reason: "No record of where this came from", onSelect: () => restore("original") },
    { id: "restore-to", label: "Restore to…", disabled: !recorded || compressed, reason: compressed ? "Use Restore original" : "No record of where this came from", onSelect: () => h.restoreTo(rows) },
    { id: "watch", label: "Watch", disabled: !canWatch, reason: "Choose one recorded video or audio file", onSelect: () => one && h.watch(one) },
    { id: "download", label: "Download", disabled: !one?.opId, reason: "Choose one recorded file", onSelect: () => one && one.opId != null && window.location.assign(`/api/v1/quarantine/${one.opId}/download`) },
    { id: "history", label: "Show history", disabled: rows.length !== 1, reason: "Show history for one file at a time", onSelect: () => one && h.go(`/history?q=${encodeURIComponent(one.name)}`) },
    { id: "force-delete", label: "Delete permanently…", disabled: !rows.length || protectedFiles, reason: !recorded ? "No recorded removal date" : protectedFiles ? "Protected for seven days after removal" : "Choose files first", onSelect: forceDelete },
  ];
}

function libraryEntries(t: Target, h: Handlers): MenuEntry[] {
  const lib = t.side!.library!;
  const sel = selectionOf(t);
  const body = { selection: sel ?? {} };
  const noFolder = !sel ? "Choose a folder of this library first." : undefined;
  const act = (id: string, label: string, path: string) => ({
    id, label, disabled: !!noFolder, reason: noFolder, onSelect: () => h.run(path, body).then((r) => r !== null && h.done(`${label}: started.`)).catch(h.fail),
  });
  const missing = lib.paths.map(path => ({
    id: "missing-" + path, label: path,
    onSelect: () => h.releases(folderRow({ name: path, path, count: 0, sorted: 0 }), "missing"),
  }));
  return [
    { id: "missing", label: missingLabel(undefined, lib.cat),
      ...(missing.length === 1 ? { onSelect: missing[0].onSelect } : { submenu: missing }) },
    { id: "scan", label: "Scan", onSelect: () => lib.paths.forEach((p) => h.scan(p)) },
    {
      id: "sort-all", label: "Sort all", disabled: !!noFolder || lib.organizeInPlace === false,
      reason: lib.organizeInPlace === false ? "Enable Sort out of Other for every Other folder in Settings › Advanced first." : noFolder,
      onSelect: () => h.ask({
        title: "Sort all the ready files of this library?", verb: "Sort", noun: "files in this library",
        detail: lib.cat === "other" ? "Hardlink ready files to Movies, TV or Anime. Your original downloads stay in Other for seeding."
          : "Every ready file moves to its place in your library. Undo puts each one back.", confirm: "Sort", bodies: [body.selection as Record<string, unknown>],
        go: () => { h.run("/items/sort?wait=false", body).then((r) => r !== null && h.done("Sort all: started.")).catch(h.fail); },
      }),
    },
    { id: "check", label: "Check what can be made smaller", disabled: !!noFolder, reason: noFolder, onSelect: () => h.run("/items/check_compress", body).catch(h.fail) },
    act("dups", "Look for duplicates", "/items/duplicates?wait=false"),
    { id: "filter", label: "Filter", submenu: filterEntries(t, h) },
    {
      id: "history", label: "Show history",
      disabled: lib.paths.length !== 1, reason: "Show history for one folder at a time",
      onSelect: () => h.go(`/history?folder=${encodeURIComponent(lib.paths[0] ?? "")}`),
    },
  ];
}

/** Watch and download use the file's own endpoints (UI_SPEC v4 §2.5, §2.6). */
export function downloadRow(row: Row) {
  if (row.id == null) return;
  const a = document.createElement("a");
  a.href = `/api/v1/files/${row.id}/download`;
  a.rel = "noopener";
  a.download = row.name;
  document.body.appendChild(a);
  a.click();
  a.remove();
}
