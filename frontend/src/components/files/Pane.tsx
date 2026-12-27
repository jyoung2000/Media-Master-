import { useState } from "react";
import { Overview } from "../Overview";
import { useQueries, useQuery } from "@tanstack/react-query";
import { api, keys, type DetectedTrack, type FileDetail, type Libraries, type SizeRow, type SizesView, type UiStatus } from "../../lib/api";
import { formatDuration, formatSize, langNames, relativeTime } from "../../lib/format";
import { StatusChip } from "../Status";
import { midTrim } from "../../lib/format";
import { mediaIdOf, type FilesQuery, type Row } from "./model";
import { count, type Sel } from "./selection";
import { bodiesOf, type Target } from "./menu";
import DuplicateCompare from "../DuplicateCompare";
import { PaneCompress } from "../compress/PaneCompress";
import { MissingItems, type OpenReleases } from "./ReleaseDialog";
import "../../styles_pane.css";

/** The match fields the server adds for UI_SPEC v4 §2.7 (`_match_extras` in organize_routes.py). */
type MatchExtra = {
  air_date?: string | null;
  absolute_episode?: number | null;
  absolute_converted?: boolean;
  conversion_note?: string | null;
  series_episode_count?: number;
};
type FileMatch = NonNullable<FileDetail["match"]> & MatchExtra;

/** GET /folders/series: the series a series or season folder belongs to, and how many of its episodes are here. */
export interface FolderSeries {
  series: { title: string; year: number | null; season: number | null; here: number; episodes: number } | null;
}

export interface SelectionSummary {
  files: number;
  bytes: number;
  by_status: Record<string, number>;
  locked: number;
  folders: number;
}

/** The pane (UI_SPEC v4 §2.5). One file: the facts, Matched to, where it is and where it will go, and the
 * compressed file's checked facts. Several items: their count, size and states, and the one Actions
 * button. A folder: its counts and sizes. No other action buttons here: the menu is the one place to act. */
export function Pane(props: {
  f?: FilesQuery;
  sel: Sel;
  total: number;
  rows: Row[];
  onActions: (e: React.MouseEvent<HTMLButtonElement>, sel: Sel) => void;
  onWatch: (row: Row) => void;
  onReleases: OpenReleases;
  target: Target;
  /** Phone width: the sheet's close control (clears the selection). Optional; Escape clears it too. */
  onClose?: () => void;
}) {
  const { sel, total, onActions, onWatch, target } = props;
  const n = count(sel, total);
  const picked = target.rows;
  const single = !sel.all && picked.length === 1 ? picked[0] : null;
  const fileId = single && single.kind === "file" ? mediaIdOf(single.key) : null;

  // UI_SPEC v4 §2 intro: at phone width the pane is a sheet from the bottom while something is selected
  const cls = n > 0 ? "pane pane-sheet" : "pane";
  const close = props.onClose;

  if (n === 0) {
    return (
      <aside className="pane" aria-label="Details">
        <Overview />
      </aside>
    );
  }
  if (single && fileId != null) {
    return (
      <PaneFrame cls={cls} onClose={close}>
        <FilePane key={fileId + ":" + single.changed} id={fileId} row={single} onWatch={onWatch} onActions={onActions} onReleases={props.onReleases} />
      </PaneFrame>
    );
  }
  if (single && single.kind === "folder") {
    return <PaneFrame cls={cls} onClose={close}>
      <FolderPane row={single} onActions={onActions} />
      <MissingItems row={single} open={props.onReleases} />
    </PaneFrame>;
  }
  if (single?.kind === "image") {
    return (
      <PaneFrame cls={cls} onClose={close}>
        <h2 className="pane-title">{single.name}</h2>
        <dl className="facts">
          <dt>Where it is now</dt><dd title={single.path}>{midTrim(single.path, 70)}</dd>
          <dt>Size</dt><dd>{single.size != null ? formatSize(single.size) : "—"}</dd>
          {single.compress?.resolution && <><dt>Dimensions</dt><dd>{single.compress.resolution}</dd></>}
          {single.locked && <><dt>Locked</dt><dd>{single.lockedBy ?? "Yes"}</dd></>}
        </dl>
        <PaneCompress row={single} />
        <div className="pane-actions"><button type="button" className="btn btn-primary" onClick={(e) => onActions(e, sel)}>Actions</button></div>
      </PaneFrame>
    );
  }
  if (single && single.kind === "quarantine") {
    return (
      <PaneFrame cls={cls} onClose={close}>
        <h2 className="pane-title">{single.name}</h2>
        <dl className="facts">
          <dt>Where it was</dt><dd title={single.path}>{midTrim(single.path, 70)}</dd>
          <dt>Size</dt><dd>{single.size != null ? formatSize(single.size) : "—"}</dd>
          <dt>Why</dt><dd>{single.sub}</dd>
          {single.kept && (<><dt>Kept</dt><dd>{single.kept}</dd></>)}
        </dl>
        <div className="pane-actions"><button type="button" className="btn btn-primary" onClick={(e) => onActions(e, sel)}>Actions</button></div>
      </PaneFrame>
    );
  }
  return (
    <PaneFrame cls={cls} onClose={close}>
      <SelectionPane sel={sel} n={n} rows={picked} target={target} onActions={onActions} />
      {single?.kind === "group" && single.groupKey?.startsWith("i") &&
        <MissingItems row={single} open={props.onReleases} />}
    </PaneFrame>
  );
}

