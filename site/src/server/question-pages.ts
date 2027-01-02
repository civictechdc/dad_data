/**
 * The six question pages. Fixed text here explains a term or a method. Anything that states a
 * fact about elections (a rate, a count, a year) is read from the live tables.
 */
import {
  cleanNumeric,
  computeQuantiles,
  formatCompactNumber,
  formatCounts,
  formatCourtDetail,
  formatMeasureValue,
  formatPolicyName,
  formatPolicyRuleValue,
  hasBallotCuring,
  MIN_PEERS,
  MIN_WAIT_ANSWERS,
  sumPairedRatio,
} from './analytics.js';
import {
  boolVal,
  buildDreAuditSummary,
  getAvailableYearsForMeasure,
  getCountyUniverseForMeasure,
  getMetricFromCounty,
  HIGH_REPORTING_THRESHOLD,
  is50StateOrDc,
  LOW_REPORTING_THRESHOLD,
  MEASURE_SPECS,
  getTypicalWait,
  metricsByState,
  nationalRate,
  str,
  type CoreStore,
  SURVEY_ITEM_YEAR,
  usableIn,
} from './core-store.js';
import { caseSummary } from './case-summaries.js';
import { FINDING_RULES } from './finding-parts.js';
import { activeErrata } from './known-errors.js';
import { MISSING_LABEL } from './missing.js';
import { isEligibleMailReasonCounty } from './site-integrity.js';
import { paperlessSeries } from './paperless.js';
import { surveyNumber, type Count, type RateKey } from './offices.js';
import { loadCheckTests } from './sources.js';
import { buildStateReportingSummary } from './reporting.js';
import { overseasBallotsPanels } from './panels/overseas-ballots-panel.js';
import { answeredShare, capitalize, countOf, countStates, fractionWords, joinWithLimit, perHundred, perHundredShort, yearSpan } from './narrative.js';
import { QUESTION_BY_SLUG, QUESTIONS } from './questions.js';
import type { FindingDetail, QuestionDetailResponse, QuestionOverview } from './types.js';
import { buildStateTileMap, toCardSummary } from './views.js';
import { isWithinState } from '../within-state.js';
import { checkTestWords, type CheckTest } from '../check-test.js';
import { percent } from '../percent.js';
import { lawEventSource } from '../safe-url.js';
import { whatLawDid } from './rule-changes.js';

export type Kpis = QuestionDetailResponse['kpis'];

export interface PageConfig {
  /** Drawn on the map of states. Null where no single rate sums up the page. */
  tileMeasure: string | null;
  measureKeys: string[];
  lawPattern: RegExp;
  courtPattern: RegExp;
  sources: (years: string, store: CoreStore) => string[];
  limitations: string[] | ((store: CoreStore) => string[]);
  methodNote: string;
}

/** What `/questions/missing` says about the mistakes that our checks don't see. */
export function formatCheckTestLimitation(latest?: CheckTest | null): string {
  const words = checkTestWords(latest);
  return words ? `${words} Some errors in the survey still go unmarked.` : 'Our automated error checks miss some mistakes, so some survey numbers remain unmarked.';
}

const CONFIGS: Record<string, PageConfig> = {
  mail: {
    tileMeasure: 'mail_rejection_rate',
    measureKeys: ['mail_rejection_rate', 'mail_return_rate'],
    lawPattern: /^(mail_|permanent_mail_list|drop_boxes|no_witness|ballot_return_assistance)/i,
    courtPattern: /mail|absentee|drop.?box|signature|cure|ballot/i,
    sources: (years) => [
      `Federal election survey (EAVS), Section C, ${years}`,
      'U.S. Postal Service delivery times',
      'Times, Places and Manner, a list of state voting laws',
      'Voting lawsuits',
    ],
    limitations: [
      'States that mail a ballot to every voter get a smaller share back than states where voters ask for one.',
      'Not every county says how many ballots were fixed after a problem.',
    ],
    methodNote:
      'We compare each county with similar counties, meaning the same group by number of voters, and about as rural or urban. Then we look at the same state, the county\'s own past, and the state\'s own files where we have them.',
  },
  removals: {
    tileMeasure: 'purge_rate',
    measureKeys: ['purge_rate', 'nonvoting_removal_rate'],
    lawPattern: /^(automatic_registration|same_day_registration|online_registration|no_dpoc|felony_restoration|eric)/i,
    courtPattern: /regist|purge|remov|nvra|list|voter.?roll/i,
    sources: (years) => [
      `Federal election survey (EAVS), Section A, ${years}`,
      'ERIC membership records',
      'Moves from tax returns (IRS) and deaths (Census Bureau)',
      'Times, Places and Manner, a list of state voting laws',
    ],
    limitations: [
      'In most states, federal law makes offices wait two federal general elections before removing someone who did not answer an address check. That makes removals come in waves.',
      'States differ in when they mark a voter inactive before taking them off the list.',
    ],
    methodNote:
      'We divide everyone taken off the list by everyone registered. Then we compare that with how many people we would expect to move or die, using tax returns and Census Bureau records.',
  },
  provisional: {
    tileMeasure: 'provisional_rejection_per_1k',
    measureKeys: ['provisional_rejection_per_1k'],
    lawPattern: /^(voter_id|student_id|same_day_registration|automatic_registration|provisional)/i,
    courtPattern: /provisional|voter id|precinct|same.?day/i,
    sources: (years) => [`Federal election survey (EAVS), Sections E and F, ${years}`, 'Times, Places and Manner, a list of state voting laws'],
    limitations: [
      'Where people can register and vote on the same day, fewer voters need a provisional ballot.',
      'If you vote in the wrong precinct, some states count part of your ballot. Others reject all of it.',
    ],
    methodNote:
      'We divide rejected provisional ballots by all votes cast, for every 1,000 votes, so that places of different sizes can be compared.',
  },
  uocava: {
    tileMeasure: 'uocava_rejection_rate',
    measureKeys: ['uocava_rejection_rate'],
    lawPattern: /^(mail_receipt_deadline|mail_eligibility|uocava)/i,
    courtPattern: /uocava|overseas|military|absentee|deadline/i,
    sources: (years) => [`Federal election survey (EAVS), Section B, ${years}`, 'Times, Places and Manner, a list of state voting laws'],
    limitations: [
      'Many counties get only a few of these ballots, so one or two can change the rate a lot. We show states only.',
      'The survey does not say why a ballot sent out never came back.',
    ],
    methodNote: 'We divide rejected military and overseas ballots by all such ballots sent back, state by state.',
  },
  equipment: {
    tileMeasure: 'voters_per_pollworker',
    measureKeys: ['voters_per_pollworker'],
    lawPattern: /^(audit|recount|equip|machine|rla)/i,
    courtPattern: /machine|equip|audit|recount|hand.?count|tabulat/i,
    sources: (years, store) => [
      `Verified Voting machine inventory, ${store.equipmentYear}`,
      'Verified Voting audit laws',
      `Federal election survey (EAVS), Sections D and F, ${years}`,
      `Survey of the Performance of American Elections (MIT), ${store.waitYear}`,
    ],
    limitations: [
      'Some places keep a machine without a paper record only for voters with disabilities. Most people there use paper.',
      'Wait times are direct weighted averages for people who voted in person, from a survey of about 200 voters per state (not modeled estimates), so they do not show one busy polling place.',
    ],
    methodNote:
      'We compare what election offices told the federal survey about their machines with a separate inventory by Verified Voting.',
  },
  missing: {
    tileMeasure: 'reporting_score',
    measureKeys: ['reporting_score'],
    lawPattern: /^$/,
    courtPattern: /certif|record|audit|transparency/i,
    sources: (years) => [
      `Our reporting scorecard, from the federal election survey (EAVS), ${years}`,
      'Our list of known reporting errors',
    ],
    limitations: [
      'A blank in the federal survey does not mean the number does not exist. The state may publish it somewhere else.',
      'The score shows whether an applicable question was answered, not whether the answer was right. Questions coded “does not apply” are left out of the score.',
      formatCheckTestLimitation(loadCheckTests().at(-1)),
    ],
    methodNote:
      'We count the survey\'s main questions that apply to an office, then the share it answered with a number. Blanks and "not available" lower the score. An empty row for “other” kinds doesn’t, because most offices have nothing to put in it. Questions that don\'t apply are left out.',
  },
};

