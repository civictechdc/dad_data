// Values that a published table gets wrong, and rows it is missing, each checked against the primary source.
// They live in src/data/table_corrections.csv and are fixed once, when a table loads, so every page agrees.
// Survey tables have their own list, in corrections.csv.
//
// key: which rows, as column=value;column=value. A value can list options: Year=2024|2026.
// column, was, value: what to fix, with ";" between columns. A row that doesn't hold "was" stays as it is.
// A "was" of (no row) adds the row, unless the table has it by now.

import { loadCsvFile } from '../csv-data.js';

type Row = Record<string, unknown>;

const NO_ROW = '(no row)';

export const TABLE_CORRECTIONS = loadCsvFile('table_corrections.csv').map((c) => ({
  table: c.table!,
  key: c.key!.split(';').map((k) => ({ column: k.slice(0, k.indexOf('=')), options: k.slice(k.indexOf('=') + 1).split('|') })),
  columns: c.column!.split(';'),
  was: c.was === NO_ROW ? null : c.was!.split(';'),
  value: c.value!.split(';'),
  source: c.source!,
  reason: c.reason!,
}));

export type TableCorrection = (typeof TABLE_CORRECTIONS)[number];

const forTable = (table: string) => TABLE_CORRECTIONS.filter((c) => c.table === table);

/** Columns to read so that a table's corrections can find their rows. */
export const correctionColumns = (table: string) =>
  forTable(table).flatMap((c) => [...c.key.map((k) => k.column), ...c.columns]);

const text = (v: unknown) => String(v ?? '');

/** Fixes a table's rows in place and returns the corrections that no longer match anything. */
export function correctTable(table: string, rows: Row[]): TableCorrection[] {
  /** The text from the list, in the type that the table uses for the column. */
  const typed = (column: string, v: string) => {
    if (v === '') return null;
    const like = typeof rows.find((r) => r[column] != null)?.[column];
    return like === 'number' ? Number(v) : like === 'boolean' ? v === 'true' : v;
  };
  return forTable(table).filter((c) => {
    const found = rows.filter((r) => c.key.every((k) => k.options.includes(text(r[k.column]))));
    const values = Object.fromEntries(c.columns.map((column, i) => [column, typed(column, c.value[i]!)]));
    if (!c.was) {
      if (found.length > 0) return true;
      rows.push({ ...Object.fromEntries(c.key.map((k) => [k.column, typed(k.column, k.options[0]!)])), ...values });
      return false;
    }
    const wrong = found.filter((r) => c.columns.every((column, i) => text(r[column]) === c.was![i]));
    for (const r of wrong) Object.assign(r, values);
    return wrong.length === 0;
  });
}
