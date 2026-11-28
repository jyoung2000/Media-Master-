import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  api,
  keys,
  post,
  type LastResult,
  type MediaServer,
  type RoutingRule,
  type RoutingView,
  type WebhookView,
} from "../lib/api";
import { useCard, type CardReg } from "../lib/saveRegistry";
import { FolderPicker } from "./FoldersCard";

/** Phase 6 Settings cards in the UI_SPEC §4 card style: Routing (SPEC §6.3), Media servers
 * and Webhook (SPEC §4.7). All three save with the page's one "Save changes". */

const CATEGORY_LABEL: Record<string, string> = { movie: "Movies", tv: "TV", anime: "Anime" };

const blankRule = (): RoutingRule => ({
  name: "", enabled: true, category: "movie", path: "", anime: null, kids: false, uhd: false,
  audio_in: [], audio_not_in: [], collection: false,
});

const langText = (v: string[]) => v.join(", ");
const langList = (v: string) => v.split(/[,\s]+/).map((x) => x.trim()).filter(Boolean);

function Switch(props: { on: boolean; label: string; onFlip: () => void }) {
  return (
    <button type="button" className={props.on ? "mm-switch on" : "mm-switch"} aria-pressed={props.on}
      aria-label={props.label} onClick={props.onFlip}>
      {props.on ? "On" : "Off"}
    </button>
  );
}

function Last({ last }: { last: LastResult | null }) {
  if (!last) return null;
  const when = new Date(last.at * 1000).toLocaleString();
  return <p className={last.ok ? "mm-result ok" : "mm-result"}>Last time ({when}): {last.message}</p>;
}