/** Everything that differs from one page to the next. */
export interface PageSpec {
  slug: string;
  title: string;
  topic: string;
  whyItMatters: string[];
  intro: string;
  kpis: Kpis;
  config: PageConfig;
  findings: FindingDetail[];
  /** How many of the newest rule changes and court cases to list. */
  /** Court cases sent to the page. Every rule change is. */
  caseLimit?: number;
}

/** From one part in a hundred on, the gap between our usable total and the raw federal survey is large enough to explain. */
const WORTH_TELLING = 1.01;
/** Below one part in a thousand, 50-state + D.C. exclusions are negligible compared with the territories. */
const NEGLIGIBLE_STATES_DC_GAP = 1.001;

export interface RawSurveyComparison {
  /** Plain-English sentence explaining the raw federal survey total when the gap is >= 1%, or ''. */
  said: string;
  /** Exact reconciliation breakdown for "Show the numbers" (`technical`), or ''. */
  exact: string;
  /** True when 50-state + D.C. exclusions themselves are non-negligible (> 0.1% of `used`). */
  hasStatesDcGap: boolean;
  /** Raw sum across 50 states + D.C. as filed (including conflicting/excluded offices). */
  statesDcTotal: number;
  /** Raw sum across the 5 U.S. territories (AS/GU/MP/PR/VI) as filed. */
  territoriesTotal: number;
  /** Raw sum across all 50 states, D.C., and territories as filed. */
  allTotal: number;
}

/** Appends a leading-space sentence without creating a double period after abbreviations like "D.C.". */
export const appendSentence = (lead: string, tail: string): string => (!tail ? lead : `${lead.replace(/\.$/, '')}.${tail}`);

/**
 * Compares a usable 50-state + D.C. total against the raw federal survey as filed, decomposed into
 * 50 states + D.C. (including conflicting filings) vs. the 5 U.S. territories, so visible copy names
 * whichever actually drives a >= 1% gap instead of blaming "usable numbers" for territories alone.
 */
function reportedTogether(
  store: CoreStore,
  year: number,
  count: Count,
  used: number | null,
  what = '',
  format: (n: number) => string = formatCompactNumber,
): RawSurveyComparison {
  let statesDcTotal = 0;
  let territoriesTotal = 0;
  for (const [abbr] of store.statesByAbbr.entries()) {
    const offices = store.officesByStateYear.get(`${year}:${abbr}`) ?? [];
    const sum = offices.reduce((acc, o) => acc + (surveyNumber(o, count) ?? 0), 0);
    if (is50StateOrDc(store, abbr)) statesDcTotal += sum;
    else territoriesTotal += sum;
  }
  const allTotal = statesDcTotal + territoriesTotal;
  if (used === null || allTotal <= used * WORTH_TELLING) {
    return { said: '', exact: '', hasStatesDcGap: false, statesDcTotal, territoriesTotal, allTotal };
  }
  const hasTerritories = territoriesTotal > 0;
  const statesDcMaterial = statesDcTotal > used * WORTH_TELLING;
  const hasStatesDcGap = statesDcTotal > used * NEGLIGIBLE_STATES_DC_GAP;
  const shown = `${format(allTotal)}${what}`;
  const said = statesDcMaterial
    ? hasTerritories
      ? ` The raw federal survey totals ${shown}, including conflicting filings and the territories.`
      : ` The raw federal survey totals ${shown}, including conflicting filings.`
    : hasStatesDcGap
      ? ` Adding the territories and conflicting filings brings the raw federal survey to ${shown}.`
      : ` Adding the territories brings the raw federal survey to ${shown}.`;
  const fmt = (v: number) => v.toLocaleString('en-US');
  const exact = hasTerritories
    ? `; 50 states and D.C. usable: ${fmt(used)}; 50 states and D.C. raw: ${fmt(statesDcTotal)}; territories: ${fmt(territoriesTotal)}; all offices as filed: ${fmt(allTotal)}`
    : `; 50 states and D.C. usable: ${fmt(used)}; 50 states and D.C. raw: ${fmt(statesDcTotal)}`;
  return { said, exact, hasStatesDcGap, statesDcTotal, territoriesTotal, allTotal };
}

