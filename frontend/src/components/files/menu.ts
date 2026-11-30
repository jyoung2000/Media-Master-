import type { MenuEntry } from "../ContextMenu";
import type { SaySo } from "../SaySo";
import { filtersOf, mediaIdOf, type FilesQuery, type Row } from "./model";
import type { Sel } from "./selection";
import type { SideTarget } from "./Sidebar";

/** What the menu acts on: the selection, or a sidebar folder / library heading / Quarantine (UI_SPEC v4 §2.6). */
export interface Target {
  f: FilesQuery;
  sel: Sel;
  rows: Row[];
  side?: SideTarget;
  total: number;
  libs: LibInfo;
}

/** The libraries as the menu needs them: each category's folder ids (for the filter), and the paths of
 * the library folders (their Rename and Delete are disabled, UI_SPEC v4 §2.6). */
export interface LibInfo {
  ids: Record<string, string>;
  roots: Set<string>;
}

/** What the actions call back into (Browse holds the dialogs and the URL). */
export interface Handlers {
  run: SaySo;
  go: (to: string) => void;
  rename: (row: Row) => void;
  remove: (rows: Row[], what: string) => void;
  watch: (row: Row) => void;
  restoreTo: (rows: Row[]) => void;
  setFilter: (param: string, value: string) => void;
  clearFilters: () => void;
  lock: (t: Target, locked: boolean) => void;
  done: (text: string) => void;
  fail: (e: unknown) => void;
  scan: (path: string) => void;
}

const LOCKED = "Locked: unlock it first";
const LIB_NAME: Record<string, string> = { tv: "TV", movie: "Movies", anime: "Anime", new: "New files" };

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
    const except = t.sel.except.map(mediaIdOf).filter((x): x is number => x !== null);
    return { view: t.f.view === "compress" ? "compress" : t.f.view, q: t.f.q || undefined, folder: t.f.folder ?? undefined, filters: filtersOf(t.f), except };
  }
  const rows = t.rows;
  if (rows.length === 1 && rows[0].kind === "folder") return { folder: rows[0].path, view: "all" };
  const ids = rows.filter((r) => r.kind === "file").map((r) => mediaIdOf(r.key)).filter((x): x is number => x !== null);
  const pics = rows.filter((r) => r.kind === "image" && r.candidateId != null).map((r) => r.candidateId as number);
  if (pics.length) return { candidate_ids: pics };
  return ids.length ? { ids } : null;
}

/** Entries for the menu of a selection, a folder, a heading or a quarantine row (plan §9.4 order). */
export function entriesFor(t: Target, h: Handlers): MenuEntry[] {
  const side = t.side;
  if (side?.quarantine) return [];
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
  const selBody = selectionOf(t);
  const body = selBody ? { selection: selBody } : null;
  const noSel = !body;
  const off = (reason?: string) => ({ disabled: !!reason, reason });
  const lockedWhy = anyLocked ? LOCKED : undefined;
  const readyRows = rows.filter((r) => r.status === "ready").length;
  const firstPath = rows[0]?.path ?? "";
  const folderPath = folder && row ? row.path : firstPath;
  const scanFolder = folder && row ? row.path : firstPath ? firstPath.replace(/\/[^/]+$/, "") : "";
  const items: MenuEntry[] = [];
  const act = (id: string, label: string, path: string, reason?: string, shortcut?: string, extra: Record<string, unknown> = {}) => ({
    id, label, shortcut, ...off(reason),
    onSelect: () => h.run(path, { ...(body ?? {}), ...extra }).then((r) => r !== null && h.done(`${label}: started.`)).catch(h.fail),
  });

  // 1. What mediaMaster does
  items.push({ id: "scan", label: "Scan", ...off(noSel ? "Choose files or a folder first." : undefined),
    onSelect: () => h.scan(scanFolder || folderPath) });
  const sortWhy = noSel ? "Choose files or a folder first." : lockedWhy;
  if (file) {
    items.push(act("sort", "Sort this file", "/items/sort?wait=false", sortWhy, undefined));
  } else {
    items.push(act("sort", `Sort the ${readyRows || "ready"} ready files`, "/items/sort?wait=false", sortWhy, undefined,
      folder || t.sel.all ? { selection: { ...(selBody ?? {}), filters: { ...(selBody?.filters as object ?? {}), status: "ready" } } } : {}));
  }
  if (file) {
    items.push({ id: "match", label: "Change match", ...off("Change the match from the Needs you or Problems view for now.") });
    items.push(act("undo", "Undo", `/files/${row!.id}/undo?async=true`, lockedWhy, undefined, {}));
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
    items.push({ id: "remove-dups", label: "Remove the approved duplicates", onSelect: () => h.run("/duplicates/execute?async=true", {}).then(() => h.done("Removing the approved duplicates: started.")).catch(h.fail) });
  }
  items.push({ id: "filter", label: "Filter", submenu: filterEntries(t, h) });
  items.push({ id: "compress", label: "Compress", submenu: compressEntries(t, h, body, lockedWhy, noSel) });

  // 2. The file-browser basics
  items.push({ id: "sep2", sep: true });
  items.push({ id: "watch", label: "Watch", ...off(!file ? (folder ? "Watch works on one file" : "Watch one file at a time") : undefined), onSelect: () => row && h.watch(row) });
  const lockLabel = anyLocked && rows.every((r) => r.locked) ? "Unlock" : "Lock";
  const wantLock = lockLabel === "Lock";
  items.push({
    id: "lock", label: wantLock ? "Lock" : "Unlock", ...off(noSel ? "Choose files or a folder first." : undefined),
    onSelect: () => h.lock(t, wantLock),
  });
  items.push({
    id: "download", label: "Download", ...off(!file ? (folder ? "Folders can't be downloaded; open the folder and pick a file" : "Download one file at a time") : undefined),
    onSelect: () => row && downloadRow(row),
  });
  items.push({
    id: "history", label: "Show history",
    ...off(rows.length > 1 ? "Show history for one file or folder at a time" : undefined),
    onSelect: () => {
      if (!row) return;
      h.go(row.kind === "folder" ? `/history?folder=${encodeURIComponent(row.path)}` : `/history?file=${row.id}`);
    },
  });
  items.push({
    id: "delete", label: "Delete", shortcut: "Del", danger: true,
    ...off(libraryFolder ? "This is one of your library folders; change it in Settings" : noSel ? "Choose files or a folder first." : undefined),
    onSelect: () => h.remove(rows, folder ? "folder" : rows.length === 1 ? "file" : "items"),
  });
  return items;
}

