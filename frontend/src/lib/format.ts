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
