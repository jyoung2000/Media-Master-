/* npm --prefix frontend run build && node tools/ui_episode_batches.cjs
 * Fully intercepted. Exercise the production UI without contacting a real manager. */
const assert = require("node:assert/strict");
const path = require("node:path");
const { chromium } = require(process.env.PW || "playwright");

const series = { title: "Signal", year: 2025, kind: "series", identity_id: 23 };
const title = { title: series.title, year: series.year, service: "sonarr", external_id: 42,
  in_library: true, seasons: [1, 2, 3], poster: null };
const options = {
  profiles: [{ id: 7, name: "HD", resolutions: [1080] }, { id: 9, name: "UHD", resolutions: [2160] }],
  languages: ["English", "Japanese", "Spanish"], preset_revision: "a".repeat(64), roots: [],
};
const items = [
  ["S00E01"], ["S01E01", "owned"], ["S01E02"], ["S01E03", "queued"], ["S01E04"],
  ["S01E05", "locked"], ["S01E06", "upcoming"], ["S01E07", "local"],
  ["S02E01"], ["S02E02"], ["S02E03"], ["S03E01", "owned"],
].map(([code, state = "missing"], i) => ({
  key: "s:11:" + (101 + i) + ":" + code, code, state, profile_id: 7, quality: null, selected: false,
  title: code === "S02E02" ? "A longer episode title that needs to wrap on a small screen" : "Chapter " + i,
}));
const key = code => items.find(i => i.code === code).key;
const fixtures = {
  setup: { needs_setup: false }, "auth/me": { username: "tester" },
  libraries: { tv: [{ id: 1, key: "1", path: "/TV" }], libraries: [] },
  sizes: { rows: [] }, activity: { queued: [], running: [], finished_recent: [] },
  settings: {}, "compress/capabilities": { state: "ready", hevc: { available: true } },
  "browse/counts": {}, "folders/series": { series: null }, history: { items: [], total: 0 },
  "browse/folder": { folders: [{ name: "Signal", path: "/TV/Signal", count: 3, sorted: 1 }],
    files: { items: [], total: 0 } },
  "arr/settings": { sonarr: "tv" }, "arr/options/sonarr": options, "arr/discover/sonarr": [title],
};

