import { useState, type InputHTMLAttributes } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, keys, type PublicSettings } from "../lib/api";
import { errorWords, quarantineSummaryKey, seedJob, useJob, type Job, type QuarantineSummary } from "../lib/api_history_settings";
import { formatSize, midTrim } from "../lib/format";
import { useCard, type CardReg } from "../lib/saveRegistry";
import { useSaySo } from "./SaySo";
import { QuarantineSwitch } from "./QuarantineSwitch";
import { ConfirmDialog } from "./ConfirmDialog";

/** Keep the raw digits while typing so entering e.g. 14 doesn't turn the first 1 into 7. */
export function RetentionDays({ days, onDays, ...input }: InputHTMLAttributes<HTMLInputElement> & {
  days: number; onDays: (value: number) => void;
}) {
  const [draft, setDraft] = useState<string | null>(null);
  return <input {...input} type="number" min={7} max={365} value={draft ?? days}
    onChange={(e) => {
      const raw = e.currentTarget.value;
      setDraft(raw);
      onDays(raw ? Math.max(7, Math.min(365, Math.round(Number(raw)))) : days);
    }}
    onBlur={() => setDraft(null)} />;
}

export function HistoryCard() {
  return (
    <section className="mm-card" aria-labelledby="h-history" id="history">
      <h2 id="h-history">History and rollback</h2>
      <p className="mm-muted">History keeps a permanent record. You can roll back supported changes for seven days after they finish, regardless of how many changes you make.</p>
    </section>
  );
}

export function QuarantineCard({ reg }: { reg?: CardReg }) {
  const qc = useQueryClient();
  const settings = useQuery({ queryKey: keys.settings, queryFn: () => api<PublicSettings>("/settings") });
  const summary = useQuery({ queryKey: quarantineSummaryKey, queryFn: () => api<QuarantineSummary>("/quarantine/summary") });
  const [edited, setEdited] = useState<{ days: number } | null>(null);
  const saved = {
    days: settings.data?.duplicate_trash_days ?? 7,
  };
  const form = edited ?? saved;
  const dirty = edited !== null && edited.days !== saved.days;
  useCard(reg, "quarantine", dirty, async () => {
    const s = await api<PublicSettings>("/settings", {
      method: "PATCH",
      body: JSON.stringify({ duplicate_trash_days: form.days }),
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
        <QuarantineSwitch />
        <p className="mm-muted">{settings.data?.quarantine_enabled === false
          ? "Future deletions are permanent after confirmation. Existing quarantine files stay protected."
          : "Deleted files and duplicates can be restored from History for 7 days. The switch saves immediately."}</p>
      </div>
      <div className="mm-key">
        <label htmlFor="trash-days" className="mm-label">Keep for (days)</label>
        <div className="mm-help" id="trash-days-help">Nightly cleanup removes expired files. Longer retention keeps files available in Quarantine after History’s 7-day undo window.</div>
        <RetentionDays id="trash-days" className="mm-select hs-num" days={form.days}
          aria-describedby="trash-days-help" onDays={(days) => setEdited({ days })} />
      </div>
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
      {askClear && (
        <ConfirmDialog title="Clear old files from quarantine?" confirm="Clear old files" cancel="Cancel" danger busy={busy}
          onCancel={() => setAskClear(false)}
          onConfirm={() => { setAskClear(false); void clear(); }}>
          <p>
            Only files past their retention period and seven-day protection will be permanently deleted.
            They cannot be restored after that. Up to {s?.files ?? 0} {s?.files === 1 ? "file" : "files"} in quarantine now.
          </p>
        </ConfirmDialog>
      )}
    </section>
  );
}