export function RoutingCard({ reg }: { reg?: CardReg }) {
  const qc = useQueryClient();
  const { data } = useQuery({ queryKey: keys.routing, queryFn: () => api<RoutingView>("/routing-rules") });
  const [edited, setRules] = useState<RoutingRule[] | null>(null);
  const [langDraft, setLangDraft] = useState<Record<string, string>>({});
  const [picking, setPicking] = useState<number | null>(null);
  const rules = edited ?? data?.rules ?? null;
  const dirty = !!edited && JSON.stringify(edited) !== JSON.stringify(data?.rules ?? []);
  useCard(reg, "routing", dirty, async () => {
    const v = await api<RoutingView>("/routing-rules", { method: "PUT", body: JSON.stringify({ rules: edited }) });
    qc.setQueryData(keys.routing, v);
    setRules(null);
    setLangDraft({});
    qc.invalidateQueries({ queryKey: keys.libraries });
    qc.invalidateQueries({ queryKey: keys.summary });
    qc.invalidateQueries({ queryKey: keys.browse });
  });
  const change = (i: number, patch: Partial<RoutingRule>) =>
    setRules(rules!.map((r, j) => (j === i ? { ...r, ...patch } : r)));
  const move = (i: number, d: number) => {
    const next = [...rules!];
    [next[i], next[i + d]] = [next[i + d], next[i]];
    setRules(next);
  };
  return (
    <section className="mm-card" aria-labelledby="h-routing">
      <div>
        <h2 id="h-routing">Routing</h2>
        <p className="mm-muted">
          Send some files to another folder, for example 4K films to "Movies 4K" or French films to "Films".
          Rules are checked from the top; the first one that fits wins. Files no rule fits go to your
          Movies, TV or Anime folder. Files already inside one of your folders stay in that folder.
        </p>
      </div>
      {!rules ? <p className="mm-muted">Loading…</p> : (
        <>
          {rules.length === 0 && <p className="mm-muted">No routing rules. Everything goes to your Movies, TV and Anime folders. Choose Add a rule to send some files elsewhere.</p>}
          <ol className="mm-list mm-rules">
            {rules.map((r, i) => {
              const id = `route-${i}`;
              const draft = (k: "audio_in" | "audio_not_in") => langDraft[`${i}-${k}`] ?? langText(r[k]);
              const setDraft = (k: "audio_in" | "audio_not_in", v: string) => {
                setLangDraft({ ...langDraft, [`${i}-${k}`]: v });
                change(i, { [k]: langList(v) } as Partial<RoutingRule>);
              };
              return (
                <li key={r.id ?? `new-${i}`} className="mm-rule">
                  <div className="mm-rule-head">
                    <span className="mm-pos" aria-hidden="true">{i + 1}</span>
                    <label htmlFor={`${id}-name`} className="sr-only">Rule name</label>
                    <input id={`${id}-name`} type="text" value={r.name} placeholder={`Rule ${i + 1}`}
                      onChange={(e) => change(i, { name: e.target.value })} />
                    <button type="button" className="mm-btn" aria-label={`Move rule ${i + 1} up`} disabled={i === 0} onClick={() => move(i, -1)}>↑</button>
                    <button type="button" className="mm-btn" aria-label={`Move rule ${i + 1} down`} disabled={i === rules.length - 1} onClick={() => move(i, 1)}>↓</button>
                    <Switch on={r.enabled} label={`Rule ${i + 1} on or off`} onFlip={() => change(i, { enabled: !r.enabled })} />
                  </div>
                  {/* One condition per row: the label on the left, its control on the right
                      (a single column at phone width). */}
                  <div className="mm-cond">
                    <label htmlFor={`${id}-cat`}>Files from</label>
                    <select id={`${id}-cat`} className="mm-select" value={r.category}
                      onChange={(e) => change(i, { category: e.target.value as RoutingRule["category"] })}>
                      {(data?.categories ?? []).map((c) => <option key={c.id} value={c.id}>{c.label}</option>)}
                    </select>
                    <label htmlFor={`${id}-anime`}>Is anime</label>
                    <select id={`${id}-anime`} className="mm-select" value={r.anime === null ? "any" : r.anime ? "yes" : "no"}
                      onChange={(e) => change(i, { anime: e.target.value === "any" ? null : e.target.value === "yes" })}>
                      <option value="any">Does not matter</option><option value="yes">Yes</option><option value="no">No</option>
                    </select>
                    <span className="mm-cond-label" id={`${id}-uhd-l`}>4K</span>
                    <label className="mm-check"><input type="checkbox" aria-labelledby={`${id}-uhd-l ${id}-uhd-t`} checked={r.uhd}
                      onChange={(e) => change(i, { uhd: e.target.checked })} /> <span id={`${id}-uhd-t`}>Only 2160p or more</span></label>
                    <span className="mm-cond-label" id={`${id}-kids-l`}>Rated for kids</span>
                    <label className="mm-check"><input type="checkbox" aria-labelledby={`${id}-kids-l ${id}-kids-t`} checked={r.kids}
                      onChange={(e) => change(i, { kids: e.target.checked })} /> <span id={`${id}-kids-t`}>Only {(data?.kids_ratings ?? []).join(", ")}</span></label>
                    <span className="mm-cond-label" id={`${id}-col-l`}>Film collection</span>
                    <label className="mm-check"><input type="checkbox" aria-labelledby={`${id}-col-l ${id}-col-t`} checked={r.collection}
                      onChange={(e) => change(i, { collection: e.target.checked })} /> <span id={`${id}-col-t`}>Only films that are part of a collection</span></label>
                    <label htmlFor={`${id}-ain`}>Main audio is</label>
                    <input id={`${id}-ain`} type="text" value={draft("audio_in")} placeholder="e.g. fra, deu" spellCheck={false}
                      onChange={(e) => setDraft("audio_in", e.target.value)} />
                    <label htmlFor={`${id}-anot`}>Main audio is not</label>
                    <input id={`${id}-anot`} type="text" value={draft("audio_not_in")} placeholder="e.g. eng" spellCheck={false}
                      onChange={(e) => setDraft("audio_not_in", e.target.value)} />
                  </div>
                  <p className="mm-help">
                    Main audio is the first audio track's language tag, as the file says (eng, fra, jpn …). When the
                    first audio track has no tag, the file matches no language condition, whatever later tracks say.
                  </p>
                  <div className="mm-key">
                    <label htmlFor={`${id}-path`} className="mm-label">Goes to folder</label>
                    <div className="mm-help">An existing folder that is not inside your {CATEGORY_LABEL[r.category]} folder. Sorted files get the same Title or Series › Season folders there.</div>
                    <div className="mm-key-row">
                      <input id={`${id}-path`} type="text" value={r.path} placeholder="/data/Movies 4K" spellCheck={false}
                        onChange={(e) => change(i, { path: e.target.value })} />
                      <button type="button" className="mm-btn" aria-expanded={picking === i}
                        onClick={() => setPicking(picking === i ? null : i)}>Browse</button>
                      <button type="button" className="mm-btn" onClick={() => setRules(rules.filter((_, j) => j !== i))}>Delete rule</button>
                    </div>
                    {picking === i && (
                      <FolderPicker start={r.path || null} label={`folder for ${r.name || `rule ${i + 1}`}`}
                        onPick={(p) => { change(i, { path: p }); setPicking(null); }}
                        onCancel={() => setPicking(null)} />
                    )}
                  </div>
                </li>
              );
            })}
          </ol>
          <div>
            <button type="button" className="mm-btn" onClick={() => setRules([...(rules ?? []), blankRule()])}>Add a rule</button>
          </div>
        </>
      )}
    </section>
  );
}

