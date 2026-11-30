import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { keepPreviousData, useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ApiError,
  api,
  keys,
  post,
  type CandidatePage,
  type Capabilities,
  type CompressCandidate,
  type CompressJob,
  type CompressKind,
  type CompressPreset,
  type CompressPreview,
  type CompressQueue,
  type CompressStatus,
  type Libraries,
  type PublicSettings,
  type RevertResult,
} from "../lib/api";
import { formatBitrate, formatEta, formatSize, plural, qualityDetail, qualityKept, qualityScores, qualityShortfall } from "../lib/format";
import { Brand } from "../components/Brand";
import { ConfirmDialog } from "../components/ConfirmDialog";
import { HeaderLinks, PreviewSwitch } from "../components/PreviewSwitch";
import { useSaySo } from "../components/SaySo";
import { VirtualList } from "../components/VirtualList";

/** UI_SPEC v3 §10 Compress screen (docs/plans/phase9-plan.md §7). Two fixed labels:
 * "Compress video (audio and subtitles untouched)" and "Optimize images (lossless)".
 * Video compression is never called by the second label's last word. */

type Tab = "videos" | "images";
type Filter = "ready" | "queued" | "done" | "skipped" | "all";

const TABS: { id: Tab; label: string }[] = [{ id: "videos", label: "Videos" }, { id: "images", label: "Images" }];
const FILTERS: { id: Filter; label: string }[] = [
  { id: "ready", label: "Ready" }, { id: "queued", label: "In queue" }, { id: "done", label: "Done" },
  { id: "skipped", label: "Skipped" }, { id: "all", label: "All" },
];
export const PRESETS: { id: CompressPreset; label: string; line: string }[] = [
  { id: "transparent", label: "Transparent", line: "Best quality, largest files" },
  { id: "balanced", label: "Balanced", line: "Smaller files, same quality check" },
  { id: "smaller", label: "Smaller", line: "Smallest files; grainy videos are refused more often" },
];
const SORTS = [
  { id: "size:desc", label: "Largest first" },
  { id: "saving:desc", label: "Biggest saving first" },
  { id: "bitrate:desc", label: "Highest bitrate first" },
  { id: "name:asc", label: "Name, A to Z" },
  { id: "path:asc", label: "Folder" },
];
const PAGE = 100;
const TEST_MAX = 20;

const WORDS = {
  video: { one: "video", many: "videos", verb: "Compress", doing: "Compressing", stop: "Stop compressing?" },
  image: { one: "image", many: "images", verb: "Optimize", doing: "Optimizing", stop: "Stop optimizing?" },
} as const;

function useNarrow(): boolean {
  const query = "(max-width: 760px)";
  const [narrow, setNarrow] = useState(() => typeof window !== "undefined" && window.matchMedia(query).matches);
  useEffect(() => {
    const m = window.matchMedia(query);
    const on = () => setNarrow(m.matches);
    m.addEventListener("change", on);
    return () => m.removeEventListener("change", on);
  }, []);
  return narrow;
}

const message = (e: unknown) => (e instanceof Error ? e.message : String(e));

const baseName = (p: string) => p.slice(p.lastIndexOf("/") + 1);

/** The server's own words for files it refused (plan §5.6: "Already in the queue." and the
 * others), with the file's name when there is one file and one reason. */
function refusalWords(refused: { name?: string; reason: string | null }[]): string {
  const reasons = [...new Set(refused.map((r) => r.reason).filter((r): r is string => !!r))];
  if (reasons.length === 0) return "";
  if (refused.length === 1) return refused[0].name ? `${refused[0].name}: ${reasons[0]}` : reasons[0];
  if (reasons.length === 1) return `${refused.length} files: ${reasons[0]}`;
  return `${refused.length} files, for example: ${reasons[0]}`;
}

/** A 409 from POST /compress/jobs carries the per-file reasons beside `detail`. */
function errorWords(e: unknown): string {
  if (e instanceof ApiError && Array.isArray(e.body.refused)) {
    const why = refusalWords(e.body.refused as { reason: string | null }[]);
    if (why && why !== e.message) return `${e.message} ${why}`;
  }
  return message(e);
}

/** The original waits in quarantine although the job did not end as done (a swap or a Restore
 * that stopped halfway, plan §5.7): the file is not lost, and Restore brings it back. */
const heldOriginal = (r: CompressCandidate) =>
  r.state !== "done" && r.job?.status === "failed" && r.job.original === "quarantined" && r.job.op_id != null;

const newFileWord = (kind: CompressKind) => (kind === "video" ? "compressed" : "optimized");

export default function Compress() {
  const qc = useQueryClient();
  const [params, setParams] = useSearchParams();
  const tab: Tab = params.get("tab") === "images" ? "images" : "videos";
  const kind: CompressKind = tab === "images" ? "image" : "video";
  const caps = useQuery({ queryKey: keys.compressCaps, queryFn: () => api<Capabilities>("/compress/capabilities") });
  const status = useQuery({ queryKey: keys.compressStatus, queryFn: () => api<CompressStatus>("/compress/status") });
  const settings = useQuery({ queryKey: keys.settings, queryFn: () => api<PublicSettings>("/settings") });
  const libs = useQuery({ queryKey: keys.libraries, queryFn: () => api<Libraries>("/libraries") });

  // The ref is ahead of the render, so quick key presses never work from a stale tab.
  const tabNow = useRef(tab);
  tabNow.current = tab;
  const setTab = (t: Tab) => {
    tabNow.current = t;
    setParams(t === "videos" ? {} : { tab: t }, { replace: true });
  };
  const onTabKey = (e: KeyboardEvent) => {
    const at = TABS.findIndex((t) => t.id === tabNow.current);
    const to = e.key === "ArrowRight" ? (at + 1) % TABS.length : e.key === "ArrowLeft" ? (at + TABS.length - 1) % TABS.length :
      e.key === "Home" ? 0 : e.key === "End" ? TABS.length - 1 : -1;
    if (to < 0) return;
    e.preventDefault();
    setTab(TABS[to].id);
    window.requestAnimationFrame(() => document.getElementById(`tab-${TABS[to].id}`)?.focus());
  };

  const c = caps.data;
  const noEncoder = !!c && c.state === "ready" && !c.hevc.available;
  const previewOn = settings.data ? settings.data.dry_run !== false : true;
  const noFolders = !!libs.data && !libs.data.movie.length && !libs.data.tv.length && !libs.data.anime.length;

  return (
    <div className="app">
      <header className="app-header">
        <Brand />
        <span className="spacer" />
        <PreviewSwitch />
        <HeaderLinks here="compress" />
      </header>
      <main className="compress">
        <EncoderStrip caps={c} loading={caps.isPending} error={caps.isError ? message(caps.error) : null}
          onCaps={(v) => qc.setQueryData(keys.compressCaps, v)} />
        <div className="cmp-tabs" role="tablist" aria-label="What to make smaller" onKeyDown={onTabKey}>
          {TABS.map((t) => (
            <button key={t.id} type="button" role="tab" id={`tab-${t.id}`} aria-selected={tab === t.id}
              aria-controls="cmp-panel" tabIndex={tab === t.id ? 0 : -1} className="cmp-tab" onClick={() => setTab(t.id)}>
              {t.label}
            </button>
          ))}
        </div>
        <div role="tabpanel" id="cmp-panel" aria-labelledby={`tab-${tab}`} className="cmp-panel">
          <div className="cmp-intro">
            {kind === "video" ? (
              <>
                <h1>Compress video (audio and subtitles untouched)</h1>
                <p className="muted">
                  Re-encodes the picture to HEVC. Every file is compared with its original, frame by frame, before it
                  replaces it: one that would drop a frame, change the frame rate or look visibly different is discarded and
                  the original stays as it was. Audio, subtitles, attachments and chapters are copied bit for bit and
                  checked. Originals wait in quarantine, so you can restore them.
                </p>
              </>
            ) : (
              <>
                <h1>Optimize images (lossless)</h1>
                <p className="muted">
                  Makes PNG and JPEG files smaller without changing a single pixel. Every file is checked before the swap;
                  originals wait in quarantine.
                </p>
              </>
            )}
          </div>
          {status.isError && <p className="error" role="alert">{message(status.error)}</p>}
          <div className="cmp-cols">
            <Candidates key={kind} kind={kind} caps={c} status={status.data} settings={settings.data}
              noEncoder={noEncoder} previewOn={previewOn} noFolders={noFolders} />
            <div className="cmp-side">
              <QueueCard kind={kind} queue={status.data?.queues[kind]} />
              <TotalsCard kind={kind} status={status.data} previewOn={previewOn} />
            </div>
          </div>
        </div>
      </main>
    </div>
  );
}

