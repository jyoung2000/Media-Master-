import { QuarantineSwitch } from "../components/QuarantineSwitch";
import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent as ReactKeyboardEvent } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, keys, type CompressStatus, type Libraries, type SizesView } from "../lib/api";
import {
  errorWords, exportBackup, historyPath, jobEnded, quarantineSummaryKey, seedJob, uploadBackup, useJob,
  backupDownloadPath, type HChange, type HChangeDetail, type HistoryList, type Job, type QuarantineSummary,
} from "../lib/api_history_settings";
import { formatSize, midTrim, relativeTime, exactTime } from "../lib/format";
import { useSaySo } from "../components/SaySo";
import { ConfirmDialog } from "../components/ConfirmDialog";
import { ContextMenu, type MenuEntry, type MenuPos } from "../components/ContextMenu";
import HistoryPane, { countWords, triggerWords } from "../components/HistoryPane";
import { changeWords } from "../components/compress/historyCompress";
import { ImportPreview } from "../components/ImportPreview";
import "../styles_history_settings.css";

/** UI_SPEC v4 §8: the History tab. Its own header (Export backup, Import backup), the banner, the
 * list with its filters, and the pane of the change that is open. Routes: `?kind=`, `?file=`,
 * `?folder=`, `?q=`. */
const KINDS: { value: string; label: string }[] = [
  { value: "", label: "All" },
  { value: "sort,undo", label: "Sorts" },
  { value: "rename", label: "Renames" },
  { value: "remove,duplicates,cleanup", label: "Removals" },
  { value: "restore,revert", label: "Restores" },
  { value: "compress", label: "Compress" },
  { value: "import", label: "Imports" },
  { value: "settings,locks", label: "Settings and locks" },
  { value: "external,connection", label: "Sonarr and Radarr" },
];
const PAGE = 50;

