import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { ConfirmDialog } from "./ConfirmDialog";
import { EpisodeProgressDialog } from "./EpisodeProgress";
import { ApiError, keys, post, type Job } from "../lib/api";
import { putJob, readActivity } from "../lib/activity";
import { formatEta, formatSize, midTrim } from "../lib/format";

const RESULT_WORD: Record<string, string> = { done: "Done", stopped: "Stopped", failed: "Failed" };

/** Counting: the total is not known, or nothing is done or moving yet (no percentage: UI_SPEC §2.2). */
function isCounting(j: Job): boolean {
  return j.status === "counting" || (j.status === "running" && j.percent == null);
}

/** The words for a job's numbers (UI_SPEC v4 §2.2). Only what the server gives is said. */
export function progressWords(j: Job): string {
  if (j.kind === "sonarr_episodes") return j.done_items + " of " + j.total_items + " episodes checked";
  if (!j.total_known) return `Counting… ${j.seen_items.toLocaleString()} files seen`;
  if (isCounting(j)) return "Counting…";
  const parts = [`${j.done_items.toLocaleString()} of ${j.total_items.toLocaleString()} files`];
  if (j.total_bytes > 0) parts.push(`${formatSize(j.done_bytes)} of ${formatSize(j.total_bytes)}`);
  if (j.files_left != null && j.files_left > 0 && j.bytes_left != null) {
    parts.push(`${j.files_left.toLocaleString()} files and ${formatSize(j.bytes_left)} left`);
  }
  if (j.eta_seconds != null) parts.push(`about ${formatEta(j.eta_seconds)} left`);
  return parts.join(" · ");
}

/** The state of the job in one sentence, for the live region and the heading. */
function stateWords(j: Job): string {
  switch (j.status) {
    case "paused": return j.reason ?? "Paused. Resume continues the job.";
    case "pausing": return "Pausing after this file…";
    case "stopping": return j.kind === "sonarr_episodes" ? "Stopping the episode search…" : "Stopping after this file…";
    case "queued": return "Waiting in the queue.";
    default: return isCounting(j) ? "Counting." : "Running.";
  }
}

/** UI_SPEC v4 §2.2: under the sub-header on every tab. It starts no work: only Pause, Resume, Stop
 * and the Jobs list. F8 moves focus here. Live: the snapshot is read once, then the `job` events
 * write into it (lib/events.ts). */
