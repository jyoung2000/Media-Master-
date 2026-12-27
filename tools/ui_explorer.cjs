/* Run against an isolated mediaMaster instance with a scanned TV library.
 * Requires Playwright, MM_TEST_USER and MM_TEST_PASSWORD. The first TV folder
 * must contain a season folder with at least 12 videos. No media is edited. */
const { chromium } = require(process.env.PW || "playwright");
const assert = require("node:assert/strict");
const base = new URL(process.argv[2]);
assert(["localhost","127.0.0.1"].includes(base.hostname), "Use a local test instance");
const capture = process.env.MM_SCREENSHOTS;

async function main() {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const errors = [];
  page.on("pageerror", err => errors.push(err.message));
  page.setDefaultTimeout(6000);
  const btn = name => page.getByRole("button", { name, exact: true });
  const click = name => btn(name).click();
  // Large result sets can require typed confirmation, depending on settings.
  // Confirm only the two display operations exercised on this local fixture.
  const confirmView = async target => {
    const dialog = page.locator(".bulk-confirm[open]");
    await target.or(dialog).first().waitFor();
    if (await dialog.isVisible()) {
      const verb = await dialog.locator("strong").textContent();
      assert(["SORT", "FILTER"].includes(verb));
      await dialog.locator("input").fill(verb);
      await dialog.locator("button[type=submit]").click();
    }
    await target.waitFor();
  };
  const rows = page.locator(".list-rows .frow");
  const selected = page.locator(".list-rows .is-selected");
  const path = () => new URL(page.url()).searchParams.get("folder");
  const checkLayout = async (name) => {
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    if (capture) await page.screenshot({ path: capture + "/" + name + ".png", animations: "disabled" });
    const bad = await page.evaluate(() => {
      const issues = [];
      if (document.documentElement.scrollWidth > innerWidth + 1) issues.push("page width");
      for (const el of document.querySelectorAll(".list-title-row,.address-bar,.app-header,.files-main,.cell-status,.overview,.statusbar,.side-open,.pane-sheet,.jobs-list")) {
        if (el.clientWidth && el.scrollWidth > el.clientWidth + 2) issues.push(el.className);
      }
      const center = (el, axis) => {
        const r = el.getBoundingClientRect();
        return axis === "x" ? r.left + r.width / 2 : r.top + r.height / 2;
      };
      const aligned = (a, b, axis, name) => {
        if (!a?.offsetWidth || !b?.getBoundingClientRect().width) return;
        const delta = Math.abs(center(a, axis) - center(b, axis));
        if (delta > 1.5) issues.push(name + " off by " + delta.toFixed(1) + "px");
      };
      for (const el of document.querySelectorAll(".explorer-tool,.side-item:not(.folder-item),.lib-head,.chip,.pill-switch-row,.more-btn,.ctx-item,.nav-link")) {
        const axis = getComputedStyle(el).flexDirection === "column" ? "x" : "y";
        for (const child of el.querySelectorAll(":scope > :is(.glyph,svg,.view-label,.count,.pill-switch,.switch-label,.ctx-label)")) {
          aligned(el, child, axis, el.className);
        }
      }
      for (const el of document.querySelectorAll(".nav-link,.btn:not(.views-toggle),.chip,.ctx-item,.pill-switch-row,.fig")) {
        if (!el.offsetWidth || !el.offsetHeight) continue;
        const rects = [...el.childNodes].map(node => {
          if (node.nodeType === Node.ELEMENT_NODE) return node.getBoundingClientRect();
          const range = document.createRange();
          range.selectNodeContents(node);
          return range.getBoundingClientRect();
        }).filter(r => r.width && r.height);
        if (!rects.length) continue;
        const y = (Math.min(...rects.map(r => r.top)) + Math.max(...rects.map(r => r.bottom))) / 2;
        const x = (Math.min(...rects.map(r => r.left)) + Math.max(...rects.map(r => r.right))) / 2;
        if (Math.abs(y - center(el, "y")) > 2) issues.push(el.className + " text height");
        if (!el.matches(".ctx-item") && Math.abs(x - center(el, "x")) > 2) issues.push(el.className + " text width");
      }
      for (const el of document.querySelectorAll(".is-gallery .frow")) {
        aligned(el, el.querySelector(".name"), "x", "gallery name");
        aligned(el, el.querySelector(".thumb"), "x", "gallery poster");
      }
      for (const el of document.querySelectorAll(".list-table:not(.is-gallery) .frow:not(.group-row)")) {
        ["status","size","changed"].forEach((field, index) => {
          aligned(el.querySelector(".cell-" + field), document.querySelectorAll(".list-head .col-btn")[index + 1]?.parentElement, "x", field + " header");
        });
      }
      return [...new Set(issues)];
    });
    assert.deepEqual(bad, [], name + " overflow: " + bad.join(", "));
  };
  try {
    const login = await page.request.post(new URL("/api/v1/auth/login", base).href, {
      data: { username: process.env.MM_TEST_USER, password: process.env.MM_TEST_PASSWORD }
    });
    assert(login.ok());
    await page.goto(new URL("/?view=all", base).href);
    await rows.nth(2).waitFor();
    await checkLayout("library");
    await click("TV folders");
    const tv = page.locator(".lib .folder-item").first();
    await tv.click();
    await rows.nth(1).waitFor();
    const root = path();
    assert(root);
    await click("Gallery view");
    await page.locator(".is-gallery").waitFor();
    await page.waitForFunction(() => [...document.querySelectorAll(".thumb img")].every(el => el.complete));
    await click("TV folders");
    await page.waitForFunction(() => [...document.querySelectorAll(".thumb img")].every(el => el.complete));
    await checkLayout("tv-gallery");
    await rows.first().dblclick();
    await page.waitForURL(url => url.searchParams.get("folder") !== root);
    const show = path();
    await rows.first().dblclick();
    await page.waitForURL(url => url.searchParams.get("folder") !== show);
    const season = path();
    await rows.nth(11).waitFor();
    await click("Back");
    await page.waitForURL(url => url.searchParams.get("folder") === show);
    await click("Forward");
    await page.waitForURL(url => url.searchParams.get("folder") === season);
    await rows.first().click();
    await page.keyboard.press("Alt+ArrowUp");
    await page.waitForURL(url => url.searchParams.get("folder") === show);
    await click("Up one folder");
    await page.waitForURL(url => url.searchParams.get("folder") === root);
    await click("Back");
    await rows.first().dblclick();
    await rows.nth(11).waitFor();
    assert.equal(path(), season);
    await rows.first().click();
    await page.keyboard.press("ArrowRight");
    assert.equal(await selected.first().getAttribute("data-index"), "1");
    await page.keyboard.press("ArrowDown");
    assert(Number(await selected.first().getAttribute("data-index")) > 1);
    await page.keyboard.press("Escape");
    await click("List view");
    await rows.nth(2).click();
    await rows.nth(5).click({ modifiers: ["Shift"] });
    assert.equal(await selected.count(), 4);
    await rows.nth(3).click({ modifiers: ["Control"] });
    assert.equal(await selected.count(), 3);
    await page.keyboard.press("Escape");
    await page.locator(".col-btn").filter({ hasText: "Size" }).click();
    await confirmView(page.locator('[aria-sort="ascending"]').filter({hasText:"Size"}));
    assert.equal(new URL(page.url()).searchParams.get("order"), "size");
    await page.locator(".col-btn").filter({ hasText: "Size" }).click();
    await confirmView(page.locator('[aria-sort="descending"]').filter({hasText:"Size"}));
    assert.equal(new URL(page.url()).searchParams.get("dir"), "desc");
    await rows.nth(2).waitFor();
    const search = page.locator("#files-search");
    await page.keyboard.press("Control+f");
    assert(await search.evaluate(el => el === document.activeElement));
    await search.fill("unlikely-to-match-anything-040");
    await confirmView(page.locator(".empty"));
    assert(new URL(page.url()).searchParams.has("q"));
    await search.fill("");
    await rows.nth(2).waitFor();
    await click("Refresh");
    await rows.nth(2).click({ button: "right" });
    await page.getByRole("menuitem", { name: /Find better/ }).waitFor();
    await checkLayout("context-menu");
    await page.getByRole("menuitem", {name:"Filter",exact:true}).hover();
    const sub = page.locator(".ctx-sub");
    await sub.waitFor();
    assert(await sub.evaluate(el => {
      const r = el.getBoundingClientRect();
      return r.bottom <= innerHeight && r.right <= innerWidth && r.top >= 0 && r.left >= 0;
    }));
    await page.keyboard.press("ArrowLeft");
    await sub.waitFor({state:"hidden"});
    await page.keyboard.press("Escape");
    await page.getByRole("menu").waitFor({ state: "hidden" });
    await click("Details pane");
    assert(!(await page.locator(".pane").isVisible()));
    await click("Sidebar");
    assert(!(await page.locator(".side").isVisible()));
    await page.reload();
    await rows.nth(2).waitFor();
    assert(!(await page.locator(".side").isVisible()));
    await click("Sidebar");
    await click("Details pane");
    await rows.first().click();
    await page.keyboard.press("End");
    await page.waitForFunction(() => document.querySelector(".list-scroll").scrollTop > 0 && document.activeElement.matches(".frow.is-selected"));
    await page.keyboard.press("Home");
    await page.waitForFunction(() => document.querySelector(".list-scroll").scrollTop === 0 && document.activeElement.dataset.index === "0");
    await page.keyboard.press("Escape");
    await page.locator('[aria-controls="jobs-list"]').click();
    await page.locator(".jobs-list").waitFor();
    await checkLayout("jobs");
    await page.keyboard.press("Escape");
    await page.locator(".jobs-list").waitFor({ state: "hidden" });
    await page.locator(".address-path button.crumb").first().click();
    await page.waitForURL(url => url.searchParams.get("folder") === root);
    await rows.nth(1).waitFor();
    await checkLayout("tv-list");
    await page.emulateMedia({ colorScheme: "dark" });
    await click("Gallery view");
    for (const width of [1280, 1091, 1024, 768, 390, 320]) {
      await page.setViewportSize({ width, height: 844 });
      await checkLayout("gallery-" + width);
    }
    await click("Views and folders");
    await page.locator(".side-open").waitFor();
    await page.locator(".side-item").filter({hasText:"All files"}).first().click();
    await page.locator(".side-open").waitFor({ state:"hidden" });
    await click("List view");
    await rows.first().click();
    await checkLayout("mobile-detail");
    await click("Close details");
    await checkLayout("mobile-list");
    for (const width of [390, 1280]) {
      await page.setViewportSize({ width, height: 844 });
      for (const name of ["History", "Shared Links", "Settings"]) {
        await page.getByRole("navigation", { name: "Screens" }).getByRole("link", { name, exact: true }).click();
        await page.locator("main h1").filter({hasText:name}).first().waitFor();
        await checkLayout(name.toLowerCase().replace(" ", "-") + "-" + width);
      }
    }
    assert.equal(await page.getByRole("switch", { name: "Preview mode" }).count(), 0);
    await page.getByRole("link", { name: "Undo changes", exact: true }).click();
    const undoOnly = page.getByRole("checkbox", { name: "Can be reverted" });
    assert(await undoOnly.isChecked());
    const historySearch = page.getByRole("searchbox", { name: "Search by file name or path" });
    await historySearch.fill("missing-explorer-fixture-7162");
    await click("Search");
    await page.getByText("No change matches these filters.").waitFor();
    await page.reload();
    assert(await undoOnly.isChecked());
    assert.equal(await historySearch.inputValue(), "missing-explorer-fixture-7162");
    await page.getByRole("navigation", { name: "Screens" }).getByRole("link", { name: "History", exact: true }).click();
    await page.waitForURL(url => url.pathname === "/history" && !url.search);
    await page.waitForFunction(() => document.querySelector(".hs-filters input[type=search]")?.value === "");
    assert(!(await undoOnly.isChecked()));
    assert.deepEqual(errors, []);
    console.log("PASS Explorer navigation, gallery, selection, sort, search, menu, panes, shortcuts, scroll and responsive layouts");
  } catch (err) {
    console.error(page.url(), errors);
    if (capture) await page.screenshot({ path: capture + "/explorer-fail.png" });
    throw err;
  } finally {
    await browser.close();
  }
}
main().catch(err => { console.error(err); process.exitCode = 1; });
