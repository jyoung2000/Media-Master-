import { useState } from "react";
import { Link } from "react-router-dom";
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
  const on = settings.data ? settings.data.dry_run !== false : true;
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
        {on ? "On" : "Off"}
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

/** Header links to the other screens (UI_SPEC v3 §1: Browse, Compress, History, Settings). */
export function HeaderLinks({ here }: { here: "browse" | "compress" | "history" | "settings" }) {
  return (
    <nav className="header-links" aria-label="Screens">
      {here !== "browse" && <Link to="/" className="btn">Files</Link>}
      <Link to="/compress" className="btn" aria-current={here === "compress" ? "page" : undefined}>Compress</Link>
      <Link to="/history" className="btn" aria-current={here === "history" ? "page" : undefined}>History</Link>
      <Link to="/settings" className="btn" aria-current={here === "settings" ? "page" : undefined}>Settings</Link>
    </nav>
  );
}
