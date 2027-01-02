// Opening words of a place's page. They are built from the same measures that the page shows, and touch no files.

import { LOW_REPORTING_THRESHOLD, MEASURE_SPECS, MIN_TOWN_BASE, type CoreStore, type CountyYearRecord, getMetricFromCounty } from './core-store.js';
import { isWithinState, WITHIN_STATE_PEERS } from '../within-state.js';
import { answeredShare, capitalize } from './narrative.js';
import { joinMeasures, withArticle } from './place-notes.js';
import type { Metric } from './offices.js';
import { isEstimatedCount } from './turnout.js';
import type { MeasureUnit, PeerStatus, StateMeasureCompare } from './types.js';

/** In a rate of fewer ballots or voters than this, a few of them move it a lot, so the opening gives the counts too. */
const SMALL_BASE = 1000;
const isSmall = (m: StateMeasureCompare) => m.unit === 'percent' && m.numerator !== null && !!m.denominator && m.denominator < SMALL_BASE;
const countsOf = (m: StateMeasureCompare) => (isSmall(m) ? ` (${m.numerator!.toLocaleString('en-US')} of ${m.denominator!.toLocaleString('en-US')})` : '');

/** Each measure as the thing it counts, for "was higher than most states on ...". Its label is a heading and doesn't fit there. */
const IN_A_SENTENCE: Record<string, string> = {
  mail_rejection_rate: 'rejected mail ballots',
  mail_return_rate: 'returned mail ballots',
  purge_rate: 'voters taken off the list',
  nonvoting_removal_rate: 'voters taken off after no reply or vote',
  provisional_rejection_per_1k: 'rejected provisional ballots',
  uocava_rejection_rate: 'rejected military or overseas ballots',
  wait_minutes: 'time waiting to vote',
  reporting_score: 'survey questions answered',
  turnout_rate: 'turnout',
  dropboxes_per_100k: 'drop boxes open before Election Day',
  spending_per_voter: 'election spending per voter',
};
export const inSentence = (m: StateMeasureCompare) => IN_A_SENTENCE[m.key] ?? m.label.toLowerCase();

/** Units whose sentence says by itself what is counted. "7.2 for every 1,000 votes" doesn't. */
const SAYS_WHAT: ReadonlySet<MeasureUnit> = new Set(['percent', 'score', 'ratio', 'points']);

/** "About 16 in every 100 ... were taken off the list. The typical similar county: 7.9 in 100." without how many it is from. */
function sayWithTypical(m: StateMeasureCompare): string {
  const [own = '', typical = ''] = m.plainSentence.split(/\.\s(?=The typical )/);
  const said = `${own[0]?.toLowerCase() ?? ''}${own.slice(1).replace(/\.$/, '')}${countsOf(m)}.`;
  return typical ? `${said} ${typical.replace(/, from [\d,]+ with a number\..*$/s, '.')}` : said;
}

/** What a place stands out in. One measure is given with its number, more as a list. Empty where it stands out in nothing. */
export function standsOutIn(name: string, year: number, peers: string, measures: readonly StateMeasureCompare[], doubtful: ReadonlySet<string>): string {
  const out = measures.filter((m) => (m.status === 'higher' || m.status === 'lower') && !doubtful.has(m.key) && !m.onlyByRepeats);
  if (out.length === 0) return '';
  const small = out.filter(isSmall);
  const caution = small.length ? `In a small place, a few ${small.every((m) => m.key.startsWith('mail_')) ? 'ballots' : 'voters'} can move a rate a lot.` : '';
  const inState = (m: StateMeasureCompare) => peers !== 'states' && isWithinState(m.key);
  if (out.length === 1) {
    const only = out[0]!;
    const saysWhat = SAYS_WHAT.has(only.unit) || (only.value === 0 && Boolean(MEASURE_SPECS[only.key]?.none));
    return [
      `In ${year}, ${name} was ${only.status} than most ${inState(only) ? WITHIN_STATE_PEERS : peers} on ${saysWhat ? 'one measure' : inSentence(only)}: ${sayWithTypical(only)}`,
      caution,
    ].filter(Boolean).join(' ');
  }
  const byDir = (status: PeerStatus) => {
    const items = out.filter((m) => m.status === status);
    const allInState = items.length > 0 && items.every(inState);
    const text = joinMeasures(
      items.map((m) => `${inSentence(m)}${countsOf(m)}${!allInState && inState(m) ? ` (next to ${WITHIN_STATE_PEERS})` : ''}`),
    );
    return { text, allInState, peers: allInState ? WITHIN_STATE_PEERS : peers };
  };
  const [higher, lower] = [byDir('higher'), byDir('lower')];
  const lowerClause = lower.text
    ? ` It was lower than most${lower.allInState !== higher.allInState ? ` ${lower.peers}` : ''} on ${lower.text}.`
    : '';
  const said = higher.text
    ? `was higher than most ${higher.peers} on ${higher.text}.${lowerClause}`
    : `was lower than most ${lower.peers} on ${lower.text}.`;
  return [`In ${year}, ${name} ${said}`, caution].filter(Boolean).join(' ');
}

