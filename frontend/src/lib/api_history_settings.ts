// Phase 10 part 5 (second half): the calls of the History tab and the Settings cards. The shared
// fetch helper and its types are in ./api; nothing here changes them.
import { useEffect } from "react";
import { useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { ApiError, api, keys, post } from "./api";

// --- jobs ------------------------------------------------------------------------------------

/** The job object (GET /jobs/{id}, and the `job` of every 202 answer). Progress fields are the
 * server's; the activity bar reads the same object (plan §3.1). */
export interface Job {
  id: number;
  kind: string;
  status: string; // queued | counting | running | pausing | paused | stopping | done | stopped | failed
  title: string | null;
  who: string | null;
  phase: string | null;
  current_path: string | null;
  total_known: boolean;
  total_items: number;
  done_items: number;
  total_bytes: number;
  done_bytes: number;
  percent: number | null;
  eta_seconds: number | null;
  reason: string | null;
  /** The job's answer when it ended: the old fields of the route, plus `refused` when some files were refused. */
  result: JobResult | null;
  finished_at: string | null;
}

export interface JobResult {
  preview?: boolean;
  count?: number;
  refused_count?: number;
  refused?: { path: string; reason: string }[];
  [key: string]: unknown;
}

export const TERMINAL = ["done", "stopped", "failed"] as const;
export const jobEnded = (j: Job | null | undefined) => !!j && (TERMINAL as readonly string[]).includes(j.status);

/** The cache key of one job. The shared event handler (lib/events.ts) writes each `job` event here. */
export const jobKey = (id: number) => ["job", id] as const;

/** Keep a job the route just answered with, so the card can show it at once. */
export function seedJob(qc: QueryClient, job: Job) {
  qc.setQueryData(jobKey(job.id), job);
}

/** One job, read from the cache. It is fetched once when it is not there; after that the `job`
 * events update it (no timer here). When it ends, the lists it can change are read again once. */
export function useJob(id: number | null): Job | null {
  const qc = useQueryClient();
  const q = useQuery({
    queryKey: jobKey(id ?? 0),
    queryFn: () => api<Job>(`/jobs/${id}`),
    enabled: id != null,
    staleTime: Infinity,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
  const ended = jobEnded(q.data);
  useEffect(() => {
    if (!ended) return;
    for (const k of [keys.history, keys.quarantine, keys.summary, keys.compress, keys.libraries]) {
      qc.invalidateQueries({ queryKey: k });
    }
  }, [ended, qc]);
  return q.data ?? null;
}

// --- History ---------------------------------------------------------------------------------

/** One change in the list (GET /history). `counts` is keyed by the operation (moved, copied,
 * quarantined, restored, put_back, failed, refused, ...). */
export interface HChange {
  id: number;
  batch: string;
  kind: string;
  trigger: string;
  title: string;
  counts: Record<string, number>;
  status: string; // done | partial | failed | running
  created_at: string | null;
  finished_at: string | null;
  reverted_at: string | null;
  revertible: boolean;
  rollback_until: string | null;
  why_not: string | null;
  permanent: boolean;
  superseded: boolean;
  revert_label: "Revert" | "Restore";
}

export interface HistoryList {
  items: HChange[];
  total: number;
  limit: number;
  offset: number;
  rollback_days: number;
}

/** One file's step in a change (GET /history/{id} ops). */
export interface HOp {
  id: number;
  op: string;
  src: string | null;
  dst: string | null;
  size: number | null;
  status: string;
  error: string | null;
  file_id: number | null;
  at: string | null;
  uid: string | null;
  name: string;
  can_revert: boolean;
  action: string | null;
  now_at?: string;
  superseded?: boolean;
}

export interface HChangeDetail extends HChange {
  ops: HOp[];
  ops_total: number;
  ops_limit: number;
  ops_offset: number;
}

export const historyPath = (p: { kind?: string; file?: string; folder?: string; q?: string; revertible?: boolean; offset?: number; limit?: number }) => {
  const s = new URLSearchParams();
  if (p.kind) s.set("kind", p.kind);
  if (p.file) s.set("file", p.file);
  if (p.folder) s.set("folder", p.folder);
  if (p.q) s.set("q", p.q);
  if (p.revertible) s.set("revertible", "true");
  s.set("limit", String(p.limit ?? 50));
  s.set("offset", String(p.offset ?? 0));
  return `/history?${s}`;
};

// --- Backup export and import (plan §6) ----------------------------------------------------

export interface ImportSection {
  key: string;
  label: string;
  now: unknown;
  backup: unknown;
  note: string | null;
  ticked: boolean;
}

export interface ImportQuestion {
  backup_path: string;
  category: "movie" | "tv" | "anime" | "mixed" | "other";
  options: { id: number; path: string }[];
  leave_out: string;
  question: string;
}

export interface ImportItem {
  seq: number;
  path: string;
  outcome: string;
  words: string;
  media_file_id: number | null;
  move_to: string | null;
  uid: string | null;
  candidates: { id: number; path: string }[] | null;
}

/** The plan's result (the plan job's `result`). `pages` holds the first page of each outcome. */
export interface ImportPlan {
  preview_token: string;
  job: number;
  upload_job: number;
  file: string;
  created_at: string | null;
  files: number;
  rules_in_backup: number;
  counts: Record<string, number> & { items: number; rules: number; left_out: number; waiting: number };
  sections: ImportSection[];
  questions: ImportQuestion[];
  scan: { root_id: number; path: string }[];
  pages: Record<string, ImportItem[]>;
  steps: unknown[];
}

export interface ImportChoices {
  rules: string[];
  folder_map: Record<string, number | null>;
  choices: Record<string, number | null>;
}

export const EXPIRED_WORDS = "This preview has expired. Upload the backup again.";
export const CHANGED_WORDS = "Something changed since the preview. Preview again.";

/** The backup file is sent as the raw body (the app has no multipart parser). `api()` sets a JSON
 * type, so this call is its own fetch. */
export async function uploadBackup(file: File): Promise<{ job: Job }> {
  const res = await fetch("/api/v1/backup/import", {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/octet-stream" },
    body: file,
  });
  if (!res.ok) {
    let message = res.statusText;
    let body: Record<string, unknown> = {};
    try {
      body = (await res.json()) ?? {};
      if (typeof body.detail === "string") message = body.detail;
    } catch {
      /* not JSON */
    }
    throw new ApiError(res.status, message, body);
  }
  return (await res.json()) as { job: Job };
}

/** Items of a job by outcome (GET /jobs/{id}/items): the pages past the first one of a plan. */
export interface JobItemRow {
  id: number;
  seq: number;
  media_file_id: number | null;
  path: string;
  size: number | null;
  state: string;
  reason: string | null;
  outcome: string | null;
}

export const jobItems = (jobId: number, outcome: string, offset: number, limit = 50) =>
  api<{ items: JobItemRow[]; total: number }>(
    `/jobs/${jobId}/items?outcome=${encodeURIComponent(outcome)}&offset=${offset}&limit=${limit}`,
  );

/** The answer of a preview or a 202: either the plan's preview or {job}. */
export const replanImport = (planJobId: number, c: ImportChoices) =>
  post<{ job: Job }>(`/backup/import/${planJobId}/plan`, c);

export const applyImport = (planJobId: number, token: string, c: ImportChoices) =>
  post<{ job: Job }>("/backup/import/apply", { plan_job_id: planJobId, preview_token: token, ...c });

export const exportBackup = () => post<{ job: Job }>("/backup/export");

export const backupDownloadPath = (jobId: number) => `/api/v1/backup/export/${jobId}/download`;

// --- Settings: history, quarantine, compress purge -----------------------------------------

export interface QuarantineSummary {
  files: number;
  bytes: number;
  folders: string[];
  rollback_days: number;
  days: number;
  on: boolean;
  compress?: { files: number; bytes: number };
}

export const quarantineSummaryKey = ["quarantine", "summary"] as const;

/** The words for a failed call: the server's message, with the first reason of a refusal list. */
export function errorWords(e: unknown): string {
  if (e instanceof ApiError) {
    const refused = e.body.refused;
    if (Array.isArray(refused) && refused.length) {
      const first = refused[0] as { reason?: string };
      if (first?.reason) return first.reason;
    }
    return e.message;
  }
  return e instanceof Error ? e.message : String(e);
}
