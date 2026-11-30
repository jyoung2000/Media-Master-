import type { QueryClient } from "@tanstack/react-query";
import { keys, type Activity, type Job, type SizeRow } from "./api";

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
