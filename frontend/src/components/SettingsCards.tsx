import { BULK_LIMIT } from "./BulkConfirm";
import { useEffect, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  api,
  keys,
  post,
  type About,
  type DatasetStatus,
  type Libraries,
  type MatchRuleRow,
  type Naming,
  type Page,
  type PublicSettings,
} from "../lib/api";
import { useCard, type CardReg } from "../lib/saveRegistry";
import { ConfirmDialog } from "./ConfirmDialog";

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
  const [confirmOther, setConfirmOther] = useState<{ id: number; path: string; key: "organize_in_place" | "deletions_allowed" } | null>(null);
  const libDirty = Object.entries(libForm).some(([id, v]) => {
    const l = libs.data?.libraries.find((x) => x.id === Number(id));
    return l && (l.organize_in_place !== v.organize_in_place || l.deletions_allowed !== v.deletions_allowed);
  });
  const dirty = !!form && !!settings.data && (form.bulk_confirm !== settings.data.bulk_confirm ||
    form.hardlink_fallback !== settings.data.hardlink_fallback || form.anime_layout !== settings.data.anime_layout) || libDirty;
  useCard(reg, "advanced", dirty, async () => {
    // Only this card's own keys: a whole-settings PATCH would undo what another card
    // (Compress) saved a moment ago with the values this card loaded earlier.
    const own = form && {
      bulk_confirm: form.bulk_confirm, hardlink_fallback: form.hardlink_fallback, anime_layout: form.anime_layout,
    };
    const s = await api<PublicSettings>("/settings", { method: "PATCH", body: JSON.stringify(own) });
    qc.setQueryData(keys.settings, s);
    for (const [id, v] of Object.entries(libForm)) {
      const saved = libs.data?.libraries.find((l) => l.id === Number(id));
      if (saved && (saved.organize_in_place !== v.organize_in_place || saved.deletions_allowed !== v.deletions_allowed)) {
        await api<Libraries>(`/libraries/${id}`, { method: "PATCH", body: JSON.stringify(v) });
      }
    }
    setLibForm({});
    qc.invalidateQueries({ queryKey: keys.libraries });
  });
  if (!form) return <section className="mm-card"><p className="mm-muted">Loading…</p></section>;
  const lib = (id: number, l: { organize_in_place: boolean; deletions_allowed: boolean }) => libForm[id] ?? l;
  const label = { movie: "Movies", tv: "TV", anime: "Anime", mixed: "Mixed", other: "Other" } as const;
  return (
    <section className="mm-card" aria-labelledby="h-advanced">
      <div>
        <h2 id="h-advanced">Advanced</h2>
        <p className="mm-muted">Safety switches. The defaults are the safe choice.</p>
      </div>
      <div className="mm-toggle-row">
        <span className="mm-src-text">
          <span className="mm-src-name">Require typed confirmation</span>
          <span className="mm-note">Ask me to type the action before sorting, renaming, deleting or filtering {BULK_LIMIT} or more files. Standard deletion warnings still apply.</span>
        </span>
        <button type="button" className={form.bulk_confirm ? "mm-switch on" : "mm-switch"} aria-pressed={form.bulk_confirm}
          aria-label="Require typed confirmation" onClick={() => setForm({ ...form, bulk_confirm: !form.bulk_confirm })}>
          {form.bulk_confirm ? "On" : "Off"}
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
      {libs.data?.libraries.map((l) => {
        const v = lib(l.id, l);
        if (l.category === "other") return (
          <fieldset key={l.id} className="mm-fieldset">
            <legend>Other folder</legend>
            <p className="mm-path">{l.path}</p>
            <p className="mm-help">Other uses your Movies, TV and Anime sources. Sorting renames and moves matched titles and their companion files into the right library. Nothing sorts into Other.</p>
            <p className="mm-warn" role="note"><strong>qBittorrent seeding warning:</strong> This may be a completed-downloads folder. Moving, renaming or deleting a file that qBittorrent is seeding can break the torrent or remove data it needs. Keep deletions off while seeding.</p>
            {(["organize_in_place", "deletions_allowed"] as const).map((key) => (
              <div className="mm-toggle-row" key={key}>
                <span className="mm-src-text">
                  <span className="mm-src-name">{key === "organize_in_place" ? "Sort out of Other" : "Deletions allowed"}</span>
                  <span className="mm-note">{key === "organize_in_place"
                    ? "Link matched downloads to Movies, TV or Anime. Both folders must be on the same filesystem."
                    : "Allow approved duplicate removal and other deletion actions here. Review each file before deleting it."}</span>
                </span>
                <button type="button" role="switch" className={v[key] ? "pill-switch on" : "pill-switch"}
                  aria-checked={v[key]} aria-label={`${key === "organize_in_place" ? "Sort out of Other" : "Deletions allowed"} for ${l.path}`}
                  onClick={() => v[key] ? setLibForm({ ...libForm, [l.id]: { ...v, [key]: false } })
                    : setConfirmOther({ id: l.id, path: l.path, key })}>
                  <span className="pill-knob" aria-hidden="true" />
                </button>
              </div>
            ))}
          </fieldset>
        );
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
      {confirmOther && (
        <ConfirmDialog title={`Enable ${confirmOther.key === "organize_in_place" ? "organizing" : "deletions"} in Other?`}
          confirm="Enable (save required)" cancel="Keep off" danger
          onCancel={() => setConfirmOther(null)}
          onConfirm={() => {
            const l = libs.data?.libraries.find((x) => x.id === confirmOther.id);
            if (l) setLibForm((current) => ({ ...current, [l.id]: { ...(current[l.id] ?? l), [confirmOther.key]: true } }));
            setConfirmOther(null);
          }}>
          <p className="mm-path">{confirmOther.path}</p>
          <p>qBittorrent may still be seeding files here. {confirmOther.key === "organize_in_place"
            ? "Sorting moves matched files out of Other and changes their download paths."
            : "Deletion can remove completed downloads that active torrents need."} This is off by default.</p>
          <p>Confirm to stage this change, then use Save changes to apply it. Cancel keeps it off.</p>
        </ConfirmDialog>
      )}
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
