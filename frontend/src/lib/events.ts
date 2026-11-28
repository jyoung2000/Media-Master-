import { useEffect } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { keys, type PublicSettings } from "./api";

/** One EventSource per signed-in session; server pushes replace polling. */
export function useLiveUpdates(enabled: boolean) {
  const qc = useQueryClient();
  useEffect(() => {
    if (!enabled) return;
    const es = new EventSource("/api/v1/events");
    es.addEventListener("summary", () => qc.invalidateQueries({ queryKey: keys.summary }));
    es.addEventListener("settings", (e) => {
      qc.setQueryData<PublicSettings>(keys.settings, JSON.parse((e as MessageEvent).data));
    });
    return () => es.close();
  }, [enabled, qc]);
}
