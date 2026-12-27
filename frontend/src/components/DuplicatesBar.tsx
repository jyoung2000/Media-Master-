import { useState, useEffect, useRef } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, keys, post, type DupList, type PreviewResult, type ExecuteResult, type Job } from "../lib/api";
import { seedJob } from "../lib/api_history_settings";
import { JobProgress } from "./JobProgress";
import { formatSize } from "../lib/format";
import { useSaySo, PreviewDialog } from "./SaySo";

/** Duplicates view header: find duplicates, then delete the approved copies (SPEC §8.4,
 *  §8.5). Destructive actions say what will happen and to how many files (UI_SPEC §5). */
export default function DuplicatesBar({ permanent, filtered = false, openIds }: { permanent?: boolean; filtered?: boolean; openIds?: number[] }) {
  const qc = useQueryClient();
  const live = useQuery({ queryKey: [...keys.duplicates, "live"], queryFn: () => api<DupList>("/duplicates?limit=1") });
  const approved = useQuery({
    queryKey: [...keys.duplicates, "approved"],
    queryFn: () => api<DupList>("/duplicates?status=approved&members=true&continuous=true"),
  });
  const [sameResolution, setSameResolution] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const [jobId, setJobId] = useState<number | null>(null);
  const [jobDone, setJobDone] = useState(false);
  const refresh = () => {
    qc.invalidateQueries({ queryKey: keys.duplicates });
    qc.invalidateQueries({ queryKey: keys.summary });
    qc.invalidateQueries({ queryKey: keys.browse });
    qc.invalidateQueries({ queryKey: ["file"] });
  };
  const scan = useMutation({ mutationFn: () => post<{ groups: number }>("/duplicates/scan"), onSuccess: refresh });
  const saySo = useSaySo();
  const controller = useRef<AbortController | null>(null);
  const [progress, setProgress] = useState("");
  const [report, setReport] = useState<PreviewResult | null>(null);
  useEffect(() => () => controller.current?.abort(), []);
  const compare = async (ids: number[]) => {
    if (!ids.length) throw Error("No open groups to compare.");
    if (ids.length <= 50) return saySo<ExecuteResult & { job?: Job }>("/duplicates/quality-cleanup?async=true",
      { group_ids: ids, include_same_resolution: sameResolution });
    // Background comparisons never apply changes. Review eligible sets again through SaySo.
    const abort = new AbortController();
    controller.current = abort;
    const combined: PreviewResult = { preview: true, ops: [], total_ops: 0, count: 0, refused_count: 0,
      preview_token: "", quality: [], quality_skips: [], quality_review: [], title: "All matching open groups" };
    try {
      for (let i = 0; i < ids.length; i += 50) {
        setProgress(`${i.toLocaleString()} / ${ids.length.toLocaleString()} groups checked`);
        const batch = ids.slice(i, i + 50);
        const part = await api<PreviewResult>("/duplicates/quality-cleanup?preview=true", {
          method: "POST", signal: abort.signal, body: JSON.stringify({ group_ids: batch, include_same_resolution: sameResolution }),
        });
        if (abort.signal.aborted) return null;
        if (!part.preview || !part.quality_summary || Number(part.quality_summary.checked) !== batch.length) throw Error("Incomplete comparison. Try again.");
        if (!combined.quality_summary) combined.quality_summary = { ...part.quality_summary };
        else for (const key of ["checked", "eligible", "skipped", "exact", "tie", "protected", "manual", "review"] as const) {
          combined.quality_summary[key] = Number(combined.quality_summary[key]) + Number(part.quality_summary[key]);
        }
        combined.quality!.push(...part.quality ?? []);
        combined.quality_review!.push(...part.quality_review ?? []);
        combined.quality_skips!.push(...part.quality_skips ?? []);
      }
      setReport(combined);
      return null;
    } catch (e) {
      if (abort.signal.aborted) return null;
      throw e;
    } finally { controller.current = null; setProgress(""); }
  };
  const run = useMutation({
    // The shared preview lists each operation before applying.
    // A real run answers at once with its job (async), so the bar below shows it file by file.
    mutationFn: (action: number[] | "approved") => Array.isArray(action)
      ? compare(action)
      : saySo<ExecuteResult & { job?: Job }>("/duplicates/execute?async=true", {}),
    onSuccess: (res) => {
      setConfirm(false);
      if (res?.job) {
        seedJob(qc, res.job as never);
        setJobDone(false);
        setJobId(res.job.id);
      }
      if (res) refresh();
    },
  });
  const groups = approved.data?.items ?? [];
  const files = groups.reduce((a, g) => a + g.delete_count, 0);
  const bytes = groups.reduce((a, g) => a + (g.members ?? []).filter((m) => m.action === "delete").reduce((b, m) => b + m.size, 0), 0);
  const r = run.data;
  return (
    <div className="dup-bar">
      <p className="muted small">
        {filtered ? "Showing all copies of matching groups, including copies outside this view." : <>{live.data ? `${live.data.total} ${live.data.total === 1 ? "group" : "groups"} to review` : "…"}
        {live.data && live.data.reclaimable > 0 ? ` · up to ${formatSize(live.data.reclaimable)} to free` : ""}
        . </>}Find duplicates checks all libraries.
      </p>
      {permanent === undefined ? <p role="status">Cannot review removals until settings load.</p>
        : permanent ? <p role="alert"><strong>Permanent deletion is on.</strong> Applying duplicate removal skips quarantine and cannot be undone.</p>
        : <p className="small">Removed copies go to quarantine and can be restored from History.</p>}
      <div className="actions">
        <button type="button" className="btn" disabled={scan.isPending || run.isPending} onClick={() => scan.mutate()}>
          {scan.isPending ? "Looking for duplicates…" : "Find duplicates"}
        </button>
        {openIds && (
          <button type="button" className="btn" data-testid="duplicates-quality-cleanup"
            title="Compare all matching open groups. Approved groups are left alone."
            disabled={permanent === undefined || !openIds.length || confirm || run.isPending || scan.isPending || (jobId != null && !jobDone)}
            onClick={() => run.mutate(openIds)}>
            {run.isPending && Array.isArray(run.variables) ? "Checking quality…" : `Review quality cleanup · ${permanent ? "permanent deletion" : "quarantine"} · auto-pick`}
          </button>
        )}
        {!filtered && files > 0 && !confirm && !run.isPending && (jobId == null || jobDone) && (
          <button type="button" className="btn-primary" disabled={permanent === undefined} onClick={() => setConfirm(true)}>
            {`Review ${permanent ? "permanent deletion" : "quarantine"} of ${files} approved ${files === 1 ? "copy" : "copies"}`}
          </button>
        )}
      </div>
      {openIds && (
        <label className="small">
          <input type="checkbox" data-testid="duplicates-quality-same-resolution" checked={sameResolution}
            disabled={run.isPending || scan.isPending || !openIds.length}
            onChange={(event) => setSameResolution(event.target.checked)} />{" "}
          Allow same-resolution removal with matching codecs, surround vs stereo and ≥50% more bitrate. Picks are always on.
        </label>
      )}
      {progress && <div role="status">{progress} <button type="button" className="btn" onClick={() => controller.current?.abort()}>Stop comparison</button></div>}
      {report && <PreviewDialog prev={report} permanent={permanent} busy={run.isPending} error={null} onClose={() => setReport(null)}
        onAgain={() => setReport(null)} onApply={() => {}} reviewBatch={(ids) => run.mutate(ids)} />}
      {!filtered && confirm && permanent !== undefined && (
        <div className="confirm" role="alertdialog" aria-label="Delete approved copies">
          <span>
            {`Review ${files} ${files === 1 ? "file" : "files"} (${formatSize(bytes)}) from ${groups.length} ${groups.length === 1 ? "group" : "groups"}? Each file is checked again first; a group whose files changed is skipped. Subtitles the kept copy lacks move to it. Nothing changes until you apply. `}
            {permanent ? "Applying deletes the copies permanently. This cannot be undone." : "Applying moves the copies to quarantine."}
          </span>
          <button type="button" className="btn-primary" disabled={run.isPending} onClick={() => run.mutate("approved")}>
            {run.isPending ? "Working…" : permanent ? "Confirm permanent deletion" : "Confirm quarantine"}
          </button>
          <button type="button" className="btn" onClick={() => setConfirm(false)}>Cancel</button>
        </div>
      )}
      {jobId != null && (
        <JobProgress id={jobId} onEnded={() => { setJobDone(true); refresh(); }} onDismiss={() => setJobId(null)} />
      )}
      {r && !r.dry_run && !r.job && (
        <div className="note" role="status">
          {`Removed ${r.deleted} ${r.deleted === 1 ? "file" : "files"}${r.freed ? `, ${formatSize(r.freed)} freed` : ""}. History can restore copies that went to quarantine.`}
          {r.stale > 0 && ` ${r.stale} ${r.stale === 1 ? "group was" : "groups were"} skipped because files changed; find duplicates again.`}
          {r.dry_run && r.results.some((x) => x.would_delete.length > 0) && (
            <ul className="small">
              {r.results.flatMap((x) => x.would_delete).slice(0, 50).map((p) => <li key={p}>{p}</li>)}
            </ul>
          )}
          {r.results.filter((x) => x.reason && x.status === "stale").slice(0, 10).map((x) => (
            <p key={x.group_id} className="small">{x.reason}</p>
          ))}
        </div>
      )}
      {(scan.error || run.error) && <p className="error">{((scan.error ?? run.error) as Error).message}</p>}
    </div>
  );
}
