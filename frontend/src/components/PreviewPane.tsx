import { useEffect, useRef, useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useSaySo } from "./SaySo";
import { api, keys, post, type Candidate, type DetectedTrack, type FileDetail } from "../lib/api";
import { formatDuration, formatSize, langNames } from "../lib/format";
import { StatusChip } from "./Status";
import DuplicateCompare from "./DuplicateCompare";

/** UI_SPEC §2 preview pane and §3 stills / playback (reference: design/Main.dc.html). */

const STILLS = ["Start", "25%", "50%", "75%"];

/** SPEC §7: tracks without a language tag are flagged, never guessed. */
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

function canPlayInBrowser(path: string): boolean {
  const ext = path.split(".").pop()?.toLowerCase() ?? "";
  const type = ext === "mp4" || ext === "m4v" ? "video/mp4" : ext === "webm" ? "video/webm"
    : ext === "mov" ? "video/quicktime" : ext === "mkv" ? "video/x-matroska" : "";
  if (!type || typeof document === "undefined") return false; // no DOM (server render check)
  return document.createElement("video").canPlayType(type) !== "";
}

export default function PreviewPane({ id, onClose, dryRun, scrollKey = 0 }: {
  id: number; onClose: () => void; dryRun: boolean;
  /** Bumped by Browse when a row is tapped on a narrow screen: scroll the pane into view. */
  scrollKey?: number;
}) {
  const qc = useQueryClient();
  const { data: f, isPending, isError, error } = useQuery({
    queryKey: keys.file(id),
    queryFn: () => api<FileDetail>(`/files/${id}`),
  });
  const paneRef = useRef<HTMLElement>(null);
  const [playing, setPlaying] = useState(false);
  const [posterFailed, setPosterFailed] = useState(false);
  const [changing, setChanging] = useState(false);
  const [comparing, setComparing] = useState(false);
  useEffect(() => {
    setPlaying(false);
    setPosterFailed(false);
    setChanging(false);
    setComparing(false);
  }, [id]);

  useEffect(() => {
    // After the data is in, so the pane has its full height and the page can scroll to it.
    if (scrollKey > 0 && !isPending) paneRef.current?.scrollIntoView({ block: "start" });
  }, [scrollKey, isPending]);

  const refresh = () => {
    qc.invalidateQueries({ queryKey: keys.summary });
    qc.invalidateQueries({ queryKey: keys.browse });
    qc.invalidateQueries({ queryKey: ["file"] });
  };
  const saySo = useSaySo();
  const act = useMutation({
    // Sort this file and Undo change files: in preview mode they open the preview dialog.
    mutationFn: ({ path, body, sayso }: { path: string; body?: unknown; sayso?: boolean }) =>
      sayso ? saySo<unknown>(path, body) : post<unknown>(path, body),
    onSuccess: refresh,
  });

  if (isPending) return <aside className="preview" aria-label="Preview"><p className="muted">Loading…</p></aside>;
  if (isError) return <aside className="preview" aria-label="Preview"><p className="error">{error.message}</p></aside>;

  const m = f.match;
  const meta = m
    ? m.kind === "movie"
      ? `Movie${m.year ? ` · ${m.year}` : ""}`
      : [m.season === 0 ? "Specials" : m.season != null ? `Season ${m.season}` : null,
         m.episodes.length ? `Episode ${m.episodes.join("–")}` : null, m.episode_title]
          .filter(Boolean).join(" · ")
    : f.status === "needs_you" ? "Not identified yet" : f.ui.sub;
  const title = m ? `${m.title}${m.year && m.kind !== "movie" ? ` (${m.year})` : ""}` : f.ui.name;
  const playable = f.playable && canPlayInBrowser(f.path);
  const readable = f.facts.readable !== false;
  const busy = act.isPending;
  const err = act.error as Error | null;

  return (
    <aside className="preview" aria-label="Preview" ref={paneRef}>
      <div className="preview-top">
        <button type="button" className="btn close-btn" onClick={onClose} aria-label="Close preview">Close</button>
      </div>
      <div className="player">
        {playing ? (
          <video src={`/api/v1/files/${id}/stream`} controls autoPlay playsInline />
        ) : (
          <>
            {readable && !posterFailed ? (
              <img src={`/api/v1/files/${id}/thumb`} alt="" onError={() => setPosterFailed(true)} />
            ) : (
              <span className="player-empty">No preview</span>
            )}
            {f.facts.duration ? <span className="player-tag">Preview · {formatDuration(f.facts.duration)}</span> : null}
            {playable && (
              <button type="button" className="play" aria-label="Play preview" onClick={() => setPlaying(true)}>
                <svg aria-hidden="true" width="22" height="22" viewBox="0 0 24 24" fill="currentColor"><path d="M8 5v14l11-7z" /></svg>
              </button>
            )}
          </>
        )}
      </div>
      {readable && !playable && f.facts.duration ? (
        <p className="muted small">This format cannot play in the browser. The stills below show what is in it.</p>
      ) : null}
      {readable && f.facts.duration ? (
        <div className="stills">
          {STILLS.map((label, n) => (
            <Still key={n} id={id} n={n} label={label} />
          ))}
        </div>
      ) : null}

      <div className="preview-title">
        <StatusChip status={f.status} />
        <h2>{title}</h2>
        <div className="muted">{meta}</div>
      </div>
      {(f.note || (f.status === "duplicate" && f.ui.sub)) && (
        <div className="note">{f.note ?? f.ui.sub}</div>
      )}

      <dl className="facts">
        <dt>Quality</dt><dd>{f.facts.quality ?? "Not known"}</dd>
        <dt>Length</dt><dd>{formatDuration(f.facts.duration) || "Not known"}</dd>
        <dt>Size</dt><dd>{formatSize(f.size)}</dd>
        <dt>Audio</dt><dd>{f.facts.audio.length || !f.facts.audio_untagged ? langNames(f.facts.audio) : ""}<Untagged n={f.facts.audio_untagged} first={!f.facts.audio.length} detected={f.facts.audio_detected} /></dd>
        <dt>Subtitles</dt><dd>{f.facts.subtitles.length ? langNames(f.facts.subtitles) : f.facts.sub_untagged ? "" : "None found"}<Untagged n={f.facts.sub_untagged} first={!f.facts.subtitles.length} /></dd>
        <dt>Matched by</dt>
        <dd>{m ? `${m.source} · ${m.score}% sure${m.method === "user" || m.method === "rule" ? " (your choice)" : m.method === "id" ? " (ID in the name)" : ""}` : "Not matched"}</dd>
      </dl>

      <div className="where">
        <div>
          <div className="where-label">Where it is now</div>
          <div className="path">{f.where_now}</div>
        </div>
        {f.status === "ready" && f.plan && (
          <div>
            <div className="where-label">Where it will go</div>
            <div className="path strong">{f.plan.dst}</div>
          </div>
        )}
        {f.status === "sorted" && f.plan && f.plan.dst !== f.where_now && (
          <div>
            <div className="where-label">In your library as</div>
            <div className="path strong">{f.plan.dst}</div>
          </div>
        )}
      </div>

      {f.group && f.group.files > 1 && (
        <p className="muted small">
          Part of {f.group.title ?? "a group"}: {f.group.files} files, {f.group.sorted} sorted. A choice here applies to all of them.
        </p>
      )}

      {err && <p className="error" role="alert">{err.message}</p>}

      <div className="actions">
        {f.status === "ready" && (
          <>
            <button id="mm-primary-action" type="button" className="btn-primary" disabled={busy}
              onClick={() => act.mutate({ path: "/plans/apply", body: { file_ids: [id] }, sayso: true })}>
              Sort this file
            </button>
            <button type="button" className="btn" onClick={() => setChanging((v) => !v)}>Change match</button>
          </>
        )}
        {f.status === "sorted" && f.can_undo && (
          <button id="mm-primary-action" type="button" className="btn" disabled={busy}
            onClick={() => act.mutate({ path: `/files/${id}/undo`, sayso: true })}>
            Undo, put it back
          </button>
        )}
        {f.status === "sorted" && f.can_undo && (
          <button type="button" className="btn" onClick={() => setChanging((v) => !v)}>Change match</button>
        )}
        {f.status === "needs_you" && (
          <button type="button" className="btn" disabled={busy || !f.group?.review_id}
            onClick={() => act.mutate({ path: `/review/${f.group!.review_id}/skip` })}>
            Leave it here
          </button>
        )}
        {f.status === "duplicate" && (
          <button id="mm-primary-action" type="button" className="btn-primary" onClick={() => setComparing((v) => !v)}>
            Compare the copies
          </button>
        )}
        {f.status === "problem" && (
          <button id="mm-primary-action" type="button" className="btn" disabled={busy}
            onClick={() => act.mutate({ path: `/files/${id}/reprocess` })}>
            Try again
          </button>
        )}
      </div>
      {dryRun && f.status === "ready" && (
        <p className="muted small">Preview mode is on: Sort this file shows exactly what would change, and moves it only when you apply that.</p>
      )}

      {f.status === "needs_you" && f.group?.review_id && (
        <Chooser key={`r${id}`} candidates={f.group.candidates} reason={f.group.reason ?? f.ui.sub}
          searchPath={`/review/${f.group.review_id}/search`} choosePath={`/review/${f.group.review_id}/choose`}
          initial={f.group.title ?? ""} onDone={refresh} primary ownFolder={f.category === "anime"} />
      )}
      {changing && (f.status === "ready" || f.status === "sorted") && (
        <Chooser key={`c${id}`} candidates={f.group?.candidates ?? []}
          reason={f.status === "sorted"
            ? "Pick the right title. The file is put back first, then waits for you to sort it again under the new title. The choice applies to the whole group and is remembered."
            : "Pick the right title. The choice applies to the whole group and is remembered."}
          beforeChoose={f.status === "sorted" ? async () => {
            const r = await saySo<unknown>(`/files/${id}/undo`);
            if (r === null) throw new Error("The file was not put back, so the match was not changed.");
          } : undefined}
          searchPath={`/files/${id}/search`} choosePath={`/files/${id}/choose`}
          initial={m?.title ?? f.group?.title ?? ""} onDone={() => { setChanging(false); refresh(); }} />
      )}
      {comparing && f.duplicate_group_id && <DuplicateCompare groupId={f.duplicate_group_id} fileId={id} />}
      {comparing && !f.duplicate_group_id && <FindCopies onDone={refresh} />}
    </aside>
  );
}

