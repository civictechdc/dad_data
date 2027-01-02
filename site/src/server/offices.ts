// Which local offices count toward a rate, and what the rate is. Every page, map, ranking and download gets its
// survey rates here: one office's own rate, or the offices of a county, a state or the country added up.

import { classifyEavsSentinel, cleanNumeric, MUNICIPALITY_EAVS_STATES, STATEWIDE_EAVS_STATES } from './analytics.js';
import type { FiledCounts, HeldCount, OfficialCounts } from './held-back.js';
import { coverageOf, isEnough, MIN_FULL_COVERAGE, noMetric, whyTooLittle, type Area, type Part, type Spread } from './state-rate-math.js';
import type { WithBasis } from './turnout.js';

export { mainReason, MIN_COVERAGE, MIN_FULL_COVERAGE, noMetric } from './state-rate-math.js';

/** One office's answers, by survey column. Null means blank. */
export const OFFICE_COLUMNS = {
  registered: 'regist_tot',
  active: 'regist_actv',
  removed: 'remov_tot',
  removedNotVoting: 'remov_novote',
  ballots: 'turnout_tot',
  electionDay: 'turnout_ed',
  earlyVoting: 'turnout_ev',
  mailSent: 'mail_trans_tot',
  mailReturned: 'mail_ret',
  mailRejected: 'mail_rej_tot',
  abroadSent: 'trans_tot',
  abroadReturned: 'retrn_tot',
  abroadRejected: 'rej_tot',
  provisionalCast: 'prov_tot',
  provisionalRejected: 'prov_rej',
  provisionalCounted: 'prov_countfull',
  provisionalCountedInPart: 'prov_countpart',
  provisionalOther: 'prov_oth',
  dropBoxes: 'dropbox_tot',
  pollingPlaces: 'pollplace_ed_tot',
  pollWorkers: 'pworker_tot',
} as const;

/** Answers with no line of their own on a page. Two tell whether an office's mail ballots contradict each other, and `drop-boxes.ts` uses the third. */
export const CHECK_COLUMNS = { mailCounted: 'mail_count', mailVoters: 'turnout_mail', dropBoxesEarly: 'dropbox_ev_tot' } as const;

/** The survey's counts, and two that are worked out: `provisionalOutcomes` in `state-rate-math.ts` and `dropBoxesCompared` in `drop-boxes.ts`. */
export type Count = keyof typeof OFFICE_COLUMNS | keyof typeof CHECK_COLUMNS | 'provisionalOutcomes' | 'dropBoxesCompared';
export type OfficeCounts = Partial<Record<Count, number | null>>;

export type RateKey =
  | 'mail_rejection_rate'
  | 'mail_return_rate'
  | 'purge_rate'
  | 'nonvoting_removal_rate'
  | 'provisional_rejection_per_1k'
  | 'provisional_share_rejected'
  | 'uocava_return_rate'
  | 'uocava_rejection_rate'
  | 'turnout_of_registered'
  | 'voters_per_polling_place'
  | 'dropboxes_per_100k';

interface RateSpec {
  part: Count;
  whole: Count;
  scale: number;
  /** Whether the part can't be larger than the whole. */
  isShare: boolean;
  /** Kinds of numbers that spoil this rate when one is left out as wrong. */
  uses: HeldCount[];
  /** Set when an office has too little of the thing for a rate to say anything. */
  tooFew?: (c: OfficeCounts) => boolean;
  /** Elections whose counts were checked for mistakes. Every one, unless this says otherwise. */
  checked?: (year: number) => boolean;
  /** Those elections, in words. */
  checkedYears?: string;
  /** The part can't be larger than this count of the same office either, unless that one is known to be wrong. */
  within?: Count;
  /** Set where every office with the whole has the part too, if only 0. An answer that it does not apply (-88) is then a number that the area lacks. */
  alwaysApplies?: true;
}

/**
 * Elections for which the answer tables count each county's Election Day polling places. They drop counts that are
 * clearly typing mistakes. Offices reported polling places in 2008 to 2018 and 2022 too, but those answers are
 * unchecked: the ones for 2018 add up to over a million places.
 */
export const POLLING_PLACE_YEARS: readonly number[] = [2020, 2024];
/** The first election for which the answer tables checked the counts of ballots from abroad. */
const ABROAD_CHECKED_SINCE = 2020;
/** Where fewer ballots than this were cast in person on Election Day, voters per polling place says nothing. */
const MIN_ELECTION_DAY_SHARE = 0.01;

