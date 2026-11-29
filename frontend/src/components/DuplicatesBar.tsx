import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, keys, post, type DupList, type ExecuteResult } from "../lib/api";
import { formatSize } from "../lib/format";
import { useSaySo } from "./SaySo";

/** Duplicates view header: find duplicates, then delete the approved copies (SPEC §8.4,
 *  §8.5). Destructive actions say what will happen and to how many files (UI_SPEC §5). */
export default function DuplicatesBar({ dryRun }: { dryRun: boolean }) {
  const qc = useQueryClient();
  const live = useQuery({ queryKey: [...keys.duplicates, "live"], queryFn: () => api<DupList>("/duplicates?limit=1") });
  const approved = useQuery({
    queryKey: [...keys.duplicates, "approved"],
    queryFn: () => api<DupList>("/duplicates?status=approved&members=true&limit=200"),
  });
  const [confirm, setConfirm] = useState(false);
  const refresh = () => {
    qc.invalidateQueries({ queryKey: keys.duplicates });
    qc.invalidateQueries({ queryKey: keys.summary });
    qc.invalidateQueries({ queryKey: keys.browse });
    qc.invalidateQueries({ queryKey: ["file"] });
  };
  const scan = useMutation({ mutationFn: () => post<{ groups: number }>("/duplicates/scan"), onSuccess: refresh });
  const saySo = useSaySo();
  const run = useMutation({
    // Preview mode on: the preview dialog lists each copy going to quarantine (Phase 8).
    mutationFn: () => saySo<ExecuteResult>("/duplicates/execute", {}),
    onSuccess: () => { setConfirm(false); refresh(); },
  });
  const groups = approved.data?.items ?? [];
  const files = groups.reduce((a, g) => a + g.delete_count, 0);
  const bytes = groups.reduce((a, g) => a + (g.members ?? []).filter((m) => m.action === "delete").reduce((b, m) => b + m.size, 0), 0);
  const r = run.data;
  return (
    <div className="dup-bar">
      <p className="muted small">
        {live.data ? `${live.data.total} ${live.data.total === 1 ? "group" : "groups"} to review` : "…"}
        {live.data && live.data.reclaimable > 0 ? ` · up to ${formatSize(live.data.reclaimable)} to free` : ""}
        . Pick a file and choose Compare the copies.
      </p>
      <div className="actions">
        <button type="button" className="btn" disabled={scan.isPending} onClick={() => scan.mutate()}>
          {scan.isPending ? "Looking for duplicates…" : "Find duplicates"}
        </button>
        {files > 0 && !confirm && (
          <button type="button" className="btn-primary" onClick={() => setConfirm(true)}>
            {dryRun ? `Preview removing ${files} approved ${files === 1 ? "copy" : "copies"}` : `Remove ${files} approved ${files === 1 ? "copy" : "copies"}`}
          </button>
        )}
      </div>
      {confirm && (
        <div className="confirm" role="alertdialog" aria-label="Delete approved copies">
          <span>
            {dryRun
              ? `Preview mode is on: mediaMaster checks the ${files} approved ${files === 1 ? "copy" : "copies"} (${formatSize(bytes)}) and lists exactly what would happen. Nothing changes until you apply it.`
              : `Remove ${files} ${files === 1 ? "file" : "files"} (${formatSize(bytes)}) from ${groups.length} ${groups.length === 1 ? "group" : "groups"}? Each file is checked again first; a group whose files changed is skipped. Subtitles the kept copy lacks move to it. Removed copies go to quarantine, so History can restore them (unless quarantine is off in Settings).`}
          </span>
          <button type="button" className={dryRun ? "btn-primary" : "btn-danger"} disabled={run.isPending} onClick={() => run.mutate()}>
            {run.isPending ? "Working…" : dryRun ? "Check and list" : `Remove ${files} ${files === 1 ? "file" : "files"}`}
          </button>
          <button type="button" className="btn" onClick={() => setConfirm(false)}>Cancel</button>
        </div>
      )}
      {r && !r.dry_run && (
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
