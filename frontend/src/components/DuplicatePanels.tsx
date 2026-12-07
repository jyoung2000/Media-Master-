import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, ApiError, keys, post, type DupGroup, type DupList, type DupMember } from "../lib/api";
import { formatSize } from "../lib/format";
import DuplicatesBar from "./DuplicatesBar";
import { ConfirmDialog } from "./ConfirmDialog";

/** Duplicates side by side (owner request 2026-12-07): each group is one row across two panels.
 *  Left, the copy kept (the better one, ranked by the duplicate scan or chosen by you); right, the
 *  worse copies, each with a checkbox, so "Select all" in that panel picks every duplicate at once.
 *  Approving only marks copies; nothing is removed until "Remove approved copies", which goes through
 *  the shared preview dialog while preview mode is on. */

const PAGE = 50;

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

function Copy({ m, keep, children, after }: { m: DupMember; keep: boolean; children?: React.ReactNode; after?: React.ReactNode }) {
  return (
    <div className={keep ? "dup2-copy dup2-keep" : "dup2-copy"}>
      {children}
      <div className="dup2-body">
        <span className="dup2-name" title={m.path}>{name(m.path)}</span>
        <span className="dup2-where muted small" title={m.path}>{folder(m.path)}</span>
        <span className="dup2-facts">{facts(m).map((f) => <span key={f} className="dup2-fact">{f}</span>)}</span>
        {keep && m.reasons?.why && <span className="muted small">{m.reasons.why}</span>}
        {after}
      </div>
    </div>
  );
}

