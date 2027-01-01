import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api, post } from "../../lib/api";
import { ReleaseChoices } from "../ReleaseChoices";
import { LibraryEpisodeBatch } from "../EpisodeBatch";
import { isMissing, managerNames, useConnections, useLibrary, type ArrMode, type Library, type LibraryItem, type Results } from "../../lib/arr";
import type { Row } from "./model";
import "../../styles_arr.css";

export type OpenReleases = (row: Row, mode: ArrMode, itemKey?: string) => void;

interface Options {
  profiles: { id: number; name: string; upgrades: boolean }[];
  languages: string[];
  roots: string[];
}

const labels = {
  owned: "In library", missing: "Missing", queued: "In queue", upcoming: "Not released",
  untracked: "Missing · Add to Radarr", excluded: "Excluded", locked: "Locked",
  local: "Local copy", unavailable: "Unavailable",
};

type Filter = "all" | "missing" | "owned";

function missingItems(items: LibraryItem[]) {
  // Keep specials available without burying regular episodes under season zero.
  const special = (item: LibraryItem) => Number(item.code.startsWith("S00E"));
  return items.filter(isMissing).sort((a, b) => special(a) - special(b));
}

function dialogTitle(picking: boolean, item: LibraryItem | undefined, data: Library | undefined, filter: Filter) {
  if (picking) return "Choose a title";
  if (!data) return "Check the library";
  if (item) {
    if (item.state === "owned") return "Find a better version";
    if (item.state === "untracked") return "Add to Radarr";
    if (item.state === "missing") return "Request a download";
    return labels[item.state];
  }
  if (filter === "owned") return "Find better versions";
  if (filter === "missing") return data.service === "sonarr" ? "Missing episodes" : "Missing movies";
  return data.service === "sonarr" ? "Series episodes" : "Movie collection";
}

export function MissingItems({ row, open }: { row: Row; open: OpenReleases }) {
  const settings = useConnections().data;
  const connected = row.mediaKind === "movie" ? settings?.radarr : row.mediaKind === "series"
    ? settings?.sonarr : settings?.sonarr || settings?.radarr;
  const { query } = useLibrary(row, !!connected);
  if (!connected || !query.data) return null;
  const { service, items } = query.data;
  const missing = missingItems(items);
  if (!missing.length) return null;
  return (
    <section className="arr-missing" aria-label="Missing from library">
      <h3>{missing.length} missing {service === "sonarr" ? "from series" : "from collection"}</h3>
      {missing.slice(0, 4).map(item =>
        <button type="button" key={item.key} className="arr-gap" onClick={() => open(row, "missing", item.key)}>
          <span>{item.code}</span><span>{item.title}</span><span aria-hidden="true">＋</span>
        </button>)}
      <button className="arr-link" type="button" onClick={() => open(row, "all")}>
        View {service === "sonarr" ? "series" : "collection"} in full
      </button>
    </section>
  );
}

