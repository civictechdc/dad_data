// How much of an area a rate must cover, and how the counts behind a rate are added up: a state's voter-weighted ratios,
// the two published removal rates, and the ballots that a provisional rate divides by. Pure arithmetic, safe in the
// browser. `offices.ts` adds up survey offices with it, and `core-store.ts` the ratios that the tables give per county.

import { computeQuantiles } from './analytics.js';
import type { Metric, Missing, Office, OfficeCounts, RateKey } from './offices.js';

export type Area = 'county' | 'state';
/** What runs elections in a state, and so what its rate is added up from. */
export type Unit = 'county' | 'town';

/** A place's number needs offices with at least this share of its voters behind it. Federal statistical policy (OMB Directive No. 2) asks as much of a survey. */
export const MIN_COVERAGE = 0.8;
/** Below this share, a county's or town's number says how much of the place it covers. */
export const MIN_FULL_COVERAGE = 0.95;
/** The same for a state, which adds up many offices. At or above it the page says nothing. */
export const MIN_FULL_STATE_COVERAGE = 0.85;
/** A state gets no rate where one county without a number has more than this share of its voters, as in MIT's Elections Performance Index. */
export const MAX_MISSING_COUNTY_SHARE = 0.15;
/** An area gets no rate where offices whose numbers contradict each other have at least this share of its voters. */
const MAX_CONTRADICTORY_SHARE = 0.2;
/** From this share on, what the offices have in common describes the area. */
export const MOST_VOTERS = 0.5;

export const noMetric = (missing: Missing, coverage = 0): Metric => ({ value: null, numerator: null, denominator: null, coverage, missing });

/** One office, town or county behind an area's rate. */
export interface Part {
  /** Its voters. */
  size: number;
  /** The county it is in, or its own code where it is in more than one. */
  county: string;
  /** Why it has no number to add, or null where it has one. */
  missing: Missing | null;
  /** Set where the area lacks its number even if it answered that the question does not apply. */
  isNeeded?: boolean;
}

export interface Coverage {
  /** The share of voters whose offices have a number. Offices with nothing to count don't lower it. */
  share: number;
  /** The share whose offices gave numbers that contradict each other. */
  contradictory: number;
  /** The share of all voters whose offices answered that the question does not apply to them. */
  notApplicable: number;
  /** The county without a number that has the most of those voters. */
  largestMissing: { county: string; share: number };
  /** Voters whose offices have no number, by reason. */
  without: ReadonlyMap<Missing, number>;
  /** Whether any office has a number. */
  hasNumbers: boolean;
}

/** An office with no mail ballots, or where a question does not apply (-88) or was not asked (-66), takes nothing away from the area's rate, unless its number `isNeeded`. */
export const takesNothingAway = (missing: Missing): boolean =>
  missing === 'none_to_count' || missing === 'not_applicable' || missing === 'not_asked';

export function coverageOf(parts: readonly Part[]): Coverage {
  const without = new Map<Missing, number>();
  const missingIn = new Map<string, number>();
  let [used, unused, voters, hasNumbers] = [0, 0, 0, false];
  for (const { size, county, missing, isNeeded } of parts) {
    voters += size;
    if (missing === null) {
      [used, hasNumbers] = [used + size, true];
      continue;
    }
    without.set(missing, (without.get(missing) ?? 0) + size);
    if (missing === 'none_to_count' || missing === 'not_asked' || (missing === 'not_applicable' && !isNeeded)) continue;
    unused += size;
    missingIn.set(county, (missingIn.get(county) ?? 0) + size);
  }
  const all = used + unused;
  let largestMissing = { county: '', share: 0 };
  for (const [county, voters] of missingIn) if (voters / all > largestMissing.share) largestMissing = { county, share: voters / all };
  return {
    share: all > 0 ? used / all : hasNumbers ? 1 : 0,
    contradictory: all > 0 ? (without.get('mismatch') ?? 0) / all : 0,
    notApplicable: voters > 0 ? (without.get('not_applicable') ?? 0) / voters : 0,
    largestMissing,
    without,
    hasNumbers,
  };
}

