import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  api,
  keys,
  type BudgetRow,
  type KeyRow,
  type SourceCategory,
  type SourceRow,
  type SourcesView,
  type TestResult,
} from "../lib/api";
import { useCard, type CardReg } from "../lib/saveRegistry";

/** UI_SPEC §4: the Sources and API keys cards (reference: design/Settings.dc.html). */

const GROUPS: { cat: SourceCategory; title: string }[] = [
  { cat: "movie", title: "Movies" },
  { cat: "tv", title: "TV" },
  { cat: "anime", title: "Anime" },
];

type Order = Record<SourceCategory, [string, boolean][]>;

function orderOf(v: SourcesView): Order {
  const o = {} as Order;
  for (const g of GROUPS) o[g.cat] = v.categories[g.cat].map((r) => [r.id, r.enabled]);
  return o;
}

const same = (a: [string, boolean][], b: [string, boolean][]) =>
  a.length === b.length && a.every((x, i) => x[0] === b[i][0] && x[1] === b[i][1]);

function Arrow({ up }: { up: boolean }) {
  return (
    <svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round">
      <path d={up ? "M12 19V5M6 11l6-6 6 6" : "M12 5v14M6 13l6 6 6-6"} />
    </svg>
  );
}

export default function SourcesCards({ showSave = true, reg }: { showSave?: boolean; reg?: CardReg }) {
  const qc = useQueryClient();
  const { data, isPending, isError, error } = useQuery({
    queryKey: keys.sources,
    queryFn: () => api<SourcesView>("/sources"),
  });
  // SPEC §5.7 "Visibility": pace, calls against the ceiling, cache use, daily cap, pauses.
  const budget = useQuery({
    queryKey: keys.budget,
    queryFn: () => api<BudgetRow[]>("/sources/budget"),
    // No polling (UI_SPEC v4 §5): the `sources` event refreshes it (lib/events.ts).
  });
  const budgetLine = useMemo(() => {
    const m: Record<string, string> = {};
    for (const b of budget.data ?? []) m[b.id] = b.status;
    return m;
  }, [budget.data]);
  // Edits start from the server's order; no effect needed, so the card renders on first pass.
  const [edited, setOrder] = useState<Order | null>(null);
  const order = edited ?? (data ? orderOf(data) : null);
  const [typed, setTyped] = useState<Record<string, string>>({});
  const [extra, setExtra] = useState<Record<string, string>>({});
  const [show, setShow] = useState<Record<string, boolean>>({});
  const [tests, setTests] = useState<Record<string, TestResult | "running">>({});
  const [saved, setSaved] = useState(false);

  const server = useMemo(() => (data ? orderOf(data) : null), [data]);
  const names = useMemo(() => {
    const m: Record<string, SourceRow> = {};
    if (data) for (const g of GROUPS) for (const r of data.categories[g.cat]) m[r.id] = r;
    return m;
  }, [data]);
  const entered = useMemo(() => {
    const m: Record<string, boolean> = {};
    if (data) for (const k of data.keys) m[k.id] = k.entered;
    return m;
  }, [data]);

  const changedCats = order && server ? GROUPS.filter((g) => !same(order[g.cat], server[g.cat])).map((g) => g.cat) : [];
  const changedKeys = Object.keys(typed).filter((id) => typed[id] !== undefined);
  const changedExtra = Object.keys(extra).length > 0;
  const dirty = changedCats.length > 0 || changedKeys.length > 0 || changedExtra;

  const save = useMutation({
    mutationFn: async () => {
      let view: SourcesView | undefined;
      for (const cat of changedCats) {
        view = await api<SourcesView>(`/sources/${cat}`, {
          method: "PUT",
          body: JSON.stringify({ sources: order![cat].map(([id, enabled]) => ({ id, enabled })) }),
        });
      }
      const ids = new Set([...changedKeys, ...(changedExtra ? ["anidb"] : [])]);
      for (const id of ids) {
        const fields: Record<string, string | number> = {};
        if (typed[id] !== undefined) fields[id === "anidb" ? "client" : "api_key"] = typed[id];
        if (id === "anidb") {
          for (const [k, v] of Object.entries(extra)) fields[k] = k === "port" ? Number(v) : v;
        }
        view = await api<SourcesView>(`/sources/${id}/credentials`, { method: "PUT", body: JSON.stringify({ fields }) });
      }
      return view;
    },
    onSuccess: (view) => {
      if (view) {
        qc.setQueryData(keys.sources, view);
        setOrder(orderOf(view));
      }
      setTyped({});
      setExtra({});
      setSaved(true);
    },
  });

  useCard(reg, "sources", dirty, () => save.mutateAsync());

  const runTest = async (id: string) => {
    // A key typed but not saved is tested as typed: nothing is stored until Save.
    const fields: Record<string, string | number> = {};
    if (typed[id] !== undefined) fields[id === "anidb" ? "client" : "api_key"] = typed[id];
    if (id === "anidb" && changedExtra) for (const [k, v] of Object.entries(extra)) fields[k] = k === "port" ? Number(v) : v;
    setTests((t) => ({ ...t, [id]: "running" }));
    try {
      const r = await api<TestResult>(`/sources/${id}/test`, Object.keys(fields).length
        ? { method: "POST", body: JSON.stringify({ fields }) } : { method: "POST" });
      setTests((t) => ({ ...t, [id]: r }));
    } catch (e) {
      setTests((t) => ({ ...t, [id]: { ok: false, result: "error", message: (e as Error).message } }));
    }
  };

  if (isPending || !order) return <p className="muted">Loading sources…</p>;
  if (isError) return <p className="error">Could not load sources. {error.message}</p>;

  const change = (fn: () => void) => {
    fn();
    setSaved(false);
  };
  const put = (cat: SourceCategory, next: [string, boolean][]) => change(() => setOrder({ ...order, [cat]: next }));
  const move = (cat: SourceCategory, i: number, by: number) => {
    const list = order[cat];
    const j = i + by;
    if (j < 0 || j >= list.length) return;
    const next = list.slice();
    [next[i], next[j]] = [next[j], next[i]];
    put(cat, next);
  };
  const hasKey = (id: string) => entered[id] || (typed[id] ?? "") !== "";

  return (
    <div className="mm-cards">
      <section className="mm-card" aria-labelledby="h-sources">
        <div>
          <h2 id="h-sources">Sources</h2>
          <p className="mm-muted">
            The first source that is switched on is tried first. The others are backups. Use the arrows to change the order.
          </p>
          <div className="mm-key" aria-labelledby="other-scrapers">
            <h3 id="other-scrapers">Other · shared scrapers</h3>
            <p className="mm-help">Each download uses the source order for its detected type. Change the switches or order below to update both libraries.</p>
            {GROUPS.map(({ cat, title }) => {
              const active = order[cat].filter(([, on]) => on).map(([id]) => names[id]?.name ?? id);
              return <p key={cat} className={active.length ? "mm-note" : "mm-warn"}>
                <strong>{title}: </strong>{active.join(" → ") || "No sources enabled"}
              </p>;
            })}
          </div>
        </div>
        <div className="mm-groups">
          {GROUPS.map((g) => {
            const list = order[g.cat];
            const firstOn = list.findIndex((p) => p[1]);
            return (
              <div className="mm-group" key={g.cat}>
                <h3>{g.title}</h3>
                {list.map(([id, on], i) => {
                  const info = names[id] ?? { name: id, needs_key: false, setup_url: "" };
                  const role = !on ? "Switched off" : i === firstOn ? "Used first" : "Backup";
                  const keyNote = !info.needs_key ? (id === "imdb" ? "Local import required · No key needed" : "No key needed") : hasKey(id) ? "Key entered" : "Needs a key, add it below";
                  return (
                    <div className="mm-src-row" key={id}>
                      <span className="mm-pos">{i + 1}.</span>
                      <span className="mm-src-text">
                        <span className="mm-src-name">{info.name}</span>
                        <span className="mm-note">{role} · {keyNote}</span>
                        {info.setup_url && <a className="mm-note" href={info.setup_url} target="_blank" rel="noopener noreferrer">
                          {id === "imdb" ? "Download IMDb datasets" : info.needs_key ? "Get credentials" : "Source documentation"}
                        </a>}
                        {id === "imdb" && tests[id] && <span role="status" className="mm-note">
                          {tests[id] === "running" ? "Testing…" : tests[id].message}
                        </span>}
                        {on && id !== "imdb" && budgetLine[id === "anime_scraper" ? "tvmaze" : id] && <span className="mm-note mm-budget">{budgetLine[id === "anime_scraper" ? "tvmaze" : id]}</span>}
                      </span>
                      <button type="button" className="mm-icon-btn" aria-label={`Move ${info.name} up`}
                        disabled={i === 0} onClick={() => move(g.cat, i, -1)}>
                        <Arrow up />
                      </button>
                      <button type="button" className="mm-icon-btn" aria-label={`Move ${info.name} down`}
                        disabled={i === list.length - 1} onClick={() => move(g.cat, i, 1)}>
                        <Arrow up={false} />
                      </button>
                      <button type="button" className={on ? "mm-switch on" : "mm-switch"} aria-pressed={on}
                        aria-label={`${info.name} for ${g.title}`}
                        disabled={on && list.filter((p) => p[1]).length === 1}
                        title={on && list.filter((p) => p[1]).length === 1 ? `Keep at least one source switched on for ${g.title}.` : undefined}
                        onClick={() => put(g.cat, list.map((x, n) => (n === i ? [x[0], !x[1]] : x)))}>
                        {on ? "On" : "Off"}
                      </button>
                      {id === "imdb" && <button type="button" className="mm-btn" onClick={() => runTest(id)}
                        aria-label="Test local IMDb index" disabled={tests[id] === "running"}>Test</button>}
                    </div>
                  );
                })}
              </div>
            );
          })}
        </div>
      </section>

      <section className="mm-card" aria-labelledby="h-keys">
        <div>
          <h2 id="h-keys">API keys</h2>
          <p className="mm-muted">Only sources that need a key are listed. Keys are encrypted on your server. Keep the same /config mount to retain them after restarts.</p>
        </div>
        {data.keys.map((k) => (
          <KeyField key={k.id} k={k} value={typed[k.id]} shown={!k.secret || !!show[k.id]}
            test={tests[k.id]} extra={extra}
            onChange={(v) => change(() => setTyped((t) => ({ ...t, [k.id]: v })))}
            onExtra={(name, v) => change(() => setExtra((e) => ({ ...e, [name]: v })))}
            onFlip={() => setShow((s) => ({ ...s, [k.id]: !s[k.id] }))}
            onTest={() => runTest(k.id)} />
        ))}
      </section>

      {showSave && !reg && (
        <div className="mm-savebar">
          <span role="status" className="mm-muted">
            {save.isError ? save.error.message : saved ? "All changes saved" : dirty ? "You have unsaved changes" : "No changes yet"}
          </span>
          <button type="button" className="mm-primary" disabled={!dirty || save.isPending} onClick={() => save.mutate()}>
            {save.isPending ? "Saving…" : "Save changes"}
          </button>
        </div>
      )}
    </div>
  );
}

