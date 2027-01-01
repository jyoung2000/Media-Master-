import type { CompressQuality, CompressTest, UiStatus } from "../../lib/api";
import { parseTest } from "../compress/facts";

/** What the Files screen shows, read from its URL (UI_SPEC v4 §1). Everything here is in the URL, so
 * a reload or a shared link shows the same thing. */
export interface FilesQuery {
  view: string; // all | left | needs_you | sorted | duplicates | problems | compress | quarantine
  folder: string | null;
  library: string | null; // one or more library folder ids, comma separated
  q: string;
  order: string; // name | size | changed | status | saving
  dir: "asc" | "desc";
  status: string;
  kind: string; // video | image (the compress views; a filter elsewhere)
  locked: string; // true | false
  compress: string; // can_shrink | queued | compressed | skipped
  why: string; // quarantine reasons
}

export const STATUS_VIEWS: Record<string, string> = {
  all: "All files",
  left: "Left to sort",
  needs_you: "Needs you",
  sorted: "Sorted",
  duplicates: "Duplicates",
  suspicious: "Suspicious",
  problems: "Problems",
  compress: "To make smaller",
  quarantine: "Quarantine",
};

export function readQuery(sp: URLSearchParams): FilesQuery {
  const view = sp.get("view") || (sp.get("folder") || sp.get("library") ? "all" : "left"); // Phase 10 part 6: the default view is Left to sort (the old screen; UI_SPEC v4 names no default)
  return {
    view,
    folder: sp.get("folder") || null,
    library: sp.get("library") || null,
    q: sp.get("q") || "",
    order: sp.get("order") || "name",
    dir: sp.get("dir") === "desc" ? "desc" : "asc",
    status: sp.get("status") || "",
    kind: sp.get("kind") || (view === "compress" ? "video" : ""),
    locked: sp.get("locked") || "",
    compress: sp.get("compress") || "",
    why: sp.get("why") || "",
  };
}

/** The filters the server takes (`_filters` in organize_routes.py). */
export function filtersOf(f: FilesQuery): Record<string, string> {
  const out: Record<string, string> = {};
  if (f.status) out.status = f.status;
  if (f.kind) out.kind = f.kind;
  if (f.library) out.library = f.library;
  if (f.locked) out.locked = f.locked;
  if (f.compress) out.compress = f.compress;
  return out;
}

/** The list query (GET /browse/files, or GET /browse/folder when a folder is open). */
export function listSearch(f: FilesQuery, offset: number, limit: number): string {
  const p = new URLSearchParams();
  if (f.folder) {
    p.set("path", f.folder);
    // Every view filters the open folder, the compress views too.
    p.set("view", f.view === "quarantine" ? "all" : f.view);
  } else {
    p.set("view", f.view === "quarantine" ? "all" : f.view);
  }
  if (f.q) p.set("q", f.q);
  p.set("order", f.order);
  p.set("dir", f.dir);
  for (const [k, v] of Object.entries(filtersOf(f))) p.set(k, v);
  p.set("limit", String(limit));
  p.set("offset", String(offset));
  return p.toString();
}

/** A row of the list, whatever it is (a file, a folder, a picture to optimize, a quarantined file). */
export interface Row {
  mediaKind?: "movie" | "series" | null;
  key: string;
  kind: "file" | "folder" | "image" | "quarantine" | "group";
  id: number | null; // media file id (files); null for folders and pictures
  candidateId: number | null; // compress candidate (pictures and compress rows)
  opId: number | null; // journal op (quarantine rows)
  path: string;
  name: string;
  sub: string;
  status: UiStatus | null;
  size: number | null;
  duration?: number | null;
  changed: number | null; // seconds since the epoch
  locked: boolean;
  lockedBy: string | null;
  compress: CompressFacts | null;
  folderThumbId?: number | null;
  folderCount?: number;
  folderSorted?: number;
  /** A series group row (kind "group", UI_SPEC v4 §2.4): its key for GET /browse/groups and the
   * selection (`groups`). A file row inside an open group carries the key of its group. */
  groupKey?: string;
  /** A group row: its file count and how many of them are sorted (the title row's words). */
  files?: number;
  sortedFiles?: number;
  recorded?: boolean;
  why?: string;
  kept?: string;
  protectedUntil?: string | null;
}

