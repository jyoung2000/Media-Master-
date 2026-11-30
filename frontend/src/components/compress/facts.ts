// The compress facts of a Files row, read the way the screens show them (UI_SPEC v4 §2.5, v3 §10).
// The Files listing sends a candidate's `test` as the JSON text the database holds (listing.py), so
// it is parsed here; a row with an object is taken as it is.
import type { CompressQuality, CompressTest } from "../../lib/api";
import { plural, qualityKept, qualityScores, qualityShortfall } from "../../lib/format";

export function parseTest(raw: unknown): CompressTest | null {
  if (raw == null || raw === "") return null;
  if (typeof raw === "string") {
    try { return parseTest(JSON.parse(raw)); } catch { return null; }
  }
  return typeof raw === "object" ? (raw as CompressTest) : null;
}

/** "about 40 %" and the speed, for the row's saving column; null until a Test ran. */
export function testSaving(t: CompressTest | null): { pct: string; fps: string } | null {
  if (!t || t.status !== "done" || t.est_saving_pct == null) return null;
  return { pct: `about ${Math.round(t.est_saving_pct)} %`, fps: t.fps ? `${Math.round(t.fps)} fps` : "" };
}

/** "Test on 3 samples · picture checked: SSIM 0.93, worst frame 0.91", or the first score that
 * would be refused. Null when the test has no picture check. */
export function testWords(t: CompressTest | null, becomes?: string | null): string | null {
  const q = t?.quality;
  if (!t || t.status !== "done" || !q) return null;
  const on = t.samples ? `Test on ${plural(t.samples, "sample", "samples")}` : "Test";
  const short = qualityShortfall(q);
  const head = becomes ? `becomes ${becomes.slice(becomes.lastIndexOf("."))} · ` : "";
  return q.passed || !short
    ? `${head}${on} · picture checked: ${qualityScores(q)}`
    : `${head}${on} · the picture would change visibly (${short}), so this quality would be refused for this file`;
}

/** The line of a Done file: "Every frame kept · picture checked: SSIM 0.93, worst frame 0.91". */
export function doneWords(q: CompressQuality | null | undefined): string | null {
  return q && q.passed ? qualityKept(q) : null;
}
