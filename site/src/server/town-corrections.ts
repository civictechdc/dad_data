// Corrections to a town's row: the code to match its office by, numbers whose mark was taken back, and wrong counts.

import { MIN_TOWN_BASE, townCounts, TOWN_RATES, type CoreStore } from './core-store.js';
import { wrongCounts, type OfficialCounts } from './held-back.js';
import { addUp, kindOf, RATES, whyUnusable, type Office, type RateKey } from './offices.js';
import type { VcuJurisdictionRow } from './types.js';

const townHistoryCache = new WeakMap<CoreStore, Map<string, VcuJurisdictionRow[]>>();

/** Every year on record for each city, town or other local election office, newest first. */
export function townHistories(store: CoreStore): Map<string, VcuJurisdictionRow[]> {
  let byId = townHistoryCache.get(store);
  if (!byId) {
    byId = new Map();
    for (const v of store.vcuRows) {
      const id = v.canonicalGeoId.toUpperCase();
      byId.set(id, [...(byId.get(id) ?? []), v]);
    }
    for (const rows of byId.values()) rows.sort((a, b) => b.year - a.year);
    townHistoryCache.set(store, byId);
  }
  return byId;
}

/** Two towns of Maine have each other's codes in the survey. By name, their codes from the Census Bureau's 2020 list of county subdivisions. */
const OWN_CODE: Record<string, string> = { 'ME:OLD TOWN': '2301955225', 'ME:OLD ORCHARD BEACH': '2303155085' };

/**
 * The code to match an office by. The survey table and the reporting score keep the swapped codes as they were filed, and the
 * town table has each town's own. So both sides of a match go by this one.
 */
export const matchCode = (stateAbbr: string, name: string, code: string): string =>
  OWN_CODE[`${stateAbbr}:${name.trim().toUpperCase()}`] ?? code;

/** A town's numbers, by the name that its office has for them. */
export const TOWN_NUMBERS = {
  registeredVoters: 'registered',
  turnoutTotal: 'ballots',
  removTot: 'removed',
  removA12e: 'removedNotVoting',
  mailTrans: 'mailSent',
  mailRet: 'mailReturned',
  mailRej: 'mailRejected',
  provTot: 'provisionalCast',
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
    if (v[field] != null || office[count] == null || office.held.has(kind)) continue;
    v[field] = office[count];
    for (const key of Object.keys(tables) as RateKey[]) if (tables[key] === null && RATES[key].uses.includes(kind)) delete tables[key];
  }
  if (v.provCounted == null && office.provisionalCounted != null && !office.held.has('provisional_counted')) {
    v.provCounted = office.provisionalCounted;
  }
  if (v.provCountedInPart == null && office.provisionalCountedInPart != null && !office.held.has('provisional_counted_in_part')) {
    v.provCountedInPart = office.provisionalCountedInPart;
  }
  if (v.provOther == null && office.provisionalOther != null && !office.held.has('provisional_other')) {
    v.provOther = office.provisionalOther;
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
  if (held.has('provisional_cast')) v.provTot = null;
  if (held.has('election_day') || held.has('early_voting') || held.has('poll_workers')) v.votersPerPollworker = null;
}

export type TableRates = Partial<Record<RateKey, number | null>>;

/**
 * The answer tables leave out rates that these counts alone don't show to be wrong, such as a state whose offices all
 * wrote zero. Marks those offices, so that no page counts them. In a county with several offices, the tables also leave
 * a rate out where one with a tenth of the voters has no usable number, which says nothing about the others. `isElsewhere`
 * tells whether they have the rate for any county of the state. Where they don't, the gap is about all of its offices.
 */
export function rejectWithTables(offices: readonly Office[], rates: TableRates | undefined, isElsewhere: (key: RateKey) => boolean = () => false): void {
  // The town table has no rate for people removed for not voting. A wrong count of all removals spoils it too.
  if (rates && !('nonvoting_removal_rate' in rates) && rates.purge_rate === null && offices.every((o) => whyUnusable(o, 'purge_rate', o.held) === null)) {
    rates.nonvoting_removal_rate = null;
  }
  for (const [key, rate] of Object.entries(rates ?? {}) as Array<[RateKey, number | null]>) {
    if (rate !== null || (isElsewhere(key) && addUp(offices, key).coverage < 0.9)) continue;
    for (const o of offices) {
      // The tables may not have the state's own count yet.
      if (!RATES[key].uses.some((count) => o.official.has(count)) && whyUnusable(o, key, o.held) === null) o.rejected.add(key);
    }
  }
}
