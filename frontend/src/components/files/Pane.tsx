import { useQuery } from "@tanstack/react-query";
import { api, keys, type DetectedTrack, type FileDetail, type Libraries, type SizeRow, type SizesView, type UiStatus } from "../../lib/api";
import { formatDuration, formatSize, langNames, relativeTime } from "../../lib/format";
import { StatusChip } from "../Status";
import { midTrim } from "../../lib/format";
import { mediaIdOf, type FilesQuery, type Row } from "./model";
import { count, type Sel } from "./selection";
import { selectionOf, type Target } from "./menu";
import DuplicateCompare from "../DuplicateCompare";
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
  target: Target;
  /** Phone width: the sheet's close control (clears the selection). Optional; Escape clears it too. */
  onClose?: () => void;
}) {
  const { sel, total, rows, onActions, onWatch, target } = props;
  const n = count(sel, total);
  const picked = Object.values(sel.rows);
  const single = !sel.all && picked.length === 1 ? picked[0] : null;
  const fileId = single && single.kind === "file" ? mediaIdOf(single.key) : null;

  // UI_SPEC v4 §2 intro: at phone width the pane is a sheet from the bottom while something is selected
  const cls = n > 0 ? "pane pane-sheet" : "pane";
  const close = props.onClose;

  if (n === 0) {
    return (
      <aside className="pane" aria-label="Details">
        <p className="pane-empty muted">Select a file to see its details here.</p>
      </aside>
    );
  }
  if (single && fileId != null) {
    return (
      <PaneFrame cls={cls} onClose={close}>
        <FilePane id={fileId} row={single} onWatch={onWatch} onActions={onActions} />
      </PaneFrame>
    );
  }
  if (single && single.kind === "folder") {
    return <PaneFrame cls={cls} onClose={close}><FolderPane row={single} onActions={onActions} /></PaneFrame>;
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
      <SelectionPane sel={sel} n={n} rows={rows} target={target} onActions={onActions} />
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
  const body = selectionOf(target);
  const summary = useQuery({
    queryKey: [...keys.selection, body],
    enabled: !!body,
    queryFn: () => api<SelectionSummary>("/selection/summary", { method: "POST", body: JSON.stringify({ selection: body }) }),
  });
  const shown = summary.data;
  const bytes = shown?.bytes ?? rows.reduce((s, r) => s + (r.size ?? 0), 0);
  const byStatus = shown?.by_status ?? rows.reduce<Record<string, number>>((acc, r) => {
    if (r.status) acc[r.status] = (acc[r.status] ?? 0) + 1;
    return acc;
  }, {});
  return (
    <>
      <h2 className="pane-title">{n.toLocaleString()} items selected</h2>
      <dl className="facts">
        <dt>Total size</dt><dd>{formatSize(bytes)}</dd>
        {Object.entries(byStatus).map(([k, v]) => (
          <div key={k} className="fact-row"><dt><StatusChip status={k as UiStatus} /></dt><dd>{v.toLocaleString()}</dd></div>
        ))}
        <dt>Locked</dt><dd>{(shown?.locked ?? rows.filter((r) => r.locked).length).toLocaleString()}</dd>
      </dl>
      <div className="pane-actions">
        <button type="button" className="btn btn-primary" onClick={(e) => onActions(e, sel)}>Actions</button>
      </div>
      {summary.isError && <p className="error" role="alert">{(summary.error as Error).message}</p>}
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
      <h2 className="pane-title" title={row.path}>{midTrim(row.path, 60)}</h2>
      {sr && (
        <section className="matched" aria-label="Matched to">
          <h3>Matched to</h3>
          <p>{sr.title}{sr.year ? ` (${sr.year})` : ""}</p>
          {sr.season != null && <p>Season {sr.season}</p>}
          <p>{sr.here} of {sr.episodes} episodes here</p>
        </section>
      )}
      <dl className="facts">
        <dt>Files</dt><dd>{(r?.files ?? 0).toLocaleString()}</dd>
        <dt>Size</dt><dd>{formatSize(r?.bytes ?? 0)}</dd>
        {r && r.other_files > 0 && (<><dt>Other files</dt><dd>{r.other_files.toLocaleString()} · {formatSize(r.other_bytes)}</dd></>)}
        <dt>Checked</dt><dd>{r?.checked_at ? relativeTime(r.checked_at) : "Not checked yet"}</dd>
      </dl>
      <div className="pane-actions">
        <button type="button" className="btn btn-primary" onClick={(e) => onActions(e, { all: false, rows: { [row.key]: row }, except: [], anchor: row.key, cursor: row.key })}>Actions</button>
      </div>
    </>
  );
}

export function findFolderKey(libs: Libraries | undefined, path: string): string | undefined {
  if (!libs) return undefined;
  for (const cat of ["movie", "tv", "anime", "new"] as const) {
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

function FilePane({ id, row, onWatch, onActions }: { id: number; row: Row; onWatch: (r: Row) => void; onActions: (e: React.MouseEvent<HTMLButtonElement>, sel: Sel) => void }) {
  const detail = useQuery({ queryKey: [...keys.pane, id], queryFn: () => api<FileDetail>(`/files/${id}`) });
  const d = detail.data;
  const langs = d ? langNames(d.facts.audio ?? []) : "";
  const subs = d ? langNames(d.facts.subtitles ?? []) : "";
  const m = d?.match ? (d.match as FileMatch) : null;
  return (
    <>
      <div className="pane-player">
        <button type="button" className="poster" onClick={() => onWatch(row)} aria-label={`Watch ${row.name}`}>
          <img src={`/api/v1/files/${id}/thumb`} alt="" onError={(e) => ((e.target as HTMLImageElement).style.display = "none")} />
          <span className="play" aria-hidden="true">▶</span>
        </button>
      </div>
      {d?.playable === false && (
        <div className="pane-stills">
          <p className="muted">This format cannot play in the browser. The stills are at the start, a quarter, half and three quarters of the way through.</p>
          <div className="stills">
            {[0, 1, 2, 3].map((n) => (
              <img key={n} src={`/api/v1/files/${id}/frames/${n}`} alt={`Still ${n + 1} of 4`} />
            ))}
          </div>
        </div>
      )}
      <h2 className="pane-title" title={row.path}>{row.name}</h2>
      {d && <StatusChip status={d.status} />}
      {d?.match && (
        <section className="matched" aria-label="Matched to">
          <h3>Matched to</h3>
          <p>{d.match.title}{d.match.year ? ` (${d.match.year})` : ""}</p>
          {d.match.episode ? <p>{episodeWords(d.match.episode)}</p> : d.match.kind === "movie" && <p className="muted">Movie</p>}
          {d.match.episode_title && <p>{d.match.episode_title}</p>}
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
      {d?.plan && (
        <dl className="facts">
          <dt>Where it is now</dt><dd title={row.path}>{midTrim(row.path, 70)}</dd>
          {d.plan.dst && <><dt>Where it will go</dt><dd title={d.plan.dst}>{midTrim(d.plan.dst, 70)}</dd></>}
        </dl>
      )}
      {d && (
        <dl className="facts">
          {d.facts.quality && (<><dt>Quality</dt><dd>{d.facts.quality}</dd></>)}
          {d.facts.duration != null && (<><dt>Length</dt><dd>{formatDuration(d.facts.duration)}</dd></>)}
          <dt>Size</dt><dd>{formatSize(d.facts.size)}</dd>
          {(langs || d.facts.audio_untagged) && (<><dt>Audio</dt><dd>{langs}<Untagged n={d.facts.audio_untagged} first={!d.facts.audio.length} detected={d.facts.audio_detected} /></dd></>)}
          {subs && (<><dt>Subtitles</dt><dd>{subs}</dd></>)}
          {d.match && (<><dt>Matched by</dt><dd>{d.match.source}, confidence {d.match.score} %</dd></>)}
        </dl>
      )}
      {row.compress && (
        <dl className="facts compress-facts">
          <dt>Compress</dt>
          <dd>{row.compress.state === "compressed" ? "Compressed" : row.compress.state === "skipped" ? `Skipped: ${row.compress.skipped_reason ?? ""}` : row.compress.state === "queued" ? "In the queue" : "Can be made smaller"}</dd>
          {row.compress.test?.words && (<><dt>Checked and measured</dt><dd>{row.compress.test.words}</dd></>)}
        </dl>
      )}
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
