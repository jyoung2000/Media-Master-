import { useMemo, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api, post } from "../lib/api";
import { ShareItem, shareKeys, type ShareLink, type ShareList } from "../components/files/ShareDialog";
import "../styles_share.css";

function stateOf(s: ShareLink) {
  if (s.expired) return "expired";
  if (s.status === "error" || s.status === "gone" || s.options.failed || s.discord_error) return "attention";
  if (s.status !== "ready" || (s.kind === "video" && !s.discord_url)) return "preparing";
  return "ready";
}

export default function SharedLinks() {
  const qc = useQueryClient();
  const q = useQuery({
    queryKey: shareKeys.all,
    queryFn: () => api<ShareList>("/shares"),
  });
  const refresh = () => { void qc.invalidateQueries({queryKey: shareKeys.all}); };
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState("");
  const [sort, setSort] = useState("new");
  const [limit, setLimit] = useState(30);
  const [notice, setNotice] = useState("");
  const [removing, setRemoving] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);
  const [target, setTarget] = useState<string[]>([]);
  const [typed, setTyped] = useState("");
  const [challenge, setChallenge] = useState(false);
  const all = q.data?.shares ?? [];
  const matches = useMemo(() => {
    const needle = search.trim().toLowerCase();
    const rows = all.filter(s => (!filter || filter === s.kind || filter === stateOf(s)) &&
      (!needle || [s.title, s.src_path, s.url, s.discord_url].some(v => v?.toLowerCase().includes(needle))));
    if (sort === "views") rows.sort((a,b) => b.views - a.views);
    if (sort === "title") rows.sort((a,b) => a.title.localeCompare(b.title, undefined, {numeric:true}));
    if (sort === "expiry") rows.sort((a,b) => (a.expires_at ?? Infinity) - (b.expires_at ?? Infinity));
    return rows;
  }, [all, filter, search, sort]);
  async function confirmRemove() {
    const tokens = matches.map(s => s.token);
    const requireText = tokens.length >= 50 &&
      (await api<{bulk_confirm?: boolean}>("/settings").catch(() => null))?.bulk_confirm !== false;
    setTarget(tokens);
    setTyped("");
    setChallenge(requireText);
    dialog.current?.showModal();
  }
  async function remove() {
    if (removing || !target.length || (challenge && typed !== "DELETE")) return;
    setRemoving(true);
    try {
      const {removed} = await post<{removed: number}>("/shares/revoke", {tokens: target});
      setNotice(`Removed ${removed} shared ${removed === 1 ? "link" : "links"}.`);
      refresh();
    } catch (err) { setNotice((err as Error).message); }
    finally { setRemoving(false); dialog.current?.close(); }
  }
  return (
    <section className="shared-page share-card" aria-labelledby="shared-title">
      <div className="shared-head">
        <div>
          <h1 id="shared-title">Shared Links</h1>
          <p className="muted">{all.length} {all.length === 1 ? "link" : "links"} · {all.filter(s => stateOf(s) === "preparing").length} preparing · {all.reduce((sum,s) => sum + s.views, 0).toLocaleString()} views</p>
        </div>
        <Link to="/settings#h-shares" className="btn">Sharing settings</Link>
      </div>
      <div className="shared-tools">
        <input type="search" placeholder="Search titles, paths or links" aria-label="Search links" value={search}
          onChange={e => { setSearch(e.target.value); setLimit(30); }} />
        <select aria-label="Filter links" value={filter} onChange={e => { setFilter(e.target.value); setLimit(30); }}>
          <option value="">All links</option>
          <optgroup label="Status"><option value="ready">Ready</option><option value="preparing">Preparing</option>
            <option value="attention">Needs attention</option><option value="expired">Expired</option></optgroup>
          <optgroup label="Media"><option value="series">Series</option><option value="video">Videos</option>
            <option value="audio">Audio</option><option value="image">Images</option></optgroup>
        </select>
        <select aria-label="Order links" value={sort} onChange={e => setSort(e.target.value)}>
          <option value="new">Newest first</option><option value="views">Most viewed</option>
          <option value="title">Title A–Z</option><option value="expiry">Expiring soon</option>
        </select>
        <button type="button" className="btn" onClick={refresh} disabled={q.isFetching}>Refresh</button>
        <button type="button" className="btn danger" disabled={!matches.length || removing || q.isError}
          onClick={() => void confirmRemove()}>{filter || search.trim() ? `Remove matching (${matches.length})` : "Remove all"}</button>
      </div>
      {q.isPending && <p role="status">Loading links…</p>}
      {q.isError && <p className="error" role="alert">{q.error.message}</p>}
      {notice && <p role="status">{notice}</p>}
      {q.data && !matches.length && <div className="shared-empty">
        <h2>{all.length ? "No matching links" : "No shared links yet"}</h2>
        {all.length ? <button className="btn" onClick={() => { setFilter(""); setSearch(""); }}>Clear filters</button> :
          <p>In <Link to="/">Files</Link>, right-click a file or series folder and choose Share.</p>}
      </div>}
      <ul className="share-list">{matches.slice(0, limit).map(s =>
        <ShareItem s={s} key={s.token} compact onChanged={refresh} />)}</ul>
      {matches.length > limit && <button className="btn" onClick={() => setLimit(n => n + 30)}>Show more ({matches.length - limit} remaining)</button>}
      {!!all.length && <p className="muted small">Views count page opens and initial video requests. A player or proxy can repeat or cache requests.</p>}
      <dialog className="shared-confirm" ref={dialog} aria-labelledby="revoke-title">
        <form onSubmit={e => {e.preventDefault(); void remove();}}>
          <h2 id="revoke-title">Remove {target.length} shared {target.length === 1 ? "link" : "links"}?</h2>
          <p>Anyone with these links will lose access, including access to all episodes in a shared series. Your files stay in place.</p>
          {challenge && <label>Type <b>DELETE</b> to confirm <input autoComplete="off" value={typed} onChange={e => setTyped(e.target.value)} /></label>}
          <div className="dialog-actions">
            <button type="button" className="btn" onClick={() => dialog.current?.close()}>Cancel</button>
            <button type="submit" className="btn danger" disabled={removing || (challenge && typed !== "DELETE")}>Remove links</button>
          </div>
        </form>
      </dialog>
    </section>
  );
}
