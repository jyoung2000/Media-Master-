import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, keys, post, type NfoRun, type PublicSettings, type SpeechStatus } from "../lib/api";
import { useCard, type CardReg } from "../lib/saveRegistry";

/** Phase 7 cards in the UI_SPEC §4 – §6 style: Spoken language (SPEC §7) and NFO files.
 * Both are off by default and join the page's one Save changes. */

const BUSY = new Set(["downloading", "working", "waiting"]);

function speechLine(s: SpeechStatus): string {
  if (!s.enabled) return "Off. Audio tracks without a language tag are flagged, not guessed.";
  switch (s.state) {
    case "downloading": return s.message || "Downloading the speech model…";
    case "waiting": return "Waiting for the scan to settle before listening.";
    case "working": return `Listening to audio tracks without a language tag… ${s.pending} file${s.pending === 1 ? "" : "s"} left.`;
    case "failed": return s.message || "Spoken-language detection stopped.";
    default:
      return `On. ${s.detected} track${s.detected === 1 ? "" : "s"} detected, ${s.unsure} unsure` +
        (s.pending ? `, ${s.pending} waiting.` : ". Nothing waiting.");
  }
}

export function SpokenLanguageCard({ reg }: { reg?: CardReg }) {
  const qc = useQueryClient();
  const status = useQuery({
    queryKey: keys.speech,
    queryFn: () => api<SpeechStatus>("/speech"),
    refetchInterval: (q) => (q.state.data && BUSY.has(q.state.data.state) ? 3000 : false),
  });
  const [edited, setEdited] = useState<boolean | null>(null);
  const saved = status.data?.enabled ?? false;
  const on = edited ?? saved;
  useCard(reg, "speech", edited !== null && edited !== saved, async () => {
    const s = await api<SpeechStatus>("/speech", { method: "PUT", body: JSON.stringify({ enabled: on }) });
    qc.setQueryData(keys.speech, s);
    setEdited(null);
  });
  const retry = useMutation({
    mutationFn: () => post<SpeechStatus>("/speech/model"),
    onSuccess: (s) => qc.setQueryData(keys.speech, s),
  });
  const s = status.data;
  if (!s) return <section className="mm-card"><p className="mm-muted">Loading…</p></section>;
  const mb = (n: number) => `${Math.round(n / 1e6)} MB`;
  return (
    <section className="mm-card" aria-labelledby="h-speech">
      <div>
        <h2 id="h-speech">Spoken language</h2>
        <p className="mm-muted">
          Some files do not say which language their audio is in. mediaMaster can listen to a few short parts of those
          tracks on this server and note the language it hears. The guess is shown as “detected”, a real tag always wins,
          and your files are never changed.
        </p>
      </div>
      <div className="mm-toggle-row">
        <span className="mm-src-text">
          <span className="mm-src-name">Detect spoken language</span>
          <span className="mm-note">
            {s.model.ready
              ? `Uses the ${s.model.name} model already in your config folder (${mb(s.model.kept_bytes)}).`
              : `Turning this on downloads the ${s.model.name} model once: ${mb(s.model.download_bytes)} download, ${mb(s.model.kept_bytes)} kept in your config folder. Nothing is downloaded while it is off.`}
            {" "}It works one file at a time at low priority, only on tracks without a language tag, and uses about 300 MB
            of memory while it listens (given back when it is done).
          </span>
        </span>
        <button type="button" className={on ? "mm-switch on" : "mm-switch"} aria-pressed={on}
          aria-label="Detect spoken language" onClick={() => setEdited(!on)}>
          {on ? "On" : "Off"}
        </button>
      </div>
      {on && !saved && !s.model.ready && (
        <p className="mm-warn" role="status">Save changes to start the {mb(s.model.download_bytes)} download.</p>
      )}
      <p className={s.state === "failed" && s.enabled ? "mm-result" : "mm-muted"} role="status">{speechLine(s)}</p>
      {s.enabled && s.state === "failed" && s.packages_installed && !s.model.ready && (
        <button type="button" className="mm-btn" disabled={retry.isPending} onClick={() => retry.mutate()}>Download now</button>
      )}
    </section>
  );
}

export function NfoCard({ reg }: { reg?: CardReg }) {
  const qc = useQueryClient();
  const settings = useQuery({ queryKey: keys.settings, queryFn: () => api<PublicSettings>("/settings") });
  const [edited, setEdited] = useState<boolean | null>(null);
  const saved = !!settings.data?.nfo_write;
  const on = edited ?? saved;
  const [result, setResult] = useState<string | null>(null);
  useCard(reg, "nfo", edited !== null && edited !== saved, async () => {
    const s = await api<PublicSettings>("/settings", { method: "PATCH", body: JSON.stringify({ nfo_write: on }) });
    qc.setQueryData(keys.settings, s);
    setEdited(null);
  });
  const run = useMutation({
    mutationFn: () => post<NfoRun>("/nfo/run"),
    onSuccess: (r) => {
      setResult(r.dry_run
        ? `Preview mode is on, so nothing was written. ${r.would_write} NFO file${r.would_write === 1 ? "" : "s"} would be written.`
        : `${r.written} NFO file${r.written === 1 ? "" : "s"} written` + (r.left_alone ? `; ${r.left_alone} left alone because an NFO was already there.` : "."));
      qc.invalidateQueries({ queryKey: keys.journal });
    },
  });
  if (!settings.data) return <section className="mm-card"><p className="mm-muted">Loading…</p></section>;
  return (
    <section className="mm-card" aria-labelledby="h-nfo">
      <div>
        <h2 id="h-nfo">NFO files</h2>
        <p className="mm-muted">Small text files Kodi, Jellyfin and Plex read to know exactly which movie or show a file is.</p>
      </div>
      <div className="mm-toggle-row">
        <span className="mm-src-text">
          <span className="mm-src-name">Write NFO files</span>
          <span className="mm-note">
            When a file is sorted, an .nfo with the same name goes beside it, and a tvshow.nfo in each show folder. An NFO that
            is already there is never replaced. Nothing is written while Preview mode is on. Undo of a file removes its NFO
            unless you edited it.
          </span>
        </span>
        <button type="button" className={on ? "mm-switch on" : "mm-switch"} aria-pressed={on}
          aria-label="Write NFO files" onClick={() => setEdited(!on)}>
          {on ? "On" : "Off"}
        </button>
      </div>
      {saved && (
        <div>
          <button type="button" className="mm-btn" disabled={run.isPending} onClick={() => run.mutate()}>
            {settings.data.dry_run ? "Preview NFO files for files already sorted" : "Write NFO files for files already sorted"}
          </button>
          {result && <p className="mm-muted" role="status">{result}</p>}
          {run.error && <p className="mm-result" role="alert">{(run.error as Error).message}</p>}
        </div>
      )}
    </section>
  );
}
