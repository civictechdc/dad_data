// Numbers worked out from a survey of a few people in each state. Chance alone moves them, so a page says what they rest on.

import { FEW_WAIT_ANSWERS_LABEL, isRoughMeasure, ROUGH_STATUS_LABEL } from '../rough-measures.js';
import { cleanNumeric, computeQuantiles, formatMeasureValue, str } from './analytics.js';
import { computeStateMetric, getAvailableYearsForMeasure, metricsByState, type CoreStore } from './core-store.js';
import { kindOfElection } from './election-kind.js';
import { joinWords } from './narrative.js';
import type { PeerComparison } from './types.js';

export { FEW_WAIT_ANSWERS_LABEL, isRoughMeasure, ROUGH_STATUS_LABEL };

const GAP = 'disability_turnout_gap';

/** Beside the gap: its 95% margin, and how many people with a disability the survey has answers about. */
export const GAP_MARGIN_COLUMNS = ['cps_raked_disability_turnout_gap_margin', 'cps_disability_people'];
export interface GapMargin {
  margin: number | null;
  people: number | null;
}
const positive = (v: unknown): number | null => {
  const n = cleanNumeric(v);
  return n !== null && n > 0 ? n : null;
};

const tenths = (v: number): number => Math.round(Math.abs(v) * 1000);
const fmtTenths = (t: number): string => (t / 10).toFixed(1);

/** True when the displayed margin (in tenths of a point) is at least as large as the displayed gap. */
export const mayHaveNoGap = (gap: number, margin: number): boolean =>
  tenths(gap) <= Math.round(margin * 1000);

export const gapMargin = (row: Record<string, unknown>): GapMargin => ({
  margin: positive(row.cps_raked_disability_turnout_gap_margin),
  people: positive(row.cps_disability_people),
});

export type TurnoutGap = { withDisability: number; without: number; gap: number } & GapMargin;
export const TURNOUT_GAP_COLUMNS = ['Year', 'State_Abbr', 'cps_raked_disability_turnout_rate', 'cps_raked_nondisability_turnout_rate', ...GAP_MARGIN_COLUMNS];

/**
 * Each state's gap by election, as "2024:OH". The table by state has them all. The county table repeats them on each
 * county's row and lacks Alaska, which has no county rows, so it only stands in until a data release has the other.
 */
export function turnoutGaps(byCounty: readonly Record<string, unknown>[], byState: readonly Record<string, unknown>[] = []): Map<string, TurnoutGap> {
  const gaps = new Map<string, TurnoutGap>();
  for (const r of byState.length > 0 ? byState : byCounty) {
    const yr = cleanNumeric(r.Year);
    const abbr = str(r.State_Abbr).toUpperCase();
    const withDisability = cleanNumeric(r.cps_raked_disability_turnout_rate, { maxRate: 1 });
    const without = cleanNumeric(r.cps_raked_nondisability_turnout_rate, { maxRate: 1 });
    if (!yr || !abbr || withDisability === null || without === null) continue;
    gaps.set(`${yr}:${abbr}`, { withDisability, without, gap: without - withDisability, ...gapMargin(r) });
  }
  return gaps;
}

/** Below this many in-person survey answers in a state, the average wait's margin of error is too wide to rank states. */
export const MIN_WAIT_COMPARE_ANSWERS = 100;

/** True when a state's average wait rests on fewer in-person survey answers than we need to rank states. */
export const isSmallWaitState = (store: CoreStore, abbr: string, year: number): boolean => {
  if (year !== store.waitYear) return false;
  const answers = store.waitsByState?.get(abbr)?.answers;
  return answers !== undefined && answers < MIN_WAIT_COMPARE_ANSWERS;
};

/**
 * In 2024 the Census survey reached 79 to 691 people with a disability in a state, 179 in the middle one. So the 95%
 * margin of a state's gap is about 9 points in the middle state, which is as much as the typical gap. And in all-mail
 * states, fewer than 100 survey respondents voted in person, giving wide margins on average wait times too.
 */
export function withoutRoughLabel(
  store: CoreStore,
  abbr: string,
  year: number,
  measureKey: string,
  cmp: PeerComparison,
): PeerComparison {
  if (cmp.value === null) return cmp;
  if (isRoughMeasure(measureKey)) {
    return { ...cmp, status: 'no_comparison', label: ROUGH_STATUS_LABEL, peerP25: null, peerP75: null, zScore: null };
  }
  if (measureKey === 'wait_minutes' && isSmallWaitState(store, abbr, year)) {
    return { ...cmp, status: 'no_comparison', label: FEW_WAIT_ANSWERS_LABEL, peerP25: null, peerP75: null, zScore: null };
  }
  return cmp;
}

