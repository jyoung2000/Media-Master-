import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, keys } from "../lib/api";
import { exactTime, formatSize, midTrim, relativeTime } from "../lib/format";
import { errorWords, type HChange, type HChangeDetail, type HOp } from "../lib/api_history_settings";
import type { CompressJob } from "../lib/api";
import { doneWords } from "./compress/facts";
import { useSaySo } from "./SaySo";
import { ConfirmDialog } from "./ConfirmDialog";
import { changeWords, compressWord, opName, PICTURE } from "./compress/historyCompress";

/** The pane of one change (UI_SPEC v4 §8 "Expanding a change"): its files, each with From → To,
 * where it is now, and what refuses it. Paginated in bounded pages. */
export default function HistoryPane({ change, onShowFile, onJob, fileView = false }: {
  change: HChange;
  onShowFile: (uid: string) => void;
  onJob: (id: number) => void;
  /** The list is a file's history (`?file=`): each step can be restored to its name and place. */
  fileView?: boolean;
}) {
  const [offset, setOffset] = useState(0);
  const detail = useQuery({
    queryKey: [...keys.change(change.id), offset],
    queryFn: () => api<HChangeDetail>(`/history/${change.id}?limit=100&offset=${offset}`),
  });
  const saySo = useSaySo();
  const [askAll, setAskAll] = useState(false);
  const [askOp, setAskOp] = useState<HOp | null>(null);
  const [askPlace, setAskPlace] = useState<HOp | null>(null);
  const [askOrig, setAskOrig] = useState<HOp | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const restoreKind = change.revert_label === "Restore";
  // A compress job's temporary file is named by its final name in the pane (check 9.12).
  const pathOf = (p: string) => (change.kind === "compress" ? opName(p) : p);
  // A compressed video's picture check, from its job (UI_SPEC v4 §8.1; the same line as the Files pane).
  const jobs = useQuery({
    queryKey: ["compress", "jobs", "all"],
    queryFn: () => api<{ items: CompressJob[] }>("/compress/jobs?limit=500"),
    enabled: change.kind === "compress",
  });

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
  const unfinished = change.revertible && change.kind === "compress" && d
    ? d.ops.find((o) => (o.uid || opName(o.name)) && o.status !== "done" && o.status !== "superseded" && !o.superseded) : undefined;
  const original = unfinished && d
    ? d.ops.find((x) => (unfinished.uid ? x.uid === unfinished.uid : opName(x.name) === opName(unfinished.name))
      && x.status === "done" && (x.op === "swap_out" || x.op === "quarantine"))
    : undefined;
  return (
    <section className="hs-pane" aria-labelledby="hs-pane-title">
      <h2 id="hs-pane-title">{name}</h2>
      <p className="hs-muted">
        <span title={exactTime(change.created_at)}>{relativeTime(change.created_at)}</span>
        {" · "}{triggerWords(change.trigger)}{" · "}{changeWords(change)}
      </p>
      {change.rollback_until && <p className="hs-note">Rollback available until <time dateTime={change.rollback_until}>{exactTime(change.rollback_until)}</time></p>}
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
          <h3>Steps ({d.ops_total})</h3>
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
            {shownOps(d.ops, change.kind).map((o) => (
              <li key={o.id} className="hs-op" data-op={o.op} data-held={unfinished && original && o.id === unfinished.id ? "true" : undefined}>
                <div className="hs-op-top">
                  <span className="hs-op-name" title={o.src ?? o.dst ?? o.name}>{o.op === "setting" ? settingName(o.src) : change.kind === "compress" ? opName(o.name) : o.name}</span>
                  <span className="hs-muted">{unfinished && original && o.id === unfinished.id ? "Not finished" : change.kind === "compress" ? compressWord(o.name) : opWords(o.op)}{o.size != null ? ` · ${formatSize(o.size)}` : ""}</span>
                </div>
                <div className="hs-op-path">
                  {o.op === "setting"
                    ? <span>{settingValue(o.src)} → {settingValue(o.dst)}</span>
                    : <>
                      {o.src && <span title={pathOf(o.src)}>From {midTrim(pathOf(o.src), 90)}</span>}
                      {o.dst && o.dst !== o.src && <span title={pathOf(o.dst)}>To {midTrim(pathOf(o.dst), 90)}</span>}
                    </>}
                </div>
                {o.now_at && (
                  <p className="hs-note">Now at {midTrim(o.now_at, 90)}, changed since {o.at ? relativeTime(o.at) : "this change"}.</p>
                )}
                {o.superseded && <p className="hs-note">Superseded: a later restore moved this file on past this step. Not offered as a way back.</p>}
                {change.kind === "compress" && o.status === "done" && (o.op === "swap_in" || o.op === "compress") && (() => {
                  const job = jobs.data?.items.find((j) => j.op_id === o.id) ?? jobs.data?.items.find((j) => j.out_path === o.dst);
                  const line = doneWords(job?.quality);
                  return line ? <p className="hs-quality">{line}</p> : null;
                })()}
                <p className="hs-op-result">
                  <span>{unfinished && original && o.id === unfinished.id ? "Original in quarantine" : resultWords(o.status)}</span>
                  {o.error && <span className="hs-error-line"> {o.error}</span>}
                </p>
                <div className="hs-op-actions">
                  {unfinished && original && o.id === unfinished.id && (
                    <button type="button" className="btn-primary" disabled={busy} onClick={() => setAskOrig(original)}>Restore this file</button>
                  )}
                  {o.can_revert && !o.superseded && (
                    <button type="button" className="btn" disabled={busy} onClick={() => setAskOp(o)}>
                      {o.action ?? (restoreKind ? "Restore this file" : "Put this file back")}
                    </button>
                  )}
                  {fileView && !isValue(o.op) && o.can_revert && !o.superseded && (
                    <button type="button" className="btn" disabled={busy} onClick={() => setAskPlace(o)}>Restore this name and place</button>
                  )}
                  {o.uid && o.uid !== "untracked" && (
                    <button type="button" className="btn" onClick={() => onShowFile(o.uid as string)}>
                      Show history of this file
                    </button>
                  )}
                </div>
              </li>
            ))}
          </ol>
          {d.ops_total > 100 && (
            <nav className="hs-actions" aria-label="Operation pages">
              <button type="button" className="btn" disabled={!offset} onClick={() => setOffset(offset - 100)}>Previous</button>
              <span className="hs-muted">{offset + 1}–{offset + d.ops.length} of {d.ops_total}</span>
              <button type="button" className="btn" disabled={offset + 100 >= d.ops_total} onClick={() => setOffset(offset + 100)}>Next</button>
            </nav>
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
            Reverse “{name}” ({total} {total === 1 ? "step" : "steps"})? Conflicts will be skipped.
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
          title={isValue(askOp.op) ? "Revert this change?" : restoreKind ? "Restore this file?" : "Put this file back?"}
          confirm={isValue(askOp.op) ? "Revert" : restoreKind ? "Restore this file" : "Put this file back"} cancel="Cancel" busy={busy}
          onCancel={() => setAskOp(null)}
          onConfirm={() => {
            const o = askOp;
            setAskOp(null);
            void run(`/history/ops/${o.id}/revert?async=true`);
          }}>
          {isValue(askOp.op) ? <p>Restore the previous {askOp.op}? Later edits will be preserved.</p> : change.kind === "compress"
            ? <p>Restore the original of {opName(askOp.name)}? The {PICTURE.test(opName(askOp.name)) ? "optimized" : "compressed"} file is removed and the original comes back from quarantine.</p>
            : <p>{askOp.name} goes back to where it was. Nothing is overwritten.</p>}
        </ConfirmDialog>
      )}
    </section>
  );
}

