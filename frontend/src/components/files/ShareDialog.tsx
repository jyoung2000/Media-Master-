import { useEffect, useId, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, post } from "../../lib/api";
import { BackgroundPicker } from "./BackgroundPicker";
import "../../styles_share.css";

/** The watch page and its direct MP4 share one token, expiry and revocation. */
export interface ShareMeta {
  matched: boolean;
  type: string | null;
  title: string | null;
  line: string | null;
  plot: string;
  link: string | null;
  card: boolean;
  poster: string | null;
}

export type ShareColors = Record<"movie" | "tv" | "anime" | "other", string>;

export interface ShareLink {
  category: keyof ShareColors;
  accent: string;
  accent_ink: string;
  accent_revision?: number;
  token: string;
  kind: "video" | "audio" | "image" | "series";
  title: string;
  status: "queued" | "processing" | "ready" | "error" | "gone";
  progress: number;
  error: string | null;
  mode: string | null;
  duration: number | null;
  size: number | null;
  views: number;
  created_at: number;
  expires_at: number | null;
  permanent: boolean;
  expired: boolean;
  src_path: string;
  url: string;
  discord_url?: string | null;
  discord_error?: string | null;
  thumb: string | null;
  meta: ShareMeta | null;
  options: { background_at?: number; background_auto?: boolean; background_version?: number; quality?: string; allow_download?: boolean; count?: number; ready?: number; failed?: number };
  reused?: boolean;
}

export interface ShareList extends ShareSettings {
  shares: ShareLink[];
}

export interface ShareSettings {
  accents: ShareColors;
  default_accents: ShareColors;
  base_url: string;
  public_url: string;
  port: number;
  listening: boolean;
  https: boolean;
}

interface Track { index: number; codec: string | null; lang: string | null; title: string | null; channels?: number; bitmap?: boolean; forced?: boolean; default?: boolean }
function preferredAudio(audio: Track[]) {
  const main = audio.filter(t => !/commentary|descriptive/i.test(t.title || ""));
  const english = main.filter(t => /^(en|eng|english)(-|$)/i.test(t.lang || "") ||
    ((!t.lang || t.lang === "und") && /english/i.test(t.title || "")));
  const pool = english.length ? english : main.length ? main : audio;
  return (pool.find(t => t.default) || pool[0]).index;
}
interface Probe { kind: "video" | "audio" | "image" | "series"; name: string; title: string; size: number; duration?: number; width?: number; height?: number; vcodec?: string | null; hdr?: boolean; audio: Track[]; subs: Track[] }

export const shareKeys = { all: ["shares"] as const, file: (id: string) => ["shares", "file", id] as const };

const EXPIRY: [number, string][] = [[0, "Never (permanent link)"], [24, "1 day"], [168, "7 days"], [720, "30 days"]];
const QUALITY: [string, string][] = [["original", "Original"], ["1080", "1080p"], ["720", "720p"], ["480", "480p"]];

export async function copyText(text: string): Promise<boolean> {
  try { await navigator.clipboard.writeText(text); return true; } catch { /* fall back */ }
  const ta = document.createElement("textarea");
  ta.value = text; ta.style.position = "fixed"; ta.style.opacity = "0";
  document.body.appendChild(ta); ta.select();
  let ok = false;
  try { ok = document.execCommand("copy"); } catch { ok = false; }
  ta.remove();
  return ok;
}

export function expiryText(s: ShareLink): string {
  if (s.permanent) return "Never expires";
  if (s.expired) return "Expired";
  const h = ((s.expires_at ?? 0) * 1000 - Date.now()) / 3600000;
  return "Expires in " + (h < 1 ? `${Math.max(1, Math.ceil(h * 60))} min` : h < 48 ? `${Math.round(h)} h` : `${Math.round(h / 24)} days`);
}

export function statusText(s: ShareLink): string {
  if (s.expired) return "Expired";
  if (s.status === "ready" && s.kind === "video" && !s.discord_url && !s.discord_error) return "Preparing Discord…";
  if (s.status === "ready") return s.options.failed ? "Partially ready" : "Ready";
  if (s.status === "error") return "Could not be prepared";
  if (s.status === "gone") return "File not in the library right now";
  if (s.status === "queued") return "Waiting to be prepared";
  return `Preparing… ${Math.round((s.progress || 0) * 100)}%`;
}

function trackLabel(t: Track, i: number): string {
  const bits = [t.lang?.toUpperCase(), t.title, t.codec, t.channels ? `${t.channels}ch` : null, t.forced ? "forced" : null].filter(Boolean);
  return `${i + 1}. ${bits.join(" · ") || "Track"}`;
}

