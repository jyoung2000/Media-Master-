#!/usr/bin/env node
/* Phase 9 UI checklist (docs/plans/phase9-plan.md §7.9, UI_SPEC v3 §10), driven in Chromium
 * against a live mediaMaster server. Phase 10 part 6b: the Compress screen is gone (UI_SPEC v4
 * §1, §2.2 to §2.8, §4): its work is in Files (the "Videos to make smaller" and "Pictures to
 * optimize" views, the file menu's Compress group), the activity bar, Settings › Compress and
 * the Quarantine view. Items whose proof the new screens do not give stay FAILING and are
 * recorded as losses (session-notes.md, Part 6b); nothing is removed.
 *
 *   node tools/ui_compress.cjs BASE_URL USERNAME PASSWORD [DATA_DIR]
 *
 * The server must hold what tools/ui_compress_prep.py sets up: a generated fixture library
 * (three videos that can be compressed, one that is already HEVC, a PNG and a JPEG), preview
 * mode on, nothing scanned yet, two spare videos in DATA_DIR/spare. DATA_DIR is the folder the
 * fixtures are in; without it the Restore item does not look at the disk and items 9.22 to
 * 9.26 (which move the spare videos in and remove a generated file) fail.
 * Items 9.29 and 9.30 read the measured picture check (plan §5.7: SSIM of the Test's samples
 * and of each finished job) off the screen and compare it with the server's numbers.
 * Prints one "PASS  ui …" / "FAIL  ui …" line per item. Exit 0 when all pass, 1 when any fails,
 * 3 when Playwright or Chromium is missing (the caller prints SKIP).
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
const fs = require("fs");
const path = require("path");

const [BASE, USER, PASS, DATA] = process.argv.slice(2);
const results = [];
const T0 = Date.now();
let lastAt = T0;
const report = (id, title, ok, detail) => {
  results.push(ok);
  // MM_TIMES=1: the seconds each item took (a timing aid for the orchestrator's part split)
  const took = process.env.MM_TIMES ? ` [${Math.round((Date.now() - lastAt) / 1000)} s]` : "";
  lastAt = Date.now();
  console.log(`${ok ? "PASS" : "FAIL"}  ui ${id} ${title}${detail ? ` (${detail})` : ""}${took}`);
};

const AVI = "Old Film (1999).avi";
const MKV = "Twö Subs (2023).mkv";
const HEVC = "Already Small (2019).mkv";
const MP4 = "Mövie [1080p] (2020).mp4";
const W1 = "Wait One (2001).mkv";
const W2 = "Wait Two (2002).mkv";
const PARTLY = "The restore stopped partway: the original could not be put back where it was. It is whole in quarantine; restore it again from History.";
const VIDEO_LABEL = "Compress video (audio and subtitles untouched)";
const IMAGE_LABEL = "Optimize images (lossless)";
const flat = (t) => t.replace(/\s+/g, " ").trim();
// MM_UI_PART=a runs items 9.1 to 9.11, 9.21, 9.29, 9.30; b runs 9.12 to 9.20; c runs 9.22 to 9.28 (with
// the polish sweep, which only c runs); unset runs all. check_phase9.sh runs the three halves on three
// fresh servers, each under 180 s (part a alone was over 170 s with 23 items).
const UI_PART = process.env.MM_UI_PART || "all";
const partOf = (id) => {
  if (id === "9.21" || id === "9.29" || id === "9.30") return "a";  // 9.21 needs the rows of part a
  const n = Number(String(id).split(".")[1]);
  return n >= 22 ? "c" : n >= 12 ? "b" : "a";
};
const inPart = (id) => UI_PART === "all" || partOf(id) === UI_PART;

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
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e.message).split("\n")[0]));
  const api = async (p, init) => (await page.request.fetch(`${BASE}/api/v1${p}`, init)).json();
  const check = async (id, title, fn) => {
    if (!inPart(id)) return;
    try {
      const r = await fn();
      const [ok, detail] = Array.isArray(r) ? r : [!!r, ""];
      report(id, title, ok, detail);
    } catch (e) {
      report(id, title, false, String(e.message || e).split("\n").slice(0, 3).join(" ").replace(/\s+/g, " ").slice(0, 260));
      // a failed item may leave its question or preview open: close it, so the next item starts on the page
      for (let i = 0; i < 3 && (await page.locator("[role=dialog], [role=alertdialog]").count().catch(() => 0)); i++) {
        await page.keyboard.press("Escape").catch(() => {});
        await sleep(300);
      }
    }
  };
  const SHOTS = process.env.MM_SHOTS;  // debug: a folder to save screenshots in
  const shot = async (name, p = page) => { if (SHOTS) await p.screenshot({ path: `${SHOTS}/${name}.png` }); };
  const confirm = () => page.getByRole("alertdialog");
  const preview = () => page.getByRole("dialog");
  const row = (name) => page.locator(".frow", { hasText: name });
  const openView = async (query) => {
    await page.goto(`${BASE}/${query ? `?${query}` : ""}`);
    await page.waitForSelector(".list-table");
  };
  // Right-click a row (a row outside the selection is selected alone first), then pick the path.
  const menuTo = async (r, labels) => {
    await r.click({ button: "right" });
    for (const l of labels) await page.getByRole("menuitem", { name: l, exact: true }).click();
  };
  const actText = async () => flat(await page.locator(".activity").innerText());
  const actIdle = (ms = 90000) => page.waitForFunction(
    () => /Nothing is running/.test(document.querySelector(".activity")?.textContent || ""), null, { timeout: ms });
  const bodyText = () => page.evaluate(() => document.body.innerText);
  const plural = (n) => `${n} ${n === 1 ? "sample" : "samples"}`;
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const until = async (fn, ms = 60000) => {
    const end = Date.now() + ms;
    for (;;) {
      const v = await fn();
      if (v) return v;
      if (Date.now() > end) throw new Error("waited too long");
      await sleep(200);
    }
  };
  const candId = async (name) => {
    const all = await api("/compress/candidates?kind=video&state=all&limit=500");
    const c = all.items.find((x) => x.name === name || (x.job && x.job.name === name));
    if (!c) throw new Error(`no candidate ${name}`);
    return c.id;
  };
  const settingsCompress = async () => {
    await page.goto(`${BASE}/settings#compress`);
    const card = page.locator(".mm-card", { has: page.locator("#h-compress") });
    await card.waitFor();
    return card;
  };
  // Scores are shown rounded down to two places (a failing score never reads as its threshold).
  const two = (x) => (Math.floor(x * 100 + 1e-6) / 100).toFixed(2);
  const whole = (el) => el.evaluate((x) => x.scrollHeight <= x.clientHeight + 1 && x.scrollWidth <= x.clientWidth + 1);

  await page.goto(`${BASE}/login`);
  await page.getByLabel("Username").fill(USER);
  await page.getByLabel("Password").fill(PASS);
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.waitForSelector(".app-header");
  // Part b starts on a fresh server: the files reach Files by the same folder scan and video scan that
  // part a's item 9.4 makes, so the rows of items 9.12 to 9.21 exist (part a has them from its own run).
  if (UI_PART === "b") {
    await api("/items/scan?wait=true", { method: "POST", data: { selection: { folder: path.join(DATA, "lib", "Movies") } } });
    await api("/compress/scan?wait=true", { method: "POST", data: { kind: "video" } });
    // Items 9.8 to 9.13 and 9.19 read the runs that 9.8 and 9.11 make in part a: part b makes them here,
    // through the API, each run with preview mode off until its jobs are done, then preview mode is back on.
    const approvedRun = async (kind, ids) => {
      await api("/settings", { method: "PATCH", data: { dry_run: false } });
      try {
        const q = await api("/compress/jobs", { method: "POST", data: { kind, candidate_ids: ids } });
        await until(async () => {
          const j = (await api("/compress/jobs?limit=100")).items;
          return q.job_ids.every((id) => j.some((x) => x.id === id && (x.status === "done" || x.status === "failed"))) ? true : null;
        }, 120000);
      } finally {
        await api("/settings", { method: "PATCH", data: { dry_run: true } });
      }
    };
    await api("/compress/scan?wait=true", { method: "POST", data: { kind: "image" } });
    const pics = await api("/compress/candidates?kind=image&state=all&limit=500");
    const pic = pics.items.find((x) => x.name === "poster.png");
    if (pic) await approvedRun("image", [pic.id]);
    // The video run (both videos) is made by 9.12 itself, after 9.17 has read the files as they are.
    globalThis.approvedRun = approvedRun;
  }


  await check("9.1", "navigation: the header has exactly Files · History · Settings on each tab; the Files sidebar has 'Videos to make smaller', marked current on its view; /compress opens that view", async () => {
    const seen = [];
    for (const p of ["/", "/history", "/settings"]) {
      await page.goto(`${BASE}${p}`);
      await page.waitForSelector(".header-links");
      const order = (await page.locator(".header-links a").allInnerTexts()).map((x) => x.trim()).join(" · ");
      seen.push(`${p}: ${order}`);
      if (order !== "Files · History · Settings") return [false, seen.join("; ")];
    }
    await page.goto(`${BASE}/`);
    const link = page.locator(".side").getByRole("link", { name: /Videos to make smaller/ });
    await link.click();
    await page.waitForURL(/view=compress/);
    await page.locator(".side a[aria-current]", { hasText: "Videos to make smaller" }).waitFor().catch(() => {});
    const cur = await link.getAttribute("aria-current");
    await page.goto(`${BASE}/compress`);
    await page.waitForURL(/view=compress&kind=video/);
    const cur2 = await page.locator(".side").getByRole("link", { name: /Videos to make smaller/ }).getAttribute("aria-current");
    return [cur !== null && cur2 !== null, `${seen.join("; ")}; current ${cur} / ${cur2}`];
  });

  await check("9.2", "encoder strip says what this machine encodes with ('CPU mode: slow' without graphics hardware) and has Re-detect", async () => {
    const caps = await api("/compress/capabilities");
    const card = await settingsCompress();
    const encRow = card.locator(".mm-toggle-row", { hasText: "Video encoder on this machine" });
    await page.waitForFunction(() => !/Checking what this machine/.test(document.querySelector("#compress")?.textContent || ""), null, { timeout: 40000 });
    const t = flat(await encRow.innerText());
    const btn = await encRow.getByRole("button", { name: "Re-detect" }).count();
    const ok = caps.hevc.cpu_mode ? /CPU mode: slow/.test(t) && /encoded on the processor/.test(t) : t.includes(caps.words);
    return [ok && btn === 1, t.slice(0, 120)];
  });

  await check("9.3", "never scanned: the empty state says what Scan does, that it changes nothing, and offers Scan (UI_SPEC v4 §2.9)", async () => {
    await openView("view=compress&kind=video");
    const e = page.locator(".list-table .empty");
    const t = flat(await e.innerText());
    const btn = await e.getByRole("button", { name: "Scan" }).count();
    await shot("never-1280");
    return [/Nothing scanned yet\./.test(t) && /Scan looks through your Movies, TV and Anime folders\. It changes nothing\./.test(t) && btn === 1, t.slice(0, 120)];
  });

  await check("9.4", "Scan fills the table with the ready videos; Skipped shows each reason in words", async () => {
    // Scan is the sidebar's (one folder at a time, until every folder is checked); then the
    // menu's Check what can be made smaller on every file of the library fills the compress views.
    for (let i = 0; i < 8; i++) {
      await openView("view=all");
      const scan = page.locator(".side").getByRole("button", { name: "Scan", exact: true });
      if (!(await scan.count())) break;
      await scan.first().click();
      await sleep(400);
      await actIdle().catch(() => {});
    }
    await openView("view=all");
    // the rows come from the list's first page: Ctrl + A needs them in place
    await page.locator(".frow").first().waitFor({ timeout: 30000 });
    await page.locator(".list-rows").focus();
    await page.keyboard.press("Control+a");
    await page.locator(".list-selected").getByRole("button", { name: "Actions" }).click();
    await page.getByRole("menuitem", { name: "Compress", exact: true }).click();
    await page.getByRole("menuitem", { name: "Check what can be made smaller", exact: true }).click();
    await sleep(400);
    await actIdle().catch(() => {});
    await openView("view=compress&kind=video");
    await row(MKV).waitFor({ timeout: 30000 });
    const ready = await page.locator(".frow", { hasText: "Can be smaller" }).count();
    const count = flat(await page.locator(".list-count").innerText());
    const becomes = flat(await row(AVI).innerText());
    await shot("scanned-1280");
    const skipped = flat(await row(HEVC).innerText());
    const ok = ready === 3 && /^4 files/.test(count) && /becomes Old Film \(1999\)\.mkv/.test(becomes) && /Already HEVC/.test(skipped) && /Skipped/.test(skipped);
    return [ok, `${ready} ready, "${count}"; ${skipped.slice(0, 80)}`];
  });

  await check("9.17", "a file that changes container: 'becomes .mkv' is whole and the trimmed folder keeps its closing characters, at 1280 px, 800 px and 390 px", async () => {
    await openView("view=compress&kind=video");
    const seen = [];
    let ok = true;
    for (const width of [1280, 800, 390]) {
      await page.setViewportSize({ width, height: 900 });
      await row(AVI).waitFor();
      await page.waitForTimeout(250);
      const m = await row(AVI).evaluate((el) => {
        const sub = el.querySelector(".sub").getBoundingClientRect();
        const b = el.querySelector(".cmp-becomes");
        if (!b) return { becomes: "", whole: false, end: false, room: -1, tail: "", cut: false, missing: true };
        const br = b.getBoundingClientRect();
        const tail = el.querySelector(".cmp-path-tail");
        const inner = tail && tail.querySelector("bdi").getBoundingClientRect();
        const box = tail && tail.getBoundingClientRect();
        return {
          becomes: b.textContent.replace(/\s+/g, " ").trim(),
          whole: br.left >= sub.left - 0.5 && br.right <= sub.right + 0.5 && b.scrollWidth <= b.clientWidth + 1,
          // the last character of the folder is inside what is shown
          end: !tail || (inner.right <= box.right + 0.5 && box.right <= sub.right + 0.5),
          room: tail ? Math.round(box.width) : -1,
          tail: tail ? tail.textContent : "",
          cut: tail ? inner.width > box.width + 0.02 : false,
        };
      });
      seen.push(`${width}: "${m.becomes}" whole ${m.whole}, row "${flat(await row(AVI).innerText()).slice(0, 90)}"`+ "" + `, ${m.missing ? "no 'becomes' line in the Files row" : m.room < 0 ? "no folder on the phone row" : m.room === 0 ? "no room for the folder" : `folder end shown ${m.end}${m.cut ? " (cut at its start)" : " (whole)"}`}`);
      if (!(m.becomes === "becomes .mkv ·" && m.whole && m.end && (width === 390 || m.tail === "/Old Film (1999)") && (width !== 1280 || !m.cut))) ok = false;
      await shot(`becomes-${width}`);
    }
    await page.setViewportSize({ width: 1280, height: 900 });
    await row(AVI).waitFor();
    return [ok, seen.join("; ")];
  });

  await check("9.5", "the two fixed labels are in the Compress menu, and the word 'lossless' is nowhere on the videos view but in the Optimize item", async () => {
    await openView("view=compress&kind=video");
    await row(MKV).waitFor();
    const videoText = await bodyText();
    await menuTo(row(MKV), ["Compress"]);
    const labels = (await page.getByRole("menuitem").allInnerTexts()).map(flat);
    await page.keyboard.press("Escape");
    const hasVideo = labels.includes(VIDEO_LABEL);
    const hasImage = labels.includes(IMAGE_LABEL);
    return [hasVideo && hasImage && !/lossless/i.test(videoText), `${VIDEO_LABEL}: ${hasVideo}; ${IMAGE_LABEL}: ${hasImage}`];
  });

  await check("9.6", "keyboard: in the Views, arrows move between the two compress views (Home and End too); in the table arrows move the row focus, Space selects, Shift + arrow extends, Ctrl + A selects the loaded rows", async () => {
    await openView("view=compress&kind=video");
    await page.locator(".side").getByRole("link", { name: /Videos to make smaller/ }).focus();
    await page.keyboard.press("ArrowDown");
    const movedTo = await page.evaluate(() => document.activeElement?.textContent?.trim() || "");
    const tabOk = /Pictures to optimize/.test(movedTo);
    await openView("view=compress&kind=video");
    await row(MKV).waitFor();
    await page.locator(".list-rows").focus();
    const cursor = () => page.evaluate(() => document.querySelector(".frow.is-cursor")?.getAttribute("data-index"));
    await page.keyboard.press("Space");
    const one = await page.locator(".frow[aria-selected=true]").count();
    await page.keyboard.press("ArrowDown");
    await page.waitForFunction(() => document.querySelector(".frow.is-cursor")?.getAttribute("data-index") === "1");
    const moved = await cursor();
    const afterMove = await page.locator(".frow[aria-selected=true]").count();
    await page.keyboard.press("Shift+ArrowDown");
    await page.waitForFunction(() => document.querySelector(".frow.is-cursor")?.getAttribute("data-index") === "2");
    const extended = await page.locator(".frow[aria-selected=true]").count();
    await page.keyboard.press("Control+a");
    const all = await page.locator(".frow[aria-selected=true]").count();
    const total = await page.locator(".frow").count();
    const summary = flat(await page.locator(".list-selected").innerText());
    await page.keyboard.press("Escape");
    const none = await page.locator(".frow[aria-selected=true]").count();
    const ok = tabOk && one === 1 && moved === "1" && afterMove === 1 && extended === 2 && all === total && none === 0 && new RegExp(`^${total} selected`).test(summary);
    return [ok, `views: "${movedTo}"; selected ${one}, ${afterMove}, ${extended}, ${all} of ${total}, ${none}; "${summary}"`];
  });

  await check("9.7", "select a video and press Test compression: the row shows the measured saving ('about N %') and speed (fps); nothing is queued", async () => {
    await openView("view=compress&kind=video");
    await menuTo(row(MKV), ["Compress", "Test compression"]);
    await sleep(500);
    await actIdle();
    // The row is read once the list has taken the test's saved numbers (the activity bar can read idle a moment first).
    await page.waitForFunction((name) => [...document.querySelectorAll(".frow")].some((r) => r.textContent.includes(name)
      && /about \d+ %/.test(r.textContent)), MKV, { timeout: 8000 }).catch(() => {});
    const t = flat(await row(MKV).innerText());
    const st = await api("/compress/status");
    await shot("tested-1280");
    return [st.queues.video.queued === 0 && !st.queues.video.current && /about \d+ %/.test(t) && /\d+ fps/.test(t), t.slice(0, 110)];
  });

  await check("9.29", "quality, before compressing: the tested file's pane says what the samples measured in the server's numbers ('Test on N samples · picture checked: SSIM …, worst frame …', whole, not cut); the Compress question says every file is compared with its original before it replaces it; no Quality choice is described as accepting a visible change", async () => {
    const all = await api("/compress/candidates?kind=video&state=all&limit=500");
    const c = all.items.find((x) => x.name === MKV);
    const q = c.test.quality;
    await openView("view=compress&kind=video");
    await row(MKV).click();
    const measured = page.locator("aside.pane .compress-facts");
    const t = (await measured.count()) ? flat(await measured.innerText()) : "(no line)";
    // read while the pane is open (the next steps leave this screen)
    const shownNow = (await measured.count()) > 0;
    const wholeNow = shownNow ? await whole(measured) : false;
    const asideNow = flat(await page.locator("aside").first().innerText().catch(() => "(no aside)")).slice(0, 120);
    const want = `Test on ${plural(c.test.samples)} · picture checked: SSIM ${two(q.ssim)}, worst frame ${two(q.ssim_min)}`;
    await menuTo(row(MKV), ["Compress", VIDEO_LABEL]);
    await confirm().waitFor();
    const askText = flat(await confirm().innerText());
    await confirm().getByRole("button", { name: "Cancel" }).click();
    await settingsCompress();
    const options = (await page.locator("#cmp-preset option").allInnerTexts()).map(flat);
    const okIntro = /Each video is compared with its original, frame by frame, before it replaces it/.test(askText) && !/near-transparent/.test(askText);
    const okPresets = options.join(" | ") === "Transparent: best quality, largest files | Balanced: smaller files, same quality check | Smaller: smallest files; grainy videos are refused more often"
      && !/loss|tell apart|looks the same/i.test(options.join(" "));
    const okLegend = /at least 0\.91 on average and 0\.89 on its worst frame/.test(askText + " " + options.join(" "));
    return [q.passed === true && t.includes(want) && wholeNow && okIntro && okPresets && okLegend,
      `pane (${shownNow ? "facts shown" : `no facts; aside: ${asideNow}`}): ${t.slice(0, 90)}; server: SSIM ${q.ssim} / ${q.ssim_min}, PSNR ${q.psnr} / ${q.psnr_min} dB, ${q.frames} frames; intro ${okIntro}, quality choices ${okPresets}, legend ${okLegend}`];
  });

  await check("9.8", "preview mode on: Compress video asks first (how many, how big, quarantine days, the .mkv change), then the preview dialog lists the files; Apply queues them and the rows end as Done", async () => {
    await openView("view=compress&kind=video");
    await row(AVI).click();
    await row(MKV).click({ modifiers: ["Control"] });
    const switchOn = /\bon\b/.test((await page.locator(".hdr-switch").getAttribute("class")) || "");
    await menuTo(row(AVI), ["Compress", VIDEO_LABEL]);
    await confirm().waitFor();
    const q = flat(await confirm().innerText());
    await shot("confirm-1280");
    const okText = /Compress 2 files \([\d.]+ [KMG]?B\)\?/.test(q) && /re-encoded to HEVC \(quality: Transparent\) and checked/.test(q)
      && /moves to quarantine for 7 days, so you can restore it/.test(q) && /1 of them becomes a \.mkv file/.test(q);
    await confirm().getByRole("button", { name: "Compress", exact: true }).click();
    await preview().waitFor();
    const p = flat(await preview().innerText());
    await shot("preview-1280");
    const okPrev = /Preview: 2 changes/.test(p) && /Compress video \(2\)/.test(p) && p.includes("Old Film (1999).mkv");
    const before = await api("/compress/status");
    await preview().getByRole("button", { name: "Apply these 2 changes" }).click();
    await page.waitForFunction(() => /Compressing|Waiting/.test(document.querySelector(".activity")?.textContent || ""), null, { timeout: 15000 });
    await actIdle();
    // The rows take the finished jobs a moment after the activity bar reads idle: wait for their Done lines.
    await page.waitForFunction(() => [...document.querySelectorAll(".frow")].filter((r) => /Old Film|Twö Subs/.test(r.textContent)
      && /Done/.test(r.textContent) && /saved/.test(r.textContent)).length === 2, null, { timeout: 15000 }).catch(() => {});
    const done = (await page.locator(".frow").allInnerTexts()).map(flat).filter((d) => /Old Film|Twö Subs/.test(d));
    await shot("done-1280");
    const okDone = done.length === 2 && done.every((d) => /Done/.test(d) && /saved/.test(d));
    return [switchOn && okText && okPrev && before.totals.video.done === 0 && okDone,
      `question: "${q.slice(0, 150)}"; confirm ${okText}, preview ${okPrev}, rows: ${done.map((d) => d.slice(0, 60)).join(" | ")}`];
  });

  await check("9.30", "quality, after compressing: each Done file's pane says 'Every frame kept · picture checked: SSIM …, worst frame …' with the scores of its job (GET /compress/jobs, rounded down), and History shows the same line on each file of the run", async () => {
    const jobs = (await api("/compress/jobs?kind=video&status=done&limit=50")).items;
    const said = [];
    let ok = jobs.length === 2;
    for (const j of jobs) {
      const q = j.quality;
      const want = q ? `Every frame kept · picture checked: SSIM ${two(q.ssim)}, worst frame ${two(q.ssim_min)}` : "(no scores on the job)";
      await openView("view=compress&kind=video");
      await row(path.basename(j.out_path)).click();
      const pane = page.locator("aside.pane");
      const t = flat(await pane.innerText());
      const has = q ? t.includes(want) : false;
      ok = ok && !!q && q.passed === true && q.ssim >= q.needed.ssim && q.psnr >= q.needed.psnr && has && await whole(pane);
      said.push(`${path.basename(j.out_path)}: ${has ? "the line" : "no line"} [server ${q ? `${q.ssim} / ${q.ssim_min}, PSNR ${q.psnr} / ${q.psnr_min} dB, ${q.frames} frames` : "none"}]`);
    }
    // History in a second tab, so this screen stays as the next items expect it.
    const h = await ctx.newPage();
    let hist = [];
    try {
      await h.goto(`${BASE}/history?kind=compress`);
      await h.locator(".hs-row", { hasText: /Compressed 2 videos/ }).locator(".hs-row-main").click();
      // The line is the op's own element (.hs-quality, UI_SPEC v4 §8.1); the op's text also holds its name and paths.
      await h.locator(".hs-pane .hs-quality").nth(1).waitFor();
      hist = (await h.locator(".hs-pane .hs-quality").allInnerTexts()).map(flat);
    } finally {
      await h.close();
    }
    const wantHist = jobs.map((j) => j.quality ? `Every frame kept · picture checked: SSIM ${two(j.quality.ssim)}, worst frame ${two(j.quality.ssim_min)}` : "").sort();
    const okHist = hist.length === 2 && hist.slice().sort().join("|") === wantHist.join("|");
    return [ok && okHist, `${said.join("; ")}; History: ${okHist ? "the same 2 lines" : hist.join(" | ") || "no line"}`];
  });

  await check("9.18", "a notice does not outlive what it describes: 'Testing 1 file' went with the test result, and '2 videos are in the queue.' is gone once the activity bar says 'Nothing is running'", async () => {
    await actIdle().catch(() => {});
    const act = await actText();
    const body = flat(await bodyText());
    const leftover = /Testing 1 file|are in the queue\./.test(body);
    await page.getByRole("button", { name: /^Jobs/ }).click();
    const jobs = flat(await page.locator("#jobs-list").innerText().catch(() => ""));
    await shot("idle-1280");
    await page.getByRole("button", { name: /^Jobs/ }).click();
    return [/Nothing is running/.test(act) && !leftover && /Done/.test(jobs), `bar "${act.slice(0, 40)}"; leftover ${leftover}; jobs "${jobs.slice(0, 70)}"`];
  });

  await check("9.9", "Totals show what was saved and what is reclaimable in quarantine, with Purge now; the words say originals are not cleared while preview mode is on", async () => {
    const card = await settingsCompress();
    await page.waitForFunction(() => /originals/.test(document.getElementById("h-compress")?.closest(".mm-card")?.textContent || ""));
    const t = flat(await card.innerText());
    const link = await card.getByRole("link", { name: "See these changes in History" }).count();
    const ok = /[\d.]+ [KMG]?B in 2 files, compressed or optimized\./.test(t)
      && /Purge now would free [\d.]+ [KMG]?B from 2 originals in quarantine\./.test(t)
      && /While preview mode is on, originals are never cleared automatically\./.test(t) && /Purge now/.test(t) && link === 1;
    return [ok, t.slice(t.indexOf("Saved so far"), t.indexOf("Saved so far") + 170)];
  });

  await check("9.10", "Restore on a Done file asks first, previews, and puts the original back (the .avi returns, the .mkv is gone)", async () => {
    await openView("view=compress&kind=video");
    await row("Old Film").click();
    await menuTo(row("Old Film"), ["Compress", "Restore original"]);
    await confirm().waitFor();
    const q = flat(await confirm().innerText());
    const okText = q.includes("Restore the original of the selected files?") && /A compressed file is replaced by its original\. The compressed copy goes to quarantine\./.test(q);
    await confirm().getByRole("button", { name: "Restore", exact: true }).click();
    await preview().waitFor();
    const p = flat(await preview().innerText());
    const okPrev = /Remove the compressed file \(1\)/.test(p) && /Restore \(1\)/.test(p);
    await preview().getByRole("button", { name: /^Apply these \d+ changes?/ }).click({ timeout: 5000 });
    await page.waitForFunction(() => !document.querySelector("[role=dialog]"), null, { timeout: 15000 });
    let disk = "disk not checked";
    let okDisk = true;
    if (DATA) {
      const dir = path.join(DATA, "lib", "Movies", "Old Film (1999)");
      const names = fs.readdirSync(dir);
      okDisk = names.includes("Old Film (1999).avi") && !names.includes("Old Film (1999).mkv");
      disk = names.join(", ");
    }
    await openView("view=compress&kind=video");
    const r = flat(await row("Old Film").innerText());
    return [okText && okPrev && okDisk && /Can be smaller/.test(r), `${disk}; ${r.slice(0, 90)}`];
  });

  await check("9.11", "Pictures to optimize: selecting the PNG and choosing Optimize images (lossless) asks, previews and ends as Done with identical pixels promised in the text", async () => {
    // Setup, not the screen under test: no screen scans pictures (the menu's Check scans videos), so
    // the picture scan runs through the API, as item 9.22 runs its video scan.
    await api("/compress/scan?wait=true", { method: "POST", data: { kind: "image" } });
    await openView("view=compress&kind=image");
    await row("poster.png").waitFor();
    const h = flat(await page.locator("h1.list-title").innerText());
    const noPreset = await page.locator("#cmp-preset").count();
    await row("poster.png").click();
    await menuTo(row("poster.png"), ["Compress", IMAGE_LABEL]);
    // the Optimize item asks first (the question), then the preview comes (the preview mode's list)
    await confirm().waitFor();
    const asked = await confirm().count();
    await confirm().getByRole("button", { name: "Optimize", exact: true }).click();
    await preview().waitFor();
    const p = flat(await preview().innerText());
    await preview().getByRole("button", { name: "Apply these 1 change" }).click();
    await actIdle();
    // the row takes the finished job a moment after the activity bar reads idle
    await page.waitForFunction(() => [...document.querySelectorAll(".frow")].some((x) => /poster\.png/.test(x.textContent)
      && /Done/.test(x.textContent)), null, { timeout: 20000 }).catch(() => {});
    const r = flat(await row("poster.png").innerText());
    await shot("images-1280");
    const okText = asked === 1 && /rewritten smaller with identical pixels and checked/.test(p) && /quarantine for 7 days/.test(p);
    return [h === IMAGE_LABEL && noPreset === 0 && okText && /Optimize image \(1\)/.test(p) && /Done/.test(r) && /saved/.test(r), `${h}; ${r.slice(0, 90)}`];
  });

  await check("9.12", "History: kind filter 'Compress'; a video run says 'N compressed', the image run says '1 optimized' and its file 'Optimized'; each file has 'Restore this file' (which asks first)", async () => {
    if (UI_PART === "b" && !globalThis.videoRunDone) {
      globalThis.videoRunDone = true;
      const vids = await api("/compress/candidates?kind=video&state=all&limit=500");
      const vid = [AVI, MKV].map((n) => vids.items.find((x) => x.name === n)).filter(Boolean).map((x) => x.id);
      if (vid.length === 2) await globalThis.approvedRun("video", vid);
    }
    await page.goto(`${BASE}/history?kind=compress`);
    await page.locator(".hs-row").first().waitFor();
    const kind = await page.getByLabel("Kind of change").inputValue();
    const rows = (await page.locator(".hs-row").allInnerTexts()).map((x) => x.replace(/\s+/g, " "));
    await page.locator(".hs-row", { hasText: /image/ }).locator(".hs-row-main").click({ timeout: 5000 });
    const pane = page.locator(".hs-pane");
    const picture = pane.locator(".hs-op", { hasText: "poster.png" }).first();
    await picture.waitFor();
    const op = (await picture.innerText()).replace(/\s+/g, " ");
    const nOps = await pane.locator(".hs-op").count();
    await picture.getByRole("button", { name: "Restore this file" }).click();
    const q = (await page.getByRole("alertdialog").innerText()).replace(/\s+/g, " ");
    await page.getByRole("alertdialog").getByRole("button", { name: "Cancel" }).click();
    await shot("history-1280");
    const imageRow = rows.find((r) => /Optimized 1 image/.test(r)) || "";
    const videoRow = rows.find((r) => /Compressed 2 videos/.test(r)) || "";
    const ok = kind === "compress" && rows.length >= 2 && rows.every((r) => /\d+ (compressed|optimized)/.test(r) || /Reverted|restored/i.test(r))
      && /1 optimized/.test(imageRow) && !/compressed/.test(imageRow) && /2 compressed/.test(videoRow)
      && nOps === 1 && /Optimized/.test(op) && !/Compressed/.test(op) && !/mm-compress\.part/.test(op)
      && q.includes("Restore the original of poster.png?") && /The optimized file is removed/.test(q);
    const parts = [kind === "compress", rows.length >= 2, /1 optimized/.test(imageRow), !/compressed/.test(imageRow), /2 compressed/.test(videoRow), nOps === 1, /Optimized/.test(op), !/Compressed/.test(op), q.includes("Restore the original of poster.png?"), /The optimized file is removed/.test(q)];
    return [ok, `${rows.length} rows [${rows.map((r) => r.slice(0, 60)).join(" | ")}]; parts ${parts.map((x) => (x ? 1 : 0)).join("")}; image row "${imageRow.slice(0, 140)}"; ops ${nOps}; file: ${op.slice(0, 60)}; question "${q.slice(0, 90)}"`];
  });

  await check("9.19", "History banner: after its own count (removed duplicates), one sentence says the originals of compressed files are counted on the Compress screen (a link), with their number", async () => {
    const qs = await api("/quarantine/summary");
    const banner = page.locator(".hs-banner");
    await banner.waitFor();
    const t = flat(await banner.innerText());
    const link = await banner.getByRole("link", { name: "Compress screen" }).count();
    const n = qs.compress.files;
    const ok = /In quarantine: 0 files, 0 B/.test(t)
      && t.includes("Originals of compressed videos and optimized images are not in this count: they are counted on the Compress screen")
      && n === 2 && new RegExp(`\\(${n} originals, [\\d.]+ [KMG]?B now\\)\\.`).test(t) && link === 1;
    await shot("history-banner-1280");
    return [ok, t.slice(0, 160)];
  });

  await check("9.13", "Purge now (Settings › Compress) names the count and the size; Escape closes it and focus returns to the button; the purge then runs as a preview and Apply; History then says 'Originals cleared'", async () => {
    const card = await settingsCompress();
    const btn = card.getByRole("button", { name: "Purge now" });
    await btn.click();
    await confirm().waitFor();
    const q = flat(await confirm().innerText());
    await shot("purge-1280");
    await page.keyboard.press("Escape");
    await confirm().waitFor({ state: "detached" });
    const back = await page.evaluate(() => document.activeElement?.textContent?.trim());
    const okText = /Originals of compressed files are deleted from quarantine: 1 file, [\d.]+ [KMG]?B\./.test(q) && /They cannot be restored after that\./.test(q);
    await btn.click();
    await confirm().getByRole("button", { name: "Purge now", exact: true }).click();
    await preview().waitFor({ timeout: 5000 });
    const p = flat(await preview().innerText());
    await preview().getByRole("button", { name: "Apply these 1 change" }).click({ timeout: 5000 });
    await page.waitForFunction(() => !document.querySelector("[role=dialog]"), null, { timeout: 15000 });
    const st = await until(async () => {
      const s = await api("/compress/status");
      return s.totals.video.reclaimed_files === 1 ? s : null;
    }, 60000);
    await page.goto(`${BASE}/history?kind=compress`);
    await page.locator(".hs-row").first().waitFor();
    const chips = await page.locator(".hs-row .hs-chip").allInnerTexts();
    return [okText && back === "Purge now" && /Delete permanently \(1\)/.test(p) && st.totals.video.reclaimed_files === 1 && chips.includes("Originals cleared"),
      `${q.slice(0, 60)}; focus ${back}; chips ${chips.join(", ")}`];
  });

  await check("9.14", "Settings › Compress joins Save changes (the saved value reaches the server); 'Delete right after checking' warns first", async () => {
    const card = await settingsCompress();
    const box = card.getByLabel("Keep a result only if it is at least this much smaller (%)");
    await box.fill("12");
    await page.getByText("You have unsaved changes").waitFor();
    await card.getByLabel("Delete right after checking").click();
    const warn = (await card.getByRole("alertdialog").innerText()).replace(/\s+/g, " ");
    await card.getByRole("button", { name: "Keep them in quarantine" }).click();
    await shot("settings-1280");
    await page.getByRole("button", { name: "Save changes" }).click();
    await page.getByText("All changes saved").waitFor();
    const s = await api("/settings");
    const fixed = (await card.innerText()).includes("HDR and Dolby Vision videos are always left alone in this version.");
    const ok = s.compress_min_saving === 12 && s.compress_keep_originals_days === 7 && fixed
      && /Originals will be deleted as soon as each new file is checked\. You will not be able to restore them\./.test(warn);
    await api("/settings", { method: "PATCH", data: { compress_min_saving: 10 } });
    return [ok, `min saving ${s.compress_min_saving}, keep ${s.compress_keep_originals_days} days`];
  });

  await check("9.15", "phone width 390 px: no sideways scroll on either view, the selection bar sticks to the bottom, and every control is at least 44 px high", async () => {
    const phone = await ctx.newPage();
    await phone.setViewportSize({ width: 390, height: 844 });
    const found = [];
    for (const query of ["view=compress&kind=video", "view=compress&kind=image"]) {
      await phone.goto(`${BASE}/?${query}`);
      await phone.locator(".frow").first().waitFor();
      await phone.waitForTimeout(300);
      // a long press starts selection mode on touch: the bar sticks to the bottom
      await phone.locator(".frow").first().evaluate(async (el) => {
        const o = { bubbles: true, pointerType: "touch", isPrimary: true, pointerId: 7, clientX: 10, clientY: 10 };
        el.dispatchEvent(new PointerEvent("pointerdown", o));
        await new Promise((r) => setTimeout(r, 900));
        el.dispatchEvent(new PointerEvent("pointerup", o));
      });
      await phone.waitForTimeout(200);
      const m = await phone.evaluate(() => {
        const wide = document.documentElement.scrollWidth - document.documentElement.clientWidth;
        const small = [];
        for (const el of document.querySelectorAll(".files-list button, .files-list a, .files-list input, .side a, .side button, .activity button, .header-links a")) {
          const r = el.getBoundingClientRect();
          if (r.width === 0 || r.height === 0) continue;
          if (r.height < 43.5) small.push(`${el.textContent.trim().slice(0, 24) || el.tagName} ${Math.round(r.height)}`);
        }
        const bar = document.querySelector(".touch-bar");
        const br = bar?.getBoundingClientRect();
        const rowH = document.querySelector(".frow")?.getBoundingClientRect().height;
        return { wide, small, fixed: bar ? getComputedStyle(bar).position : "", bottom: br ? Math.round(window.innerHeight - br.bottom) : -1, rowH: rowH == null ? null : Math.round(rowH) };
      });
      found.push(m);
      await shot(`phone-390-${query.includes("image") ? "images" : "videos"}`, phone);
    }
    await phone.close();
    const ok = found.every((m) => m.wide <= 0 && m.small.length === 0 && m.fixed === "fixed" && m.bottom === 0 && m.rowH === 56);
    return [ok, found.map((m) => `scroll ${m.wide}, bar ${m.fixed} at ${m.bottom}, rows ${m.rowH} px, small: ${m.small.join("; ") || "none"}`).join(" | ")];
  });

  await check("9.16", "1280 px: every control of the Files screen (views, header, activity bar, list) is at least 44 px high, rows are 56 px, the progress bar has its role, and no script error happened", async () => {
    await openView("view=compress&kind=video");
    await row(MKV).waitFor();
    const m = await page.evaluate(() => {
      const small = [];
      for (const el of document.querySelectorAll(".files-list button, .files-list input, .side a, .activity button, .header-links a")) {
        const r = el.getBoundingClientRect();
        if (r.height > 0 && r.height < 43.5) small.push(`${el.textContent.trim().slice(0, 24) || el.tagName} ${Math.round(r.height)}`);
      }
      return { small, rowH: Math.round(document.querySelector(".frow")?.getBoundingClientRect().height ?? -1), role: !!document.querySelector(".activity [role=progressbar], .activity-quiet"), wide: document.documentElement.scrollWidth - document.documentElement.clientWidth };
    });
    return [m.small.length === 0 && m.rowH === 56 && m.wide <= 0 && errors.length === 0,
      `rows ${m.rowH} px; small: ${m.small.join("; ") || "none"}; errors: ${errors.join("; ") || "none"}`];
  });

  await check("9.20", "the search box shows its whole placeholder at 1280 px, 1100 px and 390 px", async () => {
    await openView("view=compress&kind=video");
    const seen = [];
    let ok = true;
    for (const width of [1280, 1100, 390]) {
      await page.setViewportSize({ width, height: 900 });
      await page.waitForTimeout(250);
      const m = await page.locator("#files-search").evaluate((el) => {
        const cs = getComputedStyle(el);
        const c = document.createElement("canvas").getContext("2d");
        c.font = `${cs.fontStyle} ${cs.fontWeight} ${cs.fontSize} ${cs.fontFamily}`;
        return { text: el.placeholder, need: Math.ceil(c.measureText(el.placeholder).width), have: el.clientWidth };
      });
      seen.push(`${width}: "${m.text}" needs ${m.need} px, has ${m.have} px`);
      if (m.need > m.have || m.text !== "Search name or path") ok = false;
      await shot(`toolbar-${width}`);
    }
    await page.setViewportSize({ width: 1280, height: 900 });
    const label = await page.locator("label[for=files-search]").innerText();
    return [ok && label === "Search name or path", seen.join("; ")];
  });

  await check("9.21", "a file another window queued meanwhile (the list kept from refreshing): Compress shows the server's words 'Already in the queue.' and the file is not queued twice", async () => {
    await openView("view=compress&kind=video");
    await row(MP4).click();
    const id = await candId(MP4);
    const heldRoutes = [];
    await page.route("**/api/v1/browse/files*", (route) => { heldRoutes.push(route); });
    let text = "";
    try {
      await api("/compress/pause", { method: "POST", data: { kind: "video" } });
      const body = { kind: "video", candidate_ids: [id] };
      const prev = await api("/compress/jobs", { method: "POST", data: body });
      const queued = await api(`/compress/jobs?preview=false&preview_token=${encodeURIComponent(prev.preview_token)}`, { method: "POST", data: body });
      if (queued.queued !== 1) return [false, `the other request queued ${JSON.stringify(queued).slice(0, 120)}`];
      await menuTo(row(MP4), ["Compress", VIDEO_LABEL]);
      await confirm().waitFor();
      await confirm().getByRole("button", { name: "Compress", exact: true }).click();
      await page.waitForFunction((n) => /Already in the queue/.test(document.body.innerText) || (document.querySelector("[role=dialog]")?.textContent || "").includes(n), MP4, { timeout: 20000 });
      text = flat(await bodyText());
      await shot("already-1280");
    } finally {
      await page.unroute("**/api/v1/browse/files*");
      for (const r of heldRoutes) await r.continue().catch(() => {});
      await page.keyboard.press("Escape").catch(() => {});
      await api("/compress/cancel", { method: "POST", data: { kind: "video" } });
      await api("/compress/resume", { method: "POST", data: { kind: "video" } });
    }
    const said = text.includes("Already in the queue.");
    const twice = (await api("/compress/status")).queues.video.queued;
    await page.reload();
    await row(MP4).waitFor();
    return [said && twice <= 1, `"${said ? "Already in the queue." : "no such words"}"; queued ${twice}`];
  });

  await check("9.22", "preview mode switched on while files are queued: the activity bar says why it waits (the server's words) and offers Resume and Stop; Resume lets them run to Done", async () => {
    if (!DATA) return [false, "needs DATA_DIR"];
    for (const n of [W1, W2]) {
      const d = n.replace(/\.mkv$/, "");
      fs.renameSync(path.join(DATA, "spare", "Movies", d), path.join(DATA, "lib", "Movies", d));
    }
    // The files reach Files by a folder scan (the menu's Scan), then the compress check reads them.
    await api("/items/scan?wait=true", { method: "POST", data: { selection: { folder: path.join(DATA, "lib", "Movies") } } });
    await api("/compress/scan?wait=true", { method: "POST", data: { kind: "video" } });
    const ids = [await candId(W1), await candId(W2)];
    await api("/settings", { method: "PATCH", data: { dry_run: false } });
    try {
      const q = await api("/compress/jobs", { method: "POST", data: { kind: "video", candidate_ids: ids } });
      if (q.queued !== 2) return [false, `queued ${JSON.stringify(q).slice(0, 120)}`];
    } finally {
      await api("/settings", { method: "PATCH", data: { dry_run: true } });
    }
    const st = await until(async () => {
      const s = await api("/compress/status");
      return s.queues.video.paused_reason === "preview" && !s.queues.video.current ? s : null;
    });
    const words = st.queues.video.words;
    const n = st.queues.video.queued;
    await openView("view=compress&kind=video");
    await page.waitForFunction((w) => (document.querySelector(".activity")?.textContent || "").includes(w), words, { timeout: 20000 }).catch(() => {});
    const t = await actText();
    const resume = page.locator(".activity").getByRole("button", { name: "Resume" });
    const stop = page.locator(".activity").getByRole("button", { name: "Stop" });
    const buttons = (await resume.count()) + (await stop.count());
    await shot("hold-1280");
    const phone = await ctx.newPage();
    await phone.setViewportSize({ width: 390, height: 844 });
    await phone.goto(`${BASE}/?view=compress&kind=video`);
    await phone.locator(".activity").waitFor();
    await shot("hold-390", phone);
    await phone.close();
    await resume.click();
    await page.waitForFunction(() => /Compressing|Waiting|Running/.test(document.querySelector(".activity")?.textContent || ""), null, { timeout: 15000 });
    await actIdle();
    await openView("view=compress&kind=video");
    await row(W2).waitFor({ timeout: 90000 });
    const after = await api("/compress/status");
    const ok = /Preview mode is on, so \d queued files? waits? for your say-so\. Press Resume to let them run, or Cancel\./.test(words)
      && t.includes(words) && buttons === 2
      && after.queues.video.paused_reason === null && after.queues.video.queued === 0 && n === 2;
    return [ok, `${t.slice(0, 190)}; buttons ${buttons}`];
  });

  await check("9.23", "the quality picked in Settings and the one in effect change between the preview and Apply: Apply still sends the quality of its preview, and the file is queued with it", async () => {
    await openView("view=compress&kind=video");
    await row(MP4).click();
    let q = "";
    let job = null;
    try {
      await menuTo(row(MP4), ["Compress", VIDEO_LABEL]);
      await confirm().waitFor();
      q = flat(await confirm().innerText());
      await confirm().getByRole("button", { name: "Compress", exact: true }).click();
      await preview().waitFor();
      // Behind the open dialog: the default in Settings changes on the server.
      await api("/settings", { method: "PATCH", data: { compress_preset: "smaller" } });
      await preview().getByRole("button", { name: /^Apply these \d changes?$/ }).click({ timeout: 5000 });
      await preview().waitFor({ state: "detached", timeout: 5000 });
      job = await until(async () => {
        const j = (await api("/compress/jobs?kind=video&limit=1")).items[0];
        return j && j.name === MP4 && j.status === "done" ? j : null;
      }, 90000);
      await actIdle();
    } finally {
      await api("/settings", { method: "PATCH", data: { compress_preset: "transparent" } });
    }
    const errs = await page.locator(".files-list .error, [role=dialog] .error").count();
    const ok = /\(quality: Balanced\)/.test(q) && job && job.preset === "transparent" && errs === 0;
    return [ok, `question: ${q.slice(0, 60)}; job preset ${job && job.preset}; errors shown ${errs}`];
  });

  await check("9.24", "Purge now with an original the server refuses to clear (its compressed file was removed from the disk): the confirm and the preview count the others, the preview lists it as 'Not deleted, stays in quarantine' with the reason; afterwards the totals say nothing can be cleared now and 1 other original waits, and Purge now is gone", async () => {
    if (!DATA) return [false, "needs DATA_DIR"];
    fs.unlinkSync(path.join(DATA, "lib", "Movies", W2.replace(/\.mkv$/, ""), W2));
    const before = await api("/compress/status");
    const can = before.totals.video.reclaimable_files;
    const heldBefore = before.totals.video.held_files;
    const total = can + heldBefore;
    const originals = (n) => `${n} ${n === 1 ? "original" : "originals"}`;
    const changes = (n) => `${n} ${n === 1 ? "change" : "changes"}`;
    if (can < 1 || heldBefore !== 1) return [false, `reclaimable ${can}, held ${heldBefore}`];
    const card = await settingsCompress();
    await card.getByRole("button", { name: "Purge now" }).click();
    await confirm().waitFor();
    const q = flat(await confirm().innerText());
    await shot("purge-refused-confirm-1280");
    await confirm().getByRole("button", { name: "Purge now", exact: true }).click();
    await preview().waitFor({ timeout: 5000 });
    const p = flat(await preview().innerText());
    const kept = flat(await preview().locator(".op-refused, section[aria-label='Not deleted, stays in quarantine']").innerText().catch(() => ""));
    const deleted = flat(await preview().locator("section[aria-label='Delete permanently']").innerText().catch(() => ""));
    await shot("purge-refused-preview-1280");
    await preview().getByRole("button", { name: `Apply these ${changes(can)}`, exact: true }).click();
    await page.waitForFunction(() => !document.querySelector("[role=dialog]"), null, { timeout: 15000 });
    // the purge runs as a job: the totals say what is left once it is done
    await until(async () => ((await api("/compress/status")).totals.video.reclaimable_files === 0 ? true : null), 60000);
    const cardNow = await settingsCompress();
    const none = flat(await cardNow.innerText());
    const buttons = await cardNow.getByRole("button", { name: "Purge now" }).count();
    const after = (await api("/compress/status")).totals.video;
    await shot("purge-none-1280");
    const okConfirm = new RegExp(`^Purge now\\?`).test(q) && new RegExp(`${can} ${can === 1 ? "file" : "files"}`).test(q)
      && /1 other original is not deleted\. The compressed file that replaced it is gone, so the original stays in quarantine \(restore it from History\)\./.test(q);
    const okPrev = new RegExp(`Preview: ${changes(can)}`).test(p) && new RegExp(`Delete permanently \\(${can}\\)`).test(p) && !deleted.includes("Wait Two")
      && /^Not deleted, stays in quarantine \(1\)/.test(kept) && kept.includes("Wait Two (2002).mkv") && /The compressed file that replaced it is gone/.test(kept);
    const okNone = /Nothing that can be cleared now\. 1 other original waits in quarantine \([\d.]+ [KMG]?B\) and is not cleared: its file was not finished, or the new file is gone or changed\. Restore from History\./.test(none)
      && buttons === 0 && after.reclaimable_files === 0 && after.held_files === 1;
    return [okConfirm && okPrev && okNone, `in quarantine ${total}; confirm ${okConfirm}: ${q.slice(0, 50)}; preview ${okPrev}: ${kept.slice(0, 60)}; Purge now buttons ${buttons}; totals: ${none.slice(none.indexOf("Saved so far"), none.indexOf("Saved so far") + 260)}; reclaim ${after.reclaimable_files}, held ${after.held_files}`];
  });

  // The next two items show a file whose swap or Restore stopped halfway (a failed job whose
  // original waits in quarantine). On the disk Wait Two is in that state since 9.24 (no file
  // at its place, the original in quarantine), but the server still has its job as done, and
  // only a fault inside the backend makes it say failed. So the two answers that carry the
  // state are changed on their way to the page; every request the page then makes is real.
  let w2Job = null;
  await check("9.25", "History (route-level mock of GET /history/{id}: the new file's row says it was undone): the half-finished file says 'Not finished · Original in quarantine', that the original is whole, and offers 'Restore this file', which asks in the same words", async () => {
    const jobs = await api("/compress/jobs?kind=video&limit=50");
    w2Job = jobs.items.find((j) => j.name === W2);
    if (!w2Job || w2Job.original !== "quarantined") return [false, `job ${JSON.stringify(w2Job).slice(0, 160)}`];
    const pattern = new RegExp(`/api/v1/history/${w2Job.change_id}\\?`);
    await page.route(pattern, async (route) => {
      const res = await route.fetch();
      const body = await res.json();
      for (const o of body.ops) {
        if (o.op === "swap_in" && o.dst.endsWith(W2)) { o.status = "undone"; o.can_revert = false; o.action = null; }
      }
      await route.fulfill({ response: res, json: body }).catch(() => {});
    });
    let li = "";
    let q = "";
    let others = 0;
    try {
      await page.goto(`${BASE}/history?kind=compress`);
      const at = (await api("/history?kind=compress&limit=50")).items.findIndex((c) => c.id === w2Job.change_id);
      await page.locator(".hs-row").nth(at).locator(".hs-row-main").click();
      const op = page.locator('.hs-pane .hs-op[data-op="swap_in"]', { hasText: W2 }).first();
      await op.waitFor({ timeout: 5000 });
      li = flat(await op.innerText());
      others = await page.locator(".hs-pane .hs-op").count() - 1;
      await shot("history-held-1280");
      if (!(await op.getByRole("button", { name: "Restore this file" }).count())) {
        const held = await page.locator(".hs-needs").count();
        return [false, `no Restore button in the new file's row (needs-you box ${held}): ${flat(await op.innerText()).slice(0, 160)}`];
      }
      await op.getByRole("button", { name: "Restore this file" }).click();
      q = flat(await page.getByRole("alertdialog").innerText());
      await page.getByRole("alertdialog").getByRole("button", { name: "Cancel" }).click();
      const phone = await ctx.newPage();
      await phone.setViewportSize({ width: 390, height: 844 });
      await phone.route(pattern, async (route) => {
        const res = await route.fetch();
        const body = await res.json();
        for (const o of body.ops) if (o.op === "swap_in" && o.dst.endsWith(W2)) { o.status = "undone"; o.can_revert = false; o.action = null; }
        await route.fulfill({ response: res, json: body }).catch(() => {});
      });
      await phone.goto(`${BASE}/history?kind=compress`);
      await phone.locator(".hs-row").nth(at).locator(".hs-row-main").click();
      await phone.locator('.hs-pane .hs-op[data-op="swap_in"]', { hasText: W2 }).first().waitFor();
      await phone.locator('.hs-pane .hs-op[data-op="swap_in"]', { hasText: W2 }).first().scrollIntoViewIfNeeded();
      await shot("history-held-390", phone);
      await phone.close();
    } finally {
      await page.unroute(pattern);
    }
    const ok = li.includes(W2) && /Not finished/.test(li) && /Original in quarantine/.test(li)
      && /This file was not finished, and its original is not lost: it is whole in quarantine\. Restore this file moves it back to where it was\./.test(li)
      && q.includes(`Restore the original of ${W2}? It moves back from quarantine to where it was. Nothing is overwritten.`) && others >= 1;
    return [ok, `${li.slice(0, 150)} | asks: ${q.slice(0, 80)}`];
  });

  await check("9.26", "Files compress view (the Wait Two row, its job failed with the original in quarantine): the row says 'Not done' and 'Original is safe in quarantine' (both whole, not cut), Restore asks with the server's reason, and the real Restore brings the original back to the disk", async () => {
    if (!DATA || !w2Job) return [false, "needs DATA_DIR and item 9.25"];
    const file = path.join(DATA, "lib", "Movies", W2.replace(/\.mkv$/, ""), W2);
    const seen = [];
    const whole = [];
    // neither the line under the name nor the state word is cut off
    const uncut = (el) => [...el.querySelectorAll(".sub, .compress-state, .chip")].every((x) => x.scrollWidth <= x.clientWidth + 1);
    let q = "";
    let p = "";
    const phone = await ctx.newPage();
    await phone.setViewportSize({ width: 390, height: 844 });
    await phone.goto(`${BASE}/?view=compress&kind=video`);
    await phone.locator(".frow", { hasText: W2 }).scrollIntoViewIfNeeded();
    seen.push("390: " + flat(await phone.locator(".frow", { hasText: W2 }).innerText()));
    whole.push(await phone.locator(".frow", { hasText: W2 }).evaluate(uncut));
    await shot("held-390", phone);
    await phone.close();
    await openView("view=compress&kind=video");
    const r = flat(await row(W2).innerText());
    seen.unshift("1280: " + r);
    whole.push(await row(W2).evaluate(uncut));
    await shot("held-1280");
    await menuTo(row(W2), ["Compress", "Restore original"]);
    await confirm().waitFor();
    q = flat(await confirm().innerText());
    await shot("held-confirm-1280");
    await confirm().getByRole("button", { name: "Restore", exact: true }).click();
    await preview().waitFor();
    p = flat(await preview().innerText());
    await preview().getByRole("button", { name: /^Apply these \d changes?$|^Apply these \d change$/ }).click({ timeout: 5000 });
    await page.waitForFunction(() => !document.querySelector("[role=dialog]"), null, { timeout: 15000 });
    const back = fs.existsSync(file);
    const job = (await api("/compress/jobs?kind=video&limit=50")).items.find((j) => j.id === w2Job.id);
    const okRow = /Not done/.test(seen[0]) && /Original is safe in quarantine/.test(seen[0]) && whole.every(Boolean);
    const okAsk = q.includes(`Restore the original of ${W2}?`)
      && /This file was not finished, and its original is not lost: it is whole in quarantine\. Restore moves it back to where it was\. Nothing is overwritten\./.test(q)
      && q.includes(`What happened: ${PARTLY}`);
    const ok = okRow && okAsk && /Restore \(1\)/.test(p) && back && fs.statSync(file).size === w2Job.src_bytes && job.status === "restored" && errors.length === 0;
    return [ok, `${seen.join(" | ").slice(0, 230)}; asks ${okAsk}; on disk again ${back}; job ${job && job.status}; script errors: ${errors.join("; ") || "none"}`];
  });

  // ---- polish: buttons inline, borders complete (UI_SPEC §5; tools/ui_polish.cjs) ----
  const WIDTHS = [1280, 800, 390];
  const openTab = async (q, f) => {
    await page.goto(`${BASE}/${q}`);
    await page.waitForSelector(".list-table");
    if (f) await page.locator(".frow").first().waitFor({ timeout: 15000 }).catch(() => {});
  };
  const states = [
    { name: "Files, videos to make smaller", go: () => openTab("?view=compress&kind=video") },
    { name: "Files, pictures to optimize", go: () => openTab("?view=compress&kind=image") },
    { name: "Files, a question (Compress video)", go: async () => {
      await openTab("?view=compress&kind=video");
      const r = page.locator(".frow", { hasText: "Can be smaller" }).first();
      if (!(await r.count())) return;
      await r.click({ button: "right" });
      await page.getByRole("menuitem", { name: "Compress", exact: true }).click();
      await page.getByRole("menuitem", { name: VIDEO_LABEL, exact: true }).click();
      await confirm().waitFor();
    } },
    { name: "Settings, Compress card", go: async () => { await page.goto(`${BASE}/settings#compress`); await page.waitForSelector("#h-compress"); await page.waitForSelector("text=Purge now"); } },
    { name: "History, a compress change selected", go: async () => {
      await page.goto(`${BASE}/history?kind=compress`);
      await page.waitForSelector(".hs-row");
      await page.locator(".hs-row-main").first().click();
      await page.waitForSelector(".hs-op");
    } },
  ];
  let swept = { found: ["error: the sweep did not run"], seen: 0 };
  if (UI_PART !== "a") {
    // The picture rows of the Pictures view come from a picture scan, which no screen starts (item 9.11).
    await api("/compress/scan?wait=true", { method: "POST", data: { kind: "image" } });
    try { if (UI_PART === "c" || UI_PART === "all") swept = await polish.sweep(page, WIDTHS, states); } catch (e) { swept.found.push(`error: ${String(e.message || e).split("\n")[0]}`); }
  }
  const screens = `${swept.seen} screens and states at ${WIDTHS.join(", ")} px`;
  await check("9.27", "Compress: every button's label (views, filter chips, Scan, Test, Compress, Restore, dialog buttons) is one line, centred and not clipped, and controls on one row share top and height (1280, 800 and 390 px)", async () => {
    const d = polish.pick(swept.found, polish.INLINE.concat(polish.ROWS));
    return [d.length === 0 && swept.seen === states.length * WIDTHS.length, polish.say(d, screens)];
  });
  await check("9.28", "Compress: borders are complete (boxed controls and cards have four sides, nothing cut by a clipping box, no square corner over a rounded one, no doubled line) and focus rings show on all four sides, at 1280 and 390 px (pixels read back; rows and Restore included)", async () => {
    const d = polish.pick(swept.found, polish.BORDERS);
    const counted = [];
    for (const width of [1280, 390]) {
      await page.setViewportSize({ width, height: 900 });
      await openTab("?view=compress&kind=video");
      d.push(...(await polish.focusRings(page, { max: 30, counted, scope: ".files-list" })).map((x) => `${x} @ ${width}`));
    }
    await page.setViewportSize({ width: 1280, height: 900 });
    return [d.length === 0 && counted[0] >= 10, polish.say(d, `${screens}; ${counted.join(" + ")} controls focused`)];
  });

  await browser.close();
  process.exit(results.every(Boolean) ? 0 : 1);
}

main().catch((e) => {
  console.log(`FAIL  ui 9.0 the checklist ran to the end (${String(e.message || e).split("\n")[0].slice(0, 200)})`);
  process.exit(1);
});