function EncoderStrip({ caps, loading, error, onCaps }: {
  caps: Capabilities | undefined; loading: boolean; error: string | null; onCaps: (c: Capabilities) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const redetect = useCallback(async () => {
    setBusy(true);
    setErr(null);
    try {
      onCaps(await post<Capabilities>("/compress/capabilities/redetect"));
    } catch (e) {
      setErr(message(e));
    } finally {
      setBusy(false);
    }
  }, [onCaps]);
  // Never probed (the server was started without the start-up probe): look once, now.
  const asked = useRef(false);
  useEffect(() => {
    if (caps?.state === "unknown" && !asked.current) {
      asked.current = true;
      redetect();
    }
  }, [caps?.state, redetect]);

  const probing = loading || busy || !caps || caps.state !== "ready";
  const cpu = !!caps?.hevc.cpu_mode;
  const none = !!caps && caps.state === "ready" && !caps.hevc.available;
  const words = caps?.words ?? "";
  return (
    <section className="cmp-strip" aria-label="Video encoder">
      <div className="cmp-strip-text" role="status">
        {error ? <span className="error">{error}</span> : probing ? (
          <span className="muted">Checking what this machine can encode with…</span>
        ) : (
          <>
            {cpu && <span className="chip chip-needs_you">CPU mode: slow</span>}
            {none && <span className="chip chip-problem">No video encoder</span>}
            <span>{cpu ? words.replace(/^CPU mode: slow\.\s*/, "") : words}</span>
          </>
        )}
      </div>
      {err && <span className="error" role="alert">{err}</span>}
      <button type="button" className="btn" disabled={busy} onClick={redetect}>{busy ? "Detecting…" : "Re-detect"}</button>
    </section>
  );
}

// ---------------------------------------------------------------------------------------------
// Candidates (left column)

type Ask =
  | { type: "run"; n: number; bytes: number; changes: number; refused: number; keep: number; body: unknown;
      preset: CompressPreset; codec: string }
  | { type: "restore"; row: CompressCandidate };

function estText(r: CompressCandidate): { text: string; title?: string } {
  const t = r.test;
  if (t && (t.status === "queued" || t.status === "running")) return { text: "Testing…" };
  if (t && t.status === "failed") return { text: "Test failed", title: t.error ?? undefined };
  if (t && t.status === "done" && t.est_saving_pct != null) {
    const parts = [`${t.est_saving_pct} %`];
    if (t.fps) parts.push(`${Math.round(t.fps)} fps`);
    const eta = formatEta(t.eta_seconds);
    if (eta) parts.push(eta);
    return {
      text: parts.join(" · "),
      title: `Measured on short samples: about ${t.est_saving_pct} % smaller${t.fps ? `, ${Math.round(t.fps)} frames per second` : ""}${eta ? `, about ${eta} to compress` : ""}.`,
    };
  }
  if (r.est_saving_pct != null) return { text: `about ${r.est_saving_pct} %`, title: "A rough guess from the kind of video. Test measures it." };
  return { text: "" };
}

function stateChip(r: CompressCandidate): { cls: string; word: string } {
  switch (r.state) {
    case "ready": return { cls: "ready", word: "Ready" };
    case "queued": return { cls: "waiting", word: "In queue" };
    case "running": return { cls: "waiting", word: WORDS[r.kind].doing };
    // Videos show the saving in its own column; images have no such column.
    case "done": return { cls: "sorted", word: r.kind === "image" && r.job?.saved_pct != null ? `Done · ${r.job.saved_pct} % smaller` : "Done" };
    case "failed": return heldOriginal(r) ? { cls: "needs_you", word: "Not done" } : { cls: "problem", word: "Failed" };
    case "restored": return { cls: "waiting", word: "Restored" };
    default: return { cls: "waiting", word: "Skipped" };
  }
}

/** The original's own name: after a container change the row carries the new file's name. */
const originalName = (r: CompressCandidate) => r.job?.name ?? r.name;

const hasReason = (r: CompressCandidate) => !["ready", "queued", "running", "done"].includes(r.state) && !!r.reason;

/** The line under a file's name that says what was measured or why it was left alone, in the
 * server's words where it has them (plan §5.7, §6.5, §6.6). It may take two lines, so it gets
 * the width of the row. Null for rows that show their folder there. */
function resultLine(r: CompressCandidate, narrow = false): { text: string; title: string; shows: "scores" | "reason" } | null {
  if (heldOriginal(r)) return null;
  if (hasReason(r)) {
    // A file the check refused: the server says why; that nothing happened to the original
    // is said once, here, when the server's sentence does not say it already. A phone row has
    // three short lines, so it gives the job's own reason without "Failed before: … It is
    // tried again when the file changes." around it (the chip says Failed).
    const failed = r.state === "failed";
    const why = narrow && failed && r.job?.status === "failed" && r.job.error ? r.job.error : r.reason!;
    const untouched = failed && !/left as it was/.test(why) ? " The original was left as it was." : "";
    const text = `${why}${untouched}`;
    const q = r.state === "failed" ? r.job?.quality : null;
    return { text, title: q ? `${text} Measured: ${qualityDetail(q)}` : text, shows: "reason" };
  }
  const q = r.job?.quality;
  if (r.state === "done" && q && q.passed) return { text: qualityKept(q), title: `Checked before the swap: ${qualityDetail(q)}`, shows: "scores" };
  const t = r.test;
  if (r.state !== "done" && t?.status === "done" && t.quality) {
    const becomes = r.container_changes ? `becomes ${r.out_name.slice(r.out_name.lastIndexOf("."))} · ` : "";
    const on = t.samples ? `Test on ${plural(t.samples, "sample", "samples")}` : "Test";
    const short = qualityShortfall(t.quality);
    const text = t.quality.passed || !short
      ? `${becomes}${on} · picture checked: ${qualityScores(t.quality)}`
      : `${becomes}${on} · the picture would change visibly (${short}), so this quality would be refused for this file`;
    return { text, title: `Measured on short samples, as the check before the swap measures the whole file: ${qualityDetail(t.quality)}`, shows: "scores" };
  }
  return null;
}

function Candidates({ kind, caps, status, settings, noEncoder, previewOn, noFolders }: {
  kind: CompressKind; caps: Capabilities | undefined; status: CompressStatus | undefined;
  settings: PublicSettings | undefined; noEncoder: boolean; previewOn: boolean; noFolders: boolean;
}) {
  const qc = useQueryClient();
  const run = useSaySo();
  const narrow = useNarrow();
  const w = WORDS[kind];
  const video = kind === "video";
  const [filter, setFilter] = useState<Filter>("ready");
  const [q, setQ] = useState("");
  const [query, setQuery] = useState("");
  const [sort, setSort] = useState("size:desc");
  const [picked, setPicked] = useState<Set<number>>(new Set());
  const [allMode, setAllMode] = useState(false);
  const [presetPick, setPreset] = useState<CompressPreset | null>(null);
  const [codecPick, setCodec] = useState<"hevc" | "av1" | null>(null);
  const [ask, setAsk] = useState<Ask | null>(null);
  const [busy, setBusy] = useState<"" | "scan" | "test" | "run" | "restore">("");
  const [error, setError] = useState<string | null>(null);
  const [scanError, setScanError] = useState<string | null>(null);
  // A notice about work in progress goes away with the work it describes (`jobs`: the queue
  // of this kind is empty again; `tests`: none of these files is being tested any more).
  const [note, setNote] = useState<{ text: string; until?: "jobs"; tests?: number[] } | null>(null);
  const [active, setActive] = useState(-1);
  const anchor = useRef(-1);

  const preset = presetPick ?? settings?.compress_preset ?? "transparent";
  const av1 = !!caps?.av1.available;
  const codec = av1 ? codecPick ?? settings?.compress_codec ?? "hevc" : "hevc";

  useEffect(() => {
    const t = window.setTimeout(() => setQuery(q.trim()), 250);
    return () => window.clearTimeout(t);
  }, [q]);

  const clearPicked = useCallback(() => {
    setPicked(new Set());
    setAllMode(false);
    anchor.current = -1;
  }, []);
  useEffect(clearPicked, [filter, query, clearPicked]);

  const [sortBy, sortDir] = sort.split(":");
  const list = useInfiniteQuery({
    queryKey: [...keys.compressList, kind, filter, query, sort],
    initialPageParam: 0,
    queryFn: ({ pageParam }) => {
      const p = new URLSearchParams({ kind, state: filter, sort: sortBy, dir: sortDir, limit: String(PAGE), offset: String(pageParam) });
      if (query) p.set("q", query);
      return api<CandidatePage>(`/compress/candidates?${p}`);
    },
    getNextPageParam: (last, pages) => {
      const loaded = pages.reduce((n, pg) => n + pg.items.length, 0);
      return last.items.length > 0 && loaded < last.total ? loaded : undefined;
    },
    // Keep the rows while a search or another order loads, but never show one filter's rows
    // under another filter's name.
    placeholderData: (prev, prevQuery) => (prevQuery?.queryKey[2] === kind && prevQuery?.queryKey[3] === filter ? prev : undefined),
  });
  const rows = useMemo(() => list.data?.pages.flatMap((p) => p.items) ?? [], [list.data]);
  const total = list.data?.pages[0]?.total ?? 0;
  const totals = list.data?.pages[0]?.totals;
  const { hasNextPage, isFetchingNextPage, fetchNextPage } = list;
  const more = useCallback(() => {
    if (hasNextPage && !isFetchingNextPage) fetchNextPage();
  }, [hasNextPage, isFetchingNextPage, fetchNextPage]);

  const readyRows = useMemo(() => rows.filter((r) => r.state === "ready"), [rows]);
  const isPicked = (r: CompressCandidate) => r.state === "ready" && (allMode || picked.has(r.id));
  const chosen = useMemo(() => readyRows.filter((r) => allMode || picked.has(r.id)), [readyRows, picked, allMode]);
  const nPicked = allMode ? total : chosen.length;
  const bytes = allMode ? totals?.bytes ?? 0 : chosen.reduce((n, r) => n + r.size, 0);
  const est = allMode ? totals?.est_saving_bytes ?? 0 : chosen.reduce((n, r) => n + (r.est_saving_bytes ?? 0), 0);
  const allLoadedPicked = readyRows.length > 0 && chosen.length === readyRows.length;

  const toggle = (r: CompressCandidate, on?: boolean) => {
    if (r.state !== "ready") return;
    const next = new Set(allMode ? readyRows.map((x) => x.id) : picked);
    if (on ?? !next.has(r.id)) next.add(r.id);
    else next.delete(r.id);
    setAllMode(false);
    setPicked(next);
  };
  const pickLoaded = (on: boolean) => {
    setAllMode(false);
    setPicked(on ? new Set(readyRows.map((r) => r.id)) : new Set());
  };

  // Keyboard (plan §7.8): arrows move the row focus, Space toggles, Shift + arrows extend,
  // Ctrl/Cmd + A selects the loaded rows.
  const focusRow = (i: number) => {
    setActive(i);
    window.requestAnimationFrame(() => window.requestAnimationFrame(() => document.getElementById(`cmp-row-${rows[i]?.id}`)?.focus()));
  };
  const onRowsKey = (e: KeyboardEvent<HTMLDivElement>) => {
    const el = (e.target as HTMLElement).closest<HTMLElement>("[data-index]");
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "a" && (e.target as HTMLElement).tagName !== "INPUT") {
      e.preventDefault();
      pickLoaded(true);
      return;
    }
    if (!el) return;
    const i = Number(el.dataset.index);
    const onRow = e.target === el;
    if (e.key === " " && onRow) {
      e.preventDefault();
      toggle(rows[i]);
      anchor.current = i;
      return;
    }
    const to = e.key === "ArrowDown" ? Math.min(rows.length - 1, i + 1) : e.key === "ArrowUp" ? Math.max(0, i - 1) :
      e.key === "Home" && onRow ? 0 : e.key === "End" && onRow ? rows.length - 1 : -1;
    if (to < 0) return;
    e.preventDefault();
    if (e.shiftKey) {
      if (anchor.current < 0) anchor.current = i;
      const [a, b] = anchor.current <= to ? [anchor.current, to] : [to, anchor.current];
      setAllMode(false);
      setPicked(new Set(rows.slice(a, b + 1).filter((r) => r.state === "ready").map((r) => r.id)));
    } else {
      anchor.current = to;
    }
    focusRow(to);
  };

  const scanning = !!status?.scan.scanning || busy === "scan";
  const scan = async () => {
    setBusy("scan");
    setScanError(null);
    try {
      await post("/compress/scan", { kind: "all" });
      qc.invalidateQueries({ queryKey: keys.compressStatus });
    } catch (e) {
      setScanError(message(e));
    } finally {
      setBusy("");
    }
  };

  const test = async () => {
    setBusy("test");
    setError(null);
    setNote(null);
    try {
      const r = await post<{ queued: number; refused: { id: number; reason: string }[] }>("/compress/test", {
        candidate_ids: chosen.map((x) => x.id), preset, codec,
      });
      if (r.refused.length) setError(`${plural(r.refused.length, "file was", "files were")} not tested: ${r.refused[0].reason}`);
      const ids = chosen.map((x) => x.id);
      // Read the table again first, so the notice is only shown while a test is really waiting.
      await qc.refetchQueries({ queryKey: keys.compressList });
      if (r.queued > 0 && stillTesting(ids)) {
        setNote({ text: `Testing ${plural(r.queued, "file", "files")} on short samples. Nothing is written; the results show up in the table.`, tests: ids });
      }
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy("");
    }
  };

  // The confirmation states exact numbers (UI_SPEC §5), so it first asks the server what it
  // would do: a preview changes nothing.
  const askRun = async () => {
    setBusy("run");
    setError(null);
    setNote(null);
    const body = allMode
      ? { kind, all: true, q: query || undefined, ...(video ? { preset, codec } : {}) }
      : { kind, candidate_ids: chosen.map((x) => x.id), ...(video ? { preset, codec } : {}) };
    try {
      const p = await post<CompressPreview>("/compress/jobs?preview=true", body);
      if (p.count === 0) {
        // Nothing can be queued (for example "Already in the queue." from another window):
        // the server's reason goes beside the button, and the table is read again.
        const why = refusalWords(p.ops.filter((o) => o.will === "refused").map((o) => ({ name: baseName(o.src), reason: o.reason })));
        setError(why || `None of these files can be ${video ? "compressed" : "optimized"}.`);
        clearPicked();
        qc.invalidateQueries({ queryKey: keys.compress });
        return;
      }
      setAsk({
        type: "run", n: p.count, bytes: p.bytes, changes: p.container_changes ?? 0, refused: p.refused_count,
        keep: p.keep_originals_days ?? status?.keep_originals_days ?? 7, body, preset, codec,
      });
    } catch (e) {
      setError(errorWords(e));
    } finally {
      setBusy("");
    }
  };

  const doRun = async (a: Extract<Ask, { type: "run" }>) => {
    setAsk(null);
    setBusy("run");
    try {
      // `a.body` is the request the confirmation was made from: the preview dialog and its
      // Apply send exactly this (the same files, preset and codec), whatever was picked since.
      const r = await run<{ queued: number; refused: { id: number; reason: string }[] }>("/compress/jobs", a.body);
      if (r) {
        clearPicked();
        if (r.refused.length) setError(`${plural(r.refused.length, "file was", "files were")} left out: ${refusalWords(r.refused)}`);
        // Read the queue first: files that are already finished are not "in the queue".
        await qc.refetchQueries({ queryKey: keys.compressStatus });
        const now = qc.getQueryData<CompressStatus>(keys.compressStatus)?.queues[kind];
        if (!now || now.queued > 0 || now.current) {
          setNote({ text: `${plural(r.queued, w.one + " is", w.many + " are")} in the queue.`, until: "jobs" });
        }
      }
    } catch (e) {
      setError(errorWords(e));
    } finally {
      setBusy("");
      qc.invalidateQueries({ queryKey: keys.compress });
    }
  };

  const doRestore = async (row: CompressCandidate) => {
    const original = originalName(row);
    setAsk(null);
    setBusy("restore");
    setError(null);
    setNote(null);
    try {
      const r = await run<RevertResult>(`/history/ops/${row.job?.op_id}/revert`);
      if (r) {
        if (r.refused.length) setError(`${original} was not restored: ${r.refused[0].reason}`);
        else setNote({ text: `Restored the original of ${original}.` });
      }
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy("");
      qc.invalidateQueries({ queryKey: keys.compress });
    }
  };

  // ---- what stands in place of the table -------------------------------------------------
  const sc = status?.scan;
  const scannedCount = sc ? sc.video.ready + sc.video.skipped + sc.video.unsupported + sc.image.ready + sc.image.skipped + sc.image.unsupported : 0;
  const neverScanned = !!sc && !sc.finished_at && !sc.scanning && scannedCount === 0;
  const qu = status?.queues[kind];
  const queueBusy = !!qu && (qu.queued > 0 || !!qu.current);
  const stillTesting = (ids: number[]) => {
    const pages = qc.getQueriesData<{ pages: CandidatePage[] }>({ queryKey: keys.compressList });
    return pages.some(([, d]) => d?.pages.some((p) => p.items.some((r) =>
      ids.includes(r.id) && (r.test?.status === "queued" || r.test?.status === "running"))));
  };
  const testing = useMemo(() => new Set(rows.filter((r) => r.test?.status === "queued" || r.test?.status === "running").map((r) => r.id)), [rows]);
  useEffect(() => {
    if (!note) return;
    if (note.until === "jobs" && qu && !queueBusy) setNote(null);
    if (note.tests && !list.isFetching && !note.tests.some((id) => testing.has(id))) setNote(null);
  }, [note, qu, queueBusy, list.isFetching, testing]);
  const imagesOff = !video && settings?.compress_images === false;
  const noImageTools = !video && !!caps && caps.state === "ready" && !caps.images.png && !caps.images.jpeg;
  let empty: ReactNode = null;
  if (noFolders) {
    empty = <p className="empty"><strong>Add your folders in Settings first.</strong><Link to="/settings" className="btn cmp-empty-act">Open Settings</Link></p>;
  } else if (imagesOff) {
    empty = <p className="empty"><strong>Image optimizing is switched off in Settings.</strong><Link to="/settings#compress" className="btn cmp-empty-act">Open Settings</Link></p>;
  } else if (noImageTools) {
    empty = <p className="empty"><strong>The image tools are not installed, so images can't be optimized.</strong></p>;
  } else if (list.isPending) {
    empty = <p className="empty">Loading…</p>;
  } else if (rows.length === 0 && neverScanned && !scanning) {
    empty = (
      <div className="empty">
        <strong>Nothing scanned yet.</strong>
        <p>Scan looks through your Movies, TV and Anime folders and lists what can be made smaller. It changes nothing.</p>
        <button type="button" className="btn-primary cmp-empty-act" onClick={scan}>Scan</button>
      </div>
    );
  } else if (rows.length === 0 && scanning) {
    empty = <p className="empty">Scanning… {plural(sc?.seen ?? 0, "file", "files")} seen</p>;
  } else if (rows.length === 0 && (query || filter !== "ready")) {
    empty = <p className="empty">No file matches.</p>;
  } else if (rows.length === 0 && queueBusy) {
    empty = (
      <div className="empty">
        <strong>No more files are ready.</strong>
        <p>The files you chose are in the queue; they show up under Done as each one is finished.</p>
        <button type="button" className="btn cmp-empty-act" onClick={() => setFilter("queued")}>Show the queue</button>
      </div>
    );
  } else if (rows.length === 0) {
    empty = (
      <div className="empty">
        <strong>Nothing to {video ? "compress" : "optimize"} here.</strong>
        <p>Everything is already efficient or was skipped; see Skipped for the reasons.</p>
        <button type="button" className="btn cmp-empty-act" onClick={() => setFilter("skipped")}>Show skipped files</button>
      </div>
    );
  }
  const blocked = noFolders || imagesOff || noImageTools;

  const rowH = narrow ? 72 : 56;
  // The thresholds of the check, from the first row that shows scores (the server's numbers).
  const needed = useMemo(() => {
    const r = rows.find((x) => resultLine(x)?.shows === "scores");
    return r ? (r.state === "done" ? r.job?.quality : r.test?.quality)?.needed ?? null : null;
  }, [rows]);
  const vmaf = video && !!caps?.vmaf;
  const tooMany = allMode || chosen.length > TEST_MAX;
  const runDisabled = nPicked === 0 || busy !== "" || (video && noEncoder);
  const summary = nPicked === 0 ? "No file selected" :
    `${nPicked} selected · ${formatSize(bytes)}${video && est > 0 ? ` · about ${formatSize(est)} smaller (rough guess)` : ""}`;

  return (
    <section className="cmp-main" aria-label={video ? "Videos that can be made smaller" : "Images that can be made smaller"}>
      <div className="cmp-toolbar">
        <button type="button" className="btn" disabled={scanning || blocked} onClick={scan}>
          {scanning ? `Scanning… ${plural(sc?.seen ?? 0, "file", "files")} seen` : "Scan"}
        </button>
        <div className="cmp-filters" role="group" aria-label="Show">
          {FILTERS.map((f) => (
            <button key={f.id} type="button" className="cmp-filter" aria-pressed={filter === f.id} onClick={() => setFilter(f.id)}>
              {f.label}
            </button>
          ))}
        </div>
        <label className="search cmp-search">
          <span className="sr-only">Search by file name or path</span>
          <input type="search" placeholder="Search name or path" value={q} onChange={(e) => setQ(e.target.value)} />
        </label>
        <select className="cmp-select" aria-label="Order" value={sort} onChange={(e) => setSort(e.target.value)}>
          {SORTS.filter((s) => video || (s.id !== "saving:desc" && s.id !== "bitrate:desc")).map((s) => <option key={s.id} value={s.id}>{s.label}</option>)}
        </select>
      </div>
      {scanError && <p className="error" role="alert">{scanError}</p>}

      {video && !blocked && (
        <div className="cmp-quality">
          <fieldset className="cmp-presets">
            <legend>Quality</legend>
            {PRESETS.map((p) => (
              <label key={p.id} className={preset === p.id ? "cmp-preset on" : "cmp-preset"}>
                <input type="radio" name="cmp-preset" value={p.id} checked={preset === p.id} onChange={() => setPreset(p.id)} />
                <span>
                  <span className="cmp-preset-name">{p.label}</span>
                  <span className="cmp-preset-line">{p.line}</span>
                </span>
              </label>
            ))}
          </fieldset>
          {av1 && (
            <label className="cmp-codec">
              <span className="cmp-codec-label">Video format</span>
              <select className="cmp-select" value={codec} onChange={(e) => setCodec(e.target.value as "hevc" | "av1")}>
                <option value="hevc">HEVC (plays almost everywhere)</option>
                <option value="av1">AV1 (smaller, slower, fewer devices play it)</option>
              </select>
            </label>
          )}
        </div>
      )}

      {!blocked && (
        <div className="cmp-bar">
          <span className="cmp-summary" role="status">{summary}</span>
          {video && (
            <button type="button" className="btn" disabled={chosen.length === 0 || tooMany || busy !== "" || noEncoder}
              aria-describedby={noEncoder ? "cmp-why" : tooMany && nPicked > 0 ? "cmp-test-max" : undefined} onClick={test}>
              {busy === "test" ? "Starting…" : "Test"}
            </button>
          )}
          <button type="button" className="btn-primary" disabled={runDisabled}
            aria-describedby={video && noEncoder ? "cmp-why" : previewOn ? "cmp-preview-hint" : undefined} onClick={askRun}>
            {busy === "run" ? "Working…" : w.verb}
          </button>
          <div className="cmp-bar-notes">
            {video && noEncoder && <span id="cmp-why" className="small error">{caps?.words}</span>}
            {video && tooMany && nPicked > 0 && <span id="cmp-test-max" className="small muted">Test takes up to {TEST_MAX} files at a time.</span>}
            {previewOn && <span id="cmp-preview-hint" className="small muted">Preview mode is on: you see the list first.</span>}
          </div>
        </div>
      )}
      {error && <p className="error" role="alert">{error}</p>}
      {note && <p className="note" role="status">{note.text}</p>}

      {empty ?? (
        <>
          {filter === "ready" && allLoadedPicked && !allMode && total > readyRows.length && (
            <p className="cmp-all">
              The {readyRows.length} files loaded so far are selected.{" "}
              <button type="button" className="link-btn" onClick={() => setAllMode(true)}>Select all {total} ready files</button>
            </p>
          )}
          {allMode && (
            <p className="cmp-all">
              All {total} ready files{query ? " that match the search" : ""} are selected.{" "}
              <button type="button" className="link-btn" onClick={clearPicked}>Clear the selection</button>
            </p>
          )}
          <div className={`table cmp-table ${kind}${vmaf ? " vmaf" : ""}`} role="table" onKeyDown={onRowsKey}
            aria-label={video ? "Videos" : "Images"} aria-rowcount={total + 1}
            style={{ ["--rows-h" as string]: `${rows.length * rowH}px` }}>
            <div className="cmp-head" role="row">
              <span role="columnheader" className="cmp-check">
                <input type="checkbox" aria-label="Select the files shown" disabled={readyRows.length === 0}
                  checked={allLoadedPicked}
                  ref={(el) => { if (el) el.indeterminate = chosen.length > 0 && !allLoadedPicked; }}
                  onChange={(e) => pickLoaded(e.target.checked)} />
              </span>
              {narrow ? <span role="columnheader">Select the files shown</span> : (
                <>
                  <span role="columnheader">Name</span>
                  {video && <span role="columnheader">Video</span>}
                  <span role="columnheader" className="right">Size</span>
                  {video && <span role="columnheader" className="right">Bitrate</span>}
                  {video && <span role="columnheader">Estimated saving</span>}
                  {vmaf && <span role="columnheader" className="right" title="A picture quality score from 0 to 100; above 95 is hard to tell from the original.">VMAF</span>}
                  <span role="columnheader">State</span>
                </>
              )}
            </div>
            <VirtualList count={rows.length} rowHeight={rowH} onNearEnd={more} activeIndex={active}
              render={(i) => (
                <Row r={rows[i]} index={i} narrow={narrow} vmaf={vmaf} picked={isPicked(rows[i])} busy={busy !== ""}
                  onToggle={(on) => { toggle(rows[i], on); anchor.current = i; }}
                  onRestore={() => setAsk({ type: "restore", row: rows[i] })} />
              )} />
          </div>
          <p className="muted small cmp-count" role="status">
            {total === rows.length ? plural(total, "file", "files") : `${rows.length} of ${total} files loaded; scroll for more`}
          </p>
          {needed && (
            <p className="muted small cmp-legend">
              SSIM says how alike the new picture and the original are, from 0 to 1 (1 is identical). A file replaces its
              original only with every frame in place and at least {needed.ssim} on average and {needed.ssim_min} on its
              worst frame.
            </p>
          )}
        </>
      )}

      {ask?.type === "run" && (
        <RunConfirm a={ask} kind={kind} previewOn={previewOn} onCancel={() => setAsk(null)} onConfirm={() => doRun(ask)} />
      )}
      {ask?.type === "restore" && (
        <ConfirmDialog title={`Restore the original of ${originalName(ask.row)}?`} confirm="Restore the original" cancel="Cancel"
          onCancel={() => setAsk(null)} onConfirm={() => doRestore(ask.row)}>
          {heldOriginal(ask.row) ? (
            <>
              <p>
                This file was not finished, and its original is not lost: it is whole in quarantine. Restore moves it back
                to where it was. Nothing is overwritten.
              </p>
              {ask.row.job?.error && <p className="muted">What happened: {ask.row.job.error}</p>}
            </>
          ) : (
            <p>The {newFileWord(kind)} file is removed and the original comes back from quarantine.</p>
          )}
        </ConfirmDialog>
      )}
    </section>
  );
}

