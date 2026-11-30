/**
 * Render check: server-renders the real screens (no browser, no Playwright) and prints the
 * HTML of each one as JSON, so a check script can assert what a user would see.
 *
 *   node render.mjs SOURCE PAGE...
 *
 * SOURCE is either `http://host:port#API_KEY` (a running mediaMaster: every API call the
 * components make goes to it with the X-Api-Key header) or `dir:/path` (a folder of captured
 * API responses: GET /api/v1/x/y?z is read from `x_y_z.json`, `_` for every non-word run).
 * PAGE is `browse:/?view=sorted`, `settings`, `sources` or `preview:<file id>`.
 *
 * Queries run the way the browser runs them: each render pass collects the queries the
 * components asked for, fetches them, and renders again until nothing is missing (lazy
 * chunks and Suspense are awaited by react-dom/static).
 */
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { Readable } from "node:stream";
import { type ReactNode } from "react";
import { prerenderToNodeStream } from "react-dom/static";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import Browse from "../src/pages/Browse";
import Settings from "../src/pages/Settings";
import SourcesCards from "../src/components/SourcesCards";
import { Pane } from "../src/components/files/Pane";
import { EMPTY, type Sel } from "../src/components/files/selection";
import { readQuery, type Row } from "../src/components/files/model";
import { entriesFor, type Handlers, type Target } from "../src/components/files/menu";
import { HeaderLinks, PreviewSwitch } from "../src/components/PreviewSwitch";

const [source, ...pages] = process.argv.slice(2);
const realFetch = globalThis.fetch;

function captured(dir: string, url: string): Response {
  const name = url.replace(/^\/api\/v1\//, "").replace(/\W+/g, "_").replace(/_+$/, "") + ".json";
  try {
    return new Response(readFileSync(join(dir, name)), { status: 200, headers: { "Content-Type": "application/json" } });
  } catch {
    return new Response(JSON.stringify({ detail: `not captured: ${name}` }), { status: 404 });
  }
}

globalThis.fetch = (async (input: RequestInfo | URL, init: RequestInit = {}) => {
  const url = String(input);
  if (source.startsWith("dir:")) return captured(source.slice(4), url);
  const [base, key] = source.split("#");
  const headers = new Headers(init.headers);
  headers.set("X-Api-Key", key);
  return realFetch(base + url, { ...init, headers, credentials: undefined });
}) as typeof fetch;

/** The Files pane for one file, as it is when that file is the only selection (UI_SPEC v4 §2.5). The
 * view and the target are the ones the Files page builds for a plain click. The row's status and lock
 * come from the file's detail (the same call the pane makes), because the menu depends on them. */
interface FileSel { row: Row; sel: Sel; target: Target }
async function fileTarget(id: number): Promise<FileSel> {
  const d = await (await globalThis.fetch(`/api/v1/files/${id}`)).json().catch(() => ({}));
  const row: Row = { key: `f:${id}`, kind: "file", id, candidateId: null, opId: null, path: d.path ?? "", name: d.ui?.name ?? "",
    sub: "", status: d.status ?? null, size: null, changed: null, locked: !!d.ui?.locked, lockedBy: null, compress: null };
  const f = readQuery(new URLSearchParams("view=all"));
  const sel: Sel = { ...EMPTY, rows: { [row.key]: row }, anchor: row.key, cursor: row.key };
  // The library list is not needed for the pane's facts or the menu's labels (empty, one cast).
  const libs = { ids: {}, roots: new Set<string>() };
  const target = { f, sel, rows: [row], total: 1, libs } as unknown as Target;
  return { row, sel, target };
}

function filePane({ row, sel, target }: FileSel): ReactNode {
  return <Pane f={target.f} sel={sel} total={1} rows={[row]} onActions={() => {}} onWatch={() => {}} target={target} />;
}

/** The labels of the row's menu (the real menu builder, UI_SPEC v4 §2.6), with no-op handlers. */
function menuLabels({ target }: FileSel): string {
  const noop = () => {};
  const h = new Proxy({}, { get: () => noop }) as unknown as Handlers;
  return entriesFor(target, h).map((e) => e.label).filter(Boolean).join(" | ");
}

async function html(node: ReactNode): Promise<string> {
  const { prelude } = await prerenderToNodeStream(node);
  const chunks: Buffer[] = [];
  for await (const c of prelude as Readable) chunks.push(Buffer.from(c));
  return Buffer.concat(chunks).toString("utf8");
}

async function render(el: ReactNode, url: string): Promise<string> {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  const tree = () => (
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[url]}>{el}</MemoryRouter>
    </QueryClientProvider>
  );
  let out = "";
  for (let pass = 0; pass < 6; pass++) {
    out = await html(tree());
    const missing = qc.getQueryCache().getAll().filter((q) => q.state.data === undefined && q.state.status !== "error");
    if (process.env.RENDER_DEBUG) console.error(pass, missing.map((q) => JSON.stringify(q.queryKey)));
    if (missing.length === 0) break;
    await Promise.all(missing.map((q) => q.fetch().catch(() => undefined)));
  }
  for (const q of qc.getQueryCache().getAll()) {
    if (q.state.status === "error") console.error(`query ${JSON.stringify(q.queryKey)} failed: ${String(q.state.error)}`);
  }
  return out;
}

const out: Record<string, string> = {};
for (const page of pages) {
  const [kind, arg = ""] = page.split(/:(.*)/s);
  if (kind === "browse") out[page] = await render(<Browse />, arg || "/");
  else if (kind === "settings") out[page] = await render(<Settings />, "/settings");
  else if (kind === "sources") out[page] = await render(<SourcesCards />, "/settings");
  else if (kind === "preview") {
    const t = await fileTarget(Number(arg));
    out[page] = await render(filePane(t), "/");
    out[`${page}#menu`] = menuLabels(t);
  } else if (kind === "shell") out[page] = await render(<><HeaderLinks /><PreviewSwitch /></>, "/");
  else throw new Error(`unknown page ${page}`);
}
process.stdout.write(JSON.stringify(out));
