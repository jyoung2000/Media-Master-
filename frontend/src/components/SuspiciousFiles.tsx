import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, keys, post, type SuspiciousList as List, type SuspiciousRow } from "../lib/api";
import { formatSize, relativeTime } from "../lib/format";
import { useSaySo } from "./SaySo";
import { midTrim } from "../lib/format";

/** Permanent removal requires a separate confirmation in SaySo. */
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

  const remove = useMutation({
    mutationFn: (row: SuspiciousRow) =>
      saySo<{ moved: number; deleted: number; refused: { path: string; reason: string }[] }>("/suspicious/remove", { ids: [row.id] }),
    onSuccess: (r, row) => {
      setError(null);
      if (r === null) return;
      setNote(r.deleted ? "Deleted permanently. This cannot be undone." : r.moved
        ? `Moved “${row.name}” to quarantine. You can restore it from Quarantine.`
        : (r.refused[0]?.reason ?? "It was left in place."));
      refresh();
    },
    onError: (e: Error) => setError(e.message),
  });

  const busy = check.isPending || remove.isPending;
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
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}
