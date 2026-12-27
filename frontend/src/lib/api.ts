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
  key: "new" | "movie" | "tv" | "anime" | "mixed" | "other";
  label: string;
  path: string;
  total: number;
  sorted: number;
  /** A routing-rule folder (SPEC §6.3), listed after the main folders. */
  extra?: boolean;
}

export interface Summary {
  total: number;
  locked: number;
  compress: number;
  pictures: number;
  sorted: number;
  waiting: number;
  ready: number;
  needs_you: number;
  problems: number;
  skipped: number;
  duplicates: number;
  suspicious: number;
  left: number;
  folders: FolderCount[];
}

export interface PublicSettings {
  bulk_confirm?: boolean;
  dry_run: boolean;
  hardlink_fallback: "copy" | "fail";
  anime_layout: "seasons" | "entries";
  duplicate_permanent?: boolean;
  quarantine_enabled?: boolean;
  duplicate_trash?: boolean;
  duplicate_trash_days?: number;
  /** Phase 7: write NFO files beside sorted media (off by default). */
  nfo_write?: boolean;
  /** Phase 8: how many recent changes History can revert (1 – 50). */
  history_keep?: number;
  /** Phase 9: Compress (plan §4.3). */
  compress_codec?: "hevc" | "av1";
  compress_preset?: CompressPreset;
  compress_min_saving?: number;
  compress_window?: { always: boolean; start: string; end: string };
  compress_verify_hashes?: boolean;
  compress_keep_originals_days?: number;
  compress_images?: boolean;
  compress_image_min_saving?: number;
}

export type CompressPreset = "transparent" | "balanced" | "smaller";

/** Phase 8: one operation an action would run (the preview dialog). */
export interface PreviewOp {
  op: "move" | "copy" | "hardlink" | "symlink" | "quarantine" | "delete" | "restore" | "putback" | string;
  src: string;
  dst: string;
  size: number | null;
  will: "ok" | "refused";
  reason: string | null;
}

export interface QualityFile {
  id: number; audio_codecs: string[]; audio_count: number; sub_count: number; signed: boolean;
  fps: number | null; video_bitrate: number | null; audio_bitrate: number | null; audio_primary?: string;
  path: string; height: number; width: number; video_codec: string; channels: number; bitrate: number; reason?: string;
}
export interface QualityChoice {
  why: string; pick_token?: string; include_same_resolution?: boolean;
  group_id: number; keeper: string; height: number; kept: QualityFile; copies: QualityFile[];
}
export interface PreviewResult {
  files?: number;
  quality?: QualityChoice[];
  quality_summary?: Record<"checked" | "eligible" | "skipped" | "exact" | "tie" | "protected" | "manual" | "review", number>;
  quality_skips?: { group_id: number; category: string; reason: string }[];
  quality_review?: (QualityChoice & { reason: string })[];
  preview: true;
  ops: PreviewOp[];
  total_ops: number;
  count: number;
  refused_count: number;
  preview_token: string;
  title?: string | null;
  /** Files a restore refuses, with their op ids; a file that cannot be told apart lists its candidates (plan §5.8). */
  refused?: Refusal[];
}

export interface Refusal { path: string; reason: string; op_id: number; candidates?: string[] }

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

export type ChangeKind = "sort" | "sort_auto" | "duplicates" | "undo" | "revert" | "restore" | "cleanup" | "compress";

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
  /** Phase 9: originals of compressed files, counted apart. */
  compress?: { files: number; bytes: number };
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

export interface SetupStatus {
  needs_setup: boolean;
  /** True while the sign-in is still the default admin / admin (Settings > Sign-in). */
  default_credentials: boolean;
}

export interface Me {
  username: string;
  via: string;
}