/** One link: its state, the link itself, Copy / Open / Delete, and its movie/show info. */
export function ShareItem({ s, onChanged, compact }: { s: ShareLink; onChanged: () => void; compact?: boolean }) {
  const [note, setNote] = useState<string | null>(null);
  const [metaId, setMetaId] = useState("");
  const [retry, setRetry] = useState<number | null>(null);
  const [picking, setPicking] = useState(false);
  const version = Math.max(retry ?? 0, s.options.background_version ?? 0, s.accent_revision ?? 0);
  const suffix = version ? "?watch=" + version : "";
  const watchLink = s.url + suffix;
  const link = s.discord_url ? s.discord_url + suffix : watchLink;
  const [busy, setBusy] = useState(false);
  const ready = s.status === "ready" && !s.expired;
  const preparing = ready && s.kind === "video" && !s.discord_url && !s.discord_error;
  const act = async (fn: () => Promise<unknown>, done?: string) => {
    setBusy(true); setNote(null);
    try { await fn(); if (done) setNote(done); onChanged(); }
    catch (e) { setNote((e as Error).message); }
    finally { setBusy(false); }
  };
  return (
    <li className={`share-item${compact ? " compact" : ""}`} data-category={s.category}
      style={{ "--share-color": s.accent, "--share-ink": s.accent_ink } as React.CSSProperties}>
      <div className="share-head">
        {s.thumb ? <img loading="lazy" className="share-thumb" src={s.thumb} alt="" /> : <div className="share-thumb empty" aria-hidden="true" />}
        <div className="share-txt">
          <div className="share-title" title={s.src_path}>{s.title}</div>
          <div className="muted small">
            <span className={`share-state st-${s.status}`}>{statusText(s)}</span>
            {" · "}{expiryText(s)}{" · "}{s.views} {s.views === 1 ? "view" : "views"}
            {s.kind === "series" ? ` · ${s.options.ready ?? 0} of ${s.options.count} videos ready` : ` · ${s.kind}`}
            {compact && <> · Created <time dateTime={new Date(s.created_at * 1000).toISOString()}>{new Date(s.created_at * 1000).toLocaleString()}</time></>}
          </div>
          {s.meta?.matched && <div className="small share-meta-line">{s.meta.line}</div>}
          {!!s.options.failed && <div className="small error">{s.options.failed} unavailable</div>}
          {s.error && s.status !== "ready" && <div className="small error">{s.error}</div>}
          {compact && <div className="muted small share-path" title={s.src_path}>{s.src_path}</div>}
        </div>
      </div>
      {(s.status === "queued" || s.status === "processing") && (
        <div className="progress-bar" aria-hidden="true"><div style={{ width: `${Math.round((s.progress || 0) * 100)}%` }} /></div>
      )}
      {s.kind === "video" && !ready && !s.expired && (s.status === "queued" || s.status === "processing") && (
        <p className="muted small">Wait for Ready before sharing. Discord may cache an unfinished page.</p>
      )}
      <div className="share-link-row">
        {!s.expired && (s.kind !== "video" || (ready && !preparing)) && <>
          <input readOnly value={link} aria-label={s.kind === "video" ? "Watch link" : "Share link"} onFocus={(e) => e.currentTarget.select()} />
          <button type="button" className="btn" disabled={busy} onClick={() => void copyText(link).then((ok) => setNote(ok ? "Link copied." : "Copy it from the box."))}>Copy</button>
          {s.discord_url && <button type="button" className="btn" disabled={busy} onClick={() => void copyText(watchLink).then(ok => setNote(ok ? "Watch link copied." : watchLink))}>Copy watch link</button>}
          {s.discord_url && <button type="button" className="btn" disabled={busy} onClick={() => { setRetry(Date.now()); setNote("Fresh link ready. Copy it into a new message."); }}>Refresh link</button>}
        </>}
        {ready && s.kind === "video" && !!s.duration && (
          <button type="button" className="btn" aria-expanded={picking} disabled={busy}
            onClick={() => { setPicking(!picking); setNote(null); }}>Background</button>
        )}
        {!s.expired && <a className="btn" href={watchLink} target="_blank" rel="noopener noreferrer">Open</a>}
        {!s.expired && (s.status === "error" || (ready && !!s.options.failed)) && <button type="button" className="btn" disabled={busy} onClick={() => void act(() => post(`/shares/${s.token}/retry`))}>Try again</button>}
        {!s.permanent && !s.expired && <button type="button" className="btn" disabled={busy} onClick={() => void act(() => api(`/shares/${s.token}`, { method: "PATCH", body: JSON.stringify({ expires_hours: 0 }) }), "This link never expires now.")}>Make permanent</button>}
        <button type="button" className="btn danger" disabled={busy} onClick={() => { if (window.confirm("Remove this shared link? Access ends for everyone with the link. Your files stay in place.")) void act(() => api(`/shares/${s.token}`, { method: "DELETE" })); }}>Remove</button>
      </div>
      {picking && ready && (
        <BackgroundPicker share={s} onCancel={() => setPicking(false)} onSaved={revision => {
          setPicking(false);
          setRetry(revision);
          setNote("Background saved. Copy a fresh link to update the Discord card.");
          onChanged();
        }} />
      )}
      {ready && s.kind === "video" && (!compact || preparing || s.discord_error) && (
        <p className="muted small">
          {s.discord_error || (preparing ? "Preparing full-length Discord playback. You can open the browser player now."
            : "Copy gives you the MP4. Copy watch link opens the browser player. Both include the same Discord card. Refresh link if a previous post shows an old thumbnail.")}
        </p>
      )}
      {!compact && ready && s.kind === "video" && (
        <div className="share-meta">
          {s.meta?.matched ? (
            <div className="share-meta-box">
              {s.meta.poster && <img src={s.meta.poster} alt="" className="share-poster" />}
              <div>
                <div className="strong">{s.meta.title}</div>
                {s.meta.plot && <p className="small muted share-plot">{s.meta.plot}</p>}
                {s.meta.link && <a className="small" href={s.meta.link} target="_blank" rel="noopener noreferrer">IMDb / TMDB page</a>}
              </div>
            </div>
          ) : (
            <p className="muted small">No movie or show info was found for this file.</p>
          )}
          <form className="share-rematch" onSubmit={(e) => { e.preventDefault(); void act(() => post(`/shares/${s.token}/meta`, { meta_id: metaId.trim() || null, enabled: true }), "Info looked up again."); }}>
            <input value={metaId} onChange={(e) => setMetaId(e.target.value)} placeholder="Wrong info? Paste an IMDb or TMDB link" aria-label="IMDb or TMDB link" />
            <button type="submit" className="btn" disabled={busy}>Look up</button>
          </form>
        </div>
      )}
      {note && <p className="small share-note" role="status">{note}</p>}
    </li>
  );
}

