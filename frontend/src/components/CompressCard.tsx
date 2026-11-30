import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, keys, post, type Capabilities, type CompressPreset, type CompressStatus, type PublicSettings } from "../lib/api";
import { useCard, type CardReg } from "../lib/saveRegistry";
import { errorWords, seedJob, useJob, type Job } from "../lib/api_history_settings";
import { formatSize } from "../lib/format";
import { encoderView } from "../lib/encoder";
import { useSaySo } from "./SaySo";
import { ConfirmDialog } from "./ConfirmDialog";

/** UI_SPEC v3 §4 Settings › Compress (docs/plans/phase9-plan.md §7.6). Joins the page's Save. */

const FIELDS = [
  "compress_codec", "compress_preset", "compress_min_saving", "compress_window", "compress_verify_hashes",
  "compress_keep_originals_days", "compress_images", "compress_image_min_saving",
] as const;

const PRESETS: { id: CompressPreset; label: string }[] = [
  { id: "transparent", label: "Transparent: best quality, largest files" },
  { id: "balanced", label: "Balanced: smaller files, same quality check" },
  { id: "smaller", label: "Smaller: smallest files; grainy videos are refused more often" },
];

const clamp = (v: string, lo: number, hi: number, fallback: number) => {
  const n = Math.round(Number(v));
  return v.trim() === "" || !Number.isFinite(n) ? fallback : Math.max(lo, Math.min(hi, n));
};

