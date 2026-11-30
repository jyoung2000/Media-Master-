#!/usr/bin/env node
/* Phase 10 browser checklist for the Files / History / Settings screens (UI_FILES, plan §10,
 * UI_SPEC v4), driven in Chromium against a live mediaMaster server with the fixture library
 * that tools/ui_files_prep.py builds.
 *
 *   node tools/ui_files.cjs BASE_URL USERNAME PASSWORD [a|b|c|all]
 *   env MM_FIXTURE_DIR = the fixture data dir (the one ui_files_prep.py was given)
 *
 * Groups (each under 170 s on 2 CPUs; tools/check_phase10.sh runs them as 6a1, 6a2, 6a3, 6a4):
 *   a  items 1, 2, 4, 8, 10, 13   (navigation, sizes, buttons, folder size, Settings, phone)
 *   b  items 3, 11, 12            (menus, polish rule, drag and selection)
 *   c  items 7, 9, and 2.4 to 2.6 (the activity bar on a real job, live updates, live figures)
 *   d  items 5, 6, 14             (actions from the menu in Files, the History tab, the Quarantine rows)
 *
 * Prints one "PASS  ui-files N.M title" / "FAIL ..." line per check with the value it saw.
 * On a missing Playwright or Chromium it prints one SKIP line with the reason and exits 3.
 * Exit 0 when all pass, 1 when any fails. */
"use strict";

const fs = require("fs");
const path = require("path");

let chromium;
try {
  ({ chromium } = require("playwright"));
} catch (e) {
  console.log("SKIP  ui-files: Playwright is not installed here, so the browser checklist cannot run");
  process.exit(3);
}

const [BASE, USER, PASS, GROUP = "all"] = process.argv.slice(2);
const FIXTURES = process.env.MM_FIXTURE_DIR || "";
// Four groups, each under 170 s on 2 CPUs: a (items 1, 2, 4, 8, 10, 13), b (3, 11, 12), c (7 and 9, and
// item 2's live changes 2.4 to 2.6, 5.3 which reads 2.6's menu compress), d (5 and 6).
const GROUPS = { a: [1, 2, 4, 8, 10, 13], b: [3, 11, 12], c: [7, 9], d: [5, 6, 14] };
const wanted = (n) => GROUP === "all" ? Object.values(GROUPS).flat().includes(n) : (GROUPS[GROUP] || []).includes(n);
const NAMES = fs.existsSync(path.join(FIXTURES, "names.json")) ? JSON.parse(fs.readFileSync(path.join(FIXTURES, "names.json"), "utf8")) : {};
const results = [];
const report = (id, title, ok, detail) => {
  results.push(ok);
  console.log(`${ok ? "PASS" : "FAIL"}  ui-files ${id} ${title}${detail ? ` (${detail})` : ""}`);
};

// The same figure the screen prints (lib/format.ts formatSize).
function formatSize(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let v = bytes / 1024;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
  return `${Number(v.toPrecision(3))} ${units[i]}`;
}

// Bytes of every file under a folder on disk (the sum the screen's figures must equal).
function diskBytes(dir) {
  let total = 0;
  if (!fs.existsSync(dir)) return 0;
  for (const ent of fs.readdirSync(dir, { withFileTypes: true })) {
    const p = path.join(dir, ent.name);
    total += ent.isDirectory() ? diskBytes(p) : fs.statSync(p).size;
  }
  return total;
}

