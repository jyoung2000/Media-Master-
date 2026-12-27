import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { ApiError, keys, post, type PreviewOp, type PreviewResult } from "../lib/api";
import { formatSize, midTrim } from "../lib/format";

import { useBulkConfirm } from "./BulkConfirm";

const guarded: Record<string, "RENAME" | "SORT" | "DELETE"> = {
  "/items/rename": "RENAME", "/items/rename_pattern": "RENAME",
  "/items/sort": "SORT", "/plans/apply": "SORT",
  "/suspicious/remove": "DELETE", "/items/delete": "DELETE", "/duplicates/execute": "DELETE",
  "/quarantine/delete": "DELETE", "/quarantine/cleanup": "DELETE", "/compress/purge": "DELETE",
};

// Validate the same operations again at write time, including for older installations
// with dry_run off. Item and restore routes read flags from the body.
function checkedPost<T>(path: string, body: unknown, token?: string) {
  const flags = { preview: token === undefined, preview_token: token };
  const payload = path.startsWith("/items/") || path.split("?")[0].endsWith("/restore")
    ? { ...(body as object), ...flags } : body;
  const query = token === undefined ? "preview=true" : "preview=false&preview_token=" + encodeURIComponent(token);
  return post<T>(path + (path.includes("?") ? "&" : "?") + query, payload);
}

export type SaySo = <T>(path: string, body?: unknown) => Promise<T | null>;

const Ctx = createContext<SaySo | null>(null);

/** Without the provider (the server-side render check never clicks) it is a plain POST. */
export function useSaySo(): SaySo {
  const run = useContext(Ctx);
  return run ?? (<T,>(path: string, body?: unknown) => post<T>(path, body));
}

interface Pending {
  path: string;
  body: unknown;
  prev: PreviewResult;
  resolve: (v: unknown) => void;
}

/** A change's revert or restore (under /history): its preview says where each file is now and where it was (UI_SPEC v4 §8). */
const isHistoryPath = (path: string) => path.startsWith("/history/");

function deletesFiles(plan: PreviewResult) {
  return plan.ops.some(op => op.op === "delete" && op.will === "ok");
}

function confirmedPath(pending: Pending) {
  if (!deletesFiles(pending.prev)) return pending.path;
  return pending.path + (pending.path.includes("?") ? "&" : "?") + "confirm_permanent=true";
}

function isPreview(r: unknown): r is PreviewResult {
  return !!r && typeof r === "object" && (r as { preview?: unknown }).preview === true;
}