export function ReleaseDialog({ row, mode, itemKey, onClose }: {
  row: Row; mode: ArrMode; itemKey?: string; onClose: () => void;
}) {
  const box = useRef<HTMLDialogElement>(null);
  const [identity, selectTitle] = useState<number>();
  const [term, setTerm] = useState("");
  const { folder, titles, match, query } = useLibrary(row, true, identity);
  const picking = titles.length > 0 && !match;
  const needle = term.trim().toLocaleLowerCase();
  const matches = picking && needle ? titles.filter(t => t.title.toLocaleLowerCase().includes(needle)) : titles;
  const [choice, choose] = useState<string | null | undefined>(itemKey);
  const initialFilter = mode === "upgrade" ? "owned" : mode;
  const [filter, setFilter] = useState<Filter>(initialFilter);
  const [writing, setWriting] = useState(false);
  const [batch, setBatch] = useState<Library>();
  useEffect(() => {
    const el = box.current!;
    el.showModal();
    return () => el.close();
  }, []);
  const data = query.data;
  const items = data?.items ?? [];
  const gaps = missingItems(items);
  const owned = items.filter(i => i.state === "owned");
  const selected = items.filter(i => i.selected);
  const item = choice === undefined && mode === "upgrade" && row.kind === "file" && selected.length === 1
    ? selected[0] : items.find(i => i.key === choice);
  const visible = filter === "missing" ? gaps : filter === "owned" ? owned : items;
  const title = batch ? "Missing episodes" : dialogTitle(picking, item, data, filter);
  return (
    <dialog ref={box} className="arr-dialog" aria-labelledby="arr-title"
      onCancel={e => { e.preventDefault(); if (!writing) onClose(); }}>
      <div className="arr-header">
        <div><h2 id="arr-title">{title}</h2>
          <div className="muted">{batch ? "Sonarr · " + batch.title
            : data ? managerNames[data.service] + " · " + data.title : match?.title ?? row.name}</div>
        </div>
        <button type="button" className="btn" disabled={writing} onClick={onClose}>Close</button>
      </div>
      {batch ? <LibraryEpisodeBatch data={batch} back={() => setBatch(undefined)} close={onClose} setWriting={setWriting} /> : <>
      {folder.isLoading && <p role="status">Checking the folder…</p>}
      {folder.error && <div className="arr-tools">
        <p role="alert" className="error">{folder.error.message}</p>
        <button className="btn" onClick={() => folder.refetch()}>Try again</button>
      </div>}
      {folder.isSuccess && !titles.length && <p role="status">
        No matched titles in this folder. Scan the folder and match a video first.
      </p>}
      {picking && <>
        <input className="arr-filter" type="search" aria-label="Filter titles" placeholder="Filter titles…"
          value={term} onChange={e => setTerm(e.target.value)} />
        {matches.length ? <div className="arr-list">
          {matches.map(t => <button key={t.identity_id} type="button" className="arr-item arr-title-choice"
            onClick={() => selectTitle(t.identity_id)}>
            <strong>{t.title}{t.year ? ` (${t.year})` : ""}</strong>
            <span className="arr-status">{t.kind === "series" ? "Series" : "Movie"}</span>
          </button>)}
        </div> : <p role="status">No matching titles.</p>}
      </>}
      {titles.length > 1 && match && !item && <button type="button" className="arr-link" disabled={writing}
        onClick={() => { selectTitle(undefined); choose(null); setFilter(initialFilter); }}>
        ← Choose another title
      </button>}
      {query.isLoading && <p role="status">Checking the library…</p>}
      {query.error && <p role="alert" className="error">{query.error.message}</p>}
      {!data && query.error && <div className="arr-tools">
        <Link to="/settings#downloads" onClick={onClose}>Sonarr and Radarr settings</Link>
        <button className="btn" onClick={() => query.refetch()}>Try again</button>
      </div>}
      {data && item && <>
        <button type="button" className="arr-link" disabled={writing} onClick={() => choose(null)}>← Back to list</button>
        <RequestForm key={item.key + (item.state === "untracked" ? "-add" : "")} data={data} item={item} setWriting={setWriting} />
      </>}
      {data && !item && <>
        <div className="arr-tools">
          <label>Show
            <select value={filter} onChange={e => setFilter(e.target.value as typeof filter)}>
              <option value="all">All ({items.length})</option>
              <option value="missing">Missing ({gaps.length})</option>
              <option value="owned">Available to check ({owned.length})</option>
            </select>
          </label>
          {data.service === "sonarr" && filter !== "owned" && gaps.length > 0 &&
            <button type="button" className="btn-primary" disabled={query.isFetching}
              onClick={() => setBatch(data)}>Select episodes</button>}
          <button className="btn" onClick={() => query.refetch()} disabled={query.isFetching}>
            {query.isFetching ? "Refreshing…" : "Refresh"}
          </button>
        </div>
        {filter === "missing" ? <p className="muted" role="status">
          {gaps.length ? data.service === "sonarr" ? "Open one episode to review releases, or select episodes by season." : "Choose a movie to review it."
            : data.service === "sonarr" ? "No missing aired episodes found." : "No missing released movies found."}
        </p> : <p className="muted">Choose an existing file to check for upgrades.</p>}
        {filter !== "missing" && items.some(i => i.state === "local") &&
          <p className="muted">Import local copies into {managerNames[data.service]} to compare their quality.</p>}
        {!visible.length && filter !== "missing" && <p role="status">No titles in this view.</p>}
        {!!visible.length && <div className="arr-list">
          {visible.map(i => <button type="button" key={i.key} disabled={!isMissing(i) && i.state !== "owned"}
            className={"arr-item" + (isMissing(i) ? " arr-absent" : "")} onClick={() => choose(i.key)}>
            <span className="arr-code">{i.code}</span><strong>{i.title}</strong>
            <span className="arr-status">{i.state === "owned" && i.quality || labels[i.state]}</span>
          </button>)}
        </div>}
      </>}
      </>}
    </dialog>
  );
}

