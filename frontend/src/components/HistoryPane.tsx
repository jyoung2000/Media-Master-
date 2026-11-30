import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, keys } from "../lib/api";
import { exactTime, formatSize, midTrim, relativeTime } from "../lib/format";
import { errorWords, type HChange, type HChangeDetail, type HOp } from "../lib/api_history_settings";
import { useSaySo } from "./SaySo";
import { ConfirmDialog } from "./ConfirmDialog";

/** The pane of one change (UI_SPEC v4 §8 "Expanding a change"): its files, each with From → To,
 * where it is now, and what refuses it. Paginated by "Show more". */
export default function HistoryPane({ change, onShowFile, onJob, fileView = false }: {
  change: HChange;
  onShowFile: (uid: string) => void;
  onJob: (id: number) => void;
  /** The list is a file's history (`?file=`): each step can be restored to its name and place. */
  fileView?: boolean;
}) {
  const [limit, setLimit] = useState(100);
  const detail = useQuery({
    queryKey: [...keys.change(change.id), limit],
    queryFn: () => api<HChangeDetail>(`/history/${change.id}?limit=${limit}&offset=0`),
  });
  const saySo = useSaySo();
  const [askAll, setAskAll] = useState(false);
  const [askOp, setAskOp] = useState<HOp | null>(null);
  const [askPlace, setAskPlace] = useState<HOp | null>(null);
  const [askOrig, setAskOrig] = useState<HOp | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const restoreKind = change.revert_label === "Restore";

  const run = async (path: string, body?: unknown, after?: () => void) => {
    setBusy(true);
    setError(null);
    try {
      const r = await saySo<{ job?: { id: number } }>(path, body);
      if (r?.job) {
        onJob(r.job.id);
        after?.();
      }
    } catch (e) {
      setError(errorWords(e));
    } finally {
      setBusy(false);
    }
  };

  const d = detail.data;
  const name = change.title;
  const total = d?.ops_total ?? 0;
  // UI_SPEC v4 §8.1: a compressed file whose new file was not finished while its original is whole in quarantine
  const unfinished = change.kind === "compress" && d
    ? d.ops.find((o) => o.uid && o.status !== "done" && o.status !== "superseded" && !o.superseded) : undefined;
  const original = unfinished && d
    ? d.ops.find((x) => x.uid === unfinished.uid && x.status === "done" && (x.op === "swap_out" || x.op === "quarantine"))
    : undefined;
  return (
    <section className="hs-pane" aria-labelledby="hs-pane-title">
      <h2 id="hs-pane-title">{name}</h2>
      <p className="hs-muted">
        <span title={exactTime(change.created_at)}>{relativeTime(change.created_at)}</span>
        {" · "}{triggerWords(change.trigger)}{" · "}{countWords(change.counts)}
      </p>
      {change.superseded && <p className="hs-note">Some files of this change were restored to an earlier place since. Those steps are marked superseded.</p>}
      {change.revertible ? (
        <div className="hs-actions">
          <button type="button" className={restoreKind ? "btn-primary" : "btn"} disabled={busy} onClick={() => setAskAll(true)}>
            {change.revert_label === "Restore" ? "Restore all of this change" : "Revert this change"}
          </button>
        </div>
      ) : (
        <p className="hs-note" role="note">{change.why_not ?? "This change can't be reverted."}</p>
      )}
      {error && <p className="hs-error" role="alert">{error}</p>}
      {detail.isPending && <p className="hs-muted">Loading the files…</p>}
      {detail.isError && <p className="hs-error" role="alert">{errorWords(detail.error)}</p>}
      {d && (
        <>
          <h3>Files ({d.ops_total})</h3>
          {unfinished && original && (
            <section className="hs-needs" aria-label="Not finished">
              <h3>Not finished</h3>
              <p>This file was not finished, and its original is not lost: it is whole in quarantine. Restore this file moves it back to where it was.</p>
              {unfinished.error && <p className="hs-muted">What happened: {unfinished.error}</p>}
              <div className="hs-op-actions">
                <button type="button" className="btn-primary" disabled={busy} onClick={() => setAskOrig(original)}>Restore this file</button>
              </div>
            </section>
          )}
          <ol className="hs-ops">
            {d.ops.map((o) => (
              <li key={o.id} className="hs-op">
                <div className="hs-op-top">
                  <span className="hs-op-name" title={o.src ?? o.dst ?? o.name}>{o.name}</span>
                  <span className="hs-muted">{opWords(o.op)}{o.size != null ? ` · ${formatSize(o.size)}` : ""}</span>
                </div>
                <div className="hs-op-path">
                  {o.src && <span title={o.src}>From {midTrim(o.src, 90)}</span>}
                  {o.dst && o.dst !== o.src && <span title={o.dst}>To {midTrim(o.dst, 90)}</span>}
                </div>
                {o.now_at && (
                  <p className="hs-note">Now at {midTrim(o.now_at, 90)}, changed since {o.at ? relativeTime(o.at) : "this change"}.</p>
                )}
                {o.superseded && <p className="hs-note">Superseded: a later restore moved this file on past this step. Not offered as a way back.</p>}
                <p className="hs-op-result">
                  <span>{resultWords(o.status)}</span>
                  {o.error && <span className="hs-error-line"> {o.error}</span>}
                </p>
                <div className="hs-op-actions">
                  {o.can_revert && !o.superseded && (
                    <button type="button" className="btn" disabled={busy} onClick={() => setAskOp(o)}>
                      {restoreKind || o.action?.startsWith("Restore") ? "Restore this file" : "Put this file back"}
                    </button>
                  )}
                  {fileView && o.can_revert && !o.superseded && (
                    <button type="button" className="btn" disabled={busy} onClick={() => setAskPlace(o)}>Restore this name and place</button>
                  )}
                  {o.uid && (
                    <button type="button" className="btn" onClick={() => onShowFile(o.uid as string)}>
                      Show history of this file
                    </button>
                  )}
                </div>
              </li>
            ))}
          </ol>
          {d.ops_total > d.ops.length && (
            <button type="button" className="btn" onClick={() => setLimit(limit + 100)}>
              Show more files ({d.ops.length} of {d.ops_total})
            </button>
          )}
        </>
      )}
      {askAll && (
        <ConfirmDialog
          title={restoreKind ? "Restore this change?" : "Revert this change?"}
          confirm={restoreKind ? "Restore" : "Revert"} cancel="Cancel" busy={busy}
          onCancel={() => setAskAll(false)}
          onConfirm={() => {
            setAskAll(false);
            void run(`/history/${change.id}/revert?async=true`);
          }}>
          <p>
            {restoreKind
              ? `Restore every file of "${name}" to where it was before, from wherever it is now. This applies to ${total} ${total === 1 ? "file" : "files"}.`
              : `Put back every file of "${name}" to where it was. This applies to ${total} ${total === 1 ? "file" : "files"}.`}
          </p>
        </ConfirmDialog>
      )}
      {askPlace && (
        <ConfirmDialog title="Restore this name and place?" confirm="Restore this name and place" cancel="Cancel" busy={busy}
          onCancel={() => setAskPlace(null)}
          onConfirm={() => {
            const o = askPlace;
            setAskPlace(null);
            void run(`/history/ops/${o.id}/restore?async=true`, { mode: "original" });
          }}>
          <p>{askPlace.name} goes back to the name and place it had then, from wherever it is now. Nothing is overwritten.</p>
        </ConfirmDialog>
      )}
      {askOrig && (
        <ConfirmDialog title="Restore the original?" confirm="Restore this file" cancel="Cancel" busy={busy}
          onCancel={() => setAskOrig(null)}
          onConfirm={() => {
            const o = askOrig;
            setAskOrig(null);
            void run(`/history/ops/${o.id}/revert?async=true`);
          }}>
          <p>Restore the original of {askOrig.name}? It moves back from quarantine to where it was. Nothing is overwritten.</p>
        </ConfirmDialog>
      )}
      {askOp && (
        <ConfirmDialog
          title={restoreKind ? "Restore this file?" : "Put this file back?"}
          confirm={restoreKind ? "Restore this file" : "Put this file back"} cancel="Cancel" busy={busy}
          onCancel={() => setAskOp(null)}
          onConfirm={() => {
            const o = askOp;
            setAskOp(null);
            void run(`/history/ops/${o.id}/revert?async=true`);
          }}>
          <p>{askOp.name} goes back to where it was. Nothing is overwritten.</p>
        </ConfirmDialog>
      )}
    </section>
  );
}

