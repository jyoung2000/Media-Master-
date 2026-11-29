import { useCallback, useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { keepPreviousData, useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ApiError,
  api,
  keys,
  type Change,
  type ChangeDetail,
  type ChangeOp,
  type CompressJob,
  type CompressQuality,
  type HistoryPage,
  type QuarantineSummary,
  type RevertResult,
} from "../lib/api";
import { exactTime, formatSize, midTrim, qualityDetail, qualityKept, relativeTime } from "../lib/format";
import { Brand } from "../components/Brand";
import { VirtualList } from "../components/VirtualList";
import { HeaderLinks, PreviewSwitch } from "../components/PreviewSwitch";
import { useSaySo } from "../components/SaySo";

/** UI_SPEC v2 §8 History: every change the app made, newest first; the last N can be
 * reverted (sorted files put back, removed duplicates restored from quarantine). */

const KINDS: { id: string; label: string }[] = [
  { id: "", label: "All changes" },
  { id: "sort", label: "Sorted files" },
  { id: "duplicates", label: "Removed duplicates" },
  { id: "compress", label: "Compress" },
  { id: "undo", label: "Undo" },
  { id: "revert,restore", label: "Reverts and restores" },
  { id: "cleanup", label: "Quarantine cleanup" },
];

const TRIGGER: Record<Change["trigger"], string> = { user: "You", watcher: "Automatic", maintenance: "Nightly" };

const ROW = 76;
const PAGE = 50;

export function statusOf(c: Change): { word: string; cls: string } {
  if (c.reverted_at) return { word: "Reverted", cls: "waiting" };
  if (c.permanent) return { word: "Deleted permanently", cls: "problem" };
  if (originalsCleared(c)) return { word: "Originals cleared", cls: "waiting" };
  if (c.why_not === "Too old to revert") return { word: "Too old to revert", cls: "waiting" };
  if (c.status === "partial") return { word: "Partly done", cls: "needs_you" };
  if (c.status === "failed") return { word: "Failed", cls: "problem" };
  if (c.status === "running") return { word: "Working", cls: "ready" };
  return { word: "Done", cls: "sorted" };
}

/** Phase 9: a compress change whose originals have all left quarantine can't be restored. */
export function originalsCleared(c: Change): boolean {
  return c.kind === "compress" && !!c.why_not && c.why_not.startsWith("The originals were cleared from quarantine");
}

/** Phase 9: images are optimized, not compressed. A run holds one kind of file and the list
 * carries no per-file data, so the change's own title says which ("Optimized 1 image"). */
export const isImageRun = (c: { kind: string; title: string }) => c.kind === "compress" && /^Optimi[sz]/i.test(c.title);
const isImageName = (name: string) => /\.(png|jpe?g)$/i.test(name);

export function countsText(n: Record<string, number>, images = false): string {
  const parts: [string, string][] = [
    ["compressed", images ? "optimized" : "compressed"], ["moved", "moved"], ["copied", "copied"], ["linked", "linked"], ["quarantined", "to quarantine"],
    ["deleted", "deleted"], ["restored", "restored"], ["put_back", "put back"],
    ["folders_made", "folders made"], ["folders_removed", "folders removed"], ["failed", "failed"],
    ["refused", "refused"],
  ];
  return parts.filter(([k]) => (n[k] ?? 0) > 0)
    // A compress change's originals are its quarantined files: "12 compressed" says it all.
    .filter(([k]) => !(k === "quarantined" && (n.compressed ?? 0) > 0))
    .map(([k, w]) => `${n[k]} ${n[k] === 1 ? w.replace("folders", "folder") : w}`).join(" · ") || "No files changed";
}

function files(c: Change): number {
  const n = c.counts;
  if (c.kind === "duplicates") return n.quarantined ?? 0;
  if (c.kind === "compress") return n.compressed ?? n.quarantined ?? 0;
  if (c.kind === "undo") return (n.put_back ?? 0) + (n.copied ?? 0) + (n.linked ?? 0) + (n.moved ?? 0);
  return (n.moved ?? 0) + (n.copied ?? 0) + (n.linked ?? 0);
}

const OP_WORD: Record<string, string> = {
  move: "Moved", copy: "Copied", hardlink: "Linked", symlink: "Linked", quarantine: "To quarantine",
  delete: "Deleted permanently", restore: "Restored", mkdir: "Folder made", rmdir: "Folder removed",
  rollback: "Original put back",
  nfo: "NFO file written", unnfo: "NFO file removed", uncopy: "Sorted copy removed",
  unhardlink: "Sorted link removed", unsymlink: "Sorted link removed",
  swap_in: "Compressed", swap_out: "Compressed file removed", aside: "Compressed file set aside",
};

const RESULT_WORD: Record<string, string> = {
  done: "Done", undone: "Reverted", failed: "Failed", refused: "Refused", purged: "Cleared from quarantine",
  kept: "Kept", pending: "Not finished", undoing: "In progress", rolled_back: "Original put back",
  held: "Original in quarantine",
};

export default function History() {
  // Phase 9: the Compress screen links here with ?kind=compress.
  const [urlParams, setParams] = useSearchParams();
  const kind = KINDS.some((k) => k.id === urlParams.get("kind")) ? urlParams.get("kind")! : "";
  const setKind = (k: string) => setParams(k ? { kind: k } : {}, { replace: true });
  const [onlyRevertible, setOnlyRevertible] = useState(false);
  const [q, setQ] = useState("");
  const [query, setQuery] = useState("");
  const [selected, setSelected] = useState<number | null>(null);

  useEffect(() => {
    const t = window.setTimeout(() => setQuery(q.trim()), 250);
    return () => window.clearTimeout(t);
  }, [q]);

  const params = new URLSearchParams();
  if (kind) params.set("kind", kind);
  if (onlyRevertible) params.set("revertible", "true");
  if (query) params.set("q", query);
  const list = useInfiniteQuery({
    queryKey: [...keys.history, "list", kind, onlyRevertible, query],
    initialPageParam: 0,
    queryFn: ({ pageParam }) => api<HistoryPage>(`/history?limit=${PAGE}&offset=${pageParam}&${params}`),
    getNextPageParam: (p) => (p.offset + p.limit < p.total ? p.offset + p.limit : undefined),
    placeholderData: keepPreviousData,  // filters swap the rows without an empty flash
  });
  const quarantine = useQuery({ queryKey: keys.quarantine, queryFn: () => api<QuarantineSummary>("/quarantine/summary") });
  const rows = list.data?.pages.flatMap((p) => p.items) ?? [];
  const total = list.data?.pages[0]?.total ?? 0;
  const keep = list.data?.pages[0]?.keep ?? quarantine.data?.keep ?? 10;
  const filtered = !!(kind || onlyRevertible || query);
  const { hasNextPage, isFetchingNextPage, fetchNextPage } = list;
  const more = useCallback(() => {
    if (hasNextPage && !isFetchingNextPage) fetchNextPage();
  }, [hasNextPage, isFetchingNextPage, fetchNextPage]);

  useEffect(() => {
    if (selected === null && rows.length && window.matchMedia("(min-width: 900px)").matches) setSelected(rows[0].id);
  }, [rows, selected]);

  const onKey = (e: React.KeyboardEvent) => {
    if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
    const ids = rows.map((r) => r.id);
    if (!ids.length) return;
    e.preventDefault();
    const at = selected === null ? -1 : ids.indexOf(selected);
    const next = e.key === "ArrowDown" ? Math.min(ids.length - 1, at + 1) : Math.max(0, at - 1);
    setSelected(ids[next]);
    window.requestAnimationFrame(() => document.getElementById(`change-${ids[next]}`)?.focus());
  };

  const qz = quarantine.data;
  return (
    <div className="app">
      <header className="app-header">
        <Brand />
        <span className="spacer" />
        <PreviewSwitch />
        <HeaderLinks here="history" />
      </header>
      <div className="history">
        <section className="history-list" aria-label="Changes">
          <div className="files-head">
            <h1>History</h1>
            <span className="count-label">{list.isPending ? "Loading…" : `${total} ${total === 1 ? "change" : "changes"}`}</span>
          </div>
          <div className="note history-banner" role="note">
            <p>
              You can revert your last {keep} changes.{" "}
              {qz?.on === false
                ? "Quarantine is off: removed duplicates are deleted permanently and can't be restored."
                : "Removed duplicates wait in quarantine until then."}
            </p>
            {qz && (
              <p className="small">
                In quarantine: {qz.files} {qz.files === 1 ? "file" : "files"}, {formatSize(qz.bytes)}
                {qz.folders.length > 0 && <> in <span title={qz.folders.join("\n")}>{qz.folders.map((f) => midTrim(f, 48)).join(", ")}</span></>}.
                {" "}Files leave quarantine once their change is too old to revert and older than {qz.days} days.
              </p>
            )}
            {qz?.compress && (
              <p className="small history-compress">
                Originals of compressed videos and optimized images are not in this count: they are counted on
                the <Link to="/compress">Compress screen</Link>
                {qz.compress.files > 0 ? ` (${qz.compress.files} ${qz.compress.files === 1 ? "original" : "originals"}, ${formatSize(qz.compress.bytes)} now)` : ""}.
              </p>
            )}
            <Cleanup />
          </div>
          <div className="history-filters" role="group" aria-label="Filters">
            <label className="filter">
              <span className="sr-only">Kind of change</span>
              <select value={kind} onChange={(e) => setKind(e.target.value)} aria-label="Kind of change">
                {KINDS.map((k) => <option key={k.id} value={k.id}>{k.label}</option>)}
              </select>
            </label>
            <label className="check-filter">
              <input type="checkbox" checked={onlyRevertible} onChange={(e) => setOnlyRevertible(e.target.checked)} />
              Can be reverted
            </label>
            <label className="search">
              <span className="sr-only">Search by file name or path</span>
              <input type="search" placeholder="Search by file name or path" value={q} onChange={(e) => setQ(e.target.value)} />
            </label>
          </div>
          {list.isError && <p className="error">{(list.error as Error).message}</p>}
          {!list.isPending && rows.length === 0 && (
            <p className="empty">
              {kind === "compress" && !onlyRevertible && !query ? "Nothing has been compressed yet. Compressed videos and optimized images will show up here."
                : filtered ? "No change matches these filters." : "Nothing has changed yet. Sorted files and removed duplicates will show up here."}
            </p>
          )}
          {rows.length > 0 && (
            <div className="table history-table" onKeyDown={onKey}>
              <VirtualList count={rows.length} rowHeight={ROW} onNearEnd={more}
                activeIndex={rows.findIndex((r) => r.id === selected)}
                render={(i) => <ChangeRow c={rows[i]} selected={rows[i].id === selected} onSelect={setSelected} />} />
            </div>
          )}
        </section>
        {selected !== null && <ChangePane id={selected} onClose={() => setSelected(null)} />}
      </div>
    </div>
  );
}

function ChangeRow({ c, selected, onSelect }: { c: Change; selected: boolean; onSelect: (id: number) => void }) {
  const st = statusOf(c);
  return (
    <div className={selected ? "change-row selected" : "change-row"}>
      <button type="button" id={`change-${c.id}`} className="change-main" aria-expanded={selected}
        aria-controls="change-pane" onClick={() => onSelect(c.id)}>
        <span className="name">{c.title}</span>
        <span className="sub">
          <span title={exactTime(c.created_at)}>{relativeTime(c.created_at)}</span>
          {" · "}<span className="trigger">{TRIGGER[c.trigger]}</span>
          {" · "}{countsText(c.counts, isImageRun(c))}
          {c.backfilled ? " · Recorded before history existed" : ""}
        </span>
      </button>
      <span className={`chip chip-${st.cls}`}>{st.word}</span>
      {c.revertible ? (
        <button type="button" className="btn" onClick={() => onSelect(c.id)}
          aria-label={`${c.revert_label}: ${c.title}`}>{c.revert_label}</button>
      ) : <span className="change-act" />}
    </div>
  );
}

function Cleanup() {
  const run = useSaySo();
  const [msg, setMsg] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const go = async () => {
    setBusy(true);
    setMsg(null);
    try {
      const r = await run<{ deleted: number; failed: number }>("/quarantine/cleanup");
      if (r) setMsg(`Cleared ${r.deleted} ${r.deleted === 1 ? "file" : "files"} from quarantine.`);
    } catch (e) {
      setMsg((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="banner-actions">
      <button type="button" className="btn" disabled={busy} onClick={go}>
        {busy ? "Checking…" : "Clear old files from quarantine"}
      </button>
      {msg && <span role="status" className="small">{msg}</span>}
    </div>
  );
}

function ChangePane({ id, onClose }: { id: number; onClose: () => void }) {
  const qc = useQueryClient();
  const run = useSaySo();
  const [offset, setOffset] = useState(0);
  const limit = 100;
  const detail = useQuery({
    queryKey: [...keys.change(id), offset],
    queryFn: () => api<ChangeDetail>(`/history/${id}?limit=${limit}&offset=${offset}`),
  });
  // Phase 9 quality: what the check measured before each swap. The history rows do not carry
  // it; the compress jobs do (plan §5.7), and a job's `op_id` is its file's row here. Looks
  // through the newest 2000 jobs; an older run shows its files without the scores.
  const isCompress = detail.data?.kind === "compress";
  const checks = useQuery({
    queryKey: [...keys.history, "checks", id],
    enabled: isCompress,
    queryFn: async () => {
      const by = new Map<number, CompressQuality>();
      for (let off = 0; off < 2000; off += 500) {
        const p = await api<{ total: number; items: CompressJob[] }>(`/compress/jobs?kind=video&limit=500&offset=${off}`);
        for (const j of p.items) if (j.change_id === id && j.op_id != null && j.quality) by.set(j.op_id, j.quality);
        if (p.items.length === 0 || off + p.items.length >= p.total) break;
      }
      return by;
    },
  });
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<RevertResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [blocked, setBlocked] = useState<{ id: number; title: string } | null>(null);
  const [refusedList, setRefusedList] = useState<{ path: string; reason: string }[]>([]);

  useEffect(() => {
    setOffset(0);
    setConfirm(false);
    setResult(null);
    setError(null);
    setBlocked(null);
    setRefusedList([]);
  }, [id]);

  const go = async (path: string) => {
    setBusy(true);
    setError(null);
    setBlocked(null);
    setRefusedList([]);
    try {
      const r = await run<RevertResult>(path);
      if (r) setResult(r);
      setConfirm(false);
      qc.invalidateQueries({ queryKey: keys.history });
    } catch (e) {
      setError((e as Error).message);
      if (e instanceof ApiError) {
        const b = e.body.blocked_by as { id: number; title: string } | undefined;
        if (b) setBlocked(b);
        const rf = e.body.refused as { path: string; reason: string }[] | undefined;
        if (rf) setRefusedList(rf);
      }
    } finally {
      setBusy(false);
    }
  };

  if (detail.isPending) return <aside id="change-pane" className="preview change-pane" aria-label="Change"><p className="muted">Loading…</p></aside>;
  if (detail.isError) return <aside id="change-pane" className="preview change-pane" aria-label="Change"><p className="error">{(detail.error as Error).message}</p></aside>;
  const c = detail.data;
  const st = statusOf(c);
  const n = files(c);
  const restore = c.revert_label === "Restore";
  const compress = c.kind === "compress";
  const what = compress
    ? `Restore the ${n === 1 ? "original of 1 file" : `originals of ${n} files`}? The ${isImageRun(c) ? "optimized" : "compressed"} ${n === 1 ? "file is" : "files are"} removed and the ${n === 1 ? "original comes" : "originals come"} back from quarantine. A file that changed since, or whose original was cleared from quarantine, is left as it is.`
    : restore
    ? `Restore ${n} ${n === 1 ? "file" : "files"} from quarantine to where ${n === 1 ? "it was" : "they were"}? Its sidecars come back too. Nothing is overwritten: a file whose place is taken, or that changed in quarantine, is left where it is.`
    : c.kind === "undo"
      ? `Sort ${n} ${n === 1 ? "file" : "files"} again, the way ${n === 1 ? "it was" : "they were"} before the Undo? Nothing is overwritten.`
      : `Put ${n} ${n === 1 ? "file" : "files"} back where ${n === 1 ? "it was" : "they were"} before this change? Folders it made are removed once empty. Nothing is overwritten: a file that changed since is left where it is.`;
  const shown = compress ? compressRows(c.ops) : c.ops;
  return (
    <aside id="change-pane" className="preview change-pane" aria-label="Change">
      <div className="preview-top">
        <button type="button" className="btn close-btn" onClick={onClose} aria-label="Close change">Close</button>
      </div>
      <div className="preview-title">
        <h2>{c.title}</h2>
        <span className={`chip chip-${st.cls}`}>{st.word}</span>
      </div>
      <p className="muted small">
        <span title={exactTime(c.created_at)}>{relativeTime(c.created_at)}</span> · {TRIGGER[c.trigger]} · {countsText(c.counts, isImageRun(c))}
      </p>
      {originalsCleared(c) && !c.reverted_at && <p className="note">Originals cleared: the originals were deleted from quarantine, so this can't be restored.</p>}
      {c.why_not && !c.reverted_at && !originalsCleared(c) && c.why_not !== "Too old to revert" && c.why_not !== "Deleted permanently, can't be restored" && (
        <p className="muted small">{c.why_not}.</p>
      )}
      {c.permanent && <p className="note">Deleted permanently, can't be restored.</p>}
      {c.why_not === "Too old to revert" && <p className="note">Too old to revert: only the last changes can be reverted (Settings › Advanced).</p>}
      {c.revertible && !confirm && !result && (
        <div className="actions">
          <button type="button" className="btn-primary" onClick={() => setConfirm(true)}>{c.revert_label}</button>
        </div>
      )}
      {confirm && (
        <div className="confirm" role="alertdialog" aria-label={`${c.revert_label} this change`}>
          <span>{what}</span>
          <button type="button" className="btn-primary" disabled={busy} onClick={() => go(`/history/${c.id}/revert`)}>
            {busy ? "Working…" : compress ? `Restore ${n === 1 ? "the original" : `${n} originals`}` : restore ? `Restore ${n} ${n === 1 ? "file" : "files"}` : `Revert ${n} ${n === 1 ? "file" : "files"}`}
          </button>
          <button type="button" className="btn" onClick={() => setConfirm(false)}>Cancel</button>
        </div>
      )}
      {error && (
        <div className="note" role="alert">
          <p>{error}</p>
          {refusedList.length > 0 && (
            <ul className="small">{refusedList.slice(0, 20).map((r, i) => <li key={i}><span title={r.path}>{midTrim(r.path, 56)}</span>: {r.reason}</li>)}</ul>
          )}
          {blocked && (
            <button type="button" className="btn" disabled={busy} onClick={() => go(`/history/${c.id}/revert?with_newer=true`)}>
              Revert both, newest first
            </button>
          )}
        </div>
      )}
      {result && <ResultSummary r={result} />}
      <h3 className="ops-head">Files in this change ({compress ? n || shown.length : c.ops_total})</h3>
      <ul className="change-ops">
        {shown.map((o) => <OpRow key={o.id} o={o} onRun={(p) => go(p)} busy={busy} ask={compress} quality={compress ? checks.data?.get(o.id) : undefined} />)}
      </ul>
      {c.ops_total > limit && (
        <div className="actions">
          <button type="button" className="btn" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - limit))}>Previous</button>
          <span className="muted small">{offset + 1}–{Math.min(offset + limit, c.ops_total)} of {c.ops_total}</span>
          <button type="button" className="btn" disabled={offset + limit >= c.ops_total} onClick={() => setOffset(offset + limit)}>Next</button>
        </div>
      )}
    </aside>
  );
}

function ResultSummary({ r }: { r: RevertResult }) {
  const parts = [];
  if (r.put_back) parts.push(`put back ${r.put_back}`);
  if (r.restored) parts.push(`restored ${r.restored}`);
  if (r.redone) parts.push(`sorted again ${r.redone}`);
  parts.push(`refused ${r.refused.length}`);
  return (
    <div className="note" role="status">
      <p className="strong">{r.status === "done" ? "Done" : r.status === "partial" ? "Partly done" : "Nothing changed"}: {parts.join(", ")}.</p>
      {r.refused.length > 0 && (
        <ul className="small">
          {r.refused.slice(0, 20).map((x, i) => <li key={i}><span title={x.path}>{midTrim(x.path, 56)}</span>: {x.reason}</li>)}
        </ul>
      )}
    </div>
  );
}

/** Phase 9: a compressed file is two journal rows (the original to quarantine, the new file
 * into its place). The list shows one row per file: "Compressed", From = the original, To =
 * the new name when it changed. */
export function compressRows(ops: ChangeOp[]): ChangeOp[] {
  const out: ChangeOp[] = [];
  for (const o of ops) {
    const prev = out[out.length - 1];
    if (o.op === "swap_in") {
      if (prev && prev.op === "compressed" && !prev.dst && prev.status === "done" && o.status !== "done" && o.status !== "pending") {
        // The original went to quarantine and the new file is not (or no longer) in its place:
        // a swap or a Restore that stopped halfway. The original is whole in quarantine, and
        // its own row is the one Restore takes.
        out[out.length - 1] = { ...prev, status: "held", error: o.error ?? prev.error } as ChangeOp;
      } else if (prev && prev.op === "compressed" && !prev.dst) {
        out[out.length - 1] = {
          ...prev, dst: o.dst === prev.src ? "" : o.dst, error: prev.error ?? o.error,
          // "Compressed 2.0 MB → 400 KB" needs both sizes; the new one goes in the result word.
          status: prev.status === "done" && o.status !== "done" ? o.status : prev.status,
          can_revert: prev.can_revert && o.can_revert, newSize: o.size,
        } as ChangeOp;
      } else {
        const name = o.dst.split("/").pop() ?? o.name;
        out.push({ ...o, op: "compressed", name, src: o.dst, dst: "", size: null, newSize: o.size } as ChangeOp);
      }
    } else if (o.op === "quarantine") {
      out.push({ ...o, op: "compressed", dst: "" });
    } else if (o.op === "rollback" && prev && prev.op === "compressed" && prev.src === o.dst) {
      // The attempt to put the original back belongs to its file's row, not to a row of its own.
      if (o.status !== "done") out[out.length - 1] = { ...prev, error: o.error ?? prev.error };
    } else {
      out.push(o);
    }
  }
  return out;
}

function OpRow({ o, onRun, busy, ask, quality }: {
  o: ChangeOp & { newSize?: number | null }; onRun: (path: string) => void; busy: boolean; ask?: boolean; quality?: CompressQuality;
}) {
  const from = o.src;
  const to = o.dst;
  const [asking, setAsking] = useState(false);
  if (o.op === "compressed") {
    const image = isImageName(o.name);
    const held = o.status === "held";
    return (
      <li className={held ? "change-op held" : "change-op"}>
        <div className="op-top">
          <span className="op-name" title={from}>{o.name}</span>
          <span className="op-kind">{held ? "Not finished" : image ? "Optimized" : "Compressed"}</span>
          <span className="op-result">{RESULT_WORD[o.status] ?? o.status}</span>
        </div>
        <div className="op-path small">
          <span title={from}>{midTrim(from, 70)}</span>
          {to && <> <span aria-hidden="true">→</span><span className="sr-only">to</span> <span title={to}>{to.split("/").pop()}</span></>}
          {o.size != null && <span className="op-size"> · {formatSize(o.size)}{o.newSize != null ? <> <span aria-hidden="true">→</span><span className="sr-only">to</span> {formatSize(o.newSize)}</> : null}</span>}
        </div>
        {quality && quality.passed && o.status === "done" && (
          <div className="op-check small" title={`Checked before the swap: ${qualityDetail(quality)}`}>{qualityKept(quality)}</div>
        )}
        {held && (
          <div className="op-held small">
            This file was not finished, and its original is not lost: it is whole in quarantine.
            {o.can_revert ? " Restore this file moves it back to where it was." : ""}
          </div>
        )}
        {o.error && <div className="op-reason small">{held ? "What happened: " : ""}{o.error}</div>}
        {o.can_revert && o.action && !asking && (
          <button type="button" className={held ? "btn-primary" : "btn"} disabled={busy} onClick={() => (ask ? setAsking(true) : onRun(`/history/ops/${o.id}/revert`))}>
            {o.action}
          </button>
        )}
        {asking && (
          <div className="confirm" role="alertdialog" aria-label={`Restore the original of ${o.name}`}>
            <span>
              Restore the original of {o.name}?{" "}
              {held ? "It moves back from quarantine to where it was. Nothing is overwritten."
                : `The ${image ? "optimized" : "compressed"} file is removed and the original comes back from quarantine.`}
            </span>
            <button type="button" className="btn-primary" disabled={busy} onClick={() => { setAsking(false); onRun(`/history/ops/${o.id}/revert`); }}>
              Restore this file
            </button>
            <button type="button" className="btn" onClick={() => setAsking(false)}>Cancel</button>
          </div>
        )}
      </li>
    );
  }
  return (
    <li className="change-op">
      <div className="op-top">
        <span className="op-name" title={from || to}>{o.name}</span>
        <span className="op-kind">{OP_WORD[o.op] ?? o.op}</span>
        <span className="op-result">{RESULT_WORD[o.status] ?? o.status}</span>
      </div>
      <div className="op-path small">
        {from && <span title={from}>{midTrim(from, 70)}</span>}
        {from && to && <> <span aria-hidden="true">→</span><span className="sr-only">to</span> </>}
        {to && <span title={to}>{midTrim(to, 70)}</span>}
        {o.size != null && <span className="op-size"> · {formatSize(o.size)}</span>}
      </div>
      {o.error && <div className="op-reason small">{o.error}</div>}
      {o.can_revert && o.action && (
        <button type="button" className="btn" disabled={busy} onClick={() => onRun(`/history/ops/${o.id}/revert`)}>
          {o.action}
        </button>
      )}
    </li>
  );
}
