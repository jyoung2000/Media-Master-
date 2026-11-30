#!/usr/bin/env node
/* UI acceptance checklist (SPEC §14): one browser-driven check per item in sections 2 to 5
 * of UI_SPEC.md, run against a live mediaMaster server on the scale fixture.
 *
 *   node tools/ui_acceptance.cjs BASE_URL USERNAME PASSWORD
 *
 * Prints one "PASS  ui …" / "FAIL  ui …" line per checklist item. Exit code 0 when all pass,
 * 1 when any fails, 3 when Playwright or its Chromium is not available (the caller prints
 * SKIP; never PASS). The server must already hold the data tools/check_phase6.sh sets up:
 * the 1,000-episode scale series (Ready), sorted movies, a second copy (Duplicate),
 * Needs-you and Problem files, preview mode on.
 *
 * Written for UI_SPEC v4 (Part 6b): three header links (Files, History, Settings); the list is
 * `.frow` rows (no groups); the pane is `aside.pane` with one Actions button that opens the menu;
 * Watch is the player dialog `.mm-player`. Items that a v4 screen does not provide keep failing
 * and are listed in session-notes.md (losses).
 */
"use strict";

const polish = require("./ui_polish.cjs");
let chromium;
try {
  ({ chromium } = require("playwright"));
} catch (e) {
  console.log("NOPW Playwright is not installed");
  process.exit(3);
}

const [BASE, USER, PASS] = process.argv.slice(2);
const results = [];
const report = (id, title, ok, detail) => {
  results.push(ok);
  console.log(`${ok ? "PASS" : "FAIL"}  ui ${id} ${title}${detail ? ` (${detail})` : ""}`);
};

// UI_SPEC §6 chip colors: background / text.
const CHIP = {
  sorted: ["rgb(227, 243, 232)", "rgb(27, 99, 55)", "Sorted"],
  ready: ["rgb(227, 237, 251)", "rgb(23, 73, 156)", "Ready"],
  waiting: ["rgb(236, 238, 241)", "rgb(67, 74, 84)", "Waiting"],
  needs_you: ["rgb(255, 239, 208)", "rgb(115, 70, 0)", "Needs you"],
  duplicate: ["rgb(239, 230, 250)", "rgb(87, 39, 154)", "Duplicate"],
  problem: ["rgb(252, 229, 226)", "rgb(147, 25, 15)", "Problem"],
};

const SEARCH = "Search name or path";
// UI_ACCEPT_PART: "main" runs §2 to §5.6, "polish" runs §5.7 to §5.10 (the layout sweep), unset runs both.
const PART = process.env.UI_ACCEPT_PART || "all";
// UI_ACCEPT_ONLY=2.21,4.1 runs only those items (a debugging aid; a full run leaves it unset).
const ONLY = process.env.UI_ACCEPT_ONLY ? process.env.UI_ACCEPT_ONLY.split(",") : null;
const inPart = (id) => (!ONLY || ONLY.includes(id)) && (PART === "all" || (PART === "polish") === /^5\.(7|8|9|10)$/.test(id));
const MENU = '.ctx-menu[role="menu"]:not(.ctx-sub)';
// The pane's Actions button may sit below the fold; scroll first, so the scroll does not close the menu.
const clickPaneActions = async (page) => {
  const b = page.locator(".pane .pane-actions button").first();
  await b.scrollIntoViewIfNeeded();
  await page.waitForTimeout(300);
  await b.click();
};