export function triggerWords(t: string): string {
  return ({ you: "You", user: "You", auto: "Automatic", automatic: "Automatic", nightly: "Nightly" } as Record<string, string>)[t]
    ?? (t ? t[0].toUpperCase() + t.slice(1) : "");
}

const OP_WORDS: Record<string, string> = {
  move: "Moved", copy: "Copied", hardlink: "Linked", symlink: "Linked", quarantine: "Removed to quarantine",
  delete: "Deleted", restore: "Restored", putback: "Put back", swap_in: "Compressed", swap_out: "Original set aside",
  rename: "Renamed", optimize: "Optimized", compress: "Compressed",
  mkdir: "Folder made", rmdir: "Folder removed", movedir: "Folder renamed",
};
const opWords = (op: string) => OP_WORDS[op] ?? op;

const RESULT_WORDS: Record<string, string> = {
  done: "Done", undone: "Put back", superseded: "Superseded", failed: "Failed", refused: "Refused",
  running: "Running", queued: "Waiting", undoing: "Putting back", purged: "Original cleared", kept: "Done",
};
const resultWords = (s: string) => RESULT_WORDS[s] ?? s;

const COUNT_WORDS: Record<string, string> = {
  moved: "moved", copied: "copied", linked: "linked", quarantined: "to quarantine", deleted: "deleted",
  restored: "restored", put_back: "put back", compressed: "compressed", folders_made: "folders made",
  folders_removed: "folders removed", folders_renamed: "folders renamed", failed: "failed", refused: "refused",
};

export function countWords(c: Record<string, number>): string {
  const parts = Object.entries(c).filter(([, n]) => n > 0).map(([k, n]) => `${n} ${COUNT_WORDS[k] ?? k}`);
  return parts.length ? parts.join(", ") : "No files";
}

