import { useState } from "react";
import { createPortal } from "react-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, keys, type PublicSettings } from "../lib/api";
import { ConfirmDialog } from "./ConfirmDialog";

export function useQuarantine() {
  const settings = useQuery({ queryKey: keys.settings, queryFn: () => api<PublicSettings>("/settings") });
  return settings.data?.quarantine_enabled;
}

/** Both entry points edit the same setting immediately. Never display an optimistic safety state. */
export function QuarantineSwitch() {
  const enabled = useQuarantine();
  const qc = useQueryClient();
  const [confirm, setConfirm] = useState(false);
  const save = useMutation({
    mutationFn: (value: boolean) => api<PublicSettings>("/settings", {
      method: "PATCH",
      body: JSON.stringify({ quarantine_enabled: value }),
    }),
    onSuccess: (settings) => {
      qc.setQueryData(keys.settings, settings);
      void qc.invalidateQueries({ queryKey: keys.history });
      setConfirm(false);
    },
  });
  const error = save.error?.message;
  return (
    <>
      <button type="button" role="switch" aria-label="Quarantine" aria-checked={enabled === true}
        className="quarantine-switch" disabled={enabled === undefined || save.isPending}
        title="Send deleted files and duplicates to quarantine for at least 7 days"
        onClick={() => {
          save.reset();
          if (enabled) setConfirm(true);
          else save.mutate(true);
        }}>
        <span className="qs-track" aria-hidden="true" />
        Quarantine {save.isPending || enabled === undefined ? "…" : enabled ? "on" : "off"}
      </button>
      {!confirm && error && <span role="alert" className="error">{error}</span>}
      {confirm && createPortal(
        <ConfirmDialog title="Turn off quarantine?" confirm="Turn off quarantine" cancel="Keep on"
          danger busy={save.isPending} error={error}
          onCancel={() => { if (!save.isPending) { save.reset(); setConfirm(false); } }}
          onConfirm={() => save.mutate(false)}>
          <p>Future deletions, including duplicates, will be permanent after you confirm them.
            History will record them, but you won’t be able to restore the files.</p>
          <p>Files already in quarantine keep their current protection.</p>
        </ConfirmDialog>, document.body)}
    </>
  );
}
