import { useQuarantine } from "../components/QuarantineSwitch";
import { useViewOption, Glyph } from "../components/Explorer";
import { useCallback, useEffect, useMemo, useRef, useState, type MouseEvent as ReactMouseEvent } from "react";
import { useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError, api, keys, post, type Capabilities, type FileDetail, type Libraries } from "../lib/api";
import { useBulkConfirm } from "../components/BulkConfirm";
import { useSaySo } from "../components/SaySo";
import { ConfirmDialog } from "../components/ConfirmDialog";
import { ContextMenu, type MenuEntry, type MenuPos } from "../components/ContextMenu";
import { CombineFolders } from "../components/files/CombineFolders";
import { FolderPicker } from "../components/FoldersCard";
import { Sidebar, type SideTarget } from "../components/files/Sidebar";
import { AutoSort } from "../components/files/AutoSort";
import { FilesList, type MenuAt } from "../components/files/FilesList";
import { Pane } from "../components/files/Pane";
import { Player } from "../components/files/Player";
import DuplicatePanels from "../components/DuplicatePanels";
import { JobProgress } from "../components/JobProgress";
import { seedJob } from "../lib/api_history_settings";
import SuspiciousFiles from "../components/SuspiciousFiles";
import { bodiesOf, entriesFor, type Ask, type Handlers, type LibInfo, type Target } from "../components/files/menu";
import { AskDialog } from "../components/files/Ask";
import { ChangeMatch } from "../components/files/ChangeMatch";
import { ShareDialog } from "../components/files/ShareDialog";
import { ReleaseDialog } from "../components/files/ReleaseDialog";
import type { ArrMode } from "../lib/arr";
import { EMPTY, count, selectedRows, type Sel } from "../components/files/selection";
import { readQuery, type Row } from "../components/files/model";
import { formatSize } from "../lib/format";
import { encoderView } from "../lib/encoder";

interface Menu { at: MenuPos; sel: Sel; side?: SideTarget }
type Dialog =
  | { kind: "delete"; rows: Row[]; selection: Sel; count: number }
  | { kind: "restore-to"; rows: Row[] }
  | { kind: "ext"; row: Row; name: string; lock: boolean; question: string }
  | { kind: "ask"; ask: Ask }
  | { kind: "match"; id: number }
  | { kind: "share"; row: Row }
  | { kind: "releases"; row: Row; mode: ArrMode; itemKey?: string }
  | { kind: "scan-done" }
  | null;

/** The Files screen (UI_SPEC v4 §2): the sidebar, the list and the pane, with the one menu. Its state is
 * the URL (view, folder, filters, order, search) plus the selection. Every action runs through the
 * menu (lib/api, SaySo for checked writes) and becomes a job in the activity bar. */