export default function History() {
  const [params, setParams] = useSearchParams();
  const kind = params.get("kind") ?? "";
  const file = params.get("file") ?? "";
  const folder = params.get("folder") ?? "";
  const q = params.get("q") ?? "";
  const [search, setSearch] = useState(q);
  const revertibleOnly = params.get("revertible") === "true";
  const [offset, setOffset] = useState(0);
  const [selected, setSelected] = useState<number | null>(null);
  const qc = useQueryClient();
  const saySo = useSaySo();

  // The History tab and Undo shortcut also change filters while this screen is open.
  useEffect(() => {
    setSearch(q);
    setOffset(0);
    setSelected(null);
  }, [kind, file, folder, q, revertibleOnly]);

  const list = useQuery({
    queryKey: [...keys.history, kind, file, folder, q, revertibleOnly, offset],
    queryFn: () => api<HistoryList>(historyPath({ kind, file, folder, q, revertible: revertibleOnly, limit: PAGE, offset })),
  });
  const summary = useQuery({ queryKey: quarantineSummaryKey, queryFn: () => api<QuarantineSummary>("/quarantine/summary") });
  // the originals of compressed files and optimized images (UI_SPEC v4 §8.1): counted on the Files compress view
  const compressed = useQuery({ queryKey: keys.compressStatus, queryFn: () => api<CompressStatus>("/compress/status") });
  const originals = compressed.data?.totals
    ? {
        files: (compressed.data.totals.video.reclaimable_files + compressed.data.totals.video.held_files)
          + (compressed.data.totals.image.reclaimable_files + compressed.data.totals.image.held_files),
        bytes: (compressed.data.totals.video.reclaimable_bytes + compressed.data.totals.video.held_bytes)
          + (compressed.data.totals.image.reclaimable_bytes + compressed.data.totals.image.held_bytes),
      }
    : null;

  const setFilter = (name: string, value: string) => {
    const next = new URLSearchParams(params);
    if (value) next.set(name, value);
    else next.delete(name);
    setParams(next, { replace: true });
  };

  const onSearch = (e: FormEvent) => {
    e.preventDefault();
    setFilter("q", search.trim());
  };

  // Jobs started from this page: the change's run, the export, the import's plan and apply.
  const [jobId, setJobId] = useState<number | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  // the files a run refused, with the reason and, when the file cannot be told apart, its candidates
  const [refusedNow, setRefusedNow] = useState<Refused[]>([]);
  const jobNow = useJob(jobId);
  const watched = useRef<number | null>(null);
  useEffect(() => {
    if (jobNow && jobEnded(jobNow) && watched.current !== jobNow.id) {
      watched.current = jobNow.id;
      setMessage(summaryWords(jobNow));
      setRefusedNow(refusedOf(jobNow));
    }
  }, [jobNow]);

  const trackJob = (job: Job) => {
    seedJob(qc, job);
    setJobId(job.id);
    setError(null);
    setRefusedNow([]);
    setMessage(`${job.title ?? "Working"}… Progress is in the activity bar.`);
  };

  // Show history (UI_SPEC v4 §8): the tab filters to the change's file or files (`?file=` takes a comma list).
  const showFilesOf = async (c: HChange) => {
    setError(null);
    try {
      const d = await api<HChangeDetail>(`/history/${c.id}?limit=200&offset=0`);
      const uids = [...new Set(d.ops.map((o) => o.uid).filter((u): u is string => !!u))];
      if (uids.length === 0) { setError("This change has no file to show its history for."); return; }
      setFilter("file", uids.join(","));
    } catch (e) {
      setError(errorWords(e));
    }
  };

  // The user picks the candidate of a file that cannot be told apart (plan §5.8): its restore, with the pick.
  const pickCandidate = async (opId: number, candidate: string) => {
    setError(null);
    try {
      const r = await saySo<{ job?: Job }>(`/history/ops/${opId}/restore?async=true`, { mode: "original", pick: { [String(opId)]: candidate } });
      if (r?.job) trackJob(r.job);
    } catch (e) {
      setError(errorWords(e));
    }
  };

  // Revert or Restore a change.
  const [askChange, setAskChange] = useState<HChange | null>(null);
  // the menu of a change: a right click, Shift+F10 or the menu key on its row (UI_SPEC v4 §8)
  const [rowMenu, setRowMenu] = useState<{ c: HChange; at: MenuPos } | null>(null);
  const [busy, setBusy] = useState(false);
  const act = async (c: HChange) => {
    setBusy(true);
    setError(null);
    try {
      const r = await saySo<{ job?: Job }>(`/history/${c.id}/revert?async=true`);
      if (r?.job) trackJob(r.job);
    } catch (e) {
      setError(errorWords(e));
    } finally {
      setBusy(false);
    }
  };

  // Export backup (a confirmation, then a job; the download link is the job's).
  const [askExport, setAskExport] = useState(false);
  const exportNow = async () => {
    setBusy(true);
    setError(null);
    setAskExport(false);
    try {
      const r = await exportBackup();
      trackJob(r.job);
    } catch (e) {
      setError(errorWords(e));
    } finally {
      setBusy(false);
    }
  };
  // "Scan first" (UI_SPEC v4 §8): each library folder is scanned; the export is not started
  const scanFirst = async (paths: string[]) => {
    setAskExport(false);
    setError(null);
    try {
      await Promise.all(paths.map((path) => api("/items/scan?wait=false", {
        method: "POST", body: JSON.stringify({ selection: { folder: path } }),
      })));
      setMessage(paths.length ? `Scanning ${paths.length} ${paths.length === 1 ? "folder" : "folders"} first. Export the backup when the scan is done.` : "There are no library folders to scan.");
    } catch (e) {
      setError(errorWords(e));
    }
  };

  // Import backup: the file goes up as the raw body; the plan is the preview.
  const fileInput = useRef<HTMLInputElement>(null);
  const [uploading, setUploading] = useState(false);
  const [importOpen, setImportOpen] = useState<{ uploadJobId: number } | null>(null);
  const onFile = async (f: File | undefined) => {
    if (!f) return;
    setUploading(true);
    setError(null);
    try {
      const r = await uploadBackup(f);
      seedJob(qc, r.job);
      setImportOpen({ uploadJobId: r.job.id });
    } catch (e) {
      setError(errorWords(e));
    } finally {
      setUploading(false);
      if (fileInput.current) fileInput.current.value = "";
    }
  };

  const items = list.data?.items ?? [];
  const selectedChange = items.find((c) => c.id === selected) ?? null;
  const total = list.data?.total ?? 0;
  // One wakeup at the next visible deadline, no polling or background history scans.
  useEffect(() => {
    if (!list.data) return;
    if (offset && offset >= list.data.total) {
      setOffset(Math.max(0, offset - PAGE));
      return;
    }
    const next = Math.min(...list.data.items.map((c) => c.rollback_until ? Date.parse(c.rollback_until) : Infinity));
    if (!Number.isFinite(next)) return;
    const timer = window.setTimeout(() => void qc.invalidateQueries({ queryKey: keys.history }),
      Math.max(1000, next - Date.now() + 500));
    return () => window.clearTimeout(timer);
  }, [list.data, offset, qc]);
  const label = KINDS.find((k) => k.value === kind)?.label ?? "All";
  const shown = revertibleOnly ? items.filter((c) => c.revertible) : items;
  const filtered = !!(kind || file || folder || q || revertibleOnly);

  return (
    <div className="hs-page history-page">
      <div className="hs-head">
        <div>
          <h1>History</h1>
          <p className="hs-muted">A permanent record of library changes and requests.</p>
        </div>
        <div className="hs-head-actions">
          <QuarantineSwitch />
          <button type="button" className="btn" disabled={busy || !!uploading} onClick={() => setAskExport(true)}>Export backup</button>
          <button type="button" className="btn" disabled={uploading} onClick={() => fileInput.current?.click()}>
            {uploading ? "Reading the backup…" : "Import backup"}
          </button>
          <input ref={fileInput} type="file" accept=".mmbackup,application/octet-stream" className="sr-only"
            aria-label="Backup file to import" tabIndex={-1} onChange={(e) => void onFile(e.target.files?.[0])} />
        </div>
      </div>

      <div className="hs-banner">
        <p><strong>{revertibleOnly ? "Available to undo" : "Undo changes"}</strong> · {list.data?.rollback_days ?? 7} days from completion</p>
        <p className="hs-muted">{revertibleOnly
          ? "Search by name or path, then choose Revert or Restore. Clear the filter to see all changes."
          : "Permanent deletions and requests sent to Sonarr or Radarr cannot be undone here."}</p>
        {summary.data && summary.data.files > 0 ? (
          <p>
            In quarantine: {summary.data.files} {summary.data.files === 1 ? "file" : "files"}, {formatSize(summary.data.bytes)}
            {summary.data.folders.length > 0 && <> in <span title={summary.data.folders.join(", ")}>{summary.data.folders.map(lastParts).join(", ")}</span></>}.
            {" "}<Link to="/settings#quarantine">Clear old files from quarantine</Link>
          </p>
        ) : (
          <p className="hs-muted">In quarantine: 0 files, 0 B.</p>
        )}
        {originals && originals.files > 0 && (
          <p className="hs-muted">
            Originals of compressed videos and optimized images are not in this count: they are counted on the{" "}
            <Link to="/?view=compress&kind=video">Compress screen</Link> ({originals.files} {originals.files === 1 ? "original" : "originals"}, {formatSize(originals.bytes)} now).
          </p>
        )}
      </div>

      {(message || error || jobNow) && (
        <div className="hs-status" role="status" aria-live="polite">
          {error && <p className="hs-error" role="alert">{error}</p>}
          {message && <p>{message}</p>}
          {refusedNow.length > 0 && (
            <ul className="hs-refused" aria-label="Refused files">
              {refusedNow.slice(0, 10).map((r, i) => (
                <li key={`${r.path}-${i}`}>
                  <span title={r.path}>{midTrim(r.path, 80)}</span>: {r.reason}
                  {r.candidates && r.candidates.length > 0 && r.op_id != null && (
                    <ul className="hs-plain">
                      {r.candidates.map((c) => (
                        <li key={c}>
                          <button type="button" className="hs-link" disabled={busy}
                            onClick={() => void pickCandidate(r.op_id as number, c)}>
                            Restore this one: <span title={c}>{midTrim(c, 70)}</span>
                          </button>
                        </li>
                      ))}
                    </ul>
                  )}
                </li>
              ))}
            </ul>
          )}
          {jobNow?.status === "done" && jobNow.kind === "backup_export" && (
            <p><a className="hs-link" href={backupDownloadPath(jobNow.id)} download>Download the backup</a></p>
          )}
        </div>
      )}

      <form className="hs-filters" role="search" onSubmit={onSearch}>
        <label className="hs-field">
          <span className="sr-only">Kind of change</span>
          <select value={kind} onChange={(e) => setFilter("kind", e.target.value)} aria-label="Kind of change">
            {KINDS.map((k) => <option key={k.label} value={k.value}>{k.label}</option>)}
          </select>
        </label>
        <label className="hs-check">
          <input type="checkbox" className="sr-only" checked={revertibleOnly} onChange={(e) => { setFilter("revertible", e.target.checked ? "true" : ""); }} />
          <span className="hs-box" aria-hidden="true" />
          Can be reverted
        </label>
        <label className="hs-field hs-grow">
          <span className="sr-only">Search by file name or path</span>
          <input type="search" value={search} placeholder="Search by file name or path"
            onChange={(e) => setSearch(e.target.value)} />
        </label>
        <button type="submit" className="btn">Search</button>
      </form>
      {(file || folder) && (
        <div className="hs-chips" aria-label="Filters">
          {file && <span className="hs-chip-filter">File history <button type="button" className="btn" onClick={() => setFilter("file", "")}>Clear</button></span>}
          {folder && <span className="hs-chip-filter" title={folder}>Folder {midTrim(folder, 60)} <button type="button" className="btn" onClick={() => setFilter("folder", "")}>Clear</button></span>}
        </div>
      )}
      {label !== "All" && <p className="hs-muted">Kind: {label}</p>}

      <div className={selectedChange ? "hs-body with-pane" : "hs-body"}>
        <div className="hs-list-wrap">
          {list.isPending ? (
            <p className="hs-muted">Loading the history…</p>
          ) : list.isError ? (
            <p className="hs-error" role="alert">{errorWords(list.error)}</p>
          ) : shown.length === 0 ? (
            <div className="hs-empty">
              {filtered && kind === "compress" && !q && !file && !folder ? (
                <p>Nothing has been compressed yet. Compressed videos and optimized images will show up here.</p>
              ) : revertibleOnly && !q && !kind && !file && !folder ? (
                <p>No changes are available to undo from the last 7 days.</p>
              ) : filtered ? <p>No change matches these filters.</p> : (
                <p>Nothing has changed yet. Sorted files, renames and removed duplicates will show up here.</p>
              )}
              {filtered && <button type="button" className="btn" onClick={() => setParams({}, { replace: true })}>Clear filters</button>}
            </div>
          ) : (
            <ol className="hs-rows" aria-label={`Changes, ${total} in all`}>
              {shown.map((c) => (
                <li key={c.id} className={c.id === selected ? "hs-row selected" : "hs-row"}
                  onContextMenu={(e) => { e.preventDefault(); setRowMenu({ c, at: { x: e.clientX, y: e.clientY, from: null } }); }}>
                  <button type="button" id={`hs-row-${c.id}`} className="hs-row-main" aria-pressed={c.id === selected}
                    onClick={() => {
                      setSelected(c.id === selected ? null : c.id);
                      if (window.matchMedia("(max-width: 899px)").matches) {
                        requestAnimationFrame(() => document.getElementById("hs-pane-title")?.scrollIntoView({ block: "start" }));
                      }
                    }}
                    onKeyDown={(e) => {
                      const i = shown.findIndex((x) => x.id === c.id);
                      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
                        e.preventDefault();
                        const next = shown[Math.min(shown.length - 1, Math.max(0, i + (e.key === "ArrowDown" ? 1 : -1)))];
                        setSelected(next.id);
                        document.getElementById(`hs-row-${next.id}`)?.focus();
                      } else if ((e.key === "F10" && e.shiftKey) || e.key === "ContextMenu") {
                        e.preventDefault();
                        setRowMenu({ c, at: { x: 0, y: 0, from: e.currentTarget } });
                      }
                    }}>
                    <span className="hs-row-title">{c.title}</span>
                    <span className="hs-muted" title={exactTime(c.created_at)}>
                      {relativeTime(c.created_at)} · {triggerWords(c.trigger)} · {changeWords(c)}
                    </span>
                  </button>
                  <span className={`hs-chip hs-chip-${chipTone(c)}`}>{chipWords(c)}</span>
                  {c.revertible && (
                    <button type="button" className="btn" disabled={busy} onClick={() => setAskChange(c)}>
                      {c.revert_label}
                    </button>
                  )}
                </li>
              ))}
            </ol>
          )}
          {list.data && total > PAGE && (
            <nav className="hs-actions" aria-label="Change pages">
              <button type="button" className="btn" disabled={!offset} onClick={() => setOffset(offset - PAGE)}>Previous</button>
              <span className="hs-muted">{offset + 1}–{offset + items.length} of {total}</span>
              <button type="button" className="btn" disabled={offset + PAGE >= total} onClick={() => setOffset(offset + PAGE)}>Next</button>
            </nav>
          )}
        </div>
        {selectedChange && (
          <HistoryPane key={selectedChange.id} change={selectedChange} onJob={(id) => setJobId(id)} fileView={!!file}
            onShowFile={(uid) => setFilter("file", uid)} />
        )}
      </div>

      {rowMenu && (
        <ContextMenu
          label="Change"
          at={rowMenu.at}
          onClose={() => setRowMenu(null)}
          entries={[
            ...(rowMenu.c.revertible && rowMenu.c.revert_label !== "Restore" ? [{ id: "revert", label: "Revert", onSelect: () => setAskChange(rowMenu.c) }] : []),
            ...(rowMenu.c.revertible && rowMenu.c.revert_label === "Restore" ? [{ id: "restore", label: "Restore", onSelect: () => setAskChange(rowMenu.c) }] : []),
            { id: "history", label: "Show history", onSelect: () => showFilesOf(rowMenu.c) },
          ] as MenuEntry[]}
        />
      )}
      {askChange && (
        <ConfirmDialog
          title={askChange.revert_label === "Restore" ? "Restore this change?" : "Revert this change?"}
          confirm={askChange.revert_label} cancel="Cancel" busy={busy}
          onCancel={() => setAskChange(null)}
          onConfirm={() => {
            const c = askChange;
            setAskChange(null);
            void act(c);
          }}>
          <p>Reverse “{askChange.title}” ({countWords(askChange.counts)})? Conflicts will be skipped.</p>
        </ConfirmDialog>
      )}
      {askExport && (
        <ExportDialog busy={busy} onExport={() => void exportNow()} onScan={scanFirst}
          onCancel={() => setAskExport(false)} />
      )}
      {importOpen && (
        <ImportPreview uploadJobId={importOpen.uploadJobId} onClose={() => setImportOpen(null)}
          onStarted={(job) => { setImportOpen(null); trackJob(job); }} />
      )}
    </div>
  );
}

