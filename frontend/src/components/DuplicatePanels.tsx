import { useMemo, useState, useRef, useEffect, useLayoutEffect } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, keys, post, type DupGroup, type DupList, type DupMember, type Libraries, type PublicSettings } from "../lib/api";
import { formatDuration, formatSize } from "../lib/format";
import DuplicatesBar from "./DuplicatesBar";
import { ConfirmDialog } from "./ConfirmDialog";

/** Duplicates side by side: each group is one row across two panels.
 *  Left, the copy kept (the better one, ranked by the duplicate scan or chosen by you); right, the
 *  worse copies, each with a checkbox, so "Select all" in that panel picks every duplicate at once.
 *  Approving only marks copies. Removing them requires applying a fresh preview. */

// Mount only nearby blocks. The selection lives above these blocks, never in the DOM.
function Rows({ groups, render }: { groups: DupGroup[]; render: (g: DupGroup) => React.ReactNode }) {
  const ref = useRef<HTMLDivElement>(null);
  const [visible, setVisible] = useState(false);
  const [focused, setFocused] = useState(false);
  const height = useRef(0);
  useEffect(() => {
    const node = ref.current!;
    const observer = new IntersectionObserver(([entry]) => {
      if (!entry.isIntersecting && node.firstChild) height.current = node.offsetHeight;
      setVisible(entry.isIntersecting);
    }, { rootMargin: "1200px 0px" });
    observer.observe(node);
    return () => observer.disconnect();
  }, []);
  const mounted = visible || focused;
  return <div role="rowgroup" className="dup2-block" ref={ref}
    onFocus={() => setFocused(true)} onBlur={(e) => { if (!e.currentTarget.contains(e.relatedTarget)) setFocused(false); }}
    style={{ height: mounted ? undefined : height.current || groups.reduce((n, g) => n + 60 + 156 * Math.max(1, g.files - 1), 0) }}>
    {mounted && groups.map(render)}
  </div>;
}


function name(path: string): string {
  return path.split("/").pop() || path;
}

function folder(path: string): string {
  const parts = path.split("/");
  return parts.slice(Math.max(0, parts.length - 3), -1).join("/");
}

function facts(m: DupMember): string[] {
  const s = m.specs;
  const out: (string | null | false)[] = [
    s.resolution,
    s.hdr,
    s.video_codec,
    s.lossless_audio ? "lossless audio" : s.audio_codec && `${s.audio_codec}${s.channels ? ` ${s.channels} ch` : ""}`,
    s.bitrate ? `${(s.bitrate / 1e6).toFixed(1)} Mb/s` : null,
    formatSize(m.size),
  ];
  return out.filter((x): x is string => !!x);
}

/** The copy's poster frame (cached by the server after the first look). Click: its four stills
 *  (start, 25%, 50%, 75%), to compare copies by eye. Music has no picture, so it says so. */
function Preview({ m, open, onToggle }: { m: DupMember; open: boolean; onToggle: () => void }) {
  const [failed, setFailed] = useState(false);
  const id = m.media_file_id;
  const video = (m.specs.kind ?? "video") === "video";
  if (!video || failed) {
    return <span className="dup2-thumb dup2-thumb-none" aria-hidden="true">{m.specs.kind === "audio" ? "Audio" : "No preview"}</span>;
  }
  return (
    <button type="button" className="dup2-thumb" aria-expanded={open} onClick={onToggle}
      title={open ? "Hide the stills" : "Show four stills from this copy"} aria-label={`${open ? "Hide" : "Show"} stills of ${name(m.path)}`}>
      <img src={`/api/v1/files/${id}/thumb`} alt="" loading="lazy" decoding="async" width={160} height={90} onError={() => setFailed(true)} />
      {m.specs.duration ? <span className="dup2-clock">{formatDuration(m.specs.duration)}</span> : null}
    </button>
  );
}

function Stills({ id }: { id: number }) {
  return (
    <div className="dup2-stills">
      {[0, 1, 2, 3].map((n) => (
        <img key={n} src={`/api/v1/files/${id}/frames/${n}`} alt={`Still ${n + 1} of 4`} loading="lazy" decoding="async"
          onError={(e) => ((e.target as HTMLImageElement).style.visibility = "hidden")} />
      ))}
    </div>
  );
}

