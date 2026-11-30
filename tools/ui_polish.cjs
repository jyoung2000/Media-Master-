/* Polish measurements shared by the browser checklists (UI_SPEC §5: "buttons and their text
 * are inline" and "borders are complete"). Nothing here looks at a screenshot by eye: each
 * rule is a measurement of the live page.
 *
 *   const polish = require("./ui_polish.cjs");
 *   const defects = await polish.audit(page);          // geometry of what is on screen now
 *   const { found } = await polish.sweep(page, [1280, 800, 390], states);  // audit per state and width
 *   const rings = await polish.focusRings(page);       // pixels of the focus ring, 4 sides
 *   const miss = await polish.selectedRing(page, sel); // pixels of a selected row's ring
 *   const line = await polish.separator(page, a, b);   // the line between two panes
 *
 * audit() rules (each defect is a string starting with its rule name):
 *   wraps      a button's label (or any one text of a row button) takes more than one line
 *   icon-line  a button's icon and its text are not on one line
 *   clipped    a button's content is scrolled or cut (scrollWidth / scrollHeight), or its
 *              label reaches outside the button
 *   off-centre a button's label is not centred vertically (and horizontally when the button
 *              centres its content)
 *   row        controls that sit on one visual line of one parent differ in top or height
 *   cut        a bordered element's border box is cut by an ancestor that hides overflow
 *   corner     a child's square corner covers the rounded corner of its bordered parent
 *   double     a child's border lies on its parent's border, or on a sibling's (two lines)
 *   open       a control or card drawn as a box does not have its border on all four sides
 *   touch      text closer than 4 px to the border of its own bordered box
 */
"use strict";

