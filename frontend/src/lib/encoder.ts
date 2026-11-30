import type { Capabilities } from "./api";

/** UI_SPEC v4 §10: what this machine's video encoder means for the screens. One helper, shared by the
 * Compress card (Settings) and the menu's Compress items: a chip, the sentence, and whether video can
 * be encoded at all (Test and Compress are disabled when it cannot). */
export interface EncoderView {
  /** unknown: never looked; probing: looking now; ready: hardware or software encoder; cpu: software only, slow;
   * none: no working video encoder. */
  state: "unknown" | "probing" | "ready" | "cpu" | "none";
  /** The chip word and its tone (styles.css chip-needs_you, chip-problem), or null when there is none. */
  chip: { text: string; tone: "needs_you" | "problem" } | null;
  /** The server's words for the encoder, or "Checking what this machine can encode with…" while it looks. */
  sentence: string;
  /** False when no working video encoder exists: Test and Compress then show this sentence as their description. */
  canEncodeVideo: boolean;
}

export function encoderView(c: Capabilities | undefined | null): EncoderView {
  if (!c || c.state !== "ready") {
    return {
      state: c?.state === "probing" ? "probing" : "unknown",
      chip: null,
      sentence: "Checking what this machine can encode with…",
      canEncodeVideo: false,
    };
  }
  if (!c.hevc.available) {
    return { state: "none", chip: { text: "No video encoder", tone: "problem" }, sentence: c.words, canEncodeVideo: false };
  }
  if (c.hevc.cpu_mode) {
    return { state: "cpu", chip: { text: "CPU mode: slow", tone: "needs_you" }, sentence: c.words, canEncodeVideo: true };
  }
  return { state: "ready", chip: null, sentence: c.words, canEncodeVideo: true };
}
