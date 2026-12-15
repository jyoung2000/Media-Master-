import type { Row } from "./model";

/** The selection of the list (UI_SPEC v4 §2.4; plan §8.5). Explorer rules: a click replaces it, Ctrl
 * toggles, Shift selects from the anchor. `all` means every row of the view, less `except` (the
 * keys of rows left out), so Ctrl+A needs no list of tens of thousands of ids. */
export interface Sel {
  all: boolean;
  rows: Record<string, Row>;
  except: string[];
  anchor: string | null;
  cursor: string | null;
}

export const EMPTY: Sel = { all: false, rows: {}, except: [], anchor: null, cursor: null };

export type Mode = "plain" | "ctrl" | "shift" | "ctrlshift";

/** The keys of `rows` between two keys, in list order. */
export function between(rows: Row[], a: string, b: string): string[] {
  const i = rows.findIndex((r) => r.key === a);
  const j = rows.findIndex((r) => r.key === b);
  if (i < 0 || j < 0) return [b];
  const [lo, hi] = i < j ? [i, j] : [j, i];
  return rows.slice(lo, hi + 1).map((r) => r.key);
}

/** One click on a row, in the given mode. `rows` is the loaded list, in order. */
export function click(sel: Sel, rows: Row[], row: Row, mode: Mode): Sel {
  const rowsByKey = { ...sel.rows };
  if (mode === "plain") {
    return { all: false, rows: { [row.key]: row }, except: [], anchor: row.key, cursor: row.key };
  }
  if (mode === "ctrl") {
    if (sel.all) {
      const except = sel.except.includes(row.key)
        ? sel.except.filter((k) => k !== row.key)
        : [...sel.except, row.key];
      return { ...sel, cursor: row.key, anchor: row.key, except, rows: { ...sel.rows, [row.key]: row } };
    }
    if (row.kind === "file" && row.groupKey) {
      // Expanded groups have all their children loaded. Turn a selected group into
      // the explicit remaining children before toggling one of them off.
      const parent = "G:" + row.groupKey;
      if (rowsByKey[parent]) {
        delete rowsByKey[parent];
        for (const child of rows) {
          if (child.kind === "file" && child.groupKey === row.groupKey) rowsByKey[child.key] = child;
        }
      }
    }
    if (row.kind === "group") {
      for (const child of Object.values(rowsByKey)) {
        if (child.kind === "file" && child.groupKey === row.groupKey) delete rowsByKey[child.key];
      }
    }
    if (rowsByKey[row.key]) delete rowsByKey[row.key];
    else rowsByKey[row.key] = row;
    return { ...sel, all: false, rows: rowsByKey, anchor: row.key, cursor: row.key };
  }
  // shift and ctrl+shift: from the anchor to this row
  const anchor = sel.anchor ?? row.key;
  const range = new Set(between(rows, anchor, row.key));
  const next: Record<string, Row> = mode === "shift" ? {} : { ...rowsByKey };
  for (const r of rows) if (range.has(r.key)) next[r.key] = r;
  return { ...sel, all: false, rows: next, cursor: row.key };
}

export function addRows(sel: Sel, rows: Row[]): Sel {
  const next = { ...sel.rows };
  for (const r of rows) next[r.key] = r;
  return { ...sel, all: false, rows: next };
}

export function selectAll(sel: Sel, rows: Row[]): Sel {
  return { ...sel, all: true, rows: Object.fromEntries(rows.map((r) => [r.key, r])), except: [] };
}

export function isSelected(sel: Sel, key: string): boolean {
  // Every loaded row counts, folders and pictures too: the count of "N selected" includes them.
  if (sel.all) return !sel.except.includes(key);
  return !!sel.rows[key];
}

/** Rows selected now, as a list (for the menu and the actions). In "all" mode only loaded rows are
 * listed; the count comes from the server. */
export function selectedRows(sel: Sel): Row[] {
  const rows = Object.values(sel.rows);
  if (!sel.all) return rows;
  const excluded = new Set(sel.except);
  return rows.filter((r) => !excluded.has(r.key) && !(r.groupKey && excluded.has("G:" + r.groupKey)));
}

/** The files a selection holds (UI_SPEC v4 §2.4). In "all" mode, `total` less what is left out: a
 * group left out counts all its files (its row keeps the count while loaded). A group row counts its
 * files; a file inside a selected group is not counted twice. */
export function count(sel: Sel, total: number): number {
  if (sel.all) {
    const excluded = new Set(sel.except);
    const left = sel.except.reduce((n, k) => {
      const r = sel.rows[k];
      if (r?.kind === "group") return n + (r.files ?? 0);
      return r?.groupKey && excluded.has("G:" + r.groupKey) ? n : n + 1;
    }, 0);
    return Math.max(0, total - left);
  }
  return Object.values(sel.rows).reduce((n, r) => {
    if (r.kind === "group") return n + (r.files ?? 0);
    if (r.groupKey && sel.rows[`G:${r.groupKey}`]) return n;
    return n + 1;
  }, 0);
}
