import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api, keys, type Libraries, type SizesView } from "../lib/api";
import { formatSize } from "../lib/format";
import { FolderIcon, Glyph } from "./Explorer";

const labels: Record<string, string> = { tv: "TV", movie: "Movies", anime: "Anime", mixed: "Mixed", other: "Other", new: "New files" };

export function Overview() {
  const { data } = useQuery({ queryKey: keys.sizes, queryFn: () => api<SizesView>("/sizes"), staleTime: 30000 });
  const { data: libs } = useQuery({ queryKey: keys.libraries, queryFn: () => api<Libraries>("/libraries"), staleTime: 30000 });
  const total = data?.rows.find(r => r.scope === "all");
  const groups = data?.rows.filter(r => r.scope === "library" && r.bytes > 0 && labels[r.key]) ?? [];
  return <div className="overview">
    <div className="overview-cover"><FolderIcon brand /></div>
    <h2>Library overview</h2>
    {total && <p>{total.files.toLocaleString()} files · {formatSize(total.bytes)}</p>}
    {groups.length > 0 && <>
      <div className="usage" aria-hidden="true">
        {groups.map(r => <span key={r.key} data-category={r.key} style={{flexGrow: r.bytes}} />)}
      </div>
      {groups.map(r => {
        const folders = libs?.[r.key as "tv"] ?? [];
        if (!folders.length) return null;
        const query = folders.length === 1 || r.key === "new"
          ? "folder=" + encodeURIComponent(folders[0].path)
          : "library=" + folders.map(f => f.id).join(",");
        return <Link key={r.key} data-category={r.key} to={"/?view=all&" + query}>
          <Glyph name={r.key} />{labels[r.key]}<span>{formatSize(r.bytes)}</span>
        </Link>;
      })}
    </>}
    <p className="selection-hint">Select a file to see its details here.</p>
  </div>;
}
