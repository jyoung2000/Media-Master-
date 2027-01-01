import { useRef, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { api, post } from "../lib/api";
import { seasonNumber, type Library, type LibraryItem } from "../lib/arr";
import { useDownloadPreset, type DownloadPreset, type PresetOptions } from "../lib/useDownloadPreset";
import { Glyph } from "./Explorer";
import { BatchProgress } from "./EpisodeProgress";
import { PresetFields } from "./PresetFields";

const MAX_EPISODES = 4096; // Matches the server's per-request limit.

interface Controls {
  back: () => void;
  close: () => void;
  setWriting: (writing: boolean) => void;
}

interface BatchProps extends Controls {
  items: LibraryItem[];
  target: { identity_id: number } | { external_id: number };
  options: PresetOptions;
  preset: DownloadPreset;
}

export function LibraryEpisodeBatch({ data, ...controls }: Controls & { data: Library }) {
  const options = useQuery({
    queryKey: ["arr", "options", "sonarr", false], retry: false,
    refetchOnWindowFocus: false, refetchOnReconnect: false,
    queryFn: ({ signal }) => api<PresetOptions>("/arr/options/sonarr", { signal }),
  });
  const preset = useDownloadPreset("sonarr", options.data, data.items[0]?.profile_id ?? 0);
  if (options.isLoading) return <p role="status">Loading Sonarr presets…</p>;
  if (options.error || !options.data) return <>
    <p role="alert" className="error">{options.error?.message || "Couldn’t load Sonarr presets."}</p>
    <div className="arr-tools">
      <button className="arr-link" onClick={controls.back}>Back</button>
      <button className="btn" onClick={() => options.refetch()}>Try again</button>
    </div>
  </>;
  return <EpisodeBatch {...controls} items={data.items} target={{ identity_id: data.identity_id }}
    options={options.data} preset={preset} />;
}

function groupMissing(items: LibraryItem[]) {
  const seasons = new Map<number, LibraryItem[]>();
  for (const item of items) {
    if (item.state !== "missing") continue;
    const n = seasonNumber(item.code);
    if (!seasons.has(n)) seasons.set(n, []);
    seasons.get(n)!.push(item);
  }
  return [...seasons].sort(([a], [b]) => (a || Infinity) - (b || Infinity));
}

function Season({ number, episodes, selection, toggle }: {
  number: number; episodes: LibraryItem[]; selection: Set<string>;
  toggle: (items: LibraryItem[], checked: boolean) => void;
}) {
  const [open, setOpen] = useState(true);
  const count = episodes.filter(item => selection.has(item.key)).length;
  const name = number ? "Season " + number : "Specials";
  return <div className="episode-season">
    <div className="episode-heading">
      <label>
        <input type="checkbox" aria-label={name} checked={count === episodes.length}
          ref={el => { if (el) el.indeterminate = !!count && count < episodes.length; }}
          onChange={e => toggle(episodes, e.target.checked)} />
        <strong>{name}</strong>
        <span>{count} / {episodes.length}</span>
      </label>
      <button type="button" aria-expanded={open} aria-label={(open ? "Collapse " : "Expand ") + name}
        onClick={() => setOpen(!open)}><Glyph name="next" size={16} /></button>
    </div>
    {open && episodes.map(item => <label key={item.key} className="episode-option">
      <input type="checkbox" checked={selection.has(item.key)} aria-label={item.code + " · " + item.title}
        onChange={e => toggle([item], e.target.checked)} />
      <span className="arr-code">{item.code}</span>
      <span>{item.title}</span>
    </label>)}
  </div>;
}

export function EpisodeBatch({ items, target, options, preset, close, back, setWriting }: BatchProps) {
  const seasons = groupMissing(items);
  const [selection, select] = useState(() => new Set<string>());
  const selected = seasons.flatMap(([, episodes]) => episodes.filter(item => selection.has(item.key)));
  const [review, setReview] = useState(false);
  const attempt = useRef<{ body: string; id: string } | null>(null);
  const sending = useRef(false);
  const submit = useMutation({
    retry: false,
    mutationFn: () => {
      const payload = { ...target, keys: selected.map(item => item.key), profile_id: preset.quality,
        preset_revision: options.preset_revision, audio: preset.audio || null, subtitles: preset.subtitles || null };
      // A lost response must not start another job on retry.
      const body = JSON.stringify(payload);
      if (attempt.current?.body !== body) {
        const bytes = crypto.getRandomValues(new Uint8Array(16));
        attempt.current = { body, id: Array.from(bytes, b => b.toString(16).padStart(2, "0")).join("") };
      }
      return post<{ job: { id: number } }>("/arr/episodes", { ...payload, request_id: attempt.current.id });
    },
    onSettled: () => { sending.current = false; setWriting(false); },
  });
  const total = selected.length;
  const canReview = total > 0 && total <= MAX_EPISODES;
  const ready = canReview && preset.valid && !!options.preset_revision && !submit.isPending;
  function send() {
    if (!ready || sending.current || submit.isSuccess) return;
    sending.current = true;
    setWriting(true);
    submit.mutate();
  }
  function toggle(episodes: LibraryItem[], checked: boolean) {
    select(current => {
      const next = new Set(current);
      for (const item of episodes) {
        if (checked) next.add(item.key);
        else next.delete(item.key);
      }
      return next;
    });
  }
  if (submit.data) return <BatchProgress id={submit.data.job.id} close={close} />;
  if (!review) return <div className="episode-batch">
    <div className="arr-tools">
      <strong role="status">{total} selected</strong>
      <button className="arr-link" disabled={!total} onClick={() => select(new Set())}>Clear selection</button>
    </div>
    <p className="muted">Check a season to select all its missing aired episodes.</p>
    {total > MAX_EPISODES && <p role="alert">Choose up to {MAX_EPISODES.toLocaleString()} episodes per request.</p>}
    <div className="episode-list">
      {seasons.map(([n, episodes]) => <Season key={n} number={n} episodes={episodes} selection={selection} toggle={toggle} />)}
    </div>
    <div className="arr-tools">
      <button className="arr-link" onClick={back}>Back</button>
      <button className="btn-primary" disabled={!canReview} onClick={() => setReview(true)}>Review selection</button>
    </div>
  </div>;
  const count = total + (total === 1 ? " episode" : " episodes");
  return <div className="episode-batch">
    <div className="arr-tools">
      <strong>{count} selected</strong>
      <button className="arr-link" disabled={submit.isPending} onClick={() => {
        submit.reset(); setReview(false);
      }}>Edit selection</button>
    </div>
    <div className="episode-list episode-review">
      {selected.map(item => <div key={item.key}><span className="arr-code">{item.code}</span>{item.title}</div>)}
    </div>
    {preset.stale && <p role="status">Server presets changed. Choose a profile and review both languages.</p>}
    <div className="arr-fields episode-presets">
      <PresetFields options={options} preset={preset} disabled={submit.isPending} reset={submit.reset} />
    </div>
    <button className="arr-link" onClick={preset.save} disabled={!preset.valid || submit.isPending}
      title="Remember quality, audio and subtitles in this browser">
      {preset.active ? "Preset saved · Forget" : "Save TV preset"}
    </button>
    {preset.error && <p role="alert" className="error">Your browser couldn’t save the preset.</p>}
    <p className="muted">Media Master requests the best Sonarr-approved match for each episode and skips
      any without a match. Season packs are excluded.{preset.subtitles && " Subtitle labels can be inaccurate."}</p>
    {submit.error && <p role="alert" className="error">{submit.error.message}</p>}
    <button type="button" className="btn-primary" disabled={!ready} onClick={send}>
      {submit.isPending ? "Starting…" : "Download " + count}
    </button>
  </div>;
}