/* Runs in the page. */
function auditInPage(opts) {
  const out = [];
  const seen = new Set();
  const add = (rule, el, what) => {
    const key = `${rule} ${sig(el)} ${what.replace(/-?\d+(\.\d+)?/g, "#")}`;
    if (seen.has(key)) return;
    seen.add(key);
    out.push(`${rule}: ${sig(el)} ${what}`);
  };
  const sig = (el) => {
    const cls = typeof el.className === "string" && el.className.trim() ? "." + el.className.trim().split(/\s+/).join(".") : "";
    const txt = (el.getAttribute("aria-label") || el.innerText || el.getAttribute("placeholder") || "").trim().replace(/\s+/g, " ").slice(0, 28);
    return `${el.tagName.toLowerCase()}${cls}${txt ? ` "${txt}"` : ""}`;
  };
  const visible = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) return false;
    const cs = getComputedStyle(el);
    if (cs.visibility === "hidden" || cs.display === "none" || Number(cs.opacity) === 0) return false;
    if (el.closest(".sr-only") || el.closest("details:not([open]) > :not(summary)")) return false;
    return true;
  };
  const px = (v) => parseFloat(v) || 0;
  /* Is any part of the element inside every scrolling ancestor's box (not scrolled away)? */
  const inView = (el) => {
    const r = el.getBoundingClientRect();
    for (let a = el.parentElement; a; a = a.parentElement) {
      const cs = getComputedStyle(a);
      if (cs.overflowX === "visible" && cs.overflowY === "visible") continue;
      const b = a.getBoundingClientRect();
      if (r.bottom <= b.top + 1 || r.top >= b.bottom - 1 || r.right <= b.left + 1 || r.left >= b.right - 1) return false;
    }
    return true;
  };
  const lineCount = (rects) => {
    const lines = [];
    for (const r of rects) {
      if (r.width < 0.5 || r.height < 0.5) continue;
      const mid = (r.top + r.bottom) / 2;
      if (!lines.some((l) => mid > l.top && mid < l.bottom)) lines.push({ top: r.top, bottom: r.bottom });
    }
    return lines.length;
  };
  const textNodes = (el) => {
    const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    const nodes = [];
    for (let n = w.nextNode(); n; n = w.nextNode()) {
      if (!n.textContent.trim()) continue;
      const p = n.parentElement;
      if (!p || p.closest(".sr-only") || !visible(p)) continue;
      nodes.push(n);
    }
    return nodes;
  };
  /* The boxes a text really shows in: its line boxes, cut to every box between it and
     `stop` that hides overflow (an ellipsis cuts the text, it does not push it out). */
  const rangeRects = (node, stop) => {
    const r = document.createRange(); r.selectNodeContents(node);
    let rects = [...r.getClientRects()].map((q) => ({ left: q.left, right: q.right, top: q.top, bottom: q.bottom }));
    for (let a = node.parentElement; a && a !== stop; a = a.parentElement) {
      const cs = getComputedStyle(a);
      if (cs.overflowX === "visible" && cs.overflowY === "visible") continue;
      const b = a.getBoundingClientRect();
      rects = rects.map((q) => ({ left: Math.max(q.left, b.left), right: Math.min(q.right, b.right), top: Math.max(q.top, b.top), bottom: Math.min(q.bottom, b.bottom) }));
    }
    return rects.map((q) => ({ ...q, width: q.right - q.left, height: q.bottom - q.top })).filter((q) => q.width > 0 && q.height > 0);
  };
  const union = (rects) => {
    const rs = rects.filter((r) => r.width > 0.5 && r.height > 0.5);
    if (!rs.length) return null;
    return { left: Math.min(...rs.map((r) => r.left)), right: Math.max(...rs.map((r) => r.right)),
      top: Math.min(...rs.map((r) => r.top)), bottom: Math.max(...rs.map((r) => r.bottom)) };
  };

  /* ---- buttons ---- */
  const BUTTONS = 'button, a.btn, a.btn-primary, a.mm-btn, a[class*="side-"], [role="button"], [role="tab"], summary';
  /* Buttons that are a row or a card of several texts by design: each text is one line, the
     whole is not. */
  const ROWLIKE = ".row, .change-main, .cand, .cmp-row, .cmp-preset";
  for (const el of document.querySelectorAll(BUTTONS)) {
    if (!visible(el) || !inView(el)) continue;
    const cs = getComputedStyle(el);
    const box = el.getBoundingClientRect();
    const nodes = textNodes(el);
    const rowlike = el.matches(ROWLIKE) || el.matches(".link-btn, summary");  // text links and disclosure lines may wrap like prose
    let all = [];
    for (const n of nodes) {
      const rects = rangeRects(n, el);
      all = all.concat(rects);
      if (lineCount(rects) > 1) add("wraps", el, `text "${n.textContent.trim().slice(0, 24)}" takes ${lineCount(rects)} lines`);
    }
    const icons = [...el.querySelectorAll("svg, img")].filter(visible).map((i) => i.getBoundingClientRect());
    if (!rowlike) {
      if (lineCount(all) > 1) add("wraps", el, `label takes ${lineCount(all)} lines`);
      else if (all.length && icons.length && lineCount(all.concat(icons)) > 1) add("icon-line", el, "icon and text on different lines");
    }
    if (el.scrollWidth > el.clientWidth + 1 && cs.overflowX !== "visible") add("clipped", el, `scrollWidth ${el.scrollWidth} > clientWidth ${el.clientWidth}`);
    if (el.scrollHeight > el.clientHeight + 1 && cs.overflowY !== "visible") add("clipped", el, `scrollHeight ${el.scrollHeight} > clientHeight ${el.clientHeight}`);
    const u = union(all.concat(rowlike ? [] : icons));
    if (!u) continue;
    if (u.left < box.left - 0.5 || u.right > box.right + 0.5 || u.top < box.top - 0.5 || u.bottom > box.bottom + 0.5)
      add("clipped", el, `content ${Math.round(u.right - u.left)}x${Math.round(u.bottom - u.top)} reaches outside its ${Math.round(box.width)}x${Math.round(box.height)} box`);
    if (rowlike) continue;
    const dy = (u.top + u.bottom) / 2 - (box.top + box.bottom) / 2;
    if (Math.abs(dy) > 1.6) add("off-centre", el, `label is ${dy.toFixed(1)} px off the vertical centre`);
    const centred = /flex|grid/.test(cs.display) ? cs.justifyContent === "center" : cs.textAlign === "center" || cs.textAlign === "-webkit-center";
    if (centred) {
      const dx = (u.left + u.right) / 2 - (box.left + box.right) / 2;
      if (Math.abs(dx) > 1.6) add("off-centre", el, `label is ${dx.toFixed(1)} px off the horizontal centre`);
    } else if (!/flex|grid/.test(cs.display) && cs.textAlign !== "left" && cs.textAlign !== "start") {
      add("off-centre", el, `text-align ${cs.textAlign}`);
    }
    /* Text against the border: a bordered or filled button keeps 4 px of air on each side. */
    const bordered = px(cs.borderLeftWidth) > 0 || !/rgba\(0, 0, 0, 0\)|transparent/.test(cs.backgroundColor);
    if (bordered && (u.left - box.left < 4 || box.right - u.right < 4))
      add("touch", el, `label ${Math.round(Math.min(u.left - box.left, box.right - u.right))} px from the button's edge`);
  }

  /* ---- controls on one row ---- */
  const CONTROL = 'button, a.btn, a.btn-primary, a.mm-btn, select, input:not([type="checkbox"]):not([type="radio"]):not([type="hidden"]):not([type="range"]), .search';
  const controlOf = (child) => {
    if (child.matches(CONTROL)) return child.matches(".search input") ? null : child;
    if (child.tagName === "LABEL" || child.matches(".mm-inline-field, .cmp-codec")) {
      const inner = [...child.querySelectorAll(CONTROL)].filter((c) => !c.closest(".search") || c.matches(".search"));
      if (inner.length === 1) return inner[0];
    }
    return null;
  };
  for (const parent of document.querySelectorAll("*")) {
    if (parent.children.length < 2 || parent.matches(".vspace, .sidebar, .mm-list, .cands, .picker-list, ul, ol")) continue;
    const pcs = getComputedStyle(parent);
    if (/flex/.test(pcs.display) && /column/.test(pcs.flexDirection)) continue;
    const ctrls = [];
    for (const c of parent.children) {
      const k = controlOf(c);
      if (k && visible(k) && inView(k) && !k.matches(ROWLIKE) && !k.matches(".link-btn, .link")) ctrls.push(k);
    }
    if (ctrls.length < 2) continue;
    const rs = ctrls.map((c) => ({ el: c, r: c.getBoundingClientRect() })).sort((a, b) => a.r.top - b.r.top);
    const lines = [];
    for (const it of rs) {
      const line = lines.find((l) => Math.min(l.bottom, it.r.bottom) - Math.max(l.top, it.r.top) > 0.5 * Math.min(l.bottom - l.top, it.r.height));
      if (line) { line.items.push(it); line.top = Math.min(line.top, it.r.top); line.bottom = Math.max(line.bottom, it.r.bottom); }
      else lines.push({ top: it.r.top, bottom: it.r.bottom, items: [it] });
    }
    for (const l of lines) {
      if (l.items.length < 2) continue;
      const a = l.items[0];
      for (const b of l.items.slice(1)) {
        if (Math.abs(a.r.top - b.r.top) > 1 || Math.abs(a.r.height - b.r.height) > 1)
          add("row", parent, `${sig(a.el)} (top ${a.r.top.toFixed(0)}, ${a.r.height.toFixed(0)} high) and ${sig(b.el)} (top ${b.r.top.toFixed(0)}, ${b.r.height.toFixed(0)} high) on one row`);
      }
    }
  }

  /* ---- borders ---- */
  const alpha = (c) => { const m = c.match(/[\d.]+/g); return !m ? 0 : m.length < 4 ? 1 : Number(m[3]); };
  const sides = ["Top", "Right", "Bottom", "Left"];
  const bw = (cs, s) => (cs[`border${s}Style`] !== "none" && alpha(cs[`border${s}Color`]) > 0 ? px(cs[`border${s}Width`]) : 0);
  const BOXED = '.btn, .mm-btn, .mm-icon-btn, .mm-switch, .hdr-switch, .cmp-filter, .cmp-preset, .search, select, ' +
    'input:not([type="checkbox"]):not([type="radio"]):not([type="hidden"]):not([type="range"]):not(.search input), ' +
    '.card, .mm-card, .cmp-card, .cmp-strip, .table, .dialog, .picker, .mm-rule, .mm-fieldset, .side-settings, .side-history, .side-compress';
  for (const el of document.querySelectorAll("body *")) {
    if (!visible(el)) continue;
    const cs = getComputedStyle(el);
    const w = sides.map((s) => bw(cs, s));
    const r = el.getBoundingClientRect();
    const hasBorder = w.some((x) => x > 0);

    if (hasBorder && inView(el)) {
      /* cut: an ancestor that hides overflow ends inside this element's border box. Scroll
         containers count on the axis they do not scroll. */
      for (let a = el.parentElement; a && a !== document.body; a = a.parentElement) {
        const acs = getComputedStyle(a);
        if (acs.overflowX === "visible" && acs.overflowY === "visible") continue;
        const b = a.getBoundingClientRect();
        const inner = { left: b.left + px(acs.borderLeftWidth), right: b.right - px(acs.borderRightWidth),
          top: b.top + px(acs.borderTopWidth), bottom: b.bottom - px(acs.borderBottomWidth) };
        const scrollsX = /auto|scroll/.test(acs.overflowX) && a.scrollWidth > a.clientWidth + 1;
        const scrollsY = /auto|scroll/.test(acs.overflowY) && a.scrollHeight > a.clientHeight + 1;
        const cutX = !scrollsX && ((w[3] > 0 && r.left < inner.left - 0.5) || (w[1] > 0 && r.right > inner.right + 0.5));
        const cutY = !scrollsY && ((w[0] > 0 && r.top < inner.top - 0.5) || (w[2] > 0 && r.bottom > inner.bottom + 0.5));
        if (cutX || cutY) { add("cut", el, `border cut by ${sig(a).slice(0, 40)} (overflow ${acs.overflowX}/${acs.overflowY})`); break; }
        if (scrollsX || scrollsY) break;
      }
    }

    /* open: a control or card that is drawn as a closed box has its border on all four
       sides, the same width (a skin overridden by another rule loses a side or all). */
    if (el.matches(BOXED) && inView(el) && !(w[0] > 0 && w.every((x) => x === w[0])))
      add("open", el, `border widths ${w.join("/")} (top/right/bottom/left) are not one closed box`);

    /* corner: this bordered, rounded box does not clip, and a descendant paints a square
       corner over its rounded one. */
    const rad = px(cs.borderTopLeftRadius);
    if (hasBorder && rad >= 4 && cs.overflowX === "visible" && cs.overflowY === "visible") {
      const inner = { left: r.left + w[3], right: r.right - w[1], top: r.top + w[0], bottom: r.bottom - w[2] };
      const ri = Math.max(0, rad - Math.max(...w));
      const kids = el.querySelectorAll(":scope > *, :scope > * > *, :scope > * > * > *");
      for (const k of kids) {
        if (!visible(k)) continue;
        const kcs = getComputedStyle(k);
        const paints = alpha(kcs.backgroundColor) > 0 && kcs.backgroundColor !== cs.backgroundColor;
        const kw = sides.map((s) => bw(kcs, s));
        if (!paints && !kw.some((x) => x > 0)) continue;
        const kr = k.getBoundingClientRect();
        const corners = [
          ["top left", kr.left - inner.left, kr.top - inner.top, px(kcs.borderTopLeftRadius), paints || kw[0] > 0 || kw[3] > 0],
          ["top right", inner.right - kr.right, kr.top - inner.top, px(kcs.borderTopRightRadius), paints || kw[0] > 0 || kw[1] > 0],
          ["bottom right", inner.right - kr.right, inner.bottom - kr.bottom, px(kcs.borderBottomRightRadius), paints || kw[2] > 0 || kw[1] > 0],
          ["bottom left", kr.left - inner.left, inner.bottom - kr.bottom, px(kcs.borderBottomLeftRadius), paints || kw[2] > 0 || kw[3] > 0],
        ];
        for (const [name, dx, dy, kradius, marks] of corners) {
          if (!marks || dx < -0.5 || dy < -0.5 || dx >= ri || dy >= ri) continue;
          const outside = (ri - dx) ** 2 + (ri - dy) ** 2 > ri ** 2 + 1.5;
          if (outside && kradius < ri - Math.max(dx, dy) - 1)
            add("corner", el, `${sig(k).slice(0, 44)} has a square ${name} corner in the ${rad} px rounded corner`);
        }
      }
    }

    /* double: this element's border lies on its parent's border, or on the border of the
       sibling before it. */
    const p = el.parentElement;
    if (hasBorder && p && inView(el)) {
      const pcs = getComputedStyle(p);
      const pr = p.getBoundingClientRect();
      const pw = sides.map((s) => bw(pcs, s));
      if (w[2] > 0 && pw[2] > 0 && Math.abs(r.bottom - (pr.bottom - pw[2])) < 0.75 && r.width > pr.width * 0.5)
        add("double", el, `bottom border lies on the bottom border of ${sig(p).slice(0, 40)}`);
      if (w[0] > 0 && pw[0] > 0 && Math.abs(r.top - (pr.top + pw[0])) < 0.75 && r.width > pr.width * 0.5)
        add("double", el, `top border lies on the top border of ${sig(p).slice(0, 40)}`);
      const prev = el.previousElementSibling;
      if (prev && w[0] > 0 && visible(prev)) {
        const qcs = getComputedStyle(prev); const qr = prev.getBoundingClientRect();
        if (bw(qcs, "Bottom") > 0 && Math.abs(qr.bottom - r.top) < 0.75 && Math.min(qr.right, r.right) - Math.max(qr.left, r.left) > 8)
          add("double", el, `top border lies on the bottom border of ${sig(prev).slice(0, 40)}`);
      }
    }

    /* touch: own text closer than 4 px to this element's own border (left / right). */
    if ((w[3] > 0 || w[1] > 0) && inView(el) && !el.matches(BUTTONS) && !el.matches("input, select, textarea")) {
      for (const n of el.childNodes) {
        if (n.nodeType !== 3 || !n.textContent.trim()) continue;
        const u = union(rangeRects(n));
        if (!u) continue;
        if ((w[3] > 0 && u.left - (r.left + w[3]) < 4) || (w[1] > 0 && r.right - w[1] - u.right < 4))
          add("touch", el, "text is closer than 4 px to its border");
      }
    }
  }
  return opts && opts.only ? out.filter((d) => opts.only.includes(d.split(":")[0])) : out;
}

