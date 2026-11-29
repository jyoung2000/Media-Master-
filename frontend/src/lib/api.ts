export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
    /** The whole JSON body (Phase 8: a 409 can carry `refused` or `blocked_by`). */
    public body: Record<string, unknown> = {},
  ) {
    super(message);
  }
}

export async function api<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  if (init.body !== undefined) headers.set("Content-Type", "application/json");
  const res = await fetch(`/api/v1${path}`, { ...init, headers, credentials: "same-origin" });
  if (!res.ok) {
    let message = res.statusText;
    let parsed: Record<string, unknown> = {};
    try {
      const body = await res.json();
      parsed = body ?? {};
      if (typeof body.detail === "string") message = body.detail;
      else if (Array.isArray(body.detail)) message = body.detail.map((d: { msg: string }) => d.msg).join("; ");
    } catch {
      /* not JSON */
    }
    throw new ApiError(res.status, message, parsed);
  }
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

export interface FolderCount {
  key: "new" | "movie" | "tv" | "anime";
  label: string;
  path: string;
  total: number;
  sorted: number;
  /** A routing-rule folder (SPEC §6.3), listed after the main folders. */
  extra?: boolean;
}

export interface Summary {
  total: number;
  sorted: number;
  waiting: number;
  ready: number;
  needs_you: number;
  problems: number;
  skipped: number;
  duplicates: number;
  left: number;
  folders: FolderCount[];
}

export interface PublicSettings {
  dry_run: boolean;
  hardlink_fallback: "copy" | "fail";
  anime_layout: "seasons" | "entries";
  duplicate_trash?: boolean;
  duplicate_trash_days?: number;
  /** Phase 7: write NFO files beside sorted media (off by default). */
  nfo_write?: boolean;
  /** Phase 8: how many recent changes History can revert (1 – 50). */
  history_keep?: number;
}

/** Phase 8: one operation an action would run (the preview dialog). */
export interface PreviewOp {
  op: "move" | "copy" | "hardlink" | "symlink" | "quarantine" | "delete" | "restore" | "putback" | string;
  src: string;
  dst: string;
  size: number | null;
  will: "ok" | "refused";
  reason: string | null;
}

export interface PreviewResult {
  preview: true;
  ops: PreviewOp[];
  total_ops: number;
  count: number;
  refused_count: number;
  preview_token: string;
  title?: string | null;
}

export interface Refusal { path: string; reason: string; op_id: number }

/** The result of a revert / restore / undo that ran. */
export interface RevertResult {
  preview: false;
  status: "done" | "partial" | "failed";
  change_id: number | null;
  put_back: number;
  restored: number;
  redone: number;
  refused: Refusal[];
}

export type ChangeKind = "sort" | "sort_auto" | "duplicates" | "undo" | "revert" | "restore" | "cleanup";

export interface Change {
  id: number;
  batch: string;
  kind: ChangeKind;
  trigger: "user" | "watcher" | "maintenance";
  title: string;
  counts: Record<string, number>;
  status: "running" | "done" | "partial" | "failed";
  created_at: string | null;
  finished_at: string | null;
  reverted_at: string | null;
  reverted_by: number | null;
  backfilled: boolean;
  revertible: boolean;
  why_not: string | null;
  permanent: boolean;
  revert_label: "Revert" | "Restore";
}

export interface ChangeOp {
  id: number;
  op: string;
  src: string;
  dst: string;
  size: number | null;
  status: string;
  error: string | null;
  file_id: number | null;
  at: string | null;
  name: string;
  can_revert: boolean;
  action: string | null;
}

export interface ChangeDetail extends Change {
  ops: ChangeOp[];
  ops_total: number;
  ops_limit: number;
  ops_offset: number;
}

export interface HistoryPage extends Page<Change> { keep: number }

export interface QuarantineSummary {
  files: number;
  bytes: number;
  folders: string[];
  keep: number;
  days: number;
  on: boolean;
}

/** Phase 7: GET /speech (spoken-language detection, SPEC §7). */
export interface SpeechStatus {
  enabled: boolean;
  state: "off" | "idle" | "waiting" | "downloading" | "working" | "failed";
  message: string;
  packages_installed: boolean;
  engine: string;
  model: { name: string; ready: boolean; download_bytes: number; kept_bytes: number; size_text: string };
  min_confidence: number;
  pending: number;
  detected: number;
  unsure: number;
  failed: number;
  processed_since_start: number;
}

export interface NfoRun {
  written: number;
  would_write: number;
  left_alone: number;
  paths: string[];
  notes: string[];
  dry_run: boolean;
}

