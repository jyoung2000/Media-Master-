import { AddressBar, Glyph, Tool, useViewOption, type useHistoryBounds } from "../Explorer";
import { useEffect, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent as ReactKeyboardEvent, type MouseEvent as ReactMouseEvent, type PointerEvent as ReactPointerEvent } from "react";
import { useInfiniteQuery, useQuery, useQueries } from "@tanstack/react-query";
import { Link, useNavigate, useOutletContext } from "react-router-dom";
import { api, keys, type CompressJob, type Libraries, type Page, type PublicSettings, type UiStatus } from "../../lib/api";
import { formatSize, relativeTime, plural } from "../../lib/format";
import { BULK_LIMIT } from "../BulkConfirm";
import { StatusChip } from "../Status";
import { Thumb, FolderThumb } from "./Thumb";
import { EMPTY, click, count, isSelected, selectAll, type Mode, type Sel } from "./selection";
import { testSaving } from "../compress/facts";
import { jobFor, useVideoJobs } from "../compress/jobs";
import { CompressSub } from "../compress/CompressSub";
import { folderRow, fromServer, groupRow, listSearch, STATUS_VIEWS, type FilesQuery, type GroupItem, type Row, type ServerRow, type CompressFacts } from "./model";
import "../../styles_groups.css";

export const ROW_H = 56;

/** The status views list their files in series groups (UI_SPEC v4 §2.4). */
const GROUP_VIEWS = new Set(["left", "needs_you", "sorted", "duplicates", "problems"]);

/** The anchor a menu opens at: the pointer's place, or an element's corner. */
export interface MenuAt { x: number; y: number; from: HTMLElement | null }

export interface ListProps {
  f: FilesQuery;
  sel: Sel;
  setSel: (s: Sel) => void;
  onMenu: (at: MenuAt, next: Sel) => void;
  onWatch: (row: Row) => void;
  onOpenFolder: (path: string) => void;
  sidebar: boolean;
  onSidebar: () => void;
  details: boolean;
  onDetails: () => void;
  roots: string[];
  onRename: (row: Row) => void;
  renaming: { key: string; value: string; lock: boolean } | null;
  setRenaming: (r: { key: string; value: string; lock: boolean } | null) => void;
  onCommitRename: () => void;
  onDelete: (selection: Sel) => void;
  onLoaded: (rows: Row[], total: number, complete: boolean) => void;
  onClearFilters: () => void;
  /** The never-scanned empty state's Scan (UI_SPEC v4 §2.9). */
  onScan?: () => void;
  onSetParam: (k: string, v: string) => Promise<boolean> | void;
  onOrder: (column: string, direction: "asc" | "desc") => void;
  onMenuAt?: (row: Row, at: MenuAt) => void;
}

/** The list of Files (UI_SPEC v4 §2.4, §2.8): header with the title, count, search and filter chips;
 * columns with order buttons; virtualized rows; selection by mouse, keyboard and touch. The data is
 * paginated on the server (GET /browse/files, GET /browse/folder, or GET /quarantine). */