export default function DuplicatePanels() {
  const qc = useQueryClient();
  const [page, setPage] = useState(0);
  const [category, setCategory] = useState("");
  const [picked, setPicked] = useState<Set<number>>(new Set()); // media_file_ids chosen for removal
  const [confirm, setConfirm] = useState<{ groups: number; files: number; bytes: number } | null>(null);
  const [note, setNote] = useState<string | null>(null);

  const q = useQuery({
    queryKey: [...keys.duplicates, "panels", page, category],
    queryFn: () => api<DupList>(`/duplicates?members=true&limit=${PAGE}&offset=${page * PAGE}${category ? `&category=${category}` : ""}`),
  });
  const groups = useMemo(() => q.data?.items ?? [], [q.data]);
  const total = q.data?.total ?? 0;
  const pages = Math.max(1, Math.ceil(total / PAGE));

  const keeperOf = (g: DupGroup) => (g.members ?? []).find((m) => m.media_file_id === g.keeper_id) ?? (g.members ?? [])[0];
  const others = (g: DupGroup) => (g.members ?? []).filter((m) => m.media_file_id !== keeperOf(g)?.media_file_id);
  const changeable = (g: DupGroup) => g.status === "open" || g.status === "approved";
  const pickable = useMemo(() => groups.filter(changeable).flatMap((g) => others(g).map((m) => m.media_file_id)), [groups]);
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
    const files = chosen.flatMap((g) => others(g).filter((m) => picked.has(m.media_file_id)));
    return { chosen, files };
  };

  const approve = useMutation({
    mutationFn: async () => {
      const { chosen } = plan();
      // A copy left unticked in a group is kept too: say so to the server before approving.
      for (const g of chosen) {
        const keeper = keeperOf(g);
        const keepIds = others(g).filter((m) => !picked.has(m.media_file_id)).map((m) => m.media_file_id);
        const deleteNow = others(g).filter((m) => m.action === "delete").map((m) => m.media_file_id);
        const same = keepIds.length === 0 && deleteNow.length === others(g).length && keeper?.action === "keep";
        if (!same && keeper) {
          await api(`/duplicates/${g.id}/keeper`, { method: "PUT", body: JSON.stringify({ keeper_id: keeper.media_file_id, keep_ids: keepIds }) });
        }
      }
      const ids = chosen.map((g) => g.id);
      // The bulk approval names the file count it covers (SPEC §8.4): ask, then answer with that phrase.
      let phrase = "";
      try {
        await post("/duplicates/approve", { group_ids: ids });
      } catch (e) {
        if (!(e instanceof ApiError) || typeof e.body.phrase !== "string") throw e;
        phrase = e.body.phrase;
      }
      return post<{ approved: number; files: number; bytes: number }>("/duplicates/approve", { group_ids: ids, confirm: phrase });
    },
    onSuccess: (r) => {
      setConfirm(null);
      setPicked(new Set());
      setNote(`Approved ${r.files} ${r.files === 1 ? "copy" : "copies"} for removal (${formatSize(r.bytes)}). Nothing is removed until you choose Remove approved copies above.`);
      refresh();
    },
    onError: () => setConfirm(null),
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

  const busy = approve.isPending || swap.isPending || keepBoth.isPending;
  const err = (approve.error ?? swap.error ?? keepBoth.error) as Error | null;
  const pickedHere = plan().files;

  return (
    <section className="dup2" aria-label="Duplicates side by side">
      <DuplicatesBar dryRun={!!q.data?.dry_run} />
      <div className="dup2-tools">
        <label className="small">
          Show{" "}
          <select className="mm-select dup2-cat" value={category} onChange={(e) => { setCategory(e.target.value); setPage(0); setPicked(new Set()); }}>
            <option value="">Everything</option>
            <option value="movie">Movies</option>
            <option value="tv">TV</option>
            <option value="anime">Anime</option>
          </select>
        </label>
        <span className="muted small">{total.toLocaleString()} {total === 1 ? "group" : "groups"} · page {page + 1} of {pages}</span>
        <button type="button" className="btn" disabled={page === 0} onClick={() => { setPage(page - 1); setPicked(new Set()); }}>Previous</button>
        <button type="button" className="btn" disabled={page + 1 >= pages} onClick={() => { setPage(page + 1); setPicked(new Set()); }}>Next</button>
        <button type="button" className="btn-primary" disabled={busy || pickedHere.length === 0}
          onClick={() => setConfirm({ groups: plan().chosen.length, files: pickedHere.length, bytes: pickedHere.reduce((a, m) => a + m.size, 0) })}>
          {pickedHere.length ? `Approve ${pickedHere.length} selected for removal` : "Approve selected for removal"}
        </button>
      </div>
      {note && <p className="files-note" role="status">{note} <button type="button" className="link-btn" onClick={() => setNote(null)}>Dismiss</button></p>}
      {err && <p className="error" role="alert">{err.message}</p>}
      {q.isError && <p className="error" role="alert">{(q.error as Error).message}</p>}
      {q.isPending && <p className="muted" role="status">Loading duplicates…</p>}
      {!q.isPending && groups.length === 0 && <p className="muted" role="status">No duplicate groups. Use Find duplicates to compare copies.</p>}
      {groups.length > 0 && (
        <div className="dup2-grid" role="table" aria-label="Kept copy and duplicates">
          <div className="dup2-head dup2-left" role="columnheader">
            <strong>Keep</strong> <span className="muted small">the original or better copy</span>
          </div>
          <div className="dup2-head dup2-right" role="columnheader">
            <label className="dup2-all">
              <input type="checkbox" checked={allPicked} disabled={pickable.length === 0} onChange={toggleAll} aria-label="Select every duplicate on this page" />
              <strong>Duplicates</strong> <span className="muted small">worse copies · {allPicked ? "all selected" : "select all"}</span>
            </label>
          </div>
          {groups.map((g) => {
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
                  {keeper && <Copy m={keeper} keep />}
                  {changeable(g) && (
                    <button type="button" className="link-btn small" disabled={busy} onClick={() => keepBoth.mutate(g)}>Keep every copy</button>
                  )}
                </div>
                <div className="dup2-cell dup2-right" role="cell">
                  {rest.map((m) => (
                    <Copy key={m.media_file_id} m={m} keep={false} after={changeable(g) && (
                      <button type="button" className="link-btn small dup2-swap" disabled={busy} onClick={() => swap.mutate({ g, m })}
                        title="Keep this copy instead of the one on the left">Keep this one instead</button>
                    )}>
                      <input type="checkbox" className="dup2-check" checked={picked.has(m.media_file_id)} disabled={!changeable(g) || busy}
                        onChange={() => toggle(m.media_file_id)} aria-label={`Select ${name(m.path)} for removal`} />
                    </Copy>
                  ))}
                </div>
              </div>
            );
          })}
        </div>
      )}
      {confirm && (
        <ConfirmDialog
          title="Approve these copies for removal?"
          confirm={`Approve ${confirm.files} ${confirm.files === 1 ? "copy" : "copies"}`}
          cancel="Cancel"
          busy={approve.isPending}
          onCancel={() => setConfirm(null)}
          onConfirm={() => approve.mutate()}
        >
          <p>
            {confirm.files} {confirm.files === 1 ? "copy" : "copies"} ({formatSize(confirm.bytes)}) in {confirm.groups} {confirm.groups === 1 ? "group" : "groups"} will
            be marked for removal. No file changes now: choose Remove approved copies afterwards
            {q.data?.dry_run ? "; preview mode is on, so that lists exactly what would happen first" : ", and removed copies go to quarantine so History can restore them"}.
          </p>
        </ConfirmDialog>
      )}
    </section>
  );
}