export interface DetectedTrack {
  track: number;
  status: "detected" | "unsure" | "failed";
  language: string | null;
  confidence: number;
}

export interface Me {
  username: string;
  via: string;
}

export const keys = {
  setup: ["setup"] as const,
  me: ["me"] as const,
  summary: ["summary"] as const,
  settings: ["settings"] as const,
  sources: ["sources"] as const,
  libraries: ["libraries"] as const,
  templates: ["templates"] as const,
  browse: ["browse"] as const,
  file: (id: number) => ["file", id] as const,
  rules: ["match-rules"] as const,
  journal: ["journal"] as const,
  duplicates: ["duplicates"] as const,
  dupGroup: (id: number) => ["duplicates", "group", id] as const,
  about: ["about"] as const,
  budget: ["sources", "budget"] as const,
  datasets: ["sources", "local", "datasets"] as const,
  routing: ["routing-rules"] as const,
  servers: ["media-servers"] as const,
  webhook: ["webhook"] as const,
  speech: ["speech"] as const,
  nfo: ["nfo"] as const,
  history: ["history"] as const,
  change: (id: number) => ["history", "change", id] as const,
  quarantine: ["quarantine"] as const,
};

// --- Phase 6: routing rules (SPEC §6.3), media servers and webhook (SPEC §4.7) ---

export interface RoutingRule {
  id?: string;
  name: string;
  enabled: boolean;
  category: "movie" | "tv" | "anime";
  path: string;
  anime: boolean | null;
  kids: boolean;
  uhd: boolean;
  audio_in: string[];
  audio_not_in: string[];
  collection: boolean;
}
export interface RoutingView {
  rules: RoutingRule[];
  categories: { id: string; label: string }[];
  kids_ratings: string[];
}
export interface LastResult { ok: boolean; message: string; at: number }
export interface MediaServer {
  kind: "plex" | "jellyfin" | "emby";
  name: string;
  enabled: boolean;
  url: string;
  path_from: string;
  path_to: string;
  token: "entered" | null;
  last: LastResult | null;
}
export interface WebhookView {
  enabled: boolean;
  url: "entered" | null;
  events: string[];
  all_events: string[];
  last: LastResult | null;
}

/** One row of GET /sources/budget (SPEC §5.7 "Visibility"); `status` is the plain-words line. */
export interface BudgetRow {
  id: string;
  name: string;
  status: string;
}

/** GET /sources/local/datasets (Phase 4 offline anime lists). */
export interface DatasetStatus {
  ready: boolean;
  entries: number;
  mappings: number;
  message?: string;
  [k: string]: unknown;
}

// --- Phase 3: browse, files, folders, naming (SPEC §10, UI_SPEC §2 – §4) ---

export type UiStatus = "sorted" | "ready" | "waiting" | "needs_you" | "duplicate" | "problem";
export type View = "all" | "left" | "needs_you" | "sorted" | "duplicates" | "problems";

export interface Page<T> {
  items: T[];
  total: number;
  limit: number;
  offset: number;
}

export interface FileRow {
  id: number;
  name: string;
  sub: string;
  status: UiStatus;
  size: number;
  duration: number | null;
  title: string | null;
  episode: string | null;
  path: string;
}

export interface GroupRow {
  key: string;
  title: string;
  count: number;
  sorted: number;
  first_id: number;
}

export interface FolderView {
  path: string;
  folders: { name: string; path: string; count: number; sorted: number }[];
  files: Page<FileRow>;
}

export interface Candidate {
  source: string;
  ext_id: string;
  title: string;
  year: number | null;
  kind: string;
  score?: number;
}

export interface FileDetail {
  id: number;
  path: string;
  category: string | null;
  size: number;
  status: UiStatus;
  ui: FileRow;
  facts: {
    quality: string | null;
    duration: number | null;
    size: number;
    audio: string[];
    subtitles: string[];
    /** SPEC §7: tracks without a language tag (flagged, never guessed). */
    audio_untagged?: number;
    sub_untagged?: number;
    /** Phase 7: languages heard in untagged audio tracks (stored as detected, never as tags). */
    audio_detected?: DetectedTrack[];
    readable: boolean | null;
  };
  playable: boolean;
  match: {
    title: string;
    year: number | null;
    kind: string;
    season: number | null;
    episodes: number[];
    episode_title: string | null;
    episode: string | null;
    source: string;
    score: number;
    method: string;
    note: string | null;
  } | null;
  plan: { action: string; dst: string; dst_short: string; status: string; reason: string | null } | null;
  where_now: string;
  note: string | null;
  can_undo: boolean;
  group: {
    id: number;
    title: string | null;
    year: number | null;
    status: string;
    files: number;
    sorted: number;
    candidates: Candidate[];
    review_id: number | null;
    reason: string | null;
  } | null;
  duplicate_of: number | null;
  duplicate_group_id?: number | null;
}