export function FilesList(p: ListProps) {
  const { f, sel, setSel } = p;
  const quarantine = f.view === "quarantine";
  const compressView = f.view === "compress";
  const grouped = GROUP_VIEWS.has(f.view) && !f.folder && !quarantine && !compressView;
  const jobsQ = useVideoJobs(compressView);
  const history = useOutletContext<ReturnType<typeof useHistoryBounds>>();
  const navigate = useNavigate();
  const trail = f.folder ? crumbsOf(f.folder, p.roots ?? []) : [];
  const goUp = () => {
    const parent = f.folder && parentFolder(f.folder, p.roots ?? []);
    if (parent) p.onOpenFolder(parent);
    else navigate("/?view=all");
  };
  const [tiles, setTiles] = useViewOption("mediaMaster.tiles", false);
  const canTile = !grouped && !quarantine && !compressView;
  const gallery = tiles && canTile;
  const scopedView = f.folder && f.view !== "all" && !quarantine ? STATUS_VIEWS[f.view] : null;
  const orders = quarantine ? ["name", "size", "changed"] : ["name", "status", "size", compressView ? "saving" : "changed"];
  const [search, setSearch] = useState(f.q);
  useEffect(() => setSearch(f.q), [f.q]);
  // Keep the list live while avoiding one server request per keystroke. The URL owns the query,
  // so browser navigation and shared links still restore the same search.
  const submitting = useRef(false);
  const searchNow = async () => {
    if (submitting.current || search === f.q) return;
    submitting.current = true;
    try {
      if (await p.onSetParam("q", search) === false) setSearch(f.q);
    } finally {
      submitting.current = false;
    }
  };
  // The series groups the user opened (UI_SPEC v4 §2.4): a long series is one row until it is opened.
  // Closed again when the view or a filter changes, as the selection is.
  const [open, setOpen] = useState<Set<string>>(() => new Set());
  const scopeKey = `${f.view}|${f.q}|${f.status}|${f.kind}|${f.library}|${f.locked}|${f.compress}`;
  useEffect(() => setOpen(new Set()), [scopeKey]);
  const toggleGroup = (gk: string, want?: boolean) =>
    setOpen((prev) => {
      const on = want ?? !prev.has(gk);
      if (on === prev.has(gk)) return prev;
      const next = new Set(prev);
      if (on) next.add(gk);
      else next.delete(gk);
      return next;
    });

  const q = useInfiniteQuery<AnyPage, Error>({
    queryKey: [...keys.browse, "list", quarantine ? "quarantine" : f.folder ? "folder" : grouped ? "groups" : "files", f.folder, f.view, f.q, f.order, f.dir, f.status, f.kind, f.library, f.locked, f.compress, f.why],
    initialPageParam: 0,
    queryFn: async ({ pageParam, signal }): Promise<AnyPage> => {
      if (quarantine) {
        const qs = new URLSearchParams({ limit: "50", offset: String(pageParam) });
        if (f.q) qs.set("q", f.q);
        if (f.why) qs.set("why", f.why);
        if (["name","changed","size"].includes(f.order)) { qs.set("order",f.order); qs.set("dir",f.dir); }
        const pg = await api<QuarantinePage>(`/quarantine?${qs.toString()}`, { signal });
        return { items: pg.items, total: pg.total, folders: undefined, quarantine: pg.items };
      }
      if (grouped) {
        const gp = await api<GroupPage>(`/browse/groups?${listSearch(f, Number(pageParam), 50)}`, { signal });
        return { items: [], total: gp.total, files: gp.files, groups: gp.items };
      }
      const base = listSearch(f, Number(pageParam), 50);
      if (f.folder) {
        const fv = await api<FolderPage>(`/browse/folder?${base}`, { signal });
        return { items: fv.files.items, total: fv.files.total, folders: fv.folders };
      }
      const pg = await api<Page<ServerRow>>(`/browse/files?${base}`, { signal });
      return { items: pg.items, total: pg.total };
    },
    getNextPageParam: (last, pages) => {
      // Missing recorded files still consume a slot in the server's quarantine page.
      const loaded = quarantine ? pages.length * 50 : pages.reduce((n, pg) => n + (pg.groups ?? pg.items).length, 0);
      return loaded < last.total ? loaded : undefined;
    },
  });

  // The files of each opened group, under the same view, q and filters: every page, 200 at a time.
  const openKeys = useMemo(() => (grouped ? [...open] : []), [open, grouped]);
  const childQs = useQueries({
    queries: openKeys.map((gk) => ({
      queryKey: [...keys.browse, "group", gk, f.view, f.q, f.order, f.dir, f.status, f.kind, f.library, f.locked, f.compress],
      queryFn: ({ signal }: { signal: AbortSignal }) => groupFiles(f, gk, signal),
    })),
  });
  // A signature of the opened groups' data: the rows are rebuilt when it changes, not on every render
  const childSig = openKeys.map((gk, i) => `${gk}:${childQs[i]?.dataUpdatedAt ?? 0}`).join("|");

  const rows: Row[] = useMemo(() => {
    const pages = q.data?.pages ?? [];
    if (quarantine) return pages.flatMap((pg) => (pg.items as QuarantineItem[]).map(quarantineRow));
    if (grouped) {
      // a series group is one row; its files follow it, indented, while it is open
      const out: Row[] = [];
      for (const pg of pages) {
        for (const g of pg.groups ?? []) {
          if (g.file) { out.push(fromServer(g.file)); continue; }
          out.push(groupRow(g));
          if (open.has(g.key)) {
            const i = openKeys.indexOf(g.key);
            for (const it of (i >= 0 ? childQs[i]?.data : undefined) ?? []) out.push({ ...fromServer(it), groupKey: g.key });
          }
        }
      }
      return out;
    }
    const folders = pages[0]?.folders ? pages[0].folders.map(folderRow) : [];
    return [...folders, ...pages.flatMap((pg) => (pg.items as ServerRow[]).map((it) => fromServer(it)))];
  }, [q.data, quarantine, grouped, open, childSig]); // eslint-disable-line react-hooks/exhaustive-deps
  // In a status view the total is the files under the groups; the page's total is the number of groups
  const fileTotal = q.data?.pages[0]?.files ?? q.data?.pages[0]?.total ?? 0;
  const groupCount = grouped ? q.data?.pages[0]?.total ?? 0 : 0;
  const folderCount = q.data?.pages[0]?.folders?.length ?? 0;
  const total = fileTotal + folderCount;
  // A progress event can rerender the parent. Keep the deadline tied to
  // the text, not callback identity or a changing item count.
  const submit = useRef(searchNow);
  useLayoutEffect(() => { submit.current = searchNow; });
  const bulkConfirm = useQuery({
    queryKey: keys.settings,
    queryFn: () => api<PublicSettings>("/settings"),
    enabled: total >= BULK_LIMIT,
    staleTime: 30_000,
    select: settings => settings.bulk_confirm,
  });
  const needsConfirmation = total >= BULK_LIMIT && bulkConfirm.data !== false;
  useEffect(() => {
    if (search === f.q || q.isPending) return;
    const delay = needsConfirmation ? 650 : search ? 110 : 0;
    const timer = window.setTimeout(() => void submit.current(), delay);
    return () => window.clearTimeout(timer);
  }, [search, f.q, needsConfirmation, q.isPending]);
  const complete = !grouped && q.isSuccess && !q.hasNextPage;
  useEffect(() => p.onLoaded(rows, total, complete), [rows, total, complete]); // eslint-disable-line react-hooks/exhaustive-deps

  const libs = useQuery({ queryKey: keys.libraries, queryFn: () => api<Libraries>("/libraries") });
  // the Quarantine header says how much is there and where (UI_SPEC v4 §2.8): the folders are the
  // quarantine folders of the libraries
  const qsum = useQuery({
    queryKey: [...keys.quarantine, "summary"],
    queryFn: () => api<{ files: number; bytes: number; folders: string[]; compress?: { files: number; bytes: number } }>("/quarantine/summary"),
    enabled: quarantine,
  });

  // --- virtual window ---------------------------------------------------------------
  const scroller = useRef<HTMLDivElement>(null);
  const [scrollTop, setScrollTop] = useState(0);
  const [height, setHeight] = useState(560);
  // Use the scrollport width for both the columns and the header, excluding non-overlay scrollbars.
  const [width, setWidth] = useState(0);
  const columns = gallery ? Math.max(1, Math.floor(width / 168)) : 1;
  const stride = gallery ? Math.round((width / columns - 24) / 1.618) + 78 : ROW_H;
  const topOf = (i: number) => Math.floor(i / columns) * stride;
  useEffect(() => {
    if (scroller.current) scroller.current.scrollTop = 0;
    setScrollTop(0);
  }, [scopeKey, f.folder, f.why, f.order, f.dir, gallery]);
  useEffect(() => {
    const el = scroller.current;
    if (!el) return;
    const ro = new ResizeObserver(() => {
      setHeight(el.clientHeight || 560);
      setWidth(el.clientWidth);
    });
    ro.observe(el);
    setHeight(el.clientHeight || 560);
    return () => ro.disconnect();
  }, []);
  const first = Math.max(0, (Math.floor(scrollTop / stride) - 4) * columns);
  const last = Math.min(rows.length, (Math.ceil((scrollTop + height) / stride) + 4) * columns);
  useEffect(() => {
    if (last >= rows.length - 8 && q.hasNextPage && !q.isFetchingNextPage) q.fetchNextPage();
  }, [last, rows.length, q.hasNextPage, q.isFetchingNextPage]); // eslint-disable-line react-hooks/exhaustive-deps

  // --- the cursor row: keyboard focus follows it -------------------------------------
  const cursorIndex = sel.cursor ? rows.findIndex((r) => r.key === sel.cursor) : -1;
  const focusKey = useRef<string | null>(null);
  const grid = useRef<HTMLDivElement>(null);
  const focusRow = (i: number) => {
    const row = rows[i];
    if (!row) return;
    const el = scroller.current;
    if (el) {
      const top = topOf(i);
      if (top < el.scrollTop) el.scrollTop = top;
      else if (top + stride > el.scrollTop + el.clientHeight) el.scrollTop = top + stride - el.clientHeight;
    }
    const node = grid.current?.querySelector<HTMLElement>(`[data-key="${CSS.escape(row.key)}"]`);
    if (node) node.focus({ preventScroll: true });
    else {
      // A large jump can unmount the old row before the destination exists.
      focusKey.current = row.key;
      setScrollTop(el?.scrollTop ?? 0);
    }
  };
  useLayoutEffect(() => {
    const key = focusKey.current;
    if (!key) return;
    focusKey.current = null;
    grid.current?.querySelector<HTMLElement>(`[data-key="${CSS.escape(key)}"]`)?.focus({ preventScroll: true });
  }, [first, last, sel.cursor]);

  // --- selection by mouse: click, Ctrl, Shift, box (mouse and pen), touch long press ------
  const [touchMode, setTouchMode] = useState(false);
  const pressTimer = useRef<number | undefined>(undefined);
  const modeOf = (e: { ctrlKey: boolean; metaKey: boolean; shiftKey: boolean }): Mode =>
    (e.ctrlKey || e.metaKey) && e.shiftKey ? "ctrlshift" : e.shiftKey ? "shift" : e.ctrlKey || e.metaKey ? "ctrl" : "plain";

  const clickRow = (row: Row, e: ReactMouseEvent | null, forceCtrl = false) => {
    const mode: Mode = forceCtrl ? "ctrl" : e ? modeOf(e) : "plain";
    const next = click(sel, rows, row, mode);
    setSel(next);
    return next;
  };

  const [box, setBox] = useState<{ x1: number; y1: number; x2: number; y2: number } | null>(null);
  const dragBase = useRef<Sel | null>(null);
  const onBlankDown = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (e.button !== 0 || e.pointerType === "touch") return;
    // a press on a row can still start a drag (box); its release without a move is a click on the row
    // (clickRow), so it must not clear the selection: a Shift-click's release cleared it before
    const onRow = !!(e.target as HTMLElement).closest?.(".frow");
    const el = scroller.current;
    if (!el) return;
    const r = el.getBoundingClientRect();
    const start = { x: e.clientX - r.left, y: e.clientY - r.top + el.scrollTop, cx: e.clientX, cy: e.clientY };
    const base = e.ctrlKey || e.metaKey ? sel : EMPTY;
    dragBase.current = base;
    let moved = false;
    let raf = 0;
    let lastClient = { x: e.clientX, y: e.clientY };
    const update = () => {
      const rr = el.getBoundingClientRect();
      const cy = lastClient.y - rr.top + el.scrollTop;
      const cx = lastClient.x - rr.left;
      const b = { x1: Math.min(start.x, cx), x2: Math.max(start.x, cx), y1: Math.min(start.y, cy), y2: Math.max(start.y, cy) };
      setBox(b);
      const hit: Row[] = [];
      for (let i = 0; i < rows.length; i++) {
        const top = topOf(i);
        const x = (i % columns) * width / columns;
        if (top + stride > b.y1 && top < b.y2 && (!gallery || (x < b.x2 && x + width / columns > b.x1))) hit.push(rows[i]);
      }
      const next = { ...base, all: false, rows: { ...base.rows }, anchor: base.anchor, cursor: base.cursor };
      for (const h of hit) next.rows[h.key] = h;
      setSel(next);
    };
    const onMove = (ev: PointerEvent) => {
      if (!moved && Math.hypot(ev.clientX - start.cx, ev.clientY - start.cy) < 4) return;
      moved = true;
      lastClient = { x: ev.clientX, y: ev.clientY };
      update();
      cancelAnimationFrame(raf);
      const autoScroll = () => {
        const rr = el.getBoundingClientRect();
        const dy = lastClient.y < rr.top + 40 ? -12 : lastClient.y > rr.bottom - 40 ? 12 : 0;
        if (dy) {
          el.scrollTop += dy;
          update();
          raf = requestAnimationFrame(autoScroll);
        }
      };
      raf = requestAnimationFrame(autoScroll);
    };
    const onUp = () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      cancelAnimationFrame(raf);
      setBox(null);
      if (!moved && !onRow && !(e.ctrlKey || e.metaKey)) setSel(EMPTY); // a click on empty space clears the selection
    };
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
  };

  // A long press selects the row (touch mode) and opens the menu for the selection (UI_SPEC v4 §2.6).
  const startTouch = (row: Row, x: number, y: number) => {
    window.clearTimeout(pressTimer.current);
    pressTimer.current = window.setTimeout(() => {
      setTouchMode(true);
      const next = onOf(row) ? sel : click(sel, rows, row, "ctrl");
      setSel(next);
      if (navigator.vibrate) navigator.vibrate(10);
      // the finger lifts on the menu that opened under it: that touch must not click a menu item
      const swallow = (ev: Event) => { ev.preventDefault(); ev.stopPropagation(); window.removeEventListener("touchend", swallow, true); };
      window.addEventListener("touchend", swallow, { capture: true, passive: false });
      p.onMenu({ x, y, from: null }, next);
    }, 500);
  };
  const endTouch = () => window.clearTimeout(pressTimer.current);

  // A row is selected by its own key, or by its group's row when it sits in a selected group; a group
  // left out of an "all" selection leaves its files out too (UI_SPEC v4 §2.4)
  const onOf = (row: Row): boolean => {
    const gk = row.groupKey ? `G:${row.groupKey}` : null;
    if (gk && sel.all && sel.except.includes(gk)) return false;
    if (gk && !sel.all && sel.rows[gk]) return true;
    return isSelected(sel, row.key);
  };

  // --- keyboard --------------------------------------------------------------------------
  const onKey = async (e: ReactKeyboardEvent<HTMLDivElement>) => {
    const i = cursorIndex >= 0 ? cursorIndex : 0;
    const row = rows[i];
    const k = e.key;
    const mod = e.ctrlKey || e.metaKey;
    const move = (to: number, extend: boolean) => {
      const target = rows[Math.max(0, Math.min(rows.length - 1, to))];
      if (!target) return;
      if (extend) setSel(click(sel, rows, target, "shift"));
      else if (!mod) setSel(click(sel, rows, target, "plain"));
      else setSel({ ...sel, cursor: target.key });
      focusRow(Math.max(0, Math.min(rows.length - 1, to)));
    };
    if ((k === "ArrowRight" || k === "ArrowLeft") && row?.kind === "group" && !mod && !e.shiftKey) {
      e.preventDefault();
      toggleGroup(row.groupKey as string, k === "ArrowRight");
    } else if ((k === "Backspace" || (k === "ArrowUp" && e.altKey)) && (f.folder || f.library) && !p.renaming) {
      e.preventDefault();
      goUp();
    } else if (gallery && !e.altKey && (k === "ArrowRight" || k === "ArrowLeft")) {
      e.preventDefault();
      move(k === "ArrowRight" ? i + 1 : i - 1, e.shiftKey);
    } else if (!e.altKey && (k === "ArrowDown" || k === "ArrowUp")) {
      e.preventDefault();
      move(k === "ArrowDown" ? i + columns : i - columns, e.shiftKey);
    } else if (k === "Home") { e.preventDefault(); move(0, e.shiftKey); }
    else if (k === "End") { e.preventDefault(); move(rows.length - 1, e.shiftKey); }
    else if (k === "PageDown") { e.preventDefault(); move(i + Math.max(1, Math.floor(height / stride)) * columns, e.shiftKey); }
    else if (k === "PageUp") { e.preventDefault(); move(i - Math.max(1, Math.floor(height / stride)) * columns, e.shiftKey); }
    else if (k === " " && mod && row) { e.preventDefault(); setSel(click(sel, rows, row, "ctrl")); }
    else if (k === " " && row) { e.preventDefault(); setSel(click(sel, rows, row, "plain")); }
    else if ((k === "a" || k === "A") && mod) {
      e.preventDefault();
      // Quarantine actions take explicit operation IDs. Load all pages before selecting them.
      if (quarantine && rows.length < total) {
        let page = await q.fetchNextPage();
        while (page.hasNextPage && !page.isError) page = await q.fetchNextPage();
        if (page.isError) return;
        const all = page.data?.pages.flatMap((pg) => (pg.quarantine ?? []).map(quarantineRow)) ?? [];
        setSel({ ...selectAll(sel, all), all: false });
      } else setSel(selectAll(sel, rows));
    } else if (k === "Escape") {
      if (p.renaming) p.setRenaming(null);
      else setSel(EMPTY);
    } else if (k === "Enter" && row) {
      e.preventDefault();
      if (row.kind === "group") toggleGroup(row.groupKey as string);
      else if (row.kind === "folder") p.onOpenFolder(row.path);
      else if (row.kind === "file") p.onWatch(row);
    } else if (k === "F2" && row && (row.kind === "file" || row.kind === "folder")) {
      e.preventDefault();
      p.onRename(row);
    } else if (k === "Delete" && row && !quarantine && row.kind !== "image") {
      e.preventDefault();
      const target = onOf(row) ? sel : click(sel, rows, row, "plain");
      p.onDelete(target);
    } else if ((k === "F10" && e.shiftKey) || k === "ContextMenu") {
      e.preventDefault();
      const node = grid.current?.querySelector<HTMLElement>(`[data-key="${CSS.escape(row?.key ?? "")}"]`);
      const r = node?.getBoundingClientRect();
      const next = row && !onOf(row) ? click(sel, rows, row, "plain") : sel;
      p.onMenu({ x: (r?.left ?? 0) + 24, y: (r?.bottom ?? 0), from: node ?? null }, next);
    } else if (k === "/" ) {
      e.preventDefault();
      document.getElementById("files-search")?.focus();
    } else if (k.length === 1 && !mod && row) {
      // first-letter jump (Explorer): the next row whose name starts with the letter
      const letter = k.toLowerCase();
      const start = i + 1;
      const hit = [...rows.slice(start), ...rows.slice(0, start)].findIndex((r) => r.name.toLowerCase().startsWith(letter));
      if (hit >= 0) {
        const idx = (start + hit) % rows.length;
        setSel(click(sel, rows, rows[idx], "plain"));
        focusRow(idx);
      }
    }
  };

  const onGridClick = (e: ReactMouseEvent<HTMLDivElement>) => {
    if (e.target === e.currentTarget) setSel(EMPTY);
  };

  // --- columns ----------------------------------------------------------------------------
  const setOrder = (col: string) => {
    const dir = f.order === col && f.dir === "asc" ? "desc" : "asc";
    p.onOrder(col, dir);
  };
  const ariaSort = (col: string) => (f.order === col ? (f.dir === "asc" ? "ascending" : "descending") : "none");
  const arrow = (col: string) => (f.order === col ? (f.dir === "asc" ? " ▲" : " ▼") : "");

  const selectedCount = count(sel, total);
  const chips = chipsOf(f, libs.data);
  // The pictures view is named by its one action (UI_SPEC v4 §2.3, check 9.11).
  const title = quarantine ? "Quarantine" : f.folder ? folderTitle(f.folder) : f.view === "compress" && f.kind === "image" ? "Optimize images (lossless)" : (STATUS_VIEWS[f.view] ?? "Files");
  // A search with no match is a filter too (UI_SPEC v4 §2.4: "No file matches these filters.")
  const filtered = chips.length > 0 || !!f.q;

  const rowTouchOn = touchMode;

  /** A series group row (UI_SPEC v4 §2.4): one ROW_H row with the title line "Series · N files · M sorted",
   * a chevron that opens and closes it, and the same selection, menu and touch as a file row. */
  const groupRowNode = (row: Row, i: number, selected: boolean) => {
    const gk = row.groupKey as string;
    const isOpen = open.has(gk);
    const allSorted = (row.files ?? 0) > 0 && row.sortedFiles === row.files;
    return (
      <div
        key={row.key}
        role="row"
        aria-selected={selected}
        aria-expanded={isOpen}
        aria-rowindex={i + 1}
        data-key={row.key}
        data-index={i}
        tabIndex={-1}
        className={`frow group-row${selected ? " is-selected" : ""}${allSorted ? " is-sorted" : ""}${sel.cursor === row.key ? " is-cursor" : ""}`}
        style={{ top: i * ROW_H, height: ROW_H }}
        onClick={(e) => {
          e.stopPropagation();
          if (rowTouchOn) { setSel(click(sel, rows, row, "ctrl")); return; }
          clickRow(row, e);
        }}
        onDoubleClick={() => toggleGroup(gk)}
        onPointerDown={(e) => { if (e.pointerType === "touch") startTouch(row, e.clientX, e.clientY); }}
        onPointerUp={endTouch}
        onPointerLeave={endTouch}
        onContextMenu={(e) => {
          e.preventDefault();
          const next = onOf(row) ? sel : click(sel, rows, row, "plain");
          if (next !== sel) setSel(next);
          p.onMenu({ x: e.clientX, y: e.clientY, from: null }, next);
        }}
      >
        {rowTouchOn && <span className="row-check" aria-hidden="true">{selected ? "☑" : "☐"}</span>}
        <div role="gridcell" className="cell-name group-cell">
          <button type="button" className="group-chev" aria-expanded={isOpen} aria-label={`${isOpen ? "Close" : "Open"} ${row.name}`}
            onClick={(e) => { e.stopPropagation(); toggleGroup(gk); }}>
            <Glyph name="next" size={16} />
          </button>
          <span className="group-title" title={row.name}>
            {`${row.name} · ${plural(row.files ?? 0, "file", "files")} · ${row.sortedFiles ?? 0} sorted`}
          </span>
          <button type="button" className="more-btn" aria-label={`More actions for ${row.name}`}
            onClick={(e) => {
              e.stopPropagation();
              const next = onOf(row) ? sel : click(sel, rows, row, "plain");
              setSel(next);
              const r = e.currentTarget.getBoundingClientRect();
              p.onMenu({ x: r.right, y: r.bottom, from: e.currentTarget }, next);
            }}>
            <Glyph name="more" size={19} />
          </button>
        </div>
      </div>
    );
  };
  const cols = compressView ? "var(--cmp-cols, minmax(0,1fr) 120px 96px 88px 72px)" : quarantine ? "minmax(0,1fr) 84px 190px" : "minmax(0,1fr) 100px 72px 100px";

  return (
    <section className="files-list" aria-labelledby="files-title">
      <header className="list-head-block">
        <AddressBar history={history} goUp={f.folder || f.library ? goUp : undefined}
          search={
            <form className="list-search" role="search" onSubmit={(e) => { e.preventDefault(); void searchNow(); }}>
              <Glyph name="search" size={16} />
              <label className="sr-only" htmlFor="files-search">Search name or path</label>
              <input id="files-search" type="search" value={search} placeholder="Search name or path"
                onChange={(e) => setSearch(e.target.value)} />
            </form>
          }>
          {trail.length ? trail.map((c, i) => (
            <span key={c.path} className="crumb-wrap">
              <Glyph name="next" size={13} />
              {i === trail.length - 1
                ? <span className="crumb is-here" aria-current="page" title={c.path}>{c.name}</span>
                : <button type="button" className="crumb" onClick={() => p.onOpenFolder(c.path)}>{c.name}</button>}
            </span>
          )) : <span className="crumb-wrap"><Glyph name="next" size={13} />Library</span>}
        </AddressBar>
        <div className="list-title-row">
          <Tool className="sidebar-switch" name="side" label="Sidebar" pressed={p.sidebar} onClick={p.onSidebar} />
          <h1 id="files-title" className="list-title" title={title}>{trail.at(-1)?.name ?? title}</h1>
          <span className="list-count muted" aria-live="polite">
            {q.isPending ? "Loading…" : fileTotal === 0 && folderCount > 0 ? "" : plural(fileTotal, "file", "files")}
            {grouped && !q.isPending ? `, in ${plural(groupCount, "group", "groups")}` : ""}
            {folderCount > 0 ? `${fileTotal === 0 && !q.isPending ? "" : ", "}${plural(folderCount, "folder", "folders")}` : ""}
          </span>
          {selectedCount > 0 && (
            <span className="list-selected">
              {`${selectedCount.toLocaleString()} selected`}
              <button type="button" className="btn btn-small" onClick={(e) => p.onMenu({ x: 0, y: 0, from: e.currentTarget }, sel)}>
                Actions
              </button>
            </span>
          )}
          <div className="display-options">
            <label className={gallery ? "sort-select explorer-tool in-gallery" : "sort-select explorer-tool"} title="Sort files">
              <Glyph name="order" />
              <select aria-label="Sort files" value={f.order + "-" + f.dir} onChange={(e) => {
                const [col, dir] = e.target.value.split("-");
                p.onOrder(col, dir === "desc" ? "desc" : "asc");
              }}>
                {orders.flatMap(col => ["asc", "desc"].map(dir =>
                  <option key={col + dir} value={col + "-" + dir}>
                    {col[0].toUpperCase() + col.slice(1)} ({dir === "desc" ? "descending" : "ascending"})
                  </option>
                ))}
              </select>
            </label>
            {canTile && <div className="segmented" role="group" aria-label="View mode">
              <Tool name="list" label="List view" pressed={!tiles} onClick={() => setTiles(false)} />
              <Tool name="tiles" label="Gallery view" pressed={tiles} onClick={() => setTiles(true)} />
            </div>}
            <Tool className="details-switch" name="info" label="Details pane" pressed={p.details} onClick={p.onDetails} />
          </div>
          {quarantine && (
            // UI_SPEC v4 §2.8: the Quarantine view filters by why, and its search box searches name or path
            <label className="why-filter">
              <span className="sr-only">Why</span>
              <select aria-label="Why" value={f.why ?? ""} onChange={(e) => p.onSetParam("why", e.target.value)}>
                <option value="">Any reason</option>
                {Object.entries(WHY).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
              </select>
            </label>
          )}
        </div>
        {scopedView && (
          <div className="folder-filter">
            <span>Showing only <strong>{scopedView}</strong></span>
            <Link className="link-btn" to={"?view=all&folder=" + encodeURIComponent(f.folder ?? "")}>Show all in folder</Link>
          </div>
        )}
        {(filtered || quarantine && f.why) && (
          <ul className="chips" aria-label="Active filters">
            {chips.map((c) => (
              <li key={c.key}>
                <span className="filter-chip">
                  {c.label}
                  <button type="button" className="chip-x" aria-label={`Remove filter: ${c.label}`} onClick={() => p.onSetParam(c.param, "")}>×</button>
                </span>
              </li>
            ))}
            {quarantine && f.why && (
              <li>
                <span className="filter-chip">
                  Why: {f.why}
                  <button type="button" className="chip-x" aria-label="Remove filter: why" onClick={() => p.onSetParam("why", "")}>×</button>
                </span>
              </li>
            )}
          </ul>
        )}
        {quarantine && (
          <p className="quarantine-head muted">
            {qsum.data && `${plural(qsum.data.files + (qsum.data.compress?.files ?? 0), "file", "files")}, ${formatSize(qsum.data.bytes + (qsum.data.compress?.bytes ?? 0))}${qsum.data.folders.length ? `, in ${qsum.data.folders.join(", ")}` : ""}. `}
            Removed duplicates and deleted files wait here before they're gone for good. Files leave when their time is up or when you clear them; <Link to="/settings#quarantine">Settings › Quarantine</Link> sets the days.
          </p>
        )}
      </header>

      <div className={gallery ? "list-table is-gallery" : "list-table"} role="table" aria-label={title} aria-rowcount={rows.length}>
        <div className="list-head" role="row" style={{ gridTemplateColumns: cols, width: width || undefined }}>
          <div role="columnheader" aria-sort={ariaSort("name")} className="col-name">
            <button type="button" className="col-btn" onClick={() => setOrder("name")}>Name{arrow("name")}</button>
          </div>
          {compressView && <div role="columnheader" className="col-state"><span>State</span></div>}
          {!quarantine && (
            <div role="columnheader" aria-sort={ariaSort("status")}>
              <button type="button" className="col-btn" onClick={() => setOrder("status")}>Status{arrow("status")}</button>
            </div>
          )}
          {compressView && (
            <div role="columnheader" aria-sort={ariaSort("saving")}>
              <button type="button" className="col-btn" onClick={() => setOrder("saving")}>Saving{arrow("saving")}</button>
            </div>
          )}
          <div role="columnheader" aria-sort={ariaSort("size")}>
            <button type="button" className="col-btn" onClick={() => setOrder("size")}>Size{arrow("size")}</button>
          </div>
          {!quarantine && !compressView && (
            <div role="columnheader" aria-sort={ariaSort("changed")}>
              <button type="button" className="col-btn" onClick={() => setOrder("changed")}>Changed{arrow("changed")}</button>
            </div>
          )}
          {quarantine && <div role="columnheader"><span>Removed</span></div>}
        </div>

        <div
          className={`list-scroll${rowTouchOn ? " touch-select" : ""}`}
          ref={scroller}
          onScroll={(e) => setScrollTop(e.currentTarget.scrollTop)}
          onPointerDown={onBlankDown}
        >
          <div
            className="list-rows"
            ref={grid}
            role="rowgroup"
            tabIndex={0}
            aria-multiselectable="true"
            onKeyDown={onKey}
            onClick={onGridClick}
            style={{ height: Math.ceil(rows.length / columns) * stride }}
            onFocus={() => { if (!sel.cursor && rows[0]) setSel({ ...sel, cursor: rows[0].key }); }}
          >
            {rows.slice(first, last).map((row, j) => {
              const i = first + j;
              const on = onOf(row);
              if (row.kind === "group") return groupRowNode(row, i, on);
              const sorted = row.status === "sorted" || (row.kind === "folder" && !!row.folderCount && row.folderSorted === row.folderCount);
              const renamingHere = p.renaming?.key === row.key;
              return (
                <div
                  key={row.key}
                  role="row"
                  aria-selected={on}
                  aria-rowindex={i + 1}
                  data-key={row.key}
                  data-index={i}
                  tabIndex={-1}
                  className={`frow${on ? " is-selected" : ""}${sorted ? " is-sorted" : ""}${row.locked ? " is-locked" : ""}${sel.cursor === row.key ? " is-cursor" : ""}${row.groupKey ? " is-child" : ""}`}
                  style={gallery ? {
                    top: topOf(i), height: stride, left: (i % columns) * 100 / columns + "%", width: 100 / columns + "%", right: "auto",
                  } : { top: i * ROW_H, height: ROW_H, gridTemplateColumns: cols }}
                  onClick={(e) => {
                    e.stopPropagation();
                    if (rowTouchOn) { setSel(click(sel, rows, row, "ctrl")); return; }
                    if (renamingHere) return;
                    if (row.kind === "folder" && (e.nativeEvent as PointerEvent).pointerType === "touch") {
                      p.onOpenFolder(row.path);
                      return;
                    }
                    clickRow(row, e);
                  }}
                  onDoubleClick={() => {
                    if (row.kind === "folder") p.onOpenFolder(row.path);
                    else if (row.kind === "file") p.onWatch(row);
                  }}
                  onPointerDown={(e) => { if (e.pointerType === "touch") startTouch(row, e.clientX, e.clientY); }}
                  onPointerUp={endTouch}
                  onPointerLeave={endTouch}
                  onContextMenu={(e) => {
                    e.preventDefault();
                    const next = onOf(row) ? sel : click(sel, rows, row, "plain");
                    if (next !== sel) setSel(next);
                    p.onMenu({ x: e.clientX, y: e.clientY, from: null }, next);
                  }}
                >
                  {rowTouchOn && (
                    <span className="row-check" aria-hidden="true">{on ? "☑" : "☐"}</span>
                  )}
                  <div role="gridcell" className="cell-name">
                    {row.kind === "file" && compressView === false && row.id != null && <Thumb key={row.changed} id={row.id} duration={row.duration ?? null} changed={row.changed} />}
                    {row.kind === "image" && <span className="thumb thumb-image" aria-hidden="true"><Glyph name="compress-image" size={24} /></span>}
                    {row.kind === "folder" && <FolderThumb key={row.folderThumbId} id={row.folderThumbId} />}
                    <span className="name-block" data-kind={row.kind}>
                      {renamingHere ? (
                        <RenameField value={p.renaming!.value} lock={p.renaming!.lock}
                          onChange={(v) => p.setRenaming({ ...p.renaming!, value: v })}
                          onLock={(v) => p.setRenaming({ ...p.renaming!, lock: v })}
                          onSave={p.onCommitRename} onCancel={() => p.setRenaming(null)} />
                      ) : (
                        <>
                          <span className="name" title={row.path}>
                            {row.locked && <span className="lock-ico" aria-label="Locked">🔒 </span>}
                            {row.name}
                          </span>
                          {!compressView && row.compress?.state === "compressed" && (
                            // A file mediaMaster compressed says so in every view.
                            <span className="badge badge-compressed"
                              title={row.compress.saving_bytes ? `Compressed by mediaMaster, ${formatSize(row.compress.saving_bytes)} saved` : "Compressed by mediaMaster"}>
                              Compressed{row.compress.saving_bytes ? ` · −${formatSize(row.compress.saving_bytes)}` : ""}
                            </span>
                          )}
                          {!compressView && row.compress?.state === "queued" && (
                            <span className="badge badge-compressing" title="Waiting to be compressed, or being compressed now">Compressing</span>
                          )}
                          {compressView && row.kind === "file" ? <CompressSub row={row} /> : (
                          <span className="sub muted">
                            {gallery && row.kind === "folder" && !row.sub && plural(row.folderCount ?? 0, "file", "files")}
                            {row.locked ? (row.lockedBy ? `Locked by folder ${row.lockedBy}` : "Locked") + (row.sub ? " · " : "") : ""}
                            {row.sub}
                          </span>
                          )}
                        </>
                      )}
                    </span>
                    {!renamingHere && (
                      <button type="button" className="more-btn" aria-label={`More actions for ${row.name}`}
                        onClick={(e) => { e.stopPropagation(); const next = onOf(row) ? sel : click(sel, rows, row, "plain"); setSel(next); const r = e.currentTarget.getBoundingClientRect(); p.onMenu({ x: r.right, y: r.bottom, from: e.currentTarget }, next); }}>
                        <Glyph name="more" size={19} />
                      </button>
                    )}
                  </div>
                  {compressView && (
                    <div role="gridcell" className="cell-state">
                      <CompressState row={row} />
                    </div>
                  )}
                  {!quarantine && (
                    <div role="gridcell" className="cell-status">
                      {row.status ? <StatusChip status={row.status as UiStatus} /> : row.kind === "folder" ? <span className="muted">{(row.folderCount ?? 0).toLocaleString()} {row.folderCount === 1 ? "file" : "files"}</span> : null}
                    </div>
                  )}
                  {compressView && (
                    <div role="gridcell" className="cell-saving">{savingText(row.compress, jobFor(jobsQ.data?.items, row))}</div>
                  )}
                  <div role="gridcell" className="cell-size">{row.size != null ? formatSize(row.size) : ""}</div>
                  {!quarantine && !compressView && (
                    <div role="gridcell" className="cell-changed muted">{row.changed ? relativeTime(new Date(row.changed * 1000).toISOString()) : ""}</div>
                  )}
                  {quarantine && (
                    // UI_SPEC v4 §2.8: when it was removed (the reason is in the name cell's line)
                    <div role="gridcell" className="cell-changed muted">{row.changed ? `Removed ${relativeTime(new Date(row.changed * 1000).toISOString())}` : ""}</div>
                  )}
                </div>
              );
            })}
            {box && (
              <div className="sel-box" style={{ left: box.x1, top: box.y1, width: box.x2 - box.x1, height: box.y2 - box.y1 }} />
            )}
          </div>
          {q.isPending && <p className="center muted">Loading…</p>}
          {!q.isPending && rows.length === 0 && (
            <div className="empty">
              {filtered ? (
                <>
                  <p>No file matches these filters.</p>
                  <button type="button" className="btn" onClick={p.onClearFilters}>Clear filters</button>
                </>
              ) : quarantine ? (
                <p>Quarantine is empty. Files you delete and removed duplicates wait here before they're gone for good.</p>
              ) : compressView && total === 0 ? (
                <>
                  <p>Nothing scanned yet. Scan looks through your library folders. It changes nothing.</p>
                  {p.onScan && <button type="button" className="btn btn-primary" onClick={p.onScan}>Scan</button>}
                </>
              ) : compressView ? (
                <p>Nothing to make smaller here. Everything is already efficient or was skipped. Check what can be made smaller from the menu of a folder.</p>
              ) : f.view === "sorted" ? (
                <p>Nothing is sorted yet. Sorted files show here once Sort has put them in their library folder.</p>
              ) : f.view === "duplicates" ? (
                <p>No duplicates found. Look for duplicates from the menu of a folder or of your files.</p>
              ) : f.view === "problems" ? (
                <p>No problems. Files that failed or were left alone show here with the reason.</p>
              ) : f.view === "needs_you" ? (
                <p>Nothing needs you right now.</p>
              ) : f.view === "left" ? (
                <p>Nothing to sort here. Everything is already in place, or was skipped; see Problems for the reasons.</p>
              ) : (
                <p>Nothing scanned yet. Scan looks through your library folders. It changes nothing.</p>
              )}
            </div>
          )}
          {q.isError && <p className="error" role="alert">{(q.error as Error).message}</p>}
        </div>
        {rowTouchOn && (
          <div className="touch-bar" role="toolbar" aria-label="Selection">
            <span>{selectedCount} selected</span>
            <button type="button" className="btn" onClick={() => { setTouchMode(false); setSel(EMPTY); }}>Done</button>
            <button type="button" className="btn btn-primary" onClick={(e) => { const r = e.currentTarget.getBoundingClientRect(); p.onMenu({ x: r.left, y: r.top, from: e.currentTarget }, sel); }}>More</button>
          </div>
        )}
      </div>
    </section>
  );
}

