import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { ApiError, keys, post, type QualityFile, type QualityChoice, type PreviewOp, type PreviewResult } from "../lib/api";
import { refreshAfterChange } from "../lib/events";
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
  return run ?? (<T,>(path: string, body?: unknown) => post<T>(previewPath(path), body));
}

interface Pending {
  path: string;
  body: unknown;
  prev: PreviewResult;
  resolve: (v: unknown) => void;
}

/** A change's revert or restore (under /history): its preview says where each file is now and where it was (UI_SPEC v4 §8). */
const isHistoryPath = (path: string) => path.startsWith("/history/");

// Duplicate removal can bypass quarantine. Always review a fresh server plan, even with global preview off.
const isDuplicateRemoval = (path: string) => /^\/duplicates\/(execute|quality-cleanup)(?:\?|$)/.test(path);
const previewPath = (path: string) => isDuplicateRemoval(path)
  ? `${path}${path.includes("?") ? "&" : "?"}preview=true` : path;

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

  const refresh = useCallback((answer: unknown) => refreshAfterChange(qc, answer), [qc]);

  const run = useCallback<SaySo>(async <T,>(path: string, body?: unknown) => {
    const verb = guarded[path.split("?")[0]];
    const first = verb || isHistoryPath(path) ? await checkedPost<unknown>(path, body) : await post<unknown>(previewPath(path), body);
    if (!isPreview(first)) {
      refresh(first);
      return first as T;
    }
    const action = path.split("?")[0];
    const routine = ["/items/rename", "/items/rename_pattern", "/items/sort", "/plans/apply", "/items/delete", "/suspicious/remove"].includes(action);
    const needsChoice = first.refused?.some((r) => r.candidates?.length);
    const permanent = deletesFiles(first);
    if (!needsChoice && (isHistoryPath(path) || (routine && !permanent && !first.refused_count))) {
      if (!first.preview_token || !first.count) {
        const reason = first.ops.find((op) => op.reason)?.reason;
        if (isHistoryPath(path) && /locked: unlock it first/i.test(reason ?? "")) {
          throw new Error("In Files, right-click the locked file or folder and choose Unlock. Then retry in History.");
        }
        throw new Error(reason || "There are no eligible files to change.");
      }
      const files = Math.max(first.files ?? 0, first.count);
      if (verb && !await confirm(verb, files)) return null;
      const result = await checkedPost<T>(path, body, first.preview_token);
      refresh(result);
      return result;
    }
    setError(null);
    return new Promise<T | null>((resolve) => setPending({ path, body, prev: first, resolve: resolve as (v: unknown) => void }));
  }, [refresh, confirm]);

  const close = () => {
    pending?.resolve(null);
    setPending(null);
    setError(null);
  };

  const apply = async () => {
    if (!pending || busy || (isDuplicateRemoval(pending.path) && !pending.prev.preview_token)) return;
    setBusy(true);
    setError(null);
    const path = confirmedPath(pending);
    const sep = path.includes("?") ? "&" : "?";
    try {
      // The routes read the preview either from the query or from the body (the /items routes take a
      // body model), so the apply says it both ways (Phase 10 part 5).
      const verb = guarded[pending.path.split("?")[0]] ?? (isDuplicateRemoval(pending.path) ? "DELETE" : undefined);
      if (verb && !await confirm(verb, Math.max(pending.prev.files ?? 0, pending.prev.count))) return;
      const token = pending.prev.preview_token;
      const body = pending.body && typeof pending.body === "object" && !Array.isArray(pending.body)
        ? { ...(pending.body as object), preview: false, preview_token: token } : pending.body;
      const r = await post<unknown>(`${path}${sep}preview=false&preview_token=${encodeURIComponent(token)}`, body);
      pending.resolve(r);
      setPending(null);
      refresh(r);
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
      {pending && <PreviewDialog prev={pending.prev} duplicates={isDuplicateRemoval(pending.path)} busy={busy} error={error} onApply={apply} onClose={close} onAgain={again} onPick={pick} restore={isHistoryPath(pending.path)} />}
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

function SavePick({ choice, disabled }: { choice: QualityChoice; disabled: boolean }) {
  const qc = useQueryClient();
  const [state, setState] = useState("idle");
  async function save() {
    setState("saving");
    try {
      await post(`/duplicates/${choice.group_id}/quality-pick`, {
        pick_token: choice.pick_token, keeper_id: choice.kept.id,
        include_same_resolution: !!choice.include_same_resolution,
      });
      setState("saved");
      qc.invalidateQueries({ queryKey: keys.duplicates });
    } catch { setState("error"); }
  }
  return <div className="op-path" role="status">
    {state === "saved" ? "Saved as preferred. All copies kept." : state === "error" ? "Not saved. Close and try again." :
      <button type="button" className="btn small" data-testid="save-quality-pick" disabled={disabled || state === "saving"} onClick={save}>
        {state === "saving" ? "Rechecking…" : "Save pick · keep all copies"}
      </button>}
  </div>;
}

function describe(f: QualityFile) {
  return [f.signed && "Signed edition", `${f.width}×${f.height}`, f.video_codec,
    f.fps && `${f.fps} fps`, `${((f.video_bitrate || f.bitrate) / 1_000_000).toFixed(2)} Mbps ${f.video_bitrate ? "video" : "total"}`,
    `${f.audio_primary || ""} ${f.audio_codecs?.[0] || ""} ${f.channels} ch`, f.audio_bitrate && `${Math.round(f.audio_bitrate / 1000)} kbps audio`,
    `${f.audio_count} audio / ${f.sub_count} subtitles`].filter(Boolean).join(" · ");
}

function pickCount(prev: PreviewResult) {
  return (prev.quality_review ?? []).filter((c) => c.pick_token).length + (prev.quality?.length ?? 0);
}

function QualitySummary({ prev, destination }: { prev: PreviewResult; destination: string }) {
  const s = prev.quality_summary;
  if (!s) return null;
  const reasons = new Map<string, number>();
  for (const skip of prev.quality_skips ?? []) {
    reasons.set(skip.reason, (reasons.get(skip.reason) ?? 0) + 1);
  }
  return (
    <section data-testid="quality-summary" aria-label="Quality cleanup results">
      <h3>{s.checked} groups checked · {pickCount(prev)} picked · {s.eligible} eligible for {destination} · {s.skipped} skipped</h3>
      <p className="small">Exact duplicates: {s.exact} · Quality ties: {s.tie} · Protected: {s.protected} · Manual: {s.manual} · Review only: {s.review}</p>
      {s.skipped > 0 && <ul data-testid="quality-skip-reasons" className="small">
        {Array.from(reasons, ([reason, count]) => <li key={reason} className="op-path">{count} × {reason}</li>)}
      </ul>}
    </section>
  );
}

export function PreviewDialog({ prev, busy, error, onApply, onClose, onAgain, onPick, reviewBatch, duplicates = false, permanent = false, restore = false }: {
  prev: PreviewResult; busy: boolean; error: string | null;
  onApply: () => void; onClose: () => void; onAgain: () => void;
  /** Picks the candidate of a file that cannot be told apart (plan §5.8); the user chooses, nothing is picked for them. */
  onPick?: (opId: number, candidate: string) => void;
  /** A revert or restore of a change: the words say where each file is now and where it was. */
  reviewBatch?: (ids: number[]) => void;
  duplicates?: boolean;
  permanent?: boolean;
  restore?: boolean;
}) {
  const duplicatePlan = duplicates || !!prev.quality_summary;
  const deletes = deletesFiles(prev);
  const irreversible = deletes || (!!reviewBatch && permanent);
  const destination = irreversible ? "permanent deletion" : "quarantine";
  const action = irreversible ? "Delete permanently" : "Quarantine";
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
    (prev.count > 0 && !irreversible ? applyRef.current : closeRef.current)?.focus();
  }, [prev, irreversible]);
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
  const refusedLabel = !duplicatePlan && refused.length > 0 && refused.every((o) => o.op === "delete") ? "Not deleted" : "Will not be done";
  return (
    <div className="dialog-backdrop">
      <div className="dialog" role="dialog" aria-modal="true" aria-labelledby="preview-title">
        <h2 id="preview-title">{prev.quality_summary && !n ? (pickCount(prev) ? `Quality review: ${pickCount(prev)} automatic ${pickCount(prev) === 1 ? "pick" : "picks"}` : "Quality review: no clear picks") : `Confirm ${n} ${n === 1 ? "change" : "changes"}`}</h2>
        {irreversible && <p role="alert"><strong>Permanent deletion cannot be undone.</strong> History cannot restore these files.</p>}
        {restore && <p className="muted small preview-words">From where it is now, to where it was.</p>}
        <p className="muted small">
          {prev.title ? `${prev.title}. ` : ""}{prev.quality_summary ? "No files have moved." : "Nothing has changed yet."}{" "}
          {reviewBatch ? "Comparison only. Review a set to recheck it before applying any change." : prev.quality_summary ? `Picks use stream metadata, not playback tests. Only copies marked “${action}” are included in Apply.` :
            "These are the exact operations mediaMaster would run. Folders are made or removed as needed and are not listed."}
        </p>
        <div className="dialog-body">
          <QualitySummary prev={prev} destination={destination} />
          {prev.quality && prev.quality.length > 0 && (
            <section aria-label="Quality comparison" data-testid="quality-eligible">
              <h3>Eligible for {destination}</h3>
              {reviewBatch && Array.from({ length: Math.ceil(prev.quality.length / 50) }, (_, i) => {
                const choices = prev.quality!.slice(i * 50, i * 50 + 50);
                return <button className="btn" type="button" disabled={busy} key={i}
                  onClick={() => reviewBatch(choices.map(c => c.group_id))}>Recheck eligible groups {i * 50 + 1}–{i * 50 + choices.length}</button>;
              })}
              <ul className="op-list">{prev.quality.map((choice) => (
                <li key={choice.group_id} className="op-line">
                  <strong>Keep · {describe(choice.kept)}</strong> <span className="op-path">{choice.keeper}</span>
                  {choice.copies.map((copy) => (
                    <div key={copy.path} className="op-path">{action} · {describe(copy)} · {copy.path}<br />{copy.reason}</div>
                  ))}
                </li>
              ))}</ul>
            </section>
          )}
          {GROUPS.map((g) => {
            const ops = ok.filter((o) => g.match(o.op));
            if (!ops.length) return null;
            return (
              <section key={g.label} aria-label={g.label}>
                <h3>{g.label} ({ops.length})</h3>
                {g.note && <p className="muted small">{g.note}</p>}
                <ul className="op-list">{(prev.quality ? ops : ops.slice(0, SHOW)).map((o, i) => <OpLine key={i} o={o} />)}</ul>
                {!prev.quality && ops.length > SHOW && <p className="muted small">and {ops.length - SHOW} more</p>}
              </section>
            );
          })}
          {!!prev.quality_review?.length && (
            <section aria-label="Review only" data-testid="quality-review-only">
              <h3>Keeper suggestions · not included in Apply</h3>
              <ul className="op-list">{prev.quality_review.map((choice) => (
                <li key={choice.group_id} className="op-line">
                  <strong className="op-path">Group #{choice.group_id} · {choice.reason}</strong>
                  <span className="op-path">{choice.why}</span>
                  <strong className="op-path" data-testid="quality-pick">{choice.pick_token ? "Auto-pick" : "Current keeper"} · {describe(choice.kept)} · {choice.keeper}</strong>
                  {choice.pick_token && <SavePick key={choice.pick_token} choice={choice} disabled={busy} />}
                  {choice.copies.map((copy) => (
                    <span key={copy.path} className="op-path">Compare · {describe(copy)} · {copy.path}</span>
                  ))}
                </li>
              ))}</ul>
            </section>
          )}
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
          {!prev.quality_summary && n === 0 && refused.length === 0 && <p className="muted">There is nothing to change.</p>}
          {prev.total_ops > prev.ops.length && (
            <p className="muted small">Showing the first {prev.ops.length} of {prev.total_ops} operations.</p>
          )}
        </div>
        {duplicatePlan && n > 0 && !prev.preview_token && <p role="alert">Missing confirmation token. Close and try again.</p>}
        {error && <p className="error" role="alert">{error}</p>}
        <div className="dialog-actions">
          {prev.quality_summary && !n ? null : stale ? (
            <button type="button" className="btn-primary" disabled={busy} onClick={onAgain}>Check again</button>
          ) : (
            <button ref={applyRef} type="button" className={deletes ? "btn-danger" : "btn-primary"} disabled={busy || n === 0 || (duplicatePlan && !prev.preview_token)} onClick={onApply}>
              {busy ? "Working…" : deletes ? `Apply ${n} ${n === 1 ? "change" : "changes"} and delete permanently` : duplicatePlan ? `Apply ${n} ${n === 1 ? "change" : "changes"} · Quarantine` : `Apply these ${n} ${n === 1 ? "change" : "changes"}`}
            </button>
          )}
          <button ref={closeRef} type="button" className="btn" disabled={busy} onClick={onClose}>Close</button>
        </div>
      </div>
    </div>
  );
}
