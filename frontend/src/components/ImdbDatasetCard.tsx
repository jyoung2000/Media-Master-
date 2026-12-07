import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, keys, post } from "../lib/api";
import { formatSize } from "../lib/format";
import { useCard, type CardReg } from "../lib/saveRegistry";

interface Config {
  directory: string;
  enabled: boolean;
  time: string;
  timezone: string;
}

interface Dataset {
  config: Config;
  ready: boolean;
  running: boolean;
  active_directory: string | null;
  next_run: string | null;
  allowed_locations: string[];
  files: { name: string; bytes: number; path: string }[];
  bytes: number;
  state: {
    message?: string;
    status?: string;
    updated_at?: number;
    last_checked?: number;
    titles?: number;
    episodes?: number;
    downloaded_bytes?: number;
    indexing_rows?: number;
  };
}

const endpoint = "/datasets/imdb";
/** IANA names the browser knows, plus UTC and the saved value (so an unusual one stays selectable). */
function timeZones(current: string): string[] {
  const intl = Intl as unknown as { supportedValuesOf?: (k: string) => string[] };
  const known = intl.supportedValuesOf?.("timeZone") ?? [];
  return [...new Set(["UTC", ...known, current].filter(Boolean))].sort((a, b) => (a === "UTC" ? -1 : b === "UTC" ? 1 : a.localeCompare(b)));
}

const dateTime = (date: Date, timeZone: string) => new Intl.DateTimeFormat(undefined, {
  dateStyle: "medium", timeStyle: "short", timeZone,
}).format(date);

export default function ImdbDatasetCard({ reg }: { reg: CardReg }) {
  const qc = useQueryClient();
  const query = useQuery({ queryKey: keys.imdbDataset, queryFn: () => api<Dataset>(endpoint) });
  const [edits, edit] = useState<Partial<Config>>({});
  const d = query.data;
  const config = d ? { ...d.config, ...edits } : null;
  const dirty = !!d && Object.entries(edits).some(([key, value]) => d.config[key as keyof Config] !== value);
  useCard(reg, "imdb-dataset", dirty, async () => {
    if (!config) return;
    const saved = await api<Dataset>(endpoint, { method: "PUT", body: JSON.stringify({ ...config,
      directory: config.directory.trim(), timezone: config.timezone.trim(),
    }) });
    qc.setQueryData(keys.imdbDataset, saved);
    edit({});
  });
  const update = useMutation({
    mutationFn: () => post(`${endpoint}/update`),
    onSettled: () => qc.invalidateQueries({ queryKey: keys.imdbDataset }),
  });
  return (
    <section className="mm-card" aria-labelledby="h-datasets">
      <div>
        <h2 id="h-datasets">IMDb dataset</h2>
        <p className="mm-muted">Offline movie and TV metadata. Media Master keeps these files separate from your library and never sorts, compresses, or renames them.</p>
      </div>
      {query.isError && <p role="alert" className="mm-result">{query.error.message}</p>}
      {query.isPending && <p role="status">Loading IMDb dataset…</p>}
      {d && config && (
        <>
          <p role="status" className={d.state.status === "failed" ? "mm-result" : "mm-muted"}>
            {d.state.message ?? (d.ready ? "The IMDb index is ready." : "Not installed yet.")}
            {d.state.status === "downloading" && !!d.state.downloaded_bytes && ` ${formatSize(d.state.downloaded_bytes)} downloaded.`}
            {d.state.status === "indexing" && !!d.state.indexing_rows && ` ${d.state.indexing_rows.toLocaleString()} rows read.`}
          </p>
          {d.ready && (
            <div>
              {d.active_directory && <p className="mm-note">Installed in <code>{d.active_directory}</code> · {formatSize(d.bytes)}</p>}
              {d.state.titles !== undefined && <p className="mm-note">{d.state.titles.toLocaleString()} movies and shows · {d.state.episodes?.toLocaleString()} numbered episodes</p>}
              <ul aria-label="IMDb dataset files">
                {d.files.map((f) => <li key={f.name} className="mm-note"><code>{f.name}</code> · {formatSize(f.bytes)}</li>)}
              </ul>
            </div>
          )}
          {d.state.updated_at && <p className="mm-note">Index updated: {dateTime(new Date(d.state.updated_at * 1000), d.config.timezone)}</p>}
          {d.state.last_checked && <p className="mm-note">Last checked: {dateTime(new Date(d.state.last_checked * 1000), d.config.timezone)}</p>}
          <label className="mm-field">
            Dataset install location
            <input className="mm-input" value={config.directory} disabled={d.running} onChange={(e) => edit({ ...edits, directory: e.target.value })} />
            <span className="mm-note">Enter a dedicated folder inside {d.allowed_locations.join(" or ")}. Use a persistent mount. After changing locations, Update now installs there; the previous copy is kept.</span>
          </label>
          <label>
            <input type="checkbox" checked={config.enabled} disabled={d.running} onChange={(e) => edit({ ...edits, enabled: e.target.checked })} />
            {" "}Update automatically every day
          </label>
          <label className="mm-field">
            Daily update time
            <input className="mm-input" type="time" value={config.time} disabled={d.running || !config.enabled} onChange={(e) => edit({ ...edits, time: e.target.value })} />
          </label>
          <label className="mm-field">
            Timezone
            <select className="mm-select mm-tz" value={config.timezone} disabled={d.running || !config.enabled} onChange={(e) => edit({ ...edits, timezone: e.target.value })}>
              {timeZones(config.timezone).map((z) => <option key={z} value={z}>{z.replace(/_/g, " ")}</option>)}
            </select>
          </label>
          <p className="mm-note">{d.next_run ? `Next check: ${dateTime(new Date(d.next_run), d.config.timezone)} (${d.config.timezone})` : "Automatic updates are off."}</p>
          <div>
            <button className="mm-btn" type="button" disabled={d.running || update.isPending || dirty} onClick={() => update.mutate()}>
              {d.running || update.isPending ? "Updating…" : d.ready ? "Update now" : "Download and install"}
            </button>
            {dirty && <p className="mm-note">Save changes before starting an update.</p>}
            {update.isError && <p role="alert" className="mm-result">{update.error.message}</p>}
          </div>
        </>
      )}
    </section>
  );
}