export const RATES: Record<RateKey, RateSpec> = {
  mail_rejection_rate: { part: 'mailRejected', whole: 'mailReturned', scale: 1, isShare: true, uses: ['mail_returned', 'mail_rejected'] },
  mail_return_rate: { part: 'mailReturned', whole: 'mailSent', scale: 1, isShare: true, uses: ['mail_sent', 'mail_returned'] },
  purge_rate: { part: 'removed', whole: 'registered', scale: 1, isShare: true, uses: ['removed', 'registered'], alwaysApplies: true },
  nonvoting_removal_rate: { part: 'removedNotVoting', whole: 'registered', scale: 1, isShare: true, uses: ['removed_not_voting', 'registered'], within: 'removed' },
  provisional_rejection_per_1k: { part: 'provisionalRejected', whole: 'ballots', scale: 1000, isShare: true, uses: ['ballots', 'provisional'], within: 'provisionalCast' },
  provisional_share_rejected: { part: 'provisionalRejected', whole: 'provisionalOutcomes', scale: 1, isShare: true, uses: ['provisional', 'provisional_counted', 'provisional_counted_in_part', 'provisional_other'] },
  turnout_of_registered: { part: 'ballots', whole: 'registered', scale: 1, isShare: true, uses: ['ballots', 'registered'] },
  uocava_return_rate: { part: 'abroadReturned', whole: 'abroadSent', scale: 1, isShare: true, uses: ['abroad_sent', 'abroad_returned'], checked: (year) => year >= ABROAD_CHECKED_SINCE, checkedYears: `${ABROAD_CHECKED_SINCE} and later` },
  uocava_rejection_rate: { part: 'abroadRejected', whole: 'abroadReturned', scale: 1, isShare: true, uses: ['abroad_returned', 'abroad_rejected'], checked: (year) => year >= ABROAD_CHECKED_SINCE, checkedYears: `${ABROAD_CHECKED_SINCE} and later` },
  voters_per_polling_place: { part: 'electionDay', whole: 'pollingPlaces', scale: 1, isShare: false, uses: ['election_day', 'polling_places'], checked: (year) => POLLING_PLACE_YEARS.includes(year), checkedYears: POLLING_PLACE_YEARS.join(' and '), tooFew: (c) => (c.electionDay ?? 0) <= MIN_ELECTION_DAY_SHARE * (c.ballots ?? 0) },
  dropboxes_per_100k: { part: 'dropBoxesCompared', whole: 'active', scale: 100_000, isShare: true, uses: ['active', 'drop_boxes', 'drop_boxes_early'] },
};

/** Whether that election's answers were checked for mistakes, so that the rate can be shown. */
export const isChecked = (key: RateKey, year: number): boolean => RATES[key].checked?.(year) ?? true;
export const isRateKey = (key: string): key is RateKey => key in RATES;

/** Why there is no rate. Each has its own wording, so a page never says "not reported" about a number an office sent in, and never conflates "does not apply" (-88) with "not available" (-99) or zero. */
export type Missing =
  | 'not_reported'
  /** Statutorily or structurally inapplicable (EAVS -88, no-registration ND, prohibited drop boxes, or Election Day items in an all-mail state without separate counts). */
  | 'not_applicable'
  /** Offices with most of an area's voters answered -88, so the few with a number can't speak for the area. */
  | 'mostly_not_applicable'
  /** Reported as EAVS -99 ("not available"), kept distinct from zero and from "does not apply". */
  | 'not_available'
  /** Reported as EAVS -66 ("not asked" in that survey year), kept distinct from zero and blanks. */
  | 'not_asked'
  /** Worked out from a number that the list of known errors says is wrong. The page shows that number, marked. */
  | 'inconsistent'
  /** The number of poll workers is the same multiple of the precincts or polling places in nearly all of the state. */
  | 'worked_out'
  /** Reported, but the numbers contradict each other. */
  | 'mismatch'
  /** Reported as zero of the thing the rate divides by, such as no mail ballots sent back. */
  | 'none_to_count'
  /** One of the counts behind the rate was not reported. */
  | 'incomplete'
  /** Reported by offices with too few of the area's voters. A state names what it lacks: counties, or towns where those run elections. */
  | 'few_offices'
  | 'few_counties'
  | 'few_towns'
  /** Reported, but too small for a rate to mean much. */
  | 'too_small'
  /** Too few people answered the survey that this comes from. */
  | 'few_answers'
  /** Reported, but not checked for mistakes that year. */
  | 'other_years'
  /** Worked out from a state's counties, and the state files one report. */
  | 'no_counties';