export function SaySoProvider({ children }: { children: ReactNode }) {
  const qc = useQueryClient();
  const confirm = useBulkConfirm();
  const [pending, setPending] = useState<Pending | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const refresh = useCallback(() => {
    for (const k of [keys.summary, keys.browse, ["file"], keys.duplicates, keys.history, keys.settings, keys.quarantine, keys.journal, keys.compress]) {
      qc.invalidateQueries({ queryKey: k });
    }
  }, [qc]);

  const run = useCallback<SaySo>(async <T,>(path: string, body?: unknown) => {
    const verb = guarded[path.split("?")[0]];
    const first = verb || isHistoryPath(path) ? await checkedPost<unknown>(path, body) : await post<unknown>(path, body);
    if (!isPreview(first)) {
      refresh();
      return first as T;
    }
    const irreversible = deletesFiles(first) && ["/items/delete", "/duplicates/execute", "/suspicious/remove"].includes(path.split("?")[0]);
    if (!irreversible && !first.refused?.some((r) => r.candidates?.length)) {
      if (!first.preview_token) throw new Error("Could not verify the selection. Please try again.");
      if (!first.count) {
        const reason = first.ops.find((op) => op.reason)?.reason;
        if (isHistoryPath(path) && /locked: unlock it first/i.test(reason ?? "")) {
          throw new Error("In Files, right-click the locked file or folder and choose Unlock. Then retry in History.");
        }
        throw new Error(reason || "There are no eligible files to change.");
      }
      const files = "files" in first && typeof first.files === "number" ? Math.max(first.files, first.count) : first.count;
      if (verb && !await confirm(verb, files)) return null;
      const result = await checkedPost<T>(path, body, first.preview_token);
      refresh();
      return result;
    }
    // Permanent deletion and ambiguous restores always require an explicit choice.
    setError(null);
    return new Promise<T | null>((resolve) => setPending({ path, body, prev: first, resolve: resolve as (v: unknown) => void }));
  }, [refresh, confirm]);

  const close = () => {
    pending?.resolve(null);
    setPending(null);
    setError(null);
  };

  const apply = async () => {
    if (!pending) return;
    setBusy(true);
    setError(null);
    try {
      if (deletesFiles(pending.prev) && !await confirm("DELETE", pending.prev.count)) return;
      const r = await checkedPost<unknown>(confirmedPath(pending), pending.body, pending.prev.preview_token);
      pending.resolve(r);
      setPending(null);
      refresh();
    } catch (e) {
      // A 409 can carry the per-file reasons ("Already in the queue."): show the server's words.
      const reasons = e instanceof ApiError && Array.isArray(e.body.refused)
        ? [...new Set((e.body.refused as { reason?: string }[]).map((r) => r.reason).filter(Boolean))] : [];
      setError((e instanceof Error ? e.message : String(e)) + (reasons.length ? ` ${reasons[0]}` : ""));
    } finally {
      setBusy(false);
    }
  };

  // A candidate picked in the preview (plan §5.8): the same request again with the pick; the preview shows the new plan.
  const pick = async (opId: number, candidate: string) => {
    if (!pending) return;
    const body = { ...((pending.body as Record<string, unknown> | undefined) ?? {}), pick: { [String(opId)]: candidate } };
    setBusy(true);
    setError(null);
    try {
      const r = await checkedPost<unknown>(pending.path, body);
      if (isPreview(r)) setPending({ ...pending, body, prev: r });
      else close();
    } catch (e) {
      setError(e instanceof ApiError || e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const again = async () => {
    if (!pending) return;
    setBusy(true);
    setError(null);
    try {
      const r = await checkedPost<unknown>(pending.path, pending.body);
      if (isPreview(r)) setPending({ ...pending, prev: r });
      else close();
    } catch (e) {
      setError(e instanceof ApiError || e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Ctx.Provider value={run}>
      {children}
      {pending && <PreviewDialog prev={pending.prev} busy={busy} error={error} onApply={apply} onClose={close} onAgain={again} onPick={pick} restore={isHistoryPath(pending.path)} />}
    </Ctx.Provider>
  );
}

const GROUPS: { label: string; match: (op: string) => boolean; note?: string }[] = [
  { label: "Compress video", match: (o) => o === "compress" },
  { label: "Optimize image", match: (o) => o === "optimize", note: "Each picture is rewritten smaller with identical pixels and checked before it replaces the original. The original waits in quarantine for 7 days, so you can restore it." },
  { label: "Remove the compressed file", match: (o) => o === "swap_out" },
  { label: "Move", match: (o) => o === "move" },
  { label: "Copy", match: (o) => o === "copy" },
  { label: "Link", match: (o) => o === "hardlink" || o === "symlink" },
  { label: "Quarantine", match: (o) => o === "quarantine" },
  { label: "Delete permanently", match: (o) => o === "delete" },
  { label: "Restore", match: (o) => o === "restore" },
  { label: "Put back", match: (o) => o === "putback" },
];

const SHOW = 200;

function name(p: string): string {
  return p.split("/").filter(Boolean).pop() ?? p;
}

function OpLine({ o }: { o: PreviewOp }) {
  const from = o.src || o.dst;
  // Phase 9: a compressed file keeps its place; "to" is shown only when the name changes.
  const to = o.src && o.dst !== o.src ? o.dst : "";
  return (
    <li className="op-line">
      <span className="op-name">{name(from || to)}</span>
      <span className="op-path">
        {from && <span title={from}>{midTrim(from)}</span>}
        {to && <> <span aria-hidden="true">→</span><span className="sr-only">to</span> <span title={to}>{midTrim(to)}</span></>}
      </span>
      {o.size != null && <span className="op-size">{formatSize(o.size)}</span>}
      {o.will === "refused" && <span className="op-reason">{o.reason}</span>}
    </li>
  );
}

export function PreviewDialog({ prev, busy, error, onApply, onClose, onAgain, onPick, restore = false }: {
  prev: PreviewResult; busy: boolean; error: string | null;
  onApply: () => void; onClose: () => void; onAgain: () => void;
  /** Picks the candidate of a file that cannot be told apart (plan §5.8); the user chooses, nothing is picked for them. */
  onPick?: (opId: number, candidate: string) => void;
  /** A revert or restore of a change: the words say where each file is now and where it was. */
  restore?: boolean;
}) {
  const deletes = deletesFiles(prev);
  const applyRef = useRef<HTMLButtonElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  // Focus goes back to the control that started the action.
  useEffect(() => {
    const opener = document.activeElement as HTMLElement | null;
    return () => {
      if (opener && document.contains(opener)) opener.focus();
    };
  }, []);
  useEffect(() => {
    (prev.count > 0 && !deletes ? applyRef.current : closeRef.current)?.focus();
  }, [prev, deletes]);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  const ok = prev.ops.filter((o) => o.will === "ok");
  const refused = prev.ops.filter((o) => o.will === "refused");
  const n = prev.count;
  const stale = !!error && /preview again/i.test(error);
  // Phase 9 (Purge now): an original the server refuses to clear is not deleted; say where it stays.
  const refusedLabel = refused.length > 0 && refused.every((o) => o.op === "delete") ? "Not deleted" : "Will not be done";
  return (
    <div className="dialog-backdrop">
      <div className="dialog" role="dialog" aria-modal="true" aria-labelledby="preview-title">
        <h2 id="preview-title">{deletes ? "Delete permanently?" : "Choose files to restore"} · {n} {n === 1 ? "change" : "changes"}</h2>
        {deletes && <p role="alert"><strong>Quarantine is off. History cannot restore these files.</strong></p>}
        {restore && <p className="muted small preview-words">From where it is now, to where it was.</p>}
        <p className="muted small">
          {prev.title ? `${prev.title}. ` : ""}Nothing has changed yet. These are the exact operations mediaMaster would run.
          Folders are made or removed as needed and are not listed.
        </p>
        <div className="dialog-body">
          {GROUPS.map((g) => {
            const ops = ok.filter((o) => g.match(o.op));
            if (!ops.length) return null;
            return (
              <section key={g.label} aria-label={g.label}>
                <h3>{g.label} ({ops.length})</h3>
                {g.note && <p className="muted small">{g.note}</p>}
                <ul className="op-list">{ops.slice(0, SHOW).map((o, i) => <OpLine key={i} o={o} />)}</ul>
                {ops.length > SHOW && <p className="muted small">and {ops.length - SHOW} more</p>}
              </section>
            );
          })}
          {refused.length > 0 && (
            <section aria-label={refusedLabel} className="op-refused">
              <h3>{refusedLabel} ({prev.refused_count})</h3>
              <ul className="op-list">{refused.slice(0, SHOW).map((o, i) => <OpLine key={i} o={o} />)}</ul>
              {onPick && (prev.refused ?? []).filter((r) => (r.candidates ?? []).length > 0).map((r) => (
                <div key={r.op_id} className="op-pick">
                  <p className="muted small">Choose which one to restore for {name(r.path)}:</p>
                  <ul className="op-list">
                    {(r.candidates ?? []).map((c) => (
                      <li key={c} className="op-line">
                        <button type="button" className="btn" disabled={busy} onClick={() => onPick(r.op_id, c)}>
                          Restore this one: <span title={c}>{midTrim(c, 70)}</span>
                        </button>
                      </li>
                    ))}
                  </ul>
                </div>
              ))}
            </section>
          )}
          {n === 0 && refused.length === 0 && <p className="muted">There is nothing to change.</p>}
          {prev.total_ops > prev.ops.length && (
            <p className="muted small">Showing the first {prev.ops.length} of {prev.total_ops} operations.</p>
          )}
        </div>
        {error && <p className="error" role="alert">{error}</p>}
        <div className="dialog-actions">
          {stale ? (
            <button type="button" className="btn-primary" disabled={busy} onClick={onAgain}>Check again</button>
          ) : (
            <button ref={applyRef} type="button" className={deletes ? "btn-danger" : "btn-primary"} disabled={busy || n === 0} onClick={onApply}>
              {busy ? "Working…" : deletes ? "Delete permanently" : `Apply these ${n} ${n === 1 ? "change" : "changes"}`}
            </button>
          )}
          <button ref={closeRef} type="button" className="btn" disabled={busy} onClick={onClose}>Close</button>
        </div>
      </div>
    </div>
  );
}