/**
 * Transparent technical reconciliation for Election Day polling places, kept inside "Show the numbers"
 * so known voter-count typos (like Crawford County AR's 6,336) are never presented as a visible KPI total.
 */
export function pollingPlacesTechnical(
  store: CoreStore,
  year: number,
  countyTotal: number,
  places: RawSurveyComparison,
): string {
  const base = `Sum of eavs_pollplace_ed_${year}`;
  if (places.allTotal <= countyTotal) return base;
  const statewide = [...store.statesByAbbr.keys()]
    .filter((abbr) => is50StateOrDc(store, abbr))
    .flatMap((abbr) => store.officesByStateYear.get(`${year}:${abbr}`) ?? [])
    .filter((o) => o.statewide && !o.held.has('polling_places') && o.pollingPlaces !== null);
  const statewideSum = statewide.reduce((sum, o) => sum + (o.pollingPlaces ?? 0), 0);
  const excluded = Math.max(0, places.statesDcTotal - countyTotal - statewideSum);
  const fmt = (v: number) => v.toLocaleString('en-US');
  const parts = [`${base} (${fmt(countyTotal)} usable county sum)`];
  if (excluded > 0) {
    const arCrawford = (store.officesByStateYear.get(`${year}:AR`) ?? []).find(
      (o) => o.code === '0503300000' && o.held.has('polling_places') && surveyNumber(o, 'pollingPlaces') === 6336,
    );
    const njHeld = (store.officesByStateYear.get(`${year}:NJ`) ?? []).some((o) => o.held.has('polling_places'));
    const examples = arCrawford && njHeld
      ? " (such as Crawford County, AR's 6,336 voter-count entry and NJ precinct totals)"
      : arCrawford
        ? " (such as Crawford County, AR's 6,336 voter-count entry)"
        : '';
    parts.push(`excludes ${fmt(excluded)} in conflicting county filings${examples}`);
  }
  if (statewideSum > 0) {
    const who = statewide.length === 1
      ? `${store.statesByAbbr.get(statewide[0]!.stateAbbr)?.name ?? statewide[0]!.stateAbbr}'s statewide `
      : 'statewide ';
    parts.push(`${who}${fmt(statewideSum)}`);
  }
  if (places.territoriesTotal > 0) parts.push(`territories ${fmt(places.territoriesTotal)}`);
  const eacNote = year === 2024 && places.allTotal === 94936 ? '; EAC 2024 report published 87,736 after its own exclusions' : '';
  return `${parts.join('; ')}; raw filings across all offices: ${fmt(places.allTotal)}${eacNote}`;
}

/** The national totals each page starts from, over places that reported both numbers. */
export function nationalTotals(store: CoreStore) {
  const yr = store.latestYear;
  const counties = (store.countiesByYear.get(yr) ?? []).filter((c) => is50StateOrDc(store, c.stateAbbr));
  const forStates = (rows: Map<string, Record<string, any>>, year = yr) =>
    Array.from(rows.entries())
      .filter(([k]) => k.startsWith(`${year}:`) && is50StateOrDc(store, k.split(':')[1] ?? ''))
      .map(([, r]) => r);
  const abroad = forStates(store.mart1ByStateYear);
  const abroadReasons = abroad.flatMap((r) => {
    const lateShare = cleanNumeric(r.eavs_uocava_late_rejection_share, { maxRate: 1 });
    const rejected = cleanNumeric(r.eavs_uocava_rej_tot);
    return lateShare === null || !rejected ? [] : [{ state: str(r.State_Abbr), lateShare, rejected }];
  });
  // The same places as in the national rate, so that a part is never counted where its whole is not.
  const usable = (key: RateKey) => counties.filter((c) => getMetricFromCounty(c, key).value !== null && usableIn(store, c.stateAbbr, yr, key) !== null);
  const national = (key: RateKey) => {
    const { value, numerator, denominator, coverage, offices, counties, statewideStates } = nationalRate(store, yr, key);
    return { rate: value, numerator, denominator, coverage, offices, matchedCount: counties, statewideStates };
  };
  // Shared B8 eligible county population: identical between the national mail-reasons chart and the "Arrived too late" KPI.
  const eligibleMailReasonCounties = usable('mail_rejection_rate').filter((c) => isEligibleMailReasonCounty(c));
  return {
    yr,
    counties,
    together: (count: Count, used: number | null, what?: string, format?: (n: number) => string) => reportedTogether(store, yr, count, used, what, format),
    laws: forStates(store.lawPanelByStateYear),
    mail: national('mail_rejection_rate'),
    late: sumPairedRatio(
      eligibleMailReasonCounties,
      (c) => c.mailRejReasons!.filter((r) => r.key === 'late').reduce((sum, r) => sum + r.count, 0),
      (c) => c.mailRej,
    ),
    removed: national('purge_rate'),
    movedOrDied: sumPairedRatio(
      usable('purge_rate'),
      (c) => (c.removMoved === null || c.removDeath === null ? null : c.removMoved + c.removDeath),
      (c) => c.removTot,
    ),
    notVoting: sumPairedRatio(usable('purge_rate'), (c) => c.removA12e, (c) => c.removTot),
    provisional: national('provisional_rejection_per_1k'),
    provisionalShare: national('provisional_share_rejected'),
    abroadReturned: national('uocava_return_rate'),
    abroadRejected: national('uocava_rejection_rate'),
    // Of all rejected ballots, like the other national shares. The typical state's share is far higher, because the states that reject most name other reasons.
    abroadLate: abroadReasons.length >= MIN_PEERS
      ? {
          rate: sumPairedRatio(abroadReasons, (r) => r.lateShare * r.rejected, (r) => r.rejected).rate!,
          typicalState: computeQuantiles(abroadReasons.map((r) => r.lateShare))!.median,
          states: abroadReasons.map((r) => r.state),
        }
      : null,
    dre: buildDreAuditSummary(store),
    reporting: buildStateReportingSummary(store, yr),
  };
}