/** Earlier election years of the same kind (presidential or midterm) that have CPS disability data. */
export const earlierGapYears = (store: CoreStore, year: number): number[] =>
  getAvailableYearsForMeasure(store, GAP)
    .filter((y) => y < year && kindOfElection(y) === kindOfElection(year))
    .sort((a, b) => a - b);

/** One earlier election's disability turnout gap in plain English, avoiding "0.0 points lower". */
export const formatEarlierGap = (year: number, gap: number): string =>
  Math.abs(gap * 100) < 0.05
    ? `about the same in ${year}`
    : `${Math.abs(gap * 100).toFixed(1)} points ${gap < 0 ? 'higher' : 'lower'} in ${year}`;

/** How close the real gap is likely to be, or only that the number is rough where the table gives no margin. */
function howClose({ gap, margin, people }: GapMargin & { gap: number }): string {
  if (margin === null || margin <= 0 || people === null || people <= 0) {
    return 'This is a rough estimate, because the survey asks few people in each state.';
  }
  const gapT = tenths(gap);
  const marginT = Math.round(margin * 1000);
  const sameDir = gap < 0 && gapT > 0 ? 'higher' : 'lower';
  const otherDir = sameDir === 'lower' ? 'higher' : 'lower';
  const hiT = Math.min(1000, gapT + marginT);
  const lead = `This state's estimate rests on survey answers about ${people.toLocaleString('en-US')} people with disabilities. Our 95% margin is ${formatMeasureValue(margin, 'points')} (a little wider in practice because the survey picks whole households in sampled neighborhoods), `;
  if (!mayHaveNoGap(gap, margin)) {
    const loT = Math.max(0, gapT - marginT);
    return `${lead}so the real gap is likely between ${fmtTenths(loT)} and ${fmtTenths(hiT)} points ${sameDir}.`;
  }
  const otherT = Math.min(1000, marginT - gapT);
  const range =
    otherT > 0
      ? `: turnout could be between ${fmtTenths(hiT)} points ${sameDir} and ${fmtTenths(otherT)} points ${otherDir}`
      : hiT > 0
        ? `: turnout could be up to ${fmtTenths(hiT)} points ${sameDir}`
        : '';
  return `${lead}so there may be no gap${range}.`;
}

/** What a state's estimate rests on: how many in-person voters answered, or what it was in earlier elections of the same kind. */
export function behindEstimate(store: CoreStore, abbr: string, year: number, measureKey: string): string {
  const answers = store.waitsByState?.get(abbr)?.answers;
  if (measureKey === 'wait_minutes') {
    return answers && year === store.waitYear
      ? `This rests on the answers of ${answers.toLocaleString('en-US')} people who voted in person.`
      : '';
  }
  const estimate = store.disabilityByStateYear.get(`${year}:${abbr}`);
  if (measureKey !== GAP || !estimate) return '';
  const earlier = earlierGapYears(store, year).flatMap((y) => {
    const gap = computeStateMetric(store, abbr, y, GAP).value;
    return gap === null ? [] : [formatEarlierGap(y, gap)];
  });
  return `${howClose(estimate)}${earlier.length ? ` In earlier ${kindOfElection(year)} elections, turnout for people with disabilities was ${joinWords(earlier)}.` : ''}`;
}

/** How far the gap moves from one election to the next of the same kind: in half the states by this much or more. */
export function howRoughTheGapIs(store: CoreStore, year: number): string {
  const before = earlierGapYears(store, year).at(-1);
  if (before === undefined) return '';
  const [now, then] = [metricsByState(store, year, GAP), metricsByState(store, before, GAP)];
  const moves = [...now].flatMap(([abbr, m]) => {
    const earlier = then.get(abbr)?.value ?? null;
    return m.value === null || earlier === null ? [] : [Math.abs(m.value - earlier)];
  });
  const half = computeQuantiles(moves)?.median ?? null;
  return half === null
    ? ''
    : `Each state's gap is a rough estimate, because the survey asks few people there. In half the states it moved by ${(half * 100).toFixed(1)} points or more from ${before} to ${year}.`;
}