/* The geometry rules for what is on screen now. Returns a list of defect strings. */
async function audit(page, opts) {
  return page.evaluate(auditInPage, opts || null);
}

/* Focus rings, measured in pixels: each sampled control is focused with the keyboard
 * modality, a screenshot around it is read back, and each of the four sides must show the
 * ring colour along most of its length (so a ring cut by a scroller or painted over by a
 * neighbour fails). One control per kind (tag + classes + parent classes), at most `max`.
 * Returns a list of defect strings; `checked` is pushed onto opts.counted when given. */
async function focusRings(page, opts = {}) {
  const max = opts.max || 24;
  const modal = await page.evaluate(() => (document.querySelector(".dialog-backdrop") ? ".dialog-backdrop" : null));
  const scope = modal || opts.scope || "body";  // behind an open dialog nothing takes focus
  await page.keyboard.press("Tab");  // keyboard modality, so :focus-visible applies
  const targets = await page.evaluate(([scope, max]) => {
    const kinds = new Map();
    const els = document.querySelectorAll(`${scope} button, ${scope} a[href], ${scope} input, ${scope} select, ${scope} summary, ${scope} [tabindex="0"]`);
    let i = 0;
    for (const el of els) {
      const r = el.getBoundingClientRect();
      const cs = getComputedStyle(el);
      if (r.width < 1 || r.height < 1 || cs.visibility === "hidden" || el.disabled || el.closest(".sr-only") || el.closest("details:not([open]) > :not(summary)")) continue;
      const kind = `${el.tagName}.${el.className}|${el.parentElement.className}|${el.type || ""}`;
      if (kinds.has(kind)) continue;
      el.setAttribute("data-ring-probe", String(i));
      kinds.set(kind, i++);
      if (i >= max) break;
    }
    return i;
  }, [scope, max]);
  const bad = [];
  let checked = 0;
  const vp = page.viewportSize();
  /* One control: null when it cannot take focus, "" when its ring is whole, else the defect. */
  const probe = async (i) => {
    const info = await page.evaluate((i) => {
      const el = document.querySelector(`[data-ring-probe="${i}"]`);
      if (!el) return null;
      el.scrollIntoView({ block: "center", inline: "nearest" });
      el.focus({ preventScroll: true });
      if (document.activeElement !== el) return null;
      /* The ring may be drawn by the control or by a wrapper (:focus-within). */
      let host = el, cs = getComputedStyle(el);
      for (let a = el; a && a !== document.body; a = a.parentElement) {
        const s = getComputedStyle(a);
        if (s.outlineStyle !== "none" && parseFloat(s.outlineWidth) >= 1) { host = a; cs = s; break; }
        if (a !== el && !a.matches(":focus-within")) break;
      }
      const r = host.getBoundingClientRect();
      const cls = typeof el.className === "string" && el.className.trim() ? "." + el.className.trim().split(/\s+/).join(".") : "";
      const name = `${el.tagName.toLowerCase()}${cls} "${(el.getAttribute("aria-label") || el.innerText || el.getAttribute("placeholder") || el.id || "").trim().replace(/\s+/g, " ").slice(0, 24)}"`;
      const has = cs.outlineStyle !== "none" && parseFloat(cs.outlineWidth) >= 1;
      return { name, has, radius: Math.min(parseFloat(cs.borderTopLeftRadius) || 0, r.width / 2, r.height / 2), width: parseFloat(cs.outlineWidth) || 0, offset: parseFloat(cs.outlineOffset) || 0, color: cs.outlineColor,
        x: r.left, y: r.top, w: r.width, h: r.height };
    }, i);
    if (!info) return null;
    if (!info.has || info.width < 2) return `ring: ${info.name} has no 2 px focus outline`;
    const grow = info.offset + info.width;  // negative offsets draw inside
    const ring = { x: info.x - grow, y: info.y - grow, w: info.w + 2 * grow, h: info.h + 2 * grow };
    const missing = await sidesMissing(page, ring, info.width, info.color, info.radius + Math.max(0, grow));
    if (missing === null) return `ring: ${info.name} is outside the window when focused`;
    return missing.length ? `ring: ${info.name} focus ring not visible on the ${missing.join(", ")}` : "";
  };
  for (let i = 0; i < targets; i++) {
    let d = await probe(i);
    if (d === null) continue;
    checked++;
    /* The page may have moved between the measurement and the screenshot (a list that was
       still loading): a miss is measured once more after the page has settled. */
    if (d) { await page.waitForTimeout(500); d = await probe(i); }
    if (d) bad.push(d);
  }
  await page.evaluate(() => document.querySelectorAll("[data-ring-probe]").forEach((e) => e.removeAttribute("data-ring-probe")));
  if (opts.counted) opts.counted.push(checked);
  return bad;
}

