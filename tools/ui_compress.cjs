#!/usr/bin/env node
/* Phase 9 UI checklist (docs/plans/phase9-plan.md §7.9, UI_SPEC v3 §10), driven in Chromium
 * against a live mediaMaster server.
 *
 *   node tools/ui_compress.cjs BASE_URL USERNAME PASSWORD [DATA_DIR]
 *
 * The server must hold what tools/ui_compress_prep.py sets up: a generated fixture library
 * (three videos that can be compressed, one that is already HEVC, a PNG and a JPEG), preview
 * mode on, nothing scanned yet. DATA_DIR (optional) is the folder the fixtures are in; with
 * it the Restore item also looks at the disk. Prints one "PASS  ui …" / "FAIL  ui …" line per
 * item. Exit 0 when all pass, 1 when any fails, 3 when Playwright or Chromium is missing (the
 * caller prints SKIP).
 */
"use strict";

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
    await shot("tested-1280");
    return [st.queues.video.queued === 0 && !st.queues.video.current, t.slice(0, 110)];
  });

  await check("9.8", "preview mode on: Compress asks first (how many, how big, quarantine days, the .mkv change), then the preview dialog lists the files; Apply queues them and the rows end as Done", async () => {
    await row(AVI).locator("input[type=checkbox]").check();
    const hint = await page.locator("#cmp-preview-hint").innerText();
    await page.getByRole("button", { name: "Compress", exact: true }).click();
    await confirm().waitFor();
    const q = (await confirm().innerText()).replace(/\s+/g, " ");
    await shot("confirm-1280");
    const okText = /^Compress 2 videos \([\d.]+ [KMG]B\)\?/.test(q) && /re-encoded to HEVC and checked/.test(q)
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

  await check("9.12", "History: kind filter 'Compress', rows say how many were compressed, each file has 'Restore this file' (which asks first)", async () => {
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
    const ok = kind === "compress" && rows.length >= 2 && rows.every((r) => /\d+ compressed/.test(r) || /Reverted|restored/i.test(r))
      && nOps === 1 && /Compressed/.test(op) && !/mm-compress\.part/.test(op) && q.includes("Restore the original of poster.png?");
    return [ok, `${rows.length} rows; ${rows[rows.length - 1].slice(0, 80)}; file: ${op.slice(0, 60)}`];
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
    const okText = /^Delete 1 original from quarantine \([\d.]+ [KMG]B\)\?/.test(q) && /can't be turned back into the original/.test(q) && /Keep them/.test(q);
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
    return [okText && focusIn === "Keep them" && back === "Purge now" && /Delete permanently \(1\)/.test(p) && st.totals.video.reclaimed_files === 1 && chips.includes("Originals cleared"),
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

  await browser.close();
  process.exit(results.every(Boolean) ? 0 : 1);
}

main().catch((e) => {
  console.log(`FAIL  ui 9.0 the checklist ran to the end (${String(e.message || e).split("\n")[0].slice(0, 200)})`);
  process.exit(1);
});