async function main() {
  let browser;
  try {
    browser = await chromium.launch();
  } catch (e) {
    console.log("SKIP  ui-files: Chromium for Playwright could not start (" + String(e.message).split("\n")[0].slice(0, 120) + ")");
    process.exit(3);
  }
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  const page = await ctx.newPage();
  page.setDefaultTimeout(15000);
  // `group` names the item whose group runs the check, when the check needs the flow of another item
  // (2.4 to 2.6 are item 2's live-change checks, and they need items 7 and 9's flows: group c runs them).
  const check = async (id, title, fn, group) => {
    if (!wanted(group ?? Number(String(id).split(".")[0]))) return;
    try {
      const r = await fn();
      const [ok, detail] = Array.isArray(r) ? r : [!!r, ""];
      report(id, title, ok, detail);
    } catch (e) {
      report(id, title, false, String(e.message || e).split("\n")[0].slice(0, 200));
      // A screenshot of the page at the failure, when MM_FAIL_SHOTS names a folder (debugging aid).
      if (process.env.MM_FAIL_SHOTS) await page.screenshot({ path: `${process.env.MM_FAIL_SHOTS}/fail-${id}.png` }).catch(() => {});
    }
  };
  const SHOTS = process.env.MM_SHOTS;
  const shot = async (name) => { if (SHOTS) await page.screenshot({ path: `${SHOTS}/${name}.png` }); };
  const at = async (w, h) => page.setViewportSize({ width: w, height: h });
  // Buttons and bordered controls on the page, with the text the reader sees.
  const controls = (scope) => scope.locator('button, a, [role="button"], input, select').evaluateAll((els) =>
    els.map((el) => ({ tag: el.tagName, name: (el.innerText || el.getAttribute("aria-label") || el.value || "").trim().slice(0, 40), rect: el.getBoundingClientRect().toJSON() })));
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  await page.goto(`${BASE}/login`);
  await page.getByLabel("Username").fill(USER);
  await page.getByLabel("Password").fill(PASS);
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.waitForSelector(".app-header");

  // ---- 1. Navigation ------------------------------------------------------------------------
  await check("1.1", "header has exactly three links: Files, History, Settings", async () => {
    await page.goto(`${BASE}/`);
    await page.waitForFunction(() => document.querySelectorAll(".app-header .header-links a").length > 0);
    const names = await page.locator(".app-header .header-links a").allInnerTexts();
    const ok = JSON.stringify(names.map((s) => s.trim())) === JSON.stringify(["Files", "History", "Settings"]);
    return [ok, JSON.stringify(names)];
  });
  await check("1.2", "/compress lands in Files at /?view=compress&kind=video", async () => {
    await page.goto(`${BASE}/compress`);
    await page.waitForURL(/view=compress/);
    const u = new URL(page.url());
    return [u.pathname === "/" && u.searchParams.get("view") === "compress" && u.searchParams.get("kind") === "video", u.pathname + u.search];
  });
  await check("1.3", "/quarantine lands in Files at /?view=quarantine", async () => {
    await page.goto(`${BASE}/quarantine`);
    await page.waitForURL(/view=quarantine/);
    const u = new URL(page.url());
    return [u.pathname === "/" && u.searchParams.get("view") === "quarantine", u.pathname + u.search];
  });
  await check("1.4", "/history is the History tab", async () => {
    await page.goto(`${BASE}/history`);
    const cur = await page.locator('.app-header .header-links a[aria-current="page"]').innerText().catch(() => "");
    return [new URL(page.url()).pathname === "/history" && cur.trim() === "History", `url ${new URL(page.url()).pathname}, current "${cur.trim()}"`];
  });

  // ---- 2. Sub-header --------------------------------------------------------------------------
  await check("2.1", "sub-header shows TV, Movies, Anime and Quarantine on every tab", async () => {
    const seen = [];
    for (const p of ["/", "/history", "/settings"]) {
      await page.goto(`${BASE}${p}`);
      await page.waitForFunction(() => document.querySelectorAll("nav.subheader .fig").length >= 4, null, { timeout: 15000 });
      const texts = await page.locator("nav.subheader .fig").allInnerTexts();
      seen.push(`${p}:${texts.map((t) => t.split(" ")[0]).join("/")}`);
      if (!["TV", "Movies", "Anime", "Quarantine"].every((k) => texts.some((t) => t.startsWith(k)))) return [false, seen.join(" ")];
    }
    return [true, seen.join(" ")];
  });
  await check("2.2", "each sub-header figure equals the fixture folder size on disk", async () => {
    await page.goto(`${BASE}/`);
    await page.waitForFunction(() => [...document.querySelectorAll("nav.subheader .fig")]
      .filter((e) => /^(TV|Movies|Anime)/.test(e.textContent)).length >= 3 && [...document.querySelectorAll("nav.subheader .fig")]
      .filter((e) => /^(TV|Movies|Anime)/.test(e.textContent)).every((e) => /\d|Not checked/.test(e.textContent)), null, { timeout: 15000 });
    const texts = await page.locator("nav.subheader .fig").allInnerTexts();
    const want = { TV: "tv", Movies: "movie", Anime: "anime" };
    const seen = [];
    let ok = true;
    for (const [label, sub] of Object.entries(want)) {
      const t = texts.find((x) => x.startsWith(label)) || "";
      const disk = formatSize(diskBytes(path.join(FIXTURES, "lib", label === "Movies" ? "Movies" : label)));
      const shown = t.slice(label.length).replace(/^ /, "").replace(/^Not checked yet$/, "");
      seen.push(`${label} shows "${shown}" disk "${disk}"`);
      if (shown !== disk) ok = false;
    }
    return [ok && !!FIXTURES, seen.join("; ") || "no FIXTURES dir (MM_FIXTURE_DIR)"];
  });
  await check("2.3", "each sub-header figure is reachable with Tab", async () => {
    await page.goto(`${BASE}/`);
    await page.locator("nav.subheader .fig").first().waitFor();
    const focusable = await page.locator("nav.subheader .fig").evaluateAll((els) => els.every((el) => el.tagName === "BUTTON" && el.tabIndex >= 0));
    return [focusable, focusable ? "all are buttons" : "some figure is not a focusable button"];
  });

  // ---- 4. No action button outside the menu --------------------------------------------------
  await check("4.1", "activity bar buttons are only Pause or Resume, Stop, and the Jobs control", async () => {
    await page.goto(`${BASE}/`);
    const bar = page.locator(".activity-bar, [aria-label='Activity'], .activity").first();
    await bar.waitFor();
    const names = (await controls(bar)).map((c) => c.name);
    const allowed = (n) => /^(Pause|Resume|Stop)$/.test(n) || /^Jobs/.test(n);
    return [names.length > 0 && names.every(allowed), JSON.stringify(names)];
  });
  const ACTION_WORDS = /^(Delete|Rename|Sort|Scan|Compress|Filter|Restore|Remove|Lock|Unlock|Download|Look for duplicates|Make smaller|Optimize|Test)\b/i;
  await check("4.2", "list header holds Actions (with a selection), search and sort controls, and no other action", async () => {
    await page.goto(`${BASE}/`);
    await page.locator('.frow[data-key^="f:"]').first().waitFor();
    await page.locator('.frow[data-key^="f:"]').first().click();
    const header = page.locator(".list-head-block");
    const names = (await controls(header)).map((c) => c.name);
    const ok = names.includes("Actions") && names.filter((n) => ACTION_WORDS.test(n) && n !== "Actions").length === 0
      && (await page.locator(".list-search input[type=search], .list-search input").count()) > 0;
    return [ok, JSON.stringify(names)];
  });
  await check("4.3", "the pane has an Actions button and no other action outside the menu", async () => {
    await page.goto(`${BASE}/`);
    await page.locator('.frow[data-key^="f:"]').first().waitFor();
    await page.locator('.frow[data-key^="f:"]').first().click();
    const pane = page.locator('aside.pane[aria-label="Details"]');
    await pane.waitFor();
    const names = (await controls(pane)).map((c) => c.name);
    return [names.includes("Actions") && names.filter((n) => ACTION_WORDS.test(n)).length === 0, JSON.stringify(names)];
  });

  // ---- 8. Folder size in the sidebar ----------------------------------------------------------
  await check("8.1", "a folder's size in the sidebar equals the fixture folder on disk", async () => {
    await page.goto(`${BASE}/`);
    await page.locator(".folder-item").first().waitFor();
    const items = await page.locator(".folder-item").evaluateAll((els) => els.map((el) => ({
      name: el.querySelector(".folder-name")?.textContent || "", count: el.querySelector(".count")?.textContent || "" })));
    const big = items.find((i) => /Breaking Bad|TV/.test(i.name)) || items[0];
    const sizeText = (big?.count || "").split("·").pop().trim();
    const diskTv = formatSize(diskBytes(path.join(FIXTURES, "lib", "TV")));
    return [!!big && !!FIXTURES && sizeText === diskTv, `folder ${big?.name} shows "${sizeText}"; TV on disk "${diskTv}"`];
  });

  // ---- 10. Settings ---------------------------------------------------------------------------
  await check("10.1", "Settings has Compress, History and Quarantine cards; Files and History have none of them", async () => {
    await page.goto(`${BASE}/settings`);
    await page.waitForSelector("main h2, main h3, main section");
    await page.waitForSelector("#h-compress", { timeout: 20000 }).catch(() => {});
    const heads = await page.locator("main h2, main h3").allInnerTexts();
    const has = ["Compress", "History", "Quarantine"].map((w) => heads.some((h) => h.trim().startsWith(w)));
    await page.goto(`${BASE}/history`);
    const histHeads = await page.locator("main h2").allInnerTexts();
    return [has.every(Boolean) && !histHeads.some((h) => /^Compress/.test(h.trim())), `settings heads ${JSON.stringify(heads.slice(0, 12))}`];
  });

  // ---- 13. Phone ------------------------------------------------------------------------------
  await check("13.1", "no sideways scroll at 390 px on Files, History and Settings", async () => {
    await at(390, 844);
    const seen = [];
    let ok = true;
    for (const p of ["/", "/history", "/settings"]) {
      await page.goto(`${BASE}${p}`);
      await sleep(300);
      const sw = await page.evaluate(() => [document.documentElement.scrollWidth, document.documentElement.clientWidth]);
      seen.push(`${p} ${sw[0]}>${sw[1]}`);
      if (sw[0] > sw[1]) ok = false;
    }
    await at(1280, 900);
    return [ok, seen.join(" ")];
  });
  await check("13.2", "touch targets are at least 44 px at 390 px (buttons and links in the list header and sub-header)", async () => {
    await at(390, 844);
    await page.goto(`${BASE}/`);
    await sleep(300);
    const small = await page.locator("nav.subheader .fig, .app-header .header-links a").evaluateAll((els) =>
      els.filter((el) => { const r = el.getBoundingClientRect(); return r.width > 0 && (r.height < 44 || r.width < 44); })
        .map((el) => `${el.textContent.trim().slice(0, 20)}:${Math.round(el.getBoundingClientRect().height)}`));
    await at(1280, 900);
    return [small.length === 0, small.length ? `small: ${small.join(", ")}` : "all at least 44 px"];
  });

  await check("13.3", "at 390 px each file row shows its status word (a word and a colour on every row)", async () => {
    await at(390, 844);
    await page.goto(`${BASE}/?view=all`);
    await page.locator('.frow[data-key^="f:"]').first().waitFor();
    await sleep(300);
    const rows = await page.locator('.frow[data-key^="f:"]').evaluateAll((els) => els.slice(0, 12).filter((el) => el.querySelector(".cell-state, .cell-status") && !el.querySelector(".thumb-folder"))
      .map((el) => ({ name: (el.querySelector(".name")?.textContent || "").slice(0, 24), status: (el.querySelector(".cell-status")?.textContent || "").trim(), shown: getComputedStyle(el.querySelector(".cell-status") || el).display })));
    await at(1280, 900);
    const blank = rows.filter((r) => !r.status || r.shown === "none");
    return [rows.length > 0 && blank.length === 0, blank.length ? `no status word on ${blank.length} of ${rows.length} rows, e.g. ${JSON.stringify(blank[0])}` : `${rows.length} rows, each with a status word`];
  });

  // ---- 3. Menu ------------------------------------------------------------------------------
  const menuNames = async () => {
    const m = page.getByRole("menu").first();
    await m.waitFor({ timeout: 8000 });
    return m.locator('[role="menuitem"]').evaluateAll((els) => els.map((el) => ({
      name: el.textContent.replace(/▸/g, "").trim(), off: el.getAttribute("aria-disabled") === "true" })));
  };
  const closeMenu = async () => { await page.keyboard.press("Escape"); await sleep(150); };
  const REQUIRED = [/^Scan$/, /^Sort/, /^Rename/, /^Look for duplicates$/, /^Filter$/, /^(Compress|Check what can be made smaller)/];
  const missing = (items) => REQUIRED.filter((re) => !items.some((i) => re.test(i.name))).map(String);
  const rowOf = (text) => page.locator('.frow[data-key^="f:"]', { hasText: text }).first();
  // A click on the row's left part: its centre can land on the row's More button.
  const rowClick = (text, opts = {}) => rowOf(text).click(opts.button === "right" ? opts : { ...opts, position: { x: 60, y: 12 } });
  // A series is a group row in the status views, closed until it is opened (UI_SPEC v4 §2.4). After each
  // page load the closed groups are opened, so the episodes are on the page as file rows.
  const expandGroups = async () => {
    for (let i = 0; i < 30; i++) {
      const chev = page.locator('.frow.group-row .group-chev[aria-expanded="false"]');
      if (!(await chev.count())) break;
      await chev.first().click();
      await page.waitForTimeout(200);
    }
  };
  const origGoto = page.goto.bind(page);
  page.goto = async (u, o) => {
    const r = await origGoto(u, o);
    await page.waitForSelector(".frow", { timeout: 8000 }).catch(() => {});
    await page.waitForTimeout(300);
    await expandGroups().catch(() => {});
    return r;
  };

  // the folder rows are the subfolders of an open folder (?folder=, GET /browse/folder)
  const TV_FOLDER = `${BASE}/?folder=${encodeURIComponent(path.join(FIXTURES, "lib", "TV"))}`;
  await check("3.1", "right-click a folder: the menu shows Scan, Sort, Rename or Rename to the pattern, Look for duplicates, Filter and Compress", async () => {
    await page.goto(TV_FOLDER);
    const folder = page.locator(".frow", { has: page.locator(".thumb-folder") }).first();
    await folder.waitFor();
    await folder.click({ button: "right" });
    const items = await menuNames();
    await closeMenu();
    const miss = missing(items);
    return [miss.length === 0, miss.length ? `missing ${miss.join(" ")}; saw ${items.map((i) => i.name).join(" | ")}` : items.map((i) => i.name).join(" | ")];
  });
  await check("3.2", "right-click a selection of several files: the same items", async () => {
    await page.goto(`${BASE}/`);
    await rowClick("Breaking Bad - S01E01");
    await rowClick("Breaking Bad - S01E02", { modifiers: ["Control"] });
    await rowClick("Breaking Bad - S01E03", { modifiers: ["Control"] });
    await rowClick("Breaking Bad - S01E03", { button: "right" });
    const items = await menuNames();
    await closeMenu();
    const miss = missing(items);
    return [miss.length === 0, miss.length ? `missing ${miss.join(" ")}` : `${items.length} items`];
  });
  await check("3.3", "right-click a single file: Sort this file, Rename, Rename to the pattern, Look for duplicates, Filter, Compress", async () => {
    await page.goto(`${BASE}/?q=${encodeURIComponent(NAMES.compress || "Twö")}`);
    await rowOf(NAMES.compress || "Twö Subs").waitFor();
    await rowOf(NAMES.compress || "Twö Subs").click({ button: "right" });
    const items = await menuNames();
    await closeMenu();
    const miss = [/^Sort/, /^Rename/, /^Look for duplicates$/, /^Filter$/, /^(Compress|Check what can be made smaller)/].filter((re) => !items.some((i) => re.test(i.name))).map(String);
    return [miss.length === 0, miss.length ? `missing ${miss.join(" ")}; saw ${items.map((i) => i.name).join(" | ")}` : `${items.length} items`];
  });
  await check("3.4", "Shift+F10 on a focused row opens the same menu", async () => {
    await page.goto(`${BASE}/`);
    await rowClick(NAMES.compress || "Twö Subs");
    await page.keyboard.press("Shift+F10");
    const items = await menuNames();
    await closeMenu();
    return [items.length > 0, `${items.length} items`];
  });
  await check("3.5", "the row's More actions button opens the menu, and Escape returns focus to it", async () => {
    await page.goto(`${BASE}/`);
    const row = rowOf(NAMES.compress || "Twö Subs");
    await row.hover();
    const more = row.getByRole("button", { name: /More actions for/ });
    await more.click();
    const items = await menuNames();
    await page.keyboard.press("Escape");
    await sleep(200);
    const back = await more.evaluate((el) => el === document.activeElement);
    return [items.length > 0 && back, `${items.length} items; focus back on More: ${back}`];
  });
  await check("3.6", "Actions in the list header opens the menu for the selection", async () => {
    await page.goto(`${BASE}/`);
    await rowClick("Breaking Bad - S01E01");
    await page.locator(".list-selected button", { hasText: "Actions" }).first().click();
    const items = await menuNames();
    await closeMenu();
    return [items.length > 0, `${items.length} items`];
  });
  await check("3.7", "at 390 px the menu opens from a long press and from More", async () => {
    const tctx = await browser.newContext({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });
    const tp = await tctx.newPage();
    tp.setDefaultTimeout(15000);
    await tp.goto(`${BASE}/login`);
    await tp.getByLabel("Username").fill(USER);
    await tp.getByLabel("Password").fill(PASS);
    await tp.getByRole("button", { name: "Sign in" }).click();
    await tp.waitForSelector(".app-header");
    await tp.goto(`${BASE}/?q=${encodeURIComponent(NAMES.compress || "Twö")}`);
    const row = tp.locator(".frow", { hasText: NAMES.compress || "Twö Subs" }).first();
    await row.waitFor();
    const box = await row.boundingBox();
    const cdp = await tctx.newCDPSession(tp);
    const x = box.x + box.width / 2, y = box.y + box.height / 2;
    await cdp.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [{ x, y }] });
    await sleep(900);
    await cdp.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
    const longOk = await tp.getByRole("menu").first().waitFor({ timeout: 3000 }).then(() => true, () => false);
    await tp.keyboard.press("Escape");
    await sleep(200);
    // the long press selected the row, so the pane is a sheet over the list (UI_SPEC v4 §2): its Close details
    // control closes it, as a phone user would, before the row's More is tapped (Escape only closes the menu)
    const closeSheet = tp.getByRole("button", { name: /^Close details/ });
    if (await closeSheet.count()) { await closeSheet.first().tap().catch(() => closeSheet.first().click()); await sleep(300); }
    const more = row.getByRole("button", { name: /More actions for/ });
    await more.tap().catch(() => more.click());
    const moreOk = await tp.getByRole("menu").first().waitFor({ timeout: 5000 }).then(() => true, () => false);
    await tctx.close();
    return [longOk && moreOk, `long press menu: ${longOk}; More menu: ${moreOk}`];
  });

  // ---- 11. Polish rule (measured on the screens the checklist visits) --------------------------
  const polish = async (label) => page.evaluate((where) => {
    const bad = [];
    // menu items are measured by the menu's own geometry (they are rows of a list, not controls)
    const btns = [...document.querySelectorAll("button, a.btn, [role=button], .btn, input[type=button], input[type=submit]")]
      .filter((el) => el.getAttribute("role") !== "menuitem")
      // a picture button (the pane's poster: its label is aria-label, the picture is the content)
      .filter((el) => !el.classList.contains("poster"))
      .filter((el) => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0 && getComputedStyle(el).visibility !== "hidden"; });
    for (const el of btns) {
      const cs = getComputedStyle(el);
      const r = el.getBoundingClientRect();
      const name = (el.textContent || el.getAttribute("aria-label") || el.tagName).trim().slice(0, 24) || el.tagName;
      // the label is one line: its text rects share one top
      // The label: the whole button, except a History row (its title line; the detail line under it
      // is a second line by design) and a menu item with a submenu (its text, not the arrow).
      const labelNode = el.matches(".hs-row-main") ? (el.querySelector(".hs-row-title") || el)
        : el.getAttribute("role") === "menuitem" ? ([...el.childNodes].find((n) => !(n.classList && n.classList.contains("ctx-arrow"))) || el) : el;
      const range = document.createRange();
      range.selectNodeContents(labelNode);
      const rects = [...range.getClientRects()].filter((q) => q.height > 0 && q.width > 0);
      const lh = parseFloat(cs.lineHeight) || parseFloat(cs.fontSize) * 1.2;
      if (rects.length) {
        const span = Math.max(...rects.map((q) => q.bottom)) - Math.min(...rects.map((q) => q.top));
        if (span > lh * 1.25 + 1) bad.push(`${name}: label ${span.toFixed(0)} px tall, one line is ${lh.toFixed(0)} px`);
      }
      // label and icon centres within 1 px of the button's centre line
      const mid = r.top + r.height / 2;
      const text = [...range.getClientRects()].filter((q) => q.height > 0 && q.width > 0);
      if (text.length && !el.matches(".hs-row-main")) { // a History row's title sits above its detail line
        const tc = text.reduce((a, q) => a + q.top + q.height / 2, 0) / text.length;
        if (Math.abs(tc - mid) > 1) bad.push(`${name}: label centre ${tc.toFixed(1)} vs ${mid.toFixed(1)}`);
      }
      const icon = el.querySelector("svg, .ico, .icon");
      if (icon) {
        const ir = icon.getBoundingClientRect();
        if (ir.width && Math.abs(ir.top + ir.height / 2 - mid) > 1) bad.push(`${name}: icon centre off by ${(ir.top + ir.height / 2 - mid).toFixed(1)}`);
      }
      // a bordered control: all four widths equal and non-zero
      if (cs.borderTopStyle !== "none") {
        const w = [cs.borderTopWidth, cs.borderRightWidth, cs.borderBottomWidth, cs.borderLeftWidth];
        if (new Set(w).size !== 1 || parseFloat(w[0]) <= 0) bad.push(`${name}: borders ${w.join("/")}`);
      }
      // not cut by a clipping ancestor (a partly visible box counts as cut)
      for (let a = el.parentElement; a && a !== document.body; a = a.parentElement) {
        const ac = getComputedStyle(a);
        if (ac.overflowX === "visible" && ac.overflowY === "visible") continue;
        const ar = a.getBoundingClientRect();
        const inter = Math.max(0, Math.min(r.right, ar.right) - Math.max(r.left, ar.left)) * Math.max(0, Math.min(r.bottom, ar.bottom) - Math.max(r.top, ar.top));
        const inside = r.left >= ar.left - 1 && r.right <= ar.right + 1 && r.top >= ar.top - 1 && r.bottom <= ar.bottom + 1;
        if (inter > 0 && !inside) { bad.push(`${name}: cut by ${a.className.toString().slice(0, 30) || a.tagName}`); break; }
      }
    }
    // equal heights for buttons in one row
    const rows = new Map();
    for (const el of btns) {
      const r = el.getBoundingClientRect();
      const key = `${Math.round(r.top / 4)}:${el.parentElement?.className}`;
      rows.set(key, [...(rows.get(key) || []), r.height]);
    }
    for (const [k, hs] of rows) if (hs.length > 1 && Math.max(...hs) - Math.min(...hs) > 1) bad.push(`row ${k.slice(0, 40)}: heights ${hs.map((h) => h.toFixed(0)).join("/")}`);
    return { where, n: btns.length, bad: bad.slice(0, 6) };
  }, label);

  await check("11.1", "polish rule holds on the Files screen, its sub-header, bar and an open menu", async () => {
    await page.goto(`${BASE}/?q=${encodeURIComponent(NAMES.compress || "Twö")}`);
    await page.locator('.frow[data-key^="f:"]').first().waitFor();
    const r1 = await polish("files");
    await rowOf(NAMES.compress || "Twö Subs").click({ button: "right" });
    await menuNames();
    const r2 = await polish("menu");
    await closeMenu();
    const all = [r1, r2];
    const bad = all.flatMap((r) => r.bad.map((b) => `${r.where}: ${b}`));
    return [bad.length === 0, bad.length ? bad.join("; ") : `${all.map((r) => r.n).join("+")} controls measured`];
  });
  await check("11.2", "polish rule holds on the History and Settings screens", async () => {
    const out = [];
    for (const p of ["/history", "/settings"]) {
      await page.goto(`${BASE}${p}`);
      await sleep(400);
      out.push(await polish(p));
    }
    const bad = out.flatMap((r) => r.bad.map((b) => `${r.where}: ${b}`));
    return [bad.length === 0, bad.length ? bad.join("; ") : `${out.map((r) => r.n).join("+")} controls measured`];
  });

  // ---- 12. File-manager items ----------------------------------------------------------------
  await check("12.1", "a drag from row 0 to row 30 with auto-scroll selects exactly those 31 rows", async () => {
    await page.goto(`${BASE}/`);
    await rowOf("Breaking Bad - S01E01").waitFor();
    const first = page.locator('.frow[data-key^="f:"]').first();
    await first.waitFor();
    const b0 = await first.boundingBox();
    await page.mouse.move(b0.x + 200, b0.y + b0.height / 2);
    await page.mouse.down();
    const scroller = await page.locator(".list-scroll").first().boundingBox();
    await page.mouse.move(scroller.x + 200, scroller.y + scroller.height - 4, { steps: 8 });
    await sleep(1500);
    const boxSeen = await page.locator(".sel-box").count();
    const boxBorder = boxSeen ? await page.locator(".sel-box").first().evaluate((el) => getComputedStyle(el).borderTopColor) : "none";
    await sleep(300);
    // the row 30 places below the first (the order the API gives for name order); scroll until it is near
    const names = (await (await page.request.get(`${BASE}/api/v1/browse/files?view=all&order=name&limit=200`)).json()).items.map((i) => i.name);
    const target = names[30];
    for (let i = 0; i < 60; i++) {
      const st = await page.locator(".list-scroll").first().evaluate((el) => el.scrollTop);
      if (st >= 30 * 56 - 200) break;
      await sleep(150);
    }
    const r30 = page.locator(".frow", { hasText: target }).first();
    await r30.waitFor({ timeout: 8000 });
    const b30 = await r30.boundingBox();
    await page.mouse.move(b30.x + 200, b30.y + b30.height / 2, { steps: 6 });
    await page.mouse.up();
    await sleep(300);
    const title = await page.locator(".pane-title").first().innerText();
    const m = title.match(/^(\d+) items selected/);
    return [!!m && Number(m[1]) === 31 && boxSeen > 0 && boxBorder !== "none", `pane says "${title}" to "${target}"; box seen ${boxSeen}, border ${boxBorder}`];
  });
  await check("12.2", "Ctrl+click adds one row, Shift+click selects the range from the cursor", async () => {
    await page.goto(`${BASE}/`);
    await rowOf("The Office - S02E01").waitFor();
    await rowClick("The Office - S02E01");
    await rowClick("The Office - S02E05", { modifiers: ["Control"] });
    const ctrl = (await page.locator(".pane-title").first().innerText()).trim();
    await rowClick("The Office - S02E10", { modifiers: ["Shift"] });
    const shift = (await page.locator(".pane-title").first().innerText()).trim();
    // the range runs from the Ctrl-click's row (S02E05) to S02E10: six rows, the Ctrl-click's row included
    return [/^2 items/.test(ctrl) && Number(shift.match(/^(\d+)/)?.[1]) === 6, `ctrl: "${ctrl}"; shift: "${shift}"`];
  });
  await check("12.3", "after Ctrl+A the pane's count equals the view's count", async () => {
    await page.goto(`${BASE}/`);
    await rowOf("Breaking Bad - S01E01").waitFor();
    await rowClick("Breaking Bad - S01E01");
    await page.keyboard.press("Control+a");
    await sleep(300);
    const pane = (await page.locator(".pane-title").first().innerText()).match(/^(\d+)/);
    const view = (await page.locator(".list-count").first().innerText()).match(/^([\d,]+)/);
    const p = pane ? Number(pane[1]) : -1;
    const v = view ? Number(view[1].replace(/,/g, "")) : -2;
    return [p === v && p > 0, `pane ${p}, view ${v}`];
  });
  await check("12.4", "a sorted row's background differs from an unsorted row's", async () => {
    await page.goto(`${BASE}/`);
    await rowOf("Breaking Bad - S01E01").waitFor();
    const sortedBg = await page.locator(".frow.is-sorted").first().evaluate((el) => getComputedStyle(el).backgroundColor).catch(() => null);
    const plainBg = await page.locator(".frow:not(.is-sorted):not(.is-selected)").first().evaluate((el) => getComputedStyle(el).backgroundColor).catch(() => null);
    return [!!sortedBg && sortedBg !== plainBg, `sorted ${sortedBg} vs plain ${plainBg}`];
  });
  await check("12.5", "Rename and Delete are disabled for a library folder, Rename for a two-item selection; Rename and Delete for a locked file", async () => {
    // a library folder: its row in the sidebar's folder list (UI_SPEC v4 §2.6: Rename and Delete disabled)
    await page.goto(`${BASE}/`);
    const head = page.locator(".folder-item", { hasText: "lib/TV" }).first();
    await head.waitFor();
    await head.click({ button: "right" });
    const lib = (await menuNames()).filter((i) => /^(RenameF2|Rename=|Rename$|Delete)/.test(i.name)).map((i) => `${i.name}=${i.off ? "off" : "on"}`);
    await closeMenu();
    await page.goto(`${BASE}/?q=${encodeURIComponent("Breaking Bad - S01E0")}`);
    await rowOf("Breaking Bad - S01E01").waitFor();
    await rowClick("Breaking Bad - S01E01");
    await rowClick("Breaking Bad - S01E02", { modifiers: ["Control"] });
    await rowOf("Breaking Bad - S01E02").click({ button: "right" });
    const two = (await menuNames()).filter((i) => /^(RenameF2|Rename$)/.test(i.name)).map((i) => `${i.name}=${i.off ? "off" : "on"}`);
    await closeMenu();
    await page.goto(`${BASE}/?q=${encodeURIComponent(NAMES.locked || "Locked")}`);
    await rowOf(NAMES.locked || "Locked Film").click({ button: "right" });
    const locked = await menuNames();
    await closeMenu();
    const lockedOff = locked.filter((i) => i.off).map((i) => i.name);
    const folderOff = lib.length > 0 && lib.every((s) => s.endsWith("=off"));
    const twoOff = two.length > 0 && two.every((s) => s.endsWith("=off"));
    const lockOff = lockedOff.some((n) => /^Rename/.test(n)) && lockedOff.some((n) => /^Delete/.test(n));
    return [folderOff && twoOff && lockOff, `library folder ${lib.join(",")}; two ${two.join(",")}; locked off: ${lockedOff.join(",")}`];
  });
  await check("12.6", "Delete shows the dialog and nothing moves until it is confirmed", async () => {
    await page.goto(`${BASE}/`);
    await page.goto(`${BASE}/?q=${encodeURIComponent(NAMES.old || "Old")}`);
    await rowOf(NAMES.old || "Old Film").waitFor();
    await rowOf(NAMES.old || "Old Film").click({ button: "right" });
    const del = page.getByRole("menuitem", { name: /^Delete/ }).first();
    await del.click();
    const dlg = page.locator('[role="alertdialog"], [role="dialog"]').first();
    await dlg.waitFor();
    const text = (await dlg.innerText()).trim().slice(0, 120);
    await page.getByRole("button", { name: /^Cancel$/ }).first().click();
    await sleep(300);
    const stillThere = !!FIXTURES && fs.existsSync(path.join(FIXTURES, "lib", "Movies", "Old Film (1999)", NAMES.old || "?"));
    return [stillThere && text.length > 0, `dialog: "${text.replace(/\n/g, " ")}"; file on disk: ${stillThere}`];
  });
  await check("12.7", "the Matched-to block shows series, season and episode and a link with its href", async () => {
    await page.goto(`${BASE}/`);
    await rowOf("Breaking Bad - S01E01").waitFor();
    await rowClick("Breaking Bad - S01E01");
    const block = page.locator('section.matched[aria-label="Matched to"]');
    await block.waitFor({ timeout: 8000 }).catch(() => {});
    if (!(await block.count())) return [false, "no Matched to block for Breaking Bad - S01E01 (no metadata source answered?)"];
    const text = (await block.innerText()).replace(/\s+/g, " ");
    const href = await block.locator("a").first().getAttribute("href").catch(() => null);
    return [/Breaking Bad/.test(text) && /S01|Season 1|Season 01/.test(text) && /E01|Episode 1|1x01/.test(text) && !!href && /^https?:\/\//.test(href), `block: "${text.slice(0, 120)}"; href ${href}`];
  });

  // ---- 7. Activity bar on a real job (the long video, compressed from its menu) -------------------
  const bar = () => page.locator("section.activity");
  let pauseRes = null; // item 7.2 pauses the encode once, in the middle, and records what it saw
  let reloadRes = null; // item 7.2 also reloads the page once, mid-job, and measures the bar on each tab
  let live9 = null; // item 9.1 records the Quarantine figure before, after a delete, and after a restore (item 2.4, 2.5)
  let menuCompress = null; // item 2.6's compress, started from the menu in Files: the URL and the confirmation (item 5.3)
  const jobsNow = async () => (await (await page.request.get(`${BASE}/api/v1/activity`)).json());
  let started = false;
  await check("7.1", "Compress the long video from its menu: the confirmation, then the job in the bar, counting with no percentage first", async () => {
    // the candidates come from "Check what can be made smaller" (Compress submenu) on the file first
    const PAUSE = NAMES.pause || "Pause Film";
    await page.goto(`${BASE}/?q=${encodeURIComponent(PAUSE)}`);
    await rowOf(PAUSE).waitFor({ timeout: 15000 });
    await rowOf(PAUSE).click({ button: "right" });
    await page.getByRole("menuitem", { name: /^Compress$/ }).first().hover();
    await page.getByRole("menuitem", { name: /^Check what can be made smaller/ }).first().click();
    for (let i = 0; i < 120; i++) {
      const c = await (await page.request.get(`${BASE}/api/v1/browse/files?view=compress&kind=video&limit=20`)).json();
      if ((c.items || []).some((x) => x.name === PAUSE)) break;
      await sleep(500);
    }
    await page.goto(`${BASE}/?view=compress&kind=video&q=${encodeURIComponent(PAUSE)}`);
    await rowOf(NAMES.pause || "Pause Film").waitFor({ timeout: 15000 });
    await rowOf(NAMES.pause || "Pause Film").click({ button: "right" });
    await page.getByRole("menuitem", { name: /^Compress$/ }).first().hover();
    await page.getByRole("menuitem", { name: /^Compress video/ }).first().click();
    const dlg = page.locator('[role="alertdialog"], [role="dialog"]').first();
    await dlg.waitFor();
    const askText = (await dlg.innerText()).replace(/\s+/g, " ").slice(0, 140);
    const buttons = await dlg.getByRole("button").allInnerTexts();
    const go = dlg.getByRole("button", { name: "Compress", exact: true });
    await go.click();
    started = true;
    await bar().locator(".activity-title").waitFor({ timeout: 20000 }).catch(() => {});
    if (!(await bar().locator(".activity-title").count())) return [false, "no job appeared in the bar within 20 s"];
    const words = (await bar().locator(".activity-words").innerText()).trim();
    const pn = await bar().locator('[role="progressbar"]').getAttribute("aria-valuenow");
    return [pn === null || /Counting/.test(words), `bar "${words}"; valuenow ${pn}; dialog "${askText.slice(0, 60)}" buttons ${JSON.stringify(buttons)}`];
  });
  await check("7.2", "the percentage never decreases (sampled every 200 ms) and ends at 100 with the job done", async () => {
    if (!started) return [false, "7.1 did not start the job"];
    const seen = [];
    const t0 = Date.now();
    let done = false;
    while (Date.now() - t0 < 150000) {
      const n = await bar().locator('[role="progressbar"]').count();
      if (!n) { done = true; break; }
      const v = await bar().locator('[role="progressbar"]').getAttribute("aria-valuenow");
      if (v !== null) seen.push(Number(v));
      // once, in the middle of the encode: Pause, the numbers stop; then, still paused, a reload
      // (the same job and numbers come back, and the bar sits in the same place on each tab); then Resume
      if (pauseRes === null && v !== null && Number(v) >= 15 && Number(v) <= 60) {
        const pauseBtn = bar().getByRole("button", { name: "Pause", exact: true });
        if (await pauseBtn.count()) {
          await pauseBtn.click();
          const t1 = Date.now();
          const stateIn = await bar().getByRole("button", { name: "Resume", exact: true }).waitFor({ timeout: 3000 }).then(() => Date.now() - t1, () => -1);
          const p1 = await bar().locator('[role="progressbar"]').getAttribute("aria-valuenow");
          await sleep(2000);
          const p2 = await bar().locator('[role="progressbar"]').getAttribute("aria-valuenow");
          const words = (await bar().locator(".activity-words").innerText()).trim();
          pauseRes = { stateIn, p1, p2, words, back: false };
          const title = (await bar().locator(".activity-title").innerText().catch(() => "")).trim();
          await page.reload();
          await bar().locator(".activity-title").waitFor({ timeout: 10000 }).catch(() => {});
          const title2 = (await bar().locator(".activity-title").innerText().catch(() => "")).trim();
          const v2 = await bar().locator('[role="progressbar"]').getAttribute("aria-valuenow").catch(() => null);
          const boxes = {};
          for (const path of ["/", "/history", "/settings"]) {
            await page.goto(`${BASE}${path}`);
            await bar().waitFor({ timeout: 10000 }).catch(() => {});
            const bb = await bar().boundingBox().catch(() => null);
            boxes[path] = bb ? [Math.round(bb.x), Math.round(bb.y), Math.round(bb.width), Math.round(bb.height)].join(",") : "none";
          }
          await page.goto(`${BASE}/`);
          await bar().waitFor({ timeout: 10000 }).catch(() => {});
          reloadRes = { same: title === title2, title, title2, v: p2, v2, boxes, sameBox: new Set(Object.values(boxes)).size === 1 };
          await bar().getByRole("button", { name: "Resume", exact: true }).click();
          pauseRes.back = await bar().getByRole("button", { name: "Pause", exact: true }).waitFor({ timeout: 5000 }).then(() => true, () => false);
        } else pauseRes = { none: true };
      }
      await sleep(200);
    }
    const drop = seen.some((v, i) => i > 0 && v < seen[i - 1]);
    const dropAt = seen.findIndex((v, i) => i > 0 && v < seen[i - 1]);
    const around = dropAt < 0 ? "" : `; around the drop ${seen.slice(Math.max(0, dropAt - 3), dropAt + 3).join(",")}`;
    const reached = seen.length ? seen[seen.length - 1] : -1;
    // The bar closes when the job ends, so the last sample can be a little under 100: the job record
    // is what says the end (done, every item and every byte).
    const act = await jobsNow();
    const rec = (act.finished_recent || []).find((j) => j.kind === "compress_video");
    const whole = !!rec && rec.status === "done" && rec.done_items === rec.total_items
      && (rec.done_bytes === undefined || rec.done_bytes === rec.total_bytes);
    return [seen.length > 0 && !drop && reached >= 90 && done && whole, `samples ${seen.length}; first ${seen[0]}, last ${reached}; decreased ${drop}${around}; bar gone ${done}; job record ${rec ? rec.status + " " + rec.done_items + "/" + rec.total_items : "none"}`];
  });
  await check("7.3", "Pause changes the bar within 1 s for an encode, the numbers stop, and Resume continues them", async () => {
    // measured inside 7.2, while the encode ran
    if (!pauseRes || pauseRes.none) return [false, "no Pause button seen while the encode ran between 15 and 60 %"];
    const ok = pauseRes.stateIn >= 0 && pauseRes.stateIn <= 1000 && pauseRes.p1 === pauseRes.p2 && pauseRes.back;
    return [ok, `Resume offered after ${pauseRes.stateIn} ms; numbers ${pauseRes.p1} -> ${pauseRes.p2} over 2 s; bar says "${pauseRes.words}"; resumed ${pauseRes.back}`];
  });

  // ---- 7.5 Stop ----------------------------------------------------------------------------------
  // Stop is asked first (the stated words: "Stops the encode. The unfinished file is discarded; the
  // original is not touched."). After it, the job is stopped, the original is the same file (size and
  // time) and no temporary file is left under the fixture data dir.
  const findNamed = (dir, name, acc = []) => {
    if (!dir || !fs.existsSync(dir)) return acc;
    for (const e of fs.readdirSync(dir, { withFileTypes: true })) {
      const p = path.join(dir, e.name);
      if (e.isDirectory()) findNamed(p, name, acc); else if (e.name === name) acc.push(p);
    }
    return acc;
  };
  const partialsIn = (dir, acc = []) => {
    if (!dir || !fs.existsSync(dir)) return acc;
    for (const e of fs.readdirSync(dir, { withFileTypes: true })) {
      const p = path.join(dir, e.name);
      if (e.isDirectory()) partialsIn(p, acc);
      else if (/mm-partial|mm-compress\.part|\.tmp$/i.test(e.name)) acc.push(p);
    }
    return acc;
  };
  const askDialog = () => page.locator('[role="alertdialog"], [role="dialog"]').first();
  await check("7.5", "Stop asks first; the job ends Stopped, the original file is unchanged, and no partial file is left", async () => {
    const STOP = NAMES.stop || "Stop Film (2024).mkv";
    const orig = findNamed(FIXTURES, STOP)[0];
    if (!orig) return [false, `no fixture file named ${STOP} under the data dir`];
    const st0 = fs.statSync(orig);
    await page.goto(`${BASE}/?q=${encodeURIComponent(STOP)}`);
    await rowOf(STOP).waitFor({ timeout: 15000 });
    await rowOf(STOP).click({ button: "right" });
    await page.getByRole("menuitem", { name: /^Compress$/ }).first().hover();
    await page.getByRole("menuitem", { name: /^Check what can be made smaller/ }).first().click();
    for (let i = 0; i < 120; i++) {
      const c = await (await page.request.get(`${BASE}/api/v1/browse/files?view=compress&kind=video&limit=20`)).json();
      if ((c.items || []).some((x) => x.name === STOP)) break;
      await sleep(500);
    }
    await page.goto(`${BASE}/?view=compress&kind=video&q=${encodeURIComponent(STOP)}`);
    await rowOf(STOP).waitFor({ timeout: 15000 });
    await rowOf(STOP).click({ button: "right" });
    await page.getByRole("menuitem", { name: /^Compress$/ }).first().hover();
    await page.getByRole("menuitem", { name: /^Compress video/ }).first().click();
    await askDialog().waitFor();
    await askDialog().getByRole("button", { name: "Compress", exact: true }).click();
    let mid = null;
    for (let t = 0; t < 240 && mid === null; t++) {
      await sleep(250);
      const v = await bar().locator('[role="progressbar"]').getAttribute("aria-valuenow").catch(() => null);
      if (v !== null && Number(v) >= 5 && Number(v) <= 80) mid = Number(v);
    }
    if (mid === null) return [false, "the encode never reached 5 to 80 % within 60 s"];
    const stopBtn = bar().getByRole("button", { name: "Stop", exact: true });
    await stopBtn.click();
    await askDialog().waitFor({ timeout: 5000 });
    const asked = (await askDialog().innerText()).replace(/\s+/g, " ").slice(0, 140);
    const activeWhileAsked = (await bar().locator('[role="progressbar"]').count()) > 0;
    await askDialog().getByRole("button", { name: "Stop", exact: true }).click();
    let rec = null;
    for (let t = 0; t < 120 && !rec; t++) {
      await sleep(500);
      const act = await jobsNow();
      rec = (act.finished_recent || []).find((j) => j.kind === "compress_video" && j.status === "stopped") || null;
    }
    const st1 = fs.statSync(orig);
    const same = st1.size === st0.size && st1.mtimeMs === st0.mtimeMs;
    const left = partialsIn(FIXTURES);
    const ok = !!rec && activeWhileAsked && same && left.length === 0;
    return [ok, `asked "${asked.slice(0, 80)}"; job at stop ${mid}%, active while asked ${activeWhileAsked}, ${rec ? "stopped" : "not stopped in 60 s"}; original ${same ? "unchanged" : "CHANGED"}; partial files ${left.length ? left.map((p) => path.basename(p)).join(", ") : "none"}`];
  });

  // ---- 9. Live without reload ----------------------------------------------------------------
  await check("7.4","after a reload mid-job the bar shows the same job and numbers, in the same place on all three tabs", async () => {
    if (!reloadRes) return [false, "no reload was made while the encode ran (7.2 did not reach it)"];
    const ok = reloadRes.same && reloadRes.sameBox && reloadRes.boxes["/"] !== "none" && (reloadRes.v2 === null || Number(reloadRes.v2) >= Number(reloadRes.v) - 1);
    return [ok, `job "${reloadRes.title}" -> "${reloadRes.title2}"; percent ${reloadRes.v} -> ${reloadRes.v2}; bar boxes ${JSON.stringify(reloadRes.boxes)}`];
  });
  await check("7.6", "job events that arrive out of order: a job object with a lower rev than one already shown is ignored, and a newer one still shows", async () => {
    // The page's EventSource is recorded before the page loads, so this item can feed it events in a chosen order.
    await page.addInitScript(() => {
      const Orig = window.EventSource;
      window.__mmES = [];
      const Wrapped = function (url, init) { const es = new Orig(url, init); window.__mmES.push(es); return es; };
      Wrapped.prototype = Orig.prototype;
      Object.assign(Wrapped, { CONNECTING: 0, OPEN: 1, CLOSED: 2 });
      window.EventSource = Wrapped;
    });
    await page.goto(`${BASE}/`);
    await page.waitForSelector(".app-header");
    await sleep(800);
    const fake = (rev, percent) => ({
      id: 990077, rev, kind: "compress", status: "running", title: "Out of order test", who: "you", phase: null,
      current_path: "/none/out-of-order.mkv", total_known: true, total_items: 1, done_items: 0, total_bytes: 1000,
      done_bytes: Math.round(percent * 10), pos_bytes: 0, seen_items: 0, files_left: 1, bytes_left: 1000 - percent * 10,
      percent, rate_bps: null, eta_seconds: null, can_pause: false, can_stop: false,
      pause_words: "", stop_words: "", stop_asks: false, reason: null, queue_pos: null, change_batch: null,
    });
    const feed = (obj) => page.evaluate((o) => {
      const es = (window.__mmES || []).slice(-1)[0];
      if (!es) return false;
      es.dispatchEvent(new MessageEvent("job", { data: JSON.stringify(o) }));
      return true;
    }, obj);
    const shownPercent = async () => {
      await sleep(350);
      const st = await page.locator(".bar-fill").first().getAttribute("style").catch(() => null);
      const m = /width:\s*([\d.]+)%/.exec(st || "");
      return m ? Number(m[1]) : null;
    };
    const fed = [await feed(fake(5, 60)), await shownPercent()];
    const stale = [await feed(fake(3, 20)), await shownPercent()];
    const newer = [await feed(fake(6, 70)), await shownPercent()];
    const ok = fed[0] && fed[1] === 60 && stale[0] && stale[1] === 60 && newer[1] === 70;
    return [ok, `events fed ${fed[0]}/${stale[0]}/${newer[0]}; bar after rev 5 ${fed[1]}%, after the older rev 3 ${stale[1]}%, after rev 6 ${newer[1]}%`];
  });

  await check("9.1", "the sub-header figure and the sidebar count change without a reload when another client deletes a file; the open menu stays open", async () => {
    await page.goto(`${BASE}/?q=${encodeURIComponent("Old Film")}`);
    await rowOf(NAMES.old || "Old Film").waitFor();
    const before = (await page.locator("nav.subheader .fig", { hasText: "Quarantine" }).innerText()).trim();
    await rowOf(NAMES.old || "Old Film").click({ button: "right" });
    await menuNames();
    const other = await ctx.newPage();
    await other.goto(`${BASE}/login`);
    const id = await (await page.request.get(`${BASE}/api/v1/browse/files?view=all&q=${encodeURIComponent(NAMES.old || "Old Film")}&limit=5`)).json();
    const fileId = id.items[0].id;
    const r = await page.request.post(`${BASE}/api/v1/items/delete?wait=true`, { data: { selection: { ids: [fileId] } } });
    await other.close();
    let after = before;
    const t0 = Date.now();
    while (Date.now() - t0 < 15000) {
      after = (await page.locator("nav.subheader .fig", { hasText: "Quarantine" }).innerText()).trim();
      if (after !== before) break;
      await sleep(300);
    }
    const menuOpen = await page.getByRole("menu").count();
    await closeMenu();
    // put it back, so later items see the library as it was
    const q = await (await page.request.get(`${BASE}/api/v1/quarantine?limit=5`)).json();
    const qrow = (q.items || []).find((i) => JSON.stringify(i).includes("Old Film"));
    const qid = qrow?.op_id; // the quarantine row's id is op_id (POST /quarantine/restore takes op_ids)
    const note = qid ? "" : `no Old Film in the quarantine list (${(q.items || []).length} rows; first ${JSON.stringify((q.items || [])[0] || {}).slice(0, 140)})`;
    const rr = qid ? await page.request.post(`${BASE}/api/v1/quarantine/restore`, { data: { op_ids: [qid] } }) : null;
    // item 2.5: the restore shows on this same page, with no reload, as the figure going back
    let back = after;
    const t1 = Date.now();
    while (rr && rr.status() < 300 && Date.now() - t1 < 15000) {
      back = (await page.locator("nav.subheader .fig", { hasText: "Quarantine" }).innerText()).trim();
      if (back !== after) break;
      await sleep(300);
    }
    live9 = { before, after, back, restoreStatus: rr ? rr.status() : null, note };
    return [after !== before && menuOpen > 0 && r.status() < 300, `Quarantine figure "${before}" -> "${after}" (delete answered ${r.status()}); menu open after: ${menuOpen > 0}`];
  });

  // ---- 9.2 and item 2's live changes (group c) ---------------------------------------------------
  await check("9.2", "the History list and a Files row change without a reload when another client renames a file; the open menu stays open", async () => {
    const STOP = NAMES.stop || "Stop Film (2024).mkv";
    const NEW = "Stop Film Renamed (2024).mkv";
    const found = await (await page.request.get(`${BASE}/api/v1/browse/files?view=all&q=${encodeURIComponent("Stop Film")}&limit=5`)).json();
    const id = (found.items || []).find((i) => i.name === STOP)?.id;
    if (!id) return [false, `no row named ${STOP}`];
    await page.goto(`${BASE}/history`);
    await page.waitForSelector(".app-header");
    const rn = await page.request.post(`${BASE}/api/v1/items/rename?wait=true`, { data: { id, name: NEW } });
    let inHistory = false;
    const t0 = Date.now();
    while (Date.now() - t0 < 15000 && !inHistory) {
      inHistory = (await page.locator("body").innerText()).includes("Stop Film Renamed");
      if (!inHistory) await sleep(400);
    }
    await page.goto(`${BASE}/?q=${encodeURIComponent("Stop Film")}`);
    await rowOf(NEW).waitFor({ timeout: 15000 });
    await rowOf(NEW).click({ button: "right" });
    await menuNames();
    await page.request.post(`${BASE}/api/v1/items/rename?wait=true`, { data: { id, name: STOP } });
    let rowBack = false;
    const t1 = Date.now();
    while (Date.now() - t1 < 15000 && !rowBack) {
      rowBack = (await page.locator(".frow", { hasText: STOP }).count()) > 0;
      if (!rowBack) await sleep(400);
    }
    const menuOpen = await page.getByRole("menu").count();
    await closeMenu();
    return [rn.status() < 300 && inHistory && rowBack && menuOpen > 0, `renamed (answered ${rn.status()}); History list shows it ${inHistory}; Files row back ${rowBack}; menu open ${menuOpen > 0}`];
  });
  await check("2.4", "the Quarantine figure changes without a reload when a file is deleted", async () => {
    if (!live9) return [false, "9.1 did not run"];
    return [live9.after !== live9.before, `"${live9.before}" -> "${live9.after}" on the page that stayed open`];
  }, 9);
  await check("2.5", "the Quarantine figure goes back without a reload when the file is restored", async () => {
    if (!live9) return [false, "9.1 did not run"];
    return [live9.restoreStatus !== null && live9.restoreStatus < 300 && live9.back !== live9.after, `"${live9.after}" -> "${live9.back}" (restore answered ${live9.restoreStatus}${live9.note ? "; " + live9.note : ""})`];
  }, 9);
  // The compress that changes the figure: the compressible fixture (NAMES.compress) is compressed from
  // its menu on a page that stays open; the Movies figure changes on that page when the job finishes.
  await check("2.6", "the Movies figure changes without a reload when a compress finishes (on the page that stayed open)", async () => {
    const MK = NAMES.compress;
    if (!MK) return [false, "no compressible fixture name in names.json"];
    const movieBytes = async () => {
      const sz = await (await page.request.get(`${BASE}/api/v1/sizes`)).json();
      return (sz.rows || []).find((r) => r.scope === "library" && r.key === "movie")?.bytes ?? null;
    };
    await page.goto(`${BASE}/?q=${encodeURIComponent(MK)}`);
    await rowOf(MK).waitFor({ timeout: 15000 });
    await rowOf(MK).click({ button: "right" });
    await page.getByRole("menuitem", { name: /^Compress$/ }).first().hover();
    await page.getByRole("menuitem", { name: /^Check what can be made smaller/ }).first().click();
    for (let i = 0; i < 120; i++) {
      const c = await (await page.request.get(`${BASE}/api/v1/browse/files?view=compress&kind=video&limit=40`)).json();
      if ((c.items || []).some((x) => x.name === MK)) break;
      await sleep(500);
    }
    await page.goto(`${BASE}/?view=compress&kind=video&q=${encodeURIComponent(MK)}`);
    await rowOf(MK).waitFor({ timeout: 15000 });
    const figBefore = (await page.locator("nav.subheader .fig", { hasText: "Movies" }).first().innerText()).trim();
    const bytesBefore = await movieBytes();
    await rowOf(MK).click({ button: "right" });
    await page.getByRole("menuitem", { name: /^Compress$/ }).first().hover();
    await page.getByRole("menuitem", { name: /^Compress video/ }).first().click();
    await askDialog().waitFor();
    const menuUrl = new URL(page.url());
    const menuDialog = (await askDialog().innerText()).replace(/\s+/g, " ").slice(0, 120);
    await askDialog().getByRole("button", { name: "Compress", exact: true }).click();
    await bar().locator(".activity-title").waitFor({ timeout: 20000 }).catch(() => {});
    const t0 = Date.now();
    while (Date.now() - t0 < 150000 && (await bar().locator(".activity-title").count()) > 0) await sleep(300);
    const jl = await (await page.request.get(`${BASE}/api/v1/compress/jobs?limit=5`)).json();
    const jobRow = (Array.isArray(jl) ? jl : (jl.items || jl.jobs || [])).find((j) => j.name === MK);
    menuCompress = { pathname: menuUrl.pathname, search: menuUrl.search, dialog: menuDialog, job: jobRow ? jobRow.status : "no record" };
    let figAfter = figBefore;
    const t1 = Date.now();
    while (Date.now() - t1 < 10000) {
      figAfter = (await page.locator("nav.subheader .fig", { hasText: "Movies" }).first().innerText()).trim();
      if (figAfter !== figBefore) break;
      await sleep(300);
    }
    const bytesAfter = await movieBytes();
    const cj = await (await page.request.get(`${BASE}/api/v1/compress/jobs?limit=5`)).json();
    const list = Array.isArray(cj) ? cj : (cj.items || cj.jobs || []);
    const st = (list.find((j) => j.name === MK) || {}).status ?? "no record";
    return [figAfter !== figBefore && bytesAfter < bytesBefore, `"${figBefore}" -> "${figAfter}" on the page that stayed open; server movie bytes ${bytesBefore} -> ${bytesAfter}; compress ${st}`];
  }, 9);

  // ---- item 5: actions from the menu, staying in Files (group c) ----------------------------------
  const onFiles = () => new URL(page.url()).pathname === "/";
  const dialogNotCancel = () => askDialog().getByRole("button").filter({ hasNotText: /^Cancel$/ });
  await check("5.1", "scan a folder from its menu: the request is answered and the page stays in Files", async () => {
    await page.goto(TV_FOLDER);
    const folder = page.locator(".frow", { has: page.locator(".thumb-folder") }).first();
    await folder.waitFor({ timeout: 15000 });
    await folder.click({ button: "right" });
    const [resp] = await Promise.all([
      page.waitForResponse((r) => /\/api\/v1\/items\/scan/.test(r.url()), { timeout: 15000 }).catch(() => null),
      page.getByRole("menuitem", { name: /^Scan$/ }).first().click(),
    ]);
    await sleep(500);
    return [!!resp && resp.status() < 300 && onFiles(), `scan answered ${resp ? resp.status() : "no request"}; URL ${new URL(page.url()).pathname}${new URL(page.url()).search}`];
  });
  await check("5.2", "filter to 'can be made smaller' from the menu: the list narrows and stays in Files", async () => {
    await page.goto(`${BASE}/?folder=${encodeURIComponent(path.join(FIXTURES, "lib", "Movies"))}`);
    await page.locator('.frow[data-key^="f:"]').first().waitFor({ timeout: 15000 });
    await page.locator('.frow[data-key^="f:"]').first().click({ button: "right" });
    await page.getByRole("menuitem", { name: /^Filter$/ }).first().hover();
    const subs = await page.getByRole("menuitem").allInnerTexts();
    await page.getByRole("menuitem", { name: /smaller/i }).first().click({ timeout: 5000 }).catch(() => {});
    await sleep(800);
    const u = new URL(page.url());
    const narrowed = /compress|smaller|filter/i.test(u.search);
    return [onFiles() && narrowed, `URL ${u.pathname}${u.search}; Filter submenu ${subs.map((s) => s.trim()).filter(Boolean).slice(0, 6).join(" | ")}`];
  });
  await check("5.3", "compress one video from its menu in Files: the confirmation, then the job in the bar (the menu compress of 2.6)", async () => {
    if (!menuCompress) return [false, "2.6 did not open the compress confirmation from the menu"];
    return [menuCompress.pathname === "/" && /Compress/.test(menuCompress.dialog) && menuCompress.job !== "no record", `URL ${menuCompress.pathname}${menuCompress.search}; dialog "${menuCompress.dialog.slice(0, 60)}"; job ${menuCompress.job}`];
  }, 9);
  await check("5.4", "look for duplicates from the menu, then remove the approved copy from the menu", async () => {
    const DUP = NAMES.dup;
    await page.goto(`${BASE}/?q=${encodeURIComponent(DUP)}`);
    await rowOf(DUP).waitFor({ timeout: 15000 });
    await rowOf(DUP).click({ button: "right" });
    const [dr] = await Promise.all([
      page.waitForResponse((r) => /\/api\/v1\/(items\/duplicates|duplicates\/scan)/.test(r.url()), { timeout: 15000 }).catch(() => null),
      page.getByRole("menuitem", { name: /^Look for duplicates$/ }).first().click(),
    ]);
    await sleep(800);
    const onAfterScan = onFiles();
    const groups = await (await page.request.get(`${BASE}/api/v1/duplicates`)).json();
    const gl = Array.isArray(groups) ? groups : (groups.items || groups.groups || []);
    const gid = gl.map((g) => g.gid ?? g.id).find((x) => x != null);
    if (gid != null) await page.request.post(`${BASE}/api/v1/duplicates/${gid}/approve`);
    await page.goto(`${BASE}/?q=${encodeURIComponent(DUP)}`);
    await rowOf(DUP).waitFor({ timeout: 15000 });
    await rowOf(DUP).click({ button: "right" });
    const rm = page.getByRole("menuitem", { name: /^Remove the approved duplicates/ }).first();
    const offered = (await rm.count()) > 0;
    let removed = false;
    if (offered) {
      await rm.click();
      await askDialog().waitFor({ timeout: 5000 });
      const [er] = await Promise.all([
        page.waitForResponse((r) => /\/api\/v1\/duplicates\/execute/.test(r.url()), { timeout: 20000 }).catch(() => null),
        dialogNotCancel().first().click(),
      ]);
      removed = !!er && er.status() < 300;
    }
    return [!!dr && dr.status() < 300 && onAfterScan && offered && removed, `scan answered ${dr ? dr.status() : "none"}; approved group ${gid ?? "none"}; "Remove the approved duplicates" offered ${offered}; removed ${removed}`];
  });
  await check("5.5", "rename a file inline from its menu, and the name on disk changes", async () => {
    const FILE = NAMES.pause || "Pause Film (2024).mkv";
    const NEWNAME = "Pause Film Inline (2024).mkv";
    await page.goto(`${BASE}/?q=${encodeURIComponent(FILE)}`);
    await rowOf(FILE).waitFor({ timeout: 15000 });
    await rowOf(FILE).click({ button: "right" });
    await page.getByRole("menuitem", { name: /^Rename(?! to)/ }).first().click();
    // the name box is in the row, or in a question that asks for the name
    const box = page.getByLabel("New name").first(); // the inline name field of the row (FilesList RenameField)
    const dlgBox = askDialog().locator("input").first();
    const tStart = Date.now();
    let where = null;
    while (Date.now() - tStart < 5000 && !where) {
      if (await box.count()) where = "row"; else if (await dlgBox.count()) where = "dialog"; else await sleep(200);
    }
    if (!where) return [false, `no name box after Rename (question ${(await askDialog().count()) ? "open" : "none"}; server lists ${(((await (await page.request.get(`${BASE}/api/v1/browse/files?view=all&q=Pause&limit=8`)).json()).items) || []).map((i) => i.name).join(", ") || "no Pause file"})`];
    const field = where === "row" ? box : dlgBox;
    await field.fill(NEWNAME);
    await field.press("Enter");
    await sleep(500);
    // a change of extension (or a question) is asked first: the same rename, confirmed
    if (await askDialog().count()) await askDialog().getByRole("button").filter({ hasNotText: /^Cancel$/ }).first().click().catch(() => {});
    const t0 = Date.now();
    let onDisk = false;
    while (Date.now() - t0 < 10000 && !onDisk) { onDisk = findNamed(FIXTURES, NEWNAME).length > 0; if (!onDisk) await sleep(300); }
    // put the name back, so later items see it as it was
    const id = (await (await page.request.get(`${BASE}/api/v1/browse/files?view=all&q=${encodeURIComponent("Pause Film")}&limit=5`)).json()).items?.[0]?.id;
    if (id) await page.request.post(`${BASE}/api/v1/items/rename?wait=true`, { data: { id, name: FILE } });
    return [onDisk && onFiles(), `inline rename: ${onDisk ? "the file on disk has the new name" : "the new name is not on disk"}; URL ${new URL(page.url()).pathname}`];
  });
  await check("5.6", "rename a folder's files to the naming pattern: a preview first (preview mode), then the apply", async () => {
    const STOP = NAMES.stop || "Stop Film (2024).mkv";
    const MESSY = "Stop Film (2024) copy.mkv";
    // make the folder's file not match the pattern (through the API), so the rename has something to do
    const found = await (await page.request.get(`${BASE}/api/v1/browse/files?view=all&q=${encodeURIComponent("Stop Film")}&limit=5`)).json();
    const id = (found.items || []).find((i) => i.name === STOP)?.id;
    if (!id) return [false, `no row named ${STOP}`];
    // trace of the file's state and match at each step (a diagnostic for the failure detail)
    const trace = [];
    const stateNow = async (tag) => {
      const d = await (await page.request.get(`${BASE}/api/v1/files/${id}`)).json().catch(() => ({}));
      trace.push(`${tag}: state ${d.state ?? "?"}, match ${d.match ? "yes" : "no"}, path ${String(d.path || "").split("/").pop()}`);
    };
    await stateNow("before");
    await page.request.post(`${BASE}/api/v1/items/rename?wait=true`, { data: { id, name: MESSY } });
    await stateNow("renamed");
    // a renamed file is identified again by a scan of it (the pattern rename works on identified files)
    await page.request.post(`${BASE}/api/v1/items/scan?wait=true`, { data: { selection: { ids: [id] } } });
    await stateNow("scanned");
    await sleep(500);
    await page.goto(`${BASE}/?q=${encodeURIComponent("Stop Film (2024) copy")}`);
    const sw = page.getByRole("switch", { name: /Preview mode/ });
    await sw.waitFor({ timeout: 15000 });
    // the switch is disabled until the settings are read: read it after that (a click before would be misread)
    await page.waitForFunction(() => { const b = document.querySelector('[role="switch"]'); return !!b && !b.disabled; }, null, { timeout: 15000 }).catch(() => {});
    if ((await sw.getAttribute("aria-checked")) !== "true") { await sw.click(); await sleep(400); }
    const pv = (await sw.getAttribute("aria-checked")) === "true";
    const folder = rowOf(MESSY);
    await folder.waitFor({ timeout: 15000 });
    await folder.click({ button: "right" });
    const pat = page.getByRole("menuitem", { name: /^Rename to the naming pattern/ }).first();
    const offered = (await pat.count()) > 0;
    if (!offered) return [false, `no "Rename to the naming pattern" on the folder menu (menu: ${(await menuNames()).join(" | ")})`];
    await pat.click();
    await askDialog().waitFor({ timeout: 8000 }).catch(() => {});
    const preview = (await askDialog().count()) ? (await askDialog().innerText()).replace(/\s+/g, " ").slice(0, 420) : "";
    const [ar] = await Promise.all([
      page.waitForResponse((r) => /\/api\/v1\/items\/rename_pattern/.test(r.url()), { timeout: 15000 }).catch(() => null),
      askDialog().getByRole("button", { name: /^Apply these/ }).first().click().catch(() => {}),
    ]);
    await sleep(800);
    const back = findNamed(FIXTURES, STOP).length > 0;
    // preview mode goes back to off, as it was
    await sw.click().catch(() => {});
    await askDialog().getByRole("button", { name: /^Turn off/ }).first().click().catch(() => {});
    // the server's own reasons for skipped files (the dialog does not list them): what the planner saw
    const dg = await (await page.request.post(`${BASE}/api/v1/items/rename_pattern`, { data: { selection: { ids: [id] }, preview: true } })).json().catch(() => ({}));
    const why = JSON.stringify((dg.skipped || []).slice(0, 2).map((x) => x.reason)).slice(0, 160);
    return [pv && !!preview && !!ar && ar.status() < 300 && back, `preview mode ${pv}; preview "${preview.slice(0, 100)}"; apply answered ${ar ? ar.status() : "none"}; pattern name on disk ${back}; planner skipped ${why}; trace ${trace.join(" | ")}`];
  });
  await check("5.7", "delete a file from its menu, then restore it from the Quarantine view", async () => {
    const OLD = NAMES.old || "Old Film";
    await page.goto(`${BASE}/?q=${encodeURIComponent(OLD)}`);
    await rowOf(OLD).waitFor({ timeout: 15000 });
    await rowOf(OLD).click({ button: "right" });
    await page.getByRole("menuitem", { name: /^Delete/ }).first().click();
    await askDialog().waitFor();
    await dialogNotCancel().first().click();
    let inQ = false;
    const t0 = Date.now();
    while (Date.now() - t0 < 15000 && !inQ) {
      const q = await (await page.request.get(`${BASE}/api/v1/quarantine?limit=20`)).json();
      inQ = (q.items || []).some((i) => JSON.stringify(i).includes(OLD));
      if (!inQ) await sleep(400);
    }
    await page.goto(`${BASE}/?view=quarantine`);
    await rowOf(OLD).waitFor({ timeout: 15000 });
    await rowOf(OLD).click({ button: "right" });
    const rs = page.getByRole("menuitem", { name: /^Restore/ }).first();
    const offered = (await rs.count()) > 0;
    if (offered) await rs.click();
    if (offered && (await askDialog().count()) > 0) await dialogNotCancel().first().click().catch(() => {});
    await sleep(1500);
    const back = findNamed(path.join(FIXTURES, "lib"), NAMES.old || "Old Film (1999).avi").length > 0;
    return [inQ && offered && back, `in quarantine ${inQ}; Restore offered ${offered}; back in the library ${back}; URL ${new URL(page.url()).search}`];
  });

  // ---- item 6: the History tab (group c) ------------------------------------------------------------
  await check("6.1", "the History tab lists the rename and the delete just made", async () => {
    await page.goto(`${BASE}/history`);
    await page.waitForSelector(".app-header");
    let text = "";
    const t0 = Date.now();
    while (Date.now() - t0 < 12000) {
      text = await page.locator("body").innerText();
      if (text.includes("Pause Film") && text.includes("Old Film")) break;
      await sleep(400);
    }
    const rename = /Renamed/i.test(text);
    const del = /to quarantine/i.test(text);
    const hj = await (await page.request.get(`${BASE}/api/v1/history?limit=8`)).json();
    const hl = Array.isArray(hj) ? hj : (hj.items || hj.changes || []);
    return [rename && del, `History shows the rename ${rename}, the delete ${del}; the History API lists ${hl.length} changes: ${hl.map((c) => (c.title || c.summary || c.kind || "?")).join(" | ").slice(0, 200)}`];
  });
  await check("6.2", "restoring a change shows the preview 'From where it is now, to where it was', then puts it back", async () => {
    await page.goto(`${BASE}/history`);
    await page.waitForSelector(".app-header");
    // the list's own row buttons (not the pane's, which asks for the same change in another place)
    const restore = page.locator(".hs-row").getByRole("button", { name: /^(Restore|Revert)$/ }).first();
    await restore.waitFor({ timeout: 8000 }).catch(() => {});
    if ((await restore.count()) === 0) return [false, "no Restore or Revert control on the History page without a selected change (For the merge: History.tsx / HistoryPane.tsx)"];
    await restore.click();
    await askDialog().waitFor({ timeout: 5000 }).catch(() => {});
    const text = (await askDialog().count()) ? (await askDialog().innerText()) : "";
    const phrase = text.includes("From where it is now, to where it was");
    return [phrase, `preview phrase present ${phrase}; dialog "${text.replace(/\s+/g, " ").slice(0, 110)}" (For the merge: History.tsx / HistoryPane.tsx)`];
  });
  await check("6.3", "Show history on a file opens the History tab filtered to it", async () => {
    await page.goto(`${BASE}/?q=${encodeURIComponent("Stop Film")}`);
    await rowOf("Stop Film").waitFor({ timeout: 15000 });
    await rowOf("Stop Film").click({ button: "right" });
    await page.getByRole("menuitem", { name: /^Show history$/ }).first().click();
    await page.waitForURL(/\/history/, { timeout: 10000 }).catch(() => {});
    const u = new URL(page.url());
    const shown = /quarantine|Restored|Moved/i.test(await page.locator("body").innerText());
    return [u.pathname === "/history" && u.searchParams.has("file") && shown, `URL ${u.pathname}${u.search}; the file's name on the page ${shown}`];
  });
  let exported = null;
  await check("6.4", "Export backup downloads a file", async () => {
    await page.goto(`${BASE}/history`);
    await page.waitForSelector(".app-header");
    const btn = page.getByRole("button", { name: /^Export backup/ }).first();
    await btn.waitFor({ timeout: 10000 }).catch(() => {});
    if ((await btn.count()) === 0) return [false, "no Export backup button on the History tab"];
    await btn.click();
    await askDialog().waitFor({ timeout: 8000 }).catch(() => {});
    const asked = (await askDialog().count()) ? (await askDialog().innerText()).replace(/\s+/g, " ").slice(0, 80) : "no question";
    if (await askDialog().count()) await dialogNotCancel().first().click();
    // the export is a job: its file is the job's download (the Download link serves the same URL)
    let jobId = null;
    const tExp = Date.now();
    while (Date.now() - tExp < 40000 && !jobId) {
      const act = await jobsNow();
      const rec = (act.finished_recent || []).find((j) => /backup/.test(j.kind) && j.status === "done");
      if (rec) jobId = rec.id; else await sleep(500);
    }
    if (!jobId) return [false, `no finished backup export job within 40 s after the question "${asked}"`];
    const res = await page.request.get(`${BASE}/api/v1/backup/export/${jobId}/download`);
    const body = await res.body();
    exported = path.join(FIXTURES, "..", `backup-${Date.now()}.mmbackup`);
    fs.writeFileSync(exported, body);
    return [res.status() < 300 && body.length > 0, `export job ${jobId} done; its download answered ${res.status()} (${body.length} bytes)`];
  });
  await check("6.5", "Import backup of that file at once reports everything as already there", async () => {
    if (!exported || !fs.existsSync(exported)) return [false, "6.4 did not save a backup"];
    await page.goto(`${BASE}/history`);
    // Import backup opens the file chooser (the file goes up as the raw body)
    const imp = page.getByRole("button", { name: /^Import backup/ }).first();
    await imp.waitFor({ timeout: 10000 }).catch(() => {});
    if ((await imp.count()) === 0) return [false, "no Import backup button on the History tab"];
    const [fc] = await Promise.all([page.waitForEvent("filechooser", { timeout: 8000 }).catch(() => null), imp.click()]);
    if (!fc) return [false, "Import backup did not open a file chooser"];
    await fc.setFiles(exported);
    let text = "";
    const tImp = Date.now();
    while (Date.now() - tImp < 30000) {
      text = (await askDialog().count()) ? (await askDialog().innerText()) : "";
      if (/already|nothing to|Apply|changes/i.test(text) && !/Reading|Planning/.test(text)) break;
      await sleep(400);
    }
    return [/already/i.test(text), `import preview "${text.replace(/\s+/g, " ").slice(0, 120)}"`];
  });
  await check("6.6", "a backup after a rename and a re-sort previews exactly the two files, changes nothing until Apply, and Apply puts both back as one change", async () => {
    // the backup is taken now; then two files are renamed through the API (the second is a rename, see the report)
    const exp = await page.request.post(`${BASE}/api/v1/backup/export`);
    if (exp.status() >= 300) return [false, `export answered ${exp.status()}`];
    const expJob = (await exp.json()).job.id;
    let done = false;
    for (let i = 0; i < 80 && !done; i++) {
      const rec = ((await jobsNow()).finished_recent || []).find((j) => j.id === expJob);
      if (rec) done = rec.status === "done"; else await sleep(500);
    }
    if (!done) return [false, `the backup export job ${expJob} did not finish`];
    const b6 = path.join(FIXTURES, "..", `backup6-${Date.now()}.mmbackup`);
    fs.writeFileSync(b6, await (await page.request.get(`${BASE}/api/v1/backup/export/${expJob}/download`)).body());
    // a file by the start of its name (the checklist renames some of them earlier: 5.5, 5.6)
    const idOf = async (prefix) => {
      const r = await (await page.request.get(`${BASE}/api/v1/browse/files?view=all&q=${encodeURIComponent(prefix)}&limit=20`)).json();
      return (r.items || []).find((i) => (i.name || "").startsWith(prefix))?.id;
    };
    const pathOf = async (id) => ((await (await page.request.get(`${BASE}/api/v1/files/${id}`)).json()).path) || "";
    const STOP = NAMES.stop || "Stop Film (2024).mkv";
    const PAUSE = NAMES.pause || "Pause Film (2024).mkv";
    const sid = await idOf("Stop Film"), pid = await idOf("Pause Film");
    if (!sid || !pid) return [false, `files not found: ${STOP} ${sid ?? "-"}, ${PAUSE} ${pid ?? "-"}`];
    const renamed = "Stop Film (2024) copy6.mkv";
    const r1 = await page.request.post(`${BASE}/api/v1/items/rename?wait=true`, { data: { id: sid, name: renamed } });
    // the second change: the other file is renamed too (a sort needs a match, and the fixture's Pause film has none)
    // a file that is not locked (the Pause film is locked by item 7.3): the first other file of the library
    const oth = (await (await page.request.get(`${BASE}/api/v1/browse/files?view=all&limit=40`)).json()).items || [];
    const pick2 = oth.find((i) => i.kind && i.kind !== "folder" && !i.locked && i.id !== sid && i.id !== pid && !/Stop Film|Pause Film|Locked/.test(i.name));
    const r2 = pick2 ? await page.request.post(`${BASE}/api/v1/items/rename?wait=true`, { data: { id: pick2.id, name: pick2.name.replace(/\.(\w+)$/, " copy6.$1") } }) : { status: () => 0, text: async () => "no unlocked file" };
    const r2why = r2.status() < 300 ? "" : (await r2.text()).slice(0, 160);
    const before = { s: await pathOf(sid), p: await pathOf(pid) };
    await page.goto(`${BASE}/history`);
    await page.waitForSelector(".app-header");
    const imp = page.getByRole("button", { name: /^Import backup/ }).first();
    await imp.waitFor({ timeout: 10000 }).catch(() => {});
    const [fc] = await Promise.all([page.waitForEvent("filechooser", { timeout: 8000 }).catch(() => null), imp.click()]);
    if (!fc) return [false, "Import backup did not open a file chooser"];
    await fc.setFiles(b6);
    let text = "";
    for (let i = 0; i < 80; i++) {
      text = (await askDialog().count()) ? (await askDialog().innerText()) : "";
      if (/Will be moved|changes|Apply/.test(text) && !/Reading|Planning/.test(text)) break;
      await sleep(400);
    }
    const flat = text.replace(/\s+/g, " ");
    const phrase = flat.includes("from where it is now, to where the backup has it");
    const moves = (flat.match(/Will be moved: /g) || []).length;
    const applyBtn = askDialog().getByRole("button", { name: /^Apply these 2 changes/ });
    const untouched = (await pathOf(sid)) === before.s && (await pathOf(pid)) === before.p;
    const hist0 = (await (await page.request.get(`${BASE}/api/v1/history?limit=1`)).json()).items?.[0]?.id;
    const ap = applyBtn.count().then((n) => n > 0);
    if (!(await ap)) return [false, `no "Apply these 2 changes" (dialog "${flat.slice(0, 140)}"); rename answered ${r1.status()}, second rename answered ${r2.status()} ${r2why}, file ids ${sid}/${pid}, paths ${before.s.split("/").pop()} ${before.p.split("/").pop()}`];
    await applyBtn.click();
    await askDialog().waitFor({ state: "detached", timeout: 15000 }).catch(() => {});
    let newer = [];
    for (let i = 0; i < 60 && newer.length === 0; i++) {
      const items = (await (await page.request.get(`${BASE}/api/v1/history?limit=3`)).json()).items || [];
      newer = items.filter((c) => c.id > (hist0 ?? 0));
      // the change is written when the job starts and finished when it ends: wait for the end
      if (newer.length === 0 || newer[0].status === "running") { newer = []; await sleep(500); }
    }
    const back = (await pathOf(sid)).includes(STOP.replace(/\.mkv$/, "")) && (await pathOf(sid)) !== before.s;
    const oneChange = newer.length === 1 && newer[0].revertible;
    const nc = newer[0] || {};
    return [phrase && moves === 2 && untouched && r1.status() < 300 && r2.status() < 300 && oneChange && back,
      `preview phrase ${phrase}; "Will be moved" lines ${moves}; nothing changed before Apply ${untouched}; rename ${r1.status()}, second rename ${r2.status()}; changes after apply ${newer.length} (kind ${nc.kind}, status ${nc.status}, revertible ${nc.revertible}, why not "${nc.why_not || ""}"); first file back ${back}`];
  });

  // ---- item 14: the Quarantine view (UI_SPEC v4 §2.8, the audit's rows 2.8; group d) --------------
  const quarantineView = async () => {
    await page.goto(`${BASE}/?view=quarantine`);
    await page.locator('.frow[data-key^="f:"]').first().waitFor({ timeout: 15000 }).catch(() => {});
    await sleep(400);
  };
  const rowsText = () => page.locator('.frow[data-key^="f:"]').evaluateAll((els) => els.map((el) => el.innerText.replace(/\s+/g, " ")));
  await check("14.1", "the Quarantine header says where each quarantine folder is", async () => {
    await quarantineView();
    const sum = await (await page.request.get(`${BASE}/api/v1/quarantine/summary`)).json();
    const body = (await page.locator("body").innerText()).replace(/\s+/g, " ");
    const folders = sum.folders || [];
    const missing = folders.filter((f) => !body.includes(f));
    return [folders.length > 0 && missing.length === 0, `${folders.length} folder(s) in the header; missing ${missing.length ? missing.join(", ") : "none"}`];
  });
  await check("14.2", "each quarantine row shows when it was removed", async () => {
    await quarantineView();
    const rows = await rowsText();
    if (!rows.length) return [false, "no rows in the Quarantine view"];
    const timed = rows.filter((t) => /\b(ago|just now|today|yesterday)\b/i.test(t));
    return [timed.length === rows.length, `${timed.length} of ${rows.length} rows show a time; first "${rows[0].slice(0, 110)}"`];
  });
  await check("14.3", "the why filter and the search box work in the Quarantine view", async () => {
    await quarantineView();
    const sel = page.locator('select[aria-label="Why"]');
    await sel.selectOption("duplicate");
    await sleep(800);
    const dupRows = await rowsText();
    const dupOk = dupRows.length > 0 && dupRows.every((t) => /Removed duplicate/.test(t));
    await sel.selectOption("deleted");
    await sleep(800);
    const delRows = await rowsText();
    const delOk = delRows.every((t) => /Deleted by you/.test(t));
    await sel.selectOption("");
    await sleep(500);
    const stem = (NAMES.dup || "dup").slice(0, 8);
    const search = page.locator("#files-search");
    await search.fill(stem);
    await search.press("Enter");
    await sleep(800);
    const sRows = await rowsText();
    const sOk = sRows.length > 0 && sRows.every((t) => t.includes(stem));
    await search.fill("zzz-no-such-file");
    await search.press("Enter");
    await sleep(800);
    const zRows = await rowsText();
    return [dupOk && delOk && sOk && zRows.length === 0, `why duplicate ${dupRows.length} row(s) ${dupOk ? "all Removed duplicate" : "not all"}; why deleted ${delRows.length} ${delOk ? "all Deleted by you" : "not all"}; search "${stem}" ${sRows.length} row(s); no match ${zRows.length}`];
  });
  await check("14.4", "a refused restore shows the reason and offers the fix (Restore to…)", async () => {
    await quarantineView();
    const q = await (await page.request.get(`${BASE}/api/v1/quarantine?limit=5`)).json();
    const row = (q.items || []).find((i) => i.original_path);
    if (!row) return [false, "no quarantine row with an original path"];
    // something now sits where the file was: the restore is refused
    fs.mkdirSync(path.dirname(row.original_path), { recursive: true });
    fs.writeFileSync(row.original_path, "in the way");
    try {
      await quarantineView();
      await rowOf(row.name.slice(0, 12)).click({ button: "right" });
      const rs = page.getByRole("menuitem", { name: /^Restore(?! to| original)/ }).first();
      if ((await rs.count()) === 0) return [false, `no Restore item in the row menu (menu: ${(await menuNames().catch(() => [])).map((m) => m.name).join(" | ") || "no menu"})`];
      // the menu takes the refused restore before the server: a disabled Restore carries its reason
      if ((await rs.getAttribute("aria-disabled")) === "true") {
        const why = (await rs.textContent()).replace(/\s+/g, " ").trim();
        const fixItem = (await page.getByRole("menuitem", { name: /^Restore to/ }).count()) > 0;
        const reasonShown = (await page.locator('[role="menu"]').innerText().catch(() => "")).replace(/\s+/g, " ");
        return [fixItem && why.length > 0, `Restore disabled: "${why.slice(0, 120)}"; menu says "${reasonShown.slice(0, 140)}"; Restore to… offered ${fixItem}`];
      }
      await rs.click({ timeout: 5000 });
      await sleep(600);
      if (await askDialog().count()) await dialogNotCancel().first().click();
      await sleep(1500);
      const body = (await page.locator("body").innerText()).replace(/\s+/g, " ");
      const reason = /already|in the way|taken|exists|not restored|can.t be restored|refused/i.test(body);
      const fix = (await page.getByRole("menuitem", { name: /^Restore to/ }).count()) > 0 || /Restore to/.test(body);
      return [reason && fix, `refusal text ${reason}; fix offered ${fix}; page says "${(body.match(/.{0,60}(already|in the way|taken|exists|refused|can.t be restored).{0,60}/i) || ["none"])[0]}"`];
    } catch (e) {
      const seen = await rowsText().catch(() => []);
      return [false, `the Restore item could not be used: ${String(e.message || e).split("\n")[0].slice(0, 120)}; looking for "${row.name.slice(0, 12)}", rows on screen ${JSON.stringify(seen).slice(0, 220)}`];
    } finally {
      try { fs.unlinkSync(row.original_path); } catch { /* the test file was put back by the test itself */ }
    }
  });
  await browser.close();
  const passed = results.filter(Boolean).length;
  console.log(`SUMMARY: ${passed} of ${results.length} checks passed (group ${GROUP})`);
  process.exit(results.every(Boolean) ? 0 : 1);
}

main().catch((e) => {
  console.log("FAIL  ui-files: " + String(e.message || e).split("\n")[0].slice(0, 200));
  process.exit(1);
});