/**
 * Whether a question does not apply to offices with most of a state's voters. The few with a number then can't speak for
 * the state: 1 of Alabama's 67 counties had one for voters taken off for not voting in 2016. A county's towns are often
 * told to skip a question because they had nothing to count, as Wisconsin's that sent no ballots abroad, so those don't count here.
 */
const isMostlyNotApplicable = ({ notApplicable, hasNumbers }: Coverage, area: Area): boolean => area === 'state' && hasNumbers && notApplicable > MOST_VOTERS;

/** Whether the offices with a number can speak for the whole area. */
export const isEnough = (coverage: Coverage, area: Area): boolean =>
  coverage.share >= MIN_COVERAGE &&
  coverage.contradictory < MAX_CONTRADICTORY_SHARE &&
  (area === 'county' || (coverage.largestMissing.share <= MAX_MISSING_COUNTY_SHARE && !isMostlyNotApplicable(coverage, area)));

/** Why an area has no number, from the reasons of its places and the voters behind each: the one with the most voters. */
export function mainReason(without: ReadonlyMap<Missing, number>, someReported = false): Missing {
  const others = [...without].filter(([why]) => !takesNothingAway(why));
  const reasons = (others.some(([, voters]) => voters > 0) ? others : [...without]).sort((a, b) => b[1] - a[1]);
  const most = reasons[0]?.[0] ?? 'not_reported';
  // Where some of the places did report it, the area can't be said not to have.
  return (most === 'not_reported' || most === 'not_available') &&
    (someReported || reasons.some(([why]) => why !== 'not_reported' && why !== 'not_available'))
    ? 'few_offices'
    : most;
}

/** Why an area's coverage is not enough for a number. `unit` is given for a state, which names what it lacks. */
export function whyTooLittle(coverage: Coverage, unit: Unit | null): Missing {
  const { share, without, hasNumbers } = coverage;
  if (unit && isMostlyNotApplicable(coverage, 'state')) return 'mostly_not_applicable';
  // Where offices with most of the voters do have a number, what the rest lack doesn't describe the area.
  const reason = share >= MOST_VOTERS ? 'few_offices' : mainReason(without, hasNumbers);
  if (reason !== 'few_offices' || !unit) return reason;
  return unit === 'town' ? 'few_towns' : 'few_counties';
}

/** The share of voters that a number covers, where that is low enough to say so. Null otherwise: silence means nothing is wrong. */
export const partialShare = ({ value, coverage }: Pick<Metric, 'value' | 'coverage'>, area: Area): number | null =>
  value !== null && coverage < (area === 'state' ? MIN_FULL_STATE_COVERAGE : MIN_FULL_COVERAGE) ? coverage : null;

/** How a state's counties or towns spread out: the middle one, and the range of the middle half of them. */
export interface Spread {
  p25: number;
  median: number;
  p75: number;
  places: number;
  unit: Unit;
}

/** A place's ratio with the two numbers behind it. The tables give the ratio and what it divides by. */
export function ratioOf(value: number | null, base: number | null, missing: Missing = 'not_reported'): Metric {
  if (value === null) return noMetric(missing);
  const denominator = base || null;
  return { value, numerator: denominator && Math.round(value * denominator), denominator, coverage: 1, missing: null };
}

/**
 * The poll workers that a county's voters per poll worker divides by: the ones of offices that also said how many people
 * voted in person. A blank for Election Day or early voting is none only where the office said that the question doesn't
 * apply, as in `answers/tables/in_person_voters.sql`. The answer tables give the ratio and all of the county's workers, so
 * the offices give these. Null where their numbers don't come to the table's ratio.
 */