/** The public address: where people open links. Saved in Settings; shown in the dialog and the card. */
export function ShareAddress({ data, onSaved }: { data: ShareSettings; onSaved: () => void }) {
  const [edit, setEdit] = useState(false);
  const [v, setV] = useState(data.base_url);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => setV(data.base_url), [data.base_url]);
  const save = async () => {
    setErr(null);
    try { await api("/shares-settings", { method: "PUT", body: JSON.stringify({ base_url: v }) }); setEdit(false); onSaved(); }
    catch (e) { setErr((e as Error).message); }
  };
  return (
    <div className="share-address">
      {!edit ? (
        <p className="small">
          Links start with <code>{data.public_url}</code>{" "}
          <button type="button" className="linkish" onClick={() => setEdit(true)}>Change</button>
          {!data.base_url && <span className="mm-warn-inline"> Set your public address (for example a Cloudflare tunnel) so people outside your home can open links.</span>}
          {data.base_url && !data.https && <span className="mm-warn-inline"> Set a public HTTPS address for Discord embeds.</span>}
          {!data.listening && data.port > 0 && <span className="error"> The share server is not running on port {data.port}.</span>}
        </p>
      ) : (
        <div className="share-link-row">
          <input value={v} onChange={(e) => setV(e.target.value)} placeholder="https://share.example.com" aria-label="Public address" autoFocus />
          <button type="button" className="btn-primary" onClick={() => void save()}>Save</button>
          <button type="button" className="btn" onClick={() => { setEdit(false); setV(data.base_url); }}>Cancel</button>
        </div>
      )}
      {edit && <p className="muted small">Point your tunnel or reverse proxy at port {data.port} of this server. Never expose mediaMaster&apos;s own port.</p>}
      {err && <p className="error small">{err}</p>}
    </div>
  );
}