export function ActivityBar() {
  const qc = useQueryClient();
  const snap = useQuery({ queryKey: keys.activity, queryFn: () => readActivity(qc), staleTime: Infinity });
  const [jobsOpen, setJobsOpen] = useState(false);
  const [episodeJob, setEpisodeJob] = useState<Job>();
  const details = (j: Job) => { setJobsOpen(false); setEpisodeJob(j); };
  const [ask, setAsk] = useState<{ id: number; question: string } | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const barRef = useRef<HTMLElement>(null);
  const data = snap.data;
  const job = data?.current ?? null;
  const waiting = data?.queued.length ?? 0;

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "F8" || e.altKey || e.ctrlKey || e.metaKey) return;
      e.preventDefault();
      barRef.current?.focus();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  useEffect(() => {
    if (!jobsOpen || ask) return;
    const outside = (event: Event) => {
      if (!barRef.current?.contains(event.target as Node)) setJobsOpen(false);
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      setJobsOpen(false);
      barRef.current?.querySelector<HTMLButtonElement>('[aria-controls="jobs-list"]')?.focus();
    };
    document.addEventListener("keydown", escape);
    document.addEventListener("pointerdown", outside);
    document.addEventListener("focusin", outside);
    return () => {
      document.removeEventListener("keydown", escape);
      document.removeEventListener("pointerdown", outside);
      document.removeEventListener("focusin", outside);
    };
  }, [jobsOpen, ask]);

  const control = useMutation({
    mutationFn: ({ id, action, confirm }: { id: number; action: "pause" | "resume" | "stop"; confirm?: boolean }) =>
      post<{ job: Job }>(`/jobs/${id}/${action}`, action === "stop" ? { confirm: !!confirm } : undefined),
    onSuccess: (r) => { setErr(null); putJob(qc, r.job); },
    onError: (e: Error, v) => {
      if (v.action === "stop" && e instanceof ApiError && e.body.detail === "needs_confirm") {
        setAsk({ id: v.id, question: String(e.body.question ?? "Stop this job?") });
        return;
      }
      setErr(e.message);
    },
  });

  // Live region: a state change is said at once; progress at most every 10 seconds (UI_SPEC v4 §2.2).
  const [announce, setAnnounce] = useState("");
  const last = useRef({ key: "", at: 0 });
  useEffect(() => {
    const key = job ? `${job.id}:${job.status}` : "idle";
    const now = Date.now();
    if (!job) {
      if (last.current.key !== key) setAnnounce(waiting ? `Nothing is running. ${waiting} waiting.` : "Nothing is running.");
      last.current = { key, at: now };
      return;
    }
    const title = job.title ?? "A job";
    if (last.current.key !== key) {
      setAnnounce(`${title}: ${stateWords(job)}`);
      last.current = { key, at: now };
    } else if (now - last.current.at >= 10_000) {
      setAnnounce(`${title}: ${progressWords(job)}`);
      last.current = { key, at: now };
    }
  }, [job, waiting]);

  const canPause = !!job && job.can_pause && (job.status === "running" || job.status === "counting");
  const canResume = !!job && job.status === "paused";
  const settling = !!job && (job.status === "pausing" || job.status === "stopping");

  return (
    <section className="activity" aria-label="Activity" ref={barRef} tabIndex={-1}>
      <div className="activity-line">
        {!job ? (
          <p className="activity-quiet muted">
            Nothing is running{waiting ? ` · ${waiting} waiting` : ""}
          </p>
        ) : (
          <div className="activity-main">
            <div className="activity-head">
              <strong className="activity-title">{job.title ?? "A job"}</strong>
              {job.current_path && (
                <span className="activity-file" title={job.current_path}>{midTrim(job.current_path, 60)}</span>
              )}
            </div>
            <div
              className={job.total_known ? "bar" : "bar indeterminate"}
              role="progressbar"
              aria-label={`Progress: ${job.title ?? "job"}`}
              aria-valuemin={0}
              aria-valuemax={100}
              aria-valuenow={job.total_known && job.percent != null ? Math.round(job.percent) : undefined}
              aria-valuetext={progressWords(job)}
            >
              <span className="bar-fill" style={job.total_known ? { width: `${job.percent ?? 0}%` } : undefined} />
            </div>
            <p className="activity-words">
              {job.status === "paused" ? stateWords(job) : progressWords(job)}
              {job.status === "running" && job.can_pause === false && job.pause_words ? ` ${job.pause_words}` : ""}
              {settling ? ` ${stateWords(job)}` : ""}
            </p>
          </div>
        )}
        <div className="activity-controls">
          {canPause && (
            <button type="button" className="btn" disabled={control.isPending}
              onClick={() => control.mutate({ id: job!.id, action: "pause" })}>Pause</button>
          )}
          {canResume && (
            <button type="button" className="btn btn-primary" disabled={control.isPending}
              onClick={() => control.mutate({ id: job!.id, action: "resume" })}>Resume</button>
          )}
          {job?.can_stop && (
            <button type="button" className="btn" disabled={control.isPending || job.status === "stopping"}
              onClick={() => control.mutate({ id: job.id, action: "stop" })}>Stop</button>
          )}
          <button type="button" className="btn" aria-expanded={jobsOpen} aria-controls="jobs-list"
            onClick={() => setJobsOpen((v) => !v)}>
            Jobs{waiting ? ` (${waiting} waiting)` : ""}
          </button>
        </div>
      </div>
      {err && <p className="error activity-err" role="alert">{err}</p>}
      <div className="sr-only" aria-live="polite">{announce}</div>
      {jobsOpen && data && (
        <div id="jobs-list" className="jobs-list" role="region" aria-label="Jobs">
          <JobGroup title="Waiting" jobs={data.queued} control={control} details={details} />
          <JobGroup title="Running" jobs={data.running.filter(j => j.id !== job?.id || j.kind === "sonarr_episodes")}
            control={control} details={details} />
          <div className="jobs-group">
            <h3>Recently finished</h3>
            {data.finished_recent.length === 0 && <p className="muted">Nothing finished yet.</p>}
            <ul>
              {data.finished_recent.map((j) => (
                <li key={j.id} className="jobs-row">
                  <span>{j.title ?? "A job"}</span>
                  <span className="muted">
                    {RESULT_WORD[j.status] ?? j.status}{j.reason ? `. ${j.reason}` : ""}
                    {j.kind === "sonarr_episodes" && j.result &&
                      ` · ${j.result.accepted ?? 0} of ${j.total_items} accepted`}
                  </span>
                  {j.kind === "sonarr_episodes"
                    ? <button className="btn" onClick={() => details(j)}>More details</button>
                    : <Link to="/history">See in History</Link>}
                </li>
              ))}
            </ul>
          </div>
          <p className="jobs-foot muted">Press F8 to move to this bar. Tab then reaches its buttons.</p>
        </div>
      )}
      {episodeJob && <EpisodeProgressDialog job={episodeJob} close={() => setEpisodeJob(undefined)} />}
      {ask && (
        <ConfirmDialog
          title="Stop this job?"
          confirm="Stop"
          cancel="Keep going"
          danger
          error={null}
          onConfirm={() => { control.mutate({ id: ask.id, action: "stop", confirm: true }); setAsk(null); }}
          onCancel={() => setAsk(null)}
        >
          <p>{ask.question}</p>
        </ConfirmDialog>
      )}
    </section>
  );
}

function JobGroup({ title, jobs, control, details }: {
  title: string;
  jobs: Job[];
  details: (job: Job) => void;
  control: { mutate: (v: { id: number; action: "pause" | "resume" | "stop"; confirm?: boolean }) => void; isPending: boolean };
}) {
  if (jobs.length === 0) return null;
  return (
    <div className="jobs-group">
      <h3>{title}</h3>
      <ul>
        {jobs.map((j) => (
          <li key={j.id} className="jobs-row">
            <span>{j.title ?? "A job"}</span>
            <span className="muted">{stateWords(j)}</span>
            <span className="jobs-actions">
              {j.kind === "sonarr_episodes" && <button className="btn" onClick={() => details(j)}>More details</button>}
              {j.can_pause && j.status !== "paused" && (
                <button type="button" className="btn" onClick={() => control.mutate({ id: j.id, action: "pause" })}>Pause</button>
              )}
              {j.status === "paused" && (
                <button type="button" className="btn" onClick={() => control.mutate({ id: j.id, action: "resume" })}>Resume</button>
              )}
              {j.can_stop && (
                <button type="button" className="btn" onClick={() => control.mutate({ id: j.id, action: "stop" })}>
                  Stop
                </button>
              )}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}
