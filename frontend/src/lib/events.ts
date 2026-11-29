import { useEffect } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { keys, type PublicSettings } from "./api";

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
    return () => {
      window.clearTimeout(timer);
      es.close();
    };
  }, [enabled, qc]);
}