/** GET /browse/groups: one page of the series groups of a status view, with the files under them. */
export interface GroupPage { items: GroupItem[]; total: number; files: number; limit: number; offset: number }

/** Every file of one series group in the view (GET /browse/files?group=...), 200 at a time. */
async function groupFiles(f: FilesQuery, gk: string, signal: AbortSignal): Promise<ServerRow[]> {
  const out: ServerRow[] = [];
  for (;;) {
    const pg = await api<Page<ServerRow>>(`/browse/files?${listSearch(f, out.length, 200)}&group=${encodeURIComponent(gk)}`, { signal });
    out.push(...pg.items);
    if (pg.items.length === 0 || out.length >= pg.total) return out;
  }
}

type FolderEntry = Parameters<typeof folderRow>[0];
export interface FolderPage { path: string; folders: FolderEntry[]; files: Page<ServerRow> }
/** One page of the list, whichever endpoint answered it. */
export interface AnyPage {
  items: unknown[];
  total: number;
  folders?: FolderEntry[];
  quarantine?: QuarantineItem[];
  /** A status view: the page's series groups, and the files under all of them (`total` is the groups) */
  groups?: GroupItem[];
  files?: number;
}
export interface QuarantinePage extends Page<QuarantineItem> {}
export interface QuarantineItem {
  op_id?: number;
  name: string;
  original_path?: string | null;
  quarantine_path?: string | null;
  size: number | null;
  removed_at: string | null;
  why?: string | null;
  purge_after?: string | null;
  protected_until?: string | null;
  kept?: string | null;
  recorded?: boolean;
}