export interface Metric extends WithBasis {
  value: number | null;
  numerator: number | null;
  denominator: number | null;
  /** The share of the area's voters whose offices are in the value. */
  coverage: number;
  missing: Missing | null;
  /** What about all the offices did file, where only the number that the rate divides by is missing. */
  filed?: number;
  /** For a state's ratio: how its counties or towns differ. */
  spread?: Spread;
}

/** The id of an office's row in the survey table. Use it whole: it ends in a number because two rows can have the same code and name. */
export const officeRow = (r: Record<string, unknown>) => String(r.eavs_row_id);

export interface Office extends OfficeCounts {
  /** Inactive voters. Only for telling whether the registered voters leave them out, so no page shows or marks this number. */
  inactive?: number | null;
  /** Its precincts. Only for telling whether its polling places are a count of their own, so no page marks this number. */
  precincts?: number | null;
  /** True when `regist_inctv` is blanked in `corrections.csv`, so `inactive` must not be trusted for active-only checks. */
  inactiveHeld?: boolean;
  year: number;
  stateAbbr: string;
  /** The survey's code for the office. */
  code: string;
  /** Its row in the survey table, as `officeRow` has it. */
  surveyRow: string;
  name: string;
  /** Null where the office covers more than one county, or its county isn't known. */
  countyFips: string | null;
  /** True for a row that covers the whole state, such as Alaska's one report. */
  statewide: boolean;
  /** Numbers that are wrong for this office. */
  held: ReadonlySet<HeldCount>;
  /** Of those, the numbers that are wrong for its county too. The rest only sit on the row of another office there. */
  heldInCounty: ReadonlySet<HeldCount>;
  /** And those that are wrong for the state too. */
  heldInState: ReadonlySet<HeldCount>;
  /** Numbers where the state's own count takes the place of the survey's. */
  official: ReadonlySet<HeldCount>;
  /** The survey's own numbers in those places. */
  replaced: OfficialCounts;
  /** Rates that its mail ballots contradict, or that the published answer tables reject for a reason that isn't in these counts. */
  rejected: Set<RateKey>;
  /** Counts that do not apply by statute or EAVS -88 ("does not apply"), kept distinct from -99 ("not available") and genuine 0. */
  notApplicable?: Set<Count>;
  /** Counts marked EAVS -99 ("not available"), kept distinct from -88 ("does not apply") and blanks. */
  notAvailable?: Set<Count>;
  /** Counts marked EAVS -66 ("not asked"), kept distinct from -88, -77, -99, and blanks. */
  notAsked?: Set<Count>;
  /** Counts that the office gave as worked-out (`legal_minimum`) numbers, which the answer tables read as no answer. They are null here. */
  readAsNone?: ReadonlySet<Count>;
  /** Voters, for weighing offices against each other. */
  size: number;
}

/**
 * Reads an office's counts from a survey row, and decodes all 4 EAVS missingness codes
 * (-66 not asked, -77 valid skip, -88 does not apply, -99 not available).
 * Valid reported 0 counts (such as unorganized NH/ME towns with 0 registered voters or 0 ballots)
 * are preserved as 0; rate denominators require > 0 in `whyUnusable` and `addUp`.
 */
export function readCounts(row: Record<string, unknown>, codes?: Record<string, unknown>): OfficeCounts & Pick<Office, 'inactive' | 'precincts' | 'notApplicable' | 'notAvailable' | 'notAsked'> {
  const counts: OfficeCounts = {};
  const notApplicable = new Set<Count>();
  const notAvailable = new Set<Count>();
  const notAsked = new Set<Count>();
  for (const [name, column] of Object.entries(OFFICE_COLUMNS)) {
    const countKey = name as Count;
    const raw = row[column];
    const sentinel = classifyEavsSentinel(raw ?? codes?.[column]);
    // Decode all 4 EAVS sentinel codes: -88/-77 -> not_applicable, -99 -> not_available, -66 -> not_asked.
    if (sentinel === 'not_applicable' || sentinel === 'valid_skip') notApplicable.add(countKey);
    else if (sentinel === 'not_available') notAvailable.add(countKey);
    else if (sentinel === 'not_asked') notAsked.add(countKey);
    counts[countKey] = cleanNumeric(raw);
  }
  for (const [name, column] of Object.entries(CHECK_COLUMNS)) counts[name as Count] = cleanNumeric(row[column]);
  const earlySentinel = classifyEavsSentinel(row.dropbox_ev_tot ?? codes?.dropbox_ev_tot);
  if (earlySentinel === 'not_applicable' || earlySentinel === 'valid_skip') notApplicable.add('dropBoxesEarly');
  else if (earlySentinel === 'not_available') notAvailable.add('dropBoxesEarly');
  else if (earlySentinel === 'not_asked') notAsked.add('dropBoxesEarly');
  if (counts.dropBoxesEarly == null && counts.dropBoxes == null) {
    for (const said of [notApplicable, notAvailable, notAsked]) {
      if (said.has('dropBoxesEarly') || said.has('dropBoxes')) said.add('dropBoxesCompared');
    }
  }
  return { ...counts, inactive: cleanNumeric(row.regist_inctv), precincts: cleanNumeric(row.precinct_tot), notApplicable, notAvailable, notAsked };
}

