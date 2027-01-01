/* npm --prefix frontend run build && node tools/ui_folder_releases.cjs
 * Playwright intercepts all traffic, serving only the production bundle and test fixtures. */
const { chromium } = require(process.env.PW || "playwright");
const assert = require("node:assert/strict");
const path = require("node:path");

async function main() {
  const browser = await chromium.launch();
  const page = await browser.newPage({ serviceWorkers: "block" });
  const dist = path.resolve(__dirname, "../frontend/dist");
  const errors = [], checked = [], searches = [];
  page.on("pageerror", e => errors.push(e.message));
  page.setDefaultTimeout(5000);
  const root = (id, path) => ({ id, key: String(id), path });
  const tv = [root(1, "/TV"), root(2, "/TV2")];
  const series = { title: "Signal", year: 2025, kind: "series", identity_id: 23 };
  const film = { title: "Echo", year: 1988, kind: "movie", identity_id: 74 };
  const titles = Array.from({ length: 120 }, (_, i) => ({ ...series, title: "Series " + i, identity_id: 100 + i }));
  const items = ["owned", "missing", "upcoming", "queued", "locked", "local"].map((state, i) => ({
    state, key: "e" + i, title: "Episode " + i, code: "S01E0" + (i + 1), profile_id: 7,
  }));
  items.unshift({ ...items[1], code: "S00E01", key: "special", title: "Special" });
  const folder = name => ({ name, path: "/TV/" + name, count: 5, sorted: 1 });
  const fixtures = {
    "setup": { needs_setup: false }, "auth/me": { username: "tester" },
    "libraries": { tv, movie: [root(3, "/Movies")], libraries: [] },
    "sizes": { rows: [] }, "activity": { queued: [], running: [], finished_recent: [] },
    "settings": {}, "compress/capabilities": { state: "ready", hevc: { available: true } },
    "browse/counts": {}, "folders/series": { series: null },
    "browse/folder": { folders: ["Signal", "Unmatched", "Box sets"].map(folder), files: { items: [], total: 0 } },
    "arr/settings": { sonarr: "tv", radarr: "movies" },
    "arr/options/sonarr": { profiles: [{ id: 7, name: "HD" }], languages: ["English"] },
  };
  await page.route("**/*", route => {
    const req = route.request();
    const { pathname } = new URL(req.url());
    if (pathname === "/" || /^\/assets\/[\w.-]+\.(js|css)$/.test(pathname))
      return route.fulfill({ path: path.join(dist, pathname === "/" ? "index.html" : pathname) });
    const api = pathname.slice("/api/v1/".length);
    const reply = json => route.fulfill({ json });
    if (api === "events" || pathname.startsWith("/favicon")) return route.fulfill({ status: 204 });
    if (req.method() === "GET" && fixtures[api]) return reply(fixtures[api]);
    if (api === "arr/folder-titles") {
      const { folder } = req.postDataJSON();
      if (folder === "/TV/Signal" || folder === "/TV2") return reply({ titles: [series] });
      if (folder === "/TV/Unmatched") return reply({ titles: [] });
      if (folder === "/Movies") return reply({ titles: [film] });
      if (folder === "/TV" || folder === "/TV/Box sets") return reply({ titles: [...titles, series] });
    }
    if (api === "arr/library") {
      const body = req.postDataJSON();
      checked.push(body);
      if (body.identity_id === 23) return reply({ ...series, service: "sonarr", items });
      if (body.identity_id === 74) return reply({ ...film, service: "radarr", items: [] });
    }
    if (api === "arr/search") {
      searches.push(req.postDataJSON());
      return reply({ ticket: "test", releases: [{ title: "Signal HD", quality: "HD", languages: ["English"], requestable: true }] });
    }
    errors.push("Unexpected " + req.method() + " " + pathname);
    return route.abort();
  });
  const action = name => page.getByRole("menuitem", { name, exact: true });
  const dialog = page.getByRole("dialog");
  const close = () => dialog.getByRole("button", { name: "Close", exact: true }).click();
  const row = name => page.locator(".frow").filter({ hasText: name });
  const rightClick = async (target, label = "Find missing episodes…") => {
    await target.click({ button: "right" });
    await action(label).click();
  };
  try {
    await page.goto("http://localhost/?folder=/TV&view=all");
    await rightClick(page.locator(".lib-head", { hasText: "TV" }));
    await action("/TV").click();
    const filter = dialog.getByRole("searchbox", { name: "Filter titles" });
    await filter.waitFor();
    assert.deepEqual(checked, [], "A TV root must not trigger a lookup for every series");
    await filter.fill("no match");
    await dialog.getByText("No matching titles.").waitFor();
    await filter.fill("SIGNAL");
    await dialog.getByRole("button", { name: /Signal/ }).click();
    await dialog.getByText("Missing episodes", { exact: true }).waitFor();
    assert.deepEqual(checked, [{ identity_id: 23 }]);
    assert.deepEqual(await dialog.locator(".arr-code").allTextContents(), ["S01E02", "S00E01"]);
    await dialog.getByRole("button", { name: /S01E02/ }).click();
    assert.deepEqual(searches, []);
    await dialog.getByRole("button", { name: "Search releases" }).click();
    await dialog.getByRole("button", { name: "Request download" }).waitFor();
    assert.deepEqual(searches, [{ identity_id: 23, key: "e1", state: "missing", profile_id: 7,
      audio: "English", subtitles: null }]);
    await dialog.getByText(/Back to list/).click();
    assert.equal(await dialog.getByRole("combobox").inputValue(), "missing");
    await dialog.getByText(/Choose another title/).click();
    assert.equal(await filter.inputValue(), "SIGNAL");
    await close();
    await page.getByRole("button", { name: "TV folders", exact: true }).click();
    await rightClick(page.locator('.folder-item[title="/TV2"]'));
    await dialog.getByText("Missing episodes", { exact: true }).waitFor();
    await close();
    await rightClick(page.locator(".lib-head", { hasText: "Movies" }), "Find missing movies…");
    await dialog.getByText("No missing released movies found.").waitFor();
    await close();
    await rightClick(row("Unmatched"));
    await dialog.getByText(/No matched titles/).waitFor();
    await close();
    await rightClick(row("Signal"));
    await dialog.getByText("Missing episodes", { exact: true }).waitFor();
    await dialog.getByRole("combobox").selectOption("all");
    assert.equal(await dialog.locator(".arr-item").count(), items.length);
    await close();
    await rightClick(row("Signal"), "Find better versions…");
    await dialog.getByText("Find better versions").waitFor();
    assert.equal(await dialog.getByRole("combobox").inputValue(), "owned");
    await close();
    await rightClick(row("Box sets"));
    await filter.waitFor();
    await page.setViewportSize({ width: 320, height: 600 });
    assert(await dialog.evaluate(d => d.scrollWidth <= d.clientWidth));
    await dialog.getByRole("button", { name: /Signal/ }).click();
    await dialog.getByText("Missing episodes", { exact: true }).waitFor();
    assert(await dialog.evaluate(d => d.scrollWidth <= d.clientWidth));
    assert.deepEqual(checked, [{ identity_id: 23 }, { identity_id: 74 }]);
    assert.deepEqual(errors, []);
    console.log("Folder menu, title chooser, missing filter, release review, upgrades and mobile checks passed.");
  } finally {
    await browser.close();
  }
}

main().catch(e => { console.error(e); process.exitCode = 1; });