function Copy({ m, keep, children, after, library }: { m: DupMember; library?: string; keep: boolean; children?: React.ReactNode; after?: React.ReactNode }) {
  const [open, setOpen] = useState(false);
  return (
    <div className={keep ? "dup2-copy dup2-keep" : "dup2-copy"}>
      {children}
      <Preview m={m} open={open} onToggle={() => setOpen((v) => !v)} />
      <div className="dup2-body">
        <span className="dup2-name" title={m.path}>{name(m.path)}</span>
        <span className="dup2-where muted small" title={m.path}>{library && <strong>{library} · </strong>}{folder(m.path)}</span>
        <span className="dup2-facts">{facts(m).map((f) => <span key={f} className="dup2-fact">{f}</span>)}</span>
        {keep && m.reasons?.why && <span className="muted small">{m.reasons.why}</span>}
        {after}
      </div>
      {open && <Stills id={m.media_file_id} />}
    </div>
  );
}

export default function DuplicatePanels(props: { folder?: string | null; library?: string | null } = {}) {
  const settings = useQuery({ queryKey: keys.settings, queryFn: () => api<PublicSettings>("/settings") });
  const permanent = settings.data?.duplicate_permanent === true;
  const [cross, setCross] = useState(false);
  const libraries = useQuery({ queryKey: keys.libraries, queryFn: () => api<Libraries>("/libraries") });
  const libraryOf = (m: DupMember) => {
    const root = libraries.data?.libraries.find((r) => m.path.startsWith(`${r.path}/`));
    return root && ({ tv: "TV", anime: "Anime", movie: "Movies", mixed: "Mixed", other: "Other" })[root.category];
  };
  const scope = props.folder ? `&folder=${encodeURIComponent(props.folder)}`
    : props.library ? `&library=${encodeURIComponent(props.library)}` : "";
  const qc = useQueryClient();
  const [category, setCategory] = useState("");
  const [picked, setPicked] = useState<Set<number>>(new Set()); // media_file_ids chosen for removal
  const [confirm, setConfirm] = useState<{ groups: number; files: number; bytes: number; snapshot: DupGroup[]; entries: { id: number; stamp?: string; copies: number[] }[] } | null>(null);
  const [note, setNote] = useState<string | null>(null);

  const q = useQuery({
    queryKey: [...keys.duplicates, "continuous", category, scope, cross],
    queryFn: async ({ signal }) => {
      const data = await api<DupList>(`/duplicates?members=true&continuous=true${scope}&cross_library=${cross}${category ? `&category=${category}` : ""}`, { signal });
      if (data.total !== data.items.length || data.items.some(g => !g.stamp)) throw Error("Incomplete duplicate list. Refresh to try again.");
      return data;
    },
    gcTime: 30000,
  });
  const groups = useMemo(() => q.data?.items ?? [], [q.data]);
  const total = q.data?.total ?? 0;
  const blocks = useMemo(() => Array.from({ length: Math.ceil(groups.length / 10) },
    (_, i) => groups.slice(i * 10, i * 10 + 10)), [groups]);
  useLayoutEffect(() => { setPicked(new Set()); setConfirm(null); }, [groups]);
  const grid = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const header = document.querySelector(".shell .app-header");
    const node = grid.current;
    if (!header || !node) return;
    const size = () => node.style.setProperty("--dup-offset", `${header.getBoundingClientRect().height}px`);
    const observer = new ResizeObserver(size);
    observer.observe(header);
    size();
    return () => observer.disconnect();
  }, [groups.length > 0]);

  const keeperOf = (g: DupGroup) => (g.members ?? []).find((m) => m.media_file_id === g.keeper_id) ?? (g.members ?? [])[0];
  const others = (g: DupGroup) => (g.members ?? []).filter((m) => m.media_file_id !== keeperOf(g)?.media_file_id);
  const changeable = (g: DupGroup) => g.status === "open" || g.status === "approved";
  const pickable = useMemo(() => groups.flatMap((g) => others(g).filter(m => m.selectable).map((m) => m.media_file_id)), [groups]);
  const allPicked = pickable.length > 0 && pickable.every((id) => picked.has(id));

  const refresh = () => {
    for (const k of [keys.duplicates, keys.summary, keys.browse]) qc.invalidateQueries({ queryKey: k });
  };
  const toggle = (id: number) => setPicked((cur) => {
    const next = new Set(cur);
    if (next.has(id)) next.delete(id); else next.add(id);
    return next;
  });
  const toggleAll = () => setPicked(allPicked ? new Set() : new Set(pickable));

  const plan = () => {
    const chosen = groups.filter((g) => changeable(g) && others(g).some((m) => picked.has(m.media_file_id)));
    const files = chosen.flatMap((g) => others(g).filter((m) => m.selectable && picked.has(m.media_file_id)));
    return { chosen, files };
  };

  const approve = useMutation({
    mutationFn: async () => {
      if (!confirm || !confirm.entries.length || confirm.snapshot !== groups) throw Error("Review the changed selection again.");
      return post<{ approved: number; files: number; bytes: number }>("/duplicates/approve-selection", {
        groups: confirm.entries, confirm: `delete ${confirm.files} files`,
      });
    },
    onSuccess: (r) => {
      setConfirm(null);
      setPicked(new Set());
      setNote(`Approved ${r.files} ${r.files === 1 ? "copy" : "copies"} for removal (${formatSize(r.bytes)}). Nothing is removed until you review and apply the approved copies above.`);
      refresh();
    },
    onError: () => { setConfirm(null); refresh(); },
  });

  const swap = useMutation({
    mutationFn: ({ g, m }: { g: DupGroup; m: DupMember }) =>
      api(`/duplicates/${g.id}/keeper`, { method: "PUT", body: JSON.stringify({ keeper_id: m.media_file_id, keep_ids: [] }) }),
    onSuccess: () => { setNote("Swapped: that copy is kept now."); refresh(); },
  });
  const keepBoth = useMutation({
    mutationFn: (g: DupGroup) => post(`/duplicates/${g.id}/dismiss`),
    onSuccess: () => { setNote("Kept every copy; that group won't be listed again."); refresh(); },
  });

  const busy = q.isFetching || q.isError || approve.isPending || swap.isPending || keepBoth.isPending;
  const err = (approve.error ?? swap.error ?? keepBoth.error) as Error | null;
  const pickedHere = useMemo(() => plan().files, [groups, picked]);
  function review() {
    const entries = plan().chosen.map(g => ({ id: g.id, stamp: g.stamp,
      copies: others(g).filter(m => m.selectable && picked.has(m.media_file_id)).map(m => m.media_file_id) }));
    setConfirm({ groups: entries.length, files: pickedHere.length, snapshot: groups, entries,
      bytes: pickedHere.reduce((a, m) => a + m.size, 0) });
  }

  return (
    <section className="dup2" aria-label="Duplicates side by side">
      <DuplicatesBar key={JSON.stringify([category, cross])} permanent={settings.isSuccess ? permanent : undefined} filtered={!!scope || cross || !!category}
        openIds={busy || q.isFetching ? [] : groups.filter((g) => g.status === "open").map((g) => g.id)} />
      <p className="small muted" data-testid="duplicate-count-help">The sidebar counts files, including keepers and sort conflicts. Side by side counts groups, including changed groups. Neither is a removal count.</p>
      <div className="dup2-tools">
        <label className="small">
          Media type{" "}
          <select className="mm-select dup2-cat" value={category} onChange={(e) => { setCategory(e.target.value); setConfirm(null); setPicked(new Set()); }}>
            <option value="">Everything</option>
            <option value="movie">Movies</option>
            <option value="tv">TV</option>
            <option value="anime">Anime</option>
          </select>
        </label>
        <label className="small">
          <input type="checkbox" checked={cross} onChange={(e) => {
            setCross(e.target.checked); setPicked(new Set()); setConfirm(null);
          }} /> Across libraries only
        </label>
        <span className="muted small">{total.toLocaleString()} {total === 1 ? "group" : "groups"} · {pickable.length.toLocaleString()} selectable copies</span>
        <button type="button" className="btn-primary" disabled={busy || !settings.isSuccess || pickedHere.length === 0} onClick={review}>
          {pickedHere.length ? `Approve ${pickedHere.length} selected for removal` : "Approve selected for removal"}
        </button>
      </div>
      {note && <p className="files-note" role="status">{note} <button type="button" className="link-btn" onClick={() => setNote(null)}>Dismiss</button></p>}
      {err && <p className="error" role="alert">{err.message}</p>}
      {q.isError && <p className="error" role="alert">{(q.error as Error).message}</p>}
      {q.isPending && <p className="muted" role="status">Loading all matching groups…</p>}
      {q.isSuccess && groups.length === 0 && <p className="muted" role="status">No groups match this view. Find duplicates checks all libraries.</p>}
      {groups.length > 0 && (
        <div ref={grid} className="dup2-grid" role="table" aria-label="Kept copy and duplicates">
          <div className="dup2-head dup2-left" role="columnheader">
            <strong>Keep</strong> <span className="muted small">current preference</span>
          </div>
          <div className="dup2-head dup2-right" role="columnheader">
            <label className="dup2-all">
              <input type="checkbox" checked={allPicked} disabled={busy || pickable.length === 0}
                ref={el => { if (el) el.indeterminate = pickedHere.length > 0 && !allPicked; }}
                onChange={toggleAll} aria-label="Select all eligible duplicates matching the filters" />
              <strong>Duplicates</strong> <span className="muted small">{pickedHere.length.toLocaleString()} of {pickable.length.toLocaleString()} selected · {allPicked ? "clear all" : "select all"}</span>
            </label>
          </div>
          {blocks.map(block => <Rows key={block[0].id} groups={block} render={(g) => {
            const keeper = keeperOf(g);
            const rest = others(g);
            return (
              <div key={g.id} className="dup2-row" role="row">
                <div className="dup2-cell dup2-left" role="cell">
                  <div className="dup2-label">
                    <span>{g.label}</span>
                    {g.status === "approved" && <span className="dup2-tag dup2-tag-ok">Approved</span>}
                    {g.status === "stale" && <span className="dup2-tag">Changed since the scan</span>}
                    {g.kind === "exact" && <span className="dup2-tag">Identical files</span>}
                  </div>
                  {keeper && <Copy m={keeper} library={libraryOf(keeper)} keep />}
                  {changeable(g) && (
                    <button type="button" className="link-btn small" disabled={busy} onClick={() => keepBoth.mutate(g)}>Keep every copy</button>
                  )}
                </div>
                <div className="dup2-cell dup2-right" role="cell">
                  {rest.map((m) => (
                    <Copy key={m.media_file_id} library={libraryOf(m)} m={m} keep={false} after={changeable(g) && (
                      <button type="button" className="link-btn small dup2-swap" disabled={busy} onClick={() => swap.mutate({ g, m })}
                        title="Keep this copy instead of the one on the left">Keep this one instead</button>
                    )}>
                      <input type="checkbox" className="dup2-check" checked={!!m.selectable && picked.has(m.media_file_id)} disabled={!m.selectable || busy}
                        onChange={() => toggle(m.media_file_id)} aria-label={`Select ${name(m.path)} for removal`} />
                    </Copy>
                  ))}
                </div>
              </div>
            );
          }} />)}
        </div>
      )}
      {confirm && confirm.snapshot === groups && (
        <ConfirmDialog
          title="Approve these copies for removal?"
          confirm={`Approve ${confirm.files} ${confirm.files === 1 ? "copy" : "copies"} for ${permanent ? "permanent deletion" : "quarantine"}`}
          cancel="Cancel"
          busy={approve.isPending}
          onCancel={() => setConfirm(null)}
          onConfirm={() => approve.mutate()}
        >
          <p>
            {confirm.files} {confirm.files === 1 ? "copy" : "copies"} ({formatSize(confirm.bytes)}) in {confirm.groups} {confirm.groups === 1 ? "group" : "groups"} will
            be marked for removal. This is a manual selection, not a quality check. It may include different editions and copies in other libraries. No files change now. Review the approved copies before applying. {permanent
              ? "Applying permanently deletes them without quarantine. History cannot restore them."
              : "Applying moves removed copies to quarantine for recovery in History."}
          </p>
        </ConfirmDialog>
      )}
    </section>
  );
}