function KeyField(props: {
  k: KeyRow;
  value: string | undefined;
  shown: boolean;
  test: TestResult | "running" | undefined;
  extra: Record<string, string>;
  onChange: (v: string) => void;
  onExtra: (name: string, v: string) => void;
  onFlip: () => void;
  onTest: () => void;
}) {
  const { k, value, shown, test } = props;
  const anidb = k.id === "anidb";
  const current = value ?? (anidb ? String(k.extra.client ?? "") : "");
  const isSet = k.entered || current !== "";
  const placeholder = k.entered && k.secret ? (k.from_environment ? "Set from the server environment; type to replace" : "Saved; type to replace") : "Paste it here";
  const inputId = `key-${k.id}`;
  return (
    <div className="mm-key">
      <div className="mm-key-head">
        <label htmlFor={inputId}>{k.label}</label>
        <span className={isSet ? "mm-chip entered" : "mm-chip"}>{isSet ? "Entered" : "Not set"}</span>
      </div>
      <div className="mm-help">{k.help}{" "}
        {k.setup_url && <a href={k.setup_url} target="_blank" rel="noopener noreferrer">
          {anidb ? "Register an AniDB client" : k.id === "trakt" ? "Create a Trakt app" : "Get an API key"}
        </a>}
      </div>
      <div className="mm-key-row">
        <input id={inputId} type={shown ? "text" : "password"} value={current} placeholder={placeholder}
          autoComplete="off" spellCheck={false} onChange={(e) => props.onChange(e.target.value)} />
        {k.secret && (
          <button type="button" className="mm-btn mm-show" onClick={props.onFlip} aria-controls={inputId}>
            {shown ? "Hide" : "Show"}
          </button>
        )}
        <button type="button" className="mm-btn" onClick={props.onTest} disabled={test === "running"}>
          Test
        </button>
      </div>
      {test && (
        <p role="status" className={test !== "running" && test.ok ? "mm-result ok" : "mm-result"}>
          {test === "running" ? "Testing…" : test.message}
        </p>
      )}
      {anidb && (
        <details className="mm-more">
          <summary>AniDB connection details</summary>
          <p className="mm-help">
            Change these only if AniDB tells you to. mediamaster asks AniDB at most once every 4 seconds and 200 times a day.
          </p>
          {(
            [
              ["clientver", "Client version"],
              ["host", "Host"],
              ["port", "Port"],
            ] as const
          ).map(([name, label]) => (
            <label key={name} className="mm-inline-field">
              <span>{label}</span>
              <input type={name === "port" ? "number" : "text"} value={props.extra[name] ?? String(k.extra[name] ?? "")}
                onChange={(e) => props.onExtra(name, e.target.value)} />
            </label>
          ))}
        </details>
      )}
    </div>
  );
}