export function CompressCard({ reg }: { reg?: CardReg }) {
  const qc = useQueryClient();
  const settings = useQuery({ queryKey: keys.settings, queryFn: () => api<PublicSettings>("/settings") });
  const caps = useQuery({ queryKey: keys.compressCaps, queryFn: () => api<Capabilities>("/compress/capabilities") });
  const [edited, setForm] = useState<PublicSettings | null>(null);
  const [askDelete, setAskDelete] = useState(false);
  const [lastDays, setLastDays] = useState(7);
  const [detecting, setDetecting] = useState(false);
  const [detectError, setDetectError] = useState<string | null>(null);
  // "Saved so far" and "Purge now" (UI_SPEC v4 §4): the totals of Compress, and the purge as a job.
  const status = useQuery({ queryKey: keys.compressStatus, queryFn: () => api<CompressStatus>("/compress/status") });
  const saySo = useSaySo();
  const [purgeJob, setPurgeJob] = useState<number | null>(null);
  const [askPurge, setAskPurge] = useState(false);
  const [purgeBusy, setPurgeBusy] = useState(false);
  const [purgeError, setPurgeError] = useState<string | null>(null);
  const purge = useJob(purgeJob);
  // UI_SPEC v4 §10: a server that has never looked is asked to look once, when the card opens
  const asked = useRef(false);
  useEffect(() => {
    if (asked.current || caps.data?.state !== "unknown") return;
    asked.current = true;
    post<Capabilities>("/compress/capabilities/redetect")
      .then((c) => qc.setQueryData(keys.compressCaps, c))
      .catch(() => undefined);
  }, [caps.data, qc]);
  const totals = status.data?.totals;
  const savedBytes = (totals?.video.saved_bytes ?? 0) + (totals?.image.saved_bytes ?? 0);
  const savedFiles = (totals?.video.done ?? 0) + (totals?.image.done ?? 0);
  const reclaimFiles = (totals?.video.reclaimable_files ?? 0) + (totals?.image.reclaimable_files ?? 0);
  const reclaimBytes = (totals?.video.reclaimable_bytes ?? 0) + (totals?.image.reclaimable_bytes ?? 0);
  // Originals the server keeps: their compressed file is gone or not finished (UI_SPEC v3 §10, check 9.24).
  const heldFiles = (totals?.video.held_files ?? 0) + (totals?.image.held_files ?? 0);
  const heldBytes = (totals?.video.held_bytes ?? 0) + (totals?.image.held_bytes ?? 0);
  const saved = settings.data;
  const form = edited ?? saved ?? null;
  const dirty = !!form && !!saved && FIELDS.some((k) => JSON.stringify(form[k]) !== JSON.stringify(saved[k]));
  useCard(reg, "compress", dirty, async () => {
    if (!form) return;
    const body = Object.fromEntries(FIELDS.map((k) => [k, form[k]]));
    const s = await api<PublicSettings>("/settings", { method: "PATCH", body: JSON.stringify(body) });
    qc.setQueryData(keys.settings, s);
    setForm(null);
    qc.invalidateQueries({ queryKey: keys.compress });
  });

  if (!form) return <section className="mm-card"><p className="mm-muted">Loading…</p></section>;
  const set = (patch: Partial<PublicSettings>) => setForm({ ...form, ...patch });
  const win = form.compress_window ?? { always: true, start: "01:00", end: "06:00" };
  const keep = form.compress_keep_originals_days ?? 7;
  const mode = keep === 0 ? "delete" : keep < 0 ? "forever" : "days";
  const av1 = !!caps.data?.av1.available || form.compress_codec === "av1";
  const verify = form.compress_verify_hashes !== false;
  const images = form.compress_images !== false;
  const c = caps.data;
  const enc = encoderView(c);

  const redetect = async () => {
    setDetecting(true);
    setDetectError(null);
    try {
      qc.setQueryData(keys.compressCaps, await post<Capabilities>("/compress/capabilities/redetect"));
    } catch (e) {
      setDetectError((e as Error).message);
    } finally {
      setDetecting(false);
    }
  };

  return (
    <section className="mm-card" aria-labelledby="h-compress" id="compress">
      <div>
        <h2 id="h-compress">Compress</h2>
        <p className="mm-muted">
          How videos and images are made smaller. Nothing is compressed until you choose files in the Files compress view.
        </p>
        <Link to="/?view=compress&kind=video" className="history-link">Open the Files compress view</Link>
      </div>

      <div className="mm-key">
        <label htmlFor="cmp-codec" className="mm-label">Video format</label>
        <div className="mm-help">
          {av1 ? "HEVC plays almost everywhere. AV1: smaller files, slower, fewer devices play it."
            : "HEVC plays almost everywhere. AV1 is not available with this ffmpeg."}
        </div>
        <select id="cmp-codec" className="mm-select" value={form.compress_codec ?? "hevc"}
          onChange={(e) => set({ compress_codec: e.target.value as "hevc" | "av1" })}>
          <option value="hevc">HEVC</option>
          {av1 && <option value="av1">AV1</option>}
        </select>
      </div>

      <div className="mm-key">
        <label htmlFor="cmp-preset" className="mm-label">Quality</label>
        <div className="mm-help">The starting choice on the Compress screen; you can pick another one there for each run. It only sets how hard the encoder tries to save space: every result is compared with its original and must pass the same picture check, or it is discarded.</div>
        <select id="cmp-preset" className="mm-select" value={form.compress_preset ?? "transparent"}
          onChange={(e) => set({ compress_preset: e.target.value as CompressPreset })}>
          {PRESETS.map((p) => <option key={p.id} value={p.id}>{p.label}</option>)}
        </select>
      </div>

      <div className="mm-key">
        <label htmlFor="cmp-min" className="mm-label">Keep a result only if it is at least this much smaller (%)</label>
        <div className="mm-help">A new video that saves less than this is thrown away and the original stays as it is.</div>
        <input id="cmp-min" className="mm-num" type="number" min={1} max={90} value={form.compress_min_saving ?? 10}
          onChange={(e) => set({ compress_min_saving: clamp(e.target.value, 1, 90, 10) })} />
      </div>

      <fieldset className="mm-fieldset mm-radio">
        <legend>When to compress</legend>
        <label className="mm-check">
          <input type="radio" name="cmp-window" checked={win.always} onChange={() => set({ compress_window: { ...win, always: true } })} />
          Any time
        </label>
        <div className="mm-inline">
          <label className="mm-check">
            <input type="radio" name="cmp-window" checked={!win.always}
              onChange={() => set({ compress_window: { ...win, always: false } })} />
            Between
          </label>
          <input type="time" className="mm-time" aria-label="Start time" value={win.start} disabled={win.always}
            onChange={(e) => e.target.value && set({ compress_window: { ...win, start: e.target.value } })} />
          <span>and</span>
          <input type="time" className="mm-time" aria-label="End time" value={win.end} disabled={win.always}
            onChange={(e) => e.target.value && set({ compress_window: { ...win, end: e.target.value } })} />
        </div>
        <div className="mm-help">Outside these hours the queue waits. A file that is being compressed when the time is up is finished first.</div>
      </fieldset>

      <div className="mm-toggle-row">
        <span className="mm-src-text">
          <span className="mm-src-name">Check that audio and subtitles are bit-identical</span>
          <span className="mm-note">Slower, and the proof that nothing but the picture changed.</span>
        </span>
        <button type="button" className={verify ? "mm-switch on" : "mm-switch"} aria-pressed={verify}
          aria-label="Check that audio and subtitles are bit-identical" onClick={() => set({ compress_verify_hashes: !verify })}>
          {verify ? "On" : "Off"}
        </button>
      </div>

      <fieldset className="mm-fieldset mm-radio">
        <legend>Originals</legend>
        <div className="mm-inline">
          <label className="mm-check">
            <input type="radio" name="cmp-keep" checked={mode === "days"}
              onChange={() => { setAskDelete(false); set({ compress_keep_originals_days: lastDays }); }} />
            Keep for
          </label>
          <input type="number" className="mm-num" aria-label="Days to keep originals" min={1} max={365} disabled={mode !== "days"}
            value={mode === "days" ? keep : lastDays}
            onChange={(e) => { const d = clamp(e.target.value, 1, 365, 7); setLastDays(d); set({ compress_keep_originals_days: d }); }} />
          <span>days in quarantine, then delete them</span>
        </div>
        <label className="mm-check">
          <input type="radio" name="cmp-keep" checked={mode === "delete"}
            onChange={() => { if (mode === "days") setLastDays(keep); setAskDelete(true); }} />
          Delete right after checking
        </label>
        {askDelete && (
          <div className="mm-warn" role="alertdialog" aria-label="Delete originals right after checking">
            <p>Originals will be deleted as soon as each new file is checked. You will not be able to restore them.</p>
            <div className="mm-key-row">
              <button type="button" className="mm-btn danger" onClick={() => { set({ compress_keep_originals_days: 0 }); setAskDelete(false); }}>
                Delete right after checking
              </button>
              <button type="button" className="mm-btn" onClick={() => setAskDelete(false)}>Keep them in quarantine</button>
            </div>
          </div>
        )}
        <label className="mm-check">
          <input type="radio" name="cmp-keep" checked={mode === "forever"}
            onChange={() => { if (mode === "days") setLastDays(keep); setAskDelete(false); set({ compress_keep_originals_days: -1 }); }} />
          Keep until I purge them
        </label>
        <div className="mm-help">
          While an original is in quarantine you can restore it from History. While preview mode is on, originals are never cleared automatically.
        </div>
      </fieldset>

      <div className="mm-toggle-row">
        <span className="mm-src-text">
          <span className="mm-src-name">Optimize images</span>
          <span className="mm-note">PNG and JPEG files are rewritten smaller with identical pixels. Off: images are not scanned or changed.</span>
        </span>
        <button type="button" className={images ? "mm-switch on" : "mm-switch"} aria-pressed={images}
          aria-label="Optimize images" onClick={() => set({ compress_images: !images })}>
          {images ? "On" : "Off"}
        </button>
      </div>
      {images && (
        <div className="mm-key">
          <label htmlFor="cmp-img-min" className="mm-label">Keep an image only if it is at least this much smaller (%)</label>
          <input id="cmp-img-min" className="mm-num" type="number" min={1} max={90} value={form.compress_image_min_saving ?? 3}
            onChange={(e) => set({ compress_image_min_saving: clamp(e.target.value, 1, 90, 3) })} />
        </div>
      )}

      <div className="mm-toggle-row hs-saved">
        <span className="mm-src-text">
          <span className="mm-src-name">Saved so far</span>
          <span className="mm-note" role="status">
            {status.isPending ? "Counting…" : `${formatSize(savedBytes)} in ${savedFiles} ${savedFiles === 1 ? "file" : "files"}, compressed or optimized.`}
          </span>
          <span className="mm-note">
            {reclaimFiles > 0
              ? `Purge now would free ${formatSize(reclaimBytes)} from ${reclaimFiles} ${reclaimFiles === 1 ? "original" : "originals"} in quarantine.`
              : heldFiles > 0
                ? `Nothing that can be cleared now. ${heldFiles} other ${heldFiles === 1 ? "original waits" : "originals wait"} in quarantine (${formatSize(heldBytes)}) and ${heldFiles === 1 ? "is" : "are"} not cleared: its file was not finished, or the new file is gone or changed. Restore from History.`
                : "No originals are waiting in quarantine."}
            {" "}<Link to="/history?kind=compress">See these changes in History</Link>
          </span>
          {purgeError && <span className="mm-result" role="alert">{purgeError}</span>}
          {purge && <span className="mm-note" role="status">{purgeWords(purge.status, purge.title, purge.reason)}</span>}
        </span>
        {reclaimFiles > 0 && (
          <button type="button" className="mm-btn" disabled={purgeBusy}
            onClick={() => setAskPurge(true)}>
            Purge now
          </button>
        )}
      </div>
      {askPurge && (
        <ConfirmDialog title="Purge now?" confirm="Purge now" cancel="Cancel" danger busy={purgeBusy} error={null}
          onCancel={() => setAskPurge(false)}
          onConfirm={async () => {
            setPurgeBusy(true);
            setPurgeError(null);
            try {
              const r = await saySo<{ job?: Job }>("/compress/purge?async=true", {});
              if (r?.job) {
                seedJob(qc, r.job);
                setPurgeJob(r.job.id);
              }
              setAskPurge(false);
            } catch (e) {
              setPurgeError(errorWords(e));
              setAskPurge(false);
            } finally {
              setPurgeBusy(false);
            }
          }}>
          <p>
            Originals of compressed files are deleted from quarantine: {reclaimFiles} {reclaimFiles === 1 ? "file" : "files"}, {formatSize(reclaimBytes)}.
            They cannot be restored after that. Nothing else is deleted.
          </p>
          {heldFiles > 0 && (
            <p>{heldFiles} other {heldFiles === 1 ? "original is" : "originals are"} not deleted. The compressed file that replaced {heldFiles === 1 ? "it is" : "them are"} gone, so the original stays in quarantine (restore it from History).</p>
          )}
        </ConfirmDialog>
      )}

      <p className="mm-muted">HDR and Dolby Vision videos are always left alone in this version.</p>

      <div className="mm-toggle-row">
        <span className="mm-src-text">
          <span className="mm-src-name">Video encoder on this machine</span>
          <span className="mm-note" role="status">
            {caps.isError ? (caps.error as Error).message
              : detecting ? "Checking what this machine can encode with…"
              : `${c?.hevc.label ? `${c.hevc.label}. ` : ""}${enc.sentence}`}
          </span>
          {!caps.isError && !detecting && enc.chip && <span className={`chip chip-${enc.chip.tone}`}>{enc.chip.text}</span>}
          {detectError && <span className="mm-result" role="alert">{detectError}</span>}
        </span>
        <button type="button" className="mm-btn" disabled={detecting} onClick={redetect}>{detecting ? "Detecting…" : "Re-detect"}</button>
      </div>
    </section>
  );
}

function purgeWords(status: string, title: string | null, reason: string | null): string {
  if (status === "done") return `${title ?? "Purge"} is done.`;
  if (status === "failed" || status === "stopped") return reason ?? `${title ?? "Purge"} did not finish.`;
  return `${title ?? "Purge"} is running. Progress is in the activity bar.`;
}
