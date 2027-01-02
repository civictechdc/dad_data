// Words for a number that isn't there, or that covers only part of a place. A page never says "not reported" about a
// number that an office did send in.

import { INCONSISTENT, markInconsistent } from '../inconsistent.js';
import { EAVS_SENTINEL_LABELS, formatMeasureValue, MIN_WAIT_ANSWERS } from './analytics.js';
import { MEASURE_SPECS } from './core-store.js';
import { COUNT_WORDS, type HeldBack } from './held-back.js';
import { isRateKey, kindOf, RATES, type Count, type Metric, type Missing, type Office } from './offices.js';
import { MAX_MISSING_COUNTY_SHARE, MIN_COVERAGE, partialShare, type Area } from './state-rate-math.js';
import { DOES_NOT_ADD_UP, NOT_IN_FULL, TOO_FEW_REPORTED, TOO_SMALL } from '../missing-words.js';
import { percent } from '../percent.js';

export const MISSING_LABEL: Record<Missing, string> = {
  not_reported: 'No number',
  not_applicable: EAVS_SENTINEL_LABELS.not_applicable,
  mostly_not_applicable: 'Does not apply in most places',
  not_available: EAVS_SENTINEL_LABELS.not_available,
  not_asked: EAVS_SENTINEL_LABELS.not_asked,
  inconsistent: INCONSISTENT,
  worked_out: 'Seems calculated',
  mismatch: DOES_NOT_ADD_UP,
  none_to_count: 'None to count',
  incomplete: NOT_IN_FULL,
  few_offices: TOO_FEW_REPORTED,
  few_counties: 'Not enough counties reported to show a state rate',
  few_towns: 'Not enough towns reported to show a state rate',
  too_small: TOO_SMALL,
  few_answers: 'Too few answers',
  other_years: 'Not checked',
  no_counties: 'No county reports',
};

/** What a rate divides by, for a place that had none of it. */
const NONE_OF: Record<string, string> = {
  mail_rejection_rate: 'no mail ballots sent back',
  mail_return_rate: 'no mail ballots sent out',
  purge_rate: 'no registered voters',
  turnout_of_registered: 'no registered voters',
  provisional_share_rejected: 'no provisional ballots',
  uocava_return_rate: 'no ballots sent out to military and overseas voters',
  uocava_rejection_rate: 'no ballots sent back by military and overseas voters',
  voters_per_polling_place: 'almost no votes cast in person on Election Day',
  voters_per_pollworker: 'almost no votes cast in person',
};

/** An office's count in words, where the list of wrong numbers has no name of its own for it. */
const OTHER_COUNTS: Partial<Record<Count, string>> = {
  provisionalCast: 'provisional ballots cast',
  provisionalOutcomes: 'what became of the provisional ballots',
};
const countWords = (count: Count): string => OTHER_COUNTS[count] ?? COUNT_WORDS[kindOf(count)];

/** The reason in a few words, for a tag next to the full one. */
export const missingTag = (missing: Missing | null): string =>
  MISSING_LABEL[missing === 'few_counties' || missing === 'few_towns' ? 'few_offices' : (missing ?? 'not_reported')];

/** Whether a measure is worked out from the federal survey's own answers. */
export const isSurvey = (key: string): boolean => isRateKey(key) || MEASURE_SPECS[key]?.source === MEASURE_SPECS.mail_rejection_rate!.source;

/** Why poll workers are no count where nearly every office filed the same number for each precinct or polling place. */
export const workersWorkedOut = (year: number) =>
  `The poll workers filed for ${year} seem to be worked out from the number of precincts or polling places, not counted.`;