export type Totals = ReturnType<typeof nationalTotals>;

/** The country's rejected provisional ballots, out of the ones that offices decided on (EAC Appendix D). */
export function provisionalKpi({ yr, together, provisionalShare: { rate, numerator, denominator, coverage, offices } }: Totals): Kpis[number] {
  const all = together('provisionalRejected', numerator, ' rejected');
  const [value, detail, counts] =
    rate !== null
      ? [formatCompactNumber(numerator), `Of ${formatCompactNumber(denominator)} provisional ballots that offices decided on`, formatCounts(numerator, denominator, 'percent')]
      : offices > 0
        ? [MISSING_LABEL.few_offices, 'Too few offices gave usable numbers of the provisional ballots that they decided on', `No number: ${countOf(offices, 'office')} with ${Math.round(coverage * 100)}% of voters gave usable ones`]
        : ['No usable number', 'No office gave usable numbers of the provisional ballots that it decided on', 'No number'];
  const scope = !all.said ? '' : all.hasStatesDcGap ? ', in the places with usable numbers' : ', in 50 states and D.C.';
  return {
    label: 'Provisional ballots rejected',
    value,
    detail: appendSentence(`${detail}${scope}, ${yr}`, all.said),
    technical: `${counts} (EAVS ${SURVEY_ITEM_YEAR} E1d ÷ (E1b + E1c + E1d + E1e))${all.exact}`,
  };
}

/** A map with numbers for only a few states, or a within-state measure, says nothing about state-vs-state ranking. */
const mapWorthShowing = (map: ReturnType<typeof buildStateTileMap> | null) =>
  map && !isWithinState(map.measureKey) && map.states.filter((s) => s.value !== null).length >= MIN_PEERS ? map : null;

/** How many provisional ballots were rejected: of those decided on, where offices say so, and else of all votes. */
export function provisionalSentence({ yr, provisional, provisionalShare }: Totals): string {
  const { rate, numerator, denominator } = provisionalShare;
  if (rate !== null && numerator !== null && denominator !== null) return `In ${yr}, offices rejected ${numerator.toLocaleString('en-US')} of the ${denominator.toLocaleString('en-US')} provisional ballots they decided on, ${perHundred(rate)}.`;
  return provisional.rate === null ? '' : `In ${yr}, ${provisional.rate.toFixed(1)} provisional ballots were rejected for every 1,000 votes cast.`;
}

/** One or two sentences that open a page, built from the national totals. */
/** How common paperless machines were at the start of the survey's recent years and are now. Only two real shares make a comparison. */
export function paperlessThenAndNow(store: Pick<CoreStore, 'statesByAbbr' | 'mart5ByStateYear' | 'availableYears' | 'equipmentYear'>): string {
  const years = store.availableYears.filter((y) => y <= store.equipmentYear).slice(0, FINDING_RULES.patternElections).sort((a, b) => a - b);
  const known = paperlessSeries(store, years).filter((s) => s.value !== null);
  const [first, last] = [known[0], known.at(-1)];
  if (!first || !last || first === last) return '';
  return `Of the offices that answered the federal survey, ${perHundredShort(first.value!)} had at least one machine without paper in ${first.year} and ${perHundredShort(last.value!)} in ${last.year}.`;
}

/** Formats national county coverage while explicitly naming statewide-reporting states like Alaska (N4). */
function countiesCoverageText(matchedCount: number, statewideStates: readonly string[], store: CoreStore): string {
  const base = `${countOf(matchedCount, 'county', 'counties')} with usable numbers`;
  if (!statewideStates.length) return base;
  const names = statewideStates.map((abbr) => store.statesByAbbr.get(abbr)?.name ?? abbr);
  return names.length === 1
    ? `${base}, plus ${names[0]}'s statewide report`
    : `${base}, plus statewide reports from ${joinWithLimit(names, 3)}`;
}

