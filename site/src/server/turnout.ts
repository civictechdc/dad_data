/**
 * A state's turnout, and the people that it divides by. The UF Election Lab estimates how many citizens are eligible to
 * vote. The Census Bureau estimates how many are old enough, and some of those may not vote. For one state and year the
 * two rates can be five points apart. So every rate says which one it is, and a map, a ranking or a line over the years
 * takes only one of them. Pure functions, safe in the browser. `core-store.ts` gathers the facts.
 */
import type { Metric } from './offices.js';
import { MIN_COVERAGE, noMetric, published } from './state-rate-math.js';

/** Eligible citizens (UF Election Lab), or voting-age citizens (American Community Survey). */
export type DenominatorBasis = 'uf_vep' | 'acs_cvap';

export const DENOMINATOR_BASES: readonly DenominatorBasis[] = ['uf_vep', 'acs_cvap'];

/** Part of everything that can hold a turnout rate. Without a rate, and for other measures, there is no basis. */
export interface WithBasis {
  denominatorBasis?: DenominatorBasis;
}

/** What pages say about turnout on each basis. */
export const BASIS_WORDS: Record<DenominatorBasis, { label: string; description: string; formula: string; source: string; nounPlural: string }> = {
  uf_vep: {
    label: 'Turnout of eligible citizens',
    description: 'Of the citizens eligible to vote, the share who cast a ballot. Shown for states only.',
    formula: 'Ballots counted ÷ eligible citizens (UF Election Lab, VEP)',
    source: 'EAVS and the UF Election Lab',
    nounPlural: 'eligible citizens',
  },
  acs_cvap: {
    label: 'Turnout of voting-age citizens',
    description: 'Of the citizens old enough to vote, the share who cast a ballot. Some of them may not vote, for example because of a felony conviction. Shown for states only.',
    formula: 'Ballots counted ÷ voting-age citizens (American Community Survey, CVAP)',
    source: 'EAVS and the Census Bureau',
    nounPlural: 'voting-age citizens',
  },
};

/** The UF Election Lab estimates the ballots of states that don't report them all. Those are round numbers, and its files up to 2024 don't say which they are. */
export const isEstimatedCount = (ballots: number): boolean => ballots % 1000 === 0;

export interface TurnoutFacts {
  /** The UF Election Lab's rate, and the two numbers behind it. The answer table leaves out ballots that can't be right. */
  uf: { rate: number | null; ballots: number | null; eligible: number | null };
  /** The answer table's rate from the survey. It has one from 2020 on, where the survey's total covers the state and isn't in doubt. */
  survey: { rate: number | null; ballots: number | null; votingAge: number | null };
  /** The survey's ballots added up from its own rows, because the answer table leaves a wrong total blank. */
  surveyTotal: number;
  /** The state's own count, where that takes the place of the survey's. */
  official: number | null;
  /** Whether the survey's total is known to be wrong. */
  isWrong: boolean;
}

function rateOn(basis: DenominatorBasis, { uf, survey, surveyTotal, official, isWrong }: TurnoutFacts): Metric {
  // UF's count of ballots is sometimes the survey's own total, so it can be wrong in the same way.
  const isUfApart = uf.rate !== null && uf.ballots !== surveyTotal;
  if (isWrong && !(basis === 'uf_vep' && isUfApart)) return noMetric('inconsistent');
  const ballots = official ?? survey.ballots;
  if (basis === 'acs_cvap') return published(survey.rate, ballots, survey.votingAge);
  // A count is better than UF's estimate: the state's own, or the survey's where that covers the state.
  const counted = official ?? (isWrong || survey.rate === null ? null : survey.ballots);
  if (uf.ballots !== null && isEstimatedCount(uf.ballots) && counted && uf.eligible) return published(counted / uf.eligible, counted, uf.eligible);
  if (uf.rate !== null && (isUfApart || !official || !uf.eligible)) return published(uf.rate, uf.ballots, uf.eligible);
  // The state's own count, or the survey's where UF has no usable one, as for Virginia in 2022. It still divides by UF's citizens.
  const isUsable = uf.rate !== null || survey.rate !== null;
  return published(isUsable && ballots && uf.eligible ? ballots / uf.eligible : null, ballots, uf.eligible);
}

/** A state's turnout on one basis. It never takes the other one instead. */
export function turnoutOn(basis: DenominatorBasis, facts: TurnoutFacts): Metric {
  const metric = rateOn(basis, facts);
  return metric.value === null ? metric : { ...metric, denominatorBasis: basis };
}

/**
 * The one basis for numbers that are set side by side, such as every state in a year or one state's years. It is eligible
 * citizens, because the other count takes in people who may not vote, unless far fewer of the numbers exist that way. A
 * state or two without an estimate must not change the rate that every other state shows.
 */
export function commonBasis(on: (basis: DenominatorBasis) => ReadonlyArray<Pick<Metric, 'value'>>): DenominatorBasis {
  const known = (basis: DenominatorBasis) => on(basis).filter((m) => m.value !== null).length;
  return known('uf_vep') >= MIN_COVERAGE * known('acs_cvap') ? 'uf_vep' : 'acs_cvap';
}

/** The turnout at the top of a state's page: the rate, and the people it is a share of. */
export interface TurnoutKpis {
  turnoutRate: number | null;
  /** As the sentence under the ballots says it. */
  turnoutOf: string;
  /** The rate's former name. A page from before the change still reads it, and writes "of eligible voters" after it. */
  turnoutRateCvap: number | null;
}

export const turnoutKpis = ({ value, denominatorBasis }: Pick<Metric, 'value'> & WithBasis): TurnoutKpis => ({
  turnoutRate: value,
  turnoutOf: BASIS_WORDS[denominatorBasis ?? 'uf_vep'].nounPlural,
  turnoutRateCvap: denominatorBasis === 'uf_vep' ? value : null,
});

/** Whose turnout a rate is in an older answer, which had either kind and didn't say which. */
export const EITHER_BASIS = 'eligible or voting-age citizens';

/** The same from an answer that any version of the site saved. An older one has the former name alone. */
export const readTurnoutKpis = <K extends Partial<TurnoutKpis>>(saved: K): K & TurnoutKpis => {
  const [turnoutRate = saved.turnoutRateCvap ?? null, turnoutOf = EITHER_BASIS, turnoutRateCvap = null] = [saved.turnoutRate, saved.turnoutOf, saved.turnoutRateCvap];
  return { ...saved, turnoutRate, turnoutOf, turnoutRateCvap };
};