export function workersWithVoters(offices: Iterable<Pick<Office, 'pollWorkers' | 'electionDay' | 'earlyVoting' | 'notApplicable'>>, ratio: number): number | null {
  let [voters, workers] = [0, 0];
  for (const o of offices) {
    const votersBy = (way: 'electionDay' | 'earlyVoting') => o[way] ?? (o.notApplicable?.has(way) ? 0 : null);
    const [onDay, early] = [votersBy('electionDay'), votersBy('earlyVoting')];
    if (o.pollWorkers == null || onDay === null || early === null) continue;
    [voters, workers] = [voters + onDay + early, workers + o.pollWorkers];
  }
  return workers && Math.abs(voters / workers - ratio) <= ratio / 1000 ? workers : null;
}

/** A rate that comes ready-made for the whole state. Counts that don't give that rate are not shown beside it. */
export function published(rate: number | null, numerator: number | null, denominator: number | null): Metric {
  if (rate === null) return noMetric('not_reported');
  if (rate > 1) return noMetric('mismatch');
  const fits = numerator !== null && denominator && Math.abs(numerator / denominator - rate) <= 0.002;
  return { value: rate, numerator: fits ? numerator : null, denominator: fits ? denominator : null, coverage: 1, missing: null };
}

/** A county or town with its own ratio. */
export interface Place extends Omit<Part, 'missing'> {
  metric: Metric;
}

/** What a place adds to its state's ratio. One without the number that its ratio divides by adds nothing. */
export const partOfPlace = ({ metric, size, county }: Place): Part => ({ size, county, missing: metric.value !== null && !metric.denominator ? 'incomplete' : metric.missing });

/**
 * A state's ratio from its counties or towns: all of the one number over all of the other, so that every voter counts
 * once. Only places that gave both numbers are in either sum. `spread` keeps how the places differ,
 * which one place alone can't.
 */
export function weightedRatio(places: readonly Place[], unit: Unit): Metric {
  if (places.length === 0) return noMetric('no_counties');
  const coverage = coverageOf(places.map(partOfPlace));
  if (!coverage.hasNumbers || !isEnough(coverage, 'state')) return noMetric(whyTooLittle(coverage, unit), coverage.share);
  const paired = places.map((p) => p.metric).filter((m) => m.value !== null && m.denominator);
  const [numerator, denominator] = [paired.reduce((sum, m) => sum + m.numerator!, 0), paired.reduce((sum, m) => sum + m.denominator!, 0)];
  const { p25, median, p75, count } = computeQuantiles(paired.map((m) => m.value))!;
  return { value: numerator / denominator, numerator, denominator, coverage: coverage.share, missing: null, ...(count > 1 ? { spread: { p25, median, p75, places: count, unit } } : {}) };
}

/** Two ways to work out how many voters were taken off the list, and a check against active voters. */
export interface PurgeRates {
  removed: number;
  registered: number;
  /** Removed ÷ registered (R ÷ T), as the federal election agency (EAC) has it. */
  eac: number;
  /** Removed ÷ (registered + removed), or R ÷ (T + R): the people taken off are back in the list they were on. Never above the EAC's, or 100%. */
  clc: number;
  /** Removed ÷ active voters (A1b), where offices gave both. Far above the EAC's rate where much of the list is inactive. */
  active: { removed: number; voters: number; rate: number } | null;
}

export function purgeRates(offices: Iterable<Pick<OfficeCounts, 'removed' | 'registered' | 'active'>>): PurgeRates | null {
  let [removed, registered, removedOfActive, voters] = [0, 0, 0, 0];
  for (const o of offices) {
    if (o.removed == null || !o.registered) continue;
    [removed, registered] = [removed + o.removed, registered + o.registered];
    if (o.active) [removedOfActive, voters] = [removedOfActive + o.removed, voters + o.active];
  }
  if (!registered) return null;
  return {
    removed,
    registered,
    eac: removed / registered,
    clc: removed / (registered + removed),
    active: voters ? { removed: removedOfActive, voters, rate: removedOfActive / voters } : null,
  };
}