export interface CompressFacts {
  state: "can_shrink" | "queued" | "compressed" | "skipped";
  skipped_reason: string | null;
  /** The new name when the container changes (UI_SPEC v4 §10): Movie.avi becomes Movie.mkv. */
  becomes?: string | null;
  resolution: string | null;
  codec: string | null;
  bitrate: number | null;
  saving_bytes: number | null;
  /** The candidate's test (components/compress/facts.ts parses the listing's JSON text). */
  test: CompressTest | null;
  job: { id: number; status: string; quality?: CompressQuality | null } | null;
}

/** A server row from /browse/files or /browse/folder (organize/views.py row_out, image rows). */
export interface ServerRow {
  media_kind?: "movie" | "series" | null;
  id: number | null;
  candidate_id?: number;
  kind?: string;
  name: string;
  sub: string;
  status: UiStatus;
  size: number | null;
  duration?: number | null;
  changed?: number | null;
  path: string;
  locked?: boolean;
  locked_by?: string | null;
  compress?: CompressFacts | null;
}

export function fromServer(r: ServerRow): Row {
  const image = r.kind === "image";
  return {
    key: image ? `c:${r.candidate_id}` : `f:${r.id}`,
    kind: image ? "image" : "file",
    mediaKind: r.media_kind,
    id: image ? null : r.id,
    candidateId: image ? (r.candidate_id ?? null) : null,
    opId: null,
    path: r.path,
    name: r.name,
    sub: r.sub,
    status: r.status,
    size: r.size,
    duration: r.duration,
    changed: r.changed ?? null,
    locked: !!r.locked,
    lockedBy: r.locked_by ?? null,
    compress: r.compress ? { ...r.compress, test: parseTest(r.compress.test) } : null,
  };
}

export interface FolderEntry {
  name: string; path: string; count: number; sorted: number; thumb_id?: number | null;
  size?: number; changed?: number; locked?: boolean; locked_by?: string | null;
}

/** Use the most specific configured library, even when two paths share a prefix. */
export function rootOf(folder: string, roots: Iterable<string>) {
  return [...roots].sort((a, b) => b.length - a.length)
    .find(r => folder === r || folder.startsWith(r.replace(/\/$/, "") + "/"));
}

export function folderRow(f: FolderEntry): Row {
  return {
    key: `d:${f.path}`,
    kind: "folder",
    id: null,
    candidateId: null,
    opId: null,
    path: f.path,
    name: f.name,
    sub: f.sorted && f.sorted < f.count ? `${f.sorted.toLocaleString()} of ${f.count.toLocaleString()} sorted` : "",
    status: null,
    size: f.size ?? null,
    changed: f.changed ?? null,
    locked: !!f.locked,
    lockedBy: f.locked_by ?? null,
    compress: null,
    folderThumbId: f.thumb_id ?? null,
    folderCount: f.count,
    folderSorted: f.sorted,
  };
}

/** One series group of GET /browse/groups (organize/views.py list_groups). `file` is set for a group of
 * one file, which is shown as its file row. */
export interface GroupItem {
  key: string;
  title: string;
  count: number;
  sorted: number;
  file: ServerRow | null;
}

export function groupRow(g: GroupItem): Row {
  return {
    key: `G:${g.key}`,
    kind: "group",
    id: null,
    candidateId: null,
    opId: null,
    path: g.title,
    name: g.title,
    sub: "",
    status: null,
    size: null,
    changed: null,
    locked: false,
    lockedBy: null,
    compress: null,
    groupKey: g.key,
    files: g.count,
    sortedFiles: g.sorted,
  };
}

/** The media ids in a set of keys (the keys of recorded files). */
export const mediaIdOf = (key: string): number | null => {
  const m = /^f:(\d+)$/.exec(key);
  return m ? Number(m[1]) : null;
};