type ServerDraft = { enabled: boolean; url: string; path_from: string; path_to: string; token: string };

export function MediaServersCard({ reg }: { reg?: CardReg }) {
  const qc = useQueryClient();
  const { data } = useQuery({ queryKey: keys.servers, queryFn: () => api<{ servers: MediaServer[] }>("/media-servers") });
  const [drafts, setDrafts] = useState<Record<string, ServerDraft>>({});
  const [show, setShow] = useState<Record<string, boolean>>({});
  const [tests, setTests] = useState<Record<string, { ok: boolean; message: string } | "running">>({});
  const base = (s: MediaServer): ServerDraft => ({ enabled: s.enabled, url: s.url, path_from: s.path_from, path_to: s.path_to, token: "" });
  const dirty = !!data && data.servers.some((s) => {
    const d = drafts[s.kind];
    return !!d && JSON.stringify(d) !== JSON.stringify(base(s));
  });
  useCard(reg, "servers", dirty, async () => {
    const body: Record<string, Partial<ServerDraft>> = {};
    for (const [kind, d] of Object.entries(drafts)) {
      const { token, ...rest } = d;
      body[kind] = token ? { ...rest, token } : rest;
    }
    const v = await api<{ servers: MediaServer[] }>("/media-servers", { method: "PUT", body: JSON.stringify(body) });
    qc.setQueryData(keys.servers, v);
    setDrafts({});
  });
  const test = async (kind: string) => {
    if (drafts[kind] && dirty) {
      setTests({ ...tests, [kind]: { ok: false, message: "Save changes first; Test checks the saved settings." } });
      return;
    }
    setTests({ ...tests, [kind]: "running" });
    try {
      const r = await post<{ ok: boolean; message: string }>(`/media-servers/${kind}/test`);
      setTests((t) => ({ ...t, [kind]: r }));
    } catch (e) {
      setTests((t) => ({ ...t, [kind]: { ok: false, message: (e as Error).message } }));
    }
  };
  return (
    <section className="mm-card" aria-labelledby="h-servers">
      <div>
        <h2 id="h-servers">Media servers</h2>
        <p className="mm-muted">
          After files are sorted, mediaMaster asks your media server to look at just those folders, so new
          titles show up without a full library scan.
        </p>
      </div>
      {!data ? <p className="mm-muted">Loading…</p> : data.servers.map((s) => {
        const d = drafts[s.kind] ?? base(s);
        const set = (patch: Partial<ServerDraft>) => setDrafts({ ...drafts, [s.kind]: { ...d, ...patch } });
        const id = `srv-${s.kind}`;
        const tokenWord = s.kind === "plex" ? "token" : "API key";
        const t = tests[s.kind];
        return (
          <div key={s.kind} className="mm-key">
            <div className="mm-key-head">
              <span className="mm-src-name">{s.name}</span>
              <span className={s.token ? "mm-chip entered" : "mm-chip"}>{s.token ? "Entered" : "Not set"}</span>
              <Switch on={d.enabled} label={`${s.name} refresh on or off`} onFlip={() => set({ enabled: !d.enabled })} />
            </div>
            <label htmlFor={`${id}-url`} className="mm-label">Address</label>
            <div className="mm-help">For example http://192.168.1.10:{s.kind === "plex" ? "32400" : "8096"}</div>
            <div className="mm-key-row">
              <input id={`${id}-url`} type="text" value={d.url} spellCheck={false} placeholder="http://"
                onChange={(e) => set({ url: e.target.value })} />
            </div>
            <label htmlFor={`${id}-token`} className="mm-label">{s.kind === "plex" ? "Plex token" : "API key"}</label>
            <div className="mm-help">
              {s.kind === "plex" ? "Your X-Plex-Token. It stays on this server and is never shown again."
                : `Create one in ${s.name}'s dashboard under API keys. It stays on this server and is never shown again.`}
            </div>
            <div className="mm-key-row">
              <input id={`${id}-token`} type={show[s.kind] ? "text" : "password"} value={d.token} autoComplete="off" spellCheck={false}
                placeholder={s.token ? "Saved; type to replace" : "Paste it here"} onChange={(e) => set({ token: e.target.value })} />
              <button type="button" className="mm-btn mm-show" aria-controls={`${id}-token`}
                onClick={() => setShow({ ...show, [s.kind]: !show[s.kind] })}>{show[s.kind] ? "Hide" : "Show"}</button>
              <button type="button" className="mm-btn" disabled={t === "running"} onClick={() => test(s.kind)}>Test</button>
            </div>
            {t && t !== "running" && t.message && <p role="status" className={t.ok ? "mm-result ok" : "mm-result"}>{t.message}</p>}
            {t === "running" && <p role="status" className="mm-result">Testing…</p>}
            <details className="mm-more">
              <summary>The server sees the folders under another path</summary>
              <p className="mm-help">
                If {s.name} runs in its own container, it may see /data as /mnt/user/data. Fill in both, or leave both empty. The {tokenWord} is not needed for this.
              </p>
              <label className="mm-inline-field"><span>mediaMaster path</span>
                <input type="text" value={d.path_from} placeholder="/data" onChange={(e) => set({ path_from: e.target.value })} /></label>
              <label className="mm-inline-field"><span>{s.name} path</span>
                <input type="text" value={d.path_to} placeholder="/mnt/user/data" onChange={(e) => set({ path_to: e.target.value })} /></label>
            </details>
            <Last last={s.last} />
          </div>
        );
      })}
    </section>
  );
}

