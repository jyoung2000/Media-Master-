#!/usr/bin/env node
/* Phase 8 UI checklist (UI_SPEC v4 §1 header, §2 Files menu, §4 Settings cards, §8 History,
 * §9 the preview dialog), driven in Chromium against a live mediaMaster server.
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
  // One line per item: the caller keeps only lines that start with PASS or FAIL.
  console.log(`${ok ? "PASS" : "FAIL"}  ui ${id} ${title}${detail ? ` (${String(detail).replace(/\s+/g, " ")})` : ""}`);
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
  // Series are group rows in the status views, closed until opened (UI_SPEC v4 §2.4): after each page load
  // the closed groups are opened, so the file rows the checks use are on the page.
  const origGoto = page.goto.bind(page);
  page.goto = async (u, o) => {
    const r = await origGoto(u, o);
    await page.waitForSelector(".frow, .hs-row, .empty", { timeout: 8000 }).catch(() => {});
    await page.waitForTimeout(300);
    for (let i = 0; i < 30; i++) {
      const chev = page.locator('.frow.group-row .group-chev[aria-expanded="false"]');
      if (!(await chev.count())) break;
      await chev.first().click().catch(() => {});
      await page.waitForTimeout(200);
    }
    return r;
  };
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
    const t = await page.locator(".hs-empty").innerText();
    return [/Nothing has changed yet\. Sorted files, renames and removed duplicates will show up here\./.test(t), t];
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
  // Files: the per-file actions are in the row's menu (right-click, or More actions on the row).
  const rowMenu = async (name) => {
    const row = page.locator('.frow[role="row"][data-key^="f:"]').first();
    await row.click({ button: "right" });
    await page.getByRole("menu").waitFor();
    await page.getByRole("menuitem", { name }).click();
  };

  await check("8.4", "Sort this file (the row's menu) in preview mode: dialog 'Preview: 1 change' grouped by kind; Close changes nothing; Apply sorts it and preview mode stays on", async () => {
    await page.goto(`${BASE}/?view=left`);
    const row = page.locator('.frow[role="row"][data-key^="f:"]').first();
    await row.click();
    await rowMenu("Sort this file");
    await dialog().waitFor();
    const title = await page.locator("#preview-title").innerText();
    const groups = await dialog().locator("h3").allInnerTexts();
    const before = (await api("/summary")).sorted;
    await dialog().getByRole("button", { name: "Close", exact: true }).click();
    await dialog().waitFor({ state: "detached" });
    const same = (await api("/summary")).sorted === before && (await api("/history")).total === 0;
    await rowMenu("Sort this file");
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

  await check("8.4b", "keyboard: Shift+F10 on a selected Ready row opens its menu; arrows reach Sort this file, Enter runs it and opens the same preview dialog", async () => {
    await page.goto(`${BASE}/?view=left`);
    // A Ready row: a copy waiting to be taken, or a duplicate copy, has no Sort action.
    await page.locator('.frow[role="row"][data-key^="f:"]', { hasText: "Ready" }).first().click();
    await page.keyboard.press("Shift+F10");
    await page.getByRole("menu").waitFor();
    let hit = false;
    for (let i = 0; i < 12 && !hit; i++) {
      const t = await page.evaluate(() => document.activeElement?.textContent?.trim() ?? "");
      if (t.startsWith("Sort this file")) hit = true;
      else await page.keyboard.press("ArrowDown");
    }
    if (hit) await page.keyboard.press("Enter");
    await dialog().waitFor({ timeout: 5000 }).catch(() => {});
    const n = await dialog().count();
    const err = await page.locator(".preview .error").allInnerTexts();
    if (n) await dialog().getByRole("button", { name: "Close", exact: true }).click();
    return [hit && n === 1, `menu reached by keys ${hit}; dialogs ${n}; ${err.join(" ")}`];
  });

  await check("8.5", "Sort all (a library heading's menu) of the ready files: confirm, then one preview listing every file; Close leaves them", async () => {
    await page.goto(`${BASE}/`);
    const s = await api("/summary");
    await page.locator(".lib-head").filter({ hasText: "Movies" }).click({ button: "right" });
    await page.getByRole("menu").waitFor();
    await page.getByRole("menuitem", { name: "Sort all", exact: true }).click();
    await page.locator('[role="alertdialog"]').getByRole("button", { name: "Sort", exact: true }).click();
    await dialog().waitFor();
    const title = await page.locator("#preview-title").innerText();
    await dialog().getByRole("button", { name: "Close", exact: true }).click();
    const after = await api("/summary");
    return [/^Preview: \d+ changes?$/.test(title) && after.sorted === s.sorted, `${title} for ${s.ready} ready files`];
  });

  await check("8.6", "approving a duplicate deletion previews (Quarantine group), Apply moves the copies to quarantine", async () => {
    await page.goto(`${BASE}/?view=duplicates`);
    await page.locator('.frow[role="row"][data-key^="f:"]').first().click({ button: "right" });
    await page.getByRole("menu").waitFor();
    await page.getByRole("menuitem", { name: "Remove the approved duplicates" }).click();
    await page.locator('[role="alertdialog"]').getByRole("button", { name: "Remove", exact: true }).click();
    await dialog().waitFor();
    const groups = await dialog().locator("h3").allInnerTexts();
    await shot("dialog-dup");
    const n = Number((await page.locator("#preview-title").innerText()).match(/\d+/)[0]);
    await page.getByRole("button", { name: /^Apply these \d+ changes?$/ }).click();
    await dialog().waitFor({ state: "detached" });
    let q = await api("/quarantine/summary");
    for (let i = 0; i < 60 && q.files === 0; i++) { await page.waitForTimeout(250); q = await api("/quarantine/summary"); }
    return [groups.some((g) => /^Quarantine \(\d+\)$/.test(g)) && q.files > 0, `${groups.join(", ")}; ${n} changes; ${q.files} in quarantine`];
  });

  await check("8.7", "History: rows newest first with title, relative time (exact on hover), trigger chip, counts, status chip and Revert / Restore", async () => {
    await page.goto(`${BASE}/history`);
    await page.waitForSelector(".hs-row");
    const rows = await page.locator(".hs-row").allInnerTexts();
    const first = rows[0] ?? "";
    const tip = await page.locator(".hs-row .hs-muted[title]").first().getAttribute("title");
    const ok = rows.length >= 2 && /quarantine/i.test(first) && /You/.test(first) && /Done/.test(first) && /Restore/.test(first)
      && rows.some((r) => /Sorted 1 file/.test(r) && /Revert/.test(r)) && !!tip && /just now|minute/.test(first);
    return [ok, first.replace(/\n/g, " | ").slice(0, 140)];
  });

  await check("8.8", "banner: 'You can revert your last 10 changes. Removed duplicates wait in quarantine until then.' with file count, size and folder", async () => {
    await page.goto(`${BASE}/history`);
    const t = await page.locator(".hs-banner").innerText();
    const q = await api("/quarantine/summary");
    return [/You can revert your last 10 changes\./.test(t)
      && t.includes(`In quarantine: ${q.files} ${q.files === 1 ? "file" : "files"}`) && /\.mediamaster-trash/.test(t), t.split("\n")[1]?.slice(0, 120)];
  });

  await check("8.9", "expanding a change lists its files: name, From → To (cut in the middle, full path on hover), size, result, per-file action", async () => {
    await page.locator(".hs-row", { hasText: "Sorted 1 file" }).locator(".hs-row-main").click();
    await page.waitForSelector(".hs-op");
    const op = page.locator(".hs-op").filter({ has: page.getByRole("button", { name: "Put this file back" }) }).first();
    const text = await op.innerText();
    const tips = await op.locator(".hs-op-path span[title]").count();
    await shot("history-expanded");
    return [/From/.test(text) && /To/.test(text) && tips >= 2 && /Done/.test(text), text.replace(/\n/g, " | ").slice(0, 140)];
  });

  await check("8.10", "Revert: confirm says what and how many, then the preview ('Put back'), then the result summary; the file is back", async () => {
    const id = sortedId;
    const detail = await api(`/history/${id}`);
    const main = detail.ops.find((o) => ["move", "hardlink", "copy", "symlink"].includes(o.op));
    await page.locator(".hs-pane").getByRole("button", { name: "Revert this change" }).click();
    const conf = await page.locator('[role="alertdialog"]').innerText();
    await page.locator('[role="alertdialog"]').getByRole("button", { name: "Revert", exact: true }).click();
    await dialog().waitFor();
    const groups = await dialog().locator("h3").allInnerTexts();
    await page.getByRole("button", { name: /^Apply these 1 change$/ }).click();
    await dialog().waitFor({ state: "detached" });
    await page.waitForFunction(() => /put back \d+, restored \d+, refused \d+\./.test(document.querySelector(".hs-status")?.textContent ?? ""), null, { timeout: 30000 }).catch(() => {}); // UI_SPEC v4 §8: the result summary
    const statusSeen = await page.locator(".hs-status").innerText().catch(() => "(no status line)");
    // The list refreshes after the job: wait for the row to read Reverted (it is not a tracked job state).
    // The original change's row shows the Reverted chip; the new "Reverted: ..." row carries the counts.
    const rowOf = (re) => page.evaluate((src) => [...document.querySelectorAll(".hs-row")].map((r) => r.innerText)
      .find((t) => new RegExp(src).test(t.trim())) ?? "", re.source);
    await page.waitForFunction(() => [...document.querySelectorAll(".hs-row")].some((r) => /^Sorted 1 file/.test(r.innerText.trim()) && /Reverted/.test(r.innerText)), null, { timeout: 10000 }).catch(() => {});
    const res = await page.locator(".hs-status").innerText();
    const orig = await rowOf(/^Sorted 1 file/);
    const counted = await rowOf(/^Reverted: Sorted 1 file/);
    const f = await api(`/files/${main.file_id}`);
    if (!/put back/.test(statusSeen)) return [false, `status line: ${statusSeen.replace(/\n/g, " | ").slice(0, 200)}`];
    return [/Revert this change/.test(conf) && groups.includes("Put back (1)") && /put back/.test(counted) && /Reverted/.test(orig) && f.where_now === main.src,
      `${conf.slice(0, 60)}… | ${res.replace(/\n/g, " ")} | original row: ${orig.replace(/\n/g, " | ").slice(0, 60)} | revert row: ${counted.replace(/\n/g, " | ").slice(0, 60)}`];
  });

  await check("8.11", "Restore from quarantine through History: the removed copies are back where they were", async () => {
    await page.goto(`${BASE}/history`);
    const before = (await api("/quarantine/summary")).files;
    await page.locator(".hs-row", { hasText: /to quarantine/ }).first().locator(".hs-row-main").click();
    await page.locator(".hs-pane").getByRole("button", { name: "Restore all of this change" }).click();
    const conf = await page.locator('[role="alertdialog"]').innerText();
    await page.locator('[role="alertdialog"]').getByRole("button", { name: "Restore", exact: true }).click();
    await dialog().waitFor();
    const groups = await dialog().locator("h3").allInnerTexts();
    await page.getByRole("button", { name: /^Apply these \d+ changes?$/ }).click();
    await dialog().waitFor({ state: "detached" });
    await page.waitForFunction(() => /put back \d+, restored \d+, refused \d+\./.test(document.querySelector(".hs-status")?.textContent ?? ""), null, { timeout: 30000 }).catch(() => {}); // UI_SPEC v4 §8: the result summary
    const statusSeen = await page.locator(".hs-status").innerText().catch(() => "(no status line)");
    const res = await page.locator(".hs-status").innerText();
    const after = (await api("/quarantine/summary")).files;
    if (!/put back/.test(statusSeen)) return [false, `status line: ${statusSeen.replace(/\n/g, " | ").slice(0, 200)}`];
    return [/wherever it is now/.test(conf) && groups.some((g) => /^Restore \(\d+\)$/.test(g)) && after < before, `${res.replace(/\n/g, " ")}; quarantine ${before} to ${after}`];
  });

  await check("8.12", "filters: kind, 'Can be reverted', search by file name; reverted and too-old rows read-only with their status word", async () => {
    await page.goto(`${BASE}/history`);
    await page.waitForSelector(".hs-row");
    // A missed response is a failure of this item when it is awaited (below), not an unhandled rejection
    // that ends the whole run while the next step is still going.
    const settle = (url) => {
      const p = page.waitForResponse((r) => r.url().includes("/api/v1/history?") && r.url().includes(url));
      const q = p.then(() => page.waitForTimeout(150));
      q.catch(() => {});
      return q;
    };
    let wait = settle("kind=sort");
    await page.getByLabel("Kind of change").selectOption("sort,undo");
    await wait;
    const sorts = await page.locator(".hs-row").allInnerTexts();
    wait = settle("revertible=true");
    await page.getByLabel("Kind of change").selectOption("");
    // the box is a visually hidden input behind a drawn box: a user clicks the label text
    const revBox = page.locator("label.hs-check", { hasText: "Can be reverted" });
    await revBox.click();
    await wait;
    const rev = await page.locator(".hs-row").allInnerTexts();
    await revBox.click();
    await page.getByPlaceholder("Search by file name or path").fill("zzzz-no-such-file");
    await page.getByRole("button", { name: "Search", exact: true }).click();
    await page.waitForSelector(".hs-empty");
    const empty = await page.locator(".hs-empty").innerText();
    await page.getByPlaceholder("Search by file name or path").fill("");
    await page.getByRole("button", { name: "Search", exact: true }).click();
    const reverted = sorts.find((r) => /^Sorted 1 file/.test(r.trim())) ?? "";
    return [sorts.length >= 1 && sorts.every((r) => /Sorted|sort/i.test(r)) && /Reverted/.test(reverted) && !/\bRevert\b(?!ed)/.test(reverted)
      && rev.every((r) => /Revert|Restore/.test(r)) && /No change matches these filters/.test(empty),
      `${sorts.length} sort rows, ${rev.length} revertible`];
  });

  await check("8.13", "/activity redirects to /history; Settings Activity card links to History; sidebar has a History button", async () => {
    await page.goto(`${BASE}/activity`);
    await page.waitForURL(/\/history$/);
    await page.goto(`${BASE}/settings`);
    // UI_SPEC v4 §4: the Activity card is gone; its words and its link are the History card and the header.
    const hist = await page.locator("#history").innerText();
    const quar = await page.locator("#quarantine").innerText();
    const adv = await page.locator(".mm-card", { has: page.locator("h2", { hasText: "Advanced" }) }).innerText();
    await page.goto(`${BASE}/`);
    await page.waitForSelector(".app-header");
    const hdr = await page.locator(".app-header").getByRole("link", { name: "History" }).count();
    const both = `${hist}\n${quar}`;
    const parts = { card: /listed on the History page/.test(hist), hdr: hdr === 1,
      keep: /How many recent changes you can undo/.test(hist), quarantine: /Removed duplicates go to quarantine first, so you can restore them\./.test(quar),
      noTrash: !/\btrash\b/i.test(both.replace(/\.mediamaster-trash/g, "")),
      advMoved: !/How many recent changes|Removed duplicates go to quarantine/.test(adv) };
    const bad = Object.entries(parts).filter(([, v]) => !v).map(([k]) => k);
    return [bad.length === 0, bad.length ? `missing: ${bad.join(", ")}` : "redirect, History card, Quarantine card, header link, Advanced without them"];
  });

  await check("8.14", "switching quarantine off asks first: 'Deletions will be permanent and can't be restored from History.'", async () => {
    await page.goto(`${BASE}/settings`);
    // the quarantine switch in the History card (a button.mm-switch labelled Quarantine)
    await page.locator("button.mm-switch[aria-label='Quarantine']").click();
    const t = await page.getByRole("alertdialog", { name: "Switch quarantine off?" }).innerText();
    await page.getByRole("button", { name: "Keep it on" }).click();
    return [/Deletions will be permanent and can't be restored from History\./.test(t), t.split("\n")[0]];
  });

  await check("8.15", "History controls are at least 44 px high and keyboard reachable (Tab to a row, arrows move the selection)", async () => {
    await page.goto(`${BASE}/history`);
    await page.waitForSelector(".hs-row");
    const small = await page.evaluate(() => [...document.querySelectorAll(".hs-page button, .hs-page select, .hs-page input, .hs-page .hs-check, .app-header button, .app-header a")]
      .filter((el) => el.offsetParent !== null && !el.classList.contains("sr-only")).map((el) => [el.textContent.trim() || el.getAttribute("aria-label") || el.tagName, el.getBoundingClientRect().height])
      .filter(([, h]) => h < 44));
    // Rows are reached by Tab; arrows should then move the selection to the next row (UI_SPEC v4 §8).
    const at = () => page.evaluate(() => [...document.querySelectorAll(".hs-row-main")].indexOf(document.activeElement));
    await page.locator(".hs-row-main").first().focus();
    const i0 = await at();
    await page.keyboard.press("ArrowDown");
    const i1 = await at();
    return [small.length === 0 && i0 === 0 && i1 === 1, `small controls: ${small.length ? JSON.stringify(small.slice(0, 4)) : "none"}; arrow down: row ${i0} → ${i1}`];
  });

  await check("8.16", "phone width 390 px: History has no sideways scroll", async () => {
    const phone = await browser.newPage({ viewport: { width: 390, height: 800 } });
    await phone.context().addCookies(await ctx.cookies());
    await phone.goto(`${BASE}/history`);
    await phone.waitForSelector(".hs-row");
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
    await page.waitForSelector(".hs-row");
    await page.locator(".hs-row-main").first().click();
    await page.waitForSelector(".hs-pane h2");
    await page.waitForSelector(".hs-op");
  };
  const states = [
    { name: "History, a change selected", go: selectChange, after: async (pg, add) => {
      add(await polish.separator(pg, ".hs-list-wrap", ".hs-pane"));
      const miss = await polish.selectedRing(pg, ".hs-row.selected");
      if (miss.length) add(`ring: the selected change's ring does not show on the ${miss.join(", ")}`);
    } },
    { name: "History, Compress filter (empty)", go: async () => { await page.goto(`${BASE}/history?kind=compress`); await page.waitForSelector(".hs-empty"); } },
    { name: "History, the banner's quarantine line", go: async () => {
      await page.goto(`${BASE}/history`);
      await page.waitForSelector(".hs-banner");
      await page.waitForTimeout(400);
    } },
  ];
  let swept = { found: ["error: the sweep did not run"], seen: 0 };
  try { swept = await polish.sweep(page, WIDTHS, states); } catch (e) { swept.found.push(`error: ${String(e.message || e).split("\n")[0]}`); }
  const screens = `${swept.seen} screens and states at ${WIDTHS.join(", ")} px`;
  await check("8.17", "History: every button's label is one line, centred and not clipped, and controls on one row share top and height (1280, 800 and 390 px)", async () => {
    // A history row's button holds its title and its "when, who, counts" line (UI_SPEC v4 §8): it is a row, as
    // ui_polish.cjs ROWLIKE treats the old `.change-main`, so its wrapped title is not a button label.
    const d = polish.pick(swept.found.filter((f) => !/hs-row-main/.test(f)), polish.INLINE.concat(polish.ROWS));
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
