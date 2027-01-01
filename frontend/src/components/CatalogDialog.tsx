import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, post } from "../lib/api";
import { managerNames, seasonNumber, type CatalogTitle, type Results, type TitleReview } from "../lib/arr";
import { useDownloadPreset } from "../lib/useDownloadPreset";
import { Glyph } from "./Explorer";
import { ReleaseChoices } from "./ReleaseChoices";
import { EpisodeBatch } from "./EpisodeBatch";
import { PresetFields } from "./PresetFields";
import "../styles_arr.css";

export function Poster({ title }: { title: CatalogTitle }) {
  const [failed, setFailed] = useState(false);
  const url = title.poster?.replace("https://image.tmdb.org/t/p/original/", "https://image.tmdb.org/t/p/w342/");
  return <span className="discover-poster" aria-hidden="true">
    {url && !failed ? <img src={url} loading="lazy" alt="" referrerPolicy="no-referrer" onError={() => setFailed(true)} />
      : <><Glyph name={title.service === "sonarr" ? "tv" : "movie"} size={32} />{title.title}</>}
  </span>;
}

export function CatalogDialog({ selected, close }: { selected: CatalogTitle; close: () => void }) {
  const box = useRef<HTMLDialogElement>(null);
  const qc = useQueryClient();
  const { service, external_id } = selected;
  const name = managerNames[service];
  const movie = service === "radarr";
  const path = "/arr/discover/" + service + "/" + external_id;
  const [batch, setBatch] = useState<TitleReview>();
  const [submitting, setSubmitting] = useState(false);
  const review = useQuery({
    queryKey: ["arr", "review", service, external_id], retry: false, gcTime: 0,
    refetchOnReconnect: false, enabled: !batch,
    queryFn: ({ signal }) => api<TitleReview>(path, { signal }),
  });
  useEffect(() => {
    const dialog = box.current!;
    dialog.showModal();
    return () => dialog.close();
  }, []);
  const data = batch ?? review.data;
  const title = data?.title ?? selected;
  const tracked = title.in_library;
  const preset = useDownloadPreset(service, data, tracked ? data?.items[0]?.profile_id ?? 0 : undefined);
  const [folder, setFolder] = useState<string>();
  const { audio, subtitles, quality: profileId, valid } = preset;
  const [scope, setScope] = useState(movie ? "movie" : "firstSeason");
  const [season, setSeason] = useState<number>();
  const [episode, setEpisode] = useState("");
  const [index, setIndex] = useState(0);
  const profiles = data?.profiles ?? [];
  const roots = data?.roots ?? [];
  const root = folder ?? (roots.length === 1 ? roots[0] : "");
  const gaps = data?.items.filter(i => i.state === "missing") ?? [];
  const seasons = movie ? [] : [...new Set(gaps.map(i => seasonNumber(i.code)))];
  const activeSeason = season ?? seasons.find(s => s > 0) ?? 0;
  const missing = movie ? gaps : gaps.filter(i => seasonNumber(i.code) === activeSeason);
  const item = movie || missing.length === 1 ? missing[0] : missing.find(i => i.key === episode);
  const filtered = !!(audio || subtitles);
  const manual = tracked || filtered || scope === "manual" || (!movie && !title.seasons.length);
  const target = { revision: data?.revision, profile_id: profileId, audio: audio || null, subtitles: subtitles || null };
  const refreshHistory = () => {
    void qc.invalidateQueries({ queryKey: ["arr", "recent"] });
    void qc.invalidateQueries({ queryKey: ["arr", "library"] });
    void qc.invalidateQueries({ queryKey: ["history"] });
  };
  const add = useMutation({
    onMutate: () => preset.change({}), // Keep the chosen filters when the title becomes tracked.
    mutationFn: () => post<{ automatic: boolean }>(path, { ...target, root, scope: manual ? "manual" : scope }),
    onSuccess: async result => {
      refreshHistory();
      qc.setQueriesData<CatalogTitle[]>({ queryKey: ["arr", "discover", service] }, old =>
        old?.map(t => t.external_id === external_id ? { ...t, in_library: true } : t));
      if (!result.automatic) await review.refetch();
    },
  });
  const search = useMutation({
    mutationFn: () => post<Results>(path + "/search", { ...target, key: item?.key }),
    onSuccess: () => setIndex(0),
  });
  const request = useMutation({
    mutationFn: () => post("/arr/request", { ticket: search.data?.ticket, index }),
    onSuccess: refreshHistory,
  });
  const writing = add.isPending || request.isPending || submitting;
  const busy = writing || search.isPending || review.isFetching;
  const reset = () => { search.reset(); request.reset(); };
  const refresh = () => {
    reset();
    add.reset();
    setFolder(undefined);
    if (!tracked || problem) preset.reset();
    setSeason(undefined);
    setEpisode("");
    void review.refetch();
  };
  const problem = review.error ?? add.error ?? request.error;
  const success = add.data?.automatic || request.isSuccess;
  const results = search.data;
  const blocked = data?.local ? "Import the existing local files into " + name + " before requesting this title."
    : !profiles.length ? "Set up a quality profile in " + name + " first."
    : !tracked && !roots.length ? "Add an accessible root folder in " + name + " first."
    : data && tracked && !gaps.length ? noMissing(data, movie, name) : "";
  return (
    <dialog ref={box} className="arr-dialog catalog-dialog" aria-labelledby="catalog-title"
      onCancel={e => { e.preventDefault(); if (!writing) close(); }}>
      <div className="catalog-head">
        <Poster title={title} />
        <div>
          <span className="discover-meta">{movie ? "Movie" : "TV series"}{title.year && " · " + title.year} · {name}</span>
          <h2 id="catalog-title">{title.title}</h2>
          {!batch && title.overview && <p className="catalog-overview">{title.overview}</p>}
        </div>
        <button className="explorer-tool" disabled={writing} onClick={close} aria-label="Close">
          <svg width="20" height="20" viewBox="0 0 20 20" aria-hidden="true">
            <path d="m4 4 12 12M16 4 4 16" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
          </svg>
        </button>
      </div>
      {batch ? <EpisodeBatch items={batch.items} target={{ external_id }} options={batch} preset={preset}
          back={() => setBatch(undefined)} close={close} setWriting={setSubmitting} />
        : review.isPending ? <p role="status">Checking {name} and loading presets…</p>
        : success ? <>
          <p className="arr-success" role="status"><Glyph name="sorted" /> {name} {request.isSuccess
            ? "accepted the release request. Check its queue for progress."
            : "added this title and accepted the search. Check its queue for matches."}</p>
          <button className="btn btn-primary" onClick={close}>Done</button>
        </> : problem ? <>
          <p role="alert" className="error">{problem.message}</p>
          <button className="btn" disabled={busy} onClick={refresh}>Refresh details</button>
        </> : !data ? null : <>
          {add.data && <p role="status" className="arr-success">Added to {name} without automatic downloads.</p>}
          {blocked ? <>
            <p role="status">{blocked}</p>
            <button className="btn" disabled={busy} onClick={refresh}>{review.isFetching ? "Refreshing…" : "Refresh details"}</button>
          </> : <>
            {tracked && !movie && <div className="arr-tools">
              <strong>{gaps.length} missing {gaps.length === 1 ? "episode" : "episodes"}</strong>
              <button className="btn" disabled={busy} onClick={() => { reset(); setBatch(data); }}>Select episodes</button>
            </div>}
            <div className="arr-fields catalog-options">
              {seasons.length > 1 && <label>Season
                <select value={activeSeason} disabled={busy} onChange={e => {
                  setSeason(Number(e.target.value)); setEpisode(""); reset();
                }}>
                  {seasons.filter(n => n > 0).map(n => <option key={n} value={n}>Season {n}</option>)}
                  {seasons.includes(0) && <option value={0}>Specials</option>}
                </select>
              </label>}
              {tracked && !movie && <label>Missing episode
                <select value={item?.key ?? ""} disabled={busy} onChange={e => { setEpisode(e.target.value); reset(); }}>
                  <option value="">Choose an episode ({missing.length} missing)</option>
                  {missing.map(i => <option value={i.key} key={i.key}>{i.code} · {i.title}</option>)}
                </select>
              </label>}
              {!tracked && !movie && title.seasons.length > 0 && !filtered && <label>Episodes
                <select value={scope} disabled={busy} onChange={e => setScope(e.target.value)}>
                  <option value="firstSeason">First season only</option>
                  <option value="all">All seasons ({title.seasons.length}) and future episodes</option>
                  <option value="manual">Choose episodes or seasons</option>
                </select>
              </label>}
              <PresetFields options={data} preset={preset} disabled={busy} reset={reset} manual={manual} />
              {!tracked && roots.length > 1 && <label>Save to
                <select value={root} disabled={busy} onChange={e => setFolder(e.target.value)}>
                  <option value="">Choose a folder</option>
                  {roots.map(path => <option key={path}>{path}</option>)}
                </select>
              </label>}
            </div>
            {!tracked && <div className="catalog-preset">
              {roots.length === 1 && <p className="discover-meta"><Glyph name="all" size={16} /> Save to {root}</p>}
              <button className="arr-link" disabled={busy || !valid} onClick={preset.save}
                title="Remember quality, audio and subtitles in this browser">
                {preset.active ? "Preset saved · Forget" : movie ? "Save movie preset" : "Save TV preset"}
              </button>
            </div>}
            {preset.error && <p role="alert" className="error">Your browser couldn’t save the preset.</p>}
            {(!tracked || !movie) && preset.stale && <p role="status">Server presets changed. Review your quality and languages.</p>}
            <div className="catalog-note">
              {tracked ? <p>{!add.data && "Already in " + name + ". "}These filters apply to this search only.</p>
                : manual ? <p>{name} will add this title unmonitored. Next, choose {movie ? "a matching release" : "episodes or seasons to download"}.</p>
                : <p>{name} will monitor and search for {movie ? "this movie" : scope === "all"
                  ? "all seasons and monitor future episodes" : "the first season only"}.</p>}
              {subtitles && <p>Only releases labeled with {subtitles} subtitles will appear. Labels can be inaccurate.</p>}
            </div>
            {!tracked ? <button className="btn btn-primary" disabled={busy || !valid || !roots.includes(root)}
              onClick={() => add.mutate()}>{writing ? "Adding…" : manual ? "Add to " + name + " & continue" : "Add & search in " + name}</button>
            : <>
              {search.error && <p className="error" role="alert">{search.error.message}</p>}
              {results && !results.releases.length && <p role="status">No approved releases match these choices.</p>}
              {results?.ticket && <ReleaseChoices releases={results.releases} index={index} select={setIndex} busy={busy} />}
              <div className="catalog-actions">
                <button className={results?.ticket ? "btn" : "btn btn-primary"} disabled={busy || !valid || !item}
                  onClick={() => search.mutate()}>{search.isPending ? "Searching…" : results ? "Search again" : "Find releases"}</button>
                {results?.ticket && results.releases[index]?.requestable &&
                  <button className="btn btn-primary" disabled={busy} onClick={() => request.mutate()}>
                    {writing ? "Requesting…" : "Request download"}
                  </button>}
              </div>
            </>}
          </>}
        </>}
    </dialog>
  );
}

function noMissing(data: TitleReview, movie: boolean, name: string) {
  if (!movie) return data.items.length
    ? "Already in Sonarr. No aired episodes are missing and available to request."
    : "Sonarr is still loading episodes. Refresh in a moment to choose one.";
  switch (data.items[0]?.state) {
    case "queued": return "This movie is already in the Radarr queue.";
    case "owned": return "This movie is already in your library.";
    case "local": return "A local copy already exists. Import it into Radarr first.";
    case "upcoming": return "This movie isn’t available yet.";
    case "locked": return "This movie is locked in Media Master.";
    default: return "Already in " + name + ".";
  }
}