/** The pane's frame: an aside, and in the sheet (phone width) a Close control at its top. */
function PaneFrame({ cls, onClose, children }: { cls: string; onClose?: () => void; children: React.ReactNode }) {
  return (
    <aside className={cls} aria-label="Details">
      {cls.includes("pane-sheet") && onClose && (
        <div className="pane-sheet-top">
          <button type="button" className="btn pane-close" onClick={onClose}>Close details</button>
        </div>
      )}
      {children}
    </aside>
  );
}

function SelectionPane({ sel, n, rows, target, onActions }: { sel: Sel; n: number; rows: Row[]; target: Target; onActions: (e: React.MouseEvent<HTMLButtonElement>, sel: Sel) => void }) {
  const quarantine = target.f.view === "quarantine";
  const bodies = quarantine ? [] : bodiesOf(target) ?? [];
  const summaries = useQueries({ queries: bodies.map((body) => ({
    queryKey: [...keys.selection, body],
    queryFn: ({ signal }: { signal: AbortSignal }) => api<SelectionSummary>("/selection/summary", {
      method: "POST", body: JSON.stringify({ selection: body }), signal,
    }),
  })) });
  const failed = summaries.find(s => s.isError);
  const pending = summaries.some(s => s.isPending);
  const byStatus: Record<string, number> = {};
  let bytes = 0, locked = 0, files = 0;
  for (const { data } of summaries) {
    if (!data) continue;
    bytes += data.bytes;
    files += data.files;
    locked += data.locked;
    for (const [key, value] of Object.entries(data.by_status)) byStatus[key] = (byStatus[key] ?? 0) + value;
  }
  if (quarantine) bytes = rows.reduce((sum, r) => sum + (r.size ?? 0), 0);
  return (
    <>
      <h2 className="pane-title">{n.toLocaleString()} {n === 1 ? "item" : "items"} selected</h2>
      {pending && <p role="status">Counting files…</p>}
      {!pending && !failed && <dl className="facts">
        {!quarantine && <><dt>Files</dt><dd>{files.toLocaleString()}</dd></>}
        <dt>Total size</dt><dd>{formatSize(bytes)}</dd>
        {Object.entries(byStatus).map(([k, v]) => (
          <div key={k} className="fact-row"><dt><StatusChip status={k as UiStatus} /></dt><dd>{v.toLocaleString()}</dd></div>
        ))}
        {!quarantine && <><dt>Locked</dt><dd>{locked.toLocaleString()}</dd></>}
      </dl>}
      <div className="pane-actions">
        <button type="button" className="btn btn-primary" onClick={(e) => onActions(e, sel)}>Actions</button>
      </div>
      {failed && <p className="error" role="alert">{(failed.error as Error).message}</p>}
    </>
  );
}

function FolderPane({ row, onActions }: { row: Row; onActions: (e: React.MouseEvent<HTMLButtonElement>, sel: Sel) => void }) {
  const sizes = useQuery({ queryKey: keys.sizes, queryFn: () => api<SizesView>("/sizes") });
  const libs = useQuery({ queryKey: keys.libraries, queryFn: () => api<Libraries>("/libraries") });
  const series = useQuery({ queryKey: ["folder-series", row.path], queryFn: () => api<FolderSeries>(`/folders/series?path=${encodeURIComponent(row.path)}`) });
  const key = findFolderKey(libs.data, row.path);
  const r: SizeRow | undefined = sizes.data?.rows.find((x) => x.scope === "folder" && x.key === key);
  const sr = series.data?.series ?? null;
  return (
    <>
      <h2 className="pane-title" title={row.path}>{row.name}</h2>
      <p className="folder-location muted" title={row.path}>{midTrim(row.path, 72)}</p>
      {series.isError && <p role="alert">{series.error.message}</p>}
      {sr && (
        <section className="matched" aria-label="Matched to">
          <h3>Matched to</h3>
          <p>{sr.title}{sr.year ? ` (${sr.year})` : ""}</p>
          {sr.season != null && <p>Season {sr.season}</p>}
          <p>{sr.here} of {sr.episodes} episodes here</p>
        </section>
      )}
      <dl className="facts">
        <dt>Files</dt><dd>{(r?.files ?? row.folderCount ?? 0).toLocaleString()}</dd>
        {(r || row.size != null) && <><dt>Size</dt><dd>{formatSize(r?.bytes ?? row.size ?? 0)}</dd></>}
        {r && r.other_files > 0 && (<><dt>Other files</dt><dd>{r.other_files.toLocaleString()} · {formatSize(r.other_bytes)}</dd></>)}
        {r && <><dt>Checked</dt><dd>{r.checked_at ? relativeTime(r.checked_at) : "Not checked yet"}</dd></>}
        {row.folderSorted != null && <><dt>Sorted</dt><dd>{row.folderSorted.toLocaleString()}</dd></>}
        {row.locked && <><dt>Locked</dt><dd>{row.lockedBy ?? "Yes"}</dd></>}
      </dl>
      <div className="pane-actions">
        <button type="button" className="btn btn-primary" onClick={(e) => onActions(e, { all: false, rows: { [row.key]: row }, except: [], anchor: row.key, cursor: row.key })}>Actions</button>
      </div>
    </>
  );
}

