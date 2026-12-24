import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, post } from "../../lib/api";
import type { ShareLink } from "./ShareDialog";

type Choices = { recommended: number; frames: { seconds: number; image: string }[] };

function clock(t: number) {
  const parts = [Math.floor(t / 3600), Math.floor(t / 60) % 60, Math.floor(t) % 60];
  return parts.map(v => String(v).padStart(2, "0")).join(":");
}

export function BackgroundPicker({ share, onCancel, onSaved }: {
  share: ShareLink;
  onCancel: () => void;
  onSaved: (version: number) => void;
}) {
  const base = `/shares/${share.token}`;
  const { data, isError } = useQuery({
    queryKey: ["backgrounds", share.token, share.duration, share.size],
    queryFn: ({ signal }) => api<Choices>(base + "/backgrounds", { signal }),
    staleTime: 60_000, retry: false,
  });
  const [selected, select] = useState<number | "auto" | null>(null);
  const [rendered, render] = useState<number | null>(null);
  const [loaded, setLoaded] = useState<string | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const duration = share.duration || 0;
  const max = Math.max(0, Math.floor((duration - .05) * 100) / 100);
  const current = share.options.background_at ?? Math.min(duration * .15, 120);
  const target = selected === "auto" ? data?.recommended ?? current : selected ?? current;
  const src = rendered === null ? share.thumb || "" : `/api/v1${base}/background?seconds=${rendered}&v=${share.options.background_version ?? 0}`;
  useEffect(() => {
    if (selected === null) return;
    const timer = window.setTimeout(() => render(target), 200);
    return () => window.clearTimeout(timer);
  }, [target, selected]);
  const ready = loaded === src && (selected === null || rendered === target);
  const save = async () => {
    if (selected === null || !ready) return;
    setSaving(true);
    setError("");
    try {
      const result = await post<ShareLink>(base + "/background", { seconds: selected === "auto" ? null : target });
      onSaved(result.options.background_version ?? Date.now());
    } catch (e) {
      setError((e as Error).message);
      setSaving(false);
    }
  };
  const nudge = (by: number) => select(Math.max(0, Math.min(max, Math.round((target + by) * 100) / 100)));
  return (
    <section className="frame-picker" aria-label="Video thumbnail background">
      <div className="frame-picker-head">
        <strong>Thumbnail background</strong>
        <span>{selected === null ? "Current" : selected === "auto" ? "Automatic" : "Selected frame"}</span>
      </div>
      <div className="frame-picker-grid">
        <div className="frame-stage" aria-busy={!ready && failed !== src}>
          <img key={src} src={src} alt="Finished thumbnail preview" onLoad={() => { setLoaded(src); setFailed(null); }} onError={() => setFailed(src)} />
          {ready && <span aria-hidden="true" className="frame-play" />}
          {!ready && <span role="status">{failed === src ? "No frame here. Try another time." : "Loading frame…"}</span>}
        </div>
        <div className="frame-tools">
          <div className="frame-seek">
            <button type="button" className="btn" disabled={saving || target < .01} aria-label="Back one second" onClick={() => nudge(-1)}>−1s</button>
            <output aria-live="off">{clock(target)}<small>.{String(Math.round(target * 100) % 100).padStart(2, "0")}</small></output>
            <button type="button" className="btn" disabled={saving || target >= max} aria-label="Forward one second" onClick={() => nudge(1)}>+1s</button>
          </div>
          <input type="range" aria-label="Background time" aria-valuetext={clock(target)} disabled={saving} min="0" max={max} step=".01"
            value={Math.min(max,target)} onChange={e => select(e.currentTarget.valueAsNumber)} />
          <div className="frame-seek-labels"><span>0:00</span><span>{clock(duration)}</span></div>
          <div className="frame-choices">
            {data?.frames.map(item => {
              const active = item.seconds === target && (selected !== null || share.options.background_at !== undefined);
              const recommended = item.seconds === data.recommended;
              return <button type="button" key={item.seconds} aria-pressed={active} disabled={saving}
                aria-label={`Choose ${clock(item.seconds)}${recommended ? " (recommended)" : ""}`} onClick={() => select(item.seconds)}>
                <img alt="" src={item.image} />
                <span>{clock(item.seconds).replace(/^00:/, "")}</span>
                {active ? <b aria-hidden="true">✓</b> : recommended ? <b aria-hidden="true">★</b> : null}
              </button>;
            })}
          </div>
          {!data && <div className="muted small" role="status">{isError ? "Suggestions unavailable. Choose a time above." : "Finding clear shots…"}</div>}
        </div>
      </div>
      <div className="frame-actions">
        <button type="button" className="btn" disabled={saving || !data} aria-pressed={selected === "auto"} onClick={() => select("auto")}>★ Auto pick</button>
        <button type="button" className="btn" disabled={saving} onClick={onCancel}>Cancel</button>
        <button type="button" className="btn frame-save" disabled={saving || !ready || selected === null} onClick={() => void save()}>
          {saving ? "Saving…" : "Save background"}
        </button>
      </div>
      {error && <p className="error small" role="alert">{error}</p>}
    </section>
  );
}
