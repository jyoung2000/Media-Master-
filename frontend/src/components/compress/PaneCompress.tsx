// The compress block of the Files pane (UI_SPEC v4 §2.5): the state of the file, what its test measured
// and, for a Done file, the picture check of its job ("Every frame kept · picture checked: SSIM …").
import type { Row } from "../files/model";
import { doneWords, testWords } from "./facts";
import { formatSize } from "../../lib/format";
import "../../styles_compress.css";

const STATE_WORD = { can_shrink: "Can be made smaller", queued: "In the queue", compressed: "Done", skipped: "Skipped" } as const;

export function PaneCompress({ row }: { row: Row }) {
  const c = row.compress;
  if (!c) return null;
  const kept = c.state === "compressed" ? doneWords(c.job?.quality) : null;
  const measured = c.state === "can_shrink" ? testWords(c.test, c.becomes) : null;
  const state = c.state === "skipped" ? `Skipped: ${c.skipped_reason ?? ""}` : STATE_WORD[c.state];
  return (
    <dl className="facts compress-facts">
      <dt>{row.kind === "image" ? "Optimize" : "Compress"}</dt>
      <dd>{state}</dd>
      {c.saving_bytes != null && c.saving_bytes > 0 && <><dt>Saved</dt><dd>{formatSize(c.saving_bytes)}</dd></>}
      {measured && (<><dt>Checked and measured</dt><dd>{measured}</dd></>)}
      {kept && (<><dt>Checked</dt><dd>{kept}</dd></>)}
    </dl>
  );
}
