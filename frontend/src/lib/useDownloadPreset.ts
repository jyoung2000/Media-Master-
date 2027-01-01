import { useState } from "react";
import type { Service, TitleReview } from "./arr";

interface Choices { quality: number; audio: string; subtitles: string }
interface Saved extends Choices { revision: string }

function load(key: string): Saved | null {
  try { return JSON.parse(localStorage.getItem(key) || "null"); }
  catch { return null; }
}

function initial(data: TitleReview): Choices {
  let quality = 0;
  if (data.title.in_library) quality = data.items[0]?.profile_id ?? 0;
  else if (data.profiles.length === 1) quality = data.profiles[0].id;
  else {
    const hd = data.profiles.filter(p => p.resolutions.length === 1 && p.resolutions[0] === 1080);
    if (hd.length === 1) quality = hd[0].id;
  }
  return { quality, audio: "", subtitles: "" };
}

/** Only new titles use a saved preset. Never remember a destination or episode scope. */
export function useDownloadPreset(service: Service, data?: TitleReview) {
  const key = "discover.preset." + service;
  const [saved, setSaved] = useState(() => load(key));
  const [override, setOverride] = useState<Choices>();
  const [error, setError] = useState(false);
  const available = data && saved && saved.revision === data.preset_revision
    && data.profiles.some(p => p.id === saved.quality)
    && [saved.audio, saved.subtitles].every(lang => lang === "" || data.languages.includes(lang));
  const current = override ?? (data && !data.title.in_library && available ? saved
    : data ? initial(data) : { quality: 0, audio: "", subtitles: "" });
  const { quality, audio, subtitles } = current;
  const active = available && quality === saved.quality && audio === saved.audio && subtitles === saved.subtitles;
  const change = (patch: Partial<Choices>) => setOverride({ quality, audio, subtitles, ...patch });

  function save() {
    if (!data) return;
    const next = active ? null : { quality, audio, subtitles, revision: data.preset_revision };
    try {
      if (next) localStorage.setItem(key, JSON.stringify(next));
      else localStorage.removeItem(key);
      change({});
      setSaved(next);
      setError(false);
    } catch { setError(true); }
  }

  return { quality, audio, subtitles, change, save, active, error,
    stale: saved && !available, reset: () => setOverride(undefined) };
}
