import { useState } from "react";
import { NavLink } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, keys, type PublicSettings } from "../lib/api";

/** Phase 8 (UI_SPEC v2 §2): the preview mode switch in every header. Saves `dry_run` at
 * once (no Save button); other open tabs follow over SSE. Turning it off asks first. */
export function PreviewSwitch() {
  const qc = useQueryClient();
  const settings = useQuery({ queryKey: keys.settings, queryFn: () => api<PublicSettings>("/settings") });
  const [asking, setAsking] = useState(false);
  const save = useMutation({
    mutationFn: (v: boolean) => api<PublicSettings>("/settings", { method: "PATCH", body: JSON.stringify({ dry_run: v }) }),
    onSuccess: (s) => qc.setQueryData(keys.settings, s),
  });
  // Until the settings are read the switch says nothing: it is not "on" by default (a click would then be
  // misread), and it is disabled (below).
  const loaded = !!settings.data;
  const on = loaded && settings.data?.dry_run !== false;
  return (
    <div className="preview-switch">
      {on && (
        <div className="preview-pill" title="Nothing changes on disk until you apply it from a preview.">
          Preview mode: nothing moves until you say so
        </div>
      )}
      <span className="switch-label" id="preview-switch-label">Preview mode</span>
      <button type="button" role="switch" aria-checked={on} aria-labelledby="preview-switch-label"
        className={on ? "hdr-switch on" : "hdr-switch"} disabled={save.isPending || !settings.data}
        onClick={() => (on ? setAsking(true) : save.mutate(true))}>
        {loaded ? (on ? "On" : "Off") : "…"}
      </button>
      {asking && (
        <div className="confirm switch-confirm" role="alertdialog" aria-label="Turn off preview mode">
          <span>Turn off preview mode? Sorting and deletions will change files on disk.</span>
          <button type="button" className="btn-danger" onClick={() => { save.mutate(false); setAsking(false); }}>
            Turn off
          </button>
          <button type="button" className="btn" onClick={() => setAsking(false)}>Keep it on</button>
        </div>
      )}
      {save.error && <p className="error" role="alert">{(save.error as Error).message}</p>}
    </div>
  );
}

/** The header links: exactly Files · History · Settings (UI_SPEC v4 §1). The current one is marked
 * by NavLink (aria-current="page"). `here` is kept for the pages that still pass it. */
export function HeaderLinks(_props: { here?: string }) {
  return (
    <nav className="header-links" aria-label="Screens">
      <NavLink to="/" end className="btn nav-link">Files</NavLink>
      <NavLink to="/history" className="btn nav-link">History</NavLink>
      <NavLink to="/settings" className="btn nav-link">Settings</NavLink>
    </nav>
  );
}