/**
 * The provisional ballots that an office decided on, which EAC Appendix D divides the rejected ones by: counted in full
 * (E1b), counted in part (E1c), rejected (E1d) and other (E1e). Null where the rate would be a false 100%: an office
 * gave its rejected ballots and no other outcome, or only zeros for the others and no number of ballots cast to confirm
 * it, or none counted in full while the outcomes leave out ballots that were cast. Null too where more were rejected
 * than cast. The answer tables have the same rule in `functions/provisional_outcomes`, and the unit test runs that
 * function's own cases here.
 */
export function provisionalOutcomes(c: OfficeCounts): number | null {
  const [inFull, rejected] = [c.provisionalCounted, c.provisionalRejected];
  const others = [inFull, c.provisionalCountedInPart, c.provisionalOther].filter((n) => n != null);
  const all = others.reduce((sum, n) => sum + n, rejected ?? 0);
  if (c.provisionalCast === 0 && all === 0) return 0;
  // A 0 for the ballots cast next to outcomes above 0 was left unanswered.
  const cast = c.provisionalCast || null;
  if (rejected == null || !others.length || rejected > (cast ?? Infinity)) return null;
  const zeroIsAnswer = rejected === 0 || all > rejected;
  return inFull || all >= (cast ?? (zeroIsAnswer ? inFull : null) ?? Infinity) ? all : null;
}

/** What an office said about its mail ballots. Null where it gave no number that can be used. */
export type MailCounts = Record<'sent' | 'returned' | 'counted' | 'rejected' | 'voters', number | null>;

/**
 * Coverage weight for an office (`T4`): uses sound registered voters, falling back to sound ballots cast.
 * Never weights coverage by a registration or ballot count that is held back as inconsistent.
 */
export function officeCoverageSize(o: {
  registered?: number | null;
  ballots?: number | null;
  held?: ReadonlySet<string>;
}): number {
  const reg = !o.held?.has('registered') && o.registered && o.registered > 0 ? o.registered : null;
  const bal = !o.held?.has('ballots') && o.ballots && o.ballots > 0 ? o.ballots : null;
  return reg ?? bal ?? 0;
}

/** How many more mail ballots were counted and rejected than came back. 0 where they fit, or where a count is missing. */
export const mailOverlap = ({ returned, counted, rejected }: Pick<MailCounts, 'returned' | 'counted' | 'rejected'>): number =>
  returned === null || counted === null || rejected === null ? 0 : Math.max(0, counted + rejected - returned);

/** Whether mail ballot counts contradict each other. `functions/impossible_mail` in SQL. Under 1% too many is said next to the rate (`mail-gap.ts`). */
export function impossibleMail({ sent, returned, counted, rejected, voters }: MailCounts): boolean {
  if (returned === null) return false;
  if (Math.max(counted ?? 0, rejected ?? 0) > returned || (sent === 0 && returned === 0 && (voters ?? 0) > 0)) return true;
  if (counted === null || rejected === null) return false;
  return counted + rejected > returned && counted + rejected >= 1.01 * returned;
}

/** Whether an office gave its counted ballots as its sent ones, as Rhode Island did in 2020. `functions/counted_as_sent` in SQL. */
export const countedAsSent = (year: number, stateAbbr: string, { sent, returned, counted, rejected }: MailCounts): boolean =>
  year === 2020 && stateAbbr === 'RI' && sent !== null && sent === counted && rejected !== null && returned === counted + rejected;

/** Whether the counts leave the share of rejected ballots unsure. `functions/mail_rejections_unsure` in SQL. */
export const mailRejectionsUnsure = (year: number, stateAbbr: string, c: MailCounts): boolean =>
  impossibleMail(c) || (c.sent !== null && c.returned !== null && c.returned > c.sent && !countedAsSent(year, stateAbbr, c));

/** The mail rates that an office's own counts rule out, for its county, its state and the country. */
export const unsureMailRates = (year: number, stateAbbr: string, c: MailCounts): RateKey[] => [
  ...(mailRejectionsUnsure(year, stateAbbr, c) ? ['mail_rejection_rate' as const] : []),
  ...(impossibleMail(c) || countedAsSent(year, stateAbbr, c) ? ['mail_return_rate' as const] : []),
];