function RunConfirm({ a, kind, previewOn, onCancel, onConfirm }: {
  a: Extract<Ask, { type: "run" }>; kind: CompressKind; previewOn: boolean;
  onCancel: () => void; onConfirm: () => void;
}) {
  // What the server previewed, not what is picked on the screen now.
  const quality = PRESETS.find((p) => p.id === a.preset)?.label ?? a.preset;
  const w = WORDS[kind];
  const one = a.n === 1;
  const what = plural(a.n, w.one, w.many);
  const deletes = a.keep === 0 && !previewOn;
  const days = plural(a.keep, "day", "days");
  let middle: ReactNode;
  if (kind === "video") {
    middle = deletes ? (
      <>The new file takes the original's name. The original is <strong>deleted</strong> as soon as the new file is checked. This can't be undone.</>
    ) : a.keep === -1 ? (
      <>The new file takes the original's name; the original moves to quarantine until you purge it, so you can restore it.</>
    ) : a.keep === 0 ? (
      <>The new file takes the original's name; the original moves to quarantine and stays there while preview mode is on, so you can restore it.</>
    ) : (
      <>The new file takes the original's name; the original moves to quarantine for {days}, so you can restore it.</>
    );
  } else {
    middle = deletes ? (
      <>{one ? "The original is" : "The originals are"} <strong>deleted</strong> as soon as {one ? "the new file" : "each new file"} is checked. This can't be undone.</>
    ) : a.keep === -1 ? (
      <>{one ? "The original moves" : "Originals move"} to quarantine until you purge {one ? "it" : "them"}.</>
    ) : a.keep === 0 ? (
      <>{one ? "The original moves" : "Originals move"} to quarantine and {one ? "stays" : "stay"} there while preview mode is on.</>
    ) : (
      <>{one ? "The original moves" : "Originals move"} to quarantine for {days}.</>
    );
  }
  return (
    <ConfirmDialog title={`${w.verb} ${what} (${formatSize(a.bytes)})?`} confirm={`${w.verb} ${what}`} cancel="Cancel"
      danger={deletes} onCancel={onCancel} onConfirm={onConfirm}>
      <p>
        {kind === "video"
          ? `${one ? "It is" : "Each one is"} re-encoded to ${a.codec === "av1" ? "AV1" : "HEVC"} (quality: ${quality}) and checked. `
          : `${one ? "It is" : "Each one is"} rewritten smaller with identical pixels and checked. `}
        {middle}
        {a.changes > 0 && (one ? " It becomes a .mkv file." : ` ${a.changes} of them ${a.changes === 1 ? "becomes a .mkv file" : "become .mkv files"}.`)}
      </p>
      {a.refused > 0 && (
        <p className="muted">{plural(a.refused, "selected file", "selected files")} can't be {kind === "video" ? "compressed" : "optimized"} any more and {a.refused === 1 ? "is" : "are"} left out.</p>
      )}
    </ConfirmDialog>
  );
}