function RequestForm({ data, item, setWriting }: {
  data: Library; item: LibraryItem; setWriting: (value: boolean) => void;
}) {
  const qc = useQueryClient();
  const service = data.service;
  const name = managerNames[service];
  const adding = item.state === "untracked";
  const upgrading = item.state === "owned";
  const options = useQuery({
    queryKey: ["arr", "options", service, adding], retry: false,
    queryFn: () => api<Options>("/arr/options/" + service + "?roots=" + adding),
  });
  const [profile, setProfile] = useState(item.profile_id);
  const [root, setRoot] = useState("");
  const [audio, setAudio] = useState("English");
  const [subtitles, setSubtitles] = useState("");
  const [index, setIndex] = useState(0);
  const target = { identity_id: data.identity_id, key: item.key, profile_id: profile };
  const search = useMutation({
    mutationFn: () => post<Results>("/arr/search", { ...target, state: item.state, audio,
      subtitles: subtitles || null }),
    onSuccess: () => setIndex(0),
  });
  const submit = useMutation({
    mutationFn: () => adding ? post("/arr/add-movie", { ...target, root })
      : post("/arr/request", { ticket: search.data?.ticket, index }),
    onMutate: () => setWriting(true),
    onSuccess: () => {
      if (adding) return qc.invalidateQueries({ queryKey: ["arr", "library"] });
      qc.setQueriesData<Library>({ queryKey: ["arr", "library"] }, old => old && ({
        ...old, items: old.items.map(i => i.key === item.key ? { ...i, state: "queued" as const } : i),
      }));
      return qc.invalidateQueries({ queryKey: ["arr", "library"], refetchType: "none" });
    },
    onSettled: () => setWriting(false),
  });
  const presets = options.data?.profiles ?? [];
  const languages = options.data?.languages ?? [];
  const preset = presets.find(p => p.id === profile);
  const busy = search.isPending || submit.isPending;
  const reset = () => { search.reset(); submit.reset(); };
  const ready = !!preset && (adding ? !!root : languages.includes(audio)
    && (!subtitles || languages.includes(subtitles)));
  const releases = search.data?.releases;
  return (
    <div className="arr-form">
      <h3>{item.code} · {item.title}</h3>
      {submit.isSuccess ? <p className="arr-success" role="status">{adding
        ? "Added to Radarr. Refresh the collection to check for releases."
        : name + " accepted the request. Check its queue for progress."}</p>
      : !isMissing(item) && !upgrading ? <p>{item.state === "local"
        ? "Import this local file into " + name + " to compare its quality."
        : labels[item.state] + ". Refresh the library to check again."}</p>
      : options.isPending ? <p role="status">Loading {name} presets…</p>
      : options.error ? <p role="alert" className="error">{options.error.message}</p>
      : <>
        {upgrading && <p>Current quality: <strong>{item.quality || "Unknown"}</strong></p>}
        <div className="arr-fields">
          <label>{name} preset
            <select value={profile} disabled={busy} onChange={e => { setProfile(Number(e.target.value)); reset(); }}>
              {!preset && <option value={profile}>Choose a preset</option>}
              {presets.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}
            </select>
          </label>
          {adding ? <label>Radarr root folder
            <select value={root} disabled={busy} onChange={e => { setRoot(e.target.value); reset(); }}>
              <option value="">Choose a folder</option>
              {options.data.roots.map(r => <option key={r}>{r}</option>)}
            </select>
          </label> : <>
            <label>Audio language
              <select value={audio} disabled={busy} onChange={e => {
                setAudio(e.target.value);
                if (audio === "English" && !subtitles && languages.includes("English")) setSubtitles("English");
                reset();
              }}>
                {!languages.includes(audio) && <option value={audio}>Choose a language</option>}
                {languages.map(s => <option key={s}>{s}</option>)}
              </select>
            </label>
            <label>Subtitle language
              <select value={subtitles} disabled={busy} onChange={e => { setSubtitles(e.target.value); reset(); }}>
                <option value="">No preference</option>
                {languages.map(s => <option key={s}>{s}</option>)}
              </select>
            </label>
          </>}
        </div>
        {adding ? <>
          <p>This adds the movie unmonitored, using the selected preset. You can then choose languages and search before requesting a download.</p>
          {!options.data.roots.length && <p className="error">Add an accessible root folder in Radarr first.</p>}
          <button className="btn-primary" disabled={busy || !ready} onClick={() => submit.mutate()}>
            {busy ? "Adding…" : "Add to Radarr"}
          </button>
        </> : <>
          <p className="muted">This preset filters releases for this search. The saved {name} profile stays unchanged.</p>
          {subtitles && <p className="muted">Only listings tagged with {subtitles} subtitles will appear. Release labels can be incomplete or inaccurate.</p>}
          {upgrading && preset && !preset.upgrades && <p role="status">Comparison only. To request an upgrade, enable upgrades in {name} under Settings → Profiles.</p>}
          <button type="button" className="btn" disabled={busy || !ready} onClick={() => { submit.reset(); search.mutate(); }}>
            {search.isPending ? "Searching…" : upgrading ? "Search for upgrades" : "Search releases"}
          </button>
          {search.error && <p role="alert" className="error">{search.error.message}</p>}
          {releases && !releases.length && <p role="status">No {upgrading ? "better versions" : "approved releases"} match these choices.</p>}
          {releases && releases.length > 0 && !submit.error && <>
            <ReleaseChoices releases={releases} index={index} select={setIndex} busy={busy}
              unavailable={preset?.upgrades ? name + " has not approved this release." : "Comparison only"} />
            {upgrading && search.data?.ticket && <p>{name} may replace the current file when it imports this upgrade.</p>}
            {search.data?.ticket && releases[index]?.requestable && <button className="btn-primary" disabled={busy} onClick={() => submit.mutate()}>
              {submit.isPending ? "Requesting…" : upgrading ? "Request upgrade" : "Request download"}
            </button>}
          </>}
        </>}
        {submit.error && <p role="alert" className="error">{submit.error.message}</p>}
      </>}
    </div>
  );
}