function introFor(slug: string, t: Totals, store: CoreStore): string {
  switch (slug) {
    case 'mail':
      return t.mail.rate === null || t.mail.numerator === null
        ? 'See where voters were more likely to have a mail ballot rejected.'
        : `${t.mail.rate < 0.05 ? 'Nearly all the ones sent back did. ' : ''}In ${t.yr}, about ${(Math.round(t.mail.numerator / 1000) * 1000).toLocaleString('en-US')}, or ${perHundred(t.mail.rate).replace(/^about /, '')}, were rejected in the ${countiesCoverageText(t.mail.matchedCount, t.mail.statewideStates, store)}. See where voters were more likely to have a ballot rejected, and whether they could fix a problem in time.`;
    case 'removals':
      return t.removed.rate === null
        ? 'See how many people were taken off the voter list, and where.'
        : `In the two years before the ${t.yr} election, ${perHundred(t.removed.rate)} registered voters were taken off the list.` +
            (t.movedOrDied.rate !== null ? ` Of those, ${perHundredShort(t.movedOrDied.rate)} had moved or died, where offices gave that reason.` : '') +
            (t.notVoting.rate !== null ? ` About ${perHundredShort(t.notVoting.rate)} hadn't answered a mailed address check and then hadn't voted, where offices gave that one.` : '');
    case 'provisional': {
      const prov = provisionalSentence(t);
      return prov
        ? prov + ' You get a provisional ballot when the polling place can’t confirm that you may vote there.'
        : 'See where provisional ballots were not counted.';
    }
    case 'uocava':
      return t.abroadRejected.rate === null
        ? 'See how many ballots from military and overseas voters were counted.'
        : `In ${t.yr}, ${perHundred(t.abroadRejected.rate)} ballots sent back by military and overseas voters were not counted.` +
            (t.abroadLate !== null
              ? ` Of the rejected ones, ${perHundredShort(t.abroadLate.rate)} had arrived too late, where offices gave reasons.`
              : '');
    case 'equipment': {
      const load = computeQuantiles(t.counties.map((c) => c.votersPerPollworker))?.median ?? null;
      const names = t.dre.forAllStates.map((s) => s.stateName);
      return [
        load !== null ? `In ${t.yr}, the typical county had one poll worker for every ${Math.round(load)} people who voted in person.` : '',
        t.dre.forAllTotal > 0
          ? `${load !== null && store.equipmentYear === t.yr ? 'That year' : `In ${store.equipmentYear}`}, voting in person left no paper record in ${countOf(t.dre.forAllTotal, 'election office')} in ${joinWithLimit(names, 3)}.`
          : `In ${store.equipmentYear}, no place relied on machines that keep no paper record.`,
        paperlessThenAndNow(store),
      ]
        .filter(Boolean)
        .join(' ');
    }
    default:
      return (
        (t.reporting.median !== null
          ? `In ${t.yr}, the typical state answered ${answeredShare(t.reporting.median)} of the survey's main questions that apply to it. `
          : '') + 'We never count a blank as zero.'
      );
  }
}

function headlineFor(slug: string, t: Totals): string {
  const none = 'No usable number';
  switch (slug) {
    case 'mail':
      return t.mail.rate !== null ? `${formatMeasureValue(t.mail.rate, 'percent')} rejected in ${t.yr}` : none;
    case 'removals':
      return t.removed.rate !== null ? `${formatMeasureValue(t.removed.rate, 'percent')} taken off, ${t.yr}` : none;
    case 'provisional':
      return t.provisional.rate !== null ? `${t.provisional.rate.toFixed(1)} rejected per 1,000 votes in ${t.yr}` : none;
    case 'uocava':
      return t.abroadRejected.rate !== null ? `${formatMeasureValue(t.abroadRejected.rate, 'percent')} rejected in ${t.yr}` : none;
    case 'equipment':
      return `${countOf(t.dre.forAllTotal, 'election office')} without a paper record`;
    default:
      return t.reporting.median !== null ? `Typical state answered ${percent(t.reporting.median)}` : none;
  }
}

/** Every year covered by a question's measures. */
function yearsFor(store: CoreStore, slug: string): string {
  return yearSpan(CONFIGS[slug]!.measureKeys.flatMap((k) => getAvailableYearsForMeasure(store, k)));
}

export function buildQuestionOverviews(store: CoreStore): QuestionOverview[] {
  const totals = nationalTotals(store);
  return QUESTIONS.map((q) => {
    const years = yearsFor(store, q.slug);
    return {
      slug: q.slug,
      title: q.title,
      topic: q.topic,
      shortDesc: q.shortDesc,
      yearSpan: years,
      findingCount: store.findings.filter((f) => f.questionSlug === q.slug).length,
      headlineStat: headlineFor(q.slug, totals),
      sourceLabel: CONFIGS[q.slug]!.sources(years, store)[0]!,
    };
  });
}

