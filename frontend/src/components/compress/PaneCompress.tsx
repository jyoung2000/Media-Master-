// The compress block of the Files pane (UI_SPEC v4 §2.5): the state of the file, what its test measured
// and, for a Done file, the picture check of its job ("Every frame kept · picture checked: SSIM …").
import type { Row } from "../files/model";
import { doneWords, testWords } from "./facts";
import { jobFor, useVideoJobs } from "./jobs";
import "../../styles_compress.css";

const STATE_WORD = { can_shrink: "Can be made smaller", queued: "In the queue", compressed: "Done", skipped: "Skipped" } as const;

export function PaneCompress({ row }: { row: Row }) {
  const c = row.compress;
  // The job's own check, from the job list (the Files row carries only the job's id and status).
  const jobs = useVideoJobs(c?.state === "compressed");
  if (!c) return null;
  const job = jobFor(jobs.data?.items, row);
  const kept = c.state === "compressed" ? doneWords(job?.quality) : null;
  const measured = c.state === "can_shrink" ? testWords(c.test, c.becomes) : null;
  const state = c.state === "skipped" ? `Skipped: ${c.skipped_reason ?? ""}` : STATE_WORD[c.state];
  return (
    <dl className="facts compress-facts">
      <dt>Compress</dt>
      <dd>{state}</dd>
      {measured && (<><dt>Checked and measured</dt><dd>{measured}</dd></>)}
      {kept && (<><dt>Checked</dt><dd>{kept}</dd></>)}
    </dl>
  );
}
