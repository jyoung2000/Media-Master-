import { useState, type MouseEvent as ReactMouseEvent } from "react";
import { Glyph } from "../Explorer";
import { useQuery } from "@tanstack/react-query";
import { Link, useNavigate } from "react-router-dom";
import { api, keys, type Libraries, type SizeRow, type SizesView } from "../../lib/api";
import { formatSize, relativeTime } from "../../lib/format";
import { folderRow, type Row } from "./model";
import "../../styles_sidebar.css";

const LIB_LABEL: Record<string, string> = { tv: "TV", movie: "Movies", anime: "Anime", mixed: "Mixed", other: "Other", new: "New files" };

/** The last two parts of a folder's path; the full path is the hover text (UI_SPEC v4 §2.3). */
export function shortPath(path: string): string {
  const parts = path.split("/").filter(Boolean);
  return parts.slice(-2).join("/") || path;
}

export interface SideTarget {
  row?: Row;
  library?: { cat: string; label: string; ids: number[]; paths: string[]; organizeInPlace?: boolean };
  quarantine?: boolean;
}

/** The sidebar of Files: the views with live counts, the folders by library with their sizes, the
 * grand total and Quarantine (UI_SPEC v4 §2.3). Right-click on a folder, a library heading or
 * Quarantine opens the menu (`onMenu`). Counts come from GET /browse/counts, GET /sizes and the view
 * counts; nothing polls. */
