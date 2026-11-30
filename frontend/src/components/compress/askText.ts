// The words of the Compress question (UI_SPEC v3 §10, kept): what each video becomes, where the
// original goes and for how long, and the check it must pass. Built from the settings in effect now.
import type { PublicSettings } from "../../lib/api";
import type { Row } from "../files/model";

const PRESET_NAME: Record<string, string> = { transparent: "Transparent", balanced: "Balanced", smaller: "Smaller" };

export function compressVideoDetail(rows: Row[], s: PublicSettings): string {
  const preset = PRESET_NAME[s.compress_preset ?? "transparent"] ?? "Transparent";
  const days = s.compress_keep_originals_days ?? 7;
  const changes = rows.filter((r) => r.compress?.becomes).length;
  const parts = [
    `Each video is re-encoded to HEVC (quality: ${preset}) and checked. Each video is compared with its original, frame by frame, before it replaces it.`,
    "The check needs SSIM of at least 0.91 on average and 0.89 on its worst frame; a video below that is refused and left as it was.",
    `The original moves to quarantine for ${days} days, so you can restore it.`,
    changes > 0 ? `${changes} of them ${changes === 1 ? "becomes a .mkv file" : "become new container files (for example .mkv)"}.` : "",
    "Files that cannot be made smaller are skipped, with the reason.",
  ];
  return parts.filter(Boolean).join(" ");
}