function Row({ r, index, narrow, vmaf, picked, busy, onToggle, onRestore }: {
  r: CompressCandidate; index: number; narrow: boolean; vmaf: boolean; picked: boolean; busy: boolean;
  onToggle: (on: boolean) => void; onRestore: () => void;
}) {
  const video = r.kind === "video";
  const chip = stateChip(r);
  const est = estText(r);
  const held = heldOriginal(r);
  const canRestore = held || (r.state === "done" && r.job?.original === "quarantined" && r.job.op_id != null);
  // The line a worried user reads first, short enough to show whole in the name column; what
  // went wrong is in the tooltip and in the question Restore asks.
  const heldLine = "Original is safe in quarantine";
  const folder = r.path.slice(0, Math.max(0, r.path.length - r.name.length - 1));
  const becomes = r.container_changes && r.state !== "done" ? `becomes ${r.out_name.slice(r.out_name.lastIndexOf("."))}` : "";
  // The path is cut in the middle to the width there is: the last folder always shows.
  const cut = folder.lastIndexOf("/");
  const saved = r.state === "done" && r.job?.saved_pct != null ? `${r.job.saved_pct} % smaller` : "";
  const facts = [video ? [r.codec, r.resolution].filter(Boolean).join(" · ") : "", formatSize(r.size)];
  const check = (
    <span role="cell" className="cmp-check">
      <input type="checkbox" tabIndex={-1} aria-label={`Select ${r.name}`} checked={picked} disabled={r.state !== "ready"}
        onChange={(e) => onToggle(e.target.checked)} />
    </span>
  );
  const restore = canRestore && (
    <button type="button" className="btn cmp-restore" disabled={busy} onClick={onRestore} aria-label={`Restore the original of ${originalName(r)}`}>
      Restore
    </button>
  );
  const common = {
    id: `cmp-row-${r.id}`, role: "row", tabIndex: 0, "data-index": index, "aria-selected": r.state === "ready" ? picked : undefined,
    "aria-rowindex": index + 2,
  } as const;
  const result = resultLine(r, narrow);
  if (narrow) {
    if (result) {
      return (
        // Without a Restore button the sentence also takes the width under the chip.
        <div {...common} className={`cmp-row narrow wide${restore ? "" : " full"}${picked ? " picked" : ""}`}>
          {check}
          <span role="cell" className="row-name">
            <span className="name" title={r.path}>{r.name}</span>
            <span className="sub cmp-result" title={result.title}>{saved && video ? `${saved} · ` : ""}{result.text}</span>
          </span>
          <span role="cell" className="cmp-state">
            <span className={`chip chip-${chip.cls}`}>{chip.word}</span>
            {restore}
          </span>
        </div>
      );
    }
    const line2 = held ? heldLine : hasReason(r) ? r.reason! : [...facts, r.state === "done" ? (video ? saved : "") : est.text].filter(Boolean).join(" · ");
    return (
      <div {...common} className={picked ? "cmp-row narrow picked" : "cmp-row narrow"}>
        {check}
        <span role="cell" className="row-name">
          <span className="name" title={r.path}>{r.name}</span>
          <span className="sub cmp-path" title={hasReason(r) ? r.reason! : undefined}>
            {becomes && !held && !hasReason(r) && <span className="cmp-becomes">{becomes} ·&nbsp;</span>}
            <span className="cmp-line">{line2}</span>
          </span>
        </span>
        <span role="cell" className="cmp-state">
          <span className={`chip chip-${chip.cls}`}>{chip.word}</span>
          {restore}
        </span>
      </div>
    );
  }
  return (
    <div {...common} className={`cmp-row${picked ? " picked" : ""}${result ? " wide" : ""}`}>
      {check}
      <span role="cell" className="row-name">
        <span className="name" title={r.path}>{r.name}</span>
        {held ? <span className="sub cmp-held" title={r.reason ?? undefined}>{heldLine}</span> :
          result ? <span className="sub cmp-result" title={result.title}>{result.text}</span> : (
          <span className="sub cmp-path" title={r.path}>
            {becomes && <span className="cmp-becomes">{becomes} ·&nbsp;</span>}
            <span className="cmp-path-head">{folder.slice(0, cut)}</span>
            <span className="cmp-path-tail"><bdi dir="ltr">{folder.slice(cut)}</bdi></span>
          </span>
        )}
      </span>
      {video && <span role="cell" className="cmp-cell">{facts[0]}</span>}
      <span role="cell" className="cmp-cell right">{formatSize(r.size)}</span>
      {video && <span role="cell" className="cmp-cell right">{formatBitrate(r.bitrate)}</span>}
      {video && <span role="cell" className="cmp-cell" title={r.state === "done" ? undefined : est.title}>{r.state === "done" ? saved : est.text}</span>}
      {vmaf && <span role="cell" className="cmp-cell right">{r.test?.vmaf != null ? r.test.vmaf.toFixed(1) : ""}</span>}
      <span role="cell" className="cmp-state">
        <span className={`chip chip-${chip.cls}`}>{chip.word}</span>
        {restore}
      </span>
    </div>
  );
}

