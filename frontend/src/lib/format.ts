import type { CompressQuality } from "./api";

export function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let v = bytes / 1024;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i++;
  }
  // UI_SPEC v4 §2.1: three significant digits everywhere (1.84 TB, 96.0 GB, 612 GB).
  return `${v.toPrecision(3)} ${units[i]}`;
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

/** Phase 9: "1 h 30 min", "52 min", "40 s" (how long a file takes to compress). */
export function formatEta(seconds: number | null | undefined): string {
  if (seconds == null || !isFinite(seconds) || seconds < 0) return "";
  const s = Math.round(seconds);
  if (s < 60) return `${Math.max(1, s)} s`;
  const m = Math.round(s / 60);
  if (m < 60) return `${m} min`;
  const h = Math.floor(m / 60);
  return m % 60 ? `${h} h ${m % 60} min` : `${h} h`;
}

/** Phase 9: video bitrate in plain units. */
export function formatBitrate(bits: number | null | undefined): string {
  if (!bits || bits <= 0) return "";
  if (bits >= 1e6) return `${(bits / 1e6).toFixed(bits >= 1e7 ? 0 : 1)} Mbps`;
  return `${Math.round(bits / 1e3)} kbps`;
}

export const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

// --- Phase 9: the measured picture check (plan §5.7, §6.6) ---

/** Shown rounded down, as the server sends them: a failing score never reads as its threshold. */
const down = (x: number, digits: number) => (Math.floor(x * 10 ** digits + 1e-6) / 10 ** digits).toFixed(digits);

/** "SSIM 0.93, worst frame 0.91": how alike the new picture and the original are (1 = identical). */
export function qualityScores(q: CompressQuality): string {
  if (q.ssim == null) return q.psnr != null ? `PSNR ${down(q.psnr, 1)} dB` : "";
  return `SSIM ${down(q.ssim, 2)}${q.ssim_min != null ? `, worst frame ${down(q.ssim_min, 2)}` : ""}`;
}

/** The first score under its threshold, in the server's order and form:
 * "average PSNR 33.8 dB, needed 35 dB". Empty when every score passes. */
export function qualityShortfall(q: CompressQuality): string {
  const n = q.needed;
  if (q.ssim != null && q.ssim < n.ssim) return `average SSIM ${down(q.ssim, 3)}, needed ${n.ssim}`;
  if (q.ssim_min != null && q.ssim_min < n.ssim_min) return `worst-frame SSIM ${down(q.ssim_min, 3)}, needed ${n.ssim_min}`;
  if (q.psnr != null && q.psnr < n.psnr) return `average PSNR ${down(q.psnr, 1)} dB, needed ${n.psnr} dB`;
  if (q.psnr_min != null && q.psnr_min < n.psnr_min) return `worst-frame PSNR ${down(q.psnr_min, 1)} dB, needed ${n.psnr_min} dB`;
  return "";
}

/** Every score with what was needed, for a tooltip. */
export function qualityDetail(q: CompressQuality): string {
  const n = q.needed;
  const parts = [`${q.frames} ${q.frames === 1 ? "frame" : "frames"} compared with the original`];
  if (q.ssim != null) parts.push(`average SSIM ${down(q.ssim, 4)} (needed ${n.ssim})`);
  if (q.ssim_min != null) parts.push(`worst frame ${down(q.ssim_min, 4)} (needed ${n.ssim_min})`);
  if (q.psnr != null) parts.push(`average PSNR ${down(q.psnr, 2)} dB (needed ${n.psnr})`);
  if (q.psnr_min != null) parts.push(`worst frame ${down(q.psnr_min, 2)} dB (needed ${n.psnr_min})`);
  if (q.vmaf != null) parts.push(`VMAF ${down(q.vmaf, 1)}`);
  return `${parts.join(", ")}.`;
}

/** A finished job's result line: "Every frame kept · picture checked: SSIM 0.93, worst frame 0.91". */
export const qualityKept = (q: CompressQuality) => `Every frame kept · picture checked: ${qualityScores(q)}`;
