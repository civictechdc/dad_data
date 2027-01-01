// Numbers worked out from a survey of a few people in each state. Chance alone moves them, so a page says what they rest on.

import { FEW_WAIT_ANSWERS_LABEL, isRoughMeasure, ROUGH_STATUS_LABEL } from '../rough-measures.js';
import { computeQuantiles } from './analytics.js';
import { computeStateMetric, getAvailableYearsForMeasure, metricsByState, type CoreStore } from './core-store.js';
import { kindOfElection } from './election-kind.js';
import { joinWords } from './narrative.js';
import type { PeerComparison } from './types.js';

export { FEW_WAIT_ANSWERS_LABEL, isRoughMeasure, ROUGH_STATUS_LABEL };

const GAP = 'disability_turnout_gap';

/** Below this many in-person survey answers in a state, the average wait's margin of error is too wide to rank states. */
export const MIN_WAIT_COMPARE_ANSWERS = 100;

/** True when a state's average wait rests on fewer in-person survey answers than we need to rank states. */
export const isSmallWaitState = (store: CoreStore, abbr: string, year: number): boolean => {
  if (year !== store.waitYear) return false;
  const answers = store.waitsByState?.get(abbr)?.answers;
  return answers !== undefined && answers < MIN_WAIT_COMPARE_ANSWERS;
};

/**
 * In 2024 the Census survey reached 79 to 691 people with a disability in a state, 178 in the middle one. So the 95%
 * margin of a state's gap is about 8 points in the middle state, which is as much as the typical gap. And in all-mail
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

/** What a state's estimate rests on: how many in-person voters answered, or what it was in earlier elections of the same kind. */
export function behindEstimate(store: CoreStore, abbr: string, year: number, measureKey: string): string {
  const answers = store.waitsByState?.get(abbr)?.answers;
  if (measureKey === 'wait_minutes') {
    return answers && year === store.waitYear
      ? `This rests on the answers of ${answers.toLocaleString('en-US')} people who voted in person.`
      : '';
  }
  if (measureKey !== GAP || computeStateMetric(store, abbr, year, GAP).value === null) return '';
  const earlier = earlierGapYears(store, year).flatMap((y) => {
    const gap = computeStateMetric(store, abbr, y, GAP).value;
    return gap === null ? [] : [formatEarlierGap(y, gap)];
  });
  return `This is a rough estimate, because the survey asks few people in each state.${earlier.length ? ` In earlier ${kindOfElection(year)} elections, turnout for people with disabilities was ${joinWords(earlier)}.` : ''}`;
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
