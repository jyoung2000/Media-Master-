import { useState } from "react";
import { post } from "../../lib/api";
import { filtersOf, type FilesQuery } from "./model";
import type { Sel } from "./selection";

interface Preview {
  eligible: number;
  skipped: number;
  reasons: Record<string, number>;
  file_ids: number[];
  preview_token: string;
  ops: { op: string; src: string; dst: string }[];
}

function summary(p: Preview) {
  const reasons = Object.entries(p.reasons).map(([why, n]) => `${why}: ${n}`).join(" · ");
  return `${p.eligible} eligible · ${p.skipped} skipped${reasons ? ` — ${reasons}` : ""}`;
}

export function AutoSort({ f, sel, track }: { f: FilesQuery; sel: Sel; track: (job: unknown) => void }) {
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const keys = sel.all ? sel.except : Object.keys(sel.rows);
  const mode = sel.all ? "all" : keys.length ? "selected" : "view";
  const body = { view: "left", folder: f.folder, library: f.library, q: f.q, ...filtersOf(f), mode, keys };
  const scope = mode === "selected" ? "Selected rows only" : mode === "all" ? `Select all except ${keys.length} rows` : "Entire filtered view";

  async function run() {
    if (busy) return;
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const plan = await post<Preview>("/plans/auto-sort", { ...body, preview: true });
      if (!plan.file_ids.length) { setMessage("Nothing to sort. " + summary(plan)); return; }
      if (!plan.preview_token) throw new Error("Could not verify the files. Try again.");
      track(await post("/plans/auto-sort?async=true", {
        ...body, preview: false, file_ids: plan.file_ids, preview_token: plan.preview_token,
      }));
      setMessage("Sorting " + plan.file_ids.length + " files. " + summary(plan));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return <>
    <div className="dup2-mode">
      <button type="button" className="btn" data-testid="left-auto-sort" disabled={busy}
        onClick={() => run()}>{busy ? "Checking…" : "Auto-sort"}</button>
      <span className="small">{scope} · Undo in History for 7 days</span>
    </div>
    {error && <p className="files-note error" role="alert">{error}</p>}
    {message && <p role="status" className="files-note">{message}</p>}
  </>;
}