/** The first sentences of a place's page. `peers` is what it is compared with, such as "similar counties". `apartFrom` names what has a sentence of its own. */
export function summaryOf(name: string, year: number, peers: string, measures: readonly StateMeasureCompare[], doubtful: ReadonlySet<string>, setAside: string, apartFrom = ''): string {
  const said = standsOutIn(name, year, peers, measures, doubtful);
  if (said) return [said, setAside].filter(Boolean).join(' ');
  // The ones with the label "Typical" on the page, so that a visitor can count them there.
  const typical = measures.filter((m) => m.status === 'typical');
  const onlyInState = peers !== 'states' && typical.length > 0 && typical.every((m) => isWithinState(m.key));
  const peerLabel = onlyInState ? WITHIN_STATE_PEERS : peers === 'states' ? 'other states' : peers;
  const apart = apartFrom && `, apart from ${apartFrom}`;
  const told = typical.length
    ? `In ${year}, ${name} looked typical next to ${peerLabel} on ${howMany(typical.length, setAside !== '')} we could compare${apart}.`
    : `We have no number for ${name} in ${year} that we can call typical or not next to ${peerLabel}${apart}.`;
  return [told, setAside].filter(Boolean).join(' ');
}

/** "all 8 measures", or "the 2 other measures" where some are set aside. A few of them say less than "everything" would. */
function howMany(n: number, others: boolean): string {
  if (others) return n === 1 ? 'the one other measure' : `the ${n} other measures`;
  return n === 1 ? 'the one measure' : n === 2 ? 'both measures' : `all ${n} measures`;
}

/**
 * How much of the federal survey a state's offices answered. For a low share it says how much they marked "data not available",
 * because one low number alone reads as if they had ignored the rest.
 */
export function answeredWords(name: string, reported: number | null, notAvailable: number | null, blank: number | null): string {
  if (reported === null) return '';
  const answered = Math.round(reported * 100);
  const said = `${capitalize(name)} answered ${answeredShare(reported)} of the federal survey's main questions that apply to it.`;
  const marked = Math.round((notAvailable ?? 0) * 100);
  if (reported >= LOW_REPORTING_THRESHOLD || marked === 0) return said;
  return `${said} For ${blank === 0 ? `the other ${100 - answered}` : `another ${marked}`}, its offices wrote “data not available”.`;
}

/** The first sentences of a state's page: what it stands out in and how much its offices answered. */
export function stateSummary(
  name: string,
  year: number,
  measures: readonly StateMeasureCompare[],
  doubtful: ReadonlySet<string>,
  setAside: string,
  more: {
    answered: string;
    moreBallotsThanVoters: boolean;
    mailCoverage?: { reportingCounties: number; totalCounties: number; voterCoverage: number } | null;
  },
): string {
  // The share answered gets a sentence of its own. Where it is typical too, it counts as one of the typical measures.
  const score = measures.find((m) => m.key === 'reporting_score');
  const compared = measures.filter((m) => m !== score || m.status === 'typical');
  const apartFrom = score?.status === 'higher' || score?.status === 'lower' ? 'the share of survey questions it answered' : '';
  const mail = compared.find((m) => m.key === 'mail_rejection_rate');
  const mailGap =
    !mail || mail.value === null
      ? more.mailCoverage && more.mailCoverage.reportingCounties > 0 && more.mailCoverage.totalCounties > 0
        ? `For rejected mail ballots in ${name} in ${year}, ${more.mailCoverage.reportingCounties.toLocaleString('en-US')} of ${more.mailCoverage.totalCounties.toLocaleString('en-US')} counties reported usable numbers (${Math.round(more.mailCoverage.voterCoverage * 100)}% of voters), below our 80% statewide threshold.`
        : `We have no usable number of rejected mail ballots in ${name} for ${year}.`
      : '';
  return [
    compared.some((m) => m !== score && m.value !== null) ? summaryOf(name, year, 'states', compared, doubtful, setAside, apartFrom) : '',
    mailGap,
    more.answered,
    more.moreBallotsThanVoters
      ? 'It reported more ballots than registered voters. That can happen when people who register on Election Day are left out of the count of registered voters.'
      : '',
  ]
    .filter(Boolean)
    .join(' ');
}