/* Which sides of a drawn rectangle outline (a focus ring, a selected-row ring) do not show
 * its colour? `ring` is the outline's outer box in CSS px, `width` its thickness. Reads a
 * screenshot, so a side that is cut by a scroller or painted over by a neighbour is missing.
 * Returns a list of side names, or null when the box is outside the window. */
async function sidesMissing(page, ring, width, color, radius = 0) {
  const vp = page.viewportSize();
  const pad = 3;
  const clip = { x: Math.max(0, Math.floor(ring.x - pad)), y: Math.max(0, Math.floor(ring.y - pad)) };
  clip.width = Math.min(vp.width, Math.ceil(ring.x + ring.w + pad)) - clip.x;
  clip.height = Math.min(vp.height, Math.ceil(ring.y + ring.h + pad)) - clip.y;
  if (clip.width < 4 || clip.height < 4) return null;
  const png = await page.screenshot({ clip, animations: "disabled", caret: "hide" });
  return page.evaluate(async ([b64, ring, clip, width, color, radius]) => {
    const img = new Image();
    img.src = "data:image/png;base64," + b64;
    await img.decode();
    const c = document.createElement("canvas");
    c.width = img.naturalWidth; c.height = img.naturalHeight;
    const g = c.getContext("2d", { willReadFrequently: true });
    g.drawImage(img, 0, 0);
    const k = img.naturalWidth / clip.width;  // device pixels per CSS pixel
    const want = color.match(/[\d.]+/g).map(Number);
    const hit = (x, y) => {
      const X = Math.round((x - clip.x) * k), Y = Math.round((y - clip.y) * k);
      if (X < 0 || Y < 0 || X >= c.width || Y >= c.height) return false;
      const d = g.getImageData(X, Y, 1, 1).data;
      return Math.abs(d[0] - want[0]) + Math.abs(d[1] - want[1]) + Math.abs(d[2] - want[2]) < 48;
    };
    const mid = width / 2;
    const sidesOf = {
      top: (t) => [ring.x + t * ring.w, ring.y + mid], bottom: (t) => [ring.x + t * ring.w, ring.y + ring.h - mid],
      left: (t) => [ring.x + mid, ring.y + t * ring.h], right: (t) => [ring.x + ring.w - mid, ring.y + t * ring.h],
    };
    const miss = [];
    for (const [side, at] of Object.entries(sidesOf)) {
      let n = 0, ok = 0;
      /* Only the straight part of the side: a rounded ring leaves the line in its corners. */
      const len = side === "top" || side === "bottom" ? ring.w : ring.h;
      const from = Math.min(0.5, Math.max(0.3, (radius + 2) / len)), step = Math.max(0.01, (1 - 2 * from) / 8);
      for (let t = from; t <= 1 - from + 0.0001; t += step) { n++; const [x, y] = at(t); if (hit(x, y)) ok++; }
      if (ok < n * 0.8) miss.push(side);
    }
    return miss;
  }, [png.toString("base64"), ring, clip, width, color, radius]);
}

