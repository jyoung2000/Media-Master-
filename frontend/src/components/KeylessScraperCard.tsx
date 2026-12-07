import { useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, keys, post, type SourceCategory, type SourcesView } from "../lib/api";

type Kind = "tv" | "movie";
interface Candidate { ext_id: string; title: string; year: number | null }
interface Metadata {
  series?: { title: string; year: number | null };
  movie?: { title: string; year: number | null; original_title: string | null; runtime_minutes: number | null };
  seasons?: { number: number; episodes: number }[];
  episodes?: { season: number; episode: number; title: string | null; air_date: string | null }[];
  numbering?: string;
  source_url: string;
  attribution: string;
  note: string;
}

export default function KeylessScraperCard({ kind }: { kind: Kind }) {
  const qc = useQueryClient();
  const movie = kind === "movie";
  const source = movie ? "imdb" : "tvmaze";
  const label = movie ? "movie" : "TV";
  const endpoint = movie ? "movie-scraper" : "tv-scraper";
  const category = kind as SourceCategory;
  const [title, setTitle] = useState("");
  const [shown, setShown] = useState(20);
  const sources = useQuery({ queryKey: keys.sources, queryFn: () => api<SourcesView>("/sources") });
  const dataset = useQuery({ queryKey: ["imdb-dataset"], queryFn: () => api<{ ready: boolean }>("/datasets/imdb"), enabled: movie });
  const search = useMutation({ mutationFn: (q: string) => api<{ items: Candidate[] }>(`/${endpoint}/search?q=${encodeURIComponent(q)}`) });
  const preview = useMutation({ mutationFn: (id: string) => post<Metadata>(`/${endpoint}/${id}`), onSuccess: () => setShown(20) });
  const enable = useMutation({
    mutationFn: async () => {
      const current = await api<SourcesView>("/sources");
      return api<SourcesView>(`/sources/${category}`, { method: "PUT", body: JSON.stringify({ sources: [
        { id: source, enabled: true },
        ...current.categories[category].filter((r) => r.id !== source).map((r) => ({ id: r.id, enabled: r.enabled })),
      ] }) });
    },
    onSuccess: (view) => qc.setQueryData(keys.sources, view),
  });
  const primary = sources.data?.categories[category].find((r) => r.enabled)?.id === source;
  const ready = !movie || dataset.data?.ready === true;
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (ready && title.trim().length >= 2 && !search.isPending && !preview.isPending) {
      preview.reset();
      search.mutate(title.trim());
    }
  };
  return (
    <section className="mm-card anime-scraper" aria-labelledby={`h-${endpoint}`}>
      <div>
        <h2 id={`h-${endpoint}`}>{movie ? "Movie metadata (local IMDb)" : "TV metadata scraper (TVmaze)"}</h2>
        <p className="mm-muted">{movie
          ? "Search your installed official IMDb dataset for movie titles, years, and runtimes. No API key or per-movie request. The free dataset does not contain plots or artwork."
          : "Search TVmaze’s public TV catalogue for series, seasons, episode titles, and air dates. No API key needed; TV and anime share one paced request queue."}</p>
      </div>
      {movie && !ready && <p role="status" className="mm-note">Install the IMDb dataset below before searching or using it for movie matching.</p>}
      <p className="mm-note">{primary ? `Used first for ${label} matching. Other enabled sources remain fallbacks.` : `Preview without changing files. Choose Use for ${label} matching to make this your first ${label} source.`}</p>
      <form className="anime-search" onSubmit={submit}>
        <label className="mm-field">
          {movie ? "Movie title" : "TV series title"}
          <input className="mm-input" value={title} maxLength={160} placeholder={movie ? "For example, The Shawshank Redemption" : "For example, Breaking Bad"}
            onChange={(e) => setTitle(e.target.value)} disabled={!ready} />
        </label>
        <button type="submit" className="mm-btn" disabled={!ready || title.trim().length < 2 || search.isPending || preview.isPending}>
          {search.isPending ? "Searching…" : `Search ${label}`}
        </button>
      </form>
      {search.isError && <p role="alert" className="mm-result">{search.error.message}</p>}
      {search.data && <ul className="anime-results" aria-label={`${label} search results`}>
        {search.data.items.map((item) => <li key={item.ext_id}>
          <span>{item.title}{item.year ? ` (${item.year})` : ""}</span>
          <button className="mm-btn" type="button" disabled={preview.isPending} onClick={() => preview.mutate(item.ext_id)} aria-label={`Preview metadata for ${item.title}`}>
            Preview metadata
          </button>
        </li>)}
      </ul>}
      {search.data?.items.length === 0 && <p role="status" className="mm-muted">No {label} titles matched that search.</p>}
      {preview.isPending && <p role="status">Fetching metadata…</p>}
      {preview.isError && <p role="alert" className="mm-result">{preview.error.message}</p>}
      {preview.data && <div aria-label={`Previewed ${label} metadata`} className="anime-preview">
        <h3>{(preview.data.movie || preview.data.series)?.title}{(preview.data.movie || preview.data.series)?.year ? ` (${(preview.data.movie || preview.data.series)?.year})` : ""}</h3>
        {movie && preview.data.movie && <p>Runtime: {preview.data.movie.runtime_minutes ? `${preview.data.movie.runtime_minutes} minutes` : "not supplied"}
          {preview.data.movie.original_title && preview.data.movie.original_title !== preview.data.movie.title ? ` · Original title: ${preview.data.movie.original_title}` : ""}</p>}
        {!movie && preview.data.episodes && <>
          <p>{preview.data.episodes.length.toLocaleString()} numbered episodes · {preview.data.numbering}</p>
          <p className="mm-note">{preview.data.seasons?.map((s) => `Season ${s.number}: ${s.episodes} episodes`).join(" · ")}</p>
          <ol className="anime-episodes" aria-label="Previewed TV episodes">
            {preview.data.episodes.slice(0, shown).map((e) => <li key={`${e.season}/${e.episode}`}>
              <span>S{String(e.season).padStart(2, "0")}E{String(e.episode).padStart(2, "0")} · {e.title || "Title not supplied"}</span>
              {e.air_date && <span className="mm-note">{e.air_date}</span>}
            </li>)}
          </ol>
          {shown < preview.data.episodes.length && <button className="mm-btn" type="button" onClick={() => setShown(shown + 20)}>Show more episodes</button>}
        </>}
        <p className="mm-note">{preview.data.note}</p>
        <p className="mm-note"><a href={preview.data.source_url} target="_blank" rel="noopener noreferrer">View on {movie ? "IMDb" : "TVmaze"}</a> · {preview.data.attribution}</p>
      </div>}
      <div>
        <button type="button" className="mm-btn" disabled={!ready || primary || !sources.data || enable.isPending} onClick={() => enable.mutate()}>
          {primary ? `Enabled for ${label} matching` : enable.isPending ? "Saving…" : `Use for ${label} matching`}
        </button>
        {enable.isError && <p role="alert" className="mm-result">{enable.error.message}</p>}
      </div>
    </section>
  );
}
