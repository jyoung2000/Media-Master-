import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../lib/api";
import { ShareAddress, ShareItem, shareKeys, type ShareList } from "./files/ShareDialog";
import "../styles_share.css";

/** Settings > Share links: the public address and every link, with Copy, Open and Delete.
 * New links are made from a file's menu (Share…). */
export function SharesCard() {
  const qc = useQueryClient();
  const q = useQuery({
    queryKey: shareKeys.all,
    queryFn: () => api<ShareList>("/shares"),
    refetchInterval: (query) => ((query.state.data?.shares ?? []).some((s) => s.status === "queued" || s.status === "processing") ? 2000 : false),
  });
  const refresh = () => qc.invalidateQueries({ queryKey: ["shares"] });
  const shares = q.data?.shares ?? [];
  return (
    <section className="mm-card share-card" aria-labelledby="h-shares">
      <div>
        <h2 id="h-shares">Share links</h2>
        <p className="mm-muted">
          Links to single files that anyone can watch in a browser, with the movie or show info; they play inline in
          Discord and iMessage. Make one with Share… in a file&apos;s menu. A permanent link keeps working after the file
          is compressed, sorted, moved or renamed.
        </p>
      </div>
      {q.isError && <p className="error" role="alert">{(q.error as Error).message}</p>}
      {q.data && <ShareAddress data={q.data} onSaved={refresh} />}
      {q.data && (shares.length ? (
        <ul className="share-list">{shares.map((s) => <ShareItem key={s.token} s={s} onChanged={refresh} compact />)}</ul>
      ) : <p className="mm-muted">No links yet.</p>)}
    </section>
  );
}
