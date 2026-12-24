import { useQuery } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { api, keys, type Libraries, type SizeRow, type SizesView } from "../lib/api";
import { formatSize } from "../lib/format";

const LABEL: Record<string, string> = { tv: "TV", movie: "Movies", anime: "Anime", mixed: "Mixed", new: "New files" };

/** UI_SPEC v4 §2.1: one line under the header on every tab, with each library's live size. Each figure
 * is a button that opens its library in Files. Figures come from GET /sizes and the `sizes` event;
 * nothing here polls. Quarantine is shown in the Files sidebar instead. */
export function SubHeader() {
  const navigate = useNavigate();
  const sizes = useQuery({ queryKey: keys.sizes, queryFn: () => api<SizesView>("/sizes") });
  const libs = useQuery({ queryKey: keys.libraries, queryFn: () => api<Libraries>("/libraries") });
  const rows = sizes.data?.rows ?? [];
  const find = (scope: SizeRow["scope"], key: string) => rows.find((r) => r.scope === scope && r.key === key);
  const figures: { key: string; value: string | null; hint: string; go: string }[] = [];
  const data = libs.data;
  if (data) {
    for (const cat of ["tv", "movie", "anime", "mixed", "new"] as const) {
      const folders = data[cat] ?? [];
      if (folders.length === 0) continue; // New files only when a New files folder is set (UI_SPEC v4 §2.1)
      const lib = find("library", cat);
      const named = folders.map((f) => {
        const r = find("folder", f.key);
        const size = r ? `${formatSize(r.bytes)}` : "not counted yet";
        const when = r?.checked_at ? `checked ${new Date(r.checked_at).toLocaleString()}` : "not checked yet";
        return `${f.path}: ${size}, ${when}`;
      });
      const checked = folders.some((f) => find("folder", f.key)?.checked_at);
      const value = checked && lib ? formatSize(lib.bytes) : null;
      const files = lib?.files ?? 0;
      figures.push({
        key: cat,
        value,
        hint: `${LABEL[cat]}: ${files} files. ${named.join("; ")}`,
        // A New files folder is a watch rule, not a library folder: the library filter takes library
        // folder ids only, so New files opens its folder by path (UI_SPEC v4 §2.1).
        go: cat === "new" ? `/?folder=${encodeURIComponent(folders[0].path)}` : `/?library=${folders.map((f) => f.id).join(",")}`,
      });
    }
  }
  return (
    <nav className="subheader" aria-label="Sizes">
      <ul className="subheader-list">
        {figures.map((f) => (
          <li key={f.key}>
            <button type="button" className="fig" title={f.hint} onClick={() => navigate(f.go)}
              aria-label={LABEL[f.key] + " " + (f.value ?? "Not checked yet")}>
              <span>{LABEL[f.key]}</span>
              <span className={f.value ? "fig-size" : "fig-size unchecked"}>{f.value ?? "Not checked yet"}</span>
            </button>
            <span className="sr-only">{f.hint}</span>
          </li>
        ))}
      </ul>
    </nav>
  );
}
