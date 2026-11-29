#!/usr/bin/env node
/* Phase 9 UI checklist (docs/plans/phase9-plan.md §7.9, UI_SPEC v3 §10), driven in Chromium
 * against a live mediaMaster server.
 *
 *   node tools/ui_compress.cjs BASE_URL USERNAME PASSWORD [DATA_DIR]
 *
 * The server must hold what tools/ui_compress_prep.py sets up: a generated fixture library
 * (three videos that can be compressed, one that is already HEVC, a PNG and a JPEG), preview
 * mode on, nothing scanned yet, two spare videos in DATA_DIR/spare. DATA_DIR is the folder the
 * fixtures are in; without it the Restore item does not look at the disk and items 9.22 to
 * 9.26 (which move the spare videos in and remove a generated file) fail.
 * Items 9.25 and 9.26 change two answers on their way to the page (a route-level mock): the
 * half-finished state they show cannot be made on a live server without changing the backend.
 * Items 9.29 and 9.30 read the measured picture check (plan §5.7: SSIM of the Test's samples
 * and of each finished job) off the screen and compare it with the server's numbers. Prints one "PASS  ui …" / "FAIL  ui …" line per
 * item. Exit 0 when all pass, 1 when any fails, 3 when Playwright or Chromium is missing (the
 * caller prints SKIP).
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
const report = (id, title, ok, detail) => {
  results.push(ok);
  console.log(`${ok ? "PASS" : "FAIL"}  ui ${id} ${title}${detail ? ` (${detail})` : ""}`);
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
    try {
      const r = await fn();
      const [ok, detail] = Array.isArray(r) ? r : [!!r, ""];
      report(id, title, ok, detail);
    } catch (e) {
      report(id, title, false, String(e.message || e).split("\n").slice(0, 3).join(" ").replace(/\s+/g, " ").slice(0, 260));
    }
  };
  const SHOTS = process.env.MM_SHOTS;  // debug: a folder to save screenshots in
  const shot = async (name, p = page) => { if (SHOTS) await p.screenshot({ path: `${SHOTS}/${name}.png` }); };
  const confirm = () => page.getByRole("alertdialog");
  const preview = () => page.getByRole("dialog");
  const row = (name) => page.locator(".cmp-row", { hasText: name });
  const filter = async (label, waitFor) => {
    await page.locator(".cmp-filters").getByRole("button", { name: label, exact: true }).click();
    if (waitFor) await row(waitFor).first().waitFor();
  };
  const queueIdle = () => page.waitForFunction(
    () => /Nothing is queued/.test(document.querySelector(".cmp-card")?.textContent || ""), null, { timeout: 90000 });
  const bodyText = () => page.evaluate(() => document.body.innerText);
  const flat = (t) => t.replace(/\s+/g, " ").trim();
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
  let testNoteGone = null;

  await page.goto(`${BASE}/login`);
  await page.getByLabel("Username").fill(USER);
  await page.getByLabel("Password").fill(PASS);
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.waitForSelector(".app-header");

  await check("9.1", "navigation: header link 'Compress' on Browse, History and Settings; Browse sidebar button; /compress opens with the link marked current", async () => {
    const seen = [];
    for (const p of ["/", "/history", "/settings"]) {
      await page.goto(`${BASE}${p}`);
      await page.waitForSelector(".header-links");
      const n = await page.locator(".header-links").getByRole("link", { name: "Compress", exact: true }).count();
      seen.push(`${p}:${n}`);
      if (n !== 1) return [false, seen.join(" ")];
    }
    await page.goto(`${BASE}/`);
    await page.locator(".sidebar").getByRole("link", { name: /Compress/ }).click();
    await page.waitForURL(/\/compress/);
    await page.getByRole("tablist").waitFor();
    const cur = await page.locator(".header-links").getByRole("link", { name: "Compress", exact: true }).getAttribute("aria-current");
    const order = (await page.locator(".header-links a").allInnerTexts()).join(" · ");
    return [cur === "page" && order === "Files · Compress · History · Settings", order];
  });

  await check("9.2", "encoder strip says what this machine encodes with ('CPU mode: slow' without graphics hardware) and has Re-detect", async () => {
    const caps = await api("/compress/capabilities");
    const strip = page.locator(".cmp-strip");
    await strip.locator(".chip, span:not(.muted)").first().waitFor();
    await page.waitForFunction(() => !/Checking what this machine/.test(document.querySelector(".cmp-strip")?.textContent || ""), null, { timeout: 40000 });
    const t = (await strip.innerText()).replace(/\s+/g, " ");
    const btn = await strip.getByRole("button", { name: "Re-detect" }).count();
    const ok = caps.hevc.cpu_mode ? /CPU mode: slow/.test(t) && /encoded on the processor/.test(t) : t.includes(caps.words);
    return [ok && btn === 1, t.slice(0, 120)];
  });

  await check("9.3", "never scanned: the empty state says what Scan does, that it changes nothing, and offers Scan", async () => {
    const e = page.locator(".cmp-main .empty");
    const t = (await e.innerText()).replace(/\s+/g, " ");
    const btn = await e.getByRole("button", { name: "Scan" }).count();
    await shot("never-1280");
    return [/Nothing scanned yet\./.test(t) && /Scan looks through your Movies, TV and Anime folders and lists what can be made smaller\. It changes nothing\./.test(t) && btn === 1, t.slice(0, 90)];
  });

  await check("9.4", "Scan fills the table with the ready videos; Skipped shows each reason in words", async () => {
    await page.locator(".cmp-main .empty").getByRole("button", { name: "Scan" }).click();
    await row(MKV).waitFor({ timeout: 30000 });
    await page.locator(".cmp-count", { hasText: /^3 files$/ }).waitFor({ timeout: 30000 });
    const ready = await page.locator(".cmp-row").count();
    const chips = await page.locator(".cmp-row .chip").allInnerTexts();
    const becomes = await row(AVI).innerText();
    await shot("scanned-1280");
    await filter("Skipped", HEVC);
    const skipped = (await row(HEVC).innerText()).replace(/\s+/g, " ");
    await filter("Ready", MKV);
    const ok = ready === 3 && chips.every((c) => c === "Ready") && /becomes \.mkv/.test(becomes) && /Already HEVC/.test(skipped) && /Skipped/.test(skipped);
    return [ok, `${ready} ready; ${skipped.slice(0, 80)}`];
  });

  await check("9.17", "a file that changes container: 'becomes .mkv' is whole and the trimmed folder keeps its closing characters, at 1280 px, 800 px and 390 px", async () => {
    const seen = [];
    let ok = true;
    for (const width of [1280, 800, 390]) {
      await page.setViewportSize({ width, height: 900 });
      await row(AVI).waitFor();
      await page.waitForTimeout(250);
      const m = await row(AVI).evaluate((el) => {
        const sub = el.querySelector(".sub").getBoundingClientRect();
        const b = el.querySelector(".cmp-becomes");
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
      seen.push(`${width}: "${m.becomes}" whole ${m.whole}, ${m.room < 0 ? "no folder on the phone row" : m.room === 0 ? "no room for the folder" : `folder end shown ${m.end}${m.cut ? " (cut at its start)" : " (whole)"}`}`);
      if (!(m.becomes === "becomes .mkv ·" && m.whole && m.end && (width === 390 || m.tail === "/Old Film (1999)") && (width !== 1280 || !m.cut))) ok = false;
      await shot(`becomes-${width}`);
    }
    await page.setViewportSize({ width: 1280, height: 900 });
    await row(AVI).waitFor();
    return [ok, seen.join("; ")];
  });

  await check("9.5", "the two fixed labels are on their tabs, and the word 'lossless' is nowhere on the Videos tab", async () => {
    const h = await page.locator("#cmp-panel h1").innerText();
    const videoText = await bodyText();
    await page.getByRole("tab", { name: "Images" }).click();
    await page.waitForFunction((l) => document.querySelector("#cmp-panel h1")?.textContent === l, IMAGE_LABEL);
    await page.getByRole("tab", { name: "Videos" }).click();
    await row(MKV).waitFor();
    return [h === VIDEO_LABEL && !/lossless/i.test(videoText), h];
  });

  await check("9.6", "keyboard: arrows, Home and End move between the tabs; in the table arrows move the row focus, Space selects, Shift + arrow extends, Ctrl + A selects the loaded rows", async () => {
    await page.getByRole("tab", { name: "Videos" }).focus();
    await page.keyboard.press("ArrowRight");
    await page.waitForURL(/tab=images/);
    // The address changes a moment before the focus follows: wait for the focus, not the address.
    await page.waitForFunction(() => document.activeElement?.id === "tab-images", null, { timeout: 5000 }).catch(() => {});
    const onImages = await page.evaluate(() => document.activeElement?.id);
    await page.keyboard.press("Home");
    await page.waitForFunction(() => !/tab=images/.test(location.search));
    await page.keyboard.press("End");
    await page.waitForURL(/tab=images/);
    await page.keyboard.press("ArrowLeft");
    await page.waitForFunction(() => !/tab=images/.test(location.search));
    await row(MKV).waitFor();
    const rows = page.locator(".cmp-row");
    await rows.nth(0).focus();
    await page.keyboard.press("Space");
    const one = await page.locator(".cmp-row[aria-selected=true]").count();
    await page.keyboard.press("ArrowDown");
    await page.waitForFunction(() => document.activeElement?.getAttribute("data-index") === "1");
    const moved = await page.evaluate(() => document.activeElement?.getAttribute("data-index"));
    const afterMove = await page.locator(".cmp-row[aria-selected=true]").count();
    await page.keyboard.press("Shift+ArrowDown");
    await page.waitForFunction(() => document.activeElement?.getAttribute("data-index") === "2");
    const extended = await page.locator(".cmp-row[aria-selected=true]").count();
    await page.keyboard.press("Control+a");
    const all = await page.locator(".cmp-row[aria-selected=true]").count();
    const summary = await page.locator(".cmp-summary").innerText();
    await page.getByLabel("Select the files shown").uncheck();
    const none = await page.locator(".cmp-row[aria-selected=true]").count();
    const ok = onImages === "tab-images" && one === 1 && moved === "1" && afterMove === 1 && extended === 2 && all === 3 && none === 0 && /^3 selected/.test(summary);
    return [ok, `tab focus ${onImages}; selected ${one}, ${afterMove}, ${extended}, ${all}, ${none}; "${summary}"`];
  });

  await check("9.7", "select a video and press Test: the row shows the measured saving and speed (fps); nothing is queued", async () => {
    await row(MKV).locator("input[type=checkbox]").check();
    await page.getByRole("button", { name: "Test", exact: true }).click();
    await page.waitForFunction((n) => {
      const r = [...document.querySelectorAll(".cmp-row")].find((x) => x.textContent.includes(n));
      return r && /\d+ % · \d+ fps/.test(r.textContent);
    }, MKV, { timeout: 60000 });
    const t = (await row(MKV).innerText()).replace(/\s+/g, " ");
    const st = await api("/compress/status");
    testNoteGone = await page.locator(".cmp-main .note", { hasText: /Testing 1 file/ }).waitFor({ state: "detached", timeout: 5000 }).then(() => true, () => false);
    await shot("tested-1280");
    return [st.queues.video.queued === 0 && !st.queues.video.current, t.slice(0, 110)];
  });

  // Scores are shown rounded down to two places (a failing score never reads as its threshold).
  const two = (x) => (Math.floor(x * 100 + 1e-6) / 100).toFixed(2);
  const whole = (el) => el.evaluate((x) => x.scrollHeight <= x.clientHeight + 1 && x.scrollWidth <= x.clientWidth + 1);
  await check("9.29", "quality, before compressing: the tested row says what the samples measured in the server's numbers ('Test on N samples · picture checked: SSIM …, worst frame …', whole, not cut); the line under the heading says every file is compared with its original before it replaces it; no preset is described as accepting a visible change", async () => {
    const all = await api("/compress/candidates?kind=video&state=all&limit=500");
    const q = all.items.find((x) => x.name === MKV).test.quality;
    const line = row(MKV).locator(".cmp-result");
    const t = flat(await line.innerText());
    const want = `Test on ${plural(all.items.find((x) => x.name === MKV).test.samples)} · picture checked: SSIM ${two(q.ssim)}, worst frame ${two(q.ssim_min)}`;
    const intro = flat(await page.locator(".cmp-intro p").innerText());
    const presets = (await page.locator(".cmp-preset-line").allInnerTexts()).map(flat);
    const legend = flat(await page.locator(".cmp-legend").innerText());
    const okIntro = /Every file is compared with its original, frame by frame, before it replaces it/.test(intro) && !/near-transparent/.test(intro);
    const okPresets = presets.join(" | ") === "Best quality, largest files | Smaller files, same quality check | Smallest files; grainy videos are refused more often"
      && !/loss|tell apart|looks the same/i.test(presets.join(" "));
    const okLegend = legend.includes(`at least ${q.needed.ssim} on average and ${q.needed.ssim_min} on its worst frame`);
    return [q.passed === true && t === want && await whole(line) && okIntro && okPresets && okLegend,
      `row: ${t}; server: SSIM ${q.ssim} / ${q.ssim_min}, PSNR ${q.psnr} / ${q.psnr_min} dB, ${q.frames} frames; intro ${okIntro}, presets ${okPresets}, legend ${okLegend}`];
  });

  await check("9.8", "preview mode on: Compress asks first (how many, how big, quarantine days, the .mkv change), then the preview dialog lists the files; Apply queues them and the rows end as Done", async () => {
    await row(AVI).locator("input[type=checkbox]").check();
    const hint = await page.locator("#cmp-preview-hint").innerText();
    await page.getByRole("button", { name: "Compress", exact: true }).click();
    await confirm().waitFor();
    const q = (await confirm().innerText()).replace(/\s+/g, " ");
    await shot("confirm-1280");
    const okText = /^Compress 2 videos \([\d.]+ [KMG]B\)\?/.test(q) && /re-encoded to HEVC \(quality: Transparent\) and checked/.test(q)
      && /moves to quarantine for 7 days, so you can restore it/.test(q) && /1 of them becomes a \.mkv file/.test(q);
    await confirm().getByRole("button", { name: "Compress 2 videos" }).click();
    await preview().waitFor();
    const p = (await preview().innerText()).replace(/\s+/g, " ");
    await shot("preview-1280");
    const okPrev = /Preview: 2 changes/.test(p) && /Compress video \(2\)/.test(p) && p.includes("Old Film (1999).mkv");
    const before = await api("/compress/status");
    await preview().getByRole("button", { name: "Apply these 2 changes" }).click();
    await page.locator(".cmp-main .note", { hasText: "2 videos are in the queue." }).waitFor();
    await filter("Done", MKV);
    await page.locator(".cmp-count", { hasText: /^2 files$/ }).waitFor({ timeout: 90000 });
    await queueIdle();
    const done = (await page.locator(".cmp-row").allInnerTexts()).map((x) => x.replace(/\s+/g, " "));
    await shot("done-1280");
    const okDone = done.length === 2 && done.every((d) => /Done/.test(d) && /\d+ % smaller/.test(d) && /Restore/.test(d));
    return [/Preview mode is on: you see the list first\./.test(hint) && okText && okPrev && before.totals.video.done === 0 && okDone,
      `confirm ${okText}, preview ${okPrev}, rows: ${done.map((d) => d.slice(0, 60)).join(" | ")}`];
  });

  await check("9.30", "quality, after compressing: each Done row says 'Every frame kept · picture checked: SSIM …, worst frame …' with the scores of its job (GET /compress/jobs, rounded down), whole at 1280 px, and History shows the same line on each file of the run", async () => {
    const jobs = (await api("/compress/jobs?kind=video&status=done&limit=50")).items;
    const said = [];
    let ok = jobs.length === 2;
    for (const j of jobs) {
      const q = j.quality;
      const want = q ? `Every frame kept · picture checked: SSIM ${two(q.ssim)}, worst frame ${two(q.ssim_min)}` : "(no scores on the job)";
      const line = row(path.basename(j.out_path)).locator(".cmp-result");
      const t = (await line.count()) ? flat(await line.innerText()) : "(no line)";
      ok = ok && !!q && q.passed === true && q.ssim >= q.needed.ssim && q.psnr >= q.needed.psnr && t === want && await whole(line);
      said.push(`${path.basename(j.out_path)}: ${t} [server ${q ? `${q.ssim} / ${q.ssim_min}, PSNR ${q.psnr} / ${q.psnr_min} dB, ${q.frames} frames` : "none"}]`);
    }
    // History in a second tab, so this screen stays as the next items expect it.
    const h = await ctx.newPage();
    let hist = [];
    try {
      await h.goto(`${BASE}/history?kind=compress`);
      await h.locator(".change-row", { hasText: /Compressed 2 videos/ }).locator(".change-main").click();
      await h.locator("#change-pane .op-check").nth(1).waitFor();
      hist = (await h.locator("#change-pane .op-check").allInnerTexts()).map(flat);
    } finally {
      await h.close();
    }
    const wantHist = jobs.map((j) => j.quality ? `Every frame kept · picture checked: SSIM ${two(j.quality.ssim)}, worst frame ${two(j.quality.ssim_min)}` : "").sort();
    const okHist = hist.length === 2 && hist.slice().sort().join("|") === wantHist.join("|");
    return [ok && okHist, `${said.join("; ")}; History: ${okHist ? "the same 2 lines" : hist.join(" | ") || "no line"}`];
  });

  await check("9.18", "a notice does not outlive what it describes: 'Testing 1 file' went with the test result, and '2 videos are in the queue.' is gone once the Queue card says 'Nothing is queued'", async () => {
    await queueIdle();
    const gone = await page.locator(".cmp-main .note").waitFor({ state: "detached", timeout: 5000 }).then(() => true, () => false);
    const left = gone ? "" : flat(await page.locator(".cmp-main .note").innerText());
    const card = flat(await page.locator(".cmp-card", { has: page.locator("#h-queue") }).innerText());
    await shot("idle-1280");
    return [gone && testNoteGone === true && /Nothing is queued/.test(card) && /Last run: 2 done/.test(card),
      `test notice gone ${testNoteGone}; queue notice ${gone ? "gone" : `still "${left}"`}; ${card.slice(0, 70)}`];
  });

  await check("9.9", "Totals show what was saved and what is reclaimable in quarantine, with Purge now and a link to History", async () => {
    const card = page.locator(".cmp-card", { has: page.locator("#h-totals") });
    await page.waitForFunction(() => /2 originals/.test(document.getElementById("h-totals")?.parentElement?.textContent || ""));
    const t = (await card.innerText()).replace(/\s+/g, " ");
    const href = await card.getByRole("link", { name: "See these changes in History" }).getAttribute("href");
    const ok = /Saved so far [\d.]+ [KMG]B \(2 videos\)/.test(t) && /Reclaimable [\d.]+ [KMG]B in quarantine \(2 originals\)/.test(t)
      && /Originals are not cleared automatically while preview mode is on\./.test(t) && /Purge now/.test(t) && href === "/history?kind=compress";
    return [ok, t.slice(0, 150)];
  });

  await check("9.10", "Restore on a Done row asks first, previews, and puts the original back (the .avi returns, the .mkv is gone)", async () => {
    const opener = row("Old Film (1999)").getByRole("button", { name: /Restore/ });
    await opener.click();
    await confirm().waitFor();
    const q = (await confirm().innerText()).replace(/\s+/g, " ");
    const okText = q.includes("Restore the original of Old Film (1999).avi?") && /The compressed file is removed and the original comes back from quarantine\./.test(q);
    await confirm().getByRole("button", { name: "Restore the original" }).click();
    await preview().waitFor();
    const p = (await preview().innerText()).replace(/\s+/g, " ");
    const okPrev = /Remove the compressed file \(1\)/.test(p) && /Restore \(1\)/.test(p);
    await preview().getByRole("button", { name: /Apply these 2 changes/ }).click();
    await page.locator(".cmp-main .note", { hasText: "Restored the original of Old Film (1999).avi." }).waitFor();
    let disk = "disk not checked";
    let okDisk = true;
    if (DATA) {
      const dir = path.join(DATA, "lib", "Movies", "Old Film (1999)");
      const names = fs.readdirSync(dir);
      okDisk = names.includes("Old Film (1999).avi") && !names.includes("Old Film (1999).mkv");
      disk = names.join(", ");
    }
    await filter("Skipped", "Old Film (1999)");
    const r = (await row("Old Film (1999)").innerText()).replace(/\s+/g, " ");
    return [okText && okPrev && okDisk && /Restored/.test(r), `${disk}; ${r.slice(0, 90)}`];
  });

  await check("9.11", "Images tab: selecting the PNG and pressing Optimize asks, previews and ends as Done with identical pixels promised in the text", async () => {
    await page.getByRole("tab", { name: "Images" }).click();
    await row("poster.png").waitFor();
    const h = await page.locator("#cmp-panel h1").innerText();
    const noPreset = await page.locator(".cmp-presets").count();
    await row("poster.png").locator("input[type=checkbox]").check();
    await page.getByRole("button", { name: "Optimize", exact: true }).click();
    await confirm().waitFor();
    const q = (await confirm().innerText()).replace(/\s+/g, " ");
    const okText = /^Optimize 1 image \([\d.]+ [KMG]?B\)\?/.test(q) && /rewritten smaller with identical pixels and checked/.test(q) && /quarantine for 7 days/.test(q);
    await confirm().getByRole("button", { name: "Optimize 1 image" }).click();
    await preview().waitFor();
    const p = (await preview().innerText()).replace(/\s+/g, " ");
    await preview().getByRole("button", { name: "Apply these 1 change" }).click();
    await queueIdle();
    await filter("Done", "poster.png");
    const r = (await row("poster.png").innerText()).replace(/\s+/g, " ");
    await shot("images-1280");
    return [h === IMAGE_LABEL && noPreset === 0 && okText && /Optimize image \(1\)/.test(p) && /Done · \d+ % smaller/.test(r), r.slice(0, 90)];
  });

  await check("9.12", "History: kind filter 'Compress'; a video run says 'N compressed', the image run says '1 optimized' and its file 'Optimized'; each file has 'Restore this file' (which asks first)", async () => {
    await page.locator(".cmp-card").getByRole("link", { name: "See these changes in History" }).click();
    await page.waitForURL(/\/history\?kind=compress/);
    await page.locator(".change-row").first().waitFor();
    const kind = await page.getByLabel("Kind of change").inputValue();
    const rows = (await page.locator(".change-row").allInnerTexts()).map((x) => x.replace(/\s+/g, " "));
    await page.locator(".change-row", { hasText: /image/ }).locator(".change-main").click();
    const pane = page.locator("#change-pane");
    await pane.locator(".change-op", { hasText: "poster.png" }).waitFor();
    const op = (await pane.locator(".change-op").first().innerText()).replace(/\s+/g, " ");
    const nOps = await pane.locator(".change-op").count();
    await pane.getByRole("button", { name: "Restore this file" }).click();
    const q = (await pane.locator(".change-op [role=alertdialog]").innerText()).replace(/\s+/g, " ");
    await pane.locator(".change-op [role=alertdialog]").getByRole("button", { name: "Cancel" }).click();
    await shot("history-1280");
    const imageRow = rows.find((r) => /Optimized 1 image/.test(r)) || "";
    const videoRow = rows.find((r) => /Compressed 2 videos/.test(r)) || "";
    const ok = kind === "compress" && rows.length >= 2 && rows.every((r) => /\d+ (compressed|optimized)/.test(r) || /Reverted|restored/i.test(r))
      && /1 optimized/.test(imageRow) && !/compressed/.test(imageRow) && /2 compressed/.test(videoRow)
      && nOps === 1 && /Optimized/.test(op) && !/Compressed/.test(op) && !/mm-compress\.part/.test(op)
      && q.includes("Restore the original of poster.png?") && /The optimized file is removed/.test(q);
    return [ok, `${rows.length} rows; ${imageRow.slice(0, 70)}; file: ${op.slice(0, 60)}`];
  });

  await check("9.19", "History banner: after its own count (removed duplicates), one sentence says the originals of compressed files are counted on the Compress screen (a link), with their number", async () => {
    const qs = await api("/quarantine/summary");
    const banner = page.locator(".history-banner");
    await banner.locator(".history-compress").waitFor();
    const t = flat(await banner.innerText());
    const href = await banner.getByRole("link", { name: "Compress screen" }).getAttribute("href");
    const n = qs.compress.files;
    const ok = /In quarantine: 0 files, 0 B/.test(t)
      && t.includes("Originals of compressed videos and optimized images are not in this count: they are counted on the Compress screen")
      && n === 2 && new RegExp(`\\(${n} originals, [\\d.]+ [KMG]?B now\\)\\.`).test(t) && href === "/compress";
    await shot("history-banner-1280");
    return [ok, t.slice(t.indexOf("In quarantine"), t.indexOf("In quarantine") + 330)];
  });

  await check("9.13", "Purge now names the count and the size; Escape closes it and focus returns to the button; 'Delete 1 original' previews, then clears it; History then says 'Originals cleared'", async () => {
    await page.goto(`${BASE}/compress`);
    const btn = page.getByRole("button", { name: "Purge now" });
    await btn.click();
    await confirm().waitFor();
    const q = (await confirm().innerText()).replace(/\s+/g, " ");
    await shot("purge-1280");
    const focusIn = await page.evaluate(() => document.activeElement?.textContent);
    await page.keyboard.press("Escape");
    await confirm().waitFor({ state: "detached" });
    const back = await page.evaluate(() => document.activeElement?.textContent);
    const okText = /^Delete 1 original from quarantine \([\d.]+ [KMG]B\)\?/.test(q) && /can't be turned back into the original/.test(q) && /Keep it/.test(q);
    await btn.click();
    await confirm().getByRole("button", { name: "Delete 1 original" }).click();
    await preview().waitFor();
    const p = (await preview().innerText()).replace(/\s+/g, " ");
    await preview().getByRole("button", { name: "Apply these 1 change" }).click();
    await page.locator(".cmp-card .note", { hasText: /Deleted 1 original from quarantine/ }).waitFor();
    const st = await api("/compress/status");
    await page.goto(`${BASE}/history?kind=compress`);
    await page.locator(".change-row").first().waitFor();
    const chips = await page.locator(".change-row .chip").allInnerTexts();
    return [okText && focusIn === "Keep it" && back === "Purge now" && /Delete permanently \(1\)/.test(p) && st.totals.video.reclaimed_files === 1 && chips.includes("Originals cleared"),
      `${q.slice(0, 60)}; focus ${focusIn} → ${back}; chips ${chips.join(", ")}`];
  });

  await check("9.14", "Settings › Compress joins Save changes (the saved value reaches the server); 'Delete right after checking' warns first", async () => {
    await page.goto(`${BASE}/settings#compress`);
    const card = page.locator(".mm-card", { has: page.locator("#h-compress") });
    await card.waitFor();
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

  await check("9.15", "phone width 390 px: no sideways scroll on either tab, the selection bar sticks to the bottom, and every control is at least 44 px high", async () => {
    const phone = await ctx.newPage();
    await phone.setViewportSize({ width: 390, height: 844 });
    const found = [];
    for (const tab of ["", "?tab=images"]) {
      await phone.goto(`${BASE}/compress${tab}`);
      await phone.locator(".cmp-filters").getByRole("button", { name: "All", exact: true }).click();
      await phone.locator(".cmp-row").first().waitFor();
      await phone.waitForTimeout(300);
      const m = await phone.evaluate(() => {
        const wide = document.documentElement.scrollWidth - document.documentElement.clientWidth;
        const small = [];
        for (const el of document.querySelectorAll(".compress button, .compress a, .compress select, .compress label.search, .app-header a, .app-header button")) {
          const r = el.getBoundingClientRect();
          if (r.width === 0 || r.height === 0) continue;
          if (r.height < 43.5) small.push(`${el.textContent.trim().slice(0, 24) || el.tagName} ${Math.round(r.height)}`);
        }
        for (const el of document.querySelectorAll(".cmp-check, .cmp-preset")) {
          const r = el.getBoundingClientRect();
          if (r.height > 0 && (r.height < 43.5 || (el.classList.contains("cmp-check") && r.width < 43.5))) small.push(`${el.className} ${Math.round(r.height)}`);
        }
        const bar = document.querySelector(".cmp-bar");
        const br = bar?.getBoundingClientRect();
        const rowH = document.querySelector(".cmp-row")?.getBoundingClientRect().height;
        return { wide, small, fixed: bar ? getComputedStyle(bar).position : "", bottom: br ? Math.round(window.innerHeight - br.bottom) : -1, rowH };
      });
      found.push(m);
      await shot(`phone${tab ? "-images" : ""}-390`, phone);
    }
    await phone.close();
    const ok = found.every((m) => m.wide <= 0 && m.small.length === 0 && m.fixed === "fixed" && m.bottom === 0 && m.rowH === 72);
    return [ok, found.map((m) => `scroll ${m.wide}, bar ${m.fixed} at ${m.bottom}, rows ${m.rowH} px, small: ${m.small.join("; ") || "none"}`).join(" | ")];
  });

  await check("9.16", "1280 px: every Compress control is at least 44 px high, rows are 56 px, the progress bar has its role, and no script error happened", async () => {
    await page.goto(`${BASE}/compress`);
    await filter("All", MKV);
    const m = await page.evaluate(() => {
      const small = [];
      for (const el of document.querySelectorAll(".compress button, .compress a, .compress select, .compress label.search")) {
        const r = el.getBoundingClientRect();
        if (r.height > 0 && r.height < 43.5) small.push(`${el.textContent.trim().slice(0, 24) || el.tagName} ${Math.round(r.height)}`);
      }
      return { small, rowH: document.querySelector(".cmp-row")?.getBoundingClientRect().height, wide: document.documentElement.scrollWidth - document.documentElement.clientWidth };
    });
    return [m.small.length === 0 && m.rowH === 56 && m.wide <= 0 && errors.length === 0,
      `rows ${m.rowH} px; small: ${m.small.join("; ") || "none"}; errors: ${errors.join("; ") || "none"}`];
  });

  await check("9.20", "the search box shows its whole placeholder at 1280 px, 1100 px and 390 px", async () => {
    const seen = [];
    let ok = true;
    for (const width of [1280, 1100, 390]) {
      await page.setViewportSize({ width, height: 900 });
      await page.waitForTimeout(250);
      const m = await page.locator(".cmp-search input").evaluate((el) => {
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
    const label = await page.locator(".cmp-search .sr-only").innerText();
    return [ok && label === "Search by file name or path", seen.join("; ")];
  });

  await check("9.21", "a file another window queued meanwhile (the table kept from refreshing): Compress shows the server's words 'Already in the queue.' beside the button and opens no dialog", async () => {
    await filter("Ready", MP4);
    await row(MP4).locator("input[type=checkbox]").check();
    const id = await candId(MP4);
    const heldRoutes = [];
    await page.route("**/api/v1/compress/candidates*", (route) => { heldRoutes.push(route); });
    let text = "";
    let dialogs = -1;
    try {
      await api("/compress/pause", { method: "POST", data: { kind: "video" } });
      const body = { kind: "video", candidate_ids: [id] };
      const prev = await api("/compress/jobs", { method: "POST", data: body });
      const queued = await api(`/compress/jobs?preview=false&preview_token=${encodeURIComponent(prev.preview_token)}`, { method: "POST", data: body });
      if (queued.queued !== 1) return [false, `the other request queued ${JSON.stringify(queued).slice(0, 120)}`];
      await page.getByRole("button", { name: "Compress", exact: true }).click();
      const err = page.locator(".cmp-main .error");
      await err.waitFor();
      text = flat(await err.innerText());
      dialogs = (await confirm().count()) + (await preview().count());
      await shot("already-1280");
    } finally {
      await page.unroute("**/api/v1/compress/candidates*");
      for (const r of heldRoutes) await r.continue().catch(() => {});
      await api("/compress/cancel", { method: "POST", data: { kind: "video" } });
      await api("/compress/resume", { method: "POST", data: { kind: "video" } });
    }
    await page.reload();
    await row(MP4).waitFor();
    return [text === `${MP4}: Already in the queue.` && dialogs === 0, `"${text}", dialogs ${dialogs}`];
  });

  await check("9.22", "preview mode switched on while files are queued: the Queue card says why it waits (the server's words) and offers Resume and Cancel; Resume lets them run to Done", async () => {
    if (!DATA) return [false, "needs DATA_DIR"];
    for (const n of [W1, W2]) {
      const d = n.replace(/\.mkv$/, "");
      fs.renameSync(path.join(DATA, "spare", "Movies", d), path.join(DATA, "lib", "Movies", d));
    }
    await api("/compress/scan?wait=true", { method: "POST", data: { kind: "video" } });
    const ids = [await candId(W1), await candId(W2)];
    await api("/settings", { method: "PATCH", data: { dry_run: false } });
    let st;
    try {
      const q = await api("/compress/jobs", { method: "POST", data: { kind: "video", candidate_ids: ids } });
      if (q.queued !== 2) return [false, `queued ${JSON.stringify(q).slice(0, 120)}`];
    } finally {
      await api("/settings", { method: "PATCH", data: { dry_run: true } });
    }
    st = await until(async () => {
      const s = await api("/compress/status");
      return s.queues.video.paused_reason === "preview" && !s.queues.video.current ? s : null;
    });
    const words = st.queues.video.words;
    const n = st.queues.video.queued;
    const card = page.locator(".cmp-card", { has: page.locator("#h-queue") });
    await card.locator(".cmp-warn").waitFor();
    await page.waitForFunction((w) => document.querySelector(".cmp-card .cmp-warn")?.textContent === w, words);
    const t = flat(await card.innerText());
    const resume = card.getByRole("button", { name: "Resume" });
    const buttons = (await resume.count()) + (await card.getByRole("button", { name: "Cancel" }).count());
    await shot("hold-1280");
    const phone = await ctx.newPage();
    await phone.setViewportSize({ width: 390, height: 844 });
    await phone.goto(`${BASE}/compress`);
    await phone.locator(".cmp-warn").waitFor();
    await shot("hold-390", phone);
    await phone.close();
    await resume.click();
    await filter("Done", W1);
    await row(W2).waitFor({ timeout: 90000 });
    await queueIdle();
    const after = await api("/compress/status");
    const ok = /Preview mode is on, so \d queued files? waits? for your say-so\. Press Resume to let them run, or Cancel\./.test(words)
      && t.includes(words) && t.includes(`Waiting for your say-so · ${n} ${n === 1 ? "file" : "files"}`) && buttons === 2
      && after.queues.video.paused_reason === null && after.queues.video.queued === 0;
    return [ok, t.slice(0, 190)];
  });

  await check("9.23", "the preset picked on the screen and the default in Settings both change between the preview and Apply: Apply still sends the preset and codec of its preview, and the file is queued with them", async () => {
    await filter("Ready", MP4);
    await page.locator(".cmp-preset", { hasText: "Balanced" }).click();
    await row(MP4).locator("input[type=checkbox]").check();
    const sent = [];
    const onReq = (r) => { if (r.method() === "POST" && /\/compress\/jobs/.test(r.url())) sent.push({ url: r.url().split("/api/v1")[1], body: r.postDataJSON() }); };
    page.on("request", onReq);
    let q = "";
    let job = null;
    let picked = "";
    try {
      await page.getByRole("button", { name: "Compress", exact: true }).click();
      await confirm().waitFor();
      q = flat(await confirm().innerText());
      await confirm().getByRole("button", { name: "Compress 1 video" }).click();
      await preview().waitFor();
      // Behind the open dialog: another quality is picked, and the default changes on the server.
      await page.locator(".cmp-preset input[value=smaller]").evaluate((el) => el.click());
      await page.waitForFunction(() => document.querySelector(".cmp-preset.on")?.textContent.includes("Smaller"));
      picked = flat(await page.locator(".cmp-preset.on").innerText());
      await api("/settings", { method: "PATCH", data: { compress_preset: "smaller" } });
      await preview().getByRole("button", { name: "Apply these 1 change" }).click();
      await preview().waitFor({ state: "detached" });
      job = await until(async () => {
        const j = (await api("/compress/jobs?kind=video&limit=1")).items[0];
        return j && j.name === MP4 && j.status === "done" ? j : null;
      }, 90000);
      await queueIdle();
    } finally {
      page.off("request", onReq);
      await api("/settings", { method: "PATCH", data: { compress_preset: "transparent" } });
    }
    const errs = await page.locator(".cmp-main .error, [role=dialog] .error").count();
    const apply = sent[sent.length - 1];
    const same = sent.length === 3 && sent.every((x) => x.body.preset === "balanced" && x.body.codec === "hevc") && /preview=false&preview_token=/.test(apply.url);
    const ok = /\(quality: Balanced\)/.test(q) && /Smaller/.test(picked) && same && job && job.preset === "balanced" && errs === 0;
    return [ok, `sent ${sent.map((x) => `${x.body.preset}/${x.body.codec}`).join(", ")}; picked meanwhile "${picked.slice(0, 7)}"; job preset ${job && job.preset}; errors shown ${errs}`];
  });

  await check("9.24", "Purge now with an original the server refuses to clear (its compressed file was removed from the disk): the totals count it apart (held), the confirm and the Apply button count the others, the dialog lists it as 'Not deleted, stays in quarantine' with the reason; afterwards the totals say nothing can be cleared now and 1 other original waits, and Purge now is gone", async () => {
    if (!DATA) return [false, "needs DATA_DIR"];
    fs.unlinkSync(path.join(DATA, "lib", "Movies", W2.replace(/\.mkv$/, ""), W2));
    // The originals of 9.23's file and of Wait One can be cleared; Wait Two's can not.
    // Second review: reclaimable counts only what a purge clears now; Wait Two's is held.
    const before = await api("/compress/status");
    const can = before.totals.video.reclaimable_files;
    const heldBefore = before.totals.video.held_files;
    const total = can + heldBefore;
    const originals = (n) => `${n} ${n === 1 ? "original" : "originals"}`;
    const changes = (n) => `${n} ${n === 1 ? "change" : "changes"}`;
    if (can < 1 || heldBefore !== 1) return [false, `reclaimable ${can}, held ${heldBefore}`];
    const card = page.locator(".cmp-card", { has: page.locator("#h-totals") });
    await card.getByRole("button", { name: "Purge now" }).click();
    await confirm().waitFor();
    const q = flat(await confirm().innerText());
    await shot("purge-refused-confirm-1280");
    await confirm().getByRole("button", { name: `Delete ${originals(can)}`, exact: true }).click();
    await preview().waitFor();
    const p = flat(await preview().innerText());
    const kept = flat(await preview().locator(".op-refused").innerText());
    const deleted = flat(await preview().locator("section[aria-label='Delete permanently']").innerText());
    await shot("purge-refused-preview-1280");
    await preview().getByRole("button", { name: `Apply these ${changes(can)}`, exact: true }).click();
    await card.locator(".note", { hasText: new RegExp(`Deleted ${originals(can)} from quarantine`) }).waitFor();
    await page.waitForFunction(() => /Nothing that can be cleared now\./.test(document.getElementById("h-totals")?.parentElement?.textContent || ""));
    const none = flat(await card.locator(".cmp-totals").innerText());
    const buttons = await card.getByRole("button", { name: "Purge now" }).count();
    const after = (await api("/compress/status")).totals.video;
    const dialogs = (await confirm().count()) + (await preview().count());
    await shot("purge-none-1280");
    const okConfirm = new RegExp(`^Delete ${originals(can)} from quarantine \\([\\d.]+ [KMG]B\\)\\?`).test(q)
      && /1 other original is not deleted\. The compressed file that replaced it is gone, so the original stays in quarantine \(restore it from History\)\./.test(q);
    const okPrev = new RegExp(`Preview: ${changes(can)}`).test(p) && new RegExp(`^Delete permanently \\(${can}\\)`).test(deleted) && !deleted.includes("Wait Two")
      && /^Not deleted, stays in quarantine \(1\)/.test(kept) && kept.includes("Wait Two (2002).mkv") && /The compressed file that replaced it is gone/.test(kept);
    const okNone = /Nothing that can be cleared now\. 1 other original waits in quarantine \([\d.]+ [KMG]?B\) and is not cleared: its file was not finished, or the new file is gone or changed\. Restore from History\./.test(none)
      && buttons === 0 && after.reclaimable_files === 0 && after.held_files === 1 && dialogs === 0;
    return [okConfirm && okPrev && okNone, `in quarantine ${total}; confirm ${okConfirm}: ${q.slice(0, 50)}; preview ${okPrev}: ${kept.slice(0, 60)}; then: ${none.replace(/^.*Reclaimable/, "").slice(0, 170)}; Purge now buttons ${buttons}`];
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
      await page.locator(`#change-${w2Job.change_id}`).click();
      const op = page.locator("#change-pane .change-op.held");
      await op.waitFor();
      li = flat(await op.innerText());
      others = await page.locator("#change-pane .change-op:not(.held)").count();
      await shot("history-held-1280");
      await op.getByRole("button", { name: "Restore this file" }).click();
      q = flat(await op.locator("[role=alertdialog]").innerText());
      await op.locator("[role=alertdialog]").getByRole("button", { name: "Cancel" }).click();
      const phone = await ctx.newPage();
      await phone.setViewportSize({ width: 390, height: 844 });
      await phone.route(pattern, async (route) => {
        const res = await route.fetch();
        const body = await res.json();
        for (const o of body.ops) if (o.op === "swap_in" && o.dst.endsWith(W2)) { o.status = "undone"; o.can_revert = false; o.action = null; }
        await route.fulfill({ response: res, json: body }).catch(() => {});
      });
      await phone.goto(`${BASE}/history?kind=compress`);
      await phone.locator(`#change-${w2Job.change_id}`).click();
      await phone.locator("#change-pane .change-op.held").waitFor();
      await phone.locator("#change-pane .change-op.held").scrollIntoViewIfNeeded();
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

  await check("9.26", "Compress table (route-level mock of GET /compress/candidates: Wait Two's job says failed with the original in quarantine): the row says 'Not done' and 'Original is safe in quarantine' (both whole, not cut), Restore asks with the server's reason, and the real Restore brings the original back to the disk", async () => {
    if (!DATA || !w2Job) return [false, "needs DATA_DIR and item 9.25"];
    const file = path.join(DATA, "lib", "Movies", W2.replace(/\.mkv$/, ""), W2);
    const pattern = "**/api/v1/compress/candidates*";
    const answer = async (route) => {
      const res = await route.fetch();
      const body = await res.json();
      for (const it of body.items || []) {
        if (it.job && it.job.id === w2Job.id && it.job.original === "quarantined") {
          Object.assign(it, { state: "failed", reason_code: "failed_before", reason: PARTLY });
          Object.assign(it.job, { status: "failed", error: PARTLY, saved_bytes: null, saved_pct: null });
        }
      }
      await route.fulfill({ response: res, json: body });
    };
    const mock = (route) => answer(route).catch(() => {});  // a page that has left does not wait for its answer
    const seen = [];
    const whole = [];
    // neither the line under the name nor the state word is cut off
    const uncut = (el) => [...el.querySelectorAll(".sub, .cmp-line, .chip")].every((x) => x.scrollWidth <= x.clientWidth + 1);
    let q = "";
    let p = "";
    try {
      const phone = await ctx.newPage();
      await phone.setViewportSize({ width: 390, height: 844 });
      await phone.route(pattern, mock);
      await phone.goto(`${BASE}/compress`);
      await phone.locator(".cmp-filters").getByRole("button", { name: "All", exact: true }).click();
      await phone.locator(".cmp-row", { hasText: W2 }).scrollIntoViewIfNeeded();
      seen.push("390: " + flat(await phone.locator(".cmp-row", { hasText: W2 }).innerText()));
      whole.push(await phone.locator(".cmp-row", { hasText: W2 }).evaluate(uncut));
      const fits = await phone.locator(".cmp-row", { hasText: W2 }).evaluate((el) => {
        const b = el.querySelector(".cmp-restore").getBoundingClientRect();
        return b.height >= 43.5 && b.right <= window.innerWidth && document.documentElement.scrollWidth <= document.documentElement.clientWidth;
      });
      seen.push(`button fits ${fits}`);
      await shot("held-390", phone);
      await phone.close();
      await page.route(pattern, mock);
      await page.goto(`${BASE}/compress`);
      await filter("All", W2);
      const r = flat(await row(W2).innerText());
      seen.unshift("1280: " + r);
      whole.push(await row(W2).evaluate(uncut));
      await shot("held-1280");
      await row(W2).getByRole("button", { name: `Restore the original of ${W2}` }).click();
      await confirm().waitFor();
      q = flat(await confirm().innerText());
      await shot("held-confirm-1280");
      await confirm().getByRole("button", { name: "Restore the original" }).click();
      await preview().waitFor();
      p = flat(await preview().innerText());
      await preview().getByRole("button", { name: /^Apply these \d changes?$/ }).click();
      await page.locator(".cmp-main .note", { hasText: `Restored the original of ${W2}.` }).waitFor();
    } finally {
      await page.unroute(pattern);
    }
    const back = fs.existsSync(file);
    const job = (await api("/compress/jobs?kind=video&limit=50")).items.find((j) => j.id === w2Job.id);
    const okRow = seen.slice(0, 2).every((t) => /Not done/.test(t) && /Original is safe in quarantine/.test(t) && /Restore/.test(t)) && whole.every(Boolean) && /fits true/.test(seen[2]);
    const okAsk = q.includes(`Restore the original of ${W2}?`)
      && /This file was not finished, and its original is not lost: it is whole in quarantine\. Restore moves it back to where it was\. Nothing is overwritten\./.test(q)
      && q.includes(`What happened: ${PARTLY}`);
    const ok = okRow && okAsk && /Restore \(1\)/.test(p) && back && fs.statSync(file).size === w2Job.src_bytes && job.status === "restored" && errors.length === 0;
    return [ok, `${seen.join(" | ").slice(0, 230)}; asks ${okAsk}; on disk again ${back}; job ${job.status}; script errors: ${errors.join("; ") || "none"}`];
  });

  // ---- polish: buttons inline, borders complete (UI_SPEC §5; tools/ui_polish.cjs) ----
  const WIDTHS = [1280, 800, 390];
  const openTab = async (q, f) => {
    await page.goto(`${BASE}/compress${q}`);
    await page.waitForSelector(".cmp-strip");
    await page.locator(".cmp-filters").getByRole("button", { name: f, exact: true }).click();
    await page.waitForSelector(".cmp-row");
  };
  const states = [
    { name: "Compress, Videos, All", go: () => openTab("", "All") },
    { name: "Compress, Videos, Skipped", go: () => openTab("", "Skipped") },
    { name: "Compress, Images, All", go: () => openTab("?tab=images", "All") },
    { name: "Compress, a question (Restore, or Compress)", go: async () => {
      // Whichever the data left by the items above offers: a Done row's Restore, or a Ready row.
      await openTab("", "All");
      const restore = page.locator(".cmp-row .cmp-restore");
      const box = page.locator(".cmp-row .cmp-check input:not(:disabled)");
      if (await restore.count()) await restore.first().click();
      else if (await box.count()) { await box.first().click(); await page.locator(".cmp-bar").getByRole("button", { name: "Compress", exact: true }).click(); }
      else return;
      await confirm().waitFor();
    } },
    { name: "Compress, Purge now or the totals", go: async () => {
      await page.goto(`${BASE}/compress`);
      await page.waitForSelector(".cmp-totals");
      const purge = page.getByRole("button", { name: "Purge now" });
      if (await purge.count() && await purge.isEnabled()) { await purge.click(); await page.waitForTimeout(500); }
    } },
    { name: "History, a compress change selected", go: async () => {
      await page.goto(`${BASE}/history?kind=compress`);
      await page.waitForSelector(".change-row");
      await page.locator(".change-main").first().click();
      await page.waitForSelector(".change-op");
    } },
    { name: "Settings, Compress card", go: async () => { await page.goto(`${BASE}/settings#compress`); await page.waitForSelector("#h-compress, .mm-card"); await page.waitForSelector("text=Used first"); } },
  ];
  let swept = { found: ["error: the sweep did not run"], seen: 0 };
  try { swept = await polish.sweep(page, WIDTHS, states); } catch (e) { swept.found.push(`error: ${String(e.message || e).split("\n")[0]}`); }
  const screens = `${swept.seen} screens and states at ${WIDTHS.join(", ")} px`;
  await check("9.27", "Compress: every button's label (tabs, filter chips, Scan, Test, Compress, Restore, dialog buttons) is one line, centred and not clipped, and controls on one row share top and height (1280, 800 and 390 px)", async () => {
    const d = polish.pick(swept.found, polish.INLINE.concat(polish.ROWS));
    return [d.length === 0 && swept.seen === states.length * WIDTHS.length, polish.say(d, screens)];
  });
  await check("9.28", "Compress: borders are complete (boxed controls and cards have four sides, nothing cut by a clipping box, no square corner over a rounded one, no doubled line) and focus rings show on all four sides, at 1280 and 390 px (pixels read back; rows and Restore included)", async () => {
    const d = polish.pick(swept.found, polish.BORDERS);
    const counted = [];
    for (const width of [1280, 390]) {
      await page.setViewportSize({ width, height: 900 });
      await openTab("", "All");
      d.push(...(await polish.focusRings(page, { max: 30, counted, scope: ".compress" })).map((x) => `${x} @ ${width}`));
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
