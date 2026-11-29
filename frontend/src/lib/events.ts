import { useEffect } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { keys, type CompressJob, type CompressStatus, type PublicSettings } from "./api";

/** One EventSource per signed-in session; server pushes replace polling (UI_SPEC §2 "live"). */
export function useLiveUpdates(enabled: boolean) {
  const qc = useQueryClient();
  useEffect(() => {
    if (!enabled) return;
    const es = new EventSource("/api/v1/events");
    let timer: number | undefined;
    // Bursts of events (a scan, a batch of sorts) collapse into one refresh.
    const refresh = () => {
      window.clearTimeout(timer);
      timer = window.setTimeout(() => {
        qc.invalidateQueries({ queryKey: keys.summary });
        qc.invalidateQueries({ queryKey: keys.browse });
        qc.invalidateQueries({ queryKey: ["file"] });
        qc.invalidateQueries({ queryKey: keys.duplicates });
      }, 250);
    };
    es.addEventListener("summary", refresh);
    es.addEventListener("files", refresh);
    es.addEventListener("scan", refresh);
    es.addEventListener("duplicates", refresh);
    // Phase 8: a change was recorded or finished (History list, quarantine banner).
    let hTimer: number | undefined;
    es.addEventListener("history", () => {
      window.clearTimeout(hTimer);
      hTimer = window.setTimeout(() => {
        qc.invalidateQueries({ queryKey: keys.history });
        qc.invalidateQueries({ queryKey: keys.quarantine });
      }, 250);
    });
    es.addEventListener("settings", (e) => {
      qc.setQueryData<PublicSettings>(keys.settings, JSON.parse((e as MessageEvent).data));
    });
    // Phase 9 (plan §5.12): one `compress` event. Progress of the running file is written into
    // the cached status (no request per second); everything else refetches, at most 4 times/s.
    let cTimer: number | undefined;
    const lastStatus = new Map<number, string>();
    const refreshCompress = () => {
      if (cTimer !== undefined) return;
      cTimer = window.setTimeout(() => {
        cTimer = undefined;
        qc.invalidateQueries({ queryKey: keys.compress });
      }, 250);
    };
    es.addEventListener("compress", (e) => {
      let d: { type?: string; state?: string; seen?: number } & Partial<CompressJob>;
      try {
        d = JSON.parse((e as MessageEvent).data);
      } catch {
        return;
      }
      if (d.type === "job" && d.id != null && d.kind) {
        const job = d as CompressJob;
        const changed = lastStatus.get(job.id) !== job.status;
        lastStatus.set(job.id, job.status);
        if (lastStatus.size > 500) lastStatus.clear();
        if (!changed && job.status === "running") {
          qc.setQueryData<CompressStatus>(keys.compressStatus, (s) => {
            const q = s?.queues[job.kind];
            if (!s || !q || (q.current && q.current.id !== job.id)) return s;
            return { ...s, queues: { ...s.queues, [job.kind]: { ...q, current: job } } };
          });
          return;
        }
      }
      if (d.type === "scan" && d.state === "progress") {
        qc.setQueryData<CompressStatus>(keys.compressStatus, (s) =>
          s ? { ...s, scan: { ...s.scan, scanning: true, seen: d.seen ?? s.scan.seen } } : s);
        return;
      }
      refreshCompress();
    });
    return () => {
      window.clearTimeout(timer);
      window.clearTimeout(hTimer);
      window.clearTimeout(cTimer);
      es.close();
    };
  }, [enabled, qc]);
}
