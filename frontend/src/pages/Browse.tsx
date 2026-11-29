import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useInfiniteQuery, useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  type About,
  api,
  keys,
  type FileRow,
  type FolderView,
  type GroupRow,
  type Page,
  type PublicSettings,
  type Summary,
  type View,
} from "../lib/api";
import { formatDuration, formatSize } from "../lib/format";
import { StatusChip } from "../components/Status";
import { Brand } from "../components/Brand";
import { VirtualList } from "../components/VirtualList";
import DuplicatesBar from "../components/DuplicatesBar";
import { HeaderLinks, PreviewSwitch } from "../components/PreviewSwitch";
import { useSaySo } from "../components/SaySo";

const PreviewPane = lazy(() => import("../components/PreviewPane"));

/** UI_SPEC §2 Browse screen (reference: design/Main.dc.html). */

const VIEWS: { id: View; label: string; dot: string; count: (s: Summary) => number }[] = [
  { id: "all", label: "All files", dot: "#8A93A0", count: (s) => s.total },
  { id: "left", label: "Left to sort", dot: "#1F5FD1", count: (s) => s.left },
  { id: "needs_you", label: "Needs you", dot: "#B86E00", count: (s) => s.needs_you },
  { id: "sorted", label: "Sorted", dot: "#1B6337", count: (s) => s.sorted },
  { id: "duplicates", label: "Duplicates", dot: "#57279A", count: (s) => s.duplicates },
  { id: "problems", label: "Problems", dot: "#93190F", count: (s) => s.problems },
];

const EMPTY: Record<View, string> = {
  all: "No files yet. Choose your folders in Settings; mediaMaster then finds your media.",
  left: "Everything found so far is sorted. New files show up here on their own.",
  needs_you: "No questions for you right now.",
  sorted: "Nothing is sorted yet. Pick a file under Left to sort, or use Sort all.",
  duplicates: "No duplicates to review. Choose Find duplicates to look through your folders.",
  problems: "No problems.",
};

type Row =
  | { kind: "group"; group: GroupRow; open: boolean }
  | { kind: "file"; file: FileRow; indent: boolean }
  | { kind: "more"; group: string; shown: number; total: number }
  | { kind: "folder"; name: string; path: string; count: number; sorted: number };

const PAGE = 100;

