// History's words for Compress changes (UI_SPEC v3 §8.1, kept): a picture run is "optimized", never
// "compressed"; a file's name is its own name, not the job's temporary `.mm-compress.part`.
import { countWords } from "../HistoryPane";

export const PICTURE = /\.(png|jpe?g|webp)$/i;

/** The name a file row shows: the final name of the compressed file. */
export const opName = (name: string) => name.replace(/\.mm-compress\.part$/, "");

/** "Compressed" or "Optimized" for a compress row of a file (the picture's extension decides). */
export const compressWord = (name: string) => (PICTURE.test(opName(name)) ? "Optimized" : "Compressed");

/** A change's counts in words. A picture run says "N optimized", not "N compressed". */
export function changeWords(c: { kind: string; title: string; counts: Record<string, number> }): string {
  if (c.kind !== "compress" || !/^Optimized /.test(c.title) || !c.counts.compressed) return countWords(c.counts);
  const { compressed, ...rest } = c.counts;
  return countWords({ ...rest, optimized: compressed });
}
