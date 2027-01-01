/* Run against a local production build. As in ui_explorer.cjs, pass the base URL
 * and set MM_TEST_USER and MM_TEST_PASSWORD. All manager routes are intercepted. */
const { chromium } = require(process.env.PW || "playwright");
const assert = require("node:assert/strict");

async function main() {
  const base = new URL(process.argv[2]);
  assert(["localhost", "127.0.0.1"].includes(base.hostname), "Use a local test instance");
  const browser = await chromium.launch();
  const page = await browser.newPage({ serviceWorkers: "block" });
  const errors = [], writes = [];
  const btn = name => page.getByRole("button", { name, exact: true });
  const field = name => page.getByRole("combobox", { name, exact: true });
  const tile = type => page.locator(".discover-tile").filter({ hasText: type });
  page.on("pageerror", e => errors.push(e.message));
  page.setDefaultTimeout(6000);
  let offline = true, added = false, connected = false, preset = "v1";
  const movie = { service: "radarr", external_id: 42, title: "Night Route", year: 1985, seasons: [] };
  const show = { ...movie, service: "sonarr", year: 2025, seasons: [1, 2] };
  const details = {
    profiles: [{ id: 7, name: "Cinema", resolutions: [1080] }, { id: 9, name: "UHD", resolutions: [2160] }],
    languages: ["English", "Japanese"], roots: ["/one", "/two"], items: [], revision: "new",
  };
  const episodes = ["S00E01", "S01E01", "S01E02", "S02E01"].map(code =>
    ({ key: code, title: code, code, profile_id: 7, state: "missing" }));
  await page.route("**/api/v1/arr/**", route => {
    const req = route.request();
    const path = new URL(req.url()).pathname.slice("/api/v1/arr/".length);
    const reply = (json, status = 200) => route.fulfill({ status, json });
    if (req.method() === "GET") {
      if (path === "settings") return reply(connected ? { sonarr: "tv", radarr: "movie" } : {});
      if (path === "discover/sonarr") return offline ? reply({ detail: "Sonarr offline" }, 502) : reply([show]);
      if (path === "discover/radarr") return reply([movie]);
      if (path === "discover/radarr/42") return reply({ ...details, title: movie, preset_revision: preset });
      if (path === "discover/sonarr/42") return reply({ ...details, title: { ...show, in_library: added },
        preset_revision: preset, items: added ? episodes : [], revision: added ? "tracked" : "new" });
    } else {
      writes.push([path, req.postDataJSON()]);
      if (path === "discover/sonarr/42") {
        added = true;
        return reply({ added: true, automatic: false });
      }
      if (path.endsWith("/search")) return reply({ ticket: "single-use", releases: [{
        title: "Night.Route.S01E02.ENG.SUBS", languages: ["Japanese"], quality: "HD", requestable: true
      }] });
      if (path === "request") return reply({ accepted: true });
    }
    errors.push("Unexpected request " + path);
    return reply({ detail: "Unexpected request" }, 400);
  });
  const checkWidth = async width => {
    await page.setViewportSize({ width, height: 810 });
    assert.deepEqual(await page.evaluate(() => [...document.querySelectorAll(
      "html,.app-header,.header-links,.nav-link,.shell-main,.discover,.discover-tile,.catalog-dialog,.catalog-options"
    )].filter(el => el.scrollWidth > el.clientWidth + 2).map(el => el.className)), [], "Overflow at " + width);
  };
  try {
    const login = await page.request.post(new URL("/api/v1/auth/login", base).href, {
      data: { username: process.env.MM_TEST_USER, password: process.env.MM_TEST_PASSWORD },
    });
    assert(login.ok());
    await page.goto(new URL("/discover", base).href);
    await page.getByText("Set up connections").waitFor();
    connected = true;
    await page.reload();
    const search = page.getByRole("searchbox");
    await search.fill("Night Route");
    await search.press("Enter");
    await tile("Movie").waitFor();
    await page.getByText("Sonarr offline").waitFor();
    offline = false;
    await btn("Retry Sonarr").click();
    await tile("TV series").waitFor();
    for (const width of [1280, 1024, 920, 768, 550, 390, 320]) await checkWidth(width);
    await tile("Movie").click();
    assert.equal(await field("Quality").inputValue(), "7");
    assert(await btn("Add & search in Radarr").isDisabled());
    await field("Quality").selectOption("9");
    await field("Audio language").selectOption("Japanese");
    await field("Subtitles").selectOption("English");
    await btn("Save movie preset").click();
    await page.keyboard.press("Escape");
    await tile("Movie").click();
    assert.equal(await field("Quality").inputValue(), "9");
    assert.equal(await field("Audio language").inputValue(), "Japanese");
    assert.equal(await field("Subtitles").inputValue(), "English");
    assert(await btn("Add to Radarr & continue").isDisabled());
    await checkWidth(320);
    await btn("Close").click();
    preset = "v2";
    await tile("Movie").click();
    await page.getByText(/Server presets changed/).waitFor();
    assert.equal(await field("Quality").inputValue(), "7");
    await btn("Close").click();
    await tile("TV series").click();
    assert.equal(await field("Episodes").inputValue(), "firstSeason");
    await field("Audio language").selectOption("Japanese");
    await field("Subtitles").selectOption("English");
    await field("Save to").selectOption("/two");
    await btn("Add to Sonarr & continue").click();
    assert.equal(await field("Season").inputValue(), "1");
    await field("Missing episode").selectOption("S01E02");
    await btn("Find releases").click();
    await btn("Request download").waitFor();
    await checkWidth(390);
    await field("Season").selectOption("2");
    assert.equal(await btn("Request download").count(), 0);
    await field("Season").selectOption("1");
    await field("Missing episode").selectOption("S01E02");
    await btn("Find releases").click();
    await btn("Request download").click();
    await btn("Done").click();
    const filters = { profile_id: 7, audio: "Japanese", subtitles: "English" };
    const find = ["discover/sonarr/42/search", { ...filters, key: "S01E02", revision: "tracked" }];
    assert.deepEqual(writes, [
      ["discover/sonarr/42", { ...filters, scope: "manual", root: "/two", revision: "new" }],
      find, find, ["request", { ticket: "single-use", index: 0 }],
    ]);
    assert.deepEqual(errors, []);
    console.log("Discover browser checks passed");
  } finally {
    await browser.close();
  }
}

main().catch(e => { console.error(e); process.exitCode = 1; });
