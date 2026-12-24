import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, keys, type BrowseResult, type FolderRow, type Libraries } from "../lib/api";
import { useCard, type CardReg } from "../lib/saveRegistry";
import { ConfirmDialog } from "./ConfirmDialog";

/** UI_SPEC v4 §4 Folders: library folders and the New files inbox, add another, Remove with its
 * question, and "New titles go here" (one radio per Movies, TV and Anime list). Saved through
 * PUT /libraries; the server's validation words name both folders and show beside the list. */

type Cat = "movie" | "tv" | "anime" | "mixed" | "other" | "new";
const CATS: { key: Cat; label: string; one: string; need: string; help: string }[] = [
  { key: "movie", label: "Movies", one: "Movies folder", need: "at least one", help: "Sorted movies go to these folders. Movies already in another of your Movies folders stay where they are." },
  { key: "tv", label: "TV", one: "TV folder", need: "at least one", help: "Sorted shows go to these folders, as Series › Season folders." },
  { key: "anime", label: "Anime", one: "Anime folder", need: "at least one", help: "Sorted anime goes to these folders, as Series › Season folders." },
  { key: "other", label: "Other", one: "Other folder", need: "optional", help: "Matched titles move into Movies, TV or Anime with clean names. This changes download paths. Uncertain matches stay for review." },
  { key: "mixed", label: "Mixed", one: "Mixed folder", need: "optional", help: "Keep movies, TV and anime together. Each file uses its matched naming pattern and stays in this library." },
  { key: "new", label: "New files", one: "New files folder", need: "optional", help: "Where downloads arrive. mediaMaster watches these folders and sorts what it finds." },
];
const NEW_TITLE_HELP: Partial<Record<Cat, string>> = {
  movie: "New movies go to this folder. Movies already in another of your Movies folders stay where they are.",
  tv: "New shows go to this folder. Shows already in another of your TV folders stay where they are.",
  anime: "New anime goes to this folder. Anime already in another of your Anime folders stay where they are.",
};

type Row = { key: string; id: number | null; path: string; new_titles: boolean };
type Lists = Record<Cat, Row[]>;

const toLists = (d: Libraries): Lists => {
  const one = (rows: FolderRow[] | undefined, cat: Cat): Row[] => {
    const list = rows ?? [];
    // One folder per category takes the new titles; the first when the server marks none.
    const pick = cat === "new" || cat === "other" ? -1 : Math.max(0, list.findIndex((r) => r.new_titles));
    return list.map((r, i) => ({ key: r.key, id: r.id, path: r.path, new_titles: i === pick }));
  };
  return { movie: one(d.movie, "movie"), tv: one(d.tv, "tv"), anime: one(d.anime, "anime"), mixed: one(d.mixed, "mixed"), other: one(d.other, "other"), new: one(d.new, "new") };
};

const same = (a: Lists, b: Lists) => (Object.keys(a) as Cat[]).every((c) =>
  a[c].length === b[c].length && a[c].every((r, i) => r.path === b[c][i].path && r.new_titles === b[c][i].new_titles && r.id === b[c][i].id));