export function findFolderKey(libs: Libraries | undefined, path: string): string | undefined {
  if (!libs) return undefined;
  for (const cat of ["movie", "tv", "anime", "mixed", "other", "new"] as const) {
    const hit = (libs[cat] ?? []).find((f) => f.path === path);
    if (hit) return hit.key;
  }
  return undefined;
}

/** UI_SPEC v4 §2.7: "Season N" (or "Specials"), "Episode N" (or the range for a multi-episode file).
 * The server's code (S01E01, S01E01-E02) is read; anything else is shown as the server sent it. */
export function episodeWords(code: string): string {
  const m = /^S(\d+)E(\d+)(?:\s*-\s*E?(\d+))?$/i.exec(code.trim());
  if (!m) return code;
  const season = Number(m[1]) === 0 ? "Specials" : `Season ${Number(m[1])}`;
  const ep = m[3] ? `Episodes ${Number(m[2])}–${Number(m[3])}` : `Episode ${Number(m[2])}`;
  return `${season} · ${ep}`;
}

/** SPEC §7: tracks without a language tag are flagged, never guessed. The spoken-language guess (Phase 7)
 * is shown as detected beside the flag; a real tag always wins. Ported from the Part 5 PreviewPane. */
function Untagged({ n, first, detected }: { n?: number; first: boolean; detected?: DetectedTrack[] }) {
  if (!n) return null;
  const words = `${n} track${n === 1 ? "" : "s"} without a language tag`;
  const heard = (detected ?? []).filter((d) => d.status === "detected" && d.language);
  return (
    <>
      <span className="lang-flag" title="The file does not say which language this track is in. mediaMaster only guesses when spoken-language detection is on in Settings, and shows the guess as detected.">{first ? words : ` · ${words}`}</span>
      {heard.map((d) => (
        <span key={d.track} className="lang-detected" title="Heard by spoken-language detection. The file itself was not changed and its tags still win.">
          {` · track ${d.track + 1} sounds like ${langNames([d.language as string])} (detected, ${Math.round(d.confidence * 100)} % sure)`}
        </span>
      ))}
    </>
  );
}

