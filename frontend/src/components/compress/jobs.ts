// The compress jobs the Files screen reads (video jobs, newest first). The listing names a file's job
// only by the file's own path, so a container change (.avi to .mkv) finds none: a job is matched to a
// row by the new file's path (`out_path`) too (UI_SPEC v4 §2.5, v3 §10).
import { useQuery } from "@tanstack/react-query";
import { api, type CompressJob } from "../../lib/api";

/** The newest compress jobs of both kinds (videos and pictures). */
export function useVideoJobs(enabled: boolean) {
  return useQuery({
    queryKey: ["compress", "jobs", "all"],
    queryFn: () => api<{ items: CompressJob[] }>("/compress/jobs?limit=500"),
    enabled,
  });
}

/** The job of a row: the job the listing named, else the newest job whose new file is the row's file. */
export function jobFor(items: CompressJob[] | undefined, row: { path: string; compress: { job: { id: number } | null } | null }): CompressJob | null {
  if (!items) return null;
  const id = row.compress?.job?.id;
  if (id != null) {
    const j = items.find((x) => x.id === id);
    if (j) return j;
  }
  return items.find((x) => x.out_path === row.path && x.status === "done") ?? null;
}
