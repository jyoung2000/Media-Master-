import { useEffect } from "react";
import { useQueryClient, type QueryClient } from "@tanstack/react-query";
import { keys, type CompressJob, type CompressStatus, type Job, type PublicSettings, type SizeRow } from "./api";
import { isStale, mergeSizes, putJob } from "./activity";
import { jobKey } from "./api_history_settings";

/** Query families that show lists or counts (refetched when a change to files or history lands). */
const LIST_KEYS: readonly (readonly string[])[] = [
  keys.summary, keys.browse, keys.files, keys.folderFiles, ["file"], keys.duplicates,
  keys.history, keys.quarantine, keys.journal, keys.libraries,
];

/** Everything the screens show, refetched after a resync, a gap or a changed epoch (plan §3.7). */
function refetchAll(qc: QueryClient) {
  for (const k of [...LIST_KEYS, keys.activity, keys.sizes, keys.compress, keys.imdbDataset]) qc.invalidateQueries({ queryKey: k });
}

/** One EventSource per signed-in tab (plan §3.7, UI_SPEC v4 §5). Nothing here polls: `job` and `sizes`
 * are written into the cache as they come; other events refetch the lists they touch. A changed
 * epoch, a gap in `seq` or `resync` refetches everything shown. The 250 ms gathering of bursts is
 * a debounce, not a poll. */
export function useLiveUpdates(enabled: boolean) {
  const qc = useQueryClient();
  useEffect(() => {
    if (!enabled) return;
    const es = new EventSource("/api/v1/events");
    // A reconnect may have missed events: read the snapshot again (plan §3.7). The first open does not.
    let opened = false;
    es.onopen = () => {
      if (opened) refetchAll(qc);
      opened = true;
    };
    let timer: number | undefined;
    let epoch: string | null = null;
    let seq: number | null = null;
    const debounced = (fn: () => void) => {
      window.clearTimeout(timer);
      timer = window.setTimeout(fn, 250);
    };
    // Bursts of file events collapse into one refresh of the lists.
    const refresh = () =>
      debounced(() => {
        for (const k of LIST_KEYS) qc.invalidateQueries({ queryKey: k });
      });
    /** Returns false when the event is out of order (the snapshot was refetched instead). */
    const track = (raw: unknown): void => {
      const d = (raw ?? {}) as { seq?: unknown; epoch?: unknown };
      if (typeof d.epoch !== "string" || typeof d.seq !== "number") return;
      const gap = seq !== null && d.seq > seq + 1;
      if ((epoch !== null && d.epoch !== epoch) || gap) refetchAll(qc);
      epoch = d.epoch;
      seq = d.seq;
    };
    const parse = (e: Event): unknown => {
      try {
        return JSON.parse((e as MessageEvent).data);
      } catch {
        return null;
      }
    };
    es.addEventListener("job", (e) => {
      const d = parse(e) as Job & { seq?: number; epoch?: string };
      track(d);
      if (!d || typeof d.id !== "number") return;
      // an older revision of this job than one already applied (out of order): ignored
      if (isStale(d, typeof d.epoch === "string" ? d.epoch : epoch)) return;
      putJob(qc, d);
      // The History and Settings cards read one job by its key (useJob); the same event fills it.
      qc.setQueryData(jobKey(d.id), d);
      // A job that finished changes what the lists show (its files, its history change).
      if (d.status === "done" || d.status === "stopped" || d.status === "failed") {
        // A compress job's measured numbers are saved as the job closes: the list asks now and once more.
        if (String(d.kind ?? "").startsWith("compress")) {
          for (const k of LIST_KEYS) qc.invalidateQueries({ queryKey: k });
          window.setTimeout(() => { for (const k of LIST_KEYS) qc.invalidateQueries({ queryKey: k }); }, 400);
        } else refresh();
      }
    });
    es.addEventListener("sizes", (e) => {
      const d = parse(e) as { rows?: SizeRow[]; seq?: number; epoch?: string } | null;
      track(d);
      const rows = d?.rows ?? [];
      qc.setQueryData<{ rows: SizeRow[] }>(keys.sizes, (old) => ({ rows: mergeSizes(old?.rows, rows) }));
    });
    es.addEventListener("resync", (e) => {
      track(parse(e));
      refetchAll(qc);
    });
    es.addEventListener("summary", (e) => { track(parse(e)); refresh(); });
    es.addEventListener("files", (e) => { track(parse(e)); refresh(); });
    es.addEventListener("scan", (e) => { track(parse(e)); refresh(); });
    es.addEventListener("duplicates", (e) => { track(parse(e)); refresh(); });
    // Phase 8: a change was recorded or finished (History list, quarantine count).
    es.addEventListener("history", (e) => {
      track(parse(e));
      debounced(() => {
        qc.invalidateQueries({ queryKey: keys.history });
        qc.invalidateQueries({ queryKey: keys.quarantine });
      });
    });
    // Phase 2 and 7 (Settings cards): the source budget and the speech model refresh on their events.
    es.addEventListener("sources", (e) => {
      const d = parse(e) as { dataset?: string } | null;
      track(d);
      if (d?.dataset === "imdb") {
        qc.invalidateQueries({ queryKey: keys.imdbDataset });
        return;
      }
      debounced(() => {
        qc.invalidateQueries({ queryKey: keys.budget });
        qc.invalidateQueries({ queryKey: keys.sources });
      });
    });
    es.addEventListener("speech", (e) => {
      track(parse(e));
      qc.invalidateQueries({ queryKey: keys.speech });
    });
    es.addEventListener("settings", (e) => {
      track(parse(e));
      qc.setQueryData<PublicSettings>(keys.settings, parse(e) as PublicSettings);
    });
    // Phase 9: `compress` progress is written into the cached status; everything else refetches.
    let cTimer: number | undefined;
    es.addEventListener("compress", (e) => {
      const d = parse(e) as { type?: string; state?: string; seen?: number; seq?: number; epoch?: string } & Partial<CompressJob> | null;
      track(d);
      if (!d) return;
      if (d.type === "job" && d.id != null && d.kind && d.status === "running") {
        qc.setQueryData<CompressStatus>(keys.compressStatus, (s) => {
          const q = s?.queues[d.kind as "video" | "image"];
          if (!s || !q || (q.current && q.current.id !== d.id)) return s;
          return { ...s, queues: { ...s.queues, [d.kind as "video" | "image"]: { ...q, current: d as CompressJob } } };
        });
        return;
      }
      if (cTimer === undefined) {
        cTimer = window.setTimeout(() => {
          cTimer = undefined;
          qc.invalidateQueries({ queryKey: keys.compress });
          // A finished test or job changes the Files rows too (their compress line and saving).
          for (const k of LIST_KEYS) qc.invalidateQueries({ queryKey: k });
        }, 250);
      }
    });
    return () => {
      window.clearTimeout(timer);
      window.clearTimeout(cTimer);
      es.close();
    };
  }, [enabled, qc]);
}
