import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, keys, post, type DupGroup, type DupMember } from "../lib/api";
import { formatDuration, formatSize, langNames } from "../lib/format";

/** UI_SPEC §2 "Duplicate: Compare the copies": side-by-side specs, keeper preselected,
 *  approve or keep both. SPEC §8.4 / §8.5 rules: approval never deletes; deleting happens
 *  from the Duplicates view, checked again at that moment. */

function where(path: string): string {
  const parts = path.split("/");
  return parts.slice(-3).join("/");
}

type Row = [string, (m: DupMember) => string];

const WHERE: Row = ["Where", (m) => where(m.path)];
const SIZE: Row = ["Size", (m) => formatSize(m.size)];
const LENGTH: Row = ["Length", (m) => formatDuration(m.specs.duration) || "Not known"];
const BITRATE: Row = ["Bitrate", (m) => (m.specs.bitrate ? `${(m.specs.bitrate / 1e6).toFixed(1)} Mb/s` : "Not known")];
const AUDIO: Row = ["Audio", (m) => [m.specs.lossless_audio ? "lossless" : m.specs.audio_codec, m.specs.channels ? `${m.specs.channels} ch` : null]
  .filter(Boolean).join(" · ") || "Not known"];

/** Only the rows that mean something for the kind of file: a photo has no length or
 *  subtitles, a song has no resolution. Music and photos are compared too (SPEC §8.1). */
const ROWS_BY_KIND: Record<string, Row[]> = {
  image: [WHERE, ["Picture size", (m) => m.specs.resolution ?? "Not known"], SIZE],
  audio: [WHERE, AUDIO, ["Languages", (m) => langNames(m.specs.audio_langs) || "Not known"], LENGTH, BITRATE, SIZE],
  video: [
    WHERE,
    ["Quality", (m) => [m.specs.resolution, m.specs.source, m.specs.hdr].filter(Boolean).join(" · ") || "Not known"],
    ["Video", (m) => m.specs.video_codec ?? "Not known"],
    AUDIO,
    ["Languages", (m) => langNames(m.specs.audio_langs) || "Not known"],
    ["Subtitles", (m) => langNames(m.specs.sub_langs) || "None"],
    LENGTH,
    BITRATE,
    SIZE,
  ],
};

function rowsFor(members: DupMember[]): Row[] {
  const kind = members.find((m) => m.specs.kind)?.specs.kind ?? "video";
  return ROWS_BY_KIND[kind] ?? ROWS_BY_KIND.video;
}

export default function DuplicateCompare({ groupId, fileId }: { groupId: number; fileId: number }) {
  const qc = useQueryClient();
  const { data: g, isPending, error } = useQuery({
    queryKey: keys.dupGroup(groupId),
    queryFn: () => api<DupGroup>(`/duplicates/${groupId}`),
  });
  const [msg, setMsg] = useState<string | null>(null);
  const done = (text: string) => () => {
    setMsg(text);
    qc.invalidateQueries({ queryKey: keys.duplicates });
    qc.invalidateQueries({ queryKey: keys.summary });
    qc.invalidateQueries({ queryKey: keys.browse });
    qc.invalidateQueries({ queryKey: ["file"] });
  };
  const keeper = useMutation({
    mutationFn: (id: number) => api<DupGroup>(`/duplicates/${groupId}/keeper`, { method: "PUT", body: JSON.stringify({ keeper_id: id }) }),
    onSuccess: done("Keeper changed. Approve again to delete the other copy."),
  });
  const approve = useMutation({ mutationFn: () => post<DupGroup>(`/duplicates/${groupId}/approve`), onSuccess: done("Approved. Delete it from the Duplicates view; every check runs again then.") });
  const dismiss = useMutation({ mutationFn: () => post<DupGroup>(`/duplicates/${groupId}/dismiss`), onSuccess: done("Both copies stay. mediaMaster will not ask about these files again.") });
  if (isPending) return <p className="muted small">Loading the copies…</p>;
  if (error || !g) return <p className="error">{(error as Error)?.message ?? "Could not load the copies."}</p>;
  const members = g.members ?? [];
  const victims = members.filter((m) => m.action === "delete");
  const bytes = victims.reduce((a, m) => a + m.size, 0);
  const busy = keeper.isPending || approve.isPending || dismiss.isPending;
  const err = (keeper.error ?? approve.error ?? dismiss.error) as Error | null;
  return (
    <div className="compare" aria-label="Compare the copies">
      <p className="small">
        <strong>{g.label}</strong> · {g.kind === "exact" ? "identical files (same bytes)" : "the same title, different files"}
        {g.status === "approved" && " · approved"}
        {g.status === "stale" && " · changed since the scan"}
      </p>
      <div className="compare-scroll">
        <table>
          <thead>
            <tr>
              <th scope="col"><span className="sr-only">Fact</span></th>
              {members.map((m) => (
                <th scope="col" key={m.media_file_id}>
                  {m.media_file_id === fileId ? "This copy" : `Copy ${m.rank}`}
                  <span className={m.keeper ? "keep-tag" : "del-tag"}>{m.keeper ? "Keep" : m.action === "keep" ? "Keep" : "Delete"}</span>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rowsFor(members).map(([label, fn]) => (
              <tr key={label}><th scope="row">{label}</th>{members.map((m) => <td key={m.media_file_id}>{fn(m)}</td>)}</tr>
            ))}
            <tr>
              <th scope="row">Why</th>
              {members.map((m) => (
                <td key={m.media_file_id}>
                  {m.reasons.why}
                  {m.is_link && <span className="muted small"> Only the link is removed; its target stays.</span>}
                  {m.specs.linked && m.specs.linked.length > 0 && <span className="muted small"> Linked, no extra space.</span>}
                </td>
              ))}
            </tr>
            {g.status === "open" && (
              <tr>
                <th scope="row">Keeper</th>
                {members.map((m) => (
                  <td key={m.media_file_id}>
                    {m.keeper ? <span className="muted small">Kept{g.keeper_by === "rank" ? " (best ranked)" : ""}</span> : (
                      <button type="button" className="btn" disabled={busy} onClick={() => keeper.mutate(m.media_file_id)}>Keep this one</button>
                    )}
                  </td>
                ))}
              </tr>
            )}
          </tbody>
        </table>
      </div>
      {g.reason && <p className="note">{g.reason}</p>}
      {g.status === "open" && (
        <div className="actions">
          <button id="mm-dup-approve" type="button" className="btn-primary" disabled={busy || victims.length === 0} onClick={() => approve.mutate()}>
            Approve: delete {victims.length} {victims.length === 1 ? "copy" : "copies"} ({formatSize(bytes)})
          </button>
          <button type="button" className="btn" disabled={busy} onClick={() => dismiss.mutate()}>Keep both</button>
        </div>
      )}
      {g.status === "approved" && (
        <div className="actions">
          <button type="button" className="btn" disabled={busy} onClick={() => dismiss.mutate()}>Keep both instead</button>
        </div>
      )}
      <p className="muted small">
        Approving deletes nothing yet. When you delete from the Duplicates view, mediaMaster checks again that every file is unchanged,
        the kept copy plays, and the folder allows deletions{g.dry_run ? "; preview mode is on, so it only lists what would go" : ""}.
      </p>
      {msg && <p className="small" role="status">{msg}</p>}
      {err && <p className="error">{err.message}</p>}
    </div>
  );
}