function buildKpis(slug: string, t: Totals, store: CoreStore): Kpis {
  const n = (v: number | null) => v?.toLocaleString('en-US') ?? 'No number';
  const pct = (v: number | null) => (v !== null ? percent(v) : 'No usable number');
  const withRule = (rule: (r: Record<string, any>) => boolean) => countStates(t.laws.filter(rule).map((r) => str(r.State_Abbr)));

  if (slug === 'mail') {
    const [sentBack, rejected] = [
      t.together('mailReturned', t.mail.denominator, ' mail ballots sent back'),
      t.together('mailRejected', t.mail.numerator, ' mail ballots rejected'),
    ];
    const rejectedLead = `${capitalize(perHundred(t.mail.rate ?? 0))} sent back${!rejected.said ? '' : rejected.hasStatesDcGap ? ', in the same places' : ', in 50 states and D.C.'}`;
    return [
      {
        label: 'Mail ballots sent back',
        value: formatCompactNumber(t.mail.denominator),
        detail: appendSentence(`In ${countiesCoverageText(t.mail.matchedCount, t.mail.statewideStates, store)}, ${t.yr}`, sentBack.said),
        technical: `${n(t.mail.denominator)} returned (EAVS ${SURVEY_ITEM_YEAR} C1b, where C9a was also usable)${sentBack.exact}`,
      },
      {
        label: 'Mail ballots rejected',
        value: formatCompactNumber(t.mail.numerator),
        detail: t.mail.rate !== null ? appendSentence(rejectedLead, rejected.said) : 'No usable number',
        technical: `${n(t.mail.numerator)} rejected, ${t.mail.rate !== null ? (t.mail.rate * 100).toFixed(2) : 'n/a'}% (EAVS ${SURVEY_ITEM_YEAR} C9a ÷ C1b)${rejected.exact}`,
      },
      {
        label: 'Arrived too late',
        value: pct(t.late.rate),
        detail: `Of rejected ballots, in ${n(t.late.matchedCount)} counties that gave reasons`,
        technical: `${formatCounts(t.late.numerator, t.late.denominator, 'percent')} (EAVS ${SURVEY_ITEM_YEAR} C9b ÷ C9a)`,
      },
      {
        label: 'States that let voters fix a problem',
        value: withRule((r) => hasBallotCuring(r.tpm_mail_cure)),
        detail: `Statewide rule to tell voters and let them fix at least a signature that does not match, ${t.yr}`,
        technical: 'tpm_mail_cure = notice_and_cure or cure_mismatch_only',
      },
    ];
  }
  if (slug === 'removals') {
    const cutoff = `${t.yr}-12-31`;
    const exits = store.ericTimeline
      .map((r) => (r.exit_effective_date ?? '').trim())
      .filter((d) => d && d <= cutoff)
      .map((d) => Number(d.slice(0, 4)));
    const flagged = t.counties.filter((c) => c.excessPurgeFlag).length;
    const removed = t.together('removed', t.removed.numerator, ' removals');
    const removedScope = removed.said && !removed.hasStatesDcGap ? 'in 50 states and D.C.' : 'in the places with usable numbers';
    return [
      {
        label: 'People taken off the list',
        value: formatCompactNumber(t.removed.numerator),
        detail: t.removed.rate !== null ? appendSentence(`${capitalize(perHundred(t.removed.rate))} registered voters, ${removedScope}`, removed.said) : 'No usable number',
        technical: `${formatCounts(t.removed.numerator, t.removed.denominator, 'percent')} registered (EAVS ${SURVEY_ITEM_YEAR} A12a ÷ A1a)${removed.exact}`,
      },
      {
        label: 'Removed after no reply and no vote',
        value: formatCompactNumber(t.notVoting.numerator),
        detail: t.notVoting.rate !== null ? `${capitalize(perHundredShort(t.notVoting.rate))} people taken off, where offices gave this reason` : 'No usable number',
        technical: `${formatCounts(t.notVoting.numerator, t.notVoting.denominator, 'percent')} removals (EAVS ${SURVEY_ITEM_YEAR} A12e ÷ A12a)`,
      },
      {
        label: 'States that left ERIC',
        value: countOf(exits.length, 'state'),
        detail: exits.length > 0 ? `Stopped sharing voter lists through ERIC, ${yearSpan(exits)}` : `By the end of ${t.yr}`,
        technical: `Effective exit dates to the end of ${t.yr}, eric_membership_timeline.csv`,
      },
      {
        label: 'Far above expected',
        value: countOf(flagged, 'county', 'counties'),
        detail: 'Nationwide. Took off more than twice as many people as moves and deaths would explain',
        technical: 'excess_purge_anomaly_flag = true',
      },
    ];
  }
  if (slug === 'provisional') {
    return [
      provisionalKpi(t),
      {
        label: 'Rejected per 1,000 votes',
        value: t.provisional.rate !== null ? t.provisional.rate.toFixed(1) : 'No usable number',
        detail: 'Across the country',
        technical: `${formatCounts(t.provisional.numerator, t.provisional.denominator, 'ratio')} votes (EAVS ${SURVEY_ITEM_YEAR} E1d ÷ F1a)`,
      },
      {
        label: 'States with Election Day registration',
        value: withRule((r) => r.tpm_same_day_registration === 'yes'),
        detail: `People could register and vote on Election Day ${t.yr}`,
        technical: 'tpm_same_day_registration = yes; early_voting_only not counted',
      },
      {
        label: 'Counties with usable numbers',
        value: pct(t.provisional.matchedCount / Math.max(1, t.counties.length)),
        detail: `${n(t.provisional.matchedCount)} of ${n(t.counties.length)} counties`,
        technical: 'Reported both E1d and F1a, and the two fit together',
      },
    ];
  }
  if (slug === 'uocava') {
    return [
      {
        label: 'Ballots sent out',
        value: formatCompactNumber(t.abroadReturned.denominator),
        detail: `To military and overseas voters, ${t.yr}`,
        technical: `${n(t.abroadReturned.denominator)} sent, in ${n(t.abroadReturned.matchedCount)} counties with usable numbers (EAVS ${SURVEY_ITEM_YEAR} B5a)`,
      },
      {
        label: 'Ballots sent back',
        value: formatCompactNumber(t.abroadReturned.numerator),
        detail: t.abroadReturned.rate !== null ? `${capitalize(perHundred(t.abroadReturned.rate))} sent out` : 'No usable number',
        technical: `${n(t.abroadReturned.numerator)} returned (EAVS ${SURVEY_ITEM_YEAR} B11a)`,
      },
      {
        label: 'Rejected',
        value: formatMeasureValue(t.abroadRejected.rate, 'percent'),
        detail: t.abroadRejected.rate !== null ? `${formatCompactNumber(t.abroadRejected.numerator)} ballots not counted` : 'No usable number',
        technical: `${formatCounts(t.abroadRejected.numerator, t.abroadRejected.denominator, 'percent')} returned (EAVS ${SURVEY_ITEM_YEAR} B24a ÷ B11a)`,
      },
      {
        label: 'Arrived too late',
        value: pct(t.abroadLate?.rate ?? null),
        detail: t.abroadLate ? `Of rejected ballots, where offices gave reasons: ${countStates(t.abroadLate.states)}` : 'No usable number',
        technical: `Each state's eavs_uocava_late_rejection_share, weighted by its rejected ballots${t.abroadLate ? `. In the typical state: ${pct(t.abroadLate.typicalState)}` : ''}`,
      },
    ];
  }
  if (slug === 'equipment') {
    const wait = getTypicalWait(store);
    const list = (rows: Array<{ stateAbbr: string }>) => rows.map((s) => s.stateAbbr).join(', ');
    return [
      {
        label: 'Offices where voting in person leaves no paper',
        value: String(t.dre.forAllTotal),
        detail: `In ${joinWithLimit(t.dre.forAllStates.map((s) => s.stateName), 3)}, ${store.equipmentYear}`,
        technical: `Verified Voting ${store.equipmentYear}: ${t.dre.forAllTotal} paperless DRE for all voters (${list(t.dre.forAllStates)}) of ${t.dre.standaloneTotal} with any standalone paperless DRE (${list(t.dre.standaloneStates)}); ${t.dre.hybridTotal} hybrid assistive counted separately (${list(t.dre.hybridStates)})`,
      },
      {
        label: 'States that require an audit',
        value: withRule((r) => Boolean(r.vv_audit_statute_required_flag)),
        detail: `A law required checking results after the ${t.yr} election`,
        technical: 'vv_audit_statute_required_flag = true',
      },
      {
        label: 'States that allow or require the strongest audits',
        value: withRule((r) => Boolean(r.vv_rla_authorized_or_required_flag)),
        detail: `In ${t.yr}. Officials call these “risk-limiting audits”`,
        technical: 'vv_rla_authorized_or_required_flag = true',
      },
      {
        label: 'Typical wait to vote',
        value: wait !== null ? `${wait.toFixed(1)} min` : 'No usable number',
        detail: `Average for people who voted in person, typical state, ${store.waitYear}`,
        technical: `Median of the states' weighted SPAE means, where n ≥ ${MIN_WAIT_ANSWERS}`,
      },
    ];
  }
  const rep = t.reporting;
  const lowPct = Math.round(LOW_REPORTING_THRESHOLD * 100);
  const highPct = Math.round(HIGH_REPORTING_THRESHOLD * 100);
  return [
    {
      label: 'Typical reporting score',
      value: pct(rep.median),
      detail: `Of the survey's main questions that apply, the share a state answered in ${t.yr}`,
      technical: `Median of 50 states and D.C.; middle half ${pct(rep.p25)}–${pct(rep.p75)}`,
    },
    {
      label: `States at ${highPct}% or higher`,
      value: countStates(rep.states.filter((s) => s.reported >= HIGH_REPORTING_THRESHOLD).map((s) => s.stateAbbr)),
      detail: 'Answered nearly everything',
      technical: `reported_of_applicable_share >= ${HIGH_REPORTING_THRESHOLD}`,
    },
    {
      label: `States below ${lowPct}%`,
      value: countStates(rep.below80.map((s) => s.stateAbbr)),
      detail: `Left more than ${fractionWords(1 - LOW_REPORTING_THRESHOLD)} of the questions unanswered`,
      technical: `reported_of_applicable_share < ${LOW_REPORTING_THRESHOLD}`,
    },
    {
      label: 'Documented issues',
      value: n(activeErrata(store.errataRows).length),
      detail: 'Problems with the survey’s numbers on our list, all years',
      technical: 'answers/assets/upstream_errata.csv (active entries; superseded entries excluded)',
    },
  ];
}