// ---------------------------------------------------------------------------------------------
// Queue card (right column)

/** Text for the polite live region: changes at most every `ms` (plan §7.2: every 10 s). */
function useSlowText(text: string, ms: number): string {
  const [shown, setShown] = useState(text);
  const latest = useRef(text);
  const last = useRef(0);
  latest.current = text;
  useEffect(() => {
    const wait = Math.max(0, last.current + ms - Date.now());
    const t = window.setTimeout(() => {
      last.current = Date.now();
      setShown(latest.current);
    }, wait);
    return () => window.clearTimeout(t);
  }, [text, ms]);
  return shown;
}

function QueueCard({ kind, queue }: { kind: CompressKind; queue: CompressQueue | undefined }) {
  const qc = useQueryClient();
  const w = WORDS[kind];
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [asking, setAsking] = useState(false);
  const queued = queue?.queued ?? 0;
  const cur = queue?.current ?? null;
  const next = useQuery({
    queryKey: [...keys.compressQueue, kind, queued],
    queryFn: () => api<{ total: number; items: CompressJob[] }>(
      `/compress/jobs?kind=${kind}&status=queued&limit=5&offset=${Math.max(0, queued - 5)}`),
    enabled: queued > 0,
    placeholderData: keepPreviousData,
  });
  // The list is newest first; the next file to run is the oldest.
  const upNext = queued > 0 ? [...(next.data?.items ?? [])].reverse() : [];

  const act = async (what: "pause" | "resume" | "cancel") => {
    setBusy(true);
    setError(null);
    try {
      await post(`/compress/${what}`, { kind });
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
      setAsking(false);
      qc.invalidateQueries({ queryKey: keys.compress });
    }
  };

  const state = queue?.state ?? "idle";
  // Preview mode was switched on while files were queued: nothing starts until the user says so.
  const held = queue?.paused_reason === "preview";
  const at = (queue?.run_done ?? 0) + (queue?.run_failed ?? 0) + 1;
  const pct = Math.max(0, Math.min(100, Math.round((cur?.progress ?? 0) * 100)));
  const working = !!cur;
  let line: string;
  if (state === "pausing") line = "Pausing after this file";
  else if (state === "paused" && held) line = `Waiting for your say-so · ${plural(queued, "file", "files")}`;
  else if (state === "paused") line = queued > 0 || working ? `Paused · ${plural(queued, "file", "files")} waiting` : "Paused";
  else if (state === "waiting") line = queue?.words || "Waiting for the time window";
  else if (working) line = `${w.doing} ${at} of ${at + queued}`;
  else if (queued > 0) line = `${plural(queued, "file", "files")} waiting`;
  else line = `Nothing is queued. Select files and press ${w.verb}.`;
  const step = cur?.status === "verifying" ? "Checking the new file" : cur?.status === "swapping" ? "Putting the new file in place" : "";
  const speed = cur ? [step, cur.fps ? `${Math.round(cur.fps)} fps` : "", cur.eta_seconds ? `about ${formatEta(cur.eta_seconds)} left` : ""].filter(Boolean).join(" · ") : "";
  const live = useSlowText(cur ? `${line}. ${cur.name}: ${pct} %${speed ? `, ${speed}` : ""}` : line, 10000);
  const done = (queue?.run_done ?? 0) + (queue?.run_failed ?? 0);
  const why = held
    ? queue?.words || `Preview mode is on, so ${plural(queued, "queued file waits", "queued files wait")} for your say-so. Press Resume to let them run, or Cancel.`
    : queue?.words && (queue.paused_reason === "disk_full" || queue.paused_reason === "restart") ? queue.words : "";
  const canPause = state === "running" || state === "waiting" || (state === "idle" && queued > 0);
  const canResume = state === "paused" || state === "pausing";
  const canCancel = working || queued > 0;

  return (
    <section className="cmp-card" aria-labelledby="h-queue">
      <h2 id="h-queue">Queue</h2>
      <p className="cmp-queue-line">{line}</p>
      <p className="sr-only" aria-live="polite">{live}</p>
      {why && <p className="cmp-warn">{why}</p>}
      {cur && (
        <div className="cmp-current">
          <span className="name" title={cur.path}>{cur.name}</span>
          <div className="progress-bar" role="progressbar" aria-label={`${w.doing} ${cur.name}`}
            aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct}>
            <div style={{ width: `${pct}%` }} />
          </div>
          <span className="muted small">{[`${pct} %`, speed].filter(Boolean).join(" · ")}</span>
        </div>
      )}
      {!working && state === "idle" && queued === 0 && done > 0 && (
        <p className="muted small">
          Last run: {queue?.run_done ?? 0} done{queue?.run_failed ? `, ${queue.run_failed} not done (see Skipped for the reasons)` : ""}.
        </p>
      )}
      {(canPause || canResume || canCancel) && (
        <div className="cmp-actions">
          {canResume ? (
            <button type="button" className="btn" disabled={busy} onClick={() => act("resume")}>Resume</button>
          ) : (
            <button type="button" className="btn" disabled={busy || !canPause} onClick={() => act("pause")}>Pause</button>
          )}
          <button type="button" className="btn" disabled={busy || !canCancel} onClick={() => setAsking(true)}>Cancel</button>
        </div>
      )}
      {error && <p className="error" role="alert">{error}</p>}
      {upNext.length > 0 && (
        <div className="cmp-next">
          <h3>Next</h3>
          <ul>
            {upNext.map((j) => <li key={j.id} title={j.path}>{j.name}</li>)}
          </ul>
          {queued > upNext.length && <p className="muted small">and {queued - upNext.length} more</p>}
        </div>
      )}
      {asking && (
        <ConfirmDialog title={working ? w.stop : "Empty the queue?"} confirm="Stop" cancel="Keep going" busy={busy}
          onCancel={() => setAsking(false)} onConfirm={() => act("cancel")}>
          <p>
            {working ? "The file in progress is left as it was" : "No file is in progress"}
            {queued > 0 ? `, and ${plural(queued, "waiting file leaves", "waiting files leave")} the queue.` : "."}
            {" "}Files that are already done stay done.
          </p>
        </ConfirmDialog>
      )}
    </section>
  );
}

