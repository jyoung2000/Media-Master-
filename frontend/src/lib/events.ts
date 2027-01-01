import { useEffect } from "react";
import { useQueryClient, type QueryClient } from "@tanstack/react-query";
import { keys, type CompressJob, type CompressStatus, type Job, type PublicSettings, type SizeRow } from "./api";
import { isStale, mergeSizes, putJob } from "./activity";
import { jobKey } from "./api_history_settings";

/** Query families that show lists or counts (refetched when a change to files or history lands). */
const SHARES = ["shares"] as const;
const EPISODES = ["arr", "episodes"] as const;
const SONARR_LISTS = [["arr", "recent"], ["arr", "library"], ["arr", "review", "sonarr"]] as const;
const LIST_KEYS: readonly (readonly string[])[] = [
  keys.summary, keys.browse, keys.suspicious, keys.pane, keys.selection, ["folder-series"], keys.files, keys.folderFiles, ["file"], keys.duplicates,
  keys.history, keys.quarantine, keys.journal, keys.libraries,
];

type Family = readonly string[];
type Schedule = (...families: Family[]) => void;
const streams = new WeakMap<QueryClient, { source: EventSource; schedule: Schedule }>();

/** The HTTP response and the corresponding event can arrive in either order. */
export function refreshAfterChange(qc: QueryClient, answer: unknown) {
  const stream = streams.get(qc);
  const status = (answer as { job?: Job } | null)?.job?.status;
  // A queued job has not changed the library yet. Completion (or reconnect)
  // refreshes its rows. Without a live stream, keep the immediate fallback.
  if (stream?.source.readyState === EventSource.OPEN && status &&
      ["counting", "queued", "running"].includes(status)) return;
  const families = [...LIST_KEYS, keys.settings, keys.compress];
  if (stream) stream.schedule(...families);
  else for (const queryKey of families) void qc.invalidateQueries({ queryKey });
}

/** One EventSource per signed-in tab (plan §3.7, UI_SPEC v4 §5). Nothing here polls: `job` and `sizes`
 * are written into the cache as they come; other events refetch the lists they touch. A changed
 * epoch, a gap in `seq` or `resync` refetches everything shown. Short bursts share a refresh. */
export function useLiveUpdates(enabled: boolean) {
  const qc = useQueryClient();
  useEffect(() => {
    if (!enabled) return;
    const es = new EventSource("/api/v1/events");
    let opened = false;
    let closed = false;
    let timer: number | undefined;
    let epoch: string | null = null;
    let seq: number | null = null;
    let lastFlush = -Infinity;
    const pending = new Set<Family>();
    const running = new Set<Family>();
    // Only one read per family at a time. A change during a slow read
    // schedules one trailing refresh instead of cancelling that read.
    const flush = () => {
      timer = undefined;
      lastFlush = performance.now();
      for (const queryKey of pending) {
        if (running.has(queryKey)) continue;
        pending.delete(queryKey);
        running.add(queryKey);
        const active = qc.getQueryCache().findAll({ queryKey, type: "active", fetchStatus: "fetching" });
        void Promise.allSettled(active.map(query => query.promise)).then(() => {
          if (!closed) return qc.invalidateQueries({ queryKey }, { cancelRefetch: false });
        }).finally(() => {
          running.delete(queryKey);
          if (pending.has(queryKey)) schedule(queryKey);
        });
      }
    };
    const schedule: Schedule = (...families) => {
      if (closed) return;
      for (const family of families) pending.add(family);
      if (timer !== undefined || families.every(family => running.has(family))) return;
      // Fast first response, bounded request rate during scans and share progress.
      timer = window.setTimeout(flush, Math.max(32, 160 - (performance.now() - lastFlush)));
    };
    streams.set(qc, { source: es, schedule });
    const refresh = () => schedule(...LIST_KEYS);
    const refetchAll = () => schedule(...LIST_KEYS, keys.activity, keys.sizes, keys.compress,
      keys.imdbDataset, keys.budget, keys.sources, keys.speech, keys.settings, SHARES, EPISODES, ...SONARR_LISTS);
    es.onopen = () => {
      if (opened) refetchAll();
      opened = true;
    };
    // A gap or a new server epoch requires fresh snapshots.
    const track = (raw: unknown): void => {
      const d = (raw ?? {}) as { seq?: unknown; epoch?: unknown };
      if (typeof d.epoch !== "string" || typeof d.seq !== "number") return;
      const gap = seq !== null && d.seq > seq + 1;
      if ((epoch !== null && d.epoch !== epoch) || gap) refetchAll();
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
      // Job events contain totals. The per-episode outcomes live in a
      // separate authenticated endpoint, read only while a dialog is open.
      if (d.kind === "sonarr_episodes") schedule(EPISODES);
      // A job that finished changes what the lists show (its files, its history change).
      if (d.status === "done" || d.status === "stopped" || d.status === "failed") {
        refresh();
        if (String(d.kind ?? "").startsWith("compress")) schedule(keys.compress);
        if (d.kind === "sonarr_episodes") schedule(...SONARR_LISTS);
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
      refetchAll();
    });
    es.addEventListener("shares", (e) => { track(parse(e)); schedule(SHARES); });
    es.addEventListener("share_views", (e) => { track(parse(e)); schedule(SHARES); });
    es.addEventListener("summary", (e) => { track(parse(e)); refresh(); });
    es.addEventListener("files", (e) => { track(parse(e)); refresh(); });
    es.addEventListener("scan", (e) => { track(parse(e)); refresh(); });
    es.addEventListener("suspicious", (e) => { track(parse(e)); refresh(); });
    es.addEventListener("duplicates", (e) => { track(parse(e)); refresh(); });
    // Phase 8: a change was recorded or finished (History list, quarantine count).
    es.addEventListener("history", (e) => {
      track(parse(e));
      schedule(keys.history, keys.quarantine);
    });
    // Phase 2 and 7 (Settings cards): the source budget and the speech model refresh on their events.
    es.addEventListener("sources", (e) => {
      const d = parse(e) as { dataset?: string } | null;
      track(d);
      if (d?.dataset === "imdb") {
        qc.invalidateQueries({ queryKey: keys.imdbDataset });
        return;
      }
      schedule(keys.budget, keys.sources);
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
      if (d.type === "scan" && d.state === "progress" && typeof d.seen === "number") {
        const seen = d.seen;
        qc.setQueryData<CompressStatus>(keys.compressStatus, (s) =>
          s && { ...s, scan: { ...s.scan, scanning: true, seen } });
        return;
      }
      schedule(keys.compress, ...LIST_KEYS);
    });
    return () => {
      closed = true;
      streams.delete(qc);
      pending.clear();
      window.clearTimeout(timer);
      es.close();
    };
  }, [enabled, qc]);
}