const T0 = Date.now();
async function main() {
  let browser;
  try {
    browser = await chromium.launch();
  } catch (e) {
    console.log("NOPW Chromium for Playwright could not start: " + String(e.message).split("\n")[0]);
    process.exit(3);
  }
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  const page = await ctx.newPage();
  page.setDefaultTimeout(15000);
  const requests = [];
  page.on("request", (r) => requests.push(r.url()));
  const api = async (path, init) => {
    const r = await page.request.fetch(`${BASE}/api/v1${path}`, init);
    return r.json();
  };
  const first = async (view) => (await api(`/browse/files?view=${view}&limit=1`)).items[0];

  // Sign in through the real form.
  await page.goto(`${BASE}/login`);
  await page.getByLabel("Username").fill(USER);
  await page.getByLabel("Password").fill(PASS);
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.waitForSelector(".app-header");

  const check = async (id, title, fn) => {
    if (!inPart(id)) return;
    try {
      const r = await fn();
      const [ok, detail] = Array.isArray(r) ? r : [!!r, ""];
      report(id, title, ok, detail);
    } catch (e) {
      report(id, title, false, String(e.message || e).split("\n")[0].slice(0, 160));
    }
  };
  // The Files screen's first wait: the activity bar is on every tab (UI_SPEC v4 §2.2).
  const gotoBrowse = async (q = "") => {
    await page.goto(`${BASE}/${q}`);
    await page.waitForSelector("section.activity");
  };
  const search = async (text) => {
    const box = page.getByPlaceholder(SEARCH);
    await box.fill(text);
    await box.press("Enter");
  };
  const ids = {};
  for (const v of ["left", "sorted", "needs_you", "duplicates", "problems"]) ids[v] = await first(v);
  // A decodable video (its duration comes from the file's detail).
  const realFile = async () => {
    for (const f of (await api("/browse/files?view=all&limit=50&q=Real")).items) {
      const d = await api(`/files/${f.id}`);
      if (d.facts && d.facts.duration) return f;
    }
    return undefined;
  };
  const real = await realFile();
  // The file the browser cannot play (check_phase6.sh makes it: MPEG-4 in an AVI container)
  const unplayFile = async () => (await api("/browse/files?view=all&limit=50&q=Unplayable")).items[0];
  const unplay = await unplayFile();

  // ---------------- §2 Browse: header ----------------
  await gotoBrowse();
  await check("2.1", "header shows the app name", async () => {
    const t = await page.locator(".app-header").innerText();
    return [/mediaMaster/i.test(t), t.split("\n")[0]];
  });
  await check("2.2", "the counts Left to sort, Needs you and Sorted are in the sidebar and change by themselves when a file is sorted; the activity bar is quiet (\"Nothing is running\") (UI_SPEC v4 §2.2, §2.3: no header sentence, the bar shows only while a job runs)", async () => {
    await gotoBrowse();
    const cnt = async (label) => Number((await page.locator(".side .side-item", { hasText: label }).first().locator(".count").innerText()).replace(/,/g, ""));
    const quiet = await page.locator(".activity .activity-quiet").innerText().catch(() => "");
    const leftBefore = await cnt("Left to sort");
    const sortedBefore = await cnt("Sorted");
    // Sort one Ready file through the API (not the page): the sidebar counts must change by themselves.
    const ready = await first("left");
    const pv = await (await page.request.post(`${BASE}/api/v1/plans/apply`, { data: { file_ids: [ready.id] } })).json();
    const r = await page.request.post(`${BASE}/api/v1/plans/apply?preview=false&preview_token=${pv.preview_token}`,
      { data: { file_ids: [ready.id] } });
    if (!r.ok()) return [false, "apply failed"];
    await page.waitForFunction(([l, s0]) => {
      const items = [...document.querySelectorAll(".side .side-item")];
      const count = (w) => Number((items.find((i) => i.textContent.includes(w))?.querySelector(".count")?.textContent || "").replace(/,/g, ""));
      return count("Sorted") === s0 + 1 && count("Left to sort") < l;
    }, [leftBefore, sortedBefore], { timeout: 15000 }).catch(() => undefined);
    const leftAfter = await cnt("Left to sort");
    const sortedAfter = await cnt("Sorted");
    return [/Nothing is running/.test(quiet) && leftAfter === leftBefore - 1 && sortedAfter === sortedBefore + 1,
      `quiet "${quiet.trim()}"; left ${leftBefore} → ${leftAfter}; sorted ${sortedBefore} → ${sortedAfter}`];
  });
  await check("2.3", "search box finds by file name and by matched title", async () => {
    await gotoBrowse("?view=all");
    await search("Huge Show");
    await page.waitForFunction(() => /Huge Show/.test(document.querySelector(".files-list").innerText));
    const byTitle = await page.locator(".files-list").innerText();
    await search("S20E050");
    await page.waitForFunction(() => /S20E050/.test(document.querySelector(".files-list").innerText));
    const n = await page.locator(".frow").count();
    await search("");
    return [/Huge Show/.test(byTitle) && n >= 1, `title hit, ${n} row(s) for S20E050`];
  });
  await check("2.4", "pill 'Preview mode: nothing moves until you say so' while dry run is on", async () => {
    const t = await page.locator(".preview-pill").innerText();
    const sw = await page.getByRole("switch", { name: "Preview mode" }).getAttribute("aria-checked");
    return [/Preview mode: nothing moves until you say so/.test(t) && sw === "true", `${t}; switch on`];
  });

  // ---------------- §2 Browse: sidebar ----------------
  await check("2.5", "status views with live counts; default view is Left to sort", async () => {
    await gotoBrowse();
    const s = await api("/summary");
    const labels = ["All files", "Left to sort", "Needs you", "Sorted", "Duplicates", "Problems"];
    const want = [s.total, s.left, s.needs_you, s.sorted, s.duplicates, s.problems];
    const got = [];
    for (const l of labels) {
      const item = page.locator(".side .side-item", { hasText: l }).first();
      got.push(Number((await item.locator(".count").innerText()).replace(/,/g, "")));
    }
    const pressed = await page.locator(".side .side-item.is-active span").first().innerText();
    return [JSON.stringify(got) === JSON.stringify(want) && pressed === "Left to sort", `${got.join("/")}; default ${pressed}`];
  });
  await check("2.6", "folders with live counts: New files, Movies, TV, Anime", async () => {
    const heads = await page.locator(".side .lib-head").allInnerTexts();
    const counts = await page.locator(".side .folder-item .count").allInnerTexts();
    const ok = ["New files", "Movies", "TV", "Anime"].every((l) => heads.some((h) => h.includes(l))) &&
      counts.length >= 4 && counts.every((t) => /\d|Not counted/.test(t));
    return [ok, `${heads.map((h) => h.split("\n")[0]).join(", ")}; ${counts.length} folder counts`];
  });
  await check("2.7", "a link to Settings in the header", async () => {
    await gotoBrowse();
    await page.locator(".header-links").getByRole("link", { name: "Settings" }).click();
    await page.waitForURL(/\/settings/);
    await gotoBrowse();
    return true;
  });

  // ---------------- §2 Browse: file list ----------------
  await check("2.8", "view title, file count and 'Sort the N ready files' in the menu of the selection", async () => {
    await gotoBrowse("?view=left");
    await page.waitForFunction(() => !/Loading/.test(document.querySelector(".list-head-block")?.innerText ?? "Loading"), null, { timeout: 8000 }).catch(() => {});
    const head = (await page.locator(".list-head-block").innerText()).replace(/,/g, "");
    const s = await api("/summary");
    await page.locator('.frow[data-key^="f:"] .name').first().click();
    await page.keyboard.press("Control+a");
    await clickPaneActions(page);
    const opened = await page.waitForSelector(MENU, { timeout: 4000 }).then(() => true, () => false);
    const item = opened ? await page.getByRole("menuitem", { name: /^Sort the / }).count() : 0;
    const pane = (await page.locator(".pane").innerText()).replace(/\n/g, " | ").slice(0, 80);
    const menuText = opened ? (await page.locator(MENU).first().innerText()).replace(/\n/g, " | ").slice(0, 120) : "";
    await page.keyboard.press("Escape");
    return [head.includes("Left to sort") && head.includes(String(s.left)) && item === 1 && s.ready > 0,
      `${head.replace(/\n/g, " · ").slice(0, 60)}; menu ${opened ? `item ${item}: ${menuText}` : `did not open; pane: ${pane}`}`];
  });
  await check("2.9", "columns: thumbnail, name with one line under it, status, size", async () => {
    await gotoBrowse("?view=left");
    const row = page.locator('.frow[data-key^="f:"]').first();
    await row.waitFor();
    const parts = await Promise.all([".thumb", ".name", ".sub", ".chip", ".cell-size"].map((s) => row.locator(s).count()));
    return [parts.every((n) => n === 1), parts.join(",")];
  });
  await check("2.10", "line under the name: Ready 'Goes to …', Sorted its path, Duplicate 'Second copy of …', else the reason", async () => {
    const r = ids.left, s = ids.sorted, d = ids.duplicates, n = ids.needs_you;
    const ok = /^Goes to /.test(r.sub) && s.sub.includes("/") && /^Second copy of /.test(d.sub) && n.sub.length > 5 && !/^Goes to /.test(n.sub);
    // And the page shows the same words.
    await gotoBrowse("?view=left");
    await page.waitForSelector('.frow[data-key^="f:"]');
    const text = await page.locator(".files-list").innerText();
    return [ok && text.includes("Goes to "), `${r.sub.slice(0, 40)} | ${s.sub.slice(0, 30)} | ${d.sub.slice(0, 30)} | ${n.sub.slice(0, 30)}`];
  });
  await check("2.11", "folder views: the list title, folders first with their file count (\"N files\", UI_SPEC v4 §2.3 and §2.4: no breadcrumb, no sorted / total), then files", async () => {
    // The New files heading opens its folder (`?folder=`); the folder rows are the All files view's (the default view is Left to sort).
    const libsNow = await api("/libraries");
    await gotoBrowse(`?view=all&folder=${encodeURIComponent(libsNow.new[0].path)}`);
    await page.waitForSelector('.frow[data-key^="d:"], .frow[data-key^="f:"]');
    const folder = page.locator('.frow[data-key^="d:"]').first();
    const hasFolder = (await folder.count()) > 0;
    const sub = hasFolder ? (await folder.locator(".cell-status").innerText()).trim() : "no folder row";
    const title = (await page.locator(".list-title").innerText()).trim();
    const firstKey = await page.locator(".frow").first().getAttribute("data-key");
    return [hasFolder && /^[\d,]+ files?$/.test(sub) && firstKey.startsWith("d:") && title.length > 0,
      `title ${title}; first folder row says '${sub}'`];
  });
  await check("2.12", "status views group files under a collapsible title row ('Series · N files · M sorted')", async () => {
    await gotoBrowse();
    const groups = await page.locator(".group-row").count();
    return [groups > 0, "no group rows: a series is a folder row ('N files') that opens, not a collapsible title (UI_SPEC v4 §2.4)"];
  });
  await check("2.13", "virtualized and paginated on the server (1,000-episode search result)", async () => {
    await gotoBrowse("?view=all");
    requests.length = 0;
    await search("Huge Show");
    await page.waitForSelector('.frow[data-key^="f:"]');
    await page.waitForTimeout(500);
    const dom = await page.locator(".frow").count();
    const limited = requests.filter((u) => /\/browse\/(files|groups)\?.*limit=\d+/.test(u)).length;
    return [dom < 100 && limited > 0, `${dom} rows in the page for a 1,000-episode search; ${limited} limited request(s)`];
  });
  await check("2.14", "select a row opens its pane; arrows move; Enter runs the single file's primary action (Watch); '/' focuses search", async () => {
    await gotoBrowse("?view=left");
    // The first Ready row: a copy still waiting to be taken (or a duplicate copy) has no Watch action.
    const rows = page.locator('.frow[data-key^="f:"]', { hasText: "Ready" });
    await rows.first().locator(".name").click();
    await page.waitForSelector(".pane .pane-title");
    const t1 = await page.locator(".pane .pane-title").innerText();
    await page.keyboard.press("ArrowDown");
    const moved = await page.waitForFunction((t) => document.querySelector(".pane .pane-title")?.textContent !== t, t1, { timeout: 4000 })
      .then(() => true, () => false);
    if (!moved) {
      const at = await page.evaluate(() => `${document.activeElement?.className || document.activeElement?.tagName}; menus ${document.querySelectorAll(".ctx-menu").length}`);
      return [false, `${t1}; ArrowDown did not move the pane (focus on ${at})`];
    }
    const t2 = await page.locator(".pane .pane-title").innerText();
    await page.keyboard.press("ArrowUp");  // back to the Ready file, whose primary action is Watch
    await page.waitForFunction((t) => document.querySelector(".pane .pane-title")?.textContent === t, t1, { timeout: 4000 }).catch(() => {});
    await page.keyboard.press("Enter");  // Enter on a file: Watch (UI_SPEC v4 §2.4)
    await page.waitForSelector(".mm-player");
    const watching = await page.locator(".mm-player").getAttribute("aria-label");
    await page.keyboard.press("Escape");
    await page.waitForSelector(".mm-player", { state: "detached" });
    await page.keyboard.press("/");
    const focused = await page.evaluate(() => document.activeElement?.getAttribute("placeholder"));
    return [focused === SEARCH && !!watching, `${t1}; arrow to ${t2}; Enter: ${watching}; / → ${focused}`];
  });
  await check("2.15", "statuses as word plus color (six chips, UI_SPEC §6 colors)", async () => {
    const out = [];
    for (const [st, [bg, fg, word]] of Object.entries(CHIP)) {
      const r = await page.evaluate(([st, word]) => {
        const el = document.createElement("span");
        el.className = `chip chip-${st}`; el.textContent = word;
        document.body.appendChild(el);
        const cs = getComputedStyle(el); const res = [cs.backgroundColor, cs.color]; el.remove(); return res;
      }, [st, word]);
      out.push(r[0] === bg && r[1] === fg ? null : `${st} ${r.join("/")}`);
    }
    // Every chip on screen carries its word.
    const words = await page.locator(".files-list .chip").allInnerTexts();
    const okWords = words.every((w) => Object.values(CHIP).some((c) => c[2] === w.trim()));
    return [out.every((x) => !x) && okWords, out.filter(Boolean).join("; ") || `${words.length} chips with words`];
  });

  // ---------------- §2 Browse: preview pane ----------------
  // Open one file in the pane the way a user would: search for its name, then click its row.
  const open = async (file) => {
    await gotoBrowse("?view=all");
    await search(file.name);
    const row = page.locator(`.frow[data-key="f:${file.id}"]`);
    await row.waitFor();
    await row.locator(".name").click();
    await page.waitForFunction((n) => document.querySelector(".pane .pane-title")?.textContent === n, file.name);
    await page.waitForSelector(".pane .chip");
  };
  // The pane's one Actions button opens the menu; returns the menu's text.
  const paneMenuText = async () => {
    await clickPaneActions(page);
    await page.waitForSelector(MENU, { timeout: 4000 }).catch(async () => {
      throw new Error(`no menu after Actions; pane: ${(await page.locator(".pane").innerText()).replace(/\n/g, " | ").slice(0, 80)}`);
    });
    return page.locator(MENU).first().innerText();
  };
  await check("2.16", "player area 16:9 with poster frame and play button, then four stills (start, 25%, 50%, 75%)", async () => {
    if (!unplay) return [false, "no unplayable fixture file (ffmpeg missing?)"];
    await open(unplay);
    const box = await page.locator(".pane .pane-player").boundingBox();
    const ratio = box.width / box.height;
    const play = await page.locator(".pane .pane-player .play").count();
    // A format the browser cannot play: the pane shows its four stills and the words (UI_SPEC v4 §2.5).
    const stills = await page.locator(".pane .stills img").count();
    const words = await page.locator(".pane").innerText();
    return [Math.abs(ratio - 16 / 9) < 0.05 && play === 1 && stills === 4 && /cannot play in the browser/.test(words),
      `ratio ${ratio.toFixed(2)}, play ${play}, stills in the pane ${stills}`];
  });
  await check("2.17", "status chip, matched title and 'Season · Episode · Title' or 'Movie'", async () => {
    const ep = (await api("/browse/files?view=left&limit=200")).items.find((f) => /S\d+E\d+/i.test(f.name));
    await open(ep);
    const t = (await page.locator(".pane").innerText()).replace(/\n/g, " | ");
    const mv = (await api("/browse/files?view=sorted&limit=50")).items.find((f) => f.sub.startsWith("Movies/"));
    await open(mv);
    const t2 = (await page.locator(".pane").innerText()).replace(/\n/g, " | ");
    const flags = { ready: /Ready/.test(t), season_episode: /Season \d+ · Episode \d+/.test(t), movie_sorted: /Sorted/.test(t2), movie_word: /Movie/.test(t2) };
    return [Object.values(flags).every(Boolean), `${JSON.stringify(flags)}; ep pane: ${t.slice(t.indexOf('Matched to'), t.indexOf('Matched to') + 120)}`];
  });
  await check("2.18", "a note box when something needs explaining (why it needs you)", async () => {
    await open(ids.needs_you);
    const n = await page.locator(".pane .matched .muted").innerText();
    return [n.length > 10, n.slice(0, 80)];
  });
  await check("2.19", "facts: quality, length, size, audio languages, subtitle languages, matched by", async () => {
    await open(real || ids.sorted);
    const dts = await page.locator(".pane dt").allInnerTexts();
    const want = ["Quality", "Length", "Size", "Audio", "Subtitles", "Matched by"];
    const audio = await page.locator(".pane dt", { hasText: "Audio" }).first()
      .evaluate((el) => el.nextElementSibling?.textContent ?? "").catch(() => "");
    return [want.every((w) => dts.includes(w)), `${dts.join(", ")}; audio: ${audio}`];
  });
  await check("2.20", "'Where it is now' and, for Ready, 'Where it will go'", async () => {
    await open(await first("left"));
    const t = await page.locator(".pane").innerText();
    return [t.includes("Where it is now") && t.includes("Where it will go"), t.replace(/\n/g, " | ").slice(0, 120)];
  });
  await check("2.21", "actions by status (the menu of the pane's Actions): Ready, Sorted, Needs you, Duplicate, Problem", async () => {
    // The duplicate groups come from "Look for duplicates" (POST /duplicates/scan); the fixture's second copy has the same bytes.
    const scanRes = await page.request.post(`${BASE}/api/v1/duplicates/scan`);
    const scanNote = `scan ${scanRes.status()}, all groups ${(await api("/duplicates?status=all&limit=1")).total}`;
    for (let i = 0; i < 40 && !(await api("/duplicates?status=live&limit=1")).items?.length; i++) await page.waitForTimeout(250);
    const want = {
      left: ["Sort this file", "Change match"],
      sorted: ["Undo", "Change match"],
      needs_you: ["Leave it here", "Change match"],
      problems: ["Try again"],
    };
    const miss = [];
    for (const [v, labels] of Object.entries(want)) {
      await open(await first(v));
      const menu = await paneMenuText();
      for (const l of labels) if (!menu.includes(l)) miss.push(`${v}: ${l}`);
      await page.keyboard.press("Escape");
    }
    // "Search for a title" is in the Change match dialog.
    await open(await first("needs_you"));
    await paneMenuText();
    await page.getByRole("menuitem", { name: "Change match" }).click();
    await page.waitForSelector(".cm-dialog");
    if (!/Search for a title/.test(await page.locator(".cm-dialog").innerText())) miss.push("Change match: Search for a title");
    await page.keyboard.press("Escape");
    // Duplicate: the compare view is in the pane (no button).
    // A copy of a live group: its compare view is the group's members (UI_SPEC v4 §2.5)
    const grp = (await api("/duplicates?status=live&limit=1&members=true")).items?.[0];
    // The Duplicates view lists a group's copies that have their own row; a sorted hard link or copy
    // is shown once, through its original (UI_SPEC v4 §2.4). The copy opened is a member the view lists.
    const memIds = new Set((grp?.members || []).map((m) => m.media_file_id));
    await gotoBrowse("?view=duplicates");
    await page.waitForSelector('.frow[data-key^="f:"]', { timeout: 10000 }).catch(() => {});
    const listed = await page.locator('.frow[data-key^="f:"]').evaluateAll((els) => els.map((e) => e.getAttribute("data-key")));
    const shownKey = listed.find((k) => memIds.has(Number(k.slice(2))));
    const mem = shownKey ? { media_file_id: Number(shownKey.slice(2)) } : null;
    if (process.env.UI_ACCEPT_DEBUG) console.log("DBG", JSON.stringify({ id: grp?.id, n: grp?.members?.length, mem, listed }).slice(0, 400));
    if (!grp) { miss.push(`duplicates: no live group (${scanNote})`); return [false, miss.join("; ")]; }
    if (!mem) { miss.push(`duplicates: no member of live group ${grp.id} is listed in view=duplicates (rows ${listed.slice(0, 5).join(",")})`); return [false, miss.join("; ")]; }
    await page.locator(`.frow[data-key="f:${mem.media_file_id}"] .name`).click({ timeout: 5000 }).catch(async () => {
      const keys = await page.locator(".frow").evaluateAll((els) => els.slice(0, 5).map((e) => e.getAttribute("data-key")));
      miss.push(`duplicates: member ${mem.media_file_id} not in view=duplicates (rows ${keys.join(",")}; view ${page.url()})`);
    });
    if (miss.length) return [false, miss.join("; ")];
    await page.waitForSelector(".pane .chip");
    if (!(await page.locator(".pane .pane-compare").count())) miss.push(`duplicates: Compare the copies (pane: ${(await page.locator(".pane").innerText()).replace(/\n/g, " | ").slice(0, 160)})`);
    return [miss.length === 0, miss.join("; ") || "all present; compare view shows in the pane"];
  });

  // ---------------- §3 thumbnails and preview ----------------
  await check("3.1", "every video row shows a real frame or 'No preview'", async () => {
    await gotoBrowse("?view=all");
    await page.waitForSelector('.frow[data-key^="f:"] .thumb');
    await page.waitForTimeout(800);
    const r = await page.evaluate(() => [...document.querySelectorAll('.frow[data-key^="f:"] .thumb')].map((t) => {
      const img = t.querySelector("img");
      if (img) return img.complete && img.naturalWidth > 0 ? "frame" : img.complete ? "broken" : "loading";
      return t.innerText.includes("No preview") ? "none" : "empty";
    }));
    const bad = r.filter((x) => x === "broken" || x === "empty").length;
    return [bad === 0 && r.length > 0, `${r.length} rows: ${r.filter((x) => x === "frame").length} frames, ${r.filter((x) => x === "none").length} "No preview"`];
  });
  await check("3.2", "poster: one frame, 320 px wide, made on first view and cached", async () => {
    if (!real) return [false, "no decodable fixture video"];
    const a = await page.request.get(`${BASE}/api/v1/files/${real.id}/thumb`);
    const b = await page.request.get(`${BASE}/api/v1/files/${real.id}/thumb`);
    const dims = await page.evaluate(async (u) => {
      const img = new Image(); img.src = u; await img.decode(); return img.naturalWidth;
    }, `${BASE}/api/v1/files/${real.id}/thumb`);
    return [a.status() === 200 && /image\/jpeg/.test(a.headers()["content-type"]) && b.status() === 200 && dims <= 320,
      `${a.status()} ${a.headers()["content-type"]}, ${dims} px, cache ${a.headers()["cache-control"]}`];
  });
  await check("3.3", "stills are made only when a file is opened (the pane, or Watch when the browser cannot play it), never while browsing the list (UI_SPEC v4 §2.5, v3 §3)", async () => {
    requests.length = 0;
    await gotoBrowse("?view=all");
    await page.waitForTimeout(500);
    const before = requests.filter((u) => /\/frames\//.test(u)).length;
    if (!unplay) return [before === 0, "no unplayable fixture file to open"];
    requests.length = 0;
    await open(unplay);
    await page.waitForSelector(".pane .stills img", { timeout: 15000 }).catch(() => undefined);
    await page.waitForTimeout(800);
    const opened = requests.filter((u) => /\/frames\//.test(u)).length;
    // Watch: the browser cannot play the file, so the dialog shows the same four stills.
    await page.locator(".pane .poster").click();
    await page.waitForSelector(".mm-player .stills img", { timeout: 15000 }).catch(() => undefined);
    const watchStills = await page.locator(".mm-player .stills img").count();
    return [before === 0 && opened >= 4 && watchStills === 4,
      `${before} still requests while browsing, ${opened} when the file is opened, ${watchStills} stills in Watch`];
  });
  await check("3.4", "never pre-generate for a whole library: thumbnails only for rows shown", async () => {
    await gotoBrowse("?view=all");
    requests.length = 0;
    await search("Huge Show");
    await page.waitForSelector('.frow[data-key^="f:"]');
    await page.waitForTimeout(800);
    const thumbs = requests.filter((u) => /\/thumb$/.test(u)).length;
    const rows = await page.locator(".frow").count();
    return [thumbs <= rows + 2, `${thumbs} thumbnail requests for ${rows} rows shown (1,000-episode search)`];
  });
  await check("3.5", "playback streams the original with HTTP Range; play only when the browser can play it", async () => {
    if (!real) return [false, "no decodable fixture video"];
    const r = await page.request.get(`${BASE}/api/v1/files/${real.id}/stream`, { headers: { Range: "bytes=0-99" } });
    await open(real);
    await page.locator(".pane .poster").click();
    await page.waitForSelector(".mm-player");
    const shown = await page.waitForFunction(() => document.querySelector(".mm-player video, .mm-player .player-stills"), null, { timeout: 10000 })
      .then(() => true, () => false);
    let played = "nothing shown";
    if (shown) {
      played = (await page.locator(".mm-player video").count()) ? "video element shown"
        : /cannot play in the browser/.test(await page.locator(".mm-player").innerText()) ? "format message shown" : "no message";
    }
    return [r.status() === 206 && played !== "no message" && played !== "nothing shown", `stream ${r.status()} ${r.headers()["content-range"]}; ${played}`];
  });

  // ---------------- §4 Settings ----------------
  await page.goto(`${BASE}/settings`);
  await page.waitForSelector("#h-naming");
  await check("4.1", "one scrolling page of cards, a header link back to Files, Save changes with its three statuses", async () => {
    const back = await page.locator(".header-links").getByRole("link", { name: "Files" }).count();
    const bar = page.locator(".settings-save");
    const s1 = await bar.innerText();
    const box = page.locator("#colon");
    await page.locator("summary", { hasText: "Custom names" }).click();
    const old = await box.inputValue();
    await box.fill(old === " - " ? " – " : " - ");
    await page.waitForFunction(() => /You have unsaved changes/.test(document.querySelector(".settings-save").innerText));
    await box.fill(old);
    await page.waitForFunction(() => /No changes yet|All changes saved/.test(document.querySelector(".settings-save").innerText));
    await box.fill(old === " - " ? " – " : " - ");
    await bar.getByRole("button", { name: "Save changes" }).click();
    await page.waitForFunction(() => /All changes saved/.test(document.querySelector(".settings-save").innerText));
    await box.fill(old);
    await bar.getByRole("button", { name: "Save changes" }).click();
    await page.waitForFunction(() => /All changes saved/.test(document.querySelector(".settings-save").innerText));
    const cards = await page.locator(".mm-card").count();
    return [back === 1 && /No changes yet/.test(s1) && cards >= 8, `${cards} cards; statuses seen`];
  });
  await check("4.2", "Folders card: Movies, TV, Anime, New files (optional), help line, path box, Browse", async () => {
    const card = page.locator(".mm-card", { has: page.locator("h2", { hasText: "Folders" }) }).first();
    const t = (await card.innerText()).replace(/\s+/g, " ");
    const browse = card.getByRole("button", { name: /Browse/ });
    const n = await browse.count();
    await browse.first().click();
    await page.waitForTimeout(400);
    const after = await page.locator(".picker").count();
    const miss = ["Movies", "TV", "Anime", "New files (optional)"].filter((w) => !t.includes(w));
    const ok = miss.length === 0 && n >= 4 && (await card.locator('input[type="text"]').count()) >= 4 && after === 1;
    await page.keyboard.press("Escape");
    return [ok, `${n} Browse buttons; folder browser opens ${after === 1 ? "yes" : "no"}${miss.length ? `; text lacks ${miss.join(", ")}` : ""}`];
  });
  await check("4.3", "Sources card: three ordered lists; rows with position, name, note, move up/down, On/Off", async () => {
    await page.waitForSelector("text=Used first");
    const t = await page.locator("main, body").first().innerText();
    const ups = await page.getByRole("button", { name: /up/i }).count();
    const switches = await page.locator(".mm-switch").count();
    const ok = /Movies/.test(t) && /TV/.test(t) && /Anime/.test(t) && /Used first/.test(t) &&
      /(Backup|Switched off)/.test(t) && /(No key needed|Key entered|Needs a key, add it below)/.test(t) && ups >= 6 && switches >= 6;
    return [ok, `${ups} move-up buttons, ${switches} switches`];
  });
  await check("4.4", "API keys card: TMDB, TVDB, OMDb, AniDB; Not set / Entered; help; masked box with Show/Hide; Test in words", async () => {
    const card = page.locator(".mm-card", { has: page.locator("h2", { hasText: "API keys" }) }).first();
    const t = await card.innerText();
    const masked = await card.locator('input[type="password"]').count();
    await card.getByRole("button", { name: "Show" }).first().click();
    const shown = await card.locator('input[type="text"]').count();
    await card.getByRole("button", { name: "Test" }).first().click();
    await card.locator('[role="status"]').first().waitFor();
    await page.waitForFunction(() => {
      const el = [...document.querySelectorAll('.mm-card [role="status"]')][0];
      return el && el.textContent && !/Testing/.test(el.textContent);
    });
    const words = await card.locator('[role="status"]').first().innerText();
    const ok = ["TMDB", "TVDB", "OMDb", "AniDB"].every((w) => t.includes(w)) && /(Not set|Entered)/.test(t) && masked >= 2 && shown >= 1 && words.length > 3;
    return [ok, `test said: ${words.slice(0, 60)}`];
  });
  await check("4.5", "more cards in the same style: Naming, Rules, Advanced, About (+ Routing, Media servers, Webhook, History, Quarantine)", async () => {
    // v4 §4: the Activity card is gone (its link is the History tab), so it is not listed.
    const heads = await page.locator(".mm-card h2").allInnerTexts();
    const want = ["Naming", "Rules", "Advanced", "About", "Routing", "Media servers", "Webhook", "History", "Quarantine"];
    const miss = want.filter((w) => !heads.includes(w));
    // Advanced holds preview mode, deletions allowed and the anime layout.
    const adv = await page.locator(".mm-card", { has: page.locator("h2", { hasText: "Advanced" }) }).first().innerText();
    const advOk = /Preview mode/i.test(adv) && /delet/i.test(adv) && /anime/i.test(adv);
    return [miss.length === 0 && advOk, miss.length ? `missing ${miss.join(", ")}` : heads.join(", ")];
  });

  await check("4.6", "Settings at 1280 px: every one-line input, select and button is 44 – 60 px high (Routing rule, Media servers, Webhook included)", async () => {
    await page.goto(`${BASE}/settings`);
    await page.waitForSelector("#h-routing");
    await page.getByRole("button", { name: "Add a rule" }).click();
    await page.waitForSelector(".mm-rule");
    const browse = page.locator(".mm-rule").first().getByRole("button", { name: "Browse" });
    if (await browse.count()) { await browse.click(); await page.waitForSelector(".mm-rule .picker"); }
    const bad = await page.evaluate(() => {
      const out = [];
      const sel = 'input:not([type="checkbox"]):not([type="radio"]):not([type="hidden"]), select, button';
      for (const el of document.querySelectorAll(`.mm-card :is(${sel}), .settings-save :is(${sel})`)) {
        const r = el.getBoundingClientRect();
        if (!r.width || !r.height || el.closest("details:not([open])")) continue;
        if (r.height < 44 || r.height > 60) {
          const name = el.getAttribute("aria-label") || el.innerText || el.id || el.getAttribute("placeholder") || el.tagName;
          out.push(`${el.tagName.toLowerCase()} "${String(name).trim().slice(0, 24)}" ${Math.round(r.width)}x${Math.round(r.height)}`);
        }
      }
      return out;
    });
    const n = await page.locator(`.mm-card input:not([type="checkbox"]), .mm-card select, .mm-card button`).count();
    await page.goto(`${BASE}/settings`);  // drop the unsaved rule
    return [bad.length === 0, bad.length ? bad.slice(0, 4).join("; ") : `${n} controls checked`];
  });

  // ---------------- §5 rules for every screen ----------------
  await check("5.1", "lists are virtualized and paginated on the server", async () => {
    requests.length = 0;
    await gotoBrowse("?view=all");
    await page.waitForSelector('.frow[data-key^="f:"], .frow[data-key^="d:"]');
    const calls = requests.filter((u) => /\/api\/v1\/(browse\/(groups|files|folder)|journal|duplicates)\?/.test(u));
    const allLimited = calls.length > 0 && calls.every((u) => /limit=\d+/.test(u));
    const rows = await page.locator(".frow").count();
    const s = await api("/summary");
    return [allLimited && rows < s.total, `${calls.length} list requests, all with limit; ${rows} rows in the page for ${s.total} files`];
  });
  await check("5.2", "plain words: no internal state names or jargon on screen", async () => {
    const bad = [];
    for (const url of [`${BASE}/?view=all`, `${BASE}/?view=needs_you`, `${BASE}/settings`]) {
      await page.goto(url);
      await page.waitForTimeout(700);
      const t = await page.locator("body").innerText();
      for (const w of ["needs_review", "needs_you", "dry_run", "hardlink_fallback", "state_reason", "null", "undefined", "NaN", "[object"])
        if (new RegExp(`\\b${w.replace("[", "\\[")}\\b`).test(t)) bad.push(`${url.replace(BASE, "")}: ${w}`);
    }
    return [bad.length === 0, bad.join("; ") || "none found"];
  });
  await check("5.3", "destructive actions state what will happen and to how many files", async () => {
    await gotoBrowse("?view=left");
    await page.locator('.frow[data-key^="f:"] .name').first().click();
    await page.keyboard.press("Control+a");
    await clickPaneActions(page);
    await page.getByRole("menuitem", { name: /^Sort the / }).click();
    await page.waitForFunction(() => !/Counting/.test(document.querySelector('[role="alertdialog"]')?.innerText ?? "Counting"), null, { timeout: 8000 }).catch(() => {});
    const c = await page.locator('[role="alertdialog"]').innerText();
    await page.keyboard.press("Escape");
    return [/Sort the ready files\?/.test(c) && /moves to its place in your library/.test(c) && /\b\d[\d,]*\b/.test(c),
      c.replace(/\n/g, " ").slice(0, 140)];
  });
  await check("5.4", "empty states say what to do next", async () => {
    await page.goto(`${BASE}/?view=all`);
    await search("zzzz-no-such-file");
    await page.waitForSelector(".empty");
    const t = await page.locator(".empty").innerText();
    // A view with nothing in it (Duplicates after scanning is empty until "Find duplicates").
    const dup = await api("/duplicates?status=live&limit=1");
    return [/No file matches these filters\./.test(t) && /Clear filters/.test(t), `${t.replace(/\n/g, " ")}; duplicate groups ${dup.total ?? "?"}`];
  });
  await check("5.5", "columns stack at phone width (390 px, no sideways scroll; the views become a sheet)", async () => {
    await page.setViewportSize({ width: 390, height: 844 });
    const out = [];
    for (const url of [`${BASE}/`, `${BASE}/settings`]) {
      await page.goto(url);
      await page.waitForTimeout(700);
      const w = await page.evaluate(() => document.documentElement.scrollWidth);
      out.push(w);
    }
    await page.goto(`${BASE}/`);
    await page.waitForSelector(".files-list");
    const files = await page.locator(".files-list").boundingBox();
    const sheet = await page.locator(".views-toggle").count();
    const stacked = files.width >= 390 - 40 && sheet === 1;
    return [out.every((w) => w <= 390) && stacked, `scroll widths ${out.join(", ")} px; list ${Math.round(files.width)} px wide; views sheet ${sheet}`];
  });
  await check("5.6", "real labelled controls, text contrast ≥ 4.5:1, touch targets ≥ 44 px (phone width)", async () => {
    const res = [];
    for (const url of [`${BASE}/`, `${BASE}/settings`]) {
      await page.goto(url);
      await page.waitForTimeout(900);
      res.push(await page.evaluate(() => {
        const lum = (c) => {
          const m = c.match(/[\d.]+/g).map(Number);
          const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; };
          return [0.2126 * f(m[0]) + 0.7152 * f(m[1]) + 0.0722 * f(m[2]), m[3] ?? 1];
        };
        const bgOf = (el) => {
          for (let e = el; e; e = e.parentElement) {
            const c = getComputedStyle(e).backgroundColor;
            const a = c.match(/[\d.]+/g); if (a && (a.length < 4 || Number(a[3]) > 0.5)) return c;
          }
          return "rgb(255, 255, 255)";
        };
        const visible = (el) => { const r = el.getBoundingClientRect(); const cs = getComputedStyle(el);
          return r.width > 0 && r.height > 0 && cs.visibility !== "hidden" && cs.display !== "none"; };
        const unlabeled = [], small = [], low = [];
        for (const el of document.querySelectorAll("button, a[href], input, select, textarea")) {
          if (!visible(el) || el.closest("details:not([open])")) continue;
          const name = (el.getAttribute("aria-label") || el.innerText || el.value || "").trim() ||
            (el.id && document.querySelector(`label[for="${el.id}"]`)?.innerText) || el.closest("label")?.innerText ||
            (el.getAttribute("aria-labelledby") && document.getElementById(el.getAttribute("aria-labelledby"))?.innerText);
          if (!name) unlabeled.push(el.outerHTML.slice(0, 60));
          const r = (el.closest("label") || el).getBoundingClientRect();
          if (el.type !== "hidden" && r.height < 44 && !el.closest(".app-footer p")) small.push(`${el.tagName.toLowerCase()} "${(name || "").slice(0, 20)}" ${Math.round(r.height)}px`);
        }
        for (const el of document.querySelectorAll("body *")) {
          if (!visible(el) || !el.childNodes.length) continue;
          const own = [...el.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim());
          if (!own) continue;
          const cs = getComputedStyle(el);
          const [l1] = lum(cs.color), [l2] = lum(bgOf(el));
          const ratio = (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
          if (ratio < 4.5) low.push(`${el.tagName.toLowerCase()}.${el.className} "${el.textContent.trim().slice(0, 16)}" ${ratio.toFixed(2)}`);
        }
        return { unlabeled, small, low };
      }));
    }
    await page.setViewportSize({ width: 1280, height: 900 });
    const un = res.flatMap((r) => r.unlabeled), sm = res.flatMap((r) => r.small), lo = res.flatMap((r) => r.low);
    const detail = [un.length && `unlabelled: ${un.slice(0, 2).join(" ")}`, sm.length && `small: ${sm.slice(0, 3).join("; ")}`,
      lo.length && `low contrast: ${lo.slice(0, 3).join("; ")}`].filter(Boolean).join(" | ");
    return [!un.length && !sm.length && !lo.length, detail || "all controls labelled, ≥ 44 px, contrast ≥ 4.5:1"];
  });

  // ---------------- §5 polish: buttons inline, borders complete (tools/ui_polish.cjs) ----------------
  // One sweep measures every state below at 1280, 800 and 390 px; the next four items read it.
  const WIDTHS = [1280, 800, 390];
  // readyOnly: the nth Ready row (a copy in a duplicate group has no Sort action, UI_SPEC v4 §2.6).
  const openFile = async (view, nth = 0, readyOnly = false) => {
    await gotoBrowse(`?view=${view}`);
    await page.waitForSelector('.frow[data-key^="f:"]');
    const rows = readyOnly ? page.locator('.frow[data-key^="f:"]', { hasText: "Ready" }) : page.locator('.frow[data-key^="f:"]');
    await rows.locator(".name").nth(nth).click();
    await page.waitForSelector(".pane .pane-title");
    await page.waitForSelector(".pane .pane-actions button");
  };
  // Opens the pane's menu and picks one item (a label or a RegExp).
  const paneMenuPick = async (label) => {
    await clickPaneActions(page);
    await page.waitForSelector(MENU);
    await page.getByRole("menuitem", { name: label }).click();
  };
  const panes = async (pg, add) => {
    add(await polish.separator(pg, ".side", ".files-main"));
    add(await polish.separator(pg, ".files-list", ".pane"));
    const miss = await polish.selectedRing(pg, '.frow[aria-selected="true"]');
    if (miss.length) add(`ring: the selected row's ring does not show on the ${miss.join(", ")}`);
  };
  const anon = await (await browser.newContext({ viewport: { width: 1280, height: 900 } })).newPage();
  const states = [
    { name: "Browse, a Ready file selected", go: () => openFile("left", 1), after: panes },
    { name: "Browse, a Sorted file selected", go: () => openFile("sorted") },
    { name: "Browse, Needs you picker", go: () => openFile("needs_you") },
    { name: "Browse, Duplicates view", go: async () => { await openFile("duplicates"); } },
    { name: "Browse, Sort all question", go: async () => {
      await gotoBrowse("?view=left");
      await page.locator('.frow[data-key^="f:"] .name').first().click();
      await page.keyboard.press("Control+a");
      await paneMenuPick(/^Sort the /);
      await page.waitForSelector('[role="alertdialog"]');
    } },
    { name: "Browse, preview dialog", go: async () => { await openFile("left", 0, true); await paneMenuPick("Sort this file"); await page.waitForSelector(".dialog h2"); } },
    { name: "Browse, turning preview mode off", go: async () => { await gotoBrowse(); await page.getByRole("switch", { name: "Preview mode" }).click(); await page.waitForSelector(".switch-confirm"); } },
    { name: "Browse, folder view", go: async () => {
      // Below the sidebar's width the folders sit behind the Views and folders toggle (UI_SPEC v4 §5): open it first.
      await gotoBrowse();
      const toggle = page.locator(".views-toggle");
      if (await toggle.isVisible() && (await toggle.getAttribute("aria-expanded")) !== "true") await toggle.click();
      // The Movies folder in All files (as item 2.11 opens a folder; the sidebar's folder link keeps the default Left view, which Movies has none of).
      const libsNow = await api("/libraries");
      await page.goto(`${BASE}/?view=all&folder=${encodeURIComponent(libsNow.movie[0].path)}`);
      await page.waitForSelector('.frow[data-key^="d:"], .frow[data-key^="f:"]'); } },
    { name: "Browse, no match", go: async () => { await gotoBrowse("?view=all"); await search("zzzz-no-such-file"); await page.waitForSelector(".empty"); } },
    { name: "Settings, everything open", go: async () => {
      await page.goto(`${BASE}/settings`);
      await page.waitForSelector("#h-routing");
      await page.waitForSelector("text=Used first");
      await page.evaluate(() => document.querySelectorAll(".mm-card details").forEach((d) => { d.open = true; }));
      await page.locator(".mm-card", { has: page.locator("h2", { hasText: "Folders" }) }).first().getByRole("button", { name: "Browse" }).first().click();
      await page.getByRole("button", { name: "Add a rule" }).click();
      await page.waitForSelector(".mm-rule");
      await page.waitForSelector(".picker-item, .picker-list");
    } },
    { name: "wizard, Folders", go: async () => { await page.goto(`${BASE}/setup?step=2`); await page.waitForSelector(".mm-card"); await page.getByRole("button", { name: "Browse" }).first().click(); await page.waitForSelector(".picker"); } },
    { name: "wizard, Sources and API keys", go: async () => { await page.goto(`${BASE}/setup?step=3`); await page.waitForSelector("text=Used first"); } },
    { name: "wizard, last step", go: async () => { await page.goto(`${BASE}/setup?step=4`); await page.waitForSelector(".card h1"); } },
  ];
  let swept = { found: ["error: the sweep did not run"], seen: 0 };
  if (PART !== "main") try {
    swept = await polish.sweep(page, WIDTHS, states);
    const login = await polish.sweep(anon, WIDTHS, [
      { name: "login, wrong password", go: async () => {
        await anon.goto(`${BASE}/login`);
        await anon.getByLabel("Username").fill(USER);
        await anon.getByLabel("Password").fill("not the password");
        await anon.getByRole("button", { name: "Sign in" }).click();
        await anon.waitForSelector(".error");
      } },
    ]);
    swept = { found: swept.found.concat(login.found), seen: swept.seen + login.seen };
  } catch (e) {
    swept.found.push(`error: ${String(e.message || e).split("\n")[0]}`);
  }
  const screens = `${swept.seen} screens and states at ${WIDTHS.join(", ")} px`;
  await check("5.7", "buttons and their text are inline: every label is one line, centred, with its icon on that line, and nothing is clipped or scrolls (login, wizard, Browse states, dialogs, Settings; 1280, 800 and 390 px)", async () => {
    const d = polish.pick(swept.found, polish.INLINE);
    return [d.length === 0 && swept.seen >= states.length * WIDTHS.length, polish.say(d, screens)];
  });
  await check("5.8", "controls that share a row share its top and height (buttons, inputs, selects, the search box)", async () => {
    const d = polish.pick(swept.found, polish.ROWS);
    return [d.length === 0, polish.say(d, screens)];
  });
  await check("5.9", "borders are complete: every boxed control and card has its four sides, none is cut by a box that hides overflow, no square corner covers a rounded one, no doubled line; the line between the panes is on the side where they meet; the selected row's ring shows on four sides", async () => {
    const d = polish.pick(swept.found, polish.BORDERS);
    return [d.length === 0, polish.say(d, screens)];
  });
  await check("5.10", "focus rings show on all four sides (pixels read back from the screen; one control of each kind on Browse, Settings and the wizard)", async () => {
    const counted = [];
    const bad = [];
    await states[0].go();
    bad.push(...await polish.focusRings(page, { max: 30, counted }));
    await states[9].go();
    bad.push(...await polish.focusRings(page, { max: 45, counted }));
    await states[10].go();
    bad.push(...await polish.focusRings(page, { max: 20, counted, scope: ".card" }));
    const n = counted.reduce((a, b) => a + b, 0);
    return [bad.length === 0 && n >= 30, polish.say(bad, `${n} controls focused`)];
  });

  console.log(`INFO  ui part ${PART}: ${results.length} checks in ${Math.round((Date.now() - T0) / 1000)} s`);
  await browser.close();
  process.exit(results.every(Boolean) ? 0 : 1);
}

main().catch((e) => {
  console.log(`FAIL  ui harness error (${String(e.message || e).split("\n")[0]})`);
  process.exit(1);
});