export const keys = {
  imdbDataset: ["imdb-dataset"] as const,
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
  suspicious: ["suspicious"] as const,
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
  compress: ["compress"] as const,
  compressCaps: ["compress", "capabilities"] as const,
  compressStatus: ["compress", "status"] as const,
  compressList: ["compress", "candidates"] as const,
  compressQueue: ["compress", "queue"] as const,
  activity: ["activity"] as const,
  sizes: ["sizes"] as const,
  files: ["files"] as const,
  folderFiles: ["folder"] as const,
  selection: ["selection"] as const,
  pane: ["pane"] as const,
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

export type UiStatus = "sorted" | "ready" | "waiting" | "needs_you" | "duplicate" | "problem" | "left_alone";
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

export interface FolderEntry {
  name: string;
  path: string;
  count: number;
  sorted: number;
  thumb_id?: number | null;
  size?: number; changed?: number; locked?: boolean; locked_by?: string | null;
}

export interface FolderView {
  path: string;
  folders: FolderEntry[];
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
  /** The file's uid: History's `file` filter takes it (every change of the file, oldest first). */
  uid?: string;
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
    container?: string | null;
    width?: number | null;
    height?: number | null;
    audio_codecs?: (string | null)[];
    channels?: number | null;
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
  /** Source links, built on the server (plan §8.8). */
  links?: { label: string; url: string; kind: "episode" | "series" | "movie" }[];
}

export interface FolderRow {
  locked_by?: string;
  key: string;
  id: number;
  path: string;
  new_titles?: boolean;
  organize_in_place?: boolean;
  deletions_allowed?: boolean;
  scan_rule_id?: number | null;
}

export interface Libraries {
  /** The folders per category (plan §7): lists. The earlier one-path-per-category fields are under `folders`. */
  movie: FolderRow[];
  tv: FolderRow[];
  anime: FolderRow[];
  mixed?: FolderRow[];
  other?: FolderRow[];
  new: FolderRow[];
  folders: { movie: string; tv: string; anime: string; mixed?: string; other?: string; new: string };
  new_rule_id: number | null;
  warnings: string[];
  libraries: {
    id: number;
    category: "movie" | "tv" | "anime" | "mixed" | "other";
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
  setup_url: string;
}

export interface KeyRow {
  id: string;
  label: string;
  help: string;
  setup_url: string;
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
  kind?: "video" | "audio" | "image";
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
  selectable?: boolean;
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
  stamp?: string;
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

// --- Phase 9: Compress (docs/plans/phase9-plan.md §5) ---

export type CompressKind = "video" | "image";

export interface Capabilities {
  state: "ready" | "probing" | "unknown";
  probed_at: string | null;
  ffmpeg: { found: boolean; version: string | null };
  hevc: { available: boolean; encoder: string | null; hardware?: boolean; cpu_mode?: boolean; label?: string | null };
  av1: { available: boolean; encoder: string | null; label?: string | null };
  vmaf: boolean;
  images: { png: boolean; jpeg: boolean };
  words: string;
}

/** The measured picture check (plan §5.7): a job's new file, or a Test's samples, compared
 * with the original frame by frame. Scores are rounded down by the server. */
export interface CompressQuality {
  /** Averages over every frame; `*_min` is the worst single frame. */
  ssim: number | null;
  ssim_min: number | null;
  psnr: number | null;
  psnr_min: number | null;
  /** Only with libvmaf; reported, never used to decide. */
  vmaf: number | null;
  vmaf_min: number | null;
  frames: number;
  /** The gate's verdict against `needed`. */
  passed: boolean;
  needed: { ssim: number; ssim_min: number; psnr: number; psnr_min: number };
}

export interface CompressTest {
  status: "queued" | "running" | "done" | "failed";
  preset: CompressPreset;
  codec: string;
  fps: number | null;
  est_out_bytes: number | null;
  est_saving_pct: number | null;
  eta_seconds: number | null;
  vmaf: number | null;
  /** What the job's check would measure, over all samples; null until the Test is done. */
  quality?: CompressQuality | null;
  samples?: number;
  sample_seconds?: number | null;
  error: string | null;
  tested_at?: string | null;
}

export interface CompressJob {
  id: number;
  kind: CompressKind;
  candidate_id: number;
  path: string;
  name: string;
  out_path: string;
  status: "queued" | "running" | "verifying" | "swapping" | "done" | "failed" | "skipped" | "not_worth_it" | "cancelled" | "restored";
  encoder?: string | null;
  preset?: CompressPreset | null;
  src_codec?: string | null;
  src_bytes: number;
  out_bytes: number | null;
  saved_bytes: number | null;
  saved_pct: number | null;
  progress: number | null;
  fps: number | null;
  eta_seconds: number | null;
  error: string | null;
  change_id: number | null;
  op_id: number | null;
  original: "quarantined" | "purged" | "restored" | null;
  /** Null until the comparison ran (images; jobs that failed or were skipped before it). A job
   * the check refused keeps its scores and says why in `error`. */
  quality?: CompressQuality | null;
}

export type CandidateState =
  "ready" | "queued" | "running" | "done" | "skipped" | "unsupported" | "not_worth_it" | "failed" | "restored";

export interface CompressCandidate {
  id: number;
  kind: CompressKind;
  path: string;
  name: string;
  out_name: string;
  container_changes: boolean;
  size: number;
  codec: string | null;
  resolution: string | null;
  duration: number | null;
  bitrate: number | null;
  state: CandidateState;
  reason_code: string | null;
  reason: string | null;
  est_saving_bytes: number | null;
  est_saving_pct: number | null;
  test: CompressTest | null;
  job: CompressJob | null;
}

export interface CandidatePage {
  total: number;
  totals: { files: number; bytes: number; est_saving_bytes: number | null };
  items: CompressCandidate[];
}

export interface CompressQueue {
  state: "idle" | "running" | "pausing" | "paused" | "waiting";
  paused_reason: "user" | "disk_full" | "window" | "restart" | "preview" | null;
  words: string | null;
  queued: number;
  current: CompressJob | null;
  run_done: number;
  run_failed: number;
}

export interface CompressTotals {
  done: number;
  saved_bytes: number;
  /** Originals a purge would clear now. */
  reclaimable_files: number;
  reclaimable_bytes: number;
  /** Originals in quarantine a purge does not clear now (a file that was not finished, or a
   * compressed file gone or changed). With reclaimable, what is in quarantine. */
  held_files: number;
  held_bytes: number;
  reclaimed_files: number;
  reclaimed_bytes: number;
}

export interface CompressStatus {
  scan: {
    scanning: boolean;
    kind: string | null;
    finished_at: string | null;
    seen: number;
    video: { ready: number; skipped: number; unsupported: number };
    image: { ready: number; skipped: number; unsupported: number };
  };
  queues: Record<CompressKind, CompressQueue>;
  totals: Record<CompressKind, CompressTotals>;
  keep_originals_days: number;
  next_purge_at: string | null;
}

/** POST /compress/jobs answers this in preview mode (the confirm reads it for its numbers). */
export interface CompressPreview extends PreviewResult {
  bytes: number;
  est_saving_bytes?: number | null;
  container_changes?: number;
  keep_originals_days?: number;
}

// --- Phase 10 part 5: the activity model (plan §3.1, §3.6) and live sizes (plan §4) -------------

export type JobStatus = "queued" | "counting" | "running" | "pausing" | "paused" | "stopping" | "done" | "stopped" | "failed";

/** One job as the activity runner shows it (activity/runner.py `_job_dict`). */
export interface Job {
  id: number;
  /** The job object's revision: counts up for each change of this job (activity.ts isStale). */
  rev?: number;
  kind: string;
  status: JobStatus;
  title: string | null;
  who: string | null;
  phase: string | null;
  current_path: string | null;
  total_known: boolean;
  total_items: number;
  done_items: number;
  total_bytes: number;
  done_bytes: number;
  pos_bytes: number;
  seen_items: number;
  files_left: number | null;
  bytes_left: number | null;
  percent: number | null;
  rate_bps: number | null;
  eta_seconds: number | null;
  can_pause: boolean;
  can_stop: boolean;
  pause_words: string | null;
  stop_words: string | null;
  stop_asks: boolean;
  reason: string | null;
  queue_pos: number | null;
  change_batch: string | null;
  result: Record<string, unknown> | null;
  created_at: string | null;
  started_at: string | null;
  finished_at: string | null;
}

export interface SizeRow {
  scope: "folder" | "library" | "quarantine" | "all";
  key: string;
  files: number;
  bytes: number;
  other_files: number;
  other_bytes: number;
  checked_at: string | null;
}

export interface Activity {
  epoch: string;
  seq: number;
  current: Job | null;
  queued: Job[];
  running: Job[];
  finished_recent: Job[];
  sizes: { rows: SizeRow[] };
}

export interface SizesView {
  rows: SizeRow[];
}

// --- The Suspicious files tab (heuristics only; see backend/mediamaster/suspicious.py) ---

export interface SuspiciousRow {
  id: number;
  path: string;
  name: string;
  folder: string;
  size: number;
  rule: string;
  severity: "high" | "medium" | "low";
  why: string;
  first_seen_at: string | null;
  file_created_at: string | null;
  file_changed_at: string | null;
  found_at: string | null;
}

export interface SuspiciousList {
  items: SuspiciousRow[];
  total: number;
  limit: number;
  offset: number;
  counts: { high: number; medium: number; low: number; total: number };
}
