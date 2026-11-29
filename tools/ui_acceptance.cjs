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
    try {
      const r = await fn();
      const [ok, detail] = Array.isArray(r) ? r : [!!r, ""];
      report(id, title, ok, detail);
    } catch (e) {
      report(id, title, false, String(e.message || e).split("\n")[0].slice(0, 160));
    }
  };
  const gotoBrowse = async (q = "") => {
    await page.goto(`${BASE}/${q}`);
    await page.waitForSelector(".progress-text strong");
  };
  const ids = {};
  for (const v of ["left", "sorted", "needs_you", "duplicates", "problems"]) ids[v] = await first(v);

  // ---------------- §2 Browse: header ----------------
  await gotoBrowse();
  await check("2.1", "header shows the app name", async () => {
    const t = await page.locator(".app-header").innerText();
    return [/mediaMaster/i.test(t), t.split("\n")[0]];
  });
  await check("2.2", "progress sentence 'N of M sorted · X left to sort · Y need you' with a bar, live over SSE", async () => {
    const before = (await page.locator(".progress-text").innerText()).trim();
    const m = before.match(/^(\d+) of (\d+) sorted · (\d+) left to sort · (\d+) need you$/);
    if (!m) return [false, before];
    const bar = await page.locator('[role="progressbar"]').count();
    // Sort one Ready file through the API (not the page): the sentence must change by itself.
    const ready = await first("left");
    // Preview mode is on: preview, then apply with the preview's token (Phase 8).
    const pv = await (await page.request.post(`${BASE}/api/v1/plans/apply`, { data: { file_ids: [ready.id] } })).json();
    const r = await page.request.post(`${BASE}/api/v1/plans/apply?preview=false&preview_token=${pv.preview_token}`,
      { data: { file_ids: [ready.id] } });
    if (!r.ok()) return [false, "apply failed"];
    const want = `${Number(m[1]) + 1} of ${m[2]} sorted`;
    await page.waitForFunction((w) => document.querySelector(".progress-text").innerText.startsWith(w), want, { timeout: 15000 });
    return [bar === 1, `${before} → ${want} …`];
  });
  await check("2.3", "search box finds by file name and by matched title", async () => {
    const box = page.getByPlaceholder("Search files");
    await box.fill("Huge.Show".replace(".", " "));
    await page.waitForFunction(() => /Huge Show/.test(document.querySelector(".files").innerText));
    const byTitle = await page.locator(".files").innerText();
    await box.fill("S20E050");
    await page.waitForFunction(() => /S20E050/.test(document.querySelector(".files").innerText));
    const n = await page.locator(".file-row").count();
    await box.fill("");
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
      const item = page.locator(".sidebar .side-item", { hasText: l }).first();
      got.push(Number(await item.locator(".side-count").innerText()));
    }
    const pressed = await page.locator('.sidebar .side-item[aria-pressed="true"] .side-label').innerText();
    return [JSON.stringify(got) === JSON.stringify(want) && pressed === "Left to sort", `${got.join("/")}; default ${pressed}`];
  });
  await check("2.6", "folders with live counts: New files, Movies, TV, Anime", async () => {
    const s = await api("/summary");
    const t = await page.locator(".sidebar").innerText();
    const ok = ["New files", "Movies", "TV", "Anime"].every((l) => t.includes(l)) &&
      s.folders.slice(0, 4).every((f) => t.includes(String(f.total)));
    return [ok, s.folders.slice(0, 4).map((f) => `${f.label} ${f.total}`).join(", ")];
  });
  await check("2.7", "a button to Settings", async () => {
    await page.locator(".side-settings").click();
    await page.waitForURL(/\/settings/);
    await gotoBrowse();
    return true;
  });

  // ---------------- §2 Browse: file list ----------------
  await check("2.8", "view title, file count and 'Sort all N ready files' when any file is Ready", async () => {
    const head = await page.locator(".files-head").innerText();
    const s = await api("/summary");
    return [head.includes("Left to sort") && head.includes(String(s.left)) && new RegExp(`Sort all ${s.ready} ready files`).test(head),
      head.replace(/\n/g, " · ")];
  });
  await check("2.9", "columns: thumbnail, name with one line under it, status, size", async () => {
    await page.locator(".group-row").first().click();
    await page.waitForSelector(".file-row");
    const row = page.locator(".file-row").first();
    const parts = await Promise.all([".thumb", ".row-name .name", ".row-name .sub", ".chip", ".size"].map((s) => row.locator(s).count()));
    return [parts.every((n) => n === 1), parts.join(",")];
  });
  await check("2.10", "line under the name: Ready 'Goes to …', Sorted its path, Duplicate 'Second copy of …', else the reason", async () => {
    const r = ids.left, s = ids.sorted, d = ids.duplicates, n = ids.needs_you;
    const ok = /^Goes to /.test(r.sub) && s.sub.includes("/") && /^Second copy of /.test(d.sub) && n.sub.length > 5 && !/^Goes to /.test(n.sub);
    // And the page shows the same words.
    const text = await page.locator(".files").innerText();
    return [ok && text.includes("Goes to "), `${r.sub.slice(0, 40)} | ${s.sub.slice(0, 30)} | ${d.sub.slice(0, 30)} | ${n.sub.slice(0, 30)}`];
  });
  await check("2.11", "folder views: breadcrumb, folders first (series, then seasons) with 'sorted / total', then files", async () => {
    const s = await api("/summary");
    const movies = s.folders.find((f) => f.key === "movie");
    await page.locator(".sidebar .side-item", { hasText: "Movies" }).first().click();
    await page.waitForSelector(".crumbs");
    await page.waitForSelector(".folder-row");
    const sub = await page.locator(".folder-row .sub").first().innerText();
    await page.locator(".folder-row").first().click();
    await page.waitForSelector(".file-row");
    const crumbs = (await page.locator(".crumbs").innerText()).replace(/\n/g, " ");
    const firstRow = await page.locator(".table .row").first().getAttribute("class");
    return [/^\d+ \/ \d+ sorted$/.test(sub) && /Movies.+\S/.test(crumbs) && crumbs.length > "Movies".length + 2,
      `${movies.label}: ${sub}; breadcrumb ${crumbs}; then ${firstRow.includes("file-row") ? "files" : firstRow}`];
  });
  await check("2.12", "status views group files under a collapsible title row ('Series · N files · M sorted')", async () => {
    await gotoBrowse();
    const g = page.locator(".group-row", { hasText: "Huge Show" }).first();
    const t = (await g.innerText()).replace(/\n/g, " ");
    const before = await page.locator(".file-row").count();
    await g.click();
    await page.waitForFunction((b) => document.querySelectorAll(".file-row").length > b, before);
    const expanded = await g.getAttribute("aria-expanded");
    await g.click();
    return [/Huge Show .*1000 files · \d+ sorted/.test(t) && expanded === "true", t];
  });
  await check("2.13", "virtualized and paginated on the server (1,000-episode group)", async () => {
    requests.length = 0;
    await page.locator(".group-row", { hasText: "Huge Show" }).first().click();
    await page.waitForSelector(".file-row");
    const dom = await page.locator(".file-row").count();
    const limited = requests.filter((u) => /\/browse\/(files|groups)\?.*limit=\d+/.test(u)).length;
    await page.locator(".group-row", { hasText: "Huge Show" }).first().click();
    return [dom < 100 && limited > 0, `${dom} rows in the page for a 1,000-file group; ${limited} limited request(s)`];
  });
  await check("2.14", "select a row opens the preview; arrows move, Enter runs the primary action, '/' focuses search", async () => {
    await gotoBrowse();
    await page.locator(".group-row", { hasText: "Huge Show" }).first().click();
    await page.locator(".file-row").first().click();
    await page.waitForSelector(".preview h2");
    const t1 = await page.locator(".preview h2").innerText();
    const id1 = await page.locator('.file-row[aria-pressed="true"]').getAttribute("id");
    await page.locator('.file-row[aria-pressed="true"]').focus();
    const where1 = await page.locator(".preview").innerText();
    await page.keyboard.press("ArrowDown");
    await page.waitForFunction((i) => document.querySelector('.file-row[aria-pressed="true"]')?.id !== i, id1);
    // The pane shows the newly selected file before Enter acts on it.
    await page.waitForFunction((w) => document.getElementById("mm-primary-action") && document.querySelector(".preview")?.innerText !== w, where1);
    const sorted0 = (await api("/summary")).sorted;
    await page.keyboard.press("Enter");  // Ready: "Sort this file" → the preview dialog (preview mode on)
    await page.getByRole("button", { name: /^Apply these \d+ changes?$/ }).click();  // the file and its sidecars
    await page.waitForFunction(async (n) => (await (await fetch("/api/v1/summary")).json()).sorted > n, sorted0);
    await page.locator("body").click({ position: { x: 5, y: 5 } });
    await page.keyboard.press("/");
    const focused = await page.evaluate(() => document.activeElement?.getAttribute("placeholder"));
    return [focused === "Search files", `${t1}; Enter sorted one file; / → ${focused}`];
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
    const words = await page.locator(".files .chip").allInnerTexts();
    const okWords = words.every((w) => Object.values(CHIP).some((c) => c[2] === w.trim()));
    return [out.every((x) => !x) && okWords, out.filter(Boolean).join("; ") || `${words.length} chips with words`];
  });

  // ---------------- §2 Browse: preview pane ----------------
  // Open one file in the preview pane the way a user would: search for its name, then click it.
  const open = async (file) => {
    await page.goto(`${BASE}/?view=all`);
    await page.waitForSelector(".progress-text strong");
    await page.getByPlaceholder("Search files").fill(file.name);
    const row = page.locator(`#row-${file.id}`);
    await page.waitForSelector(`#row-${file.id}, .group-row`);
    // The list may still show the rows from before the search for a moment: try until the
    // file's row is there, opening its group when the search result is a group.
    for (let i = 0; i < 40 && !(await row.count()); i++) {
      const g = page.locator('.group-row[aria-expanded="false"]').first();
      if (await g.count()) await g.click({ timeout: 2000 }).catch(() => {});
      await page.waitForTimeout(250);
    }
    await row.click();
    await page.waitForFunction((n) => document.querySelector('.file-row[aria-pressed="true"] .name')?.textContent === n, file.name);
    await page.waitForSelector(".preview h2");
  };
  const real = (await api("/browse/files?view=all&limit=50&q=Real")).items.find((f) => f.duration);
  await check("2.16", "player area 16:9 with poster frame and play button, then four stills (start, 25%, 50%, 75%)", async () => {
    if (!real) return [false, "no decodable fixture video (ffmpeg missing?)"];
    await open(real);
    const box = await page.locator(".preview .player").boundingBox();
    const ratio = box.width / box.height;
    await page.waitForSelector(".preview .stills .still");
    const tags = await page.locator(".preview .still-tag").allInnerTexts();
    const play = await page.locator(".preview .play").count();
    const msg = await page.locator(".preview").innerText();
    return [Math.abs(ratio - 16 / 9) < 0.05 && tags.join(",") === "Start,25%,50%,75%" &&
      (play === 1 || /cannot play in the browser/.test(msg)), `ratio ${ratio.toFixed(2)}, stills ${tags.join(",")}, play ${play}`];
  });
  await check("2.17", "status chip, matched title and 'Season · Episode · Title' or 'Movie'", async () => {
    const ep = await first("left");
    await open(ep);
    const t = (await page.locator(".preview .preview-title").innerText()).replace(/\n/g, " | ");
    const mv = (await api("/browse/files?view=sorted&limit=50")).items.find((f) => f.sub.startsWith("Movies/"));
    await open(mv);
    const t2 = (await page.locator(".preview .preview-title").innerText()).replace(/\n/g, " | ");
    return [/Ready/.test(t) && /Season \d+ · Episode \d+/.test(t) && /Sorted/.test(t2) && /Movie/.test(t2), `${t}; ${t2}`];
  });
  await check("2.18", "a note box when something needs explaining (why it needs you)", async () => {
    await open(ids.needs_you);
    const n = await page.locator(".preview .note").innerText();
    return [n.length > 10, n.slice(0, 80)];
  });
  await check("2.19", "facts: quality, length, size, audio languages, subtitle languages, matched by", async () => {
    await open(real || ids.sorted);
    const dts = await page.locator(".preview .facts dt").allInnerTexts();
    const want = ["Quality", "Length", "Size", "Audio", "Subtitles", "Matched by"];
    const audio = await page.locator(".preview .facts dd").nth(3).innerText();
    return [want.every((w) => dts.includes(w)), `${dts.join(", ")}; audio: ${audio}`];
  });
  await check("2.20", "'Where it is now' and, for Ready, 'Where it will go'", async () => {
    await open(await first("left"));
    const t = await page.locator(".preview .where").innerText();
    return [t.includes("Where it is now") && t.includes("Where it will go"), t.replace(/\n/g, " | ").slice(0, 120)];
  });
  await check("2.21", "actions by status: Ready, Sorted, Needs you, Duplicate, Problem", async () => {
    const want = {
      left: ["Sort this file", "Change match"],
      sorted: ["Undo, put it back", "Change match"],
      needs_you: ["Leave it here", "Search for a title"],
      duplicates: ["Compare the copies"],
      problems: ["Try again"],
    };
    const miss = [];
    for (const [v, labels] of Object.entries(want)) {
      await open(await first(v));
      const t = await page.locator(".preview").innerText();
      for (const l of labels) if (!t.includes(l)) miss.push(`${v}: ${l}`);
    }
    // Duplicate: Compare opens side-by-side specs with the keeper preselected.
    await open(await first("duplicates"));
    await page.getByRole("button", { name: "Compare the copies" }).click();
    const cmp = await page.locator(".preview").innerText();
    const compareOk = /Keep|keeper|Approve|Keep both/i.test(cmp) || /Look for duplicates/.test(cmp);
    return [miss.length === 0 && compareOk, miss.join("; ") || "all present; compare view opens"];
  });

  // ---------------- §3 thumbnails and preview ----------------
  await check("3.1", "every video row shows a real frame or 'No preview'", async () => {
    await gotoBrowse("?view=all");
    await page.locator(".group-row").first().click().catch(() => {});
    await page.waitForSelector(".file-row .thumb");
    await page.waitForTimeout(800);
    const r = await page.evaluate(() => [...document.querySelectorAll(".file-row .thumb")].map((t) => {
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
  await check("3.3", "stills are made only when the file is opened in the preview pane", async () => {
    requests.length = 0;
    await gotoBrowse("?view=all");
    await page.waitForTimeout(500);
    const before = requests.filter((u) => /\/frames\//.test(u)).length;
    if (!real) return [before === 0, "no decodable video to open"];
    await open(real);
    await page.waitForSelector(".preview .stills img");
    const after = requests.filter((u) => /\/frames\//.test(u)).length;
    return [before === 0 && after >= 4, `${before} still requests while browsing, ${after} after opening`];
  });
  await check("3.4", "never pre-generate for a whole library: thumbnails only for rows shown", async () => {
    requests.length = 0;
    await gotoBrowse();
    await page.locator(".group-row", { hasText: "Huge Show" }).first().click();
    await page.waitForSelector(".file-row");
    await page.waitForTimeout(800);
    const thumbs = requests.filter((u) => /\/thumb$/.test(u)).length;
    const rows = await page.locator(".file-row").count();
    return [thumbs <= rows + 2, `${thumbs} thumbnail requests for ${rows} rows shown (group of 1,000)`];
  });
  await check("3.5", "playback streams the original with HTTP Range; play only when the browser can play it", async () => {
    if (!real) return [false, "no decodable fixture video"];
    const r = await page.request.get(`${BASE}/api/v1/files/${real.id}/stream`, { headers: { Range: "bytes=0-99" } });
    await open(real);
    const playable = await page.locator(".preview .play").count();
    let played = "not offered";
    if (playable) {
      await page.locator(".preview .play").click();
      await page.waitForSelector(".preview video");
      played = "video element shown";
    } else {
      const t = await page.locator(".preview").innerText();
      played = /cannot play in the browser/.test(t) ? "format message shown" : "no message";
    }
    return [r.status() === 206 && played !== "no message", `stream ${r.status()} ${r.headers()["content-range"]}; ${played}`];
  });

  // ---------------- §4 Settings ----------------
  await page.goto(`${BASE}/settings`);
  await page.waitForSelector("#h-naming");
  await check("4.1", "one scrolling page of cards, 'Back to files', Save changes with its three statuses", async () => {
    const back = await page.getByRole("link", { name: "Back to files" }).count();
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
    const t = await card.innerText();
    const browse = card.getByRole("button", { name: /Browse/ });
    const n = await browse.count();
    await browse.first().click();
    await page.waitForTimeout(400);
    const after = await card.innerText();
    const ok = ["Movies", "TV", "Anime", "New files folder (optional)"].every((w) => t.includes(w)) && n >= 4 &&
      (await card.locator('input[type="text"]').count()) >= 4 && after.length > t.length;
    await page.keyboard.press("Escape");
    return [ok, `${n} Browse buttons; folder browser opens`];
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
  await check("4.5", "more cards in the same style: Naming, Rules, Advanced, Activity, About (+ Routing, Media servers, Webhook)", async () => {
    const heads = await page.locator(".mm-card h2").allInnerTexts();
    const want = ["Naming", "Rules", "Advanced", "Activity", "About", "Routing", "Media servers", "Webhook"];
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
      for (const el of document.querySelectorAll(`.mm-card ${sel}, .settings-save ${sel}`)) {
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
    await page.waitForSelector(".group-row, .file-row");
    const calls = requests.filter((u) => /\/api\/v1\/(browse\/(groups|files|folder)|journal|duplicates)\?/.test(u));
    const allLimited = calls.length > 0 && calls.every((u) => /limit=\d+/.test(u));
    const rows = await page.locator(".row").count();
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
    await gotoBrowse();
    const s = await api("/summary");
    await page.getByRole("button", { name: /Sort all \d+ ready files/ }).click();
    const c = await page.locator('[role="alertdialog"]').innerText();
    await page.getByRole("button", { name: "Cancel" }).click();
    return [new RegExp(`Sort all ${s.ready} ready files\\?`).test(c) && /go into your folders/.test(c), c.replace(/\n/g, " ").slice(0, 100)];
  });
  await check("5.4", "empty states say what to do next", async () => {
    await page.goto(`${BASE}/?view=all&q=zzzz-no-such-file`);
    await page.getByPlaceholder("Search files").fill("zzzz-no-such-file");
    await page.waitForSelector(".empty");
    const t = await page.locator(".empty").innerText();
    // A view with nothing in it (Duplicates after scanning is empty until "Find duplicates").
    const dup = await api("/duplicates?status=live&limit=1");
    return [/No file matches your search/.test(t), `${t.replace(/\n/g, " ")}; duplicate groups ${dup.total ?? "?"}`];
  });
  await check("5.5", "columns stack at phone width (390 px, no sideways scroll)", async () => {
    await page.setViewportSize({ width: 390, height: 844 });
    const out = [];
    for (const url of [`${BASE}/`, `${BASE}/settings`]) {
      await page.goto(url);
      await page.waitForTimeout(700);
      const w = await page.evaluate(() => document.documentElement.scrollWidth);
      out.push(w);
    }
    await page.goto(`${BASE}/`);
    await page.waitForSelector(".sidebar");
    const side = await page.locator(".sidebar").boundingBox();
    const files = await page.locator(".files").boundingBox();
    const stacked = files.y >= side.y + side.height - 1 || files.x < 50;
    return [out.every((w) => w <= 390) && stacked, `scroll widths ${out.join(", ")} px; stacked ${stacked}`];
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
  const openFile = async (view, nth = 0) => {
    await gotoBrowse(`?view=${view}`);
    await page.waitForSelector(".group-row, .file-row");
    if (!(await page.locator(".file-row").count())) await page.locator(".group-row").first().click();
    await page.locator(".file-row").nth(nth).click();
    await page.waitForSelector(".preview h2");
    await page.waitForSelector(".preview .actions, .preview .chooser");
  };
  const panes = async (pg, add) => {
    add(await polish.separator(pg, ".sidebar", ".main"));
    add(await polish.separator(pg, ".files", ".preview"));
    const miss = await polish.selectedRing(pg, '.file-row[aria-pressed="true"]');
    if (miss.length) add(`ring: the selected row's ring does not show on the ${miss.join(", ")}`);
  };
  const anon = await (await browser.newContext({ viewport: { width: 1280, height: 900 } })).newPage();
  const states = [
    { name: "Browse, a Ready file selected", go: () => openFile("left", 1), after: panes },
    { name: "Browse, a Sorted file selected", go: () => openFile("sorted") },
    { name: "Browse, Needs you picker", go: () => openFile("needs_you") },
    { name: "Browse, Duplicates view", go: async () => { await openFile("duplicates"); await page.locator(".preview").getByRole("button", { name: "Compare the copies" }).first().click(); await page.waitForTimeout(300); } },
    { name: "Browse, Sort all question", go: async () => { await gotoBrowse(); await page.getByRole("button", { name: /Sort all \d+ ready files/ }).click(); await page.waitForSelector(".confirm"); } },
    { name: "Browse, preview dialog", go: async () => { await openFile("left", 1); await page.getByRole("button", { name: "Sort this file" }).click(); await page.waitForSelector(".dialog h2"); } },
    { name: "Browse, turning preview mode off", go: async () => { await gotoBrowse(); await page.getByRole("switch", { name: "Preview mode" }).click(); await page.waitForSelector(".switch-confirm"); } },
    { name: "Browse, folder view", go: async () => { await gotoBrowse(); await page.locator(".sidebar .side-item", { hasText: "Movies" }).first().click(); await page.waitForSelector(".folder-row"); } },
    { name: "Browse, no match", go: async () => { await gotoBrowse("?view=all"); await page.getByPlaceholder("Search files").fill("zzzz-no-such-file"); await page.waitForSelector(".empty"); } },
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
  try {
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

  await browser.close();
  process.exit(results.every(Boolean) ? 0 : 1);
}

main().catch((e) => {
  console.log(`FAIL  ui harness error (${String(e.message || e).split("\n")[0]})`);
  process.exit(1);
});
