#!/usr/bin/env node
/* Phase 8 UI checklist (UI_SPEC v2 §2 header switch, §8 History, the shared preview
 * dialog), driven in Chromium against a live mediaMaster server.
 *
 *   node tools/ui_history.cjs BASE_URL USERNAME PASSWORD
 *
 * The server must hold what tools/check_phase8.sh sets up: files planned with preview mode
 * on (nothing sorted yet), the fixture duplicates approved, deletions allowed, no change
 * recorded yet. Prints one "PASS  ui …" / "FAIL  ui …" line per item. Exit 0 when all pass,
 * 1 when any fails, 3 when Playwright or Chromium is missing (the caller prints SKIP).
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
  const api = async (path, init) => (await page.request.fetch(`${BASE}/api/v1${path}`, init)).json();
  const check = async (id, title, fn) => {
    try {
      const r = await fn();
      const [ok, detail] = Array.isArray(r) ? r : [!!r, ""];
      report(id, title, ok, detail);
    } catch (e) {
      report(id, title, false, String(e.message || e).split("\n")[0].slice(0, 160));
    }
  };
  const dialog = () => page.getByRole("dialog");
  const SHOTS = process.env.MM_SHOTS;  // debug: a folder to save screenshots in
  const shot = async (name, p = page) => { if (SHOTS) await p.screenshot({ path: `${SHOTS}/${name}.png`, fullPage: false }); };

  await page.goto(`${BASE}/login`);
  await page.getByLabel("Username").fill(USER);
  await page.getByLabel("Password").fill(PASS);
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.waitForSelector(".app-header");

  await check("8.1", "History empty state says what will show up there", async () => {
    await page.goto(`${BASE}/history`);
    const t = await page.locator(".empty").innerText();
    return [/Nothing has changed yet\. Sorted files and removed duplicates will show up here\./.test(t), t];
  });

  await check("8.2", "header switch 'Preview mode' (On) with the pill on Browse, History and Settings", async () => {
    const seen = [];
    for (const path of ["/", "/history", "/settings"]) {
      await page.goto(`${BASE}${path}`);
      const sw = page.getByRole("switch", { name: "Preview mode" });
      await sw.waitFor();
      const on = await sw.getAttribute("aria-checked");
      const pill = await page.locator(".preview-pill").innerText();
      seen.push(`${path}:${on}`);
      if (on !== "true" || !/Preview mode: nothing moves until you say so/.test(pill)) return [false, seen.join(" ")];
    }
    return [true, seen.join(" ")];
  });

  await check("8.3", "turning it off asks inline; Keep it on leaves it on; Turn off saves at once and other tabs follow over SSE", async () => {
    await page.goto(`${BASE}/history`);
    const other = await ctx.newPage();
    await other.goto(`${BASE}/`);
    const sw2 = other.getByRole("switch", { name: "Preview mode" });
    await sw2.waitFor();
    await page.getByRole("switch", { name: "Preview mode" }).click();
    const ask = await page.locator('[role="alertdialog"]').innerText();
    const asked = /Turn off preview mode\? Sorting and deletions will change files on disk\./.test(ask);
    await page.getByRole("button", { name: "Keep it on" }).click();
    const still = (await api("/settings")).dry_run === true;
    await page.getByRole("switch", { name: "Preview mode" }).click();
    await page.getByRole("button", { name: "Turn off" }).click();
    await page.waitForFunction(async () => (await (await fetch("/api/v1/settings")).json()).dry_run === false);
    await other.waitForFunction(() => document.querySelector('[role="switch"]')?.getAttribute("aria-checked") === "false");
    // Turning it back on needs no question.
    await page.getByRole("switch", { name: "Preview mode" }).click();
    await page.waitForFunction(async () => (await (await fetch("/api/v1/settings")).json()).dry_run === true);
    await other.waitForFunction(() => document.querySelector('[role="switch"]')?.getAttribute("aria-checked") === "true");
    await other.close();
    return [asked && still, "asked, kept, off in both tabs, back on in both tabs"];
  });

  let sortedId = null;
  await check("8.4", "Sort this file in preview mode: dialog 'Preview: 1 change' grouped by kind; Close changes nothing; Apply sorts it and preview mode stays on", async () => {
    await page.goto(`${BASE}/?view=left`);
    const row = page.locator(".file-row").first();
    await row.click();
    await page.getByRole("button", { name: "Sort this file" }).click();
    await dialog().waitFor();
    const title = await page.locator("#preview-title").innerText();
    const groups = await dialog().locator("h3").allInnerTexts();
    const before = (await api("/summary")).sorted;
    await dialog().getByRole("button", { name: "Close", exact: true }).click();
    await dialog().waitFor({ state: "detached" });
    const same = (await api("/summary")).sorted === before && (await api("/history")).total === 0;
    await page.getByRole("button", { name: "Sort this file" }).click();
    await dialog().waitFor();
    await shot("dialog-sort");
    await page.getByRole("button", { name: /^Apply these 1 change$/ }).click();
    await dialog().waitFor({ state: "detached" });
    await page.waitForFunction(async (n) => (await (await fetch("/api/v1/summary")).json()).sorted > n, before);
    const h = await api("/history");
    sortedId = h.items[0]?.id;
    const stillOn = (await api("/settings")).dry_run === true;
    return [title === "Preview: 1 change" && groups.some((g) => /^(Move|Link|Copy) \(1\)$/.test(g)) && same && h.total === 1 && stillOn,
      `${title}; ${groups.join(", ")}; recorded ${h.items[0]?.title}`];
  });

  await check("8.4b", "keyboard: Enter on a Ready row runs Sort this file, which opens the same preview dialog", async () => {
    await page.goto(`${BASE}/?view=left`);
    await page.locator(".file-row").first().click();
    await page.waitForSelector("#mm-primary-action");
    await page.locator('.file-row[aria-pressed="true"]').focus();
    await page.keyboard.press("Enter");
    await page.waitForTimeout(1500);
    const n = await dialog().count();
    const err = await page.locator(".preview .error").allInnerTexts();
    if (n) await dialog().getByRole("button", { name: "Close", exact: true }).click();
    return [n === 1, `dialogs ${n}; ${err.join(" ")}`];
  });

  await check("8.5", "Sort all N ready: confirm, then one preview listing every file; Close leaves them", async () => {
    await page.goto(`${BASE}/?view=left`);
    const s = await api("/summary");
    await page.getByRole("button", { name: /Sort all \d+ ready files/ }).click();
    await page.getByRole("button", { name: new RegExp(`^Sort ${s.ready} files$`) }).click();
    await dialog().waitFor();
    const title = await page.locator("#preview-title").innerText();
    await dialog().getByRole("button", { name: "Close", exact: true }).click();
    const after = await api("/summary");
    return [/^Preview: \d+ changes?$/.test(title) && after.sorted === s.sorted, `${title} for ${s.ready} ready files`];
  });

  await check("8.6", "approving a duplicate deletion previews (Quarantine group), Apply moves the copies to quarantine", async () => {
    await page.goto(`${BASE}/?view=duplicates`);
    await page.getByRole("button", { name: /Preview removing \d+ approved/ }).click();
    await page.getByRole("button", { name: "Check and list" }).click();
    await dialog().waitFor();
    const groups = await dialog().locator("h3").allInnerTexts();
    await shot("dialog-dup");
    const n = Number((await page.locator("#preview-title").innerText()).match(/\d+/)[0]);
    await page.getByRole("button", { name: /^Apply these \d+ changes?$/ }).click();
    await dialog().waitFor({ state: "detached" });
    await page.waitForFunction(async () => (await (await fetch("/api/v1/quarantine/summary")).json()).files > 0);
    const q = await api("/quarantine/summary");
    return [groups.some((g) => /^Quarantine \(\d+\)$/.test(g)) && q.files > 0, `${groups.join(", ")}; ${n} changes; ${q.files} in quarantine`];
  });

  await check("8.7", "History: rows newest first with title, relative time (exact on hover), trigger chip, counts, status chip and Revert / Restore", async () => {
    await page.goto(`${BASE}/history`);
    await page.waitForSelector(".change-row");
    const rows = await page.locator(".change-row").allInnerTexts();
    const first = rows[0] ?? "";
    const tip = await page.locator(".change-row .sub span[title]").first().getAttribute("title");
    const ok = rows.length >= 2 && /quarantine/i.test(first) && /You/.test(first) && /Done/.test(first) && /Restore/.test(first)
      && rows.some((r) => /Sorted 1 file/.test(r) && /Revert/.test(r)) && !!tip && /just now|minute/.test(first);
    return [ok, first.replace(/\n/g, " | ").slice(0, 140)];
  });

  await check("8.8", "banner: 'You can revert your last 10 changes. Removed duplicates wait in quarantine until then.' with file count, size and folder", async () => {
    const t = await page.locator(".history-banner").innerText();
    const q = await api("/quarantine/summary");
    return [/You can revert your last 10 changes\. Removed duplicates wait in quarantine until then\./.test(t)
      && t.includes(`In quarantine: ${q.files} files`) && /\.mediamaster-trash/.test(t), t.split("\n")[1]?.slice(0, 120)];
  });

  await check("8.9", "expanding a change lists its files: name, From → To (cut in the middle, full path on hover), size, result, per-file action", async () => {
    await page.locator(".change-row", { hasText: "Sorted 1 file" }).locator(".change-main").click();
    await page.waitForSelector(".change-op");
    const op = page.locator(".change-op").filter({ has: page.getByRole("button", { name: "Put this file back" }) }).first();
    const text = await op.innerText();
    const tips = await op.locator(".op-path span[title]").count();
    await shot("history-expanded");
    return [/→/.test(text) && tips >= 2 && /Done/.test(text), text.replace(/\n/g, " | ").slice(0, 140)];
  });

  await check("8.10", "Revert: confirm says what and how many, then the preview ('Put back'), then the result summary; the file is back", async () => {
    const id = sortedId;
    const detail = await api(`/history/${id}`);
    const main = detail.ops.find((o) => ["move", "hardlink", "copy", "symlink"].includes(o.op));
    await page.locator(".change-pane").getByRole("button", { name: "Revert", exact: true }).click();
    const conf = await page.locator('.change-pane [role="alertdialog"]').innerText();
    await page.locator(".change-pane").getByRole("button", { name: /^Revert 1 file$/ }).click();
    await dialog().waitFor();
    const groups = await dialog().locator("h3").allInnerTexts();
    await page.getByRole("button", { name: /^Apply these 1 change$/ }).click();
    await dialog().waitFor({ state: "detached" });
    await page.waitForSelector('.change-pane [role="status"]');
    const res = await page.locator('.change-pane [role="status"]').innerText();
    const f = await api(`/files/${main.file_id}`);
    return [/Put 1 file back/.test(conf) && groups.includes("Put back (1)") && /put back 1/.test(res) && f.where_now === main.src,
      `${conf.slice(0, 60)}… | ${res.replace(/\n/g, " ")}`];
  });

  await check("8.11", "Restore from quarantine through History: the removed copies are back where they were", async () => {
    await page.goto(`${BASE}/history`);
    await page.locator(".change-row", { hasText: /to quarantine/ }).first().locator(".change-main").click();
    await page.locator(".change-pane").getByRole("button", { name: "Restore", exact: true }).click();
    const conf = await page.locator('.change-pane [role="alertdialog"]').innerText();
    await page.locator(".change-pane").getByRole("button", { name: /^Restore \d+ files?$/ }).click();
    await dialog().waitFor();
    const groups = await dialog().locator("h3").allInnerTexts();
    await page.getByRole("button", { name: /^Apply these \d+ changes?$/ }).click();
    await dialog().waitFor({ state: "detached" });
    await page.waitForSelector('.change-pane [role="status"]');
    const res = await page.locator('.change-pane [role="status"]').innerText();
    return [/from quarantine/.test(conf) && groups.some((g) => /^Restore \(\d+\)$/.test(g)) && /restored [1-9]/.test(res), res.replace(/\n/g, " ")];
  });

  await check("8.12", "filters: kind, 'Can be reverted', search by file name; reverted and too-old rows read-only with their status word", async () => {
    await page.goto(`${BASE}/history`);
    await page.waitForSelector(".change-row");
    const all = await page.locator(".change-row").count();
    const settle = async (url) => {
      await page.waitForResponse((r) => r.url().includes("/api/v1/history?") && r.url().includes(url));
      await page.waitForTimeout(150);
    };
    let wait = settle("kind=sort");
    await page.getByLabel("Kind of change").selectOption("sort");
    await wait;
    const sorts = await page.locator(".change-row").allInnerTexts();
    wait = settle("revertible=true");
    await page.getByLabel("Kind of change").selectOption("");
    await page.getByLabel("Can be reverted").check();
    await wait;
    const rev = await page.locator(".change-row").allInnerTexts();
    await page.getByLabel("Can be reverted").uncheck();
    await page.getByPlaceholder("Search by file name or path").fill("zzzz-no-such-file");
    await page.waitForSelector(".empty");
    const empty = await page.locator(".empty").innerText();
    await page.getByPlaceholder("Search by file name or path").fill("");
    const reverted = sorts.find((r) => /Sorted 1 file/.test(r)) ?? "";
    return [sorts.length >= 1 && sorts.every((r) => /Sorted|sort/i.test(r)) && /Reverted/.test(reverted) && !/\bRevert\b(?!ed)/.test(reverted)
      && rev.every((r) => /Revert|Restore/.test(r)) && /No change matches these filters/.test(empty),
      `${sorts.length} sort rows, ${rev.length} revertible`];
  });

  await check("8.13", "/activity redirects to /history; Settings Activity card links to History; sidebar has a History button", async () => {
    await page.goto(`${BASE}/activity`);
    await page.waitForURL(/\/history$/);
    await page.goto(`${BASE}/settings`);
    const card = await page.locator(".mm-card", { has: page.locator("h2", { hasText: "Activity" }) }).innerText();
    const link = await page.locator(".mm-card", { has: page.locator("h2", { hasText: "Activity" }) }).getByRole("link", { name: "History page" }).count();
    const adv = await page.locator(".mm-card", { has: page.locator("h2", { hasText: "Advanced" }) }).innerText();
    await page.goto(`${BASE}/`);
    await page.waitForSelector(".sidebar .side-history");
    const side = await page.locator(".sidebar").getByRole("link", { name: /History/ }).count();
    const hdr = await page.locator(".app-header").getByRole("link", { name: "History" }).count();
    const parts = { card: /All changes are on the History page/.test(card), link: link === 1, side: side === 1, hdr: hdr === 1,
      keep: /How many recent changes you can undo/.test(adv), quarantine: /Removed duplicates go to quarantine first, so you can restore them\./.test(adv),
      noTrash: !/\btrash\b/i.test(adv.replace(/\.mediamaster-trash/g, "")) };
    const bad = Object.entries(parts).filter(([, v]) => !v).map(([k]) => k);
    return [bad.length === 0, bad.length ? `missing: ${bad.join(", ")}` : "redirect, card link, sidebar, header, Advanced wording"];
  });

  await check("8.14", "switching quarantine off asks first: 'Deletions will be permanent and can't be restored from History.'", async () => {
    await page.goto(`${BASE}/settings`);
    await page.getByRole("button", { name: "Quarantine", exact: true }).click();
    const t = await page.locator('[role="alertdialog"][aria-label="Switch quarantine off"]').innerText();
    await page.getByRole("button", { name: "Keep it on" }).click();
    return [/Deletions will be permanent and can't be restored from History\./.test(t), t.split("\n")[0]];
  });

  await check("8.15", "History controls are at least 44 px high and keyboard reachable (Tab to a row, arrows move the selection)", async () => {
    await page.goto(`${BASE}/history`);
    await page.waitForSelector(".change-row");
    const small = await page.evaluate(() => [...document.querySelectorAll(".history button, .history select, .history .search, .history .check-filter, .app-header button, .app-header a")]
      .filter((el) => el.offsetParent !== null).map((el) => [el.textContent.trim() || el.getAttribute("aria-label") || el.tagName, el.getBoundingClientRect().height])
      .filter(([, h]) => h < 44));
    await page.locator(".change-main").first().focus();
    const id0 = await page.evaluate(() => document.activeElement?.id);
    await page.keyboard.press("ArrowDown");
    await page.waitForFunction((i) => document.activeElement?.id && document.activeElement.id !== i, id0);
    const id1 = await page.evaluate(() => document.activeElement?.id);
    return [small.length === 0 && id0 !== id1, small.length ? JSON.stringify(small.slice(0, 4)) : `${id0} → ${id1}`];
  });

  await check("8.16", "phone width 390 px: History has no sideways scroll", async () => {
    const phone = await browser.newPage({ viewport: { width: 390, height: 800 } });
    await phone.context().addCookies(await ctx.cookies());
    await phone.goto(`${BASE}/history`);
    await phone.waitForSelector(".change-row");
    const w = await phone.evaluate(() => document.documentElement.scrollWidth);
    await shot("history-phone", phone);
    await phone.goto(`${BASE}/`);
    await phone.waitForSelector(".app-header");
    await shot("browse-phone", phone);
    await phone.close();
    return [w <= 390, `${w} px wide`];
  });

  // ---- polish: buttons inline, borders complete (UI_SPEC §5; tools/ui_polish.cjs) ----
  const WIDTHS = [1280, 800, 390];
  const selectChange = async () => {
    await page.goto(`${BASE}/history`);
    await page.waitForSelector(".change-row");
    await page.locator(".change-main").first().click();
    await page.waitForSelector(".change-pane h2");
    await page.waitForSelector(".change-op");
  };
  const states = [
    { name: "History, a change selected", go: selectChange, after: async (pg, add) => {
      add(await polish.separator(pg, ".history-list", ".change-pane"));
      const miss = await polish.selectedRing(pg, ".change-row.selected");
      if (miss.length) add(`ring: the selected change's ring does not show on the ${miss.join(", ")}`);
    } },
    { name: "History, Compress filter (empty)", go: async () => { await page.goto(`${BASE}/history?kind=compress`); await page.waitForSelector(".history .empty"); } },
    { name: "History, clearing quarantine", go: async () => {
      await page.goto(`${BASE}/history`);
      await page.waitForSelector(".change-row");
      await page.getByRole("button", { name: "Clear old files from quarantine" }).click();
      await page.waitForTimeout(400);
    } },
  ];
  let swept = { found: ["error: the sweep did not run"], seen: 0 };
  try { swept = await polish.sweep(page, WIDTHS, states); } catch (e) { swept.found.push(`error: ${String(e.message || e).split("\n")[0]}`); }
  const screens = `${swept.seen} screens and states at ${WIDTHS.join(", ")} px`;
  await check("8.17", "History: every button's label is one line, centred and not clipped, and controls on one row share top and height (1280, 800 and 390 px)", async () => {
    const d = polish.pick(swept.found, polish.INLINE.concat(polish.ROWS));
    return [d.length === 0 && swept.seen === states.length * WIDTHS.length, polish.say(d, screens)];
  });
  await check("8.18", "History: borders are complete: boxed controls have four sides, nothing is cut or doubled, the line between list and pane is where they meet, and the selected change's ring shows on all four sides (pixels read back)", async () => {
    const d = polish.pick(swept.found, polish.BORDERS);
    return [d.length === 0, polish.say(d, screens)];
  });
  await check("8.19", "History: focus rings show on all four sides (pixels read back; one control of each kind, the rows included)", async () => {
    await selectChange();
    const counted = [];
    const bad = await polish.focusRings(page, { max: 30, counted });
    return [bad.length === 0 && counted[0] >= 8, polish.say(bad, `${counted[0]} controls focused`)];
  });

  await browser.close();
  process.exit(results.every(Boolean) ? 0 : 1);
}

main().catch((e) => {
  console.log(`FAIL  ui run (${String(e.message || e).split("\n")[0]})`);
  process.exit(1);
});