export function quarantineRow(it: QuarantineItem): Row {
  const recorded = it.recorded !== false;
  return {
    key: recorded ? `q:${it.op_id}` : `u:${it.quarantine_path}`,
    kind: "quarantine",
    id: null,
    candidateId: null,
    opId: it.op_id ?? null,
    path: it.original_path ?? it.quarantine_path ?? it.name,
    name: it.name,
    sub: WHY[it.why ?? ""] ?? (recorded ? "Removed" : "No record of where this came from"),
    status: null,
    size: it.size,
    changed: it.removed_at ? Date.parse(it.removed_at) / 1000 : null,
    locked: false,
    lockedBy: null,
    compress: null,
    recorded,
    why: it.why ?? undefined,
    kept: it.kept ?? undefined,
    protectedUntil: it.protected_until,
  };
}

const WHY: Record<string, string> = {
  duplicate: "Removed duplicate",
  deleted: "Deleted by you",
  compressed_original: "Original kept after compressing",
};

function savingText(c: CompressFacts | null, job: CompressJob | null): string {
  if (!c) return "";
  const saved = c.saving_bytes ?? (job?.status === "done" && job.src_bytes && job.out_bytes != null ? job.src_bytes - job.out_bytes : null);
  if (saved != null && saved > 0) return `${formatSize(saved)} saved`;
  const t = testSaving(c.test);
  return t ? `${t.pct}${t.fps ? ` · ${t.fps}` : ""}` : "";
}

