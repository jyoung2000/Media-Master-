import { useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, keys, post, type SourcesView } from "../lib/api";

interface Candidate { ext_id: string; title: string; year: number | null }
interface Metadata {
  series: { title: string; year: number | null; episode_count: number; season_count: number };
  seasons: { number: number; episodes: number }[];
  episodes: { season: number; episode: number; title: string | null; air_date: string | null }[];
  numbering: string;
  source_url: string;
  attribution: string;
  note: string;
}

export default function AnimeScraperCard() {
  const qc = useQueryClient();
  const [title, setTitle] = useState("");
  const [shown, setShown] = useState(20);
  const sources = useQuery({ queryKey: keys.sources, queryFn: () => api<SourcesView>("/sources") });
  const search = useMutation({ mutationFn: (q: string) => api<{ items: Candidate[] }>(`/anime-scraper/search?q=${encodeURIComponent(q)}`) });
  const scrape = useMutation({ mutationFn: (id: string) => post<Metadata>(`/anime-scraper/${id}`), onSuccess: () => setShown(20) });
  const enable = useMutation({
    mutationFn: async () => {
      const current = await api<SourcesView>("/sources");
      return api<SourcesView>("/sources/anime", { method: "PUT", body: JSON.stringify({ sources: [
        { id: "anime_scraper", enabled: true },
        ...current.categories.anime.filter((r) => r.id !== "anime_scraper").map((r) => ({ id: r.id, enabled: r.enabled })),
      ] }) });
    },
    onSuccess: (view) => qc.setQueryData(keys.sources, view),
  });
  const primary = sources.data?.categories.anime.find((r) => r.enabled)?.id === "anime_scraper";
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (title.trim().length >= 2 && !search.isPending && !scrape.isPending) {
      scrape.reset();
      search.mutate(title.trim());
    }
  };
  return (
    <section className="mm-card anime-scraper" aria-labelledby="h-anime-scraper">
      <div>
        <h2 id="h-anime-scraper">Anime metadata scraper</h2>
        <p className="mm-muted">Search TVmaze’s public anime catalogue for series, seasons, episode titles, and air dates. No API key needed. Live-action adaptations are excluded.</p>
      </div>
      <p className="mm-note">{primary ? "Used first for anime matching. Other enabled sources remain fallbacks." : "Preview below without changing files. Choose Use for anime matching to make this your first anime source."}</p>
      <form className="anime-search" onSubmit={submit}>
        <label className="mm-field">
          Anime series title
          <input className="mm-input" value={title} maxLength={160} placeholder="For example, Cowboy Bebop"
            onChange={(e) => setTitle(e.target.value)} />
        </label>
        <button type="submit" className="mm-btn" disabled={title.trim().length < 2 || search.isPending || scrape.isPending}>
          {search.isPending ? "Searching…" : "Search anime"}
        </button>
      </form>
      {search.isError && <p role="alert" className="mm-result">{search.error.message}</p>}
      {search.data && <ul className="anime-results" aria-label="Anime search results">
        {search.data.items.map((item) => <li key={item.ext_id}>
          <span>{item.title}{item.year ? ` (${item.year})` : ""}</span>
          <button className="mm-btn" type="button" disabled={scrape.isPending} onClick={() => scrape.mutate(item.ext_id)} aria-label={`Scrape metadata for ${item.title}`}>
            Scrape metadata
          </button>
        </li>)}
      </ul>}
      {search.data?.items.length === 0 && <p role="status" className="mm-muted">No anime series matched that title.</p>}
      {scrape.isPending && <p role="status">Fetching series and episode metadata…</p>}
      {scrape.isError && <p role="alert" className="mm-result">{scrape.error.message}</p>}
      {scrape.data && <div aria-label="Scraped anime metadata" className="anime-preview">
        <h3>{scrape.data.series.title}{scrape.data.series.year ? ` (${scrape.data.series.year})` : ""}</h3>
        <p>{scrape.data.episodes.length.toLocaleString()} numbered episodes · {scrape.data.numbering}</p>
        <p className="mm-note">{scrape.data.seasons.map((s) => `Season ${s.number}: ${s.episodes} episodes`).join(" · ")}</p>
        <ol className="anime-episodes" aria-label="Scraped anime episodes">
          {scrape.data.episodes.slice(0, shown).map((e) => <li key={`${e.season}/${e.episode}`}>
            <span>S{String(e.season).padStart(2, "0")}E{String(e.episode).padStart(2, "0")} · {e.title || "Title not supplied"}</span>
            {e.air_date && <span className="mm-note">{e.air_date}</span>}
          </li>)}
        </ol>
        {shown < scrape.data.episodes.length && <button className="mm-btn" type="button" onClick={() => setShown(shown + 20)}>Show more episodes</button>}
        <p className="mm-note">{scrape.data.note}</p>
        <p className="mm-note"><a href={scrape.data.source_url} target="_blank" rel="noopener noreferrer">View source on TVmaze</a> · {scrape.data.attribution}</p>
      </div>}
      <div>
        <button type="button" className="mm-btn" disabled={primary || !sources.data || enable.isPending} onClick={() => enable.mutate()}>
          {primary ? "Enabled for anime matching" : enable.isPending ? "Saving…" : "Use for anime matching"}
        </button>
        {enable.isError && <p role="alert" className="mm-result">{enable.error.message}</p>}
      </div>
    </section>
  );
}
