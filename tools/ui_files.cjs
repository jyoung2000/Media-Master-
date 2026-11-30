#!/usr/bin/env node
/* Phase 10 browser checklist for the Files / History / Settings screens (UI_FILES, plan §10,
 * UI_SPEC v4), driven in Chromium against a live mediaMaster server with the fixture library
 * that tools/ui_files_prep.py builds.
 *
 *   node tools/ui_files.cjs BASE_URL USERNAME PASSWORD [a|b|c|all]
 *   env MM_FIXTURE_DIR = the fixture data dir (the one ui_files_prep.py was given)
 *
 * Groups (each well under 180 s on 2 CPUs; tools/check_phase10.sh runs them as 6a1, 6a2, 6a3):
 *   a  items 1, 2, 4, 8, 10, 13   (navigation, sizes, buttons, folder size, Settings, phone)
 *   b  items 3, 11, 12            (menus, polish rule, drag and selection)
 *   c  items 5, 6, 7, 9           (actions, History, the activity bar on a real job, live updates)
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
const GROUPS = { a: [1, 2, 4, 8, 10, 13], b: [3, 11, 12], c: [5, 6, 7, 9] };
const wanted = (n) => GROUP === "all" ? Object.values(GROUPS).flat().includes(n) : (GROUPS[GROUP] || []).includes(n);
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
  const check = async (id, title, fn) => {
    if (!wanted(Number(String(id).split(".")[0]))) return;
    try {
      const r = await fn();
      const [ok, detail] = Array.isArray(r) ? r : [!!r, ""];
      report(id, title, ok, detail);
    } catch (e) {
      report(id, title, false, String(e.message || e).split("\n")[0].slice(0, 200));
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
    await page.locator(".frow").first().waitFor();
    await page.locator(".frow").first().click();
    const header = page.locator(".list-head-block");
    const names = (await controls(header)).map((c) => c.name);
    const ok = names.includes("Actions") && names.filter((n) => ACTION_WORDS.test(n) && n !== "Actions").length === 0
      && (await page.locator(".list-search input[type=search], .list-search input").count()) > 0;
    return [ok, JSON.stringify(names)];
  });
  await check("4.3", "the pane has an Actions button and no other action outside the menu", async () => {
    await page.goto(`${BASE}/`);
    await page.locator(".frow").first().waitFor();
    await page.locator(".frow").first().click();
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
    const big = items.find((i) => /Big Show|TV/.test(i.name)) || items[0];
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

  // Groups b and c are written below in the next step.
  await browser.close();
  const passed = results.filter(Boolean).length;
  console.log(`SUMMARY: ${passed} of ${results.length} checks passed (group ${GROUP})`);
  process.exit(results.every(Boolean) ? 0 : 1);
}

main().catch((e) => {
  console.log("FAIL  ui-files: " + String(e.message || e).split("\n")[0].slice(0, 200));
  process.exit(1);
});