/** True when an EAVS row represents a whole state (never Wisconsin multi-county cities 53000/33000). */
export function isOfficeStatewide(
  stateAbbr: string,
  code: string,
  inCounty: string | null,
  hasTownCounty: boolean,
): boolean {
  return (
    STATEWIDE_EAVS_STATES.has(stateAbbr) ||
    (!inCounty && !hasTownCounty && !MUNICIPALITY_EAVS_STATES.has(stateAbbr) && /^\d\d0*$/.test(code))
  );
}

/** True when an office row covers the whole state for this rate (including Maine's UOCAVA-only office 23). */
export function isStatewideForRate(o: Pick<Office, 'statewide' | 'stateAbbr' | 'code'>, key: RateKey): boolean {
  if (o.statewide) return true;
  return o.stateAbbr === 'ME' && o.code === '23' && (key === 'uocava_return_rate' || key === 'uocava_rejection_rate');
}

/** The kind that the list of wrong numbers files a count under: `mailReturned` is `mail_returned`, `provisionalCast` is `provisional_cast`. */
export const kindOf = (count: Count) =>
  (count === 'provisionalCast'
    ? 'provisional_cast'
    : /^provisional(Rejected|Outcomes)$/.test(count)
      ? 'provisional'
      : count === 'dropBoxesCompared'
        ? 'drop_boxes_early'
        : count.replace(/[A-Z]/g, (letter) => `_${letter.toLowerCase()}`)) as HeldCount;

/** The answer behind each kind of number. "mail" and "polling" are groups, and their parts are here one by one. */
const FILED: ReadonlyArray<[HeldCount, Count]> = [
  ['registered', 'registered'],
  ['active', 'active'],
  ['removed', 'removed'],
  ['removed_not_voting', 'removedNotVoting'],
  ['ballots', 'ballots'],
  ['election_day', 'electionDay'],
  ['early_voting', 'earlyVoting'],
  ['mail_sent', 'mailSent'],
  ['mail_returned', 'mailReturned'],
  ['mail_rejected', 'mailRejected'],
  ['polling_places', 'pollingPlaces'],
  ['poll_workers', 'pollWorkers'],
  ['drop_boxes', 'dropBoxes'],
  ['drop_boxes_early', 'dropBoxesEarly'],
  ['provisional_cast', 'provisionalCast'],
  ['provisional', 'provisionalRejected'],
  ['provisional_counted', 'provisionalCounted'],
  ['provisional_counted_in_part', 'provisionalCountedInPart'],
  ['provisional_other', 'provisionalOther'],
  ['abroad_sent', 'abroadSent'],
  ['abroad_returned', 'abroadReturned'],
  ['abroad_rejected', 'abroadRejected'],
];

/** An office's number as the survey table has it, even where the state's own count takes its place. */
export const surveyNumber = (o: Office, count: Count): number | null =>
  (o.official.has(kindOf(count)) ? o.replaced[kindOf(count) as keyof OfficialCounts] : o[count]) ?? null;

/** The numbers of these kinds as the federal file has them, added up over the offices. Blanks are left out. */
export function filedCounts(offices: readonly Office[], kinds: readonly HeldCount[]): FiledCounts {
  const filed: FiledCounts = {};
  for (const [kind, count] of FILED) {
    if (!kinds.includes(kind)) continue;
    const answers = offices.flatMap((o) => surveyNumber(o, count) ?? []);
    if (answers.length) filed[kind] = answers.reduce((sum, n) => sum + n, 0);
  }
  return filed;
}

/** An office's numbers that are wrong for this area. Some only sit on another office's row, so the area's total still holds. */
export const heldIn = (o: Pick<Office, 'heldInCounty' | 'heldInState'>, area: Area): ReadonlySet<HeldCount> => (area === 'state' ? o.heldInState : o.heldInCounty);