export function Sidebar(props: {
  view: string;
  folder: string | null;
  library: string | null;
  kind: string;
  locked: string;
  onMenu: (t: SideTarget, e: ReactMouseEvent) => void;
  onScan: (path: string) => void;
  onLibrary: (ids: string) => void;
  /** Phone width: the sidebar is a sheet that opens from the list's "Views and folders" button. */
  open: boolean;
}) {
  const { view, folder, library, kind, locked, onMenu, onScan, open } = props;
  const navigate = useNavigate();
  const [expanded, expand] = useState<Record<string, boolean>>({});
  const libs = useQuery({ queryKey: keys.libraries, queryFn: () => api<Libraries>("/libraries") });
  const sizes = useQuery({ queryKey: keys.sizes, queryFn: () => api<SizesView>("/sizes") });
  const lockedOn = locked === "true";
  // Opening another folder or library keeps the chosen view (it is a filter), except the global ones.
  const keepView = view === "quarantine" || (view === "compress" && kind === "image") ? "all" : view;
  // A folder or a library open: the views filter inside it (All files in TV, Needs you in Anime), so
  // choosing a view never throws you out of the folder you are in.
  const scope = folder ? `&folder=${encodeURIComponent(folder)}` : library ? `&library=${library}` : "";
  const scopeLabel = folder ? shortPath(folder)
    : library ? (Object.entries(LIB_LABEL).find(([c]) => (libs.data?.[c as "tv"] ?? []).map((f) => f.id).join(",") === library)?.[1] ?? "these folders")
    : null;
  const rows = sizes.data?.rows ?? [];
  const find = (scope: SizeRow["scope"], key: string) => rows.find((r) => r.scope === scope && r.key === key);
  const counts = useQuery({
    queryKey: [...keys.browse, "counts", scope],
    queryFn: ({ signal }) => api<Record<string, number>>(`/browse/counts${scope ? `?${scope.slice(1)}` : ""}`, { signal }),
    staleTime: 0,
  });
  const s = counts.data;
  const views: { id: string; label: string; count?: number; href: string; active: boolean }[] = [
    { id: "all", label: "All files", count: s?.total, href: `/?view=all${scope}`, active: view === "all" && !lockedOn },
    { id: "left", label: "Left to sort", count: s?.left, href: `/?view=left${scope}`, active: view === "left" },
    { id: "needs_you", label: "Needs you", count: s?.needs_you, href: `/?view=needs_you${scope}`, active: view === "needs_you" },
    { id: "sorted", label: "Sorted", count: s?.sorted, href: `/?view=sorted${scope}`, active: view === "sorted" },
    { id: "duplicates", label: "Duplicates", count: s?.duplicates, href: `/?view=duplicates${scope}`, active: view === "duplicates" },
    { id: "suspicious", label: "Suspicious", count: s?.suspicious, href: "/?view=suspicious" + scope, active: view === "suspicious" },
    { id: "problems", label: "Problems", count: s?.problems, href: `/?view=problems${scope}`, active: view === "problems" },
    { id: "locked", label: "Locked", count: s?.locked, href: `/?view=all&locked=true${scope}`, active: view === "all" && lockedOn },
    { id: "compress-video", label: "Videos to make smaller", count: s?.compress, href: `/?view=compress&kind=video${scope}`, active: view === "compress" && kind !== "image" },
  ];
  // Shown when pictures can be optimized, and always while a compress view is open, so the two views
  // can be reached with the arrow keys (UI_SPEC v4 §2.3; check 9.6).
  if ((s?.pictures ?? 0) > 0 || view === "compress") {
    views.push({ id: "compress-image", label: "Pictures to optimize", count: s?.pictures, href: "/?view=compress&kind=image", active: view === "compress" && kind === "image" });
  }

  const cats = (["tv", "movie", "anime", "mixed", "other", "new"] as const).filter((c) => (libs.data?.[c] ?? []).length > 0);
  const total = find("all", "");
  const q = find("quarantine", "");
  const unchecked = cats.some((c) => (libs.data?.[c] ?? []).some((f) => !find("folder", f.key)?.checked_at));
  const firstUnchecked = cats.flatMap((c) => libs.data?.[c] ?? []).find((f) => !find("folder", f.key)?.checked_at);

  return (
    <nav className={`side${open ? " side-open" : ""}`} aria-label="Views and folders" id="views-and-folders">
      <h2 className="side-h">Views</h2>
      {scopeLabel && (
        <p className="side-scope">
          In <strong>{scopeLabel}</strong>{" "}
          <Link to={`/?view=${view === "compress" || view === "quarantine" ? "all" : view}`} className="link-btn">Show everything</Link>
        </p>
      )}
      {counts.isError && <button type="button" className="link-btn" onClick={() => counts.refetch()}>Retry counts</button>}
      {/* Arrows move between the views (Up, Down, Home, End), as in the Views of the compress screen before */}
      <ul className="side-list" onKeyDown={(e) => {
        const items = [...e.currentTarget.querySelectorAll<HTMLAnchorElement>("a.side-item")];
        const at = items.indexOf(document.activeElement as HTMLAnchorElement);
        if (at < 0) return;
        const next = e.key === "ArrowDown" ? at + 1 : e.key === "ArrowUp" ? at - 1 : e.key === "Home" ? 0 : e.key === "End" ? items.length - 1 : -1;
        if (next < 0 && !["ArrowDown", "ArrowUp", "Home", "End"].includes(e.key)) return;
        e.preventDefault();
        items[Math.min(items.length - 1, Math.max(0, next))]?.focus();
      }}>
        {views.map((v) => (
          <li key={v.id}>
            <Link to={v.href} className={`side-item${v.active ? " is-active" : ""}`} aria-current={v.active ? "page" : undefined}>
              <Glyph name={v.id} />
              <span className="view-label">{v.label}</span>
              <span className="count" title={v.id === "duplicates" ? "Includes keepers and duplicate sort conflicts, not a removal count" : undefined}>
                {v.count?.toLocaleString() ?? (counts.isError ? "—" : "…")}{v.id === "duplicates" && v.count != null ? " files" : ""}
              </span>
            </Link>
          </li>
        ))}
      </ul>

      <h2 className="side-h">Libraries</h2>
      {cats.length === 0 && (
        <p className="muted side-note">Add your folders in Settings first. <Link to="/settings#folders">Open Settings</Link></p>
      )}
      {cats.map((cat) => {
        const folders = libs.data?.[cat] ?? [];
        const lib = find("library", cat);
        const checked = folders.some((f) => find("folder", f.key)?.checked_at);
        const ids = folders.map((f) => f.id);
        return (
          <div className="lib" key={cat}>
            <button type="button" className="disclosure" aria-label={LIB_LABEL[cat] + " folders"}
              aria-expanded={!!expanded[cat]} onClick={() => expand((v) => ({ ...v, [cat]: !v[cat] }))}>
              <Glyph name="next" size={14} />
            </button>
            <button
              type="button"
              className={`lib-head${(library === ids.join(",") || (folders.length === 1 && folder === folders[0].path)) && cat !== "new" ? " is-active" : ""}`}
              onClick={() => cat === "new" || folders.length === 1
                ? navigate(`/?folder=${encodeURIComponent(folders[0].path)}&view=${keepView}`)
                : props.onLibrary(ids.join(","))}
              onContextMenu={(e) => onMenu({ library: { cat, label: LIB_LABEL[cat], ids, paths: folders.map((x) => x.path),
                organizeInPlace: cat !== "other" || ids.every((id) => libs.data?.libraries.find((l) => l.id === id)?.organize_in_place === true) } }, e)}
              aria-label={`${LIB_LABEL[cat]}, ${checked && lib ? `${lib.files.toLocaleString()} files, ${formatSize(lib.bytes)}` : "not checked yet"}. Open it.`}
            >
              <Glyph name={cat} />
              <span className="view-label">{LIB_LABEL[cat]}</span>
              <span className="count">{checked && lib ? `${lib.files.toLocaleString()} · ${formatSize(lib.bytes)}` : "Not checked yet"}</span>
            </button>
            <ul className="side-list" hidden={!expanded[cat]}>
              {folders.map((f) => {
                const r = find("folder", f.key);
                const row = folderRow({ name: shortPath(f.path), path: f.path, count: r?.files ?? 0, sorted: 0 });
                row.size = r?.bytes ?? null;
                row.locked = !!f.locked_by;
                row.lockedBy = f.locked_by && f.locked_by !== f.path ? f.locked_by : null;
                const when = r?.checked_at ? `Checked ${relativeTime(r.checked_at)}` : "Not checked yet";
                const active = folder === f.path;
                return (
                  <li key={f.key}>
                    <Link
                      to={`/?folder=${encodeURIComponent(f.path)}&view=${keepView}`}
                      title={f.path}
                      className={`side-item folder-item row${active ? " is-active" : ""}`}
                      aria-current={active ? "page" : undefined}
                      onContextMenu={(e) => onMenu({ row: { ...row, id: null, key: `d:${f.path}` } }, e)}
                    >
                      <span className="folder-name">{shortPath(f.path)}</span>
                      <span className="count">{r ? `${r.files.toLocaleString()} · ${formatSize(r.bytes)}` : "Not counted yet"}</span>
                      <span className="folder-when muted">{when}</span>
                    </Link>
                  </li>
                );
              })}
            </ul>
          </div>
        );
      })}
      {unchecked && firstUnchecked && (
        <p className="side-note">
          Some folders have not been checked yet.{" "}
          <button type="button" className="link-btn" onClick={() => onScan(firstUnchecked.path)}>Scan</button>
        </p>
      )}
      {total && (
        <p className="side-total">
          All folders {formatSize(total.bytes)}
          {total.other_files > 0 && <span className="muted"> · and {total.other_files.toLocaleString()} other files, {formatSize(total.other_bytes)}</span>}
        </p>
      )}

      <h2 className="side-h">Recovery</h2>
      <Link
        to="/?view=quarantine"
        className={`side-item${view === "quarantine" ? " is-active" : ""}`}
        aria-current={view === "quarantine" ? "page" : undefined}
        onContextMenu={(e) => onMenu({ quarantine: true }, e)}
      >
        <Glyph name="trash" />
        <span>Quarantine</span>
        <span className="count">{`${(q?.files ?? 0).toLocaleString()} · ${formatSize(q?.bytes ?? 0)}`}</span>
      </Link>
    </nav>
  );
}