type Refused = { path: string; reason: string; op_id?: number; candidates?: string[] };
const LIBRARIES: [keyof Pick<Libraries, "movie" | "tv" | "anime" | "mixed" | "new">, string][] = [
  ["movie", "Movies"], ["tv", "TV"], ["anime", "Anime"], ["mixed", "Mixed"], ["new", "New files"],
];

/** UI_SPEC v4 §8: "put back N, restored N, refused N", or the job's own words when it did not finish. */
export function summaryWords(j: Job): string {
  const title = j.title ?? "The change";
  if (j.status !== "done") return j.reason ?? `${title} did not finish.`;
  const r = (j.result ?? {}) as Record<string, unknown>;
  const num = (k: string) => (typeof r[k] === "number" ? (r[k] as number) : 0);
  const refused = Array.isArray(r.refused) ? r.refused.length : num("refused_count");
  return `${title}: put back ${num("put_back")}, restored ${num("restored") || num("done")}, refused ${refused}.`;
}

/** The folder's last two parts (`data/.mediamaster-trash`): the name stays on the screen; the full path is on hover. */
function lastParts(path: string): string {
  return path.split(/[\\/]/).filter(Boolean).slice(-2).join("/");
}

function refusedOf(j: Job): Refused[] {
  const r = (j.result ?? {}) as Record<string, unknown>;
  return Array.isArray(r.refused) ? (r.refused as Refused[]) : [];
}