export default function FoldersCard({ reg }: { reg?: CardReg }) {
  const qc = useQueryClient();
  const { data, isPending, isError, error } = useQuery({ queryKey: keys.libraries, queryFn: () => api<Libraries>("/libraries") });
  const saved = data ? toLists(data) : null;
  const [edited, setEdited] = useState<Lists | null>(null);
  const lists = edited ?? saved;
  const [picking, setPicking] = useState<{ cat: Cat; index: number } | null>(null);
  const [askRemove, setAskRemove] = useState<{ cat: Cat; index: number } | null>(null);
  const [problem, setProblem] = useState<string | null>(null);

  const dirty = !!saved && !!lists && !same(saved, lists);
  useCard(reg, "folders", dirty, async () => {
    if (!lists) return;
    const body = {
      movie: lists.movie.map((r) => ({ id: r.id, key: r.key, path: r.path.trim(), new_titles: r.new_titles })),
      tv: lists.tv.map((r) => ({ id: r.id, key: r.key, path: r.path.trim(), new_titles: r.new_titles })),
      anime: lists.anime.map((r) => ({ id: r.id, key: r.key, path: r.path.trim(), new_titles: r.new_titles })),
      other: lists.other.map((r) => ({ id: r.id, key: r.key, path: r.path.trim() })),
      mixed: lists.mixed.map((r) => ({ id: r.id, key: r.key, path: r.path.trim() })),
      new: lists.new.map((r) => ({ id: r.id, key: r.key, path: r.path.trim() })),
    };
    const view = await api<Libraries>("/libraries", { method: "PUT", body: JSON.stringify(body) });
    qc.setQueryData(keys.libraries, view);
    setEdited(null);
    setProblem(null);
    qc.invalidateQueries({ queryKey: keys.summary });
  });

  const put = (next: Lists) => setEdited(next);
  const setRow = (cat: Cat, index: number, patch: Partial<Row>) => {
    if (!lists) return;
    put({ ...lists, [cat]: lists[cat].map((r, i) => (i === index ? { ...r, ...patch } : r)) });
  };
  const chooseNew = (cat: Cat, index: number) => {
    if (!lists) return;
    put({ ...lists, [cat]: lists[cat].map((r, i) => ({ ...r, new_titles: i === index })) });
  };
  const add = (cat: Cat) => {
    if (!lists) return;
    put({ ...lists, [cat]: [...lists[cat], { key: "", id: null, path: "", new_titles: false }] });
  };
  const remove = (cat: Cat, index: number) => {
    if (!lists) return;
    const rows = lists[cat].filter((_, i) => i !== index);
    // The "New titles go here" radio stays on one folder: the first when the chosen one is removed.
    if (cat !== "new" && rows.length && !rows.some((r) => r.new_titles)) rows[0] = { ...rows[0], new_titles: true };
    put({ ...lists, [cat]: rows });
    setAskRemove(null);
  };

  return (
    <section className="mm-card hs-folders" aria-labelledby="h-folders" id="folders">
      <div>
        <h2 id="h-folders">Folders</h2>
        <p className="mm-muted">mediaMaster sorts your media into these folders. Pick each one with Browse or type the path.</p>
      </div>
      {isPending || !lists ? (
        <p className="mm-muted">{isError ? `Could not load folders. ${error?.message}` : "Loading folders…"}</p>
      ) : (
        CATS.map((c) => (
          <fieldset key={c.key} className="mm-fieldset hs-list" aria-describedby={`help-${c.key}`}>
            <legend>{c.label} <span className="mm-muted">({c.need})</span></legend>
            <p id={`help-${c.key}`} className="mm-help">{c.help}</p>
            {lists[c.key].length === 0 && <p className="mm-muted">No {c.label.toLowerCase()} folder yet.</p>}
            {lists[c.key].map((r, i) => {
              const id = `${c.key}-${i}`;
              return (
                <div className="hs-folder-row" key={`${c.key}-${r.id ?? "new"}-${i}`}>
                  <div className="mm-key-row">
                    <label htmlFor={`folder-${id}`} className="sr-only">{c.one} {i + 1}</label>
                    <input id={`folder-${id}`} type="text" value={r.path} placeholder="No folder chosen" spellCheck={false}
                      onChange={(e) => setRow(c.key, i, { path: e.target.value })} />
                    <button type="button" className="mm-btn" aria-expanded={picking?.cat === c.key && picking.index === i}
                      onClick={() => setPicking(picking?.cat === c.key && picking.index === i ? null : { cat: c.key, index: i })}>
                      Browse
                    </button>
                    <button type="button" className="mm-btn danger" onClick={() => setAskRemove({ cat: c.key, index: i })}>
                      Remove
                    </button>
                  </div>
                  {c.key !== "new" && c.key !== "mixed" && c.key !== "other" && (
                    <label className="hs-radio">
                      <input type="radio" name={`newtitles-${c.key}`} checked={r.new_titles} onChange={() => chooseNew(c.key, i)} />
                      New titles go here
                    </label>
                  )}
                  {picking?.cat === c.key && picking.index === i && (
                    <FolderPicker start={r.path || null} label={c.one}
                      onPick={(p) => { setRow(c.key, i, { path: p }); setPicking(null); }}
                      onCancel={() => setPicking(null)} />
                  )}
                </div>
              );
            })}
            {c.key !== "new" && c.key !== "mixed" && c.key !== "other" && lists[c.key].length > 0 && (
              <p className="mm-help">{NEW_TITLE_HELP[c.key]}</p>
            )}
            <div className="mm-key-row">
              <button type="button" className="mm-btn" onClick={() => add(c.key)}>
                Add another {c.label === "New files" ? "New files" : c.label} folder
              </button>
            </div>
          </fieldset>
        ))
      )}
      {problem && <p className="mm-warn" role="alert">{problem}</p>}
      {data?.warnings.map((w) => <p key={w} className="mm-warn" role="note">{w}</p>)}
      {askRemove && lists && (
        <ConfirmDialog title="Stop using this folder?" confirm="Stop using it" cancel="Keep it" danger
          onCancel={() => setAskRemove(null)} onConfirm={() => remove(askRemove.cat, askRemove.index)}>
          <p>Stop using this folder? Files in it stay where they are. mediaMaster stops watching and sorting it.</p>
          <p className="mm-muted">{lists[askRemove.cat][askRemove.index]?.path}</p>
        </ConfirmDialog>
      )}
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