function isLibraryFolder(t: Target, path: string): boolean {
  return t.libs.roots.has(path);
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
    ...(["tv", "movie", "anime"] as const).map((c) => ({
      id: `lib-${c}`, label: `Library: ${LIB_NAME[c]}`, onSelect: () => h.go(`/?library=${encodeURIComponent(libraryIds[c] ?? "")}`),
      disabled: !libraryIds[c], reason: "No folder of this library yet",
    })),
    { id: "sep-f5", sep: true },
    { id: "clear", label: "Clear filters", disabled: !hasFilter(t.f), reason: "No filter is set", onSelect: () => h.clearFilters() },
  ];
}

function hasFilter(f: FilesQuery) {
  return !!(f.status || f.kind || f.library || f.locked || f.compress);
}

function compressEntries(t: Target, h: Handlers, body: Record<string, unknown> | null, lockedWhy: string | undefined, noSel: boolean): MenuEntry[] {
  const run = (path: string) => () => {
    if (!body) return;
    h.run(path, body).then((r) => r !== null && h.done("Started.")).catch(h.fail);
  };
  const pictures = t.rows.length > 0 && t.rows.every((r) => r.kind === "image");
  const videos = t.rows.length > 0 && t.rows.some((r) => r.kind === "file");
  const restoreable = t.rows.some((r) => r.compress?.state === "compressed");
  const why = noSel ? "Choose files or a folder first." : undefined;
  return [
    { id: "check", label: "Check what can be made smaller", ...{ disabled: !!why, reason: why }, onSelect: run("/items/check_compress") },
    { id: "test", label: "Test compression", disabled: !!why || pictures, reason: pictures ? "Test is for videos" : why, onSelect: run("/items/test?wait=false") },
    { id: "video", label: "Compress video (audio and subtitles untouched)", disabled: !!why || pictures || !videos || !!lockedWhy, reason: lockedWhy ?? (pictures ? "Pictures are optimized, not compressed" : why), onSelect: run("/items/compress?wait=false") },
    { id: "image", label: "Optimize images (lossless)", disabled: !!why || (!pictures && !t.rows.some((r) => r.kind === "image")), reason: why ?? "Choose pictures first", onSelect: run("/items/optimize?wait=false") },
    { id: "restore-orig", label: "Restore original", disabled: !restoreable, reason: "Nothing here is compressed", onSelect: () => body && h.run("/items/restore?async=true", { ...body, mode: "original" }).then((r) => r !== null && h.done("Restoring the original: started.")).catch(h.fail) },
  ];
}

function quarantineEntries(t: Target, h: Handlers): MenuEntry[] {
  const rows = t.rows;
  const one = rows.length === 1 ? rows[0] : null;
  const restore = (mode: "original" | "to_folder", folder?: string) => {
    const ops = rows.map((r) => r.opId).filter((x): x is number => x != null);
    if (ops.length === 0) return;
    h.run("/quarantine/restore?async=true", { op_ids: ops, mode, folder }).then((r) => r !== null && h.done(`Restoring ${ops.length} ${ops.length === 1 ? "file" : "files"}: started.`)).catch(h.fail);
  };
  const recorded = rows.every((r) => r.recorded !== false);
  return [
    { id: "restore", label: "Restore", disabled: !recorded, reason: "No record of where this came from", onSelect: () => restore("original") },
    { id: "restore-to", label: "Restore to…", disabled: !recorded, reason: "No record of where this came from", onSelect: () => h.restoreTo(rows) },
    { id: "watch", label: "Watch", disabled: rows.length !== 1, reason: "Watch one file at a time", onSelect: () => one && h.watch(one) },
    { id: "download", label: "Download", disabled: rows.length !== 1, reason: "Download one file at a time", onSelect: () => one && one.opId != null && window.location.assign(`/api/v1/quarantine/${one.opId}/download`) },
    { id: "history", label: "Show history", disabled: rows.length !== 1, reason: "Show history for one file at a time", onSelect: () => one && h.go(`/history?q=${encodeURIComponent(one.name)}`) },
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
  return [
    { id: "scan", label: "Scan", onSelect: () => lib.paths.forEach((p) => h.scan(p)) },
    act("sort-all", "Sort all", "/items/sort?wait=false"),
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

