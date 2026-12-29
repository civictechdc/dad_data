// Survey corrections and cross-election county matching for the address-check comparison.
import { normalizeFips, str } from './core-store.js';

const TRACKED_NOTICE_FIELDS = [
  'regist_tot',
  'confnotc_tot',
  'confnotc_unret',
  'remov_moved',
] as const;
export type NoticeField = typeof TRACKED_NOTICE_FIELDS[number];

const patternCovers = (pattern: string, col: string) =>
  pattern.endsWith('*') ? col.startsWith(pattern.slice(0, -1)) : pattern === col;

interface CorrectionBlankIndex {
  readonly officeCounty: Map<string, string>;
  readonly rowByFips: Map<string, Set<NoticeField>>;
  readonly rowByName: Map<string, Set<NoticeField>>;
  readonly countyTotal: Map<string, Set<NoticeField>>;
  readonly stateTotal: Map<string, Set<NoticeField>>;
}

export function buildCorrectionBlankIndex(
  corrections: readonly Record<string, string>[],
): CorrectionBlankIndex {
  const officeCounty = new Map<string, string>();
  const rowByFips = new Map<string, Set<NoticeField>>();
  const rowByName = new Map<string, Set<NoticeField>>();
  const countyTotal = new Map<string, Set<NoticeField>>();
  const stateTotal = new Map<string, Set<NoticeField>>();

  const add = (map: Map<string, Set<NoticeField>>, key: string, fields: readonly NoticeField[]) => {
    let set = map.get(key);
    if (!set) {
      set = new Set<NoticeField>();
      map.set(key, set);
    }
    for (const f of fields) set.add(f);
  };

  for (const c of corrections) {
    if (str(c.action) !== 'blank') continue;
    const yr = Number(c.Year);
    if (yr !== 2020 && yr !== 2024) continue;
    const st = str(c.State_Abbr).toUpperCase();
    if (!st) continue;
    const patterns = str(c.columns)
      .split(';')
      .map((s) => s.trim())
      .filter(Boolean);
    const matched = TRACKED_NOTICE_FIELDS.filter((f) => patterns.some((p) => patternCovers(p, f)));
    if (matched.length === 0) continue;

    const level = str(c.level);
    if (level === 'state_total') {
      add(stateTotal, `${yr}:${st}`, matched);
    } else if (level === 'county_total') {
      const geo = normalizeFips(c.canonical_geo_id);
      if (geo.length === 5) add(countyTotal, `${yr}:${st}:${geo}`, matched);
    } else if (level === 'row') {
      const fips = str(c.FIPSCode).trim();
      const name = str(c.Jurisdiction_Name).trim().toUpperCase();
      if (fips) {
        const key = `${yr}:${st}:${fips}`;
        const county = normalizeFips(c.canonical_geo_id);
        if (/^\d{5}$/.test(county)) officeCounty.set(key, county);
        add(rowByFips, key, matched);
      } else if (name) add(rowByName, `${yr}:${st}:${name}`, matched);
    }
  }
  return { officeCounty, rowByFips, rowByName, countyTotal, stateTotal };
}

export function isFieldBlanked(
  idx: CorrectionBlankIndex,
  year: 2020 | 2024,
  stateAbbr: string,
  rawFips: string,
  rawName: string,
  countyFips: string,
  field: NoticeField,
): boolean {
  if (rawFips && idx.rowByFips.get(`${year}:${stateAbbr}:${rawFips}`)?.has(field)) return true;
  if (rawName && idx.rowByName.get(`${year}:${stateAbbr}:${rawName.toUpperCase()}`)?.has(field)) return true;
  return idx.countyTotal.get(`${year}:${stateAbbr}:${countyFips}`)?.has(field) ?? false;
}

/** Both sums use exactly the same counties. A partial multi-office county is missing for that year. */
export function matchMovedCounties(
  before: ReadonlyMap<string, number | null>,
  after: ReadonlyMap<string, number | null>,
) {
  const counties = new Set([...before.keys(), ...after.keys()]);
  let moved2020 = 0, moved2024 = 0, matchedCount = 0;
  for (const county of counties) {
    const a = before.get(county);
    const b = after.get(county);
    if (a == null || b == null) continue;
    moved2020 += a;
    moved2024 += b;
    matchedCount++;
  }
  return { moved2020, moved2024, matchedCount, totalCount: counties.size };
}