const EVENT_LABEL: Record<string, string> = {
  applied: "A file was sorted",
  needs_review: "A file needs you",
  failed: "Sorting a file failed",
};

export function WebhookCard({ reg }: { reg?: CardReg }) {
  const qc = useQueryClient();
  const { data } = useQuery({ queryKey: keys.webhook, queryFn: () => api<WebhookView>("/webhook") });
  const [draft, setDraft] = useState<{ enabled: boolean; url: string; events: string[] } | null>(null);
  const [show, setShow] = useState(false);
  const [test, setTest] = useState<{ ok: boolean; message: string } | "running" | null>(null);
  const d = draft ?? (data ? { enabled: data.enabled, url: "", events: data.events } : null);
  const dirty = !!draft && !!data && (draft.enabled !== data.enabled || draft.url !== "" ||
    JSON.stringify([...draft.events].sort()) !== JSON.stringify([...data.events].sort()));
  useCard(reg, "webhook", dirty, async () => {
    const body: Record<string, unknown> = { enabled: draft!.enabled, events: draft!.events };
    if (draft!.url) body.url = draft!.url;
    const v = await api<WebhookView>("/webhook", { method: "PUT", body: JSON.stringify(body) });
    qc.setQueryData(keys.webhook, v);
    setDraft(null);
  });
  const runTest = async () => {
    if (dirty) { setTest({ ok: false, message: "Save changes first; Test sends to the saved address." }); return; }
    setTest("running");
    try { setTest(await post<{ ok: boolean; message: string }>("/webhook/test")); }
    catch (e) { setTest({ ok: false, message: (e as Error).message }); }
  };
  return (
    <section className="mm-card" aria-labelledby="h-webhook">
      <div>
        <h2 id="h-webhook">Webhook</h2>
        <p className="mm-muted">
          Optional. mediaMaster sends a short JSON message (event, number of files, their paths) to this
          address. Files that change together are sent in one message.
        </p>
      </div>
      {!d || !data ? <p className="mm-muted">Loading…</p> : (
        <div className="mm-key">
          <div className="mm-key-head">
            <label htmlFor="hook-url">Address</label>
            <span className={data.url ? "mm-chip entered" : "mm-chip"}>{data.url ? "Entered" : "Not set"}</span>
            <Switch on={d.enabled} label="Webhook on or off" onFlip={() => setDraft({ ...d, enabled: !d.enabled })} />
          </div>
          <div className="mm-help">The full address, for example https://example.com/hooks/abc. It can hold a secret, so it is never shown again.</div>
          <div className="mm-key-row">
            <input id="hook-url" type={show ? "text" : "password"} value={d.url} autoComplete="off" spellCheck={false}
              placeholder={data.url ? "Saved; type to replace" : "https://"} onChange={(e) => setDraft({ ...d, url: e.target.value })} />
            <button type="button" className="mm-btn mm-show" aria-controls="hook-url" onClick={() => setShow(!show)}>{show ? "Hide" : "Show"}</button>
            <button type="button" className="mm-btn" disabled={test === "running"} onClick={runTest}>Test</button>
          </div>
          {test && <p role="status" className={test !== "running" && test.ok ? "mm-result ok" : "mm-result"}>{test === "running" ? "Testing…" : test.message}</p>}
          <fieldset className="mm-fieldset">
            <legend className="mm-label">Send when</legend>
            {data.all_events.map((e) => (
              <label key={e} className="mm-check">
                <input type="checkbox" checked={d.events.includes(e)}
                  onChange={(ev) => setDraft({ ...d, events: ev.target.checked ? [...d.events, e] : d.events.filter((x) => x !== e) })} />
                {" "}{EVENT_LABEL[e] ?? e}
              </label>
            ))}
          </fieldset>
          <Last last={data.last} />
        </div>
      )}
    </section>
  );
}
