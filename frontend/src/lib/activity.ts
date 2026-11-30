import type { QueryClient } from "@tanstack/react-query";
import { api, keys, type Activity, type Job, type SizeRow } from "./api";

/** The states the server calls unfinished (activity/runner.py UNFINISHED / ACTIVE / TERMINAL). */
export const ACTIVE_STATES = ["counting", "running", "pausing", "stopping"];
export const TERMINAL_STATES = ["done", "stopped", "failed"];

/** Put one job (from a `job` event or a control's answer) into the snapshot the bar reads. Queued
 * jobs keep their queue order; terminal ones move to the recently finished list. The snapshot is
 * only changed here, so nothing else needs a refetch for progress (plan §3.7). */
export function applyJob(snap: Activity | undefined, job: Job): Activity | undefined {
  if (!snap) return snap;
  const others = (xs: Job[]) => xs.filter((j) => j.id !== job.id);
  let queued = others(snap.queued);
  let running = others(snap.running);
  let finished = others(snap.finished_recent);
  if (TERMINAL_STATES.includes(job.status)) {
    finished = [job, ...finished].slice(0, 20);
  } else if (job.status === "queued") {
    queued = [...queued, job].sort((a, b) => (a.queue_pos ?? 0) - (b.queue_pos ?? 0));
  } else {
    running = [...running, job].sort((a, b) => a.id - b.id);
  }
  const current =
    running.find((j) => ACTIVE_STATES.includes(j.status)) ?? running.find((j) => j.status === "paused") ?? null;
  return { ...snap, queued, running, finished_recent: finished, current };
}

/** A `sizes` event: the changed rows replace their (scope, key) rows in the cached list. */
export function mergeSizes(rows: SizeRow[] | undefined, changed: SizeRow[]): SizeRow[] {
  const out = new Map((rows ?? []).map((r) => [`${r.scope}:${r.key}`, r]));
  for (const r of changed) out.set(`${r.scope}:${r.key}`, r);
  return [...out.values()];
}

export function putJob(qc: QueryClient, job: Job) {
  qc.setQueryData<Activity | undefined>(keys.activity, (snap) => applyJob(snap, job));
}

/** The highest `rev` seen per job id in the current event epoch. The server adds `rev` to every job object
 * (events, GET /activity, GET /jobs) and counts it up for each change of that job, so an older object that
 * arrives later (out of order, or in a snapshot read before an event) has a lower rev and is ignored.
 * A job without `rev` (an older server) is never stale: it behaves as before. */
const seenRev: { epoch: string | null; revs: Map<number, number> } = { epoch: null, revs: new Map() };

/** True when this job object is older than one already applied (ignore it); otherwise it records its rev. */
export function isStale(job: { id: number; rev?: unknown }, epoch: string | null): boolean {
  if (typeof job.rev !== "number") return false;
  if (seenRev.epoch !== epoch) {
    seenRev.epoch = epoch;
    seenRev.revs = new Map();
  }
  const prev = seenRev.revs.get(job.id);
  if (prev !== undefined && job.rev <= prev) return true;
  seenRev.revs.set(job.id, job.rev);
  return false;
}

/** A snapshot read (GET /activity): a job in it whose rev is below the one the page already holds is replaced
 * by that newer object, so a read that started before an event cannot put the bar back. */
export function keepNewerJobs(prev: Activity | undefined, next: Activity): Activity {
  if (!prev) return next;
  const held = new Map<number, Job>();
  for (const j of [...prev.running, ...prev.queued, ...prev.finished_recent, ...(prev.current ? [prev.current] : [])]) held.set(j.id, j);
  const newer = (j: Job): Job => {
    const h = held.get(j.id);
    return h && typeof h.rev === "number" && typeof j.rev === "number" && h.rev > j.rev ? h : j;
  };
  return {
    ...next,
    running: next.running.map(newer),
    queued: next.queued.map(newer),
    finished_recent: next.finished_recent.map(newer),
    current: next.current ? newer(next.current) : next.current,
  };
}

/** Reads the activity snapshot into the cache without going back on a job the page already has newer. */
export async function readActivity(qc: QueryClient): Promise<Activity> {
  const next = await api<Activity>("/activity");
  return keepNewerJobs(qc.getQueryData<Activity>(keys.activity), next);
}