/* The 2 px ring of a selected row (drawn inside the row's box in the ring colour): which of
 * its four sides do not show? Returns [] when the ring is closed. */
async function selectedRing(page, selector) {
  const box = await page.evaluate((sel) => {
    const el = document.querySelector(sel);
    if (!el) return null;
    el.scrollIntoView({ block: "center" });
    const r = el.getBoundingClientRect();
    return { x: r.left, y: r.top, w: r.width, h: r.height, color: getComputedStyle(document.documentElement).getPropertyValue("--ring").trim() };
  }, selector);
  if (!box) return ["no element " + selector];
  await page.mouse.move(0, 0);
  const rgb = await page.evaluate((c) => { const d = document.createElement("i"); d.style.color = c; document.body.appendChild(d); const v = getComputedStyle(d).color; d.remove(); return v; }, box.color);
  const miss = await sidesMissing(page, box, 2, rgb, 0);
  return miss === null ? ["outside the window"] : miss;
}

/* Is the line between two panes on the side where they meet? Side by side: a vertical line
 * (a border, or a 1 px gap that shows the parent's colour) and no stray line under the
 * first. Stacked: a horizontal one. Returns a defect string or null. */
async function separator(page, firstSel, secondSel) {
  return page.evaluate(([a, b]) => {
    const A = document.querySelector(a), B = document.querySelector(b);
    if (!A || !B) return null;
    const ra = A.getBoundingClientRect(), rb = B.getBoundingClientRect();
    if (!ra.width || !rb.width) return null; // a pane that is hidden at this width (display: none) has no line to check
    const ca = getComputedStyle(A), cb = getComputedStyle(B), cp = getComputedStyle(A.parentElement);
    const px = (v) => parseFloat(v) || 0;
    const filled = !/rgba\(0, 0, 0, 0\)|transparent/.test(cp.backgroundColor);
    const beside = rb.left >= ra.right - 1;
    const where = `${a} and ${b} at ${window.innerWidth} px`;
    if (beside) {
      const line = px(ca.borderRightWidth) + px(cb.borderLeftWidth) + (filled ? rb.left - ra.right : 0);
      if (line < 1) return `open: ${where} sit side by side with no line between them`;
      if (px(ca.borderBottomWidth) > 0 || px(cb.borderTopWidth) > 0) return `open: ${where} sit side by side, and one has a stray horizontal line`;
    } else {
      const line = px(ca.borderBottomWidth) + px(cb.borderTopWidth) + (filled ? rb.top - ra.bottom : 0);
      if (line < 1) return `open: ${where} are stacked with no line between them`;
      if (px(ca.borderRightWidth) > 0 || px(cb.borderLeftWidth) > 0) return `open: ${where} are stacked, and one has a stray vertical line`;
    }
    return null;
  }, [firstSel, secondSel]);
}