/**
 * A county's share of only a few ballots, said as the counts and not compared. One mail ballot sent and one back is not
 * "100 in every 100". Towns have the same limit. Null where the share can be compared.
 */
export function tooFewToCompare(key: string, unit: MeasureUnit, metric: Metric): Pick<StateMeasureCompare, 'status' | 'statusLabel' | 'plainSentence'> | null {
  const { value, numerator, denominator } = metric;
  if (unit !== 'percent' || value === null || numerator === null || !denominator || denominator >= MIN_TOWN_BASE) return null;
  const spec = MEASURE_SPECS[key]!;
  return {
    status: 'no_comparison',
    statusLabel: 'Too few to compare',
    plainSentence: `${numerator.toLocaleString('en-US')} of ${denominator.toLocaleString('en-US')} ${spec.nounPlural} ${spec.said}. That is too few to compare.`,
  };
}

/** Whose turnout a state's is where nobody has estimated the eligible citizens, and whose count of ballots it uses where that isn't the total at the top of the page. */
export const behindTurnout = ({ numerator, denominatorBasis }: Metric, surveyTotal: number | null): string =>
  denominatorBasis === 'acs_cvap'
    ? 'This counts every citizen old enough to vote, because the UF Election Lab has no estimate of the eligible ones here. We compare it only with rates worked out the same way.'
    : numerator && numerator !== surveyTotal ? `This uses the UF Election Lab's ${isEstimatedCount(numerator) ? 'estimate' : 'count'} of ballots, ${numerator.toLocaleString('en-US')}${surveyTotal ? `, and not the survey's total above, ${surveyTotal.toLocaleString('en-US')}` : ''}.` : '';

/** "2004;2008;2010;2012" as "2004, 2008–2012". The survey runs every two years, so three in a row make a span. */
export function sayYears(years: string | null | undefined): string {
  if (!years) return 'All';
  const runs: string[][] = [];
  for (const year of years.split(/[;,]\s*/)) {
    const run = runs[runs.length - 1];
    if (run && Number(year) - Number(run[run.length - 1]) === 2) run.push(year);
    else runs.push([year]);
  }
  return runs.map((run) => (run.length > 2 ? `${run[0]}–${run[run.length - 1]}` : run.join(', '))).join(', ');
}

/** A rate for every 1,000 or 100,000. A count that isn't zero never reads as zero. */
export const perMany = (value: number): string => (value > 0 && value < 0.05 ? 'fewer than 0.1' : value.toFixed(1));

/** The measure that a state's county squares open on: rejected mail ballots, or the first one that its counties have numbers for. */
export const defaultGridMeasure = (store: CoreStore, counties: readonly CountyYearRecord[]): string => measureOfCounties(store, counties) ?? 'mail_rejection_rate';

/** Undefined where the state files one report, so that none of its areas has a number of its own. */
export function measureOfCounties(store: CoreStore, counties: readonly CountyYearRecord[]): string | undefined {
  // Where too few voters answered, a county's wait is the state's average, so it says nothing about the county.
  const has = (key: string) => counties.some((c) => (key !== 'wait_minutes' || store.waitsByFips.get(c.fips)?.of === 'county') && getMetricFromCounty(c, key).value !== null);
  return ['mail_rejection_rate', 'purge_rate', 'voters_per_polling_place', 'reporting_score'].find(has);
}

/** What an area of a state that reports as a whole has of its own. */
export function areaOfStatewideReport(stateName: string, areaName: string, wait: 'county' | 'state' | null): string {
  const own = wait === 'county' ? `we have its average wait to vote and ${stateName}'s voting rules` : wait === 'state' ? `we have only ${stateName}'s average wait to vote and its voting rules` : 'we have no numbers of its own';
  return `${stateName} reports to the federal survey as a whole, not area by area. For ${areaName}, ${own}.`;
}

/** The first sentences of a city or town's page. */
export function townSummarySentence(
  name: string,
  year: number,
  stateName: string,
  yearsCount: number,
  canCompare: boolean,
  measures: readonly StateMeasureCompare[],
  doubtful: ReadonlySet<string>,
  setAside: string,
): string {
  const here = withArticle(name);
  if (measures.every((m) => m.value === null || m.key === 'reporting_score')) {
    return `We have no usable rates for ${here} in ${year}.${yearsCount === 1 ? ` It is the only election we have for ${here} as a whole.` : ''}`;
  }
  if (!canCompare) {
    return `${capitalize(here)} reports to the federal survey on its own, apart from its county. Too few other places in ${stateName} do that to compare it with them.`;
  }
  return summaryOf(here, year, `other ${stateName} offices`, measures, doubtful, setAside);
}