/** Share dialog: opened from a file's menu (Share…). */
export function ShareDialog({ folder = false, fileId, path, name, onClose, onDone }: {
  folder?: boolean;
  fileId: number | null; path: string; name: string; onClose: () => void; onDone: (text: string) => void;
}) {
  const qc = useQueryClient();
  const titleId = useId();
  const box = useRef<HTMLDivElement>(null);
  const q = fileId != null ? `file_id=${fileId}` : `path=${encodeURIComponent(path)}`;
  const key = shareKeys.file(fileId != null ? String(fileId) : path);
  const probeOptions = { queryKey: ["share-probe", q, path], queryFn: () => api<Probe>(`/shares/probe?${q}`), retry: false };
  const listOptions = { queryKey: key, queryFn: () => api<ShareList>(`/shares?${q}`) };
  const probe = useQuery({ ...probeOptions, enabled: !folder });
  const list = useQuery(listOptions);
  const p: Probe | undefined = folder ? { kind: "series", name, title: name, size: 0, audio: [], subs: [] } : probe.data;
  const mine = list.data?.shares ?? [];
  const [expiry, setExpiry] = useState(0);
  const [quality, setQuality] = useState("1080");
  const [audio, setAudio] = useState<string>("");
  const [sub, setSub] = useState<string>("");
  const [download, setDownload] = useState(false);
  const [info, setInfo] = useState(true);
  const [title, setTitle] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const autoStarted = useRef<string | null>(null);

  useEffect(() => {
    const opener = document.activeElement as HTMLElement | null;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    document.addEventListener("keydown", onKey);
    return () => { document.removeEventListener("keydown", onKey); opener?.focus?.(); };
  }, [onClose]);
  useEffect(() => {
    const file = probe.data;
    if (!file || folder) return;
    setAudio(file.audio.length > 1 ? String(preferredAudio(file.audio)) : "");
  }, [probe.data, folder]);

  const refresh = () => { qc.invalidateQueries({ queryKey: shareKeys.all }); };
  const autoKey = String(fileId ?? path);
  const defaultAudioIndex = (item = p): number | null => {
    if (!item || item.audio.length < 2) return null;
    return preferredAudio(item.audio);
  };

  // Start on open, including when the dialog closes before probing finishes.
  // The same query promises populate the form. Folder links always require an explicit click.
  useEffect(() => {
    if (folder || autoStarted.current === autoKey) return;
    autoStarted.current = autoKey;
    setBusy(true);
    void Promise.all([qc.fetchQuery(probeOptions), qc.fetchQuery(listOptions)]).then(async ([item, existing]) => {
      if (item.kind !== "video" || existing.shares.some(s =>
        !s.expired && ["queued", "processing", "ready"].includes(s.status))) return;
      setMsg("Preparing the video link…");
      const s = await post<ShareLink>("/shares", {
        ...(fileId != null ? { file_id: fileId } : { path }),
        expires_hours: 0, quality: "1080", title: null, audio_index: defaultAudioIndex(item),
        sub_index: null, allow_download: false, metadata: true, reuse: true,
      });
      refresh();
      setMsg(s.status === "ready" ? null : "Preparing the video link…");
    }).catch((e) => { setMsg((e as Error).message); }).finally(() => setBusy(false));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [folder, autoKey]);

  useEffect(() => {
    const ready = (list.data?.shares ?? []).some((s) => !s.expired && s.status === "ready");
    if (ready) setMsg((m) => (m === "Preparing the video link…" ? null : m));
  }, [list.data]);

  const create = async (watch: boolean) => {
    // Open the tab inside the click so the browser allows it, then send it to the link.
    const tab = watch ? window.open("", "_blank") : null;
    if (tab) { try { tab.document.title = "Opening…"; tab.document.body.textContent = "Preparing your link…"; } catch { /* cross-origin */ } }
    setBusy(true); setMsg(null);
    try {
      const s = await post<ShareLink>(folder ? "/shares/series" : "/shares", folder ? {
        path, expires_hours: expiry, quality, title: title?.trim() || name,
      } : {
        ...(fileId != null ? { file_id: fileId } : { path }),
        expires_hours: expiry, quality,
        title: title?.trim() || null,
        audio_index: audio === "" ? defaultAudioIndex() : Number(audio),
        sub_index: sub === "" ? null : Number(sub),
        allow_download: download, metadata: info, reuse: watch || !mine.length,
      });
      refresh();
      if (tab) { tab.opener = null; tab.location.href = s.url; }
      if (!watch && s.kind === "video") {
        setMsg(null);
        onDone(s.status === "ready" ? "Video ready. Copy the link below." : "Video share created. Copy it when it shows Ready.");
        return;
      }
      const ok = watch ? true : await copyText(s.url);
      setMsg(watch ? "Opened in a new tab. It plays as soon as it is ready."
        : `${s.reused ? "This file already had this link" : "Link made"}${ok ? " and copied" : ""}: ${s.url}`);
      onDone(watch ? `Opened the link for ${name}.` : `Share link ${ok ? "copied" : "made"} for ${name}.`);
    } catch (e) {
      tab?.close();
      setMsg((e as Error).message);
    } finally { setBusy(false); }
  };

  const isVideo = p?.kind === "video";
  return (
    <div className="dialog-wrap" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="dialog share-dialog" role="dialog" aria-modal="true" aria-labelledby={titleId} ref={box}>
        <div className="share-top">
          <h2 id={titleId}>{folder ? "Share series" : "Share"} “{name}”</h2>
          <button type="button" className="btn share-close" aria-label="Close share dialog" onClick={onClose}>×</button>
        </div>
        <p className="muted small">
          {folder ? "Share the current videos in this folder and its subfolders as one playlist. Anyone with the link can watch them in order. New files stay private."
            : "Video links start preparing automatically. Wait for Ready before posting to Discord."}
          {" "}You can close this window. Track progress in <Link to="/shares">Shared Links</Link>.
        </p>
        {list.data && <ShareAddress data={list.data} onSaved={refresh} />}

        {mine.length > 0 && (
          <section aria-label="Existing links">
            <h3 className="share-h3">Existing links</h3>
            <ul className="share-list">{mine.map((s) => <ShareItem key={s.token} s={s} onChanged={refresh} />)}</ul>
          </section>
        )}

        <section aria-label="New link" className="share-form">
          <h3 className="share-h3">{mine.length ? "Another link" : "New link"}</h3>
          {!folder && probe.isPending && <p className="muted small">Reading the file…</p>}
          {!folder && probe.isError && <p className="error small" role="alert">{(probe.error as Error).message}</p>}
          {p && (
            <>
              <p className="muted small">
                {folder ? "Series · Autoplay between episodes" : p.kind === "video" ? `${p.width}×${p.height}${p.vcodec ? ` · ${p.vcodec}` : ""}${p.hdr ? " · HDR" : ""}` : p.kind === "audio" ? "Audio" : "Picture"}
                {p.duration ? ` · ${Math.floor(p.duration / 60)} min` : ""}
              </p>
              <label>Title <input value={title ?? p.title} maxLength={200} onChange={(e) => setTitle(e.target.value)} /></label>
              <div className="share-grid">
                <label>Expires
                  <select value={expiry} onChange={(e) => setExpiry(Number(e.target.value))}>
                    {EXPIRY.map(([h, l]) => <option key={h} value={h}>{l}</option>)}
                  </select>
                </label>
                {(isVideo || folder) && (
                  <label>Quality
                    <select value={quality} onChange={(e) => setQuality(e.target.value)}>
                      {QUALITY.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
                    </select>
                  </label>
                )}
                {p.audio.length > 1 && (
                  <label>Audio track
                    <select value={audio} onChange={(e) => setAudio(e.target.value)}>
                      {p.audio.map((t, i) => <option key={t.index} value={t.index}>{trackLabel(t, i)}</option>)}
                    </select>
                  </label>
                )}
                {isVideo && p.subs.length > 0 && (
                  <label>Subtitles (burned in)
                    <select value={sub} onChange={(e) => setSub(e.target.value)}>
                      <option value="">None</option>
                      {p.subs.map((t, i) => <option key={t.index} value={t.index}>{trackLabel(t, i)}</option>)}
                    </select>
                  </label>
                )}
              </div>
              {isVideo && <label className="check"><input type="checkbox" checked={info} onChange={(e) => setInfo(e.target.checked)} /> Show the movie or show info (poster, rating, plot)</label>}
              {!folder && <label className="check"><input type="checkbox" checked={download} onChange={(e) => setDownload(e.target.checked)} /> Let people download the original file</label>}
            </>
          )}
        </section>

        {msg && <p className="small share-note" role="status">{msg}</p>}
        <div className="dialog-actions">
          <button type="button" className="btn" onClick={onClose}>Close</button>
          <button type="button" className="btn" disabled={busy || !p} onClick={() => void create(true)}>Watch in a new tab</button>
          <button type="button" className="btn-primary" disabled={busy || !p} onClick={() => void create(false)}>
            {busy ? (isVideo && autoStarted.current === autoKey ? "Preparing the video link…" : "Making the link…") : folder ? "Create and copy series link" : isVideo ? "Prepare another video link" : expiry === 0 ? "Copy permanent link" : "Copy link"}
          </button>
        </div>
      </div>
    </div>
  );
}