/** Turns Verified Voting's marking-method labels into plain words. Unknown labels pass through. */
function plainMarkingMethod(label: string): string {
  if (!label) return 'Not recorded';
  return label
    .replace(/Direct recording assistive interface without VVPAT for accessibility/i, 'touchscreens without a paper record for voters with disabilities')
    .replace(/DREs with VVPAT/i, 'Touchscreens with a paper record')
    .replace(/DREs without VVPAT/i, 'Touchscreens without a paper record')
    .replace(/Ballot Marking Devices|BMDs/i, 'Machines that print a ballot')
    .replace(/Hand marked paper ballots/i, 'Paper ballots marked by hand')
    .replace(/; /g, ', plus ')
    .replace(/,? and (Machines|Touchscreens)/, (_, w: string) => `, plus ${w.toLowerCase()}`)
    .replace(/, (Machines|Touchscreens)/, (_, w: string) => `, ${w.toLowerCase()}`);
}

export function questionPageSpec(store: CoreStore, slug: string): PageSpec | null {
  const config = CONFIGS[slug];
  const meta = QUESTION_BY_SLUG[slug];
  if (!config || !meta) return null;
  const totals = nationalTotals(store);
  return {
    slug,
    title: meta.title,
    topic: meta.topic,
    whyItMatters: meta.whyItMatters,
    intro: introFor(slug, totals, store),
    kpis: buildKpis(slug, totals, store),
    config,
    findings: store.findings.filter((f) => f.questionSlug === slug),
  };
}

export const questionTileMeasure = (slug: string): string | null => CONFIGS[slug]?.tileMeasure ?? null;

export function buildQuestionDetail(
  store: CoreStore,
  slug: string,
  unusualStates?: ReadonlySet<string>,
): QuestionDetailResponse | null {
  const spec = questionPageSpec(store, slug);
  return spec ? buildPage(store, spec, unusualStates) : null;
}