function FilePane({ id, row, onWatch, onActions, onReleases }: { id: number; row: Row; onWatch: (r: Row) => void; onActions: (e: React.MouseEvent<HTMLButtonElement>, sel: Sel) => void; onReleases: OpenReleases }) {
  const [missingFrames, setMissingFrames] = useState(0);
  const detail = useQuery({ queryKey: [...keys.pane, id], queryFn: ({ signal }) => api<FileDetail>(`/files/${id}`, { signal }) });
  const d = detail.data;
  const langs = d?.facts.audio?.length ? langNames(d.facts.audio) : "";
  const subs = d?.facts.subtitles?.length ? langNames(d.facts.subtitles) : "";
  const m = d?.match ? (d.match as FileMatch) : null;
  return (
    <>
      {d?.playable !== false && <div className="pane-player">
        <button type="button" className="poster" onClick={() => onWatch(row)} aria-label={`Watch ${row.name}`}>
          <img src={`/api/v1/files/${id}/thumb?v=${row.changed ?? 0}`} alt="" onError={(e) => ((e.target as HTMLImageElement).style.display = "none")} />
          <span className="play" aria-hidden="true">▶</span>
        </button>
      </div>}
      {detail.isPending && <p role="status">Reading media details…</p>}
      {d?.facts.readable === false && <p role="alert">The file could not be read. Check its location and permissions.</p>}
      {d?.playable === false && d.facts.readable !== false && (
        <div className="pane-stills">
          <p className="muted">{missingFrames === 4 ? "Preview unavailable for this file." : "This format cannot play in the browser. Available stills appear below."}</p>
          <div className="stills">
            {[0, 1, 2, 3].map((n) => (
              <img key={n} src={`/api/v1/files/${id}/frames/${n}?v=${row.changed ?? 0}`} alt={`Still ${n + 1} of 4`}
                onError={(event) => { event.currentTarget.hidden = true; setMissingFrames(n => n + 1); }} />
            ))}
          </div>
        </div>
      )}
      <h2 className="pane-title" title={row.path}>{row.name}</h2>
      {d && <StatusChip status={d.status} />}
      {row.mediaKind && <MissingItems row={row} open={onReleases} />}
      {d?.match && (
        <section className="matched" aria-label="Matched to">
          <h3>Matched to</h3>
          <p>{d.match.title}{d.match.year ? ` (${d.match.year})` : ""}</p>
          {d.match.episode ? <p>{episodeWords(d.match.episode)}</p> : d.match.kind === "movie" && <p className="muted">Movie</p>}
          {d.match.episode_title && <p>{d.match.episode_title}</p>}
          {!!m?.series_episode_count && <p>{m.series_episode_count} episodes in the series</p>}
          {m?.air_date && <p>Aired {m.air_date}</p>}
          {m?.absolute_episode != null && <p>Absolute episode {m.absolute_episode}</p>}
          {m?.absolute_converted && m.conversion_note && <p className="muted">How it was converted: {m.conversion_note}</p>}
          {d.links?.map((l) => (
            <p key={l.url}><a href={l.url} target="_blank" rel="noopener noreferrer">{l.label}</a></p>
          ))}
        </section>
      )}
      {d && !d.match && (
        <section className="matched" aria-label="Matched to">
          <h3>Matched to</h3>
          <p>Not identified yet.</p>
          <p className="muted">{d.note ?? "Its name did not match a title it could be sure of."}</p>
        </section>
      )}
      {d && (
        <dl className="facts">
          <dt>Where it is now</dt><dd title={d.where_now}>{midTrim(d.where_now, 70)}</dd>
          {row.locked && <><dt>Locked</dt><dd>{row.lockedBy ?? "Yes"}</dd></>}
          {d.plan?.dst && d.plan.dst !== d.where_now && <><dt>{d.plan.status === "applied" ? "Sorted to" : "Where it will go"}</dt><dd title={d.plan.dst}>{midTrim(d.plan.dst, 70)}</dd></>}
        </dl>
      )}
      {d && (
        <dl className="facts">
          {d.facts.quality && (<><dt>Quality</dt><dd>{d.facts.quality}</dd></>)}
          {d.facts.container && <><dt>Container</dt><dd>{d.facts.container}</dd></>}
          {!!d.facts.width && !!d.facts.height && <><dt>Dimensions</dt><dd>{d.facts.width} × {d.facts.height}</dd></>}
          {d.facts.duration != null && (<><dt>Length</dt><dd>{formatDuration(d.facts.duration)}</dd></>)}
          <dt>Size</dt><dd>{formatSize(d.facts.size)}</dd>
          {!!d.facts.audio_codecs?.length && <><dt>Audio codecs</dt><dd>{d.facts.audio_codecs.map(c => c?.toUpperCase() || "Unknown").join(", ")}</dd></>}
          {!!d.facts.channels && <><dt>First audio track</dt><dd>{d.facts.channels} {d.facts.channels === 1 ? "channel" : "channels"}</dd></>}
          {(langs || !!d.facts.audio_untagged) && (<><dt>Audio</dt><dd>{langs}<Untagged n={d.facts.audio_untagged} first={!langs} detected={d.facts.audio_detected} /></dd></>)}
          {(subs || !!d.facts.sub_untagged) && (<><dt>Subtitles</dt><dd>{subs}<Untagged n={d.facts.sub_untagged} first={!subs} /></dd></>)}
          {d.match && (<><dt>Matched by</dt><dd>{d.match.source}, confidence {d.match.score} %</dd></>)}
        </dl>
      )}
      <PaneCompress row={row} />
      {d?.status === "duplicate" && d.duplicate_group_id != null && (
        <section className="pane-compare" aria-label="Compare the copies">
          <h3>Compare the copies</h3>
          <DuplicateCompare groupId={d.duplicate_group_id} fileId={id} />
        </section>
      )}
      {detail.isError && <p className="error" role="alert">{(detail.error as Error).message}</p>}
      <div className="pane-actions">
        <button type="button" className="btn btn-primary" onClick={(e) => onActions(e, { all: false, rows: { [row.key]: row }, except: [], anchor: row.key, cursor: row.key })}>Actions</button>
      </div>
    </>
  );
}