export default function Browse() {
  const qc = useQueryClient();
  const [params, setParams] = useSearchParams();
  const view = (params.get("view") as View) || (params.get("folder") ? "all" : "left");
  const folder = params.get("folder");
  const [q, setQ] = useState(params.get("q") ?? "");
  const [query, setQuery] = useState(q);
  const [selected, setSelected] = useState<number | null>(null);
  // On a phone the preview pane sits below the list: a tap scrolls it into view once the
  // pane has loaded (audit M5). Each tap bumps the key; 0 means "do not scroll".
  const [scrollKey, setScrollKey] = useState(0);
  const pick = useCallback((id: number) => {
    if (!window.matchMedia("(min-width: 900px)").matches) setScrollKey((k) => k + 1);
    setSelected(id);
  }, []);
  const [open, setOpen] = useState<Record<string, number>>({}); // group key -> files shown
  const [confirmAll, setConfirmAll] = useState(false);
  const searchRef = useRef<HTMLInputElement>(null);
  const listRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const t = window.setTimeout(() => setQuery(q.trim()), 250);
    return () => window.clearTimeout(t);
  }, [q]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const el = e.target as HTMLElement;
      if (e.key === "/" && !["INPUT", "TEXTAREA", "SELECT"].includes(el.tagName)) {
        e.preventDefault();
        searchRef.current?.focus();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const summary = useQuery({ queryKey: keys.summary, queryFn: () => api<Summary>("/summary") });
  const settings = useQuery({ queryKey: keys.settings, queryFn: () => api<PublicSettings>("/settings") });
  const s = summary.data;

  const groups = useInfiniteQuery({
    queryKey: [...keys.browse, "groups", view, query],
    enabled: !folder,
    initialPageParam: 0,
    queryFn: ({ pageParam }) =>
      api<Page<GroupRow & { file: FileRow | null }>>(
        `/browse/groups?view=${view}&limit=${PAGE}&offset=${pageParam}${query ? `&q=${encodeURIComponent(query)}` : ""}`,
      ),
    getNextPageParam: (last) => (last.offset + last.limit < last.total ? last.offset + last.limit : undefined),
  });

  const folderView = useInfiniteQuery({
    queryKey: [...keys.browse, "folder", folder, query],
    enabled: !!folder,
    initialPageParam: 0,
    queryFn: ({ pageParam }) =>
      api<FolderView>(
        `/browse/folder?path=${encodeURIComponent(folder!)}&limit=${PAGE}&offset=${pageParam}${query ? `&q=${encodeURIComponent(query)}` : ""}`,
      ),
    getNextPageParam: (last) =>
      last.files.offset + last.files.limit < last.files.total ? last.files.offset + last.files.limit : undefined,
  });

  const openKeys = Object.keys(open);
  const groupFiles = useQueries({
    queries: openKeys.map((k) => ({
      queryKey: [...keys.browse, "gfiles", view, query, k, open[k]],
      queryFn: () =>
        api<Page<FileRow>>(
          `/browse/files?view=${view}&group=${k}&limit=${open[k]}${query ? `&q=${encodeURIComponent(query)}` : ""}`,
        ),
      placeholderData: (prev: Page<FileRow> | undefined) => prev,
    })),
  });

  const allGroups = useMemo(() => groups.data?.pages.flatMap((p) => p.items) ?? [], [groups.data]);
  const viewDef = VIEWS.find((v) => v.id === view) ?? VIEWS[1];
  const totalCount = folder
    ? (folderView.data?.pages[0]?.files.total ?? 0)
    : query || !summary.data
      ? allGroups.reduce((n, g) => n + g.count, 0)
      : viewDef.count(summary.data);

  // Auto-open a view that is a single title.
  useEffect(() => {
    if (!folder && allGroups.length === 1 && !allGroups[0].file && !open[allGroups[0].key]) {
      setOpen({ [allGroups[0].key]: 200 });
    }
  }, [allGroups, folder, open]);

  const rows: Row[] = useMemo(() => {
    const out: Row[] = [];
    if (folder) {
      const pages = folderView.data?.pages ?? [];
      for (const f of pages[0]?.folders ?? []) out.push({ kind: "folder", ...f });
      for (const p of pages) for (const file of p.files.items) out.push({ kind: "file", file, indent: false });
      return out;
    }
    const byKey: Record<string, Page<FileRow> | undefined> = {};
    openKeys.forEach((k, i) => (byKey[k] = groupFiles[i]?.data));
    for (const g of allGroups) {
      if (g.file) {
        out.push({ kind: "file", file: g.file, indent: false });
        continue;
      }
      const isOpen = open[g.key] !== undefined;
      out.push({ kind: "group", group: g, open: isOpen });
      if (isOpen) {
        const page = byKey[g.key];
        for (const file of page?.items ?? []) out.push({ kind: "file", file, indent: true });
        if (page && page.items.length < page.total)
          out.push({ kind: "more", group: g.key, shown: page.items.length, total: page.total });
      }
    }
    return out;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [allGroups, folder, folderView.data, open, groupFiles.map((g) => g.dataUpdatedAt).join()]);

  const fileRows = rows.filter((r): r is Extract<Row, { kind: "file" }> => r.kind === "file");
  const selectedIndex = rows.findIndex((r) => r.kind === "file" && r.file.id === selected);

  // A new view or search starts fresh. (Reset in an effect, not in the click handler: the URL
  // update lands in a later render, and the old rows must not be auto-selected meanwhile.)
  useEffect(() => {
    setSelected(null);
    setOpen({});
    setConfirmAll(false);
  }, [view, folder, query]);

  useEffect(() => {
    if (selected === null && fileRows.length && window.matchMedia("(min-width: 900px)").matches) {
      setSelected(fileRows[0].file.id);
    }
  }, [fileRows, selected]);

  const go = (next: { view?: View; folder?: string | null }) => {
    const p = new URLSearchParams();
    if (next.folder) p.set("folder", next.folder);
    else p.set("view", next.view ?? "left");
    setParams(p);
  };

  const saySo = useSaySo();
  const sortAll = useMutation({
    // Preview mode on: the preview dialog lists every operation first (Phase 8).
    mutationFn: () => saySo<{ applied: number; failed: number }>("/plans/apply", {}),
    onSuccess: () => {
      setConfirmAll(false);
      qc.invalidateQueries({ queryKey: keys.summary });
      qc.invalidateQueries({ queryKey: keys.browse });
      qc.invalidateQueries({ queryKey: ["file"] });
    },
  });

  const toggle = useCallback(
    (k: string) =>
      setOpen((o) => {
        const n = { ...o };
        if (n[k] !== undefined) delete n[k];
        else n[k] = 200;
        return n;
      }),
    [],
  );

  const onListKey = (e: React.KeyboardEvent) => {
    if (e.key !== "ArrowDown" && e.key !== "ArrowUp" && e.key !== "Enter") return;
    const ids = fileRows.map((r) => r.file.id);
    if (!ids.length) return;
    if (e.key === "Enter") {
      const target = e.target as HTMLElement;
      if (target.dataset.group) return; // a title row handles its own Enter (open / close)
      if (selected !== null) document.getElementById("mm-primary-action")?.click();
      e.preventDefault();
      return;
    }
    e.preventDefault();
    const at = selected === null ? -1 : ids.indexOf(selected);
    const next = e.key === "ArrowDown" ? Math.min(ids.length - 1, at + 1) : Math.max(0, at - 1);
    setSelected(ids[next]);
    window.requestAnimationFrame(() => document.getElementById(`row-${ids[next]}`)?.focus());
  };

  const folderLabel = (s?.folders ?? []).find((f) => folder && (folder === f.path || folder.startsWith(f.path + "/")));
  const crumbs = folderLabel && folder
    ? [{ name: folderLabel.label, path: folderLabel.path },
       ...folder.slice(folderLabel.path.length).split("/").filter(Boolean).map((name, i, arr) => ({
         name, path: folderLabel.path + "/" + arr.slice(0, i + 1).join("/"),
       }))]
    : [];
  const title = folder ? (crumbs[crumbs.length - 1]?.name ?? "Folder") : viewDef.label;
  const loading = folder ? folderView.isPending : groups.isPending;
  const ready = s?.ready ?? 0;
  const pct = s && s.total ? `${Math.round((s.sorted / s.total) * 100)}%` : "0%";

  return (
    <div className="app">
      <header className="app-header">
        <Brand />
        <div className="progress-block">
          <div className="progress-text">
            {s ? (
              <>
                <strong>{s.sorted} of {s.total} sorted</strong> · {s.left} left to sort · {s.needs_you} need you
              </>
            ) : (
              "Counting…"
            )}
          </div>
          <div className="progress-bar" role="progressbar" aria-label="Sorting progress"
            aria-valuemin={0} aria-valuemax={s?.total ?? 0} aria-valuenow={s?.sorted ?? 0}>
            <div style={{ width: pct }} />
          </div>
        </div>
        <label className="search">
          <svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round">
            <circle cx="11" cy="11" r="7" /><path d="M20 20l-3.5-3.5" />
          </svg>
          <span className="sr-only">Search files</span>
          <input ref={searchRef} type="search" placeholder="Search files" value={q} onChange={(e) => setQ(e.target.value)} />
        </label>
        <PreviewSwitch />
        <HeaderLinks here="browse" />
      </header>

      <div className="app-body">
        <nav className="sidebar" aria-label="Library">
          <div className="side-head">Status</div>
          {VIEWS.map((v) => (
            <button key={v.id} type="button" className="side-item" aria-pressed={!folder && view === v.id}
              onClick={() => go({ view: v.id })}>
              <span className="dot" aria-hidden="true" style={{ background: v.dot }} />
              <span className="side-label">{v.label}</span>
              <span className="side-count">{s ? v.count(s) : ""}</span>
            </button>
          ))}
          <div className="side-head">Folders</div>
          {(s?.folders ?? []).map((f) => (
            <button key={f.path} type="button" className="side-item"
              aria-pressed={!!folder && (folder === f.path || folder.startsWith(f.path + "/"))}
              onClick={() => go({ folder: f.path })}>
              <FolderIcon />
              <span className="side-label">{f.label}</span>
              <span className="side-count">{f.total}</span>
            </button>
          ))}
          {s && s.folders.length === 0 && <p className="side-empty">No folders chosen yet.</p>}
          <Link to="/history" className="side-history">
            <svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round">
              <path d="M3 12a9 9 0 1 0 3-6.7L3 8" /><path d="M3 3v5h5" /><path d="M12 7v5l3 2" />
            </svg>
            <span>History<span className="side-more">: changes and undo</span></span>
          </Link>
          <Link to="/compress" className="side-compress">
            <svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
              <path d="M4 4h16M4 20h16M12 7v0M9 8l3 3 3-3M12 4v7M9 16l3-3 3 3M12 13v7" />
            </svg>
            <span>Compress<span className="side-more">: make files smaller</span></span>
          </Link>
          <Link to="/settings" className="side-settings">
            <svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round">
              <path d="M4 6h8M18 6h2M4 12h2M12 12h8M4 18h10M20 18h0" /><circle cx="15" cy="6" r="2" /><circle cx="9" cy="12" r="2" /><circle cx="17" cy="18" r="2" />
            </svg>
            <span>Settings<span className="side-more">: folders, sources, keys</span></span>
          </Link>
        </nav>

        <main className="main">
          <section className="files" aria-label="Files">
            <div className="files-head">
              <h1>{title}</h1>
              <span className="count-label">
                {loading ? "Loading…" : `${totalCount} ${totalCount === 1 ? "file" : "files"}`}
              </span>
              {ready > 0 && !confirmAll && (
                <button type="button" className="btn-primary" onClick={() => setConfirmAll(true)}>
                  Sort all {ready} ready files
                </button>
              )}
            </div>
            {confirmAll && (
              <div className="confirm" role="alertdialog" aria-label="Sort all ready files">
                <span>
                  Sort all {ready} ready files? They go into your folders as shown under each file.
                  Nothing is overwritten, and History can put them back.
                </span>
                <button type="button" className="btn-primary" disabled={sortAll.isPending} onClick={() => sortAll.mutate()}>
                  {sortAll.isPending ? "Sorting…" : `Sort ${ready} files`}
                </button>
                <button type="button" className="btn" onClick={() => setConfirmAll(false)}>Cancel</button>
              </div>
            )}
            {!folder && view === "duplicates" && <DuplicatesBar dryRun={settings.data?.dry_run !== false} />}
            {sortAll.error && <p className="error" role="alert">{(sortAll.error as Error).message}</p>}
            {sortAll.data && sortAll.data.failed > 0 && (
              <p className="error">{sortAll.data.failed} files could not be sorted; they are listed under Problems.</p>
            )}
            {folder && crumbs.length > 0 && (
              <nav className="crumbs" aria-label="Breadcrumb">
                {crumbs.map((c, i) => (
                  <span key={c.path}>
                    {i > 0 && <span aria-hidden="true"> / </span>}
                    {i < crumbs.length - 1 ? (
                      <button type="button" className="link-btn" onClick={() => go({ folder: c.path })}>{c.name}</button>
                    ) : (
                      <span aria-current="page">{c.name}</span>
                    )}
                  </span>
                ))}
              </nav>
            )}
            <div className="table" onKeyDown={onListKey} ref={listRef}>
              <div className="table-head" aria-hidden="true">
                <span /><span>Name</span><span>Status</span><span className="right">Size</span>
              </div>
              {!loading && rows.length === 0 ? (
                <div className="empty">
                  <strong>Nothing here</strong>
                  {query ? "No file matches your search." : folder ? "This folder has no media files." : EMPTY[view]}
                </div>
              ) : (
                <VirtualList
                  count={rows.length}
                  rowHeight={56}
                  activeIndex={selectedIndex}
                  onNearEnd={() => {
                    if (folder) {
                      if (folderView.hasNextPage && !folderView.isFetchingNextPage) folderView.fetchNextPage();
                    } else if (groups.hasNextPage && !groups.isFetchingNextPage) groups.fetchNextPage();
                  }}
                  render={(i) => {
                    const r = rows[i];
                    if (r.kind === "group")
                      return (
                        <button type="button" className="row group-row" data-group={r.group.key} aria-expanded={r.open}
                          onClick={() => toggle(r.group.key)}>
                          <span className="caret" aria-hidden="true">{r.open ? "▾" : "▸"}</span>
                          <span className="row-name">
                            <span className="name">{r.group.title}</span>
                            <span className="sub">{r.group.count} files · {r.group.sorted} sorted</span>
                          </span>
                          <span />
                          <span />
                        </button>
                      );
                    if (r.kind === "more")
                      return (
                        <button type="button" className="row more-row"
                          onClick={() => setOpen((o) => ({ ...o, [r.group]: (o[r.group] ?? 200) + 200 }))}>
                          Show more ({r.shown} of {r.total} shown)
                        </button>
                      );
                    if (r.kind === "folder")
                      return (
                        <button type="button" className="row folder-row" onClick={() => go({ folder: r.path })}>
                          <span className="folder-thumb" aria-hidden="true"><FolderIcon /></span>
                          <span className="row-name">
                            <span className="name">{r.name}</span>
                            <span className="sub">{r.sorted} / {r.count} sorted</span>
                          </span>
                          <span />
                          <span />
                        </button>
                      );
                    return (
                      <FileRowView file={r.file} indent={r.indent} selected={r.file.id === selected}
                        onPick={() => pick(r.file.id)} />
                    );
                  }}
                />
              )}
            </div>
          </section>

          {selected !== null && (
            <Suspense fallback={<aside className="preview" aria-label="Preview"><p className="muted">Loading…</p></aside>}>
              <PreviewPane id={selected} onClose={() => setSelected(null)} dryRun={settings.data?.dry_run !== false}
                scrollKey={scrollKey} />
            </Suspense>
          )}
        </main>
      </div>
      <CreditsFooter />
    </div>
  );
}

/** SPEC §5.6: every enabled source with its credit and link, on the About card and here. */
function CreditsFooter() {
  const { data } = useQuery({ queryKey: keys.about, queryFn: () => api<About>("/about"), staleTime: 300_000 });
  if (!data || data.credits.length === 0) return null;
  return (
    <footer className="app-footer">
      Data from{" "}
      {data.credits.map((c, i) => (
        <span key={c.id}>
          {i > 0 && " · "}
          <a href={c.url} target="_blank" rel="noreferrer noopener" title={c.text}>{c.name}</a>
        </span>
      ))}
      .
    </footer>
  );
}

function FolderIcon() {
  return (
    <svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinejoin="round">
      <path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" />
    </svg>
  );
}

function FileRowView({ file, indent, selected, onPick }: { file: FileRow; indent: boolean; selected: boolean; onPick: () => void }) {
  return (
    <button type="button" id={`row-${file.id}`} className={`row file-row${indent ? " indent" : ""}`}
      aria-pressed={selected} onClick={onPick}>
      <Thumb id={file.id} duration={file.duration} />
      <span className="row-name">
        <span className="name">{file.name}</span>
        <span className="sub">{file.sub}</span>
      </span>
      <StatusChip status={file.status} />
      <span className="size">{formatSize(file.size)}</span>
    </button>
  );
}

export function Thumb({ id, duration }: { id: number; duration: number | null }) {
  const [failed, setFailed] = useState(false);
  return (
    <span className="thumb">
      {failed ? (
        <span className="no-preview">No preview</span>
      ) : (
        <img src={`/api/v1/files/${id}/thumb`} alt="" loading="lazy" decoding="async" width={72} height={40}
          onError={() => setFailed(true)} />
      )}
      {duration ? <span className="clock">{formatDuration(duration)}</span> : null}
    </span>
  );
}
