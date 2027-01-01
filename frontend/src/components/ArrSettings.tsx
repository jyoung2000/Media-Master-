import { useState } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "../lib/api";
import { managerNames, useConnections, type Service } from "../lib/arr";

export function ArrSettings() {
  const settings = useConnections();
  return (
    <section id="downloads" className="mm-card" aria-labelledby="h-downloads">
      <div>
        <h2 id="h-downloads">Sonarr and Radarr</h2>
        <p className="mm-muted">
          Connect a server to search for new titles in <Link to="/discover">Discover</Link> or find upgrades in Files.
          Quality profiles, languages and folders load directly from each server.
          Use an address Media Master can reach and the API key from Settings → General in each app.
        </p>
      </div>
      {settings.error && <p role="alert" className="error">{settings.error.message}</p>}
      {settings.data && (["sonarr", "radarr"] as const).map(service =>
        <Connection key={service} service={service} saved={settings.data[service]} />)}
    </section>
  );
}

function Connection({ service, saved }: { service: Service; saved: string }) {
  const qc = useQueryClient();
  const [url, setUrl] = useState(saved);
  const [key, setKey] = useState("");
  const name = managerNames[service];
  const mutation = useMutation({
    mutationFn: (remove: boolean) => api<{ url: string; profiles?: number }>(`/arr/settings/${service}`,
      remove ? { method: "DELETE" } : { method: "PUT", body: JSON.stringify({ url, api_key: key }) }),
    onSuccess: (result) => {
      setKey("");
      setUrl(result.url);
      void qc.invalidateQueries({ queryKey: ["arr"] });
    },
  });
  return (
    <form className="mm-key" onSubmit={e => { e.preventDefault(); mutation.mutate(false); }}>
      <div className="mm-key-head">
        <span className="mm-src-name">{name}</span>
        <span className={saved ? "mm-chip entered" : "mm-chip"}>{saved ? "Connected" : "Not set"}</span>
      </div>
      <label className="mm-label" htmlFor={service + "-url"}>{name} URL</label>
      <div className="mm-key-row">
        <input type="url" id={service + "-url"} required value={url} disabled={mutation.isPending} spellCheck={false}
          placeholder={service === "sonarr" ? "http://sonarr:8989" : "http://radarr:7878"}
          onChange={e => { setUrl(e.target.value); mutation.reset(); }} />
      </div>
      <label className="mm-label" htmlFor={service + "-key"}>{name} API key</label>
      <div className="mm-key-row">
        <input type="password" autoComplete="new-password" id={service + "-key"} value={key}
          disabled={mutation.isPending} required={!saved || url.trim().replace(/\/+$/, "") !== saved}
          placeholder={saved ? "Saved. Enter a key to replace it or change the URL." : "Paste the API key"}
          onChange={e => { setKey(e.target.value); mutation.reset(); }} />
        <button type="submit" className="mm-btn" disabled={mutation.isPending}>Test and save</button>
        {saved && <button type="button" className="mm-btn" disabled={mutation.isPending}
          onClick={() => mutation.mutate(true)}>Disconnect</button>}
      </div>
      {mutation.isPending && <p role="status">Checking {name}…</p>}
      {mutation.error && <p role="alert" className="error">{mutation.error.message}</p>}
      {mutation.data && <p className="mm-result ok" role="status">{mutation.data.url
        ? `Saved. Found ${mutation.data.profiles} quality profiles.` : "Disconnected."}</p>}
    </form>
  );
}
