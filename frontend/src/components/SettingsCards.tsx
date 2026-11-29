import { useEffect, useMemo, useState } from "react";
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  api,
  keys,
  post,
  type About,
  type AuditRow,
  type DatasetStatus,
  type JournalEntry,
  type Libraries,
  type MatchRuleRow,
  type Naming,
  type Page,
  type PublicSettings,
} from "../lib/api";
import { formatSize } from "../lib/format";
import { useCard, type CardReg } from "../lib/saveRegistry";

/** UI_SPEC §4 "more cards in the same style": Naming, Rules, Advanced, Activity, About. */

type Preview = Record<"movie" | "tv", { sample: string; result: string | null; error: string | null }>;

export function NamingCard({ reg }: { reg?: CardReg }) {
  const qc = useQueryClient();
  const { data } = useQuery({ queryKey: keys.templates, queryFn: () => api<Naming>("/templates") });
  const [edited, setForm] = useState<{ preset: string; movie: string; tv: string; colon: string } | null>(null);
  // Memoized: the live preview below re-runs when `form` changes, so it must keep its identity.
  const form = useMemo(() => edited ?? (data ? { preset: data.preset, movie: data.movie ?? "", tv: data.tv ?? "", colon: data.colon } : null),
    [edited, data]);
  const [preview, setPreview] = useState<Preview | null>(null);
  useEffect(() => {
    if (!form) return;
    const t = window.setTimeout(async () => {
      try {
        setPreview(await post<Preview>("/templates/preview", {
          preset: form.preset, movie: form.movie || null, tv: form.tv || null, colon: form.colon,
        }));
      } catch {
        setPreview(null);
      }
    }, 250);
    return () => window.clearTimeout(t);
  }, [form]);
  const dirty = !!data && !!form && (form.preset !== data.preset || form.movie !== (data.movie ?? "") ||
    form.tv !== (data.tv ?? "") || form.colon !== data.colon);
  useCard(reg, "naming", dirty, async () => {
    const v = await api<Naming>("/templates", {
      method: "PUT",
      body: JSON.stringify({ preset: form!.preset, movie: form!.movie || null, tv: form!.tv || null, colon: form!.colon }),
    });
    qc.setQueryData(keys.templates, v);
    qc.invalidateQueries({ queryKey: keys.browse });
  });
  const preset = data?.presets.find((p) => p.id === form?.preset);
  return (
    <section className="mm-card" aria-labelledby="h-naming">
      <div>
        <h2 id="h-naming">Naming</h2>
        <p className="mm-muted">How sorted files and folders are named. The folders are always Title › file for movies and Series › Season › file for shows.</p>
      </div>
      {!form || !data ? <p className="mm-muted">Loading…</p> : (
        <>
          <div className="mm-key">
            <label htmlFor="preset" className="mm-label">Name style</label>
            <div className="mm-help">Pick your media server. Plex, Jellyfin and Emby styles add the TMDB number to the folder name, which helps them find the right title.</div>
            <select id="preset" className="mm-select" value={form.preset} onChange={(e) => setForm({ ...form, preset: e.target.value })}>
              {data.presets.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
            </select>
          </div>
          <details className="mm-more">
            <summary>Custom names (for experts)</summary>
            <p className="mm-help">Leave empty to use the style above. Words in braces are filled in, for example {"{title}"}, {"{year}"}, {"{season:02d}"}. A part in {"<…>"} is left out when something in it is unknown.</p>
            <div className="mm-key">
              <label htmlFor="tpl-movie" className="mm-label">Movies</label>
              <input id="tpl-movie" type="text" value={form.movie} placeholder={preset?.movie} spellCheck={false}
                onChange={(e) => setForm({ ...form, movie: e.target.value })} />
            </div>
            <div className="mm-key">
              <label htmlFor="tpl-tv" className="mm-label">TV</label>
              <input id="tpl-tv" type="text" value={form.tv} placeholder={preset?.tv} spellCheck={false}
                onChange={(e) => setForm({ ...form, tv: e.target.value })} />
            </div>
            <div className="mm-key">
              <label htmlFor="colon" className="mm-label">Replace a colon with</label>
              <input id="colon" type="text" value={form.colon} maxLength={5} className="mm-short"
                onChange={(e) => setForm({ ...form, colon: e.target.value })} />
            </div>
          </details>
          {preview && (
            <div className="mm-preview" aria-live="polite">
              {(["movie", "tv"] as const).map((k) => (
                <div key={k}>
                  <div className="mm-help">{preview[k].sample}</div>
                  {preview[k].error ? <div className="mm-result">{preview[k].error}</div> : <div className="mm-path">{preview[k].result}</div>}
                </div>
              ))}
            </div>
          )}
        </>
      )}
    </section>
  );
}

export function RulesCard() {
  const qc = useQueryClient();
  const { data } = useQuery({ queryKey: keys.rules, queryFn: () => api<Page<MatchRuleRow>>("/match-rules?limit=100") });
  const [confirm, setConfirm] = useState<number | null>(null);
  const del = useMutation({
    mutationFn: (id: number) => api<void>(`/match-rules/${id}`, { method: "DELETE" }),
    onSuccess: () => { setConfirm(null); qc.invalidateQueries({ queryKey: keys.rules }); },
  });
  const pin = useMutation({
    mutationFn: (r: MatchRuleRow) => api<MatchRuleRow>(`/match-rules/${r.id}`, { method: "PATCH", body: JSON.stringify({ pinned: !r.pinned }) }),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.rules }),
  });
  return (
    <section className="mm-card" aria-labelledby="h-rules">
      <div>
        <h2 id="h-rules">Rules</h2>
        <p className="mm-muted">Your answers to questions are remembered here, so new files with the same name are sorted the same way without asking.</p>
      </div>
      {!data ? <p className="mm-muted">Loading…</p> : data.items.length === 0 ? (
        <p className="mm-muted">No rules yet. They appear when you answer a question under Needs you.</p>
      ) : (
        <ul className="mm-list">
          {data.items.map((r) => (
            <li key={r.id} className="mm-list-row">
              <span className="mm-src-text">
                <span className="mm-src-name">{r.name || r.pattern}</span>
                <span className="mm-note">
                  {r.action === "leave" ? "Leave where it is" : r.identity ? `Always ${r.identity.title}${r.identity.year ? ` (${r.identity.year})` : ""}` : "Match"}
                  {r.pinned ? " · pinned" : ""}
                </span>
              </span>
              <button type="button" className="mm-btn" aria-pressed={r.pinned} onClick={() => pin.mutate(r)}>{r.pinned ? "Unpin" : "Pin"}</button>
              {confirm === r.id ? (
                <>
                  <span className="mm-help">Forget this rule? Sorted files stay where they are.</span>
                  <button type="button" className="mm-btn danger" onClick={() => del.mutate(r.id)}>Forget</button>
                  <button type="button" className="mm-btn" onClick={() => setConfirm(null)}>Keep</button>
                </>
              ) : (
                <button type="button" className="mm-btn" onClick={() => setConfirm(r.id)}>Delete</button>
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

export function AdvancedCard({ reg }: { reg?: CardReg }) {
  const qc = useQueryClient();
  const settings = useQuery({ queryKey: keys.settings, queryFn: () => api<PublicSettings>("/settings") });
  const libs = useQuery({ queryKey: keys.libraries, queryFn: () => api<Libraries>("/libraries") });
  const [edited, setForm] = useState<PublicSettings | null>(null);
  const form = edited ?? settings.data ?? null;
  const [libForm, setLibForm] = useState<Record<number, { organize_in_place: boolean; deletions_allowed: boolean }>>({});
  const libDirty = Object.entries(libForm).some(([id, v]) => {
    const l = libs.data?.libraries.find((x) => x.id === Number(id));
    return l && (l.organize_in_place !== v.organize_in_place || l.deletions_allowed !== v.deletions_allowed);
  });
  const dirty = !!form && !!settings.data && (form.dry_run !== settings.data.dry_run ||
    form.hardlink_fallback !== settings.data.hardlink_fallback || form.anime_layout !== settings.data.anime_layout ||
    form.duplicate_trash !== settings.data.duplicate_trash || form.duplicate_trash_days !== settings.data.duplicate_trash_days) || libDirty;
  useCard(reg, "advanced", dirty, async () => {
    const s = await api<PublicSettings>("/settings", { method: "PATCH", body: JSON.stringify(form) });
    qc.setQueryData(keys.settings, s);
    for (const [id, v] of Object.entries(libForm)) {
      await api<Libraries>(`/libraries/${id}`, { method: "PATCH", body: JSON.stringify(v) });
    }
    setLibForm({});
    qc.invalidateQueries({ queryKey: keys.libraries });
  });
  if (!form) return <section className="mm-card"><p className="mm-muted">Loading…</p></section>;
  const lib = (id: number, l: { organize_in_place: boolean; deletions_allowed: boolean }) => libForm[id] ?? l;
  const label = { movie: "Movies", tv: "TV", anime: "Anime" } as const;
  return (
    <section className="mm-card" aria-labelledby="h-advanced">
      <div>
        <h2 id="h-advanced">Advanced</h2>
        <p className="mm-muted">Safety switches. The defaults are the safe choice.</p>
      </div>
      <div className="mm-toggle-row">
        <span className="mm-src-text">
          <span className="mm-src-name">Preview mode</span>
          <span className="mm-note">While on, mediaMaster shows where each file would go and moves nothing on its own. You can still sort files yourself.</span>
        </span>
        <button type="button" className={form.dry_run ? "mm-switch on" : "mm-switch"} aria-pressed={form.dry_run}
          aria-label="Preview mode" onClick={() => setForm({ ...form, dry_run: !form.dry_run })}>
          {form.dry_run ? "On" : "Off"}
        </button>
      </div>
      <div className="mm-key">
        <label htmlFor="fallback" className="mm-label">When a hard link is not possible</label>
        <div className="mm-help">A hard link adds the file to your library without using more space. It only works when both folders are on the same drive.</div>
        <select id="fallback" className="mm-select" value={form.hardlink_fallback}
          onChange={(e) => setForm({ ...form, hardlink_fallback: e.target.value as PublicSettings["hardlink_fallback"] })}>
          <option value="fail">Stop and tell me</option>
          <option value="copy">Make a copy instead (uses more space)</option>
        </select>
      </div>
      <div className="mm-key">
        <label htmlFor="anime-layout" className="mm-label">Anime layout</label>
        <div className="mm-help">Series › Season folders, like TV: each anime entry is converted to a season and episode through the offline lists below. Or one folder per entry, the way anime databases list them (every season or film is its own folder).</div>
        <select id="anime-layout" className="mm-select" value={form.anime_layout}
          onChange={(e) => setForm({ ...form, anime_layout: e.target.value as PublicSettings["anime_layout"] })}>
          <option value="seasons">Series › Season (like TV)</option>
          <option value="entries">One folder per entry</option>
        </select>
        {form.anime_layout === "entries" && settings.data?.anime_layout !== "entries" && (
          <p className="mm-warn" role="status">
            Plex, Jellyfin and Emby expect Series › Season folders with their default scanners. With one folder per entry,
            your media server needs an anime-aware agent or plugin to show these folders correctly.
          </p>
        )}
      </div>
      <DatasetsBlock />
      <div className="mm-toggle-row">
        <span className="mm-src-text">
          <span className="mm-src-name">Trash for deleted duplicates</span>
          <span className="mm-note">While on, deleted copies move to a .mediamaster-trash folder next to your library folders and are removed after {form.duplicate_trash_days ?? 30} days. Off deletes them at once.</span>
        </span>
        <button type="button" className={form.duplicate_trash ? "mm-switch on" : "mm-switch"} aria-pressed={!!form.duplicate_trash}
          aria-label="Trash for deleted duplicates" onClick={() => setForm({ ...form, duplicate_trash: !form.duplicate_trash })}>
          {form.duplicate_trash ? "On" : "Off"}
        </button>
      </div>
      {form.duplicate_trash && (
        <div className="mm-key">
          <label htmlFor="trash-days" className="mm-label">Keep trashed copies for (days)</label>
          <input id="trash-days" className="mm-select" type="number" min={1} max={365} value={form.duplicate_trash_days ?? 30}
            onChange={(e) => setForm({ ...form, duplicate_trash_days: Math.max(1, Math.min(365, Number(e.target.value) || 30)) })} />
        </div>
      )}
      {libs.data?.libraries.map((l) => {
        const v = lib(l.id, l);
        return (
          <fieldset key={l.id} className="mm-fieldset">
            <legend>{label[l.category]} folder</legend>
            <label className="mm-check">
              <input type="checkbox" checked={v.organize_in_place}
                onChange={(e) => setLibForm({ ...libForm, [l.id]: { ...v, organize_in_place: e.target.checked } })} />
              Organize in place: also tidy files that are already in this folder (checked weekly, or when you ask).
            </label>
            <label className="mm-check">
              <input type="checkbox" checked={v.deletions_allowed}
                onChange={(e) => setLibForm({ ...libForm, [l.id]: { ...v, deletions_allowed: e.target.checked } })} />
              Deletions allowed: second copies here may be deleted after you review and approve them. Off means nothing in this folder is ever deleted.
            </label>
          </fieldset>
        );
      })}
    </section>
  );
}

/** Phase 4 offline anime lists: status in words and a refresh button (SPEC §5.5, §10 Mapping). */
function DatasetsBlock() {
  const qc = useQueryClient();
  const st = useQuery({ queryKey: keys.datasets, queryFn: () => api<DatasetStatus>("/mapping/status") });
  const refresh = useMutation({
    mutationFn: () => post<DatasetStatus & { outcome: unknown }>("/mapping/refresh"),
    onSuccess: (r) => qc.setQueryData(keys.datasets, r),
  });
  return (
    <div className="mm-key">
      <span className="mm-label" id="datasets-label">Offline anime lists</span>
      <div className="mm-help">Two free lists that name every anime and map it to TV seasons. They download by themselves once a week and work offline.</div>
      <p className={st.data?.ready ? "mm-result ok" : "mm-result"} aria-live="polite" aria-labelledby="datasets-label">
        {st.isPending ? "Checking…" : st.isError ? (st.error as Error).message : st.data?.message}
      </p>
      <div className="mm-key-row">
        <button type="button" className="mm-btn" disabled={refresh.isPending} onClick={() => refresh.mutate()}>
          {refresh.isPending ? "Downloading…" : "Download the lists now"}
        </button>
      </div>
      {refresh.error && <p className="mm-result" role="alert">{(refresh.error as Error).message}</p>}
    </div>
  );
}

export function ActivityCard() {
  const qc = useQueryClient();
  const journal = useInfiniteQuery({
    queryKey: keys.journal,
    initialPageParam: 0,
    queryFn: ({ pageParam }) => api<Page<JournalEntry>>(`/journal?limit=25&offset=${pageParam}`),
    getNextPageParam: (p) => (p.offset + p.limit < p.total ? p.offset + p.limit : undefined),
  });
  const undo = useMutation({
    mutationFn: (id: number) => post<unknown>(`/journal/${id}/undo`),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.journal });
      qc.invalidateQueries({ queryKey: keys.summary });
      qc.invalidateQueries({ queryKey: keys.browse });
    },
  });
  const items = journal.data?.pages.flatMap((p) => p.items) ?? [];
  const verb: Record<string, string> = { move: "Moved", copy: "Copied", hardlink: "Linked", symlink: "Shortcut made", nfo: "Wrote" };
  return (
    <section className="mm-card" aria-labelledby="h-activity">
      <div>
        <h2 id="h-activity">Activity</h2>
        <p className="mm-muted">Everything mediaMaster moved, newest first. Undo puts a file back while it is unchanged.</p>
      </div>
      {undo.error && <p className="mm-result" role="alert">{(undo.error as Error).message}</p>}
      {items.length === 0 ? <p className="mm-muted">Nothing has been sorted yet.</p> : (
        <ul className="mm-list">
          {items.map((j) => (
            <li key={j.id} className="mm-list-row">
              <span className="mm-src-text">
                <span className="mm-src-name">{verb[j.op] ?? j.op} {j.dst.split("/").pop()}</span>
                <span className="mm-note">
                  {j.op === "nfo" ? "NFO file beside the sorted file; Undo of that file removes it" : `from ${j.src}`} · {j.at ? new Date(j.at).toLocaleString() : ""}
                  {j.status === "undone" ? (j.op === "nfo" ? " · removed" : " · put back") : j.status === "failed" ? ` · failed: ${j.error ?? ""}` : j.status === "kept" ? ` · kept: ${j.error ?? ""}` : ""}
                </span>
              </span>
              {j.status === "done" && j.file_id && j.op !== "nfo" && (
                <button type="button" className="mm-btn" disabled={undo.isPending} onClick={() => undo.mutate(j.id)}>Undo</button>
              )}
            </li>
          ))}
        </ul>
      )}
      {journal.hasNextPage && (
        <button type="button" className="mm-btn" onClick={() => journal.fetchNextPage()}>Show older</button>
      )}
      <DeletedList />
    </section>
  );
}

function DeletedList() {
  const audit = useInfiniteQuery({
    queryKey: [...keys.duplicates, "audit"],
    initialPageParam: 0,
    queryFn: ({ pageParam }) => api<Page<AuditRow>>(`/duplicates/audit?limit=25&offset=${pageParam}`),
    getNextPageParam: (p) => (p.offset + p.limit < p.total ? p.offset + p.limit : undefined),
  });
  const items = audit.data?.pages.flatMap((p) => p.items) ?? [];
  if (items.length === 0) return null;
  return (
    <div>
      <h3 className="mm-label">Deleted duplicates</h3>
      <ul className="mm-list">
        {items.map((a) => (
          <li key={a.id} className="mm-list-row">
            <span className="mm-src-text">
              <span className="mm-src-name">{a.mode === "trashed" ? "Moved to trash" : "Deleted"} {a.path.split("/").pop()}</span>
              <span className="mm-note">
                {a.path} · {formatSize(a.size)}{a.kind === "link" ? " · a link (its target stays)" : ""}
                {a.kind === "sidecar" ? " · file next to the copy" : ""} · kept {a.keeper_path.split("/").pop()} · {new Date(a.at).toLocaleString()}
              </span>
            </span>
          </li>
        ))}
      </ul>
      {audit.hasNextPage && <button type="button" className="mm-btn" onClick={() => audit.fetchNextPage()}>Show older</button>}
    </div>
  );
}

export function AboutCard() {
  const { data } = useQuery({ queryKey: keys.about, queryFn: () => api<About>("/about") });
  return (
    <section className="mm-card" aria-labelledby="h-about">
      <div>
        <h2 id="h-about">About</h2>
        <p className="mm-muted">{data ? `mediaMaster ${data.version}` : "mediaMaster"}. Runs on your own server and talks only to the sources you switch on.</p>
      </div>
      {data && (
        <>
          <ul className="mm-list">
            {data.credits.map((c) => (
              <li key={c.id} className="mm-credit">
                <span className="mm-src-name">{c.name}</span>
                <span className="mm-note">{c.text} <a href={c.url} target="_blank" rel="noreferrer noopener">{c.url}</a></span>
              </li>
            ))}
          </ul>
          {(!data.ffmpeg || !data.ffprobe) && (
            <p className="mm-warn">ffmpeg or ffprobe is missing, so previews and file details are not available.</p>
          )}
        </>
      )}
    </section>
  );
}
