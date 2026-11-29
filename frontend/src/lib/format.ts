export function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let v = bytes / 1024;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i++;
  }
  return `${v >= 10 ? v.toFixed(0) : v.toFixed(1)} ${units[i]}`;
}

export function formatDuration(seconds: number | null | undefined): string {
  if (!seconds || seconds <= 0) return "";
  const s = Math.round(seconds);
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const r = s % 60;
  return h ? `${h}:${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}` : `${m}:${String(r).padStart(2, "0")}`;
}

export const LANG: Record<string, string> = {
  eng: "English", jpn: "Japanese", fra: "French", fre: "French", deu: "German", ger: "German",
  spa: "Spanish", ita: "Italian", por: "Portuguese", rus: "Russian", kor: "Korean", zho: "Chinese",
  chi: "Chinese", nld: "Dutch", swe: "Swedish", nor: "Norwegian", dan: "Danish", fin: "Finnish",
  pol: "Polish", hin: "Hindi", ara: "Arabic", tur: "Turkish", mul: "Several languages",
};

export const langNames = (codes: string[]) =>
  codes.length ? codes.map((c) => LANG[c] ?? c).join(", ") : "Not known";

/** Phase 8: long paths are cut in the middle (the full path goes in a tooltip). */
export function midTrim(path: string, max = 64): string {
  if (path.length <= max) return path;
  const keep = max - 1;
  const head = Math.ceil(keep * 0.4);
  return `${path.slice(0, head)}…${path.slice(path.length - (keep - head))}`;
}

/** "3 minutes ago", "yesterday", "5 days ago"; the exact time goes in a tooltip. */
export function relativeTime(iso: string | null, now: number = Date.now()): string {
  if (!iso) return "";
  const t = new Date(iso).getTime();
  const s = Math.round((now - t) / 1000);
  if (s < 45) return "just now";
  const m = Math.round(s / 60);
  if (m < 60) return `${m} ${m === 1 ? "minute" : "minutes"} ago`;
  const h = Math.round(m / 60);
  if (h < 24) return `${h} ${h === 1 ? "hour" : "hours"} ago`;
  const d = Math.round(h / 24);
  if (d === 1) return "yesterday";
  if (d < 30) return `${d} days ago`;
  return new Date(iso).toLocaleDateString();
}

export function exactTime(iso: string | null): string {
  return iso ? new Date(iso).toLocaleString() : "";
}