function Still({ id, n, label }: { id: number; n: number; label: string }) {
  const [failed, setFailed] = useState(false);
  return (
    <div className="still">
      {!failed && <img src={`/api/v1/files/${id}/frames/${n}`} alt={`Frame at ${label}`} loading="lazy" onError={() => setFailed(true)} />}
      <span className="still-tag">{label}</span>
    </div>
  );
}

function Chooser(props: {
  candidates: Candidate[];
  reason: string;
  searchPath: string;
  choosePath: string;
  initial: string;
  onDone: () => void;
  primary?: boolean;
  /** Anime: offer "Keep as its own series folder" (layout "entries", SPEC §4.9). */
  ownFolder?: boolean;
  /** Runs before the choice is sent (Change match on a sorted file puts it back first). */
  beforeChoose?: () => Promise<unknown>;
}) {
  const [title, setTitle] = useState(props.initial);
  const [year, setYear] = useState("");
  const [found, setFound] = useState<Candidate[] | null>(null);
  const search = useMutation({
    mutationFn: () => post<{ items: Candidate[]; errors: string[] }>(props.searchPath, {
      title: title.trim(), year: year ? Number(year) : null,
    }),
    onSuccess: (r) => setFound(r.items),
  });
  const choose = useMutation({
    mutationFn: async ({ c, own }: { c: Candidate; own?: boolean }) => {
      if (props.beforeChoose) await props.beforeChoose();
      return post<{ matched: number }>(props.choosePath, { source: c.source, ext_id: c.ext_id, ...(own ? { layout: "entries" } : {}) });
    },
    onSuccess: props.onDone,
  });
  const list = (found ?? props.candidates).slice(0, 5);
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (title.trim()) search.mutate();
  };
  return (
    <div className="chooser">
      <p className="muted small">{props.reason}</p>
      {list.length > 0 && (
        <ul className="cands">
          {list.map((c, i) => (
            <li key={`${c.source}-${c.ext_id}`}>
              <button type="button" id={i === 0 && props.primary ? "mm-primary-action" : undefined}
                className="btn cand" disabled={choose.isPending} onClick={() => choose.mutate({ c })}>
                <span className="strong">{c.title}{c.year ? ` (${c.year})` : ""}</span>
                <span className="muted small">{c.kind === "movie" ? "Movie" : "Series"} · {c.source.toUpperCase()}{c.score != null ? ` · ${c.score}% fit` : ""}</span>
              </button>
              {props.ownFolder && c.source === "local" && c.kind !== "movie" && (
                <button type="button" className="link-btn own-folder" disabled={choose.isPending}
                  onClick={() => choose.mutate({ c, own: true })}>
                  Keep {c.title} as its own series folder
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
      {found && found.length === 0 && <p className="muted small">No title found. Try fewer words.</p>}
      <form className="search-title" onSubmit={submit}>
        <label>
          <span className="sr-only">Title</span>
          <input type="text" value={title} onChange={(e) => setTitle(e.target.value)} placeholder="Title" />
        </label>
        <label>
          <span className="sr-only">Year (optional)</span>
          <input type="text" inputMode="numeric" value={year} onChange={(e) => setYear(e.target.value.replace(/\D/g, "").slice(0, 4))}
            placeholder="Year" className="year" />
        </label>
        <button type="submit" className="btn-primary" disabled={search.isPending}>Search for a title</button>
      </form>
      {(search.error || choose.error) && <p className="error">{(search.error ?? choose.error)!.message}</p>}
    </div>
  );
}

function FindCopies({ onDone }: { onDone: () => void }) {
  const scan = useMutation({ mutationFn: () => post<{ groups: number }>("/duplicates/scan"), onSuccess: onDone });
  return (
    <div className="compare">
      <p className="note">The copies are not grouped yet. Look for duplicates in your folders to compare them side by side.</p>
      <button type="button" className="btn-primary" disabled={scan.isPending} onClick={() => scan.mutate()}>
        {scan.isPending ? "Looking…" : "Find duplicates"}
      </button>
      {scan.error && <p className="error">{(scan.error as Error).message}</p>}
    </div>
  );
}
