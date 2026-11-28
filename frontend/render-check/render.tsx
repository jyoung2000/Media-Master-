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
import PreviewPane from "../src/components/PreviewPane";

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
  else if (kind === "preview") out[page] = await render(<PreviewPane id={Number(arg)} onClose={() => {}} dryRun />, "/");
  else throw new Error(`unknown page ${page}`);
}
process.stdout.write(JSON.stringify(out));