export default function Browse() {
  const [sp, setSp] = useSearchParams();
  const f = useMemo(() => readQuery(sp), [sp]);
  const navigate = useNavigate();
  const location = useLocation();
  const qc = useQueryClient();
  const quarantine = useQuarantine();
  const run = useSaySo();
  const confirmBulk = useBulkConfirm();

  const [combine, setCombine] = useState<string[] | null>(null);
  const [selection, setSel] = useState<Sel>(EMPTY);
  // Removals started on this page, each with its own progress bar above the list.
  const [removals, setRemovals] = useState<number[]>([]);
  const track = (answer: unknown) => {
    const job = (answer as { job?: { id?: number } } | null)?.job;
    if (job?.id == null) return;
    seedJob(qc, job as never);
    setRemovals((cur) => (cur.includes(job.id as number) ? cur : [...cur, job.id as number]));
  };
  // Duplicates: two panels (kept copy | worse copies) by default; the plain file list stays one click away.
  const [dupMode, setDupModeState] = useState<"panels" | "list">(() => (localStorage.getItem("mm.dupMode") === "list" ? "list" : "panels"));
  const setDupMode = (m: "panels" | "list") => { localStorage.setItem("mm.dupMode", m); setDupModeState(m); };
  const dupPanels = f.view === "duplicates" && dupMode === "panels";
  const [menu, setMenu] = useState<Menu | null>(null);
  const [dialog, setDialog] = useState<Dialog>(null);
  const [renaming, setRenaming] = useState<{ key: string; value: string; lock: boolean; row: Row } | null>(null);
  const [watch, setWatch] = useState<Row | null>(null);
  const [list, setList] = useState<{ rows: Row[]; total: number }>({ rows: [], total: 0 });
  // Keep the selection by key while new page data replaces stale row objects.
  const sel = useMemo(() => {
    if (!selection.all && !Object.keys(selection.rows).length) return selection;
    const rows = { ...selection.rows };
    for (const row of list.rows) {
      if (selection.all || rows[row.key]) rows[row.key] = row;
    }
    return { ...selection, rows };
  }, [selection, list.rows]);
  const [note, setNote] = useState<{ text: string; error?: boolean; fix?: { label: string; go: () => void } } | null>(null);
  const [busy, setBusy] = useState(false);
  const [sideOpen, setSideOpen] = useState(false);
  const [details, setDetails] = useViewOption("mediaMaster.details", true);
  const [sidebar, setSidebar] = useViewOption("mediaMaster.sidebar", true);
  useEffect(() => setSideOpen(false), [location.key]);
  useEffect(() => {
    if (!sideOpen) return;
    const close = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setSideOpen(false);
        document.querySelector<HTMLButtonElement>(".views-toggle")?.focus();
      }
    };
    document.addEventListener("keydown", close);
    return () => document.removeEventListener("keydown", close);
  }, [sideOpen]);

  const libsQ = useQuery({ queryKey: keys.libraries, queryFn: () => api<Libraries>("/libraries") });
  const capsQ = useQuery({ queryKey: keys.compressCaps, queryFn: () => api<Capabilities>("/compress/capabilities") });
  const encoder = useMemo(() => encoderView(capsQ.data), [capsQ.data]);
  // A server that has never looked for an encoder is asked once, as the Compress card does (UI_SPEC v4 §10).
  const askedLook = useRef(false);
  useEffect(() => {
    if (askedLook.current || capsQ.data?.state !== "unknown") return;
    askedLook.current = true;
    post<Capabilities>("/compress/capabilities/redetect").then((c) => qc.setQueryData(keys.compressCaps, c)).catch(() => undefined);
  }, [capsQ.data, qc]);
  const libs: LibInfo = useMemo(() => {
    const ids: Record<string, string> = {};
    const roots = new Map<string, string>();
    const d = libsQ.data;
    if (d) {
      for (const cat of ["tv", "movie", "anime", "mixed", "other", "new"] as const) {
        const folders = d[cat] ?? [];
        // New files are watch rules: they have no library folder id, so the library filter skips them.
        ids[cat] = cat === "new" ? "" : folders.map((x) => x.id).join(",");
        for (const x of folders) roots.set(x.path, cat);
      }
    }
    return { ids, roots };
  }, [libsQ.data]);

  // The selection is cleared when the view, the folder or a filter changes; it survives live updates.
  const scope = `${f.view}|${f.folder ?? ""}|${f.library ?? ""}|${f.q}|${f.status}|${f.kind}|${f.locked}|${f.compress}|${f.why}`;
  useEffect(() => {
    setSel(EMPTY);
    setMenu(null);
    setRenaming(null);
  }, [scope]);
  // A menu does not survive a change of place (UI_SPEC v4 §2.6).
  useEffect(() => setMenu(null), [location.pathname, location.search]);

  const setParam = useCallback(async (k: string, v: string) => {
    if ((sp.get(k) ?? "") === v) return true;
    if (k !== "view" && !await confirmBulk("FILTER", list.total)) return false;
    const next = new URLSearchParams(sp);
    if (v) next.set(k, v);
    else next.delete(k);
    if (k === "library" && v) {
      next.delete("folder");
      next.set("view", "all");
    }
    if (k === "kind" && v === "image") {
      next.set("view", "compress");
      next.delete("folder");
    }
    if (k === "view") {
      next.delete("folder");
    }
    setSp(next, { replace: k === "q" });
    return true;
  }, [sp, setSp, list.total, confirmBulk]);
  const go = (to: string) => navigate(to);
  const clearFilters = async () => {
    if (!await confirmBulk("FILTER", list.total)) return;
    const next = new URLSearchParams(sp);
    for (const k of ["status", "kind", "library", "locked", "compress", "q"]) next.delete(k);
    if (f.view === "compress") next.set("kind", "video");
    setSp(next);
  };
  const rootsList = useMemo(() => [...libs.roots.keys()], [libs]);
  // Opening a folder keeps the view (a view is a filter on the open folder); the global views,
  // which have no folder, show the folder's files instead.
  const openFolder = (path: string) => {
    const next = new URLSearchParams(sp);
    next.set("folder", path);
    next.delete("library");
    const v = next.get("view");
    if (v === "quarantine" || (v === "compress" && next.get("kind") === "image")) {
      next.set("view", "all");
      next.delete("kind");
    }
    setSp(next);
  };

  const [rechecking, setRechecking] = useState(false);
  const say = (text: string) => setNote({ text });
  const fail = (e: unknown, fix?: { label: string; go: () => void }) => setNote({ text: e instanceof Error ? e.message : String(e), error: true, fix });
  const refresh = () => {
    for (const k of [keys.browse, keys.summary, keys.sizes, keys.activity, keys.libraries, keys.pane, keys.selection, ["folder-series"]]) qc.invalidateQueries({ queryKey: k });
  };

  const handlers: Handlers = {
    run: run as Handlers["run"],
    go,
    rename: (row) => startRename(row),
    combine: setCombine,
    remove: (target) => confirmDelete(target),
    watch: (row) => setWatch(row),
    share: (row) => setDialog({ kind: "share", row }),
    releases: (row, mode, itemKey) => setDialog({ kind: "releases", row, mode, itemKey }),
    restoreTo: (rows) => setDialog({ kind: "restore-to", rows }),
    setFilter: (k, v) => setParam(k, v),
    clearFilters,
    lock: (t, locked) => lockTarget(t, locked),
    done: say,
    track: (answer) => track(answer),
    fail,
    ask: (a) => setDialog({ kind: "ask", ask: a }),
    changeMatch: (row) => { if (row.id != null) setDialog({ kind: "match", id: row.id }); },
    leave: (row) => {
      if (row.id == null) return;
      api<FileDetail>(`/files/${row.id}`)
        .then((d) => {
          const rid = d.group?.review_id;
          if (!rid) throw new Error("This file has no open question to leave.");
          return post(`/review/${rid}/skip`);
        })
        .then(() => { say("Left here. It stays as it is until its folder changes."); refresh(); })
        .catch(fail);
    },
    showHistory: (row) => {
      if (row.id == null) return;
      api<FileDetail>(`/files/${row.id}`)
        .then((d) => go(d.uid ? `/history?file=${encodeURIComponent(d.uid)}` : `/history?q=${encodeURIComponent(row.name)}`))
        .catch(fail);
    },
    plain: (path, label) => {
      post(path)
        .then(() => { say(`${label}: started.`); refresh(); })
        .catch(fail);
    },
    scan: (path) => {
      setBusy(true);
      run(`/items/scan?wait=false`, { selection: { folder: path } })
        .then(() => say(`Scanning ${path}: started. Its files show as they are found.`))
        .catch(fail)
        .finally(() => setBusy(false));
    },
  };

  /** The target of a menu: the selection, or the sidebar item the menu was opened on. */
  const targetOf = (m: Menu): Target => {
    const rows = m.side?.library ? [] : m.side?.row ? [m.side.row] : m.side?.quarantine ? [] : selectedRows(m.sel);
    return { f, sel: m.sel, rows, side: m.side, total: list.total, libs, encoder };
  };

  const openMenu = (at: MenuAt, next: Sel, side?: SideTarget) => {
    const anchor = at.x === 0 && at.y === 0 ? at.from?.getBoundingClientRect() : null;
    setMenu({ at: { x: anchor?.left ?? at.x, y: anchor?.bottom ?? at.y, from: at.from ?? (document.activeElement as HTMLElement | null) }, sel: next, side });
  };
  const menuEntries: MenuEntry[] = useMemo(() => (menu ? entriesFor(targetOf(menu), handlers) : []), [menu, f, libs, list.total]); // eslint-disable-line react-hooks/exhaustive-deps

  const startRename = (row: Row) => {
    if (row.kind === "folder" && libs.roots.has(row.path)) {
      say("This is one of your library folders; change it in Settings");
      return;
    }
    setRenaming({ key: row.key, value: row.name, lock: false, row });
  };
  const sendRename = (row: Row, name: string, lock: boolean, confirmExtension: boolean) => {
    const body = row.kind === "folder"
      ? { folder: row.path, name, lock }
      : { id: row.id, name, lock, confirm_extension: confirmExtension };
    run(`/items/rename?wait=false`, body)
      .then((r) => r !== null && say(`Renaming to ${name}.`))
      .catch((e: unknown) => {
        // A change of extension is asked first (plan §8.2): the server's question, then the same rename confirmed.
        if (e instanceof ApiError && e.status === 409 && e.message.startsWith("Change the extension") && !confirmExtension) {
          setDialog({ kind: "ext", row, name, lock, question: e.message });
          return;
        }
        fail(e);
      });
  };
  const commitRename = () => {
    const r = renaming;
    if (!r) return;
    setRenaming(null);
    const name = r.value.trim();
    if (!name || name === r.row.name) return;
    sendRename(r.row, name, r.lock, false);
  };

  const lockTarget = (t: Target, locked: boolean) => {
    const bodies = bodiesOf(t);
    if (!bodies) return;
    Promise.all(bodies.map((selection) => post(`/items/lock`, { selection, locked })))
      .then(() => { say(locked ? "Locked. mediaMaster keeps these names and places." : "Unlocked."); refresh(); })
      .catch(fail);
  };

  const confirmDelete = (target: Sel) => {
    const rows = selectedRows(target);
    if (!rows.length) return;
    setDialog({ kind: "delete", rows, selection: target, count: count(target, list.total) });
  };
  const doDeleteRows = (onlyRows: Sel) => {
    const rows = selectedRows(onlyRows);
    if (!rows.length) return;
    const bodies = bodiesOf({ f, sel: onlyRows, rows, total: list.total, libs }) ?? [];
    setDialog(null);
    if (!bodies.length) return;
    const selection = bodies.length === 1 ? bodies[0] : { parts: bodies };
    run("/items/delete?wait=false", { selection })
      .then((r) => r !== null && say("Removal started. Check History for details."))
      .catch(fail);
  };
  const doDelete = () => {
    if (dialog?.kind !== "delete") return;
    doDeleteRows(dialog.selection);
  };

  const quarantineRestoreTo = (folder: string) => {
    if (dialog?.kind !== "restore-to") return;
    const ops = dialog.rows.map((r) => r.opId).filter((x): x is number => x != null);
    setDialog(null);
    run(`/quarantine/restore?async=true`, { op_ids: ops, mode: "to_folder", folder })
      .then(() => say(`Restoring ${ops.length} to ${folder}: started.`))
      .catch(fail);
  };

  // Right-click on a sidebar item or a row
  const onSide = (t: SideTarget, e: ReactMouseEvent) => {
    e.preventDefault();
    openMenu({ x: e.clientX, y: e.clientY, from: null }, EMPTY, t);
  };

  const selectionCount = count(sel, list.total);
  const paneRows = list.rows;

  return (
    <div className="files-screen" data-sidebar={sidebar} data-details={details}>
      {sideOpen && <button type="button" className="side-scrim" aria-label="Close sidebar" onClick={() => setSideOpen(false)} />}
      <Sidebar
        view={f.view}
        folder={f.folder}
        library={f.library}
        kind={f.kind}
        locked={f.locked}
        onMenu={onSide}
        onLibrary={async (ids) => {
          if (await confirmBulk("FILTER", list.total)) navigate("/?library=" + ids);
        }}
        onScan={(path) => handlers.scan(path)}
        open={sideOpen}
      />
      <div className="files-main">
        <button type="button" className="btn views-toggle" aria-expanded={sideOpen} aria-controls="views-and-folders"
          onClick={() => setSideOpen((v) => !v)}>
          <Glyph name="side" />{sideOpen ? "Hide views and folders" : "Views and folders"}
        </button>
        {note && (
          <p className={note.error ? "files-note error" : "files-note"} role={note.error ? "alert" : "status"}>
            {note.text}
            {note.fix && <> <button type="button" className="link-btn" onClick={() => { note.fix?.go(); setNote(null); }}>{note.fix.label}</button></>}
            <button type="button" className="link-btn" onClick={() => setNote(null)}>Dismiss</button>
          </p>
        )}
        {removals.map((id) => (
          <JobProgress key={id} id={id} onEnded={() => refresh()} onDismiss={() => setRemovals((cur) => cur.filter((x) => x !== id))} />
        ))}
        {f.view === "left" && (
          <AutoSort key={JSON.stringify([scope, sel.all, sel.all ? sel.except : Object.keys(sel.rows)])}
            f={f} sel={sel} track={track} />
        )}
        {f.view === "needs_you" && !f.folder && (
          <div className="dup2-mode">
            <button type="button" className="btn" disabled={rechecking}
              title="Look up every file here again with today's sources and rules. Answers you gave stay."
              onClick={() => {
                setRechecking(true);
                post<{ reopened: number; recategorized: number }>("/needs-you/recheck")
                  .then((r) => {
                    say(r.reopened
                      ? `Checking ${r.reopened.toLocaleString()} file${r.reopened === 1 ? "" : "s"} again`
                        + (r.recategorized ? ` (${r.recategorized.toLocaleString()} in a different category now)` : "")
                        + ". The ones that match leave this list as they are identified."
                      : "Nothing to check again.");
                    refresh();
                  })
                  .catch((e) => fail(e))
                  .finally(() => setRechecking(false));
              }}>
              {rechecking ? "Checking…" : "Check all again"}
            </button>
          </div>
        )}
        {f.view === "duplicates" && (
          <div className="dup2-mode" role="group" aria-label="How to show duplicates">
            <button type="button" className="btn" aria-pressed={dupMode === "panels"} onClick={() => setDupMode("panels")}>Side by side</button>
            <button type="button" className="btn" aria-pressed={dupMode === "list"} onClick={() => setDupMode("list")}>File list</button>
          </div>
        )}
        {f.view === "suspicious" ? <SuspiciousFiles /> : dupPanels ? <DuplicatePanels key={JSON.stringify([f.folder, f.library])} folder={f.folder} library={f.library} /> : (
        <FilesList
          f={f}
          sel={sel}
          setSel={setSel}
          onMenu={(at, next) => openMenu(at, next)}
          onWatch={(row) => setWatch(row)}
          onOpenFolder={openFolder}
          sidebar={sidebar} onSidebar={() => setSidebar(!sidebar)}
          details={details} onDetails={() => setDetails(!details)}
          roots={rootsList}
          onRename={startRename}
          renaming={renaming ? { key: renaming.key, value: renaming.value, lock: renaming.lock } : null}
          setRenaming={(r) => setRenaming((cur) => (r && cur ? { ...cur, ...r } : null))}
          onCommitRename={commitRename}
          onDelete={confirmDelete}
          onLoaded={(rows, total, complete) => {
            setList({ rows, total });
            if (!complete) return;
            setSel((prev) => {
              if (prev === EMPTY) return prev;
              const present = new Set(rows.map(r => r.key));
              const kept = Object.values(prev.rows).filter(r => present.has(r.key));
              const except = prev.except.filter(k => present.has(k));
              if (!rows.length || (!prev.all && !kept.length && !present.has(prev.cursor ?? ""))) return EMPTY;
              if (kept.length === Object.keys(prev.rows).length && except.length === prev.except.length) return prev;
              return { ...prev, rows: Object.fromEntries(kept.map(r => [r.key, r])), except };
            });
          }}
          onClearFilters={clearFilters}
          onScan={() => { const d = libsQ.data; for (const f of [...(d?.movie ?? []), ...(d?.tv ?? []), ...(d?.anime ?? []), ...(d?.mixed ?? [])]) handlers.scan(f.path); }}
          onSetParam={setParam}
          onOrder={async (column, direction) => {
            if (!await confirmBulk("SORT", list.total)) return;
            const next = new URLSearchParams(sp);
            next.set("order", column);
            next.set("dir", direction);
            setSp(next);
          }}
        />)}
      </div>
      {combine && <CombineFolders paths={combine} onClose={() => setCombine(null)} onDone={(message) => {
        setCombine(null); setSel(EMPTY); refresh(); say(message);
        for (const k of [keys.duplicates, keys.folderFiles, keys.files, keys.history, ["fs"]]) qc.invalidateQueries({ queryKey: k });
      }} />}
      {f.view !== "suspicious" && !dupPanels && <Pane
        f={f}
        onClose={() => setSel(EMPTY)}
        sel={sel}
        total={list.total}
        rows={paneRows}
        onReleases={handlers.releases}
        onActions={(e, next) => openMenu({ x: 0, y: 0, from: e.currentTarget }, next)}
        onWatch={(row) => setWatch(row)}
        target={{ f, sel, rows: selectedRows(sel), total: list.total, libs, encoder }}
      />}

      {menu && (
        <ContextMenu entries={menuEntries} at={menu.at} label={menu.side?.library ? `${menu.side.library.label} actions` : menu.side?.quarantine ? "Quarantine" : "Actions"} onClose={() => setMenu(null)} />
      )}

      {watch && (
        <Player
          id={watch.opId ?? watch.id ?? 0}
          quarantine={watch.kind === "quarantine"}
          name={watch.name}
          hasPrev={neighbour(list.rows, watch, -1) !== null}
          hasNext={neighbour(list.rows, watch, 1) !== null}
          onPrev={() => setWatch(neighbour(list.rows, watch, -1))}
          onNext={() => setWatch(neighbour(list.rows, watch, 1))}
          onPane={() => { setSel({ ...EMPTY, rows: { [watch.key]: watch }, anchor: watch.key, cursor: watch.key }); setWatch(null); }}
          onClose={() => setWatch(null)}
        />
      )}

      {dialog?.kind === "delete" && (
        <ConfirmDialog
          title={quarantine === false ? "Review permanent deletion?" : `Move ${dialog.count === 1 ? "this item" : `${dialog.count || selectionCount} items`} to quarantine?`}
          confirm={quarantine === false ? "Review files" : "Move to quarantine"}
          cancel="Cancel"
          danger
          busy={busy}
          onConfirm={doDelete}
          onCancel={() => setDialog(null)}
        >
          <p>
            {dialog.rows.slice(0, 3).map((r) => r.name).join(", ")}
            {dialog.rows.length > 3 ? ` and ${dialog.rows.length - 3} more` : ""}.
          </p>
          <p>{quarantine === false
            ? "Quarantine is off. You’ll need to confirm permanent deletion before any files are removed."
            : "Restore these files in History for 7 days. Nightly cleanup removes expired files."}</p>
          {!dialog.selection.all && dialog.rows.every(r => r.kind === "file") && (
            <p className="muted">Total size {formatSize(dialog.rows.reduce((s, r) => s + (r.size ?? 0), 0))}.</p>
          )}
        </ConfirmDialog>
      )}

      {dialog?.kind === "ext" && (
        <ConfirmDialog
          title="Change the file extension?"
          confirm="Change the extension"
          cancel="Keep the name"
          danger
          onConfirm={() => { const d = dialog; setDialog(null); sendRename(d.row, d.name, d.lock, true); }}
          onCancel={() => setDialog(null)}
        >
          <p>{dialog.question}</p>
        </ConfirmDialog>
      )}

      {dialog?.kind === "ask" && (
        <AskDialog ask={dialog.ask} onClose={() => setDialog(null)} />
      )}

      {dialog?.kind === "match" && (
        <ChangeMatch id={dialog.id} onClose={() => setDialog(null)} onDone={(text) => { setDialog(null); say(text); refresh(); }} />
      )}

      {dialog?.kind === "releases" && (
        <ReleaseDialog {...dialog} onClose={() => setDialog(null)} />
      )}
      {dialog?.kind === "share" && (
        <ShareDialog folder={dialog.row.kind === "folder"} fileId={dialog.row.kind === "file" ? dialog.row.id : null} path={dialog.row.path} name={dialog.row.name}
          onClose={() => setDialog(null)} onDone={say} />
      )}

      {dialog?.kind === "restore-to" && (
        <div className="dialog-wrap" role="dialog" aria-modal="true" aria-label="Restore to a folder">
          <FolderPicker start={null} label="Restore to…" onPick={quarantineRestoreTo} onCancel={() => setDialog(null)} />
        </div>
      )}
    </div>
  );
}

function neighbour(rows: Row[], row: Row, dir: 1 | -1): Row | null {
  const files = rows.filter((r) => r.kind === row.kind && (r.kind !== "quarantine" || r.opId != null));
  const i = files.findIndex((r) => r.key === row.key);
  if (i < 0) return null;
  return files[i + dir] ?? null;
}
