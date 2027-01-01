// Office-to-county lookup and cross-election county matching for the address-check comparison.
import { normalizeFips, str } from './core-store.js';
import { officeCode } from './held-back.js';

/** What became of a notice, apart from nobody replying (`confnotc_unret`) and the post office sending it back (`confnotc_udeliv`). */
const OTHER_OUTCOMES = [
  'confnotc_nochange', 'confnotc_update', 'confnotc_invalid', 'confnotc_oth1', 'confnotc_oth2', 'confnotc_oth3',
] as const;

/** Why notices were sent, which only surveys from 2024 on ask. The 2020 survey asked for notices of these two kinds alone. */
const MOVED_OR_NOT_VOTED = ['confrsn_moved', 'confrsn_undeliv', 'confrsn_license', 'confrsn_novote'] as const;
const OTHER_REASONS = [
  'confrsn_nocontct', 'confrsn_convic', 'confrsn_voterreq', 'confrsn_incomp', 'confrsn_death', 'confrsn_routine',
  'confrsn_duplicate', 'confrsn_oth1', 'confrsn_oth2', 'confrsn_oth3',
] as const;

export const TRACKED_NOTICE_FIELDS = [
  'regist_tot', 'confnotc_tot', 'confnotc_unret', 'confnotc_udeliv', ...OTHER_OUTCOMES, 'remov_moved',
  ...MOVED_OR_NOT_VOTED, ...OTHER_REASONS,
] as const;

/**
 * An office's notices to voters who may have moved or hadn't voted. It is a minimum: a notice without a reason, or with
 * one in the office's own words, isn't in it. Where the reasons add up to more than the notices sent, a notice stands
 * under several, so none of them count. Null when the office gave no reasons.
 */
export function movedOrNotVotedNotices(field: (name: (typeof TRACKED_NOTICE_FIELDS)[number]) => number | null): number | null {
  const reasons = [...MOVED_OR_NOT_VOTED, ...OTHER_REASONS].flatMap((name) => field(name) ?? []);
  if (!reasons.length) return null;
  const all = reasons.reduce((sum, n) => sum + n, 0);
  return all > (field('confnotc_tot') ?? 0) ? 0 : MOVED_OR_NOT_VOTED.reduce((sum, name) => sum + (field(name) ?? 0), 0);
}

/**
 * Notices nobody replied to, together with those the post office sent back. Offices split the two differently, so only
 * the sum compares. An office that left the second number out has it inside the first when its answers account for every
 * notice it sent (599 of 698 such offices in 2020, to the notice). Otherwise we can't tell, and it has no count.
 */
export function unansweredNotices(field: (name: (typeof TRACKED_NOTICE_FIELDS)[number]) => number | null): number | null {
  const nobody = field('confnotc_unret');
  const sentBack = field('confnotc_udeliv');
  if (nobody === null || sentBack !== null) return nobody === null ? null : nobody + sentBack!;
  const accounted = OTHER_OUTCOMES.reduce((sum, name) => sum + (field(name) ?? 0), nobody);
  return accounted >= (field('confnotc_tot') ?? Infinity) ? nobody : null;
}

/** Key an office by year, state, FIPS code (treating 'NA' as empty), and uppercased name so shared codes never collide. */
export const officeCountyKey = (year: number | string, stateAbbr: string, fips: string, name: string): string =>
  `${year}:${stateAbbr.trim().toUpperCase()}:${officeCode(fips, '')}:${name.trim().toUpperCase()}`;

/** Resolve 2020/2024 row corrections carrying a 5-digit county FIPS (incl. CT planning regions). */
export function buildOfficeCountyMap(corrections: readonly Record<string, string>[]): Map<string, string> {
  const officeCounty = new Map<string, string>();
  for (const c of corrections) {
    if (str(c.action) !== 'blank' || str(c.level) !== 'row') continue;
    const yr = Number(c.Year);
    if (yr !== 2020 && yr !== 2024) continue;
    const st = str(c.State_Abbr).toUpperCase();
    const fips = str(c.FIPSCode).trim();
    const county = normalizeFips(c.canonical_geo_id);
    if (st && fips && /^\d{5}$/.test(county)) {
      officeCounty.set(officeCountyKey(yr, st, fips, str(c.Jurisdiction_Name)), county);
    }
  }
  return officeCounty;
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
