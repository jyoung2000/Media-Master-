import { useRef, useState } from "react";
import { useQueries, useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { Glyph } from "../components/Explorer";
import { CatalogDialog, Poster } from "../components/CatalogDialog";
import { api } from "../lib/api";
import type { HistoryList } from "../lib/api_history_settings";
import { managerNames, useConnections, type CatalogTitle, type Service } from "../lib/arr";
import { relativeTime } from "../lib/format";
import "../styles_discover.css";

const sources: Service[] = ["radarr", "sonarr"];
const filters = { all: "All", radarr: "Movies", sonarr: "TV series" };

export default function Discover() {
  const settings = useConnections();
  const connected = sources.filter(s => settings.data?.[s]);
  const input = useRef<HTMLInputElement>(null);
  const [text, setText] = useState("");
  const [term, setTerm] = useState("");
  const [filter, setFilter] = useState<keyof typeof filters>("all");
  const [limit, setLimit] = useState(12);
  const [selected, setSelected] = useState<CatalogTitle | null>(null);
  const scope = connected.length === 1 ? connected[0] : filter;
  const services = connected.filter(s => scope === "all" || scope === s);
  const lookups = useQueries({ queries: services.map(service => ({
    queryKey: ["arr", "discover", service, term], retry: false, staleTime: 60_000, enabled: !!term,
    queryFn: ({ signal }: { signal: AbortSignal }) =>
      api<CatalogTitle[]>("/arr/discover/" + service + "?term=" + encodeURIComponent(term), { signal }),
  })) });
  const pending = lookups.some(q => q.isFetching);
  // Interleave independent result sets so a good TV match never sits below a page of films.
  const results = lookups.flatMap(q => (q.data ?? []).map((title, rank) => ({
    title, rank: title.title.toLowerCase() === term.toLowerCase() ? -1 : rank,
  }))).sort((a, b) => a.rank - b.rank).map(row => row.title);
  const placeholder = scope === "all" ? "Search movies and TV series" : "Search " + filters[scope].toLowerCase();
  const noServers = settings.data && !connected.length;
  return (
    <div className="discover">
      <div className="discover-heading">
        <h1>Discover</h1>
        {connected.length > 0 && <Link to="/settings#downloads" className="discover-settings">
          {connected.map(s => managerNames[s]).join(" · ")} <Glyph name="settings" size={17} />
        </Link>}
      </div>
      {settings.isPending && <p role="status">Checking connections…</p>}
      {settings.error && <p role="alert" className="error">{settings.error.message}{" "}
        <button className="arr-link" onClick={() => settings.refetch()}>Try again</button></p>}
      {noServers && <div className="discover-welcome">
        <Cinema />
        <h2>Connect your library</h2>
        <p>Add Radarr for movies or Sonarr for TV series. You can use either one or both.</p>
        <Link className="btn btn-primary" to="/settings#downloads">Set up connections</Link>
      </div>}
      {!!connected.length && <>
        <form className="discover-search" role="search" onSubmit={e => {
          e.preventDefault();
          if (!text.trim()) return;
          if (text.trim() === term) lookups.forEach(q => { void q.refetch(); });
          setTerm(text.trim());
          setLimit(12);
        }}>
          <div className="discover-input">
            <Glyph name="search" size={21} />
            <input type="search" aria-label={placeholder} placeholder={placeholder} ref={input}
              maxLength={150} autoComplete="off" value={text} onChange={e => {
                setText(e.target.value);
                if (!e.target.value.trim()) setTerm("");
              }} />
          </div>
          <button className="btn btn-primary" disabled={!text.trim() || (pending && text.trim() === term)}>
            {pending && text.trim() === term ? "Searching…" : "Search"}
          </button>
        </form>
        <div className="discover-tools">
          {connected.length === 2 && <div className="discover-filters" role="group" aria-label="Media type">
            {(["all", ...sources] as const).map(key => <button key={key} aria-pressed={filter === key}
              onClick={() => { setFilter(key); setLimit(12); }}>
              {key !== "all" && <Glyph name={key === "sonarr" ? "tv" : "movie"} size={16} />}
              {filters[key]}
            </button>)}
          </div>}
          {connected.length === 1 && <Link to="/settings#downloads" className="arr-link">
            {connected[0] === "sonarr" ? "Connect Radarr for movies" : "Connect Sonarr for TV series"}
          </Link>}
          {!!term && <span className="muted" role="status">
            {pending ? "Searching" : results.length + (results.length === 1 ? " result for" : " results for")} “{term}”
          </span>}
        </div>
        {!term ? <>
          <div className="discover-welcome">
            <Cinema />
            <h2>What would you like to watch?</h2>
            <p>Search by title, then choose your quality and languages.</p>
          </div>
          <RecentRequests />
        </> : <>
          {lookups.map((q, i) => q.error && <div className="discover-error" role="alert" key={services[i]}>
            <span>{q.error.message}</span>
            <button className="arr-link" disabled={q.isFetching} onClick={() => q.refetch()}>Retry {managerNames[services[i]]}</button>
          </div>)}
          {pending && !results.length && <div className="discover-grid" aria-hidden="true">
            {Array.from({ length: 6 }, (_, i) => <div className="discover-skeleton" key={i} />)}
          </div>}
          {!pending && !results.length && lookups.some(q => q.isSuccess) && <div className="discover-welcome">
            <Glyph name="search" size={36} /><h2>No matches found</h2>
            <p>Try a shorter title or check the spelling.</p>
            <button className="btn" onClick={() => { input.current?.select(); }}>Edit search</button>
          </div>}
          <div className="discover-grid">
            {results.slice(0, limit).map(t => <button type="button" key={t.service + t.external_id}
              className="discover-tile" onClick={() => setSelected(t)} aria-haspopup="dialog">
              <Poster title={t} />
              <strong>{t.title}</strong>
              <span className="discover-meta">
                <Glyph name={t.service === "radarr" ? "movie" : "tv"} size={15} />
                {t.service === "radarr" ? "Movie" : "TV series"}{t.year && " · " + t.year}
              </span>
              {t.in_library && <span className="discover-owned"><Glyph name="sorted" size={14} /> In {managerNames[t.service]}</span>}
            </button>)}
          </div>
          {results.length > limit && <button className="btn discover-more" onClick={() => setLimit(limit + 12)}>Show more</button>}
        </>}
      </>}
      {selected && <CatalogDialog selected={selected} close={() => setSelected(null)} />}
    </div>
  );
}

function RecentRequests() {
  const recent = useQuery({ queryKey: ["arr", "recent"], retry: false,
    queryFn: () => api<HistoryList>("/history?kind=external&limit=4") });
  if (!recent.data?.items.length) return null;
  return (
    <section className="discover-recent">
      <div><h2>Recent requests</h2><Link to="/history?kind=external,connection">View history</Link></div>
      {recent.data.items.map(item => <div key={item.id}>
        <Glyph name="history" /><span>{item.title}</span>
        <span className="muted">{relativeTime(item.created_at)}</span>
      </div>)}
    </section>
  );
}

// The empty state also works offline, before either catalog is connected.
function Cinema() {
  return <svg viewBox="0 0 210 125" className="discover-art" fill="none" aria-hidden="true">
    <rect x="16" y="27" width="75" height="89" rx="7" fill="#428bce" transform="rotate(-12 16 27)" />
    <path d="m26 43 49-10M30 51l48-10m-46 18 32-7" stroke="#bce4ff" strokeWidth="3" strokeLinecap="round" />
    <g transform="rotate(12 160 66)">
      <rect x="121" y="20" width="65" height="91" rx="6" fill="#f4a558" />
      <path d="M178 26v81m-49-81v81" stroke="#fff0cc" strokeWidth="6" strokeDasharray="6 5" />
    </g>
    <rect x="54" y="10" width="102" height="110" rx="9" fill="#162f5b" stroke="var(--ground)" strokeWidth="5" />
    <circle cx="115" cy="51" r="23" fill="#ffcd86" />
    <path d="M57 81 83 48l27 30 19-18 24 23v30H57Z" fill="#527fbd" />
    <path d="m57 86 30-14 17 10 29-15 20 10v38H57Z" fill="#235491" />
    <path d="M57 95h96v14q0 8-7 8H64q-7 0-7-8Z" fill="#71bbda" />
    <path d="M98 98h29m-24 5h13m-7 5h12" stroke="#ffe3ae" strokeWidth="2.5" strokeLinecap="round" />
    <path d="M76 26v12m-6-6h12m56 6v8m-4-4h8M41 9v8m-4-4h8m126-5v12m-6-6h12" stroke="#71bbda" strokeWidth="2" strokeLinecap="round" />
  </svg>;
}
