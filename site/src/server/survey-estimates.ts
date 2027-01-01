// Numbers worked out from a survey of a few people in each state. Chance alone moves them, so a page says what they rest on.

import { computeQuantiles } from './analytics.js';
import { computeStateMetric, metricsByState, type CoreStore } from './core-store.js';
import { kindOfElection } from './election-kind.js';
import { joinWords } from './narrative.js';
import type { PeerComparison } from './types.js';

const GAP = 'disability_turnout_gap';

/**
 * In 2024 the Census survey reached 79 to 691 people with a disability in a state, 178 in the middle one. So the 95%
 * margin of a state's gap is about 8 points in the middle state, which is as much as the typical gap. In 2020 and 2024,
 * other states were far from the typical one.
 */
export const withoutRoughLabel = (measureKey: string, cmp: PeerComparison): PeerComparison =>
  measureKey === GAP && cmp.value !== null ? { ...cmp, status: 'no_comparison', label: 'Too rough to compare', zScore: null } : cmp;

const earlierYears = (store: CoreStore, year: number) => store.availableYears.filter((y) => y < year && kindOfElection(y) === kindOfElection(year)).sort((a, b) => a - b);

/** What a state's estimate rests on: how many people answered, or what it was in earlier elections of the same kind. */
export function behindEstimate(store: CoreStore, abbr: string, year: number, measureKey: string): string {
  const answers = store.waitsByState.get(abbr)?.answers;
  if (measureKey === 'wait_minutes') return answers && year === store.waitYear ? `This rests on the answers of ${answers.toLocaleString('en-US')} people.` : '';
  if (measureKey !== GAP || computeStateMetric(store, abbr, year, GAP).value === null) return '';
  const earlier = earlierYears(store, year).flatMap((y) => {
    const gap = computeStateMetric(store, abbr, y, GAP).value;
    return gap === null ? [] : [{ y, gap }];
  }).map(({ y, gap }, i) => `${Math.abs(gap * 100).toFixed(1)}${i ? '' : ' points'} ${gap < 0 ? 'higher' : 'lower'} in ${y}`);
  return `This is a rough estimate, because the survey asks few people in each state.${earlier.length ? ` In earlier ${kindOfElection(year)} elections, turnout was ${joinWords(earlier)}.` : ''}`;
}

/** How far the gap moves from one election to the next of the same kind: in half the states by this much or more. */
export function howRoughTheGapIs(store: CoreStore, year: number): string {
  const before = earlierYears(store, year).at(-1);
  if (before === undefined) return '';
  const [now, then] = [metricsByState(store, year, GAP), metricsByState(store, before, GAP)];
  const moves = [...now].flatMap(([abbr, m]) => {
    const earlier = then.get(abbr)?.value ?? null;
    return m.value === null || earlier === null ? [] : [Math.abs(m.value - earlier)];
  });
  const half = computeQuantiles(moves)?.median ?? null;
  return half === null ? '' : `Each state's gap is a rough estimate, because the survey asks few people there. In half the states it moved by ${(half * 100).toFixed(1)} points or more from ${before} to ${year}.`;
}
