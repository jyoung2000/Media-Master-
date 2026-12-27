import { useEffect, useRef } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { keys, type Job } from "../lib/api";
import { useJob } from "../lib/api_history_settings";
import { formatSize } from "../lib/format";
import { progressWords } from "./ActivityBar";

/** A job's own progress bar, shown where it was started: removals and
 *  compressing or optimizing. It follows the same job the activity bar shows, live from the
 *  `job` events, and says how it ended. */
export function JobProgress({ id, onEnded, onDismiss }: { id: number; onEnded?: (job: Job) => void; onDismiss?: () => void }) {
  const qc = useQueryClient();
  const job = useJob(id) as Job | null;
  const reported = useRef(false);
  const ended = !!job && ["done", "stopped", "failed"].includes(job.status);

  useEffect(() => {
    if (!ended || !job || reported.current) return;
    reported.current = true;
    for (const k of [keys.browse, keys.summary, keys.duplicates, keys.sizes, keys.history, keys.quarantine]) qc.invalidateQueries({ queryKey: k });
    onEnded?.(job);
  }, [ended, job, onEnded, qc]);

  if (!job) {
    return (
      <div className="job-progress" role="status">
        <div className="bar indeterminate" aria-hidden="true"><span className="bar-fill" /></div>
        <p className="small muted">Starting…</p>
      </div>
    );
  }
  const pct = ended && job.status === "done" ? 100 : job.total_known && job.percent != null ? job.percent : null;
  const r = (job.result ?? {}) as Record<string, unknown>;
  const moved = job.kind === "delete" ? Number(r.moved ?? 0) + Number(r.deleted ?? 0)
    : typeof r.deleted === "number" ? r.deleted : typeof r.moved === "number" ? r.moved : null;
  const freed = typeof r.freed === "number" ? r.freed : null;
  const refused = Array.isArray(r.refused) ? r.refused.length : 0;
  const stale = typeof r.stale === "number" ? r.stale : 0;
  const compress = job.kind === "compress_video" || job.kind === "optimize_images" || job.kind === "compress_test";
  const noun = job.kind === "optimize_images" ? "pictures" : "videos";
  const endWords = compress && job.status === "done"
    ? `Done: ${job.done_items.toLocaleString()} of ${job.total_items.toLocaleString()} ${noun} handled. ` +
      (job.kind === "compress_test" ? "The results are in each file's row." :
        "Each file's row shows how much it saved; originals wait in Quarantine, so you can restore them.")
    : job.status === "paused" ? `Paused: ${job.reason ?? "waiting"}`
    : job.kind === "sort" && job.status === "done"
    ? `Sorted ${r.applied ?? job.done_items} · ${r.skipped ?? 0} skipped · ${r.failed ?? 0} failed. ` +
      (Array.isArray(r.errors) && r.errors.length ? r.errors[0] : Number(r.skipped) ? "Files, plans or permissions changed." : "")
    : job.status === "done"
    ? [`Done${moved != null ? `: ${moved.toLocaleString()} ${moved === 1 ? "file" : "files"} removed` : ""}`,
       freed ? `${formatSize(freed)} freed` : null,
       refused ? `${refused} left in place` : null,
       stale ? `${stale} ${stale === 1 ? "group" : "groups"} skipped because files changed` : null]
      .filter(Boolean).join(" · ") + (job.kind === "delete" && r.moved
        ? ". Restore from History for 7 days." : job.kind === "delete" && r.deleted
        ? ". Permanently deleted files cannot be restored." : ". Only files sent to Quarantine can be restored.")
    : job.status === "stopped" ? `Stopped. ${job.done_items.toLocaleString()} of ${job.total_items.toLocaleString()} files were handled.`
    : job.status === "failed" ? `It did not finish: ${job.reason ?? "an error stopped it"}.`
    : job.status === "queued" ? "Waiting for another job on these folders to finish…"
    : progressWords(job);

  return (
    <div className={`job-progress${ended ? ` job-${job.status}` : ""}`}>
      <div className="job-progress-head">
        <strong>{job.title ?? "Working"}</strong>
        {ended && onDismiss && <button type="button" className="link-btn small" onClick={onDismiss}>Dismiss</button>}
      </div>
      <div
        className={pct == null ? "bar indeterminate" : "bar"}
        role="progressbar"
        aria-label={`Progress: ${job.title ?? "removing files"}`}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={pct == null ? undefined : Math.round(pct)}
        aria-valuetext={endWords}
      >
        <span className="bar-fill" style={pct == null ? undefined : { width: `${pct}%` }} />
      </div>
      <p className="small" role={ended ? "status" : undefined}>
        {pct != null && !ended ? `${Math.round(pct)}% · ` : ""}{endWords}
      </p>
      {!ended && job.current_path && <p className="small muted job-progress-file" title={job.current_path}>{job.current_path.split("/").pop()}</p>}
    </div>
  );
}
