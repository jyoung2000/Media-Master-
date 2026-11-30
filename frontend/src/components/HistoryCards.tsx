import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, keys, type PublicSettings } from "../lib/api";
import { errorWords, quarantineSummaryKey, seedJob, useJob, type Job, type QuarantineSummary } from "../lib/api_history_settings";
import { formatSize, midTrim } from "../lib/format";
import { useCard, type CardReg } from "../lib/saveRegistry";
import { useSaySo } from "./SaySo";
import { ConfirmDialog } from "./ConfirmDialog";

/** UI_SPEC v4 §4: the History card (how many changes can be undone) and the Quarantine card
 * (on or off, days to keep, what is there now, Clear old files). Both join the page's Save. */

/** The server keeps 1 to 50 (settings_store and the route); UI_SPEC v4 says 1 to 100. */
const HISTORY_MAX = 50;

export function HistoryCard({ reg }: { reg?: CardReg }) {
  const qc = useQueryClient();
  const settings = useQuery({ queryKey: keys.settings, queryFn: () => api<PublicSettings>("/settings") });
  const [edited, setEdited] = useState<number | null>(null);
  const saved = settings.data?.history_keep ?? 10;
  const value = edited ?? saved;
  const dirty = edited !== null && edited !== saved;
  useCard(reg, "history", dirty, async () => {
    const s = await api<PublicSettings>("/settings", { method: "PATCH", body: JSON.stringify({ history_keep: value }) });
    qc.setQueryData(keys.settings, s);
    setEdited(null);
    qc.invalidateQueries({ queryKey: keys.history });
  });
  return (
    <section className="mm-card" aria-labelledby="h-history" id="history">
      <div>
        <h2 id="h-history">History</h2>
        <p className="mm-muted">Every change mediaMaster makes is listed on the History page.</p>
      </div>
      <div className="mm-key">
        <label htmlFor="history-keep" className="mm-label">How many recent changes you can undo</label>
        <div className="mm-help" id="history-keep-help">
          A later move or rename of a file does not stop an earlier change from being restored. Older changes stay listed. (1 to {HISTORY_MAX})
        </div>
        <input id="history-keep" className="mm-select hs-num" type="number" min={1} max={HISTORY_MAX} value={value}
          aria-describedby="history-keep-help" disabled={!settings.data}
          onChange={(e) => setEdited(Math.max(1, Math.min(HISTORY_MAX, Number(e.target.value) || 10)))} />
      </div>
    </section>
  );
}

export function QuarantineCard({ reg }: { reg?: CardReg }) {
  const qc = useQueryClient();
  const settings = useQuery({ queryKey: keys.settings, queryFn: () => api<PublicSettings>("/settings") });
  const summary = useQuery({ queryKey: quarantineSummaryKey, queryFn: () => api<QuarantineSummary>("/quarantine/summary") });
  const [edited, setEdited] = useState<{ on: boolean; days: number } | null>(null);
  const [askOff, setAskOff] = useState(false);
  const saved = {
    on: settings.data?.duplicate_trash !== false,
    days: settings.data?.duplicate_trash_days ?? 30,
  };
  const form = edited ?? saved;
  const dirty = edited !== null && (edited.on !== saved.on || edited.days !== saved.days);
  useCard(reg, "quarantine", dirty, async () => {
    const s = await api<PublicSettings>("/settings", {
      method: "PATCH",
      body: JSON.stringify({ duplicate_trash: form.on, duplicate_trash_days: form.days }),
    });
    qc.setQueryData(keys.settings, s);
    setEdited(null);
    qc.invalidateQueries({ queryKey: quarantineSummaryKey });
  });

  const saySo = useSaySo();
  const [askClear, setAskClear] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [jobId, setJobId] = useState<number | null>(null);
  const job = useJob(jobId);

  const clear = async () => {
    setBusy(true);
    setError(null);
    try {
      const r = await saySo<{ job?: Job }>("/quarantine/cleanup?async=true");
      if (r?.job) {
        seedJob(qc, r.job);
        setJobId(r.job.id);
      }
    } catch (e) {
      setError(errorWords(e));
    } finally {
      setBusy(false);
    }
  };

  const s = summary.data;
  return (
    <section className="mm-card" aria-labelledby="h-quarantine" id="quarantine">
      <div>
        <h2 id="h-quarantine">Quarantine</h2>
        <p className="mm-muted">Removed duplicates and deleted files wait here before they're gone for good.</p>
      </div>
      <div className="mm-toggle-row">
        <span className="mm-src-text">
          <span className="mm-src-name">Quarantine</span>
          <span className="mm-note">Removed duplicates go to quarantine first, so you can restore them. They wait in a .mediamaster-trash folder next to your library folders.</span>
        </span>
        <button type="button" className={form.on ? "mm-switch on" : "mm-switch"} aria-pressed={form.on}
          aria-label="Quarantine" disabled={!settings.data}
          onClick={() => (form.on ? setAskOff(true) : setEdited({ ...form, on: true }))}>
          {form.on ? "On" : "Off"}
        </button>
      </div>
      {form.on && (
        <div className="mm-key">
          <label htmlFor="trash-days" className="mm-label">Keep for (days)</label>
          <div className="mm-help" id="trash-days-help">Duplicates and deleted files, kept at least this many days. (1 to 365)</div>
          <input id="trash-days" className="mm-select hs-num" type="number" min={1} max={365} value={form.days}
            aria-describedby="trash-days-help"
            onChange={(e) => setEdited({ ...form, days: Math.max(1, Math.min(365, Number(e.target.value) || 30)) })} />
        </div>
      )}
      <div className="mm-key">
        <span className="mm-label">What is there now</span>
        <p className="mm-note" role="status">
          {summary.isPending ? "Counting…" : s && s.files > 0
            ? `${s.files} ${s.files === 1 ? "file" : "files"}, ${formatSize(s.bytes)}${s.folders.length ? `, in ${s.folders.map((f) => midTrim(f, 48)).join(", ")}` : ""}.`
            : "Nothing is in quarantine."}
        </p>
        <div className="mm-key-row">
          <button type="button" className="mm-btn" disabled={busy || !s || s.files === 0} onClick={() => setAskClear(true)}>
            Clear old files from quarantine
          </button>
        </div>
        {error && <p className="mm-result" role="alert">{error}</p>}
        {job && <p className="mm-note" role="status">{job.title ?? "Clearing quarantine"}: {job.status === "done" ? "done." : job.status === "failed" || job.status === "stopped" ? job.reason ?? "did not finish." : "running. Progress is in the activity bar."}</p>}
      </div>
      {askOff && (
        <ConfirmDialog title="Switch quarantine off?" confirm="Switch quarantine off" cancel="Keep it on" danger
          onCancel={() => setAskOff(false)}
          onConfirm={() => { setEdited({ ...form, on: false }); setAskOff(false); }}>
          <p>Deletions will be permanent and can't be restored from History.</p>
        </ConfirmDialog>
      )}
      {askClear && (
        <ConfirmDialog title="Clear old files from quarantine?" confirm="Clear old files" cancel="Cancel" danger busy={busy}
          onCancel={() => setAskClear(false)}
          onConfirm={() => { setAskClear(false); void clear(); }}>
          <p>
            Old files are deleted for good: the ones kept past the days above and past the changes you can still undo.
            They cannot be restored after that. Up to {s?.files ?? 0} {s?.files === 1 ? "file" : "files"} in quarantine now.
          </p>
        </ConfirmDialog>
      )}
    </section>
  );
}
