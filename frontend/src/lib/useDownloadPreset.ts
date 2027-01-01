import { useState } from "react";
import type { Service, TitleReview } from "./arr";

export type PresetOptions = Pick<TitleReview, "profiles" | "languages" | "preset_revision">;
export type DownloadPreset = ReturnType<typeof useDownloadPreset>;
interface Choices { quality: number; audio: string; subtitles: string }
interface Saved extends Choices { revision: string }

function load(key: string): Saved | null {
  try { return JSON.parse(localStorage.getItem(key) || "null"); }
  catch { return null; }
}

function initial(data: PresetOptions, trackedProfile?: number): Choices {
  let quality = 0;
  if (trackedProfile !== undefined) quality = trackedProfile;
  else if (data.profiles.length === 1) quality = data.profiles[0].id;
  else {
    const hd = data.profiles.filter(p => p.resolutions.length === 1 && p.resolutions[0] === 1080);
    if (hd.length === 1) quality = hd[0].id;
  }
  return { quality, audio: "", subtitles: "" };
}

/** Never remember a destination or episode scope. Tracked movies keep their own profile. */
export function useDownloadPreset(service: Service, data?: PresetOptions, trackedProfile?: number) {
  const key = "discover.preset." + service;
  const [saved, setSaved] = useState(() => load(key));
  const [override, setOverride] = useState<Choices>();
  const [error, setError] = useState(false);
  const available = data && saved && saved.revision === data.preset_revision
    && data.profiles.some(p => p.id === saved.quality)
    && [saved.audio, saved.subtitles].every(lang => lang === "" || data.languages.includes(lang));
  const stale = !!data && !!saved && !available;
  const current = override ?? (available && (trackedProfile === undefined || service === "sonarr") ? saved
    : data ? initial(data, stale && service === "sonarr" ? 0 : trackedProfile)
    : { quality: 0, audio: "", subtitles: "" });
  const { quality, audio, subtitles } = current;
  const valid = !!data?.profiles.some(p => p.id === quality)
    && [audio, subtitles].every(lang => !lang || data.languages.includes(lang));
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

  return { quality, audio, subtitles, change, save, active, error, valid, stale, reset: () => setOverride(undefined) };
}