/* Runs audit() over a list of states at each width. A state is { name, go: async (page) => {} }
 * (go brings the state on screen; a state that cannot be reached is itself a defect) and may
 * carry `after: async (page, add) => {}` for extra measurements. Defects come back as
 * "rule: [state @ width] …"; `seen` counts the screens measured. */
async function sweep(page, widths, states) {
  const found = [];
  let seen = 0;
  const back = page.viewportSize();
  for (const width of widths) {
    await page.setViewportSize({ width, height: back.height });
    for (const st of states) {
      const tag = `[${st.name} @ ${width}]`;
      const add = (d) => { if (d) found.push(d.replace(/^([a-z-]+): /, `$1: ${tag} `)); };
      try {
        await st.go(page, width);
        (await audit(page)).forEach(add);
        const wide = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
        if (wide > 0) add(`clipped: the page scrolls sideways by ${wide} px`);
        if (st.after) await st.after(page, add, width);
        seen++;
      } catch (e) {
        found.push(`error: ${tag} ${String(e.message || e).split("\n")[0].slice(0, 120)}`);
      }
    }
  }
  await page.setViewportSize(back);
  return { found, seen };
}

/* The rules by family, for the checklist items. A state that could not be measured counts
 * against every family. */

const INLINE = ["wraps", "icon-line", "clipped", "off-centre", "touch", "error"];
const ROWS = ["row", "error"];
const BORDERS = ["cut", "corner", "double", "open", "ring", "error"];
const pick = (defects, rules) => defects.filter((d) => rules.includes(d.split(":")[0]));

/* "3 defects: a; b; c" or the given all-clear sentence, for a checklist line. */
const say = (defects, clear) => (defects.length ? `${defects.length} found: ${defects.slice(0, 3).join("; ").slice(0, 420)}` : clear);

module.exports = { audit, focusRings, selectedRing, sidesMissing, separator, sweep, auditInPage, INLINE, ROWS, BORDERS, pick, say };
