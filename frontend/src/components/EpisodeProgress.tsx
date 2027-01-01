import { useEffect, useRef } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, keys, post, type Job } from "../lib/api";
import "../styles_arr.css";

export function EpisodeProgressDialog({ job, close }: { job: Job; close: () => void }) {
  const box = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const el = box.current!;
    el.showModal();
    return () => el.close();
  }, []);
  return (
    <dialog ref={box} className="arr-dialog" aria-labelledby="episode-title"
      onCancel={e => { e.preventDefault(); close(); }}>
      <div className="arr-header">
        <h2 id="episode-title">{job.title || "Episode requests"}</h2>
        <button type="button" className="btn" onClick={close}>Close</button>
      </div>
      <BatchProgress id={job.id} close={close} />
    </dialog>
  );
}

const outcomes = {
  pending: "Waiting", running: "Searching", stopped: "Stopped", accepted: "Accepted",
  unmatched: "No match", skipped: "Skipped", failed: "Failed", uncertain: "Check queue",
};
interface BatchStatus {
  id: number;
  status: "queued" | "counting" | "running" | "stopping" | "stopped" | "failed" | "done";
  reason: string | null;
  items: { key: string; code: string; state: keyof typeof outcomes; message: string | null }[];
}

const finished = (job?: BatchStatus) => !!job && ["done", "failed", "stopped"].includes(job.status);

export function BatchProgress({ id, close }: { id: number; close: () => void }) {
  const qc = useQueryClient();
  const query = useQuery({
    queryKey: ["arr", "episodes", id], retry: false, gcTime: 0,
    queryFn: ({ signal }) => api<BatchStatus>("/arr/episodes/" + id, { signal }),
  });
  const stop = useMutation({
    mutationFn: () => post("/jobs/" + id + "/stop", { confirm: true }),
    onSettled: () => { void query.refetch(); },
  });
  const job = query.data;
  const done = finished(job);
  useEffect(() => {
    // Cover a fast completion or disconnected event stream. Live updates
    // also refresh these queries after the user closes this dialog.
    for (const queryKey of [keys.activity, keys.history, ["arr", "recent"]]) void qc.invalidateQueries({ queryKey });
    for (const queryKey of [["arr", "library"], ["arr", "review", "sonarr"]]) {
      void qc.invalidateQueries({ queryKey, refetchType: "none" });
    }
  }, [done, qc]);
  const stopping = stop.isPending || stop.isSuccess || job?.status === "stopping";
  const entries = job?.items ?? [];
  const total = entries.length;
  const processed = entries.filter(item => item.state !== "pending" && item.state !== "running").length;
  const accepted = entries.filter(item => item.state === "accepted").length;
  return <div className="episode-batch">
    <strong role="status">{done ? "Sonarr accepted " + accepted + " of " + total + "."
      : stopping ? "Stopping…" : job ? processed + " of " + total + " checked" : "Starting episode search…"}</strong>
    {job && !done && <progress value={processed} max={total} aria-label="Episodes checked" />}
    <p className="muted">{done ? "Check Sonarr’s queue for download progress."
      : "You can close this dialog and follow the request in Activity → Jobs."}</p>
    {job?.reason && <p role="alert" className="error">{job.reason}</p>}
    {query.error && <div className="arr-tools">
      <p role="alert" className="error">Couldn’t refresh progress. The job may still be running.</p>
      <button className="btn" disabled={query.isFetching} onClick={() => query.refetch()}>Try again</button>
    </div>}
    {!!total && <div className="episode-list episode-outcomes">
      {entries.map(item => <div key={item.key}>
        <span className="arr-code">{item.code}</span>
        <strong data-state={item.state}>{outcomes[item.state]}</strong>
        {item.message && <span className="muted">{item.message}</span>}
      </div>)}
    </div>}
    {!done && stop.error && <p role="alert" className="error">{stop.error.message}</p>}
    {done ? <button className="btn-primary" onClick={close}>Done</button>
      : <>
        <div className="arr-tools">
          <button className="btn" disabled={stopping} onClick={() => stop.mutate()}>Stop</button>
          {!query.error && <button className="arr-link" disabled={query.isFetching}
            onClick={() => query.refetch()}>Refresh progress</button>}
        </div>
        <span className="muted">Accepted downloads stay in Sonarr.</span>
      </>}
  </div>;
}
