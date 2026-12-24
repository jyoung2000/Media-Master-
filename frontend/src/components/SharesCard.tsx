import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../lib/api";
import { Link } from "react-router-dom";
import { ShareAddress, type ShareSettings } from "./files/ShareDialog";
import { ShareColorsEditor } from "./ShareColorsEditor";
import "../styles_share.css";

/** Configure the public listener here. Management lives in the Shared Links tab. */
export function SharesCard() {
  const qc = useQueryClient();
  const q = useQuery({
    queryKey: ["shares", "address"],
    queryFn: () => api<ShareSettings>("/shares-settings"),
  });
  const refresh = () => qc.invalidateQueries({ queryKey: ["shares"] });
  return (
    <section className="mm-card share-card" aria-labelledby="h-shares">
      <div>
        <h2 id="h-shares">Share links</h2>
        <p className="mm-muted">
          Set the address people use to open shared videos and series.
        </p>
      </div>
      {q.isError && <p className="error" role="alert">{(q.error as Error).message}</p>}
      {q.data && <ShareAddress data={q.data} onSaved={refresh} />}
      {q.data?.accents && <ShareColorsEditor data={q.data} onSaved={refresh} />}
      <Link to="/shares">Manage shared links →</Link>
    </section>
  );
}
