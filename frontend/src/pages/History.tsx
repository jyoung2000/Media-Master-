import { useEffect, useRef, useState, type FormEvent } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, keys } from "../lib/api";
import {
  errorWords, exportBackup, historyPath, jobEnded, quarantineSummaryKey, seedJob, uploadBackup, useJob,
  backupDownloadPath, type HChange, type HistoryList, type Job, type QuarantineSummary,
} from "../lib/api_history_settings";
import { formatSize, midTrim, relativeTime, exactTime } from "../lib/format";
import { useSaySo } from "../components/SaySo";
import { ConfirmDialog } from "../components/ConfirmDialog";
import { ContextMenu, type MenuEntry, type MenuPos } from "../components/ContextMenu";
import HistoryPane, { countWords, triggerWords } from "../components/HistoryPane";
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
];
const PAGE = 50;

export default function History() {
  const [params, setParams] = useSearchParams();
  const kind = params.get("kind") ?? "";
  const file = params.get("file") ?? "";
  const folder = params.get("folder") ?? "";
  const q = params.get("q") ?? "";
  const [search, setSearch] = useState(q);
  const [revertibleOnly, setRevertibleOnly] = useState(false);
  const [limit, setLimit] = useState(PAGE);
  const [selected, setSelected] = useState<number | null>(null);
  const qc = useQueryClient();
  const saySo = useSaySo();

  const list = useQuery({
    queryKey: [...keys.history, kind, file, folder, q, revertibleOnly, limit],
    queryFn: () => api<HistoryList>(historyPath({ kind, file, folder, q, revertible: revertibleOnly, limit })),
    placeholderData: (prev) => prev,
  });
  const summary = useQuery({ queryKey: quarantineSummaryKey, queryFn: () => api<QuarantineSummary>("/quarantine/summary") });

  const setFilter = (name: string, value: string) => {
    const next = new URLSearchParams(params);
    if (value) next.set(name, value);
    else next.delete(name);
    setParams(next, { replace: true });
    setLimit(PAGE);
  };

  const onSearch = (e: FormEvent) => {
    e.preventDefault();
    setFilter("q", search.trim());
  };

  // Jobs started from this page: the change's run, the export, the import's plan and apply.
  const [jobId, setJobId] = useState<number | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const jobNow = useJob(jobId);
  const watched = useRef<number | null>(null);
  useEffect(() => {
    if (jobNow && jobEnded(jobNow) && watched.current !== jobNow.id) {
      watched.current = jobNow.id;
      setMessage(jobNow.status === "done" ? `${jobNow.title ?? "The change"} is done.` : jobNow.reason ?? `${jobNow.title ?? "The change"} did not finish.`);
    }
  }, [jobNow]);

  const trackJob = (job: Job) => {
    seedJob(qc, job);
    setJobId(job.id);
    setError(null);
    setMessage(`${job.title ?? "Working"}… Progress is in the activity bar.`);
  };

  // Revert or Restore a change (through the preview when preview mode is on).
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
  const keep = list.data?.keep ?? 10;
  const label = KINDS.find((k) => k.value === kind)?.label ?? "All";
  const shown = revertibleOnly ? items.filter((c) => c.revertible) : items;
  const filtered = !!(kind || file || folder || q || revertibleOnly);

  return (
    <div className="hs-page history-page">
      <div className="hs-head">
        <div>
          <h1>History</h1>
          <p className="hs-muted">Every change mediaMaster has made to your files, newest first.</p>
        </div>
        <div className="hs-head-actions">
          <button type="button" className="btn" disabled={busy || !!uploading} onClick={() => setAskExport(true)}>Export backup</button>
          <button type="button" className="btn" disabled={uploading} onClick={() => fileInput.current?.click()}>
            {uploading ? "Reading the backup…" : "Import backup"}
          </button>
          <input ref={fileInput} type="file" accept=".mmbackup,application/octet-stream" className="sr-only"
            aria-label="Backup file to import" tabIndex={-1} onChange={(e) => void onFile(e.target.files?.[0])} />
        </div>
      </div>

      <div className="hs-banner">
        <p>You can revert your last {keep} changes.</p>
        {summary.data && summary.data.files > 0 ? (
          <p>
            In quarantine: {summary.data.files} {summary.data.files === 1 ? "file" : "files"}, {formatSize(summary.data.bytes)}
            {summary.data.folders.length > 0 && <> in <span title={summary.data.folders.join(", ")}>{summary.data.folders.map((f) => midTrim(f, 48)).join(", ")}</span></>}.
            {" "}<Link to="/settings#quarantine">Clear old files from quarantine</Link>
          </p>
        ) : (
          <p className="hs-muted">Nothing is in quarantine.</p>
        )}
      </div>

      {(message || error || jobNow) && (
        <div className="hs-status" role="status" aria-live="polite">
          {error && <p className="hs-error" role="alert">{error}</p>}
          {message && <p>{message}</p>}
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
          <input type="checkbox" checked={revertibleOnly} onChange={(e) => setRevertibleOnly(e.target.checked)} />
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
              {filtered ? <p>No change matches these filters.</p> : (
                <p>Nothing has changed yet. Sorted files, renames and removed duplicates will show up here.</p>
              )}
              {filtered && <button type="button" className="btn" onClick={() => { setSearch(""); setRevertibleOnly(false); setParams(new URLSearchParams(), { replace: true }); }}>Clear filters</button>}
            </div>
          ) : (
            <ol className="hs-rows" aria-label={`Changes, ${total} in all`}>
              {shown.map((c) => (
                <li key={c.id} className={c.id === selected ? "hs-row selected" : "hs-row"}
                  onContextMenu={(e) => { e.preventDefault(); setRowMenu({ c, at: { x: e.clientX, y: e.clientY, from: null } }); }}>
                  <button type="button" id={`hs-row-${c.id}`} className="hs-row-main" aria-pressed={c.id === selected}
                    onClick={() => setSelected(c.id)}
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
                      {relativeTime(c.created_at)} · {triggerWords(c.trigger)} · {countWords(c.counts)}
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
          {list.data && items.length < total && (
            <button type="button" className="btn hs-more" onClick={() => setLimit(limit + PAGE)}>
              Show more changes ({items.length} of {total})
            </button>
          )}
        </div>
        {selectedChange && (
          <HistoryPane change={selectedChange} onJob={(id) => setJobId(id)}
            onShowFile={(uid) => setFilter("file", uid)} />
        )}
      </div>

      {rowMenu && (
        <ContextMenu
          label="Change"
          at={rowMenu.at}
          onClose={() => setRowMenu(null)}
          entries={[
            ...(rowMenu.c.revertible ? [{ id: "revert", label: rowMenu.c.revert_label || "Revert", onSelect: () => setAskChange(rowMenu.c) }] : []),
            { id: "details", label: "Show details", onSelect: () => setSelected(rowMenu.c.id) },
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
          <p>{askChange.title}: {countWords(askChange.counts)}. Nothing is overwritten.</p>
        </ConfirmDialog>
      )}
      {askExport && (
        <ConfirmDialog title="Export a backup?" confirm="Export backup" cancel="Cancel" busy={busy}
          onCancel={() => setAskExport(false)} onConfirm={() => void exportNow()}>
          <p>Export a backup of how your content is organized? It holds names, folders, matches and rules. No media.</p>
        </ConfirmDialog>
      )}
      {importOpen && (
        <ImportPreview uploadJobId={importOpen.uploadJobId} onClose={() => setImportOpen(null)}
          onStarted={(job) => { setImportOpen(null); trackJob(job); }} />
      )}
    </div>
  );
}

function chipWords(c: HChange): string {
  if (c.superseded) return "Superseded";
  if (c.reverted_at) return "Reverted";
  if (c.permanent) return "Deleted permanently";
  if (!c.revertible && c.kind === "compress" && /cleared|purged/i.test(c.why_not ?? "")) return "Originals cleared";
  if (!c.revertible && c.why_not && /too old|window|outside/i.test(c.why_not)) return "Too old to revert";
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
