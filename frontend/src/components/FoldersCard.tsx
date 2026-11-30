import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, keys, type BrowseResult, type Libraries } from "../lib/api";
import { useCard, type CardReg } from "../lib/saveRegistry";

/** UI_SPEC §4 Folders card and the SPEC §4.9 folder browser (folders only, inside the
 * browse roots). Reference: design/Settings.dc.html. */

type Key = "movie" | "tv" | "anime" | "new";
const FIELDS: { key: Key; label: string; help: string }[] = [
  { key: "movie", label: "Movies folder", help: "Sorted movies go here, one folder per movie." },
  { key: "tv", label: "TV folder", help: "Sorted shows go here, as Series › Season folders." },
  { key: "anime", label: "Anime folder", help: "Sorted anime goes here, as Series › Season folders." },
  { key: "new", label: "New files folder (optional)", help: "Where downloads arrive. mediaMaster watches it and sorts what it finds." },
];

export default function FoldersCard({ reg }: { reg?: CardReg }) {
  const qc = useQueryClient();
  const { data, isPending, isError, error } = useQuery({ queryKey: keys.libraries, queryFn: () => api<Libraries>("/libraries") });
  // Edits start from the saved folders (no effect needed: the card renders on first pass).
  const [edited, setPaths] = useState<Record<Key, string> | null>(null);
  // One path per category in this card (the first folder of each list; several folders come with Part 5).
  const first = (rows: { path: string }[] | undefined) => rows?.[0]?.path ?? "";
  const saved = data ? { movie: first(data.movie), tv: first(data.tv), anime: first(data.anime), new: first(data.new) } : null;
  const paths = edited ?? saved;
  const [picking, setPicking] = useState<Key | null>(null);

  const dirty = !!saved && !!paths && FIELDS.some((f) => (paths[f.key] ?? "") !== (saved[f.key] ?? ""));
  useCard(reg, "folders", dirty, async () => {
    const view = await api<Libraries>("/libraries", { method: "PUT", body: JSON.stringify(paths) });
    qc.setQueryData(keys.libraries, view);
    setPaths(null); // the card shows the saved folders again
    qc.invalidateQueries({ queryKey: keys.summary });
  });

  return (
    <section className="mm-card" aria-labelledby="h-folders">
      <div>
        <h2 id="h-folders">Folders</h2>
        <p className="mm-muted">mediaMaster sorts your media into these folders. Pick each one with Browse or type the path.</p>
      </div>
      {isPending || !paths ? (
        <p className="mm-muted">{isError ? `Could not load folders. ${error?.message}` : "Loading folders…"}</p>
      ) : (
        FIELDS.map((f) => (
          <div className="mm-key" key={f.key}>
            <label htmlFor={`folder-${f.key}`} className="mm-label">{f.label}</label>
            <div className="mm-help">{f.help}</div>
            <div className="mm-key-row">
              <input id={`folder-${f.key}`} type="text" value={paths[f.key]} placeholder="No folder chosen"
                onChange={(e) => setPaths({ ...paths, [f.key]: e.target.value })} spellCheck={false} />
              <button type="button" className="mm-btn" aria-expanded={picking === f.key}
                onClick={() => setPicking(picking === f.key ? null : f.key)}>
                Browse
              </button>
            </div>
            {picking === f.key && (
              <FolderPicker start={paths[f.key] || null} label={f.label}
                onPick={(p) => { setPaths({ ...paths, [f.key]: p }); setPicking(null); }}
                onCancel={() => setPicking(null)} />
            )}
          </div>
        ))
      )}
      {data?.warnings.map((w) => <p key={w} className="mm-warn" role="note">{w}</p>)}
    </section>
  );
}

export function FolderPicker(props: { start: string | null; label: string; onPick: (p: string) => void; onCancel: () => void }) {
  const [path, setPath] = useState<string | null>(props.start);
  const { data, isPending, error } = useQuery({
    queryKey: ["fs", path],
    queryFn: () => api<BrowseResult>(`/fs/browse${path ? `?path=${encodeURIComponent(path)}` : ""}`),
    retry: false,
  });
  // A typed path that does not exist yet: fall back to the browse roots.
  useEffect(() => {
    if (error && path) setPath(null);
  }, [error, path]);
  return (
    <div className="picker" role="group" aria-label={`Choose the ${props.label}`}>
      <div className="picker-head">
        <span className="picker-path">{data?.path ?? "Folders you can use"}</span>
        {data?.parent && (
          <button type="button" className="mm-btn" onClick={() => setPath(data.parent)}>Up one folder</button>
        )}
        {data?.path && !data.parent && (
          <button type="button" className="mm-btn" onClick={() => setPath(null)}>All roots</button>
        )}
      </div>
      {isPending ? (
        <p className="mm-muted">Loading…</p>
      ) : (
        <ul className="picker-list">
          {(data?.folders ?? []).map((f) => (
            <li key={f.path}>
              <button type="button" className="picker-item" onClick={() => setPath(f.path)}>
                <svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinejoin="round">
                  <path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" />
                </svg>
                {f.name}
              </button>
            </li>
          ))}
          {data && data.folders.length === 0 && <li className="mm-muted">No folders inside.</li>}
        </ul>
      )}
      <div className="picker-actions">
        <button type="button" className="mm-primary" disabled={!data?.path} onClick={() => data?.path && props.onPick(data.path)}>
          Use this folder
        </button>
        <button type="button" className="mm-btn" onClick={props.onCancel}>Cancel</button>
      </div>
    </div>
  );
}