/** Why a place has no number, as a short label and as a sentence. `filed` names the numbers behind it that the file does have. */
export function whyMissing(missing: Missing, key: string, year: number, place: string, filed = ''): { label: string; sentence: string } {
  const label = MISSING_LABEL[missing];
  switch (missing) {
    case 'not_reported':
      return isSurvey(key) ? { label, sentence: `The federal survey has no number for this from ${place} in ${year}.` } : { label: 'No number', sentence: `We have no number for ${year}.` };
    case 'not_applicable':
      return {
        label,
        sentence: `This question does not apply to ${place} in ${year}. That is not the same as zero, or as no answer.`,
      };
    case 'mostly_not_applicable':
      return {
        label,
        sentence: `Offices with most of the voters in ${place} answered that this question does not apply to them in ${year}. The rest are too few to give one number for all of it.`,
      };
    case 'not_available':
      return {
        label,
        // An area can hold many offices, and the survey's form fills in some answers itself. So this doesn't say who wrote it.
        sentence: `The ${year} federal survey has “not available” here for ${place}. That is not the same as zero.`,
      };
    case 'not_asked':
      return {
        label,
        sentence: `The ${year} federal survey did not ask this question (coded “not asked”). That is not the same as zero, or as no answer.`,
      };
    case 'inconsistent':
      return {
        label,
        sentence: filed
          ? `The federal survey file has ${filed} for ${year}. That conflicts with other records, so we don't work out a rate from it.`
          : `The federal survey file has numbers for ${year}, but they conflict with other records, so we don't work out a rate from them.`,
      };
    case 'worked_out':
      return { label, sentence: `${workersWorkedOut(year)} So there is no rate to show.` };
    case 'mismatch':
      return {
        label,
        sentence: filed || `${place} reported this for ${year}, but the numbers don't add up, so we don't show a rate.`,
      };
    case 'none_to_count':
      return { label, sentence: `${place} reported ${NONE_OF[key] ?? 'none'} for ${year}, so there is no rate to show.` };
    case 'incomplete':
      if (filed && isRateKey(key)) {
        return { label, sentence: `We have a count of ${countWords(RATES[key].part)} in ${place} in ${year} (${filed}), but no usable count of ${countWords(RATES[key].whole)}. So there is no rate to show.` };
      }
      return { label, sentence: `${place} reported only some of the counts we need for ${year}, so there is no number to show.` };
    case 'few_offices':
      return { label, sentence: `We have usable numbers for ${year} for less than ${percent(MIN_COVERAGE)} of the voters in ${place}. That is too few to give one number.` };
    case 'few_counties':
    case 'few_towns':
      return {
        label,
        sentence: `We work out a state's number only when the offices with one we can use have at least ${percent(MIN_COVERAGE)} of its voters, and no single county without one has more than ${percent(MAX_MISSING_COUNTY_SHARE)} of them. In ${year}, ${place} fell short of that.`,
      };
    case 'too_small':
      return { label, sentence: `${place} reported this for ${year}, but the counts are too small for a rate to mean much.` };
    case 'few_answers':
      return { label, sentence: `Fewer than ${MIN_WAIT_ANSWERS} people who voted in person in ${place} told a national survey how long they waited in ${year}. That is too few for an average.` };
    case 'other_years': {
      const years = isRateKey(key) ? RATES[key].checkedYears : undefined;
      return { label, sentence: `We don't show ${year}. Offices' answers to this question have been checked for mistakes only for ${years}.` };
    }
    case 'no_counties':
      return { label, sentence: `This number needs county reports, and ${place} files just one, for all of them together.` };
  }
}

/** A number as every page and download writes it, or the short reason it is missing. */
export function showMetric(metric: Metric, key: string, year: number): string {
  return metric.value === null ? whyMissing(metric.missing ?? 'not_reported', key, year, '').label : formatMeasureValue(metric.value, MEASURE_SPECS[key]!.unit);
}

/** A count as every page writes it. `filed` is what the federal file has where that conflicts with other records. */
export function showCount(count: number | null, filed?: number, missing: Missing = 'not_reported'): string {
  return count !== null ? count.toLocaleString('en-US') : filed !== undefined ? markInconsistent(filed) : MISSING_LABEL[missing];
}

/** Why a count is missing across all offices in a place, or undefined when blank, mixed, or present. */
export function countMissingReason(offices: readonly Office[], count: Count): Missing | undefined {
  if (offices.length === 0) return undefined;
  if (offices.every((o) => o[count] == null && o.notAsked?.has(count))) return 'not_asked';
  if (offices.every((o) => o[count] == null && o.notApplicable?.has(count))) return 'not_applicable';
  if (offices.every((o) => o[count] == null && o.notAvailable?.has(count))) return 'not_available';
  return undefined;
}