const COMPRESS_WORD: Record<string, string> = {
  can_shrink: "Can be smaller",
  queued: "In the queue",
  compressed: "Done",
  skipped: "Skipped",
};

function CompressState({ row }: { row: Row }) {
  const c = row.compress;
  if (!c) return <span className="muted">Not checked</span>;
  return (
    <span className="compress-state" title={c.skipped_reason ?? undefined}>
      {c.job?.status === "failed" ? "Not done" : COMPRESS_WORD[c.state] ?? c.state}
      {c.job?.status === "failed" ? <span className="sub muted"> Original is safe in quarantine</span> : null}
      {c.becomes ? <span className="sub muted"> · becomes {c.becomes}</span> : null}
      {c.state === "skipped" && c.skipped_reason ? <span className="sub muted"> {c.skipped_reason}</span> : null}
    </span>
  );
}

function RenameField(props: { value: string; lock: boolean; onChange: (v: string) => void; onLock: (v: boolean) => void; onSave: () => void; onCancel: () => void }) {
  return (
    <span className="rename" onClick={(e) => e.stopPropagation()}>
      <input
        autoFocus
        aria-label="New name"
        value={props.value}
        onChange={(e) => props.onChange(e.target.value)}
        onKeyDown={(e) => {
          // The keys belong to the name field: the list must not read them (Enter would watch the file).
          e.stopPropagation();
          if (e.key === "Enter") { e.preventDefault(); props.onSave(); }
          if (e.key === "Escape") { e.preventDefault(); props.onCancel(); }
        }}
        onBlur={() => props.onSave()}
        onFocus={(e) => e.currentTarget.select()}
      />
      <label className="rename-lock">
        <input type="checkbox" checked={props.lock} onChange={(e) => props.onLock(e.target.checked)}
          onMouseDown={(e) => e.preventDefault()} />
        Lock name against automatic changes
      </label>
      <span className="muted rename-note">{props.lock ? "Unlock in Files before undoing." : "Auto-sort may rename unlocked files."}</span>
    </span>
  );
}