/** Whether one office's numbers can be used for a rate, and the reason when they can't. */
export function whyUnusable(
  c: OfficeCounts,
  key: RateKey,
  held?: ReadonlySet<HeldCount>,
  rejected?: ReadonlySet<RateKey>,
  sentinels?: { notApplicable?: ReadonlySet<Count>; notAvailable?: ReadonlySet<Count>; notAsked?: ReadonlySet<Count> },
): Missing | null {
  const { part, whole, isShare, tooFew, uses, within } = RATES[key];
  // The outcomes are added up from all of the counts that the rate uses, so a wrong one is why they are missing.
  const absent = (x: Count) => c[x] == null && x !== 'provisionalOutcomes' && !held?.has(kindOf(x));
  // Leaving out one count as wrong isn't why there is no rate where the other was never given.
  if (held && uses.some((u) => held.has(u))) {
    if (absent(part)) {
      if (sentinels?.notAsked?.has(part)) return 'not_asked';
      if (sentinels?.notApplicable?.has(part)) return 'not_applicable';
      return sentinels?.notAvailable?.has(part) ? 'not_available' : 'not_reported';
    }
    if (absent(whole)) {
      if (sentinels?.notAsked?.has(whole)) return 'not_asked';
      return sentinels?.notApplicable?.has(whole) ? 'not_applicable' : 'incomplete';
    }
    return 'inconsistent';
  }
  const [n, of] = [c[part], c[whole]];
  if (of === 0) return n || rejected?.has(key) ? 'mismatch' : 'none_to_count';
  if (sentinels?.notAsked?.has(part) || sentinels?.notAsked?.has(whole)) return 'not_asked';
  if (sentinels?.notApplicable?.has(part) || sentinels?.notApplicable?.has(whole)) return 'not_applicable';
  if (n == null) return sentinels?.notAvailable?.has(part) ? 'not_available' : 'not_reported';
  if (of == null) return 'incomplete';
  if (tooFew?.(c)) return 'none_to_count';
  if (isShare && n > of) return 'mismatch';
  if (within && !held?.has(kindOf(within))) {
    // Match `provisionalOutcomes` (`nullif(prov_tot, 0)` when other positive outcomes show 0 was left unanswered).
    const cap =
      within === 'provisionalCast' &&
      c[within] === 0 &&
      Boolean(c.provisionalCounted || c.provisionalCountedInPart || c.provisionalOther)
        ? null
        : c[within];
    if (n > (cap ?? Infinity)) return 'mismatch';
  }
  if (rejected?.has(key)) return 'mismatch';
  return null;
}

/** What an office adds to an area's rate: its voters, or the reason it has no number to add. */
export const partOf = (o: Office, key: RateKey, area: Area): Part => ({
  size: o.size,
  county: o.countyFips ?? o.code,
  missing: whyUnusable(o, key, heldIn(o, area), o.rejected, o),
  isNeeded: Boolean(RATES[key].alwaysApplies && !o.notApplicable?.has(RATES[key].whole)),
});

/** Adds up the offices whose numbers can be used. The part and the whole always come from the same offices. */
export function addUp(offices: Iterable<Office>, key: RateKey, area: Area = 'county'): Metric {
  const { part, whole, scale, uses } = RATES[key];
  const parts: Array<Part & Pick<Office, 'stateAbbr'>> = [];
  const inOneRow = new Set<string>();
  let [numerator, denominator, filed, filedBy, voters, isTownState] = [0, 0, 0, 0, 0, false];
  for (const o of offices) {
    if (!isChecked(key, o.year)) return noMetric('other_years');
    const mine = partOf(o, key, area);
    parts.push({ ...mine, stateAbbr: o.stateAbbr });
    voters += o.size;
    isTownState = MUNICIPALITY_EAVS_STATES.has(o.stateAbbr);
    if (o[part] != null && !uses.some((u) => u !== kindOf(whole) && heldIn(o, area).has(u))) [filed, filedBy] = [filed + o[part], filedBy + o.size];
    if (mine.missing !== null) continue;
    numerator += o[part]!;
    denominator += o[whole]!;
    if (isStatewideForRate(o, key)) inOneRow.add(o.stateAbbr);
  }
  // A row for a whole state speaks for all of that state's voters, and for no other's in the country's rate.
  const coverage = coverageOf(parts.filter((p) => p.missing === null || !inOneRow.has(p.stateAbbr)));
  if (denominator > 0 && isEnough(coverage, area)) {
    return { value: (numerator / denominator) * scale, numerator, denominator, coverage: coverage.share, missing: null };
  }
  const missing = whyTooLittle(coverage, area === 'county' ? null : isTownState ? 'town' : 'county');
  return { ...noMetric(missing, coverage.share), ...(missing === 'incomplete' && filedBy > 0 && filedBy >= voters * MIN_FULL_COVERAGE && { filed }) };
}