async function main() {
  const browser = await chromium.launch();
  const page = await browser.newPage({ serviceWorkers: "block" });
  const dist = path.resolve(__dirname, "../frontend/dist");
  const errors = [], batches = [], stops = [];
  let lostResponse = false, finished = false;
  const dialog = page.getByRole("dialog");
  const button = name => dialog.getByRole("button", { name, exact: true });
  const field = name => dialog.getByRole("combobox", { name, exact: true });
  const box = name => dialog.getByRole("checkbox", { name });
  const fits = async () => assert(await dialog.evaluate(d => d.scrollWidth <= d.clientWidth + 1),
    "Batch dialog must fit a 320px viewport");
  const discover = async () => {
    await page.goto("http://localhost/discover");
    await page.getByRole("searchbox").fill("Signal");
    await page.getByRole("searchbox").press("Enter");
    await page.locator(".discover-tile").click();
    await button("Select episodes").click();
  };
  page.setDefaultTimeout(7500);
  page.on("pageerror", e => errors.push(e.message));
  await page.addInitScript(() => {
    window.EventSource = class extends EventTarget {
      static OPEN = 1;
      constructor() { super(); this.readyState = 1; window.jobEvents = this; }
      close() { this.readyState = 2; }
    };
  });
  await page.route("**/*", route => {
    const req = route.request();
    const { pathname } = new URL(req.url());
    const get = req.method() === "GET";
    if (get && (["/", "/discover"].includes(pathname) || /^\/assets\/[\w.-]+\.(js|css)$/.test(pathname)))
      return route.fulfill({ path: path.join(dist, pathname.startsWith("/assets/") ? pathname : "index.html") });
    const api = pathname.slice("/api/v1/".length);
    const reply = (json, status = 200) => route.fulfill({ json, status });
    if (get && (api === "events" || pathname.startsWith("/favicon"))) return route.fulfill({ status: 204 });
    if (get && fixtures[api]) return reply(fixtures[api]);
    if (get && api === "arr/discover/sonarr/42") return reply({ ...options, title, items, revision: "tracked" });
    if (req.method() === "POST") {
      const body = req.postDataJSON();
      if (api === "arr/folder-titles" && body.folder === "/TV/Signal") return reply({ titles: [series] });
      if (api === "arr/library" && body.identity_id === 23) return reply({ ...series, service: "sonarr", items });
      if (api === "arr/episodes") {
        batches.push(body);
        if (lostResponse) return route.abort();
        return reply({ job: { id: body.identity_id ? 31 : 32 } }, 202);
      }
      if (api === "jobs/32/stop") {
        stops.push(body);
        return reply({ job: { id: 32, status: "stopping" } }, 202);
      }
    }
    if (get && /^arr\/episodes\/3[12]$/.test(api)) {
      const id = Number(api.split("/").pop());
      const status = id === 31 && finished ? "done" : stops.length ? "stopped" : "running";
      const states = status === "done" ? ["accepted", "unmatched", "skipped"] :
        status === "stopped" ? ["accepted", "stopped"] : ["accepted", "running", "pending"];
      return reply({ id, status, reason: null, items: batches.at(-1).keys.map((k, i) => ({
        key: k, code: k.split(":").pop(), state: states[i], message: null,
      })) });
    }
    errors.push("Unexpected " + req.method() + " " + pathname);
    return route.abort();
  });
  try {
    await page.goto("http://localhost/?folder=/TV&view=all");
    await page.locator(".frow", { hasText: "Signal" }).click({ button: "right" });
    await page.getByRole("menuitem", { name: "Find missing episodes…" }).click();
    await button("Select episodes").click();
    await box(/Season 1/).waitFor();
    assert(await button("Review selection").isDisabled());
    assert.equal(await box(/Season 3/).count(), 0);
    for (const item of items) assert.equal(await box(new RegExp(item.code)).count(), Number(item.state === "missing"));
    await box(/S01E04/).check();
    assert(await box(/Season 1/).evaluate(el => el.indeterminate));
    await box(/Season 1/).press("Space");
    assert(await box(/Season 1/).isChecked());
    assert(await box(/S01E02/).isChecked());
    assert(!await box(/Specials/).isChecked());
    await box(/S02E02/).check();
    await button("Collapse Season 2").click();
    assert.equal(await box(/S02E02/).count(), 0);
    await button("Expand Season 2").click();
    assert(await box(/S02E02/).isChecked());
    await page.setViewportSize({ width: 320, height: 600 });
    await fits();
    await button("Review selection").click();
    await field("Quality").selectOption("9");
    await field("Audio language").selectOption("Japanese");
    await field("Subtitles").selectOption("English");
    await button("Save TV preset").click();
    await button("Edit selection").click();
    assert(await box(/S02E02/).isChecked());
    await button("Review selection").click();
    await button("Download 3 episodes").waitFor();
    await fits();
    assert.deepEqual(batches, [], "Selection and review must never start downloads");
    await button("Download 3 episodes").dblclick();
    await button("Stop").waitFor();
    await dialog.getByText("1 of 3 checked", { exact: true }).waitFor();
    assert.equal(batches.length, 1);
    const prefs = { preset_revision: options.preset_revision, profile_id: 9, audio: "Japanese", subtitles: "English" };
    assert.match(batches[0].request_id, /^[a-f0-9]{32}$/);
    assert.deepEqual(batches[0], { ...prefs, identity_id: 23, request_id: batches[0].request_id,
      keys: ["S01E02", "S01E04", "S02E02"].map(key) });
    finished = true;
    const complete = { id: 31, rev: 2, kind: "sonarr_episodes", status: "done", title: "Requesting Signal",
      total_items: 3, done_items: 3, total_known: true, percent: 100, result: { accepted: 1 } };
    fixtures.activity.finished_recent = [complete];
    await page.evaluate(job => {
      window.jobEvents.dispatchEvent(new MessageEvent("job", { data: JSON.stringify(job) }));
    }, complete);
    await dialog.getByText(/Sonarr accepted 1 of 3/).waitFor();
    for (const name of ["Accepted", "No match", "Skipped"]) await dialog.getByText(name, { exact: true }).waitFor();
    await fits();
    await button("Done").click();
    await page.getByRole("button", { name: "Close details" }).click();
    await page.getByRole("button", { name: "Jobs", exact: true }).click();
    await page.getByRole("button", { name: "More details", exact: true }).click();
    await dialog.getByText(/Sonarr accepted 1 of 3/).waitFor();
    await button("Done").click();

    // The same saved TV preset is used for a different selection in Discover.
    await discover();
    await box(/Specials/).check();
    await box(/Season 2/).check();
    await button("Clear selection").click();
    assert(await button("Review selection").isDisabled());
    await box(/S02E01/).check();
    await box(/S02E03/).check();
    await button("Review selection").click();
    assert.equal(await field("Quality").inputValue(), "9");
    assert.equal(await field("Audio language").inputValue(), "Japanese");
    assert.equal(await field("Subtitles").inputValue(), "English");
    await fits();
    lostResponse = true;
    await button("Download 2 episodes").click();
    await dialog.getByRole("alert").waitFor();
    lostResponse = false;
    await button("Download 2 episodes").click();
    await button("Stop").click();
    await dialog.getByText("Stopped", { exact: true }).waitFor();
    assert.deepEqual(stops, [{ confirm: true }]);
    assert.equal(batches.length, 3);
    assert.notEqual(batches[0].request_id, batches[1].request_id);
    assert.deepEqual(batches[1], { ...prefs, external_id: 42, request_id: batches[1].request_id,
      keys: ["S02E01", "S02E03"].map(key) });
    assert.deepEqual(batches[2], batches[1], "A lost response must not create a second job");

    options.preset_revision = "b".repeat(64);
    await discover();
    await box(/Season 1/).check();
    await button("Review selection").click();
    await dialog.getByText(/Server presets changed/).waitFor();
    assert(await button("Download 2 episodes").isDisabled());
    assert.equal(batches.length, 3);
    assert.deepEqual(errors, []);
    console.log("Files and Discover episode batches, season selection, presets, retry, stop and 320px layout passed.");
  } finally {
    await browser.close();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