/** When each library was last checked: the oldest check of its folders, or "not checked yet". */
function checkedWords(libs: Libraries | undefined, sizes: SizesView | undefined, cat: keyof Pick<Libraries, "movie" | "tv" | "anime" | "mixed" | "new">): string {
  const folders = libs?.[cat] ?? [];
  if (!folders.length) return "no folder";
  const checked = folders.map((f) => sizes?.rows.find((x) => x.scope === "folder" && x.key === f.key)?.checked_at ?? null);
  if (checked.some((c) => !c)) return "not checked yet for every folder";
  const oldest = checked.reduce((a, b) => (new Date(a as string) < new Date(b as string) ? a : b));
  return relativeTime(oldest);
}

function ExportDialog({ busy, onExport, onScan, onCancel }: {
  busy: boolean;
  onExport: () => void;
  onScan: (paths: string[]) => void;
  onCancel: () => void;
}) {
  const libs = useQuery({ queryKey: keys.libraries, queryFn: () => api<Libraries>("/libraries") });
  const sizes = useQuery({ queryKey: keys.sizes, queryFn: () => api<SizesView>("/sizes") });
  const paths = LIBRARIES.flatMap(([cat]) => (libs.data?.[cat] ?? []).map((f) => f.path));
  const onKey = (e: ReactKeyboardEvent) => {
    if (e.key === "Escape") { e.stopPropagation(); onCancel(); }
  };
  return (
    <div className="dialog-backdrop">
      <div className="dialog confirm-dialog" role="alertdialog" aria-modal="true" aria-labelledby="exp-t" aria-describedby="exp-d" onKeyDown={onKey}>
        <h2 id="exp-t">Export a backup?</h2>
        <div id="exp-d" className="confirm-text">
          <p>Export a backup of how your content is organized? It holds names, folders, matches and rules. No media.</p>
          <p className="hs-muted">
            Last checked: {LIBRARIES.map(([cat, label]) => `${label}, ${checkedWords(libs.data, sizes.data, cat)}`).join(". ")}.
            {" "}A backup made from folders not checked since they changed may miss files.
          </p>
        </div>
        <div className="dialog-actions">
          <button type="button" className="btn-primary" disabled={busy} autoFocus onClick={onExport}>Export backup</button>
          <button type="button" className="btn" disabled={busy || libs.isPending} onClick={() => onScan(paths)}>Scan first</button>
          <button type="button" className="btn" disabled={busy} onClick={onCancel}>Cancel</button>
        </div>
      </div>
    </div>
  );
}

function chipWords(c: HChange): string {
  if (c.superseded) return "Superseded";
  if (c.reverted_at) return "Reverted";
  if (c.kind === "external") return "Sent";
  if (c.kind === "connection") return "Recorded";
  if (c.permanent) return "Deleted permanently";
  if (!c.revertible && c.kind === "compress" && /cleared|purged/i.test(c.why_not ?? "")) return "Originals cleared";
  if (!c.revertible && c.why_not && /too old|window|outside/i.test(c.why_not)) return "Rollback expired";
  if (c.status === "failed") return "Failed";
  if (c.status === "partial") return "Partly done";
  if (c.status === "running") return "Running";
  return "Done";
}

function chipTone(c: HChange): string {
  const w = chipWords(c);
  if (w === "Failed") return "problem";
  if (w === "Partly done") return "needs";
  if (w === "Done") return "sorted";
  return "waiting";
}