export function triggerWords(t: string): string {
  return ({ you: "You", user: "You", auto: "Automatic", automatic: "Automatic", nightly: "Nightly" } as Record<string, string>)[t]
    ?? (t ? t[0].toUpperCase() + t.slice(1) : "");
}

/** A compressed file is one row (UI_SPEC v3 §8.1): the original's own step (set aside or quarantined) is
 * part of the new file's row, so it is not listed twice. Other changes list every step. */
function shownOps<T extends { op: string; uid?: string | null; name: string }>(ops: T[], kind: string): T[] {
  if (kind !== "compress") return ops;
  const newFile = (x: T) => x.op === "swap_in" || x.op === "compress";
  return ops.filter((o) => !((o.op === "quarantine" || o.op === "swap_out")
    && ops.some((x) => newFile(x) && ((o.uid && x.uid === o.uid) || opName(x.name) === opName(o.name)))));
}

function settingName(s: string | null) {
  const key = (s ?? "").split("\t")[0].replaceAll("_", " ");
  return key.charAt(0).toUpperCase() + key.slice(1);
}

function settingValue(s: string | null) {
  const value = (s ?? "").split("\t")[1] ?? "";
  if (value === "true") return "On";
  if (value === "false") return "Off";
  return value.replace(/^"|"$/g, "");
}

const isValue = (op: string) => ["setting", "match", "lock"].includes(op);
const OP_WORDS: Record<string, string> = {
  setting: "Setting", lock: "Lock", match: "Match", external: "Request", connection: "Connection",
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
  if (c.external) return "External request";
  if (c.connection) return "Connection";
  const parts = Object.entries(c).filter(([, n]) => n > 0).map(([k, n]) =>
    `${n} ${isValue(k) && n > 1 ? k === "match" ? "matches" : k + "s" : COUNT_WORDS[k] ?? k}`);
  return parts.length ? parts.join(", ") : "No files";
}

