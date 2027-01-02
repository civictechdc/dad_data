// Which numbers of the survey table the list of corrections leaves out (`answers/assets/corrections.csv`). The answer
// tables leave them out themselves. This is for pages that read the survey table, and it finds an office as
// `answers/tables/jurisdictions.sql` does. No input or output of its own.

import { str } from './core-store.js';
import { covers } from './errata-match.js';
import { officeCode } from './held-back.js';

type Row = Readonly<Record<string, unknown>>;

/** An office of one year. Some have no code, and some codes have two offices, so it takes the name too. */
const officeKey = (r: Row) =>
  [r.Year, r.State_Abbr, officeCode(r.FIPSCode, ''), r.Jurisdiction_Name].map((part) => str(part).toUpperCase()).join('|');

/** The columns, of those asked for, that the list leaves out: on an office's row, in a county's total or in a state's. */
export function blankedNumbers<Column extends string>(corrections: readonly Row[], columns: readonly Column[]) {
  const places = new Map<string, Set<Column>>();
  for (const line of corrections) {
    if (line.action !== 'blank') continue;
    const patterns = str(line.columns).split(';');
    const covered = columns.filter((column) => patterns.some((pattern) => covers(pattern, column)));
    if (!covered.length) continue;
    const place = line.level === 'row' ? officeKey(line) : `${line.Year}|${line.canonical_geo_id}`;
    places.set(place, new Set([...(places.get(place) ?? []), ...covered]));
  }
  const none: ReadonlySet<Column> = new Set();
  const at = (place: string): ReadonlySet<Column> => places.get(place) ?? none;
  return {
    onRow: (office: Row) => at(officeKey(office)),
    inTotal: (year: number, countyOrState: string) => at(`${year}|${countyOrState}`),
  };
}

/**
 * Total-level blanks (`county_total` / `state_total`) that have no `level='row'` blank for the same
 * `(Year, State_Abbr, erratum_id, column)` — i.e., gaps not already traced to specific office rows.
 */
export function unexplainedTotalBlanks<Column extends string>(corrections: readonly Row[], columns: readonly Column[]) {
  const rowBlanked = new Set<string>();
  const totals: Array<{ place: string; erratum: string; year: string; state: string; covered: Column[] }> = [];
  for (const line of corrections) {
    if (line.action !== 'blank') continue;
    const patterns = str(line.columns).split(';');
    const covered = columns.filter((column) => patterns.some((pattern) => covers(pattern, column)));
    if (!covered.length) continue;
    const erratum = str(line.erratum_id);
    const year = str(line.Year);
    const state = str(line.State_Abbr).toUpperCase();
    if (line.level === 'row') {
      if (erratum) for (const col of covered) rowBlanked.add(`${year}|${state}|${erratum}|${col}`);
    } else if (line.level === 'county_total' || line.level === 'state_total') {
      totals.push({ place: `${year}|${line.canonical_geo_id}`, erratum, year, state, covered });
    }
  }
  const places = new Map<string, Set<Column>>();
  for (const entry of totals) {
    const missing = entry.covered.filter(
      (col) => !entry.erratum || !rowBlanked.has(`${entry.year}|${entry.state}|${entry.erratum}|${col}`),
    );
    if (!missing.length) continue;
    places.set(entry.place, new Set([...(places.get(entry.place) ?? []), ...missing]));
  }
  const none: ReadonlySet<Column> = new Set();
  return (year: number, countyOrState: string): ReadonlySet<Column> => places.get(`${year}|${countyOrState}`) ?? none;
}