// ---------------------------------------------------------------------------------------------
// Totals card (right column)

function TotalsCard({ kind, status, previewOn }: { kind: CompressKind; status: CompressStatus | undefined; previewOn: boolean }) {
  const qc = useQueryClient();
  const run = useSaySo();
  // What the server would really clear now (plan §5.10): the confirmation states these numbers,
  // not the count of everything in quarantine. `held` originals are refused and stay.
  const [asking, setAsking] = useState<{ n: number; bytes: number; held: number; why: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const t = status?.totals[kind];
  const keep = status?.keep_originals_days ?? 7;
  const w = WORDS[kind];

  // The button stays enabled while the server is asked, so the question that follows can give
  // the focus back to it.
  const looking = useRef(false);
  const askPurge = async () => {
    if (looking.current) return;
    looking.current = true;
    setError(null);
    setNote(null);
    try {
      const p = await post<CompressPreview>("/compress/purge?preview=true", { kind });
      const refused = p.ops.filter((o) => o.will === "refused");
      const why = refused.find((o) => o.reason)?.reason ?? "";
      if (p.count === 0) {
        setError(`No original can be cleared now.${why ? ` ${why}` : ""}`);
      } else {
        setAsking({ n: p.count, bytes: p.bytes, held: p.refused_count, why });
      }
    } catch (e) {
      setError(message(e));
    } finally {
      looking.current = false;
    }
  };

  const purge = async () => {
    setAsking(null);
    setBusy(true);
    setError(null);
    setNote(null);
    try {
      const r = await run<{ deleted: number; failed: number; bytes: number }>("/compress/purge", { kind });
      if (r) {
        setNote(`Deleted ${plural(r.deleted, "original", "originals")} from quarantine, ${formatSize(r.bytes)} freed.` +
          (r.failed ? ` ${plural(r.failed, "file", "files")} could not be deleted.` : ""));
      }
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
      qc.invalidateQueries({ queryKey: keys.compress });
    }
  };

  const when = status?.next_purge_at ? new Date(status.next_purge_at).toLocaleDateString(undefined, { day: "numeric", month: "long", year: "numeric" }) : "";
  return (
    <section className="cmp-card" aria-labelledby="h-totals">
      <h2 id="h-totals">Totals: {w.many}</h2>
      {!t ? <p className="muted">Loading…</p> : (
        <>
          <dl className="cmp-totals">
            <div>
              <dt>Saved so far</dt>
              <dd><strong>{formatSize(t.saved_bytes)}</strong> <span className="muted">({plural(t.done, w.one, w.many)})</span></dd>
            </div>
            <div>
              <dt>Reclaimable</dt>
              <dd>
                {t.reclaimable_files === 0 ? (t.held_files > 0 ? "Nothing that can be cleared now." : "Nothing in quarantine.") : (
                  <>
                    <strong>{formatSize(t.reclaimable_bytes)}</strong> in quarantine ({plural(t.reclaimable_files, "original", "originals")}).
                    {when && !previewOn && keep >= 0 ? ` Freed on ${when}, or now.` : ""}
                  </>
                )}
                {t.held_files > 0 && (
                  <span className="held-note"> {plural(t.held_files, "other original waits", "other originals wait")} in quarantine ({formatSize(t.held_bytes)}) and {t.held_files === 1 ? "is" : "are"} not cleared: {t.held_files === 1 ? "its file was" : "their files were"} not finished, or the new file is gone or changed. Restore from History.</span>
                )}
              </dd>
            </div>
            <div>
              <dt>Reclaimed</dt>
              <dd><strong>{formatSize(t.reclaimed_bytes)}</strong> <span className="muted">({plural(t.reclaimed_files, "original", "originals")} cleared)</span></dd>
            </div>
          </dl>
          {previewOn ? (
            <p className="muted small">Originals are not cleared automatically while preview mode is on.</p>
          ) : keep === -1 ? (
            <p className="muted small">Originals stay until you purge them.</p>
          ) : keep === 0 ? (
            <p className="muted small">Originals are deleted as soon as each new file is checked.</p>
          ) : null}
          {t.reclaimable_files > 0 && (
            <button type="button" className="btn" disabled={busy} onClick={askPurge}>
              {busy ? "Working…" : "Purge now"}
            </button>
          )}
          {error && <p className="error" role="alert">{error}</p>}
          {note && <p className="note" role="status">{note}</p>}
          <Link to="/history?kind=compress" className="cmp-link">See these changes in History</Link>
          {asking && (
            <ConfirmDialog danger title={`Delete ${plural(asking.n, "original", "originals")} from quarantine (${formatSize(asking.bytes)})?`}
              confirm={`Delete ${plural(asking.n, "original", "originals")}`} cancel={asking.n === 1 ? "Keep it" : "Keep them"}
              onCancel={() => setAsking(null)} onConfirm={purge}>
              <p>After this the {newFileWord(kind)} {asking.n === 1 ? "file" : "files"} can't be turned back into the {asking.n === 1 ? "original" : "originals"}.</p>
              {asking.held > 0 && (
                <p className="muted">
                  {plural(asking.held, "other original is", "other originals are")} not deleted. {asking.why}
                </p>
              )}
            </ConfirmDialog>
          )}
        </>
      )}
    </section>
  );
}