export interface Libraries {
  movie: string;
  tv: string;
  anime: string;
  new: string;
  new_rule_id: number | null;
  warnings: string[];
  libraries: {
    id: number;
    category: "movie" | "tv" | "anime";
    path: string;
    organize_in_place: boolean;
    deletions_allowed: boolean;
    scan_rule_id: number | null;
  }[];
}

export interface BrowseResult {
  path: string | null;
  parent: string | null;
  folders: { name: string; path: string }[];
  truncated?: boolean;
}

export interface Naming {
  preset: string;
  movie: string | null;
  tv: string | null;
  colon: string;
  presets: { id: string; name: string; movie: string; tv: string }[];
  tokens: string[];
}

export interface JournalEntry {
  id: number;
  batch: string;
  file_id: number | null;
  op: string;
  src: string;
  dst: string;
  status: string;
  error: string | null;
  at: string | null;
  undone_at: string | null;
}

export interface MatchRuleRow {
  id: number;
  pattern: string;
  name: string;
  category: string;
  action: "match" | "leave";
  pinned: boolean;
  identity: { id: number; title: string; year: number | null; source: string } | null;
}

export interface About {
  name: string;
  version: string;
  credits: { id: string; name: string; text: string; url: string }[];
  ffmpeg: boolean;
  ffprobe: boolean;
}

export const post = <T,>(path: string, body?: unknown) =>
  api<T>(path, { method: "POST", body: body === undefined ? undefined : JSON.stringify(body) });

// --- Phase 2: sources (SPEC §5.1, §10) ---

export type SourceCategory = "movie" | "tv" | "anime";

export interface SourceRow {
  id: string;
  name: string;
  position: number;
  enabled: boolean;
  role: "primary" | "backup" | "off";
  needs_key: boolean;
  key_entered: boolean;
  built: boolean;
  note: string;
}

export interface KeyRow {
  id: string;
  label: string;
  help: string;
  secret: boolean;
  entered: boolean;
  from_environment: boolean;
  extra: Record<string, string | number>;
}

export interface SourcesView {
  categories: Record<SourceCategory, SourceRow[]>;
  keys: KeyRow[];
  credits: { id: string; name: string; text: string; url: string }[];
}

export interface TestResult {
  ok: boolean;
  result: string;
  message: string;
}

// --- Phase 5: duplicates (SPEC §8, §10) ---

export interface DupSpecs {
  resolution: string | null;
  source: string | null;
  hdr: string | null;
  video_codec: string | null;
  audio_codec: string | null;
  lossless_audio: boolean;
  channels: number | null;
  audio_langs: string[];
  sub_langs: string[];
  duration: number | null;
  bitrate: number | null;
  size: number;
  proper: boolean;
  exact?: boolean;
  linked?: string[];
}

export interface DupMember {
  media_file_id: number;
  path: string;
  size: number;
  rank: number;
  action: "keep" | "delete";
  keeper: boolean;
  specs: DupSpecs;
  reasons: { facts: string[]; why: string };
  is_link: boolean;
  result: string | null;
}

export interface DupGroup {
  id: number;
  kind: "exact" | "identity";
  category: string | null;
  label: string;
  status: "open" | "approved" | "executed" | "dismissed" | "stale";
  keeper_id: number | null;
  keeper_by: "rank" | "user";
  reclaimable: number;
  resolution_differs: boolean;
  reason: string | null;
  files: number;
  delete_count: number;
  members?: DupMember[];
  dry_run?: boolean;
}

export interface DupList {
  items: DupGroup[];
  total: number;
  reclaimable: number;
  dry_run: boolean;
}

export interface ExecuteResult {
  dry_run: boolean;
  groups: number;
  executed: number;
  stale: number;
  deleted: number;
  would_delete: number;
  freed: number;
  results: { group_id: number; status: string; would_delete: string[]; deleted: string[]; reason: string | null; notes: string[] }[];
}

export interface AuditRow {
  id: number;
  at: string;
  path: string;
  size: number;
  group_id: number | null;
  keeper_path: string;
  mode: "deleted" | "trashed";
  kind: "video" | "sidecar" | "link";
  freed: number;
}