function folderTitle(path: string): string {
  const parts = path.split("/").filter(Boolean);
  return parts.slice(-2).join("/") || path;
}

/** The filter chips of the list header (UI_SPEC v4 §2.4). */
function chipsOf(f: FilesQuery, libs: Libraries | undefined): { key: string; label: string; param: string }[] {
  const out: { key: string; label: string; param: string }[] = [];
  if (f.status) out.push({ key: "status", label: `Status: ${f.status.replace("_", " ")}`, param: "status" });
  if (f.kind && f.view !== "compress") out.push({ key: "kind", label: `Kind: ${f.kind === "image" ? "Pictures" : "Videos"}`, param: "kind" });
  if (f.library) {
    const ids = f.library.split(",");
    const names = new Set<string>();
    for (const cat of ["tv", "movie", "anime", "mixed", "new"] as const) {
      if ((libs?.[cat] ?? []).some((x) => ids.includes(String(x.id)))) names.add({ tv: "TV", movie: "Movies", anime: "Anime", mixed: "Mixed", new: "New files" }[cat]);
    }
    out.push({ key: "library", label: `Library: ${[...names].join(", ") || "chosen"}`, param: "library" });
  }
  if (f.locked) out.push({ key: "locked", label: f.locked === "true" ? "Locked" : "Not locked", param: "locked" });
  if (f.compress) out.push({ key: "compress", label: `Compress: ${COMPRESS_WORD[f.compress] ?? f.compress}`, param: "compress" });
  return out;
}

export { savingText };

/** The breadcrumb of an open folder: from the library folder down (its parents are not browsable). */
export function crumbsOf(folder: string, roots: string[]): { name: string; path: string }[] {
  const root = [...roots].sort((a, b) => b.length - a.length).find((r) => folder === r || folder.startsWith(r.replace(/\/$/, "") + "/"));
  const base = root ? root.replace(/\/$/, "") : "";
  const parts = folder.slice(base.length).split("/").filter(Boolean);
  const out = base ? [{ name: base.split("/").filter(Boolean).pop() ?? base, path: base }] : [];
  let cur = base;
  for (const part of parts) {
    cur = `${cur}/${part}`;
    out.push({ name: part, path: cur });
  }
  return out.length ? out : [{ name: folder, path: folder }];
}

export function parentFolder(folder: string, roots: string[]): string | null {
  const c = crumbsOf(folder, roots);
  return c.length > 1 ? c[c.length - 2].path : null;
}
