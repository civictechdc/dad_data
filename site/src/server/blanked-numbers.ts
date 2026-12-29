// Which numbers of the survey table the list of corrections leaves out (`answers/assets/corrections.csv`). The answer
// tables leave them out themselves. This is for pages that read the survey table, and it finds an office as
// `answers/tables/jurisdictions.sql` does. No input or output of its own.

import { str } from './core-store.js';

type Row = Readonly<Record<string, unknown>>;

/** A pattern is one column, or the start of several with a star after it. */
export const covers = (pattern: string, column: string) => (pattern.endsWith('*') ? column.startsWith(pattern.slice(0, -1)) : pattern === column);

/** An office of one year. Some have no code, and some codes have two offices, so it takes the name too. */
const officeKey = (r: Row) => [r.Year, r.State_Abbr, r.FIPSCode, r.Jurisdiction_Name].map((part) => str(part).toUpperCase()).join('|');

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