/**
 * Earliest non-null `tpm_same_day_registration` value per state from the law-in-force panel.
 * Used to infer pre-panel statutory non-registration cleanly from policy data without hardcoding state abbreviations.
 */
export function earliestSameDayRegistrationRule(
  lawPanelByStateYear?: ReadonlyMap<string, Record<string, any>>,
): Map<string, { year: number; value: string }> {
  const earliest = new Map<string, { year: number; value: string }>();
  if (!lawPanelByStateYear) return earliest;
  for (const [key, row] of lawPanelByStateYear) {
    const val = typeof row?.tpm_same_day_registration === 'string' ? row.tpm_same_day_registration.trim() : '';
    if (!val) continue;
    const sep = key.indexOf(':');
    if (sep <= 0) continue;
    const yr = Number(key.slice(0, sep));
    const abbr = key.slice(sep + 1).toUpperCase();
    if (!Number.isFinite(yr) || !abbr) continue;
    const prev = earliest.get(abbr);
    if (!prev || yr < prev.year) earliest.set(abbr, { year: yr, value: val });
  }
  return earliest;
}

/** True when policy data establishes that voter registration does not apply for `(stateAbbr, year)`. */
export function isNoRegistrationRule(
  law: Record<string, any> | undefined,
  earliestRule: { year: number; value: string } | undefined,
  year: number,
): boolean {
  const current = typeof law?.tpm_same_day_registration === 'string' ? law.tpm_same_day_registration.trim() : '';
  if (current === 'no_registration') return true;
  if (current) return false;
  return earliestRule?.value === 'no_registration' && year < earliestRule.year;
}

/** From this share of a place's registered voters on, a page says that its inactive voters are left out. */
const MIN_LEFT_OUT = 0.01;

/**
 * Said where offices gave their active voters as all of their registered voters, and counted the inactive ones apart. From 2010
 * to 2016 the survey asked which of the two an office does (question A2), so a list can look far larger from one election to the next.
 */
export function activeOnlyNote(offices: readonly Office[]): string | null {
  const counted = offices.filter((o) => (o.registered ?? 0) > 0 && !o.held.has('registered'));
  const activeOnly = counted.filter(
    (o) => !o.held.has('active') && !o.inactiveHeld && o.registered === o.active && (o.inactive ?? 0) > 0,
  );
  const add = (of: readonly Office[], count: 'inactive' | 'registered') => of.reduce((sum, o) => sum + (o[count] ?? 0), 0);
  if (!activeOnly.length || add(activeOnly, 'inactive') < MIN_LEFT_OUT * add(counted, 'registered')) return null;
  const where = activeOnly.length === counted.length ? '' : ` at ${activeOnly.length} of ${counted.length} offices`;
  return `Active voters only${where}. Inactive voters, who can still vote, were counted apart, so shares of registered voters come out higher.`;
}

/** The totals as tables write them, preserving sentinel reasons when every office agrees. */
export function shownTotals(
  registered: number | null,
  ballots: number | null,
  held: Pick<HeldBack, 'filed'> | null,
  offices: readonly Office[] = [],
): { registered: string; activeOnly?: string; ballots: string } {
  const activeOnly = registered === null ? null : activeOnlyNote(offices);
  return {
    registered: showCount(registered, held?.filed?.registered, countMissingReason(offices, 'registered')),
    ...(activeOnly && { activeOnly }),
    ballots: showCount(ballots, held?.filed?.ballots, countMissingReason(offices, 'ballots')),
  };
}

/** A note for a number that covers only part of a place, or null when it covers enough of it to say nothing. */
export function partialNote(metric: Metric, place: string, area: Area): string | null {
  const share = partialShare(metric, area);
  return share === null ? null : `This covers about ${percent(share)} of the voters in ${place}. We have no usable number for the rest.`;
}
