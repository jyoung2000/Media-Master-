import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, keys, post, type SuspiciousList as List, type SuspiciousRow } from "../lib/api";
import { formatSize, relativeTime } from "../lib/format";
import { ConfirmDialog } from "./ConfirmDialog";
import { useSaySo } from "./SaySo";
import { midTrim } from "../lib/format";

/** The Suspicious files tab (user request 2026-11-30): what the security check found, where each
 *  file is, when it arrived, and the two ways to get rid of it — Remove, which moves it to
 *  quarantine so it can be restored, and Force delete, which removes it for good and always asks
 *  first. Heuristics only: no signature database, so the words say what was noticed, not a verdict. */

const WORST: Record<string, string> = { high: "Likely harmful", medium: "Worth a look", low: "Odd" };

function when(row: SuspiciousRow): string {
  const first = row.first_seen_at ?? row.file_created_at ?? row.file_changed_at;
  return first ? relativeTime(first) : "not known";
}

export default function SuspiciousFiles() {
  const qc = useQueryClient();
  const saySo = useSaySo();
  const list = useQuery({
    queryKey: keys.suspicious,
    queryFn: () => api<List>("/suspicious?limit=200"),
  });
  const [note, setNote] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [ask, setAsk] = useState<SuspiciousRow | null>(null);
  const refresh = () => {
    qc.invalidateQueries({ queryKey: keys.suspicious });
    qc.invalidateQueries({ queryKey: keys.summary });
    qc.invalidateQueries({ queryKey: keys.browse });
  };

  const check = useMutation({
    mutationFn: () => post<{ job: unknown }>("/suspicious/scan"),
    onSuccess: () => { setNote("Checked your library."); refresh(); },
    onError: (e: Error) => setError(e.message),
  });

  // Remove follows preview mode: while it is on, the shared preview dialog lists the move first and
  // nothing changes until "Apply" (SPEC §17.1). Closing the dialog resolves with null.
  const remove = useMutation({
    mutationFn: (row: SuspiciousRow) =>
      saySo<{ moved: number; refused: { path: string; reason: string }[] }>("/suspicious/remove", { ids: [row.id] }),
    onSuccess: (r, row) => {
      setError(null);
      if (r === null) return;
      setNote(r.moved
        ? `Moved “${row.name}” to quarantine. You can restore it from Quarantine.`
        : (r.refused[0]?.reason ?? "It was left in place."));
      refresh();
    },
    onError: (e: Error) => setError(e.message),
  });

  /** Force delete: the confirmation first, then the server's preview of this one file, then the
   *  delete with that preview's token. No token, no deletion. */
  const force = useMutation({
    mutationFn: async (row: SuspiciousRow) => {
      const body = { ids: [row.id] };
      const prev = await post<{ preview_token: string; count: number; ops: { reason: string | null }[] }>(
        "/suspicious/delete?preview=true", body);
      // The server refused it: say why it refused, not just that it did.
      if (prev.count === 0) throw new Error(prev.ops?.[0]?.reason ?? "This file cannot be deleted now; check again.");
      return post<{ deleted: number; refused: { path: string; reason: string }[] }>(
        `/suspicious/delete?preview=false&preview_token=${encodeURIComponent(prev.preview_token)}`, body);
    },
    onSuccess: (r, row) => {
      setError(null);
      setNote(r.deleted ? `Deleted “${row.name}” for good.` : (r.refused[0]?.reason ?? "It was left in place."));
      refresh();
    },
    onError: (e: Error) => setError(e.message),
  });

  const busy = check.isPending || remove.isPending || force.isPending;
  const rows = list.data?.items ?? [];
  const counts = list.data?.counts;

  return (
    <section className="sus" aria-label="Suspicious files">
      <div className="sus-top">
        <h2 className="sus-h">Suspicious files</h2>
        <button type="button" className="btn" disabled={busy} onClick={() => { setNote(null); check.mutate(); }}>
          {check.isPending ? "Checking…" : "Check my library"}
        </button>
      </div>
      <p className="muted small">
        Programs, scripts and files dressed up as something else. This is a check on names and
        content, not a virus scanner: have a look before you remove anything.
      </p>
      {counts && counts.total > 0 && (
        <p className="small" role="status">
          {counts.high} likely harmful · {counts.medium} worth a look · {counts.low} odd
        </p>
      )}
      {note && <p className="files-note" role="status">{note}</p>}
      {error && <p className="error" role="alert">{error}</p>}
      {list.isPending && <p className="muted small">Loading…</p>}
      {!list.isPending && rows.length === 0 && (
        <p className="muted" role="status">Nothing suspicious was found in your library.</p>
      )}
      {rows.length > 0 && (
        <table className="sus-table">
          <caption className="sr-only">Suspicious files, worst first</caption>
          <thead>
            <tr>
              <th scope="col">File</th>
              <th scope="col">Where</th>
              <th scope="col">What was noticed</th>
              <th scope="col">Arrived</th>
              <th scope="col">Size</th>
              <th scope="col">Do</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.id} className={`sus-row sus-${row.severity}`}>
                <th scope="row" className="sus-name">
                  <span className={`sus-tag sus-tag-${row.severity}`}>{WORST[row.severity] ?? row.severity}</span>
                  <span className="sus-file" title={row.name}>{midTrim(row.name, 44)}</span>
                </th>
                <td className="sus-where" title={row.folder}>{midTrim(row.folder, 40)}</td>
                <td className="sus-why">{row.why}</td>
                <td className="sus-when">
                  {when(row)}
                  <span className="muted small sus-dates">
                    {row.first_seen_at ? "first seen " + relativeTime(row.first_seen_at) : "not in the library list"}
                    {row.file_changed_at ? ` · file dated ${relativeTime(row.file_changed_at)}` : ""}
                  </span>
                </td>
                <td className="sus-size">{formatSize(row.size)}</td>
                <td className="sus-do">
                  <button type="button" className="btn" disabled={busy} onClick={() => { setNote(null); remove.mutate(row); }}>
                    Remove
                  </button>
                  <button type="button" className="btn btn-danger" disabled={busy} onClick={() => { setNote(null); setAsk(row); }}>
                    Force delete…
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {ask && (
        <ConfirmDialog
          title="Delete permanently?"
          confirm="Delete permanently"
          cancel="Cancel"
          danger
          busy={force.isPending}
          onCancel={() => setAsk(null)}
          onConfirm={() => { const row = ask; setAsk(null); force.mutate(row); }}
        >
          <p>
            “{ask.name}” is removed for good, with no copy in quarantine. It cannot be restored
            afterwards. Use Remove instead if you want to be able to put it back.
          </p>
        </ConfirmDialog>
      )}
    </section>
  );
}
