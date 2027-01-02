// Values that a published table gets wrong, and rows it is missing, each checked against the primary source.
// They live in src/data/table_corrections.csv and are fixed once, when a table loads, so every page agrees.
// Survey tables have their own list, in corrections.csv.
//
// key: which rows, as column=value;column=value. A value can list options: Year=2024|2026.
// column, was, value: what to fix, with ";" between columns. A row that doesn't hold "was" stays as it is.
// A "was" of (no row) adds the row, unless the table has it by now.

import { loadSiteTableCorrections } from './sources.js';

type Row = Record<string, unknown>;

const NO_ROW = '(no row)';

export const TABLE_CORRECTIONS = loadSiteTableCorrections().map((c) => ({
  table: c.table!,
  key: c.key!.split(';').map((k) => ({ column: k.slice(0, k.indexOf('=')), options: k.slice(k.indexOf('=') + 1).split('|') })),
  columns: c.column!.split(';'),
  was: c.was === NO_ROW ? null : c.was!.split(';'),
  value: c.value!.split(';'),
  source: c.source!,
  reason: c.reason!,
}));

export type TableCorrection = (typeof TABLE_CORRECTIONS)[number];

const BY_TABLE = new Map<string, TableCorrection[]>();
for (const c of TABLE_CORRECTIONS) {
  let list = BY_TABLE.get(c.table);
  if (!list) {
    list = [];
    BY_TABLE.set(c.table, list);
  }
  list.push(c);
}

const forTable = (table: string): TableCorrection[] => BY_TABLE.get(table) ?? [];

/** Columns to read so that a table's corrections can find their rows. */
export const correctionColumns = (table: string) =>
  forTable(table).flatMap((c) => [...c.key.map((k) => k.column), ...c.columns]);

const text = (v: unknown) => String(v ?? '');
const MAX_KEY_COMBOS = 64;

function keyCombinations(key: TableCorrection['key']): string[] | null {
  let total = 1;
  for (const k of key) {
    total *= k.options.length;
    if (total > MAX_KEY_COMBOS) return null;
  }
  let combos = [''];
  for (let i = 0; i < key.length; i++) {
    const opts = key[i]!.options;
    const next: string[] = [];
    for (const prefix of combos) {
      for (const opt of opts) next.push(i === 0 ? opt : `${prefix}\0${opt}`);
    }
    combos = next;
  }
  return combos;
}

/** Fixes a table's rows in place and returns the corrections that no longer match anything. */
export function correctTable(
  table: string,
  rows: Row[],
  corrections: TableCorrection[] = forTable(table),
): TableCorrection[] {
  if (corrections.length === 0) return [];

  const colTypes = new Map<string, string>();
  /** The text from the list, in the type that the table uses for the column. */
  const typed = (column: string, v: string) => {
    if (v === '') return null;
    let like = colTypes.get(column);
    if (like === undefined) {
      like = typeof rows.find((r) => r[column] != null)?.[column];
      if (like !== 'undefined') colTypes.set(column, like);
    }
    return like === 'number'
      ? Number(v)
      : like === 'bigint'
        ? /^-?\d+$/.test(v) ? BigInt(v) : v
        : like === 'boolean'
          ? v === 'true'
          : v;
  };

  // Build hash indexes lazily per key-column tuple so matching is O(N + C) instead of O(N * C).
  const indexes = new Map<string, { cols: string[]; buckets: Map<string, Row[]> }>();
  const getIndex = (cols: string[]) => {
    const sig = cols.join('\0');
    let entry = indexes.get(sig);
    if (!entry) {
      const buckets = new Map<string, Row[]>();
      for (const r of rows) {
        const k = cols.map((col) => text(r[col])).join('\0');
        let list = buckets.get(k);
        if (!list) {
          list = [];
          buckets.set(k, list);
        }
        list.push(r);
      }
      entry = { cols, buckets };
      indexes.set(sig, entry);
    }
    return entry;
  };

  return corrections.filter((c) => {
    const combos = keyCombinations(c.key);
    let found: Row[];
    if (combos) {
      const { buckets } = getIndex(c.key.map((k) => k.column));
      found = [];
      for (const combo of combos) {
        const bucket = buckets.get(combo);
        if (bucket) found.push(...bucket);
      }
    } else {
      found = rows.filter((r) => c.key.every((k) => k.options.includes(text(r[k.column]))));
    }
    const values = Object.fromEntries(c.columns.map((column, i) => [column, typed(column, c.value[i]!)]));
    if (!c.was) {
      if (found.length > 0) return true;
      const inserted = { ...Object.fromEntries(c.key.map((k) => [k.column, typed(k.column, k.options[0]!)])), ...values };
      rows.push(inserted);
      for (const { cols, buckets } of indexes.values()) {
        const k = cols.map((col) => text(inserted[col])).join('\0');
        let list = buckets.get(k);
        if (!list) {
          list = [];
          buckets.set(k, list);
        }
        list.push(inserted);
      }
      return false;
    }
    const wrong = found.filter((r) => c.columns.every((column, i) => text(r[column]) === c.was![i]));
    if (wrong.length > 0) {
      for (const r of wrong) Object.assign(r, values);
      // Drop any index that keys on a mutated column so chained corrections see updated rows.
      const mutated = new Set(c.columns);
      for (const [sig, entry] of indexes) {
        if (entry.cols.some((col) => mutated.has(col))) indexes.delete(sig);
      }
    }
    return wrong.length === 0;
  });
}
