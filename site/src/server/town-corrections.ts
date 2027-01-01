// Towns the federal survey lists under another town's code, in every year that lists towns. The site puts each one
// back under its own code and county, and moves its counts between the two county totals. Nothing here applies once
// the source tables carry the right codes (eavs/assets/historical_geo_overrides.csv).

import { MIN_TOWN_BASE, townCounts, TOWN_RATES, type CountyYearRecord } from './core-store.js';
import { wrongCounts, type OfficialCounts } from './held-back.js';
import { kindOf, RATES, whyUnusable, type Office, type RateKey } from './offices.js';
import type { VcuJurisdictionRow } from './types.js';

interface TownCode {
  id: string;
  countyFips: string;
}

/** By state and name as the survey writes it. Codes from the Census Bureau's 2020 list of county subdivisions. */
const OWN_CODE = new Map<string, TownCode>([
  ['ME:OLD TOWN', { id: '2301955225', countyFips: '23019' }],
  ['ME:OLD ORCHARD BEACH', { id: '2303155085', countyFips: '23031' }],
]);

export interface MovedTown {
  town: VcuJurisdictionRow;
  /** The county whose published total counts this town by mistake. */
  fromCounty: string;
}

/** The town's own code and county, when the survey lists it under another town's. */
export function ownCode(stateAbbr: string, reportedName: string, reportedId: string): TownCode | null {
  const own = OWN_CODE.get(`${stateAbbr}:${reportedName.trim().toUpperCase()}`);
  return own && own.id !== reportedId ? own : null;
}

/**
 * The code to match an office by. The survey table keeps the swapped code as it was filed, and so does the reporting score.
 * The town table has the town's own code since the release of January 1, 2027. So both sides of a match go by this one.
 */
export const matchCode = (stateAbbr: string, name: string, code: string): string => ownCode(stateAbbr, name, code)?.id ?? code;

const add = (total: number | null, n: number | null | undefined, sign: 1 | -1): number | null =>
  total === null ? null : total + sign * (n ?? 0);

function moveCounts(c: CountyYearRecord, t: VcuJurisdictionRow, sign: 1 | -1): void {
  c.registTot = add(c.registTot, t.registeredVoters, sign);
  c.removTot = add(c.removTot, t.removTot, sign);
  c.removA12e = add(c.removA12e, t.removA12e, sign);
  c.turnoutTot = add(c.turnoutTot, t.turnoutTotal, sign);
  c.mailTrans = add(c.mailTrans, t.mailTrans, sign);
  c.mailRet = add(c.mailRet, t.mailRet, sign);
  c.mailRej = add(c.mailRej, t.mailRej, sign);
  c.provRej = add(c.provRej, t.provRej, sign);
}

/** Moves the towns between their counties' totals. */
export function moveTownsToOwnCounty(moved: MovedTown[], counties: Map<string, CountyYearRecord>): void {
  const changed = new Set<CountyYearRecord>();
  for (const { town, fromCounty } of moved) {
    const from = counties.get(`${town.year}:${fromCounty}`);
    const to = counties.get(`${town.year}:${town.countyFips}`);
    if (!from || !to) continue;
    moveCounts(from, town, -1);
    moveCounts(to, town, 1);
    changed.add(from).add(to);
  }
  for (const c of changed) {
    // The town rows don't carry these counts, so the county's can't be put right here.
    c.registActv = c.removMoved = c.removDeath = c.confNotcTot = null;
    c.mailRejLate = c.mailRejNoSig = c.mailRejMismatch = c.mailRejReasons = null;
    c.electionDayVoters = c.earlyVoters = c.votersPerPollworker = c.pollingPlaces = c.siteLoadSpikePct = null;
    c.dropboxes = null;
    c.townsMovedNote =
      "The federal survey lists Old Town and Old Orchard Beach under each other's codes. We put each town back in its own county. Until the source tables do the same, we leave out this county's numbers on polling places, poll workers, drop boxes and why mail ballots were rejected.";
  }
}

/** A town's numbers, by the name that its office has for them. */
export const TOWN_NUMBERS = {
  registeredVoters: 'registered',
  turnoutTotal: 'ballots',
  removTot: 'removed',
  removA12e: 'removedNotVoting',
  mailTrans: 'mailSent',
  mailRet: 'mailReturned',
  mailRej: 'mailRejected',
} as const;

/**
 * The town table leaves marked numbers out. Where a mark was taken back after the last data release, the number is still
 * blank there, with every rate that uses it. The survey table has it.
 */
export function giveBackUnmarked(
  v: VcuJurisdictionRow,
  tables: Partial<Record<RateKey, number | null>>,
  office: Office,
): void {
  for (const [field, count] of Object.entries(TOWN_NUMBERS) as Array<[keyof typeof TOWN_NUMBERS, (typeof TOWN_NUMBERS)[keyof typeof TOWN_NUMBERS]]>) {
    const kind = kindOf(count);
    if (v[field] !== null || office[count] == null || office.held.has(kind)) continue;
    v[field] = office[count];
    for (const key of Object.keys(tables) as RateKey[]) if (tables[key] === null && RATES[key].uses.includes(kind)) delete tables[key];
  }
}

/** Takes the wrong numbers off a town, and works its rates out from the rest. `ruledOut` has the rates that its own counts contradict. */
export function finishTown(
  v: VcuJurisdictionRow,
  tables: Partial<Record<RateKey, number | null>>,
  ruledOut?: ReadonlySet<RateKey>,
): void {
  const official = v.heldBack?.official;
  v.turnoutTotal = official?.ballots ?? v.turnoutTotal;
  v.mailRej = official?.mail_rejected ?? v.mailRej;
  const held = wrongCounts(v.heldBack);
  for (const [key, field] of Object.entries(TOWN_RATES) as Array<[keyof typeof TOWN_RATES, (typeof TOWN_RATES)[keyof typeof TOWN_RATES]]>) {
    const [counts, { part, whole, scale }] = [townCounts(v), RATES[key]];
    // The tables may not have the state's own count yet.
    const isOurs = RATES[key].uses.some((count) => official?.[count as keyof OfficialCounts] !== undefined);
    const spoiled = !isOurs && tables[key === 'nonvoting_removal_rate' ? 'purge_rate' : key] === null && !whyUnusable(counts, key === 'nonvoting_removal_rate' ? 'purge_rate' : key, held);
    const usable = !spoiled && !ruledOut?.has(key) && !whyUnusable(counts, key, held) && counts[whole]! >= MIN_TOWN_BASE;
    v[field] = usable ? (counts[part]! / counts[whole]!) * scale : null;
  }
  if (held.has('registered')) v.registeredVoters = null;
  if (held.has('removed')) v.removTot = null;
  if (held.has('removed_not_voting')) v.removA12e = null;
  if (held.has('ballots')) v.turnoutTotal = v.votersPerPollworker = null;
  if (held.has('mail_sent')) v.mailTrans = null;
  if (held.has('mail_returned')) v.mailRet = null;
  if (held.has('mail_rejected')) v.mailRej = null;
  if (held.has('election_day') || held.has('early_voting') || held.has('poll_workers')) v.votersPerPollworker = null;
}