export function buildPage(
  store: CoreStore,
  page: PageSpec,
  unusualStates?: ReadonlySet<string>,
): QuestionDetailResponse {
  const { slug, config: cfg } = page;
  const yr = store.latestYear;
  const is50PlusDcKey = (k: string) => k.startsWith(`${yr}:`) && is50StateOrDc(store, k.split(':')[1] ?? '');

  // Measures list with real coverage
  const measures = cfg.measureKeys.map((mk) => {
    const spec = MEASURE_SPECS[mk]!;
    let cov = 0;
    if (spec.levelSupport === 'state') {
      const metrics = [...metricsByState(store, yr, mk).values()];
      cov = Math.round((metrics.filter((m) => m.value !== null).length / Math.max(1, metrics.length)) * 100);
    } else {
      const universe = getCountyUniverseForMeasure(store, yr, mk);
      const valid = universe.filter((c) => getMetricFromCounty(c, mk).value !== null).length;
      cov = Math.round((valid / Math.max(1, universe.length)) * 100);
    }
    return {
      key: mk,
      plainName: spec.label,
      description: spec.description,
      formula: spec.formula,
      coveragePct: cov,
      source: spec.source,
      eavsItems: spec.eavsItems,
      exploreKey: mk,
    };
  });

  // Laws & court cases filtered from pre-sorted (newest-first) Parquet tables
  const allLawEvents = store.lawEvents.filter((e) => cfg.lawPattern.test(str(e.policy)));
  const lawEvents = allLawEvents
    .map((e) => {
      const abbr = str(e.State_Abbr).toUpperCase();
      const policyKey = str(e.policy);
      const source = lawEventSource(str(e.source_name), str(e.source_url));
      return {
        id: str(e.event_id) || `${abbr}-${policyKey}-${str(e.effective_date)}`,
        stateAbbr: abbr,
        stateName: store.statesByAbbr.get(abbr)?.name ?? abbr,
        policy: formatPolicyName(policyKey),
        value: formatPolicyRuleValue(e.value, undefined, policyKey),
        direction: str(e.direction),
        effectiveDate: str(e.effective_date),
        isJudicialOverride: Boolean(e.is_judicial_override),
        ended: store.endedRules.get(str(e.event_id)) ?? '',
        ...(source ? { source } : {}),
        notes: whatLawDid(e),
      };
    });

  const allCourtCases = store.purcellCases.filter((c) =>
    cfg.courtPattern.test(`${str(c.topics)} ${str(c.case_name)} ${str(c.summary_excerpt)}`),
  );
  const courtCases = allCourtCases
    .slice(0, page.caseLimit ?? 14)
    .map((c) => ({
      id: str(c.case_uid),
      stateAbbr: str(c.State_Abbr).toUpperCase(),
      caseName: str(c.case_name),
      courtName: str(c.court_name),
      year: cleanNumeric(c.Year),
      dateFiled: str(c.date_filed),
      status: formatCourtDetail(null, c.status),
      topics: str(c.topics),
      emergencyRelief: Boolean(c.emergency_relief_flag),
      ...caseSummary(c),
    }));

  // Equipment breakdown if slug === 'equipment' (50 states & D.C. only)
  let equipmentBreakdown: QuestionDetailResponse['equipmentBreakdown'];
  if (slug === 'equipment') {
    const methodCounts = new Map<string, number>();
    const mfgCounts = new Map<string, number>();
    const vvStates = store.vvInventory.filter((r) => is50StateOrDc(store, str(r.State_Abbr)));
    const totalJ = vvStates.length;
    for (const r of vvStates) {
      const isAllMail =
        boolVal(r.verifier_all_mail_ballot) === true ||
        /^yes$/i.test(str(r.verifier_all_mail_ballot));
      const method = isAllMail
        ? 'Every voter is mailed a ballot'
        : plainMarkingMethod(str(r.verifier_ed_marking_method));
      methodCounts.set(method, (methodCounts.get(method) ?? 0) + 1);
      const mfg = str(r.verifier_primary_manufacturer) || 'Not recorded or several';
      mfgCounts.set(mfg, (mfgCounts.get(mfg) ?? 0) + 1);
    }
    const markingMethods = Array.from(methodCounts.entries())
      .map(([label, count]) => ({ label, count, sharePct: (count / Math.max(1, totalJ)) * 100 }))
      .sort((a, b) => b.count - a.count);
    const manufacturers = Array.from(mfgCounts.entries())
      .map(([label, count]) => ({ label, count, sharePct: (count / Math.max(1, totalJ)) * 100 }))
      .sort((a, b) => b.count - a.count)
      .slice(0, 6);
    const paperlessDiscrepancies = buildDreAuditSummary(store).notableRows.slice(0, 12);

    const auditStatesCount = Array.from(store.lawPanelByStateYear.entries()).filter(
      ([k, r]) => is50PlusDcKey(k) && Boolean(r.vv_audit_statute_required_flag),
    ).length;
    const rlaStatesCount = Array.from(store.lawPanelByStateYear.entries()).filter(
      ([k, r]) => is50PlusDcKey(k) && Boolean(r.vv_rla_authorized_or_required_flag),
    ).length;

    equipmentBreakdown = {
      year: store.equipmentYear,
      totalJurisdictions: totalJ,
      markingMethods,
      manufacturers,
      auditStatesCount,
      rlaStatesCount,
      paperlessDiscrepancies,
    };
  }

  const years = yearSpan(cfg.measureKeys.flatMap((k) => getAvailableYearsForMeasure(store, k)));
  return {
    slug,
    title: page.title,
    topic: page.topic,
    plainIntro: page.intro,
    whyItMatters: page.whyItMatters,
    yearSpan: years,
    latestYear: yr,
    kpis: page.kpis,
    findings: page.findings.map(toCardSummary),
    tileMap: mapWorthShowing(cfg.tileMeasure ? buildStateTileMap(store, yr, cfg.tileMeasure, unusualStates) : null),
    measures,
    lawsAndCourts: {
      lawEventTotal: allLawEvents.length,
      courtCaseTotal: allCourtCases.length,
      lawEvents,
      courtCases,
    },
    equipmentBreakdown,
    about: {
      sources: cfg.sources(years, store),
      limitations: typeof cfg.limitations === 'function' ? cfg.limitations(store) : cfg.limitations,
      methodNote: cfg.methodNote,
    },
  };
}

/** Attaches optional multi-year history panels to a question page, omitting `history` when empty. */
export async function attachQuestionHistory(
  store: CoreStore,
  slug: string,
  page: QuestionDetailResponse | null,
  loadHistory: (store: CoreStore) => Promise<QuestionDetailResponse['history']> = overseasBallotsPanels,
): Promise<QuestionDetailResponse | null> {
  if (!page || slug !== 'uocava') return page;
  const history = await loadHistory(store);
  return history && history.length > 0 ? { ...page, history } : page;
}
