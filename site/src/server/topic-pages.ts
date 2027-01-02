/**
 * The nine topic pages. Topics that took over an older question page start from that page and add
 * to it. The others are described here. As on the question pages, fixed text explains a term or a
 * method, and anything that states a fact about elections is read from the live tables.
 */
import {
  cleanNumeric,
  computeQuantiles,
  formatCompactNumber,
  formatMeasureValue,
  hasBallotCuring,
  MIN_PEERS,
  MIN_WAIT_ANSWERS,
  sumPairedRatio,
} from './analytics.js';
import { blankedNumbers, unexplainedTotalBlanks } from './blanked-numbers.js';
import {
  boolVal,
  getMetricFromCounty,
  is50StateOrDc,
  getTypicalWait,
  metricsByState,
  normalizeFips,
  str,
  wordsFor,
  type CoreStore,
  type CountyYearRecord,
  SURVEY_ITEM_YEAR,
  usableIn,
} from './core-store.js';
import { isEligibleMailReasonCounty, isEligibleRemovalReasonCounty } from './site-integrity.js';
import { officeRow } from './offices.js';
import { pollingPlacePanels } from './polling-places.js';
import { pollingShocksPanels } from './panels/polling-shocks-panel.js';
import { subcountyAccessPanels } from './panels/subcounty-access-panel.js';
import { MAIL_REASONS, type MailReason, type MailReasonKind } from './mail-reasons.js';
import { PROVISIONAL_REASONS, rejectedForReasons } from './provisional-reasons.js';
import { statesHighByRepeats } from './repeat-ballots.js';
import { companionTablesFor, tablesForTopic } from './data-library.js';
import { loadCorrections, loadParquetTable } from './sources.js';
import { countOf, countStates, joinWords, perHundred, yearSpan } from './narrative.js';
import { buildStateReportingSummary } from './reporting.js';
import { registryAdaLimitation, registrySources } from './registry-context.js';
import { equipmentGapPanels, missingForStatesPanels } from './records-panels.js';
import { reconciliationPanels } from './panels/reconciliation-panel.js';
import { newestTurnoutPanels } from './newest-turnout.js';
import { motorVehiclePanels, reportingTrendPanels } from './survey-series.js';
import { ericRctOutreachPanels } from './panels/eric-rct-outreach-panel.js';
import { equalAccessOverview, equalAccessPanels, plainLanguage } from './equal-access-panels.js';
import { churnEricPanels } from './panels/churn-eric-panel.js';
import { buildAccessGapsPanels } from './panels/access-gaps-panel.js';
import { appendSentence, buildPage, buildQuestionOverviews, nationalTotals, pollingPlacesTechnical, provisionalKpi, provisionalSentence, questionPageSpec, type Kpis, type PageConfig, type PageSpec } from './question-pages.js';
import { ELECTION_RESULTS_TOPIC, SHOW_ELECTION_RESULTS, SHOW_LIVE_WAIT_TIMES, TOPIC_BY_SLUG, TOPIC_COMPANION_TABLES, TOPICS } from './topics.js';
import { darkGoldLawsPanels } from './bench-context.js';
import { moneyOutliersPanels } from './panels/money-outliers-panel.js';
import { isIsoDay } from './law-status.js';
import { ruleChangesPanel, rulesChangedBetween, rulesElection } from './rule-changes.js';
import { auditabilityPanels } from './panels/auditability-panel.js';
import { votingMethodsPanels } from './panels/voting-methods-panel.js';
import { residualCvrScannersPanels } from './panels/residual-cvr-scanners-panel.js';
import { buildGrantReceiptsPanels, buildPurcellCitationsPanel } from './panels/grants-purcell-panel.js';
import { buildLawsCourtsPanel } from './panels/laws-courts-panel.js';
import {
  darkGoldDreOfficePanel,
  darkGoldMailPanels,
  darkGoldMoneyPanel,
  groupSum,
  loadMoney,
  officesGranted,
  type MoneyTables,
  type Row,
} from './topic-panels.js';
import { mailSqueezePanel } from './panels/mail-squeeze-panel.js';
import { mailRejectionsDeepPanels } from './panels/mail-rejections-deep-panel.js';
import {
  buildTopicMailEssayInput,
  buildTopicVendorLedgerPayload,
  buildTopicVoterRollEssayInput,
} from './topic-essays.js';
import { toCardSummary } from './views.js';
import type { DataPanel, StateReportingBar, TopicCardData, TopicDetailResponse } from './types.js';
import { percent } from '../percent.js';

type Totals = ReturnType<typeof nationalTotals>;

const n = (v: number) => Math.round(v).toLocaleString('en-US');
const usd = (v: number) => (v >= 1_000_000 ? `$${(v / 1_000_000).toFixed(1)} million` : `$${n(v)}`);
const pct = (v: number | null) => formatMeasureValue(v, 'percent');
const MAX_ROWS = 10;

/** How a court ends what another court decided. */
const STOPPED_BY_A_COURT = new Set(['stayed', 'vacated', 'reversed', 'enjoined']);

/** Rule changes that have taken effect, the ones of them that a court made, and those with a date still to come. */
function ruleChanges(store: CoreStore): { past: number; byCourt: number; byCourtStopped: number; coming: number; years: number[] } {
  const today = new Date().toISOString().slice(0, 10);
  const past = store.lawEvents.filter((e) => str(e.effective_date) && str(e.effective_date) <= today);
  const coming = store.lawEvents.filter((e) => str(e.effective_date) > today);
  const byCourt = past.filter((e) => boolVal(e.is_judicial_override) === true);
  const stopped = byCourt.filter((e) => STOPPED_BY_A_COURT.has(str(e.ends_kind)) && isIsoDay(str(e.end_date)) && str(e.end_date) <= today);
  return { past: past.length, byCourt: byCourt.length, byCourtStopped: stopped.length, coming: coming.length, years: past.map((e) => Number(str(e.effective_date).slice(0, 4))) };
}

/** The words under a topic's description: how much is waiting on its page. */
function leadsLine(store: CoreStore, slug: string): string {
  if (slug === 'laws') {
    // Not the length of the list of changes: many of its entries leave the rule itself as it was.
    const { year } = stateRules(store);
    return `${countOf(changedSinceLastElection(store, year).length, 'voting rule')} changed from ${year - 2} to ${year}`;
  }
  const own = store.findings.filter((f) => f.topicSlug === slug);
  const places = own.filter((f) => f.kind === 'place').length;
  const patterns = own.length - places;
  const parts = [
    places > 0 ? `${countOf(places, 'place')} on our list` : '',
    patterns > 0 ? `${countOf(patterns, 'pattern')} across states` : '',
  ].filter(Boolean);
  return parts.join(', ') || 'See what the records show';
}

export function buildTopicCards(store: CoreStore): TopicCardData[] {
  return TOPICS.map((t) => ({
    slug: t.slug,
    name: t.name,
    title: t.title,
    shortDesc: t.shortDesc,
    sources: t.sources,
    findingCount: store.findings.filter((f) => f.topicSlug === t.slug).length,
    leadsLine: leadsLine(store, t.slug),
  }));
}

export function reportingBars(store: CoreStore): StateReportingBar[] {
  return buildStateReportingSummary(store, store.latestYear).states.map((s) => ({
    stateAbbr: s.stateAbbr,
    stateName: s.stateName,
    reportedPct: s.reportedPct,
    notAvailablePct: s.notAvailablePct,
    blankPct: s.blankPct,
    notApplicablePct: s.notApplicablePct,
    tier: s.tier,
    jurisdictions: s.jurisdictions,
  }));
}

// ---------------------------------------------------------------------------------------------
// Topics that did not have a question page
// ---------------------------------------------------------------------------------------------

const CONFIGS: Record<string, PageConfig> = {
  'polling-places': {
    tileMeasure: 'voters_per_polling_place',
    measureKeys: ['voters_per_polling_place', 'dropboxes_per_100k', 'wait_minutes'],
    lawPattern: /^(early_voting|drop_boxes|no_excuse|weekend|vote_center|polling)/i,
    courtPattern: /polling|precinct|drop.?box|early.?vot|poll hours|wait/i,
    sources: (years, store) => [
      `Federal election survey (EAVS), Sections D and F, ${years}`,
      `Survey of the Performance of American Elections (MIT), ${store.waitYear}`,
      'Wait times that counties post on election days',
      ...registrySources(store.countiesByYear.get(store.latestYear) ?? []),
    ],
    limitations: [
      'Polling places come in different sizes. A big one with many check-in tables can serve more voters without a line.',
      'We do not know how far each voter traveled. The records say how many places opened, not who went where.',
      'Wait times are direct weighted averages for people who voted in person, from a survey of about 200 voters per state (not modeled estimates). They do not show one busy polling place.',
    ],
    methodNote:
      'We divide the people who voted in person on Election Day by the polling places open that day. Then we compare each county with similar counties, its own state and its own past.',
  },
  votes: {
    tileMeasure: 'turnout_rate',
    measureKeys: ['turnout_rate', 'provisional_rejection_per_1k', 'uocava_rejection_rate', 'no_president_vote_rate'],
    lawPattern: /^(voter_id|student_id|same_day_registration|provisional|early_voting|felony)/i,
    courtPattern: /provisional|voter id|turnout|overseas|military|count/i,
    sources: (years) => [
      `Federal election survey (EAVS), Sections B, E and F, ${years}`,
      'UF Election Lab estimates of eligible citizens',
      'Certified results, from MIT Election Lab',
    ],
    limitations: [
      'We have the ballots with no countable vote for president from only some states. Others count them too.',
      'A blank vote can be a choice. The records do not say who skipped a race on purpose.',
    ],
    methodNote:
      "We divide the ballots counted by the citizens eligible to vote. That leaves out people who live here but can't vote, such as noncitizens. Where nobody has estimated the eligible citizens, we divide by all voting-age citizens, say so, and compare the result only with rates worked out that way.",
  },
  money: {
    tileMeasure: 'spending_per_voter',
    measureKeys: ['spending_per_voter'],
    lawPattern: /private_fund|grant/i,
    courtPattern: /fund(ing|ed) election|private (grant|fund)|zuckerberg|ctcl/i,
    sources: (years) => [
      `State-published county budgets, ${years}`,
      'Open checkbooks of states, counties and cities',
      'Tax filings of the groups that gave grants (IRS Form 990)',
    ],
    limitations: [
      'We have county election budgets that can be compared from only some states. The rest are left blank.',
      'Payments to vendors come only from the public checkbooks we have. They are not a national total.',
      'Counties pay for elections in different ways. Some costs, such as shared offices or pensions, can sit in another budget, so the real cost is often higher.',
      'Smaller counties typically spend more per voter because fixed election costs are spread across fewer voters.',
    ],
    methodNote:
      'We average four years of spending, because buying new machines makes one year look high. We use only budgets that cover elections alone.',
  },
  'equal-access': {
    tileMeasure: null,
    measureKeys: ['disability_turnout_gap'],
    lawPattern: /^(ballot_return_assistance|curbside|language|disab)/i,
    courtPattern: /disab|language|tribal|native|reservation|section 203|\bada\b/i,
    sources: (years) => [
      `Census voting survey, adjusted to official turnout, ${years}`,
      'Census list of places that must offer help in another language',
      'Census maps of tribal land',
      'State voter registration files where race is recorded, where published',
    ],
    limitations: (store) => [
      'Turnout by disability is an estimate from a survey. In small states it can move a lot from one election to the next.',
      registryAdaLimitation(store.countiesByYear.get(store.latestYear) ?? []),
      'A gap shows that something differs between groups. It does not show the cause.',
    ],
    methodNote:
      'We take the turnout of people without a disability and subtract the turnout of people with one, state by state.',
  },
  laws: {
    tileMeasure: null,
    measureKeys: [],
    lawPattern: /./,
    courtPattern: /./,
    sources: () => [
      'Times, Places and Manner, a list of state voting laws',
      'Lawsuits over voting rules',
      'Supreme Court orders in election cases',
      'Verified Voting audit laws',
    ],
    limitations: [
      'We track the rules most likely to change how people vote. We do not track every election law.',
      'These are the rules on paper. What voters met at the polls can differ.',
      'The authors of Times, Places and Manner researched its entries with the help of AI tools. They say that they checked them against the text of the law, order or ruling wherever it could be read.',
      'A court case is listed because of its subject. That does not mean it changed a rule.',
      'A change near an odd number is a clue, not a cause.',
    ],
    methodNote: 'We list each rule with the date it took effect, then mark which rules were in force on each election day.',
  },
};

/** Which states had each rule at the newest election that the table of rules covers, which can be newer than the survey's. */
export function stateRules(store: CoreStore) {
  const year = rulesElection(
    [...store.lawPanelByStateYear.keys()].map((k) => Number(k.split(':')[0])),
    undefined,
    store.latestYear,
  );
  const laws = [...store.lawPanelByStateYear]
    .filter(([k]) => k.startsWith(`${year}:`) && is50StateOrDc(store, k.split(':')[1] ?? ''))
    .map(([, r]) => r);
  const having = (f: (r: Row) => boolean) => laws.filter(f).map((r) => str(r.State_Abbr));
  return {
    year,
    fix: having((r) => hasBallotCuring(r.tpm_mail_cure)),
    sameDay: having((r) => r.tpm_same_day_registration === 'yes'),
    sameDayEarlyOnly: having((r) => r.tpm_same_day_registration === 'early_voting_only'),
    noRegistration: having((r) => r.tpm_same_day_registration === 'no_registration'),
    audit: having((r) => Boolean(r.vv_audit_statute_required_flag)),
  };
}

/** The rules that read differently than at the election before, in the 50 states and D.C. */
export function changedSinceLastElection(store: CoreStore, year: number) {
  const rows = [...store.lawPanelByStateYear.values()].filter((r) => is50StateOrDc(store, str(r.State_Abbr).toUpperCase()));
  return rulesChangedBetween(rows, store.lawEvents, year - 2, year);
}

function stateValues(store: CoreStore, key: string, year = store.latestYear) {
  return [...metricsByState(store, year, key)]
    .flatMap(([abbr, { value, denominatorBasis }]) => (value === null ? [] : [{ abbr, name: nameOf(store, abbr), value, denominatorBasis }]))
    .sort((a, b) => b.value - a.value);
}

const statePath = (abbr: string) => `/places/${abbr.toLowerCase()}`;
const countyPath = (c: CountyYearRecord) => `${statePath(c.stateAbbr)}/${c.fips}`;
/** The page for the place whose office this is: a state, a county, or a city that is its own county. */
function officePath(store: CoreStore, office: string, stateAbbr: string): string | undefined {
  if (/^state of /i.test(office)) return statePath(stateAbbr);
  const bare = (s: string) => s.toLowerCase().replace(/^(city and county|city|county) of /, '').replace(/ (county|city)$/, '');
  const same = [...store.countiesByFips.values()].filter((c) => c.stateAbbr === stateAbbr && bare(c.name) === bare(office));
  // "Fairfax" could be the city or the county. Without a clear match there is no link.
  const [county] = same.length === 1 ? same : same.filter((c) => c.name.toLowerCase() === office.toLowerCase());
  return county && `${statePath(stateAbbr)}/${county.fips}`;
}
const nameOf = (store: CoreStore, abbr: string) => store.statesByAbbr.get(abbr)?.name ?? abbr;

/** How far an office's ways of voting may add up from its total before we leave the office out. */
const WAYS_TOLERANCE = 0.05;
const WAYS_COLUMNS = [
  'turnout_tot',
  'turnout_ed',
  'turnout_ev',
  'turnout_mail',
  'turnout_allmail',
  'turnout_prov',
  'turnout_uocava',
  'turnout_oth',
] as const;

/**
 * Ballots by how they were cast. The county tables leave out all-mail places, so this reads the
 * survey itself. Some offices skip a way of voting or count a ballot twice, so only offices whose
 * ways add up to their total and have no blanked correction are used; `covered` says what share of ballots that is.
 */
export async function waysPeopleVoted(
  store: CoreStore,
  year: number,
  loadRows: typeof loadParquetTable = loadParquetTable,
  loadCorrectionsFn: typeof loadCorrections = loadCorrections,
) {
  const rows = (
    await loadRows<Row>('timeseries', [
      'eavs_row_id', 'Year', 'State_Abbr', 'FIPSCode', 'Jurisdiction_Name', 'county_fips', ...WAYS_COLUMNS,
    ])
  ).filter((r) => Number(r.Year) === year && is50StateOrDc(store, str(r.State_Abbr)));
  const officeByRow = new Map<string, (typeof store.officesByStateYear extends Map<string, infer V> ? V : never)[number]>();
  for (const st of store.statesByAbbr.values()) {
    if (st.isTerritory) continue;
    for (const o of store.officesByStateYear.get(`${year}:${st.abbr}`) ?? []) officeByRow.set(o.surveyRow, o);
  }
  const corrections = rows.length ? loadCorrectionsFn() : [];
  const blanked = blankedNumbers(corrections, WAYS_COLUMNS);
  const unexplained = unexplainedTotalBlanks(corrections, WAYS_COLUMNS);
  const totalBlanksOf = (r: Row, o: NonNullable<ReturnType<typeof officeByRow.get>>) => {
    const abbr = str(r.State_Abbr).toUpperCase();
    const county = o.countyFips ?? normalizeFips(r.county_fips);
    return {
      stateU: unexplained(year, abbr),
      countyU: /^\d{5}$/.test(county) ? unexplained(year, county) : null,
    };
  };
  const count = (r: Row, ...keys: string[]) => keys.reduce((total, k) => total + Math.max(0, cleanNumeric(r[k]) ?? 0), 0);
  const totalOf = (r: Row) => {
    const o = officeByRow.get(officeRow(r));
    if (!o || o.heldInState.has('ballots') || blanked.onRow(r).has('turnout_tot')) return 0;
    const { stateU, countyU } = totalBlanksOf(r, o);
    if (stateU.has('turnout_tot') || countyU?.has('turnout_tot')) return 0;
    return o.ballots ?? count(r, 'turnout_tot');
  };
  const usable = rows.filter((r) => {
    const o = officeByRow.get(officeRow(r));
    if (!o) return false;
    if (
      o.heldInState.has('ballots') ||
      o.heldInState.has('election_day') ||
      o.heldInState.has('early_voting') ||
      o.heldInState.has('mail_returned') ||
      o.heldInState.has('mail')
    ) return false;
    if (blanked.onRow(r).size > 0) return false;
    const { stateU, countyU } = totalBlanksOf(r, o);
    if (stateU.size > 0 || (countyU !== null && countyU.size > 0)) return false;
    return true;
  });
  const all = rows.reduce((total, r) => total + totalOf(r), 0);

  const ways = [
    { label: 'In person on Election Day', keys: ['turnout_ed'] },
    { label: 'In person before Election Day', keys: ['turnout_ev'] },
    { label: 'By mail', keys: ['turnout_mail', 'turnout_allmail'] },
    { label: 'Backup, military and overseas ballots', keys: ['turnout_prov', 'turnout_uocava'] },
    { label: 'Other ways', keys: ['turnout_oth'] },
  ];
  const everyWay = ways.flatMap((w) => w.keys);
  const complete = usable.filter((r) => {
    const total = totalOf(r);
    return total > 0 && Math.abs(count(r, ...everyWay) / total - 1) <= WAYS_TOLERANCE;
  });
  const counted = complete.reduce((total, r) => total + count(r, ...everyWay), 0);
  const inStates = new Set(complete.map((r) => str(r.State_Abbr)));
  const withEarly = new Set(complete.filter((r) => count(r, 'turnout_ev') > 0).map((r) => str(r.State_Abbr)));
  const names = (abbrs: Iterable<string>) => [...abbrs].map((s) => store.statesByAbbr.get(s)?.name ?? s).sort();
  const bars = ways
    .map((w) => ({ label: w.label, value: counted > 0 ? complete.reduce((total, r) => total + count(r, ...w.keys), 0) / counted : 0 }))
    .filter((w) => w.value > 0)
    .sort((a, b) => b.value - a.value)
    .map((w) => ({ ...w, formatted: percent(w.value) }));
  return {
    bars: counted > 0 ? bars : [],
    covered: all > 0 ? complete.reduce((total, r) => total + totalOf(r), 0) / all : 0,
    leftOut: names([...new Set(rows.map((r) => str(r.State_Abbr)))].filter((s) => !inStates.has(s))),
    noEarly: names([...inStates].filter((s) => !withEarly.has(s))),
  };
}

export { plainLanguage };

const loadSupremeCourt = () => loadParquetTable<Row>('scotus-shadow-docket-elections');
/** An "A" in the docket number marks an urgent request. Newest first, each one once, without requests about filing papers. */
export const urgentRequests = (rows: Row[]): Row[] =>
  rows
    .filter((r) => str(r.docket_number).includes('A') && !/ file/i.test(str(r.action_class)))
    .sort((a, b) => str(b.date).localeCompare(str(a.date)))
    .filter((r, i, all) => all.findIndex((x) => x.docket_number === r.docket_number) === i);
/** "Granted/Denied" means the Court gave part of what was asked. */
const outcome = (r: Row) => {
  const relief = str(r.relief);
  const granted = /granted/i.test(relief) || boolVal(r.relief_granted) === true;
  return granted && /denied/i.test(relief) ? 'Granted in part' : granted ? 'Granted' : /denied/i.test(relief) ? 'Denied' : relief || 'Not recorded';
};

export async function newTopicSpec(
  store: CoreStore,
  slug: string,
  t: Totals,
  moneyPromise?: Promise<MoneyTables>,
): Promise<PageSpec> {
  const meta = TOPIC_BY_SLUG[slug]!;
  const base = {
    slug,
    title: meta.title,
    topic: meta.name,
    whyItMatters: meta.whyItMatters,
    config: CONFIGS[slug]!,
    findings: store.findings.filter((f) => f.topicSlug === slug),
  };
  const none = 'No usable number';

  switch (slug) {
    case 'polling-places': {
      const total = t.counties.reduce((sum, c) => sum + (c.pollingPlaces ?? 0), 0);
      const reported = t.counties.filter((c) => c.pollingPlaces !== null).length;
      const load = computeQuantiles(t.counties.map((c) => getMetricFromCounty(c, 'voters_per_polling_place').value))?.median ?? null;
      const boxes = t.counties.reduce((sum, c) => sum + (c.dropboxes ?? 0), 0);
      const boxCounties = t.counties.filter((c) => (c.dropboxes ?? 0) > 0).length;
      const wait = getTypicalWait(store);
      const places = t.together('pollingPlaces', total, ' polling places', n);
      const kpis: Kpis = [
        {
          label: 'Polling places open',
          value: n(total),
          detail: `On Election Day ${t.yr}, in ${countOf(reported, 'county', 'counties')} with a usable number`,
          technical: pollingPlacesTechnical(store, t.yr, total, places),
        },
        {
          label: 'Voters for each one',
          value: load !== null ? n(load) : none,
          detail: `In the typical county, on Election Day ${t.yr}`,
          technical: 'Median of eavs_turnout_ed ÷ eavs_pollplace_ed',
        },
        {
          label: 'Drop boxes',
          value: n(boxes),
          detail: `Open on any day in ${countOf(boxCounties, 'county', 'counties')}, ${t.yr}`,
          technical: 'Sum of eavs_dropbox_tot',
        },
        {
          label: 'Typical wait to vote',
          value: wait !== null ? `${wait.toFixed(1)} min` : none,
          detail: `Average for people who voted in person, typical state, ${store.waitYear}`,
          technical: `Median of the states' weighted SPAE means, where n ≥ ${MIN_WAIT_ANSWERS}`,
        },
      ];
      return {
        ...base,
        kpis,
        intro:
          load !== null
            ? `${wait !== null ? `In the typical state, people who voted in person waited about ${Math.round(wait)} minutes on average in ${store.waitYear}, according to a national voter survey. ` : ''}On Election Day ${t.yr}, the typical county had one polling place for every ${n(load)} people who voted in person.`
            : `See how many polling places each county opened in ${t.yr}.`,
      };
    }

    case 'votes': {
      const national = stateValues(store, 'turnout_rate');
      const typical = computeQuantiles(national.map((s) => s.value))?.median ?? null;
      const { nounPlural, formula } = wordsFor('turnout_rate', national);
      const skipped = stateValues(store, 'no_president_vote_rate');
      const ballotStates = [...store.statesByAbbr.values()].filter((s) => !s.isTerritory);
      let cast = 0;
      const reporting: string[] = [];
      for (const st of ballotStates) {
        const offices = (store.officesByStateYear.get(`${t.yr}:${st.abbr}`) ?? []).filter(
          (o) => !o.heldInState.has('ballots') && o.ballots !== null,
        );
        if (offices.length > 0) {
          reporting.push(st.abbr);
          for (const o of offices) cast += o.ballots ?? 0;
        }
      }
      const ballots = t.together('ballots', cast, ' ballots');
      const ballotScope = ballots.said && !ballots.hasStatesDcGap ? '' : ', from the offices with usable numbers';
      const prov = provisionalSentence(t).replace(/^In \d{4},\s+/, '');
      const provText = prov ? ` ${prov[0]!.toUpperCase()}${prov.slice(1)}` : '';
      return {
        ...base,
        intro:
          typical !== null
            ? `In ${t.yr}, ${perHundred(typical)} ${nounPlural} voted in the typical state.${provText}`
            : 'See how many people voted, and which ballots were not counted.',
        kpis: [
          {
            label: 'Ballots cast',
            value: formatCompactNumber(cast),
            detail: appendSentence(`In ${countStates(reporting)}${ballotScope}, ${t.yr}`, ballots.said),
            technical: `${n(cast)} (EAVS ${SURVEY_ITEM_YEAR} F1a, without the numbers marked as inconsistent)${ballots.exact}`,
          },
          {
            label: 'Typical turnout',
            value: pct(typical),
            detail: `Of ${nounPlural}, in the typical state`,
            technical: `Median of ${national.length}, counting D.C. as a state; ${formula}`,
          },
          provisionalKpi(t),
          {
            label: 'No countable vote for president',
            value: skipped.length > 0 ? `${pct(skipped.at(-1)!.value)} to ${pct(skipped[0]!.value)}` : none,
            detail: `Of ballots, in the ${countStates(skipped.map((s) => s.abbr))} we have it for`,
            technical: `MEDSL residual votes ÷ total votes; ${skipped.map((s) => s.abbr).sort().join(', ')}`,
          },
        ],
      };
    }

    case 'money': {
      const { payments, grants } = await (moneyPromise ?? loadMoney());
      const spends = t.counties.flatMap((c) => (c.spendingPerVoter !== null ? [c] : []));
      const typical = spendingByState(spends).map((s) => ({ ...s, state: nameOf(store, s.abbr), said: formatMeasureValue(s.median, 'dollars') }));
      const comparable = typical.filter((s) => s.count >= MIN_PEERS + 1);
      const comparableCount = comparable.reduce((sum, s) => sum + s.count, 0);
      const [most, least] = [typical[0], typical.at(-1)];
      const payers = new Set(payments.map((r) => str(r.jurisdiction_name))).size;
      const byYear = groupSum(grants, (r) => str(r.tax_year), (r) => cleanNumeric(r.total_grant_usd));
      const top = byYear[0];
      return {
        ...base,
        intro:
          most && least
            ? `In ${t.yr}, the typical county spent about ${least.said} a year on elections per active registered voter in ${least.state}${most === least ? '' : ` and about ${most.said} in ${most.state}. Each state counts different costs, so this does not show which one pays more for the same work`}. We have numbers for ${countOf(spends.length, 'county', 'counties')}, all in ${joinWords(typical.map((s) => s.state).sort())}.`
            : 'See what local offices spend on elections, where budgets are public.',
        kpis: [
          {
            label: 'Typical yearly spending',
            value: most && least ? [...new Set([least.said, most.said])].join(' to ') : none,
            detail: `For each active registered voter, in the typical county of each state, over the four years to ${t.yr}`,
            technical: 'Median of cycle4_total_spend_per_active_voter per state where is_headline_comparable',
          },
          {
            label: 'Counties we can compare',
            value: n(comparableCount),
            detail: `In the ${countOf(comparable.length, 'state')} whose budgets we have for the four years to ${t.yr}, each with others in its state`,
            technical: comparable.map((s) => s.state).sort().join(', '),
          },
          {
            // Each checkbook covers its own years, so their total means nothing.
            label: 'Public checkbooks we have',
            value: n(payers),
            detail: `From offices of states, counties and cities. Their payments to election companies are listed below, for budget years ${yearSpan(payments.map((r) => Number(r.Year)))}`,
            technical: 'award_or_paid_basis = cash_disbursement; contract ceilings left out',
          },
          {
            label: 'Private grants',
            value: top ? usd(top.sum) : none,
            detail: top ? `To ${n(officesGranted(top.rows))} public offices in ${top.key}, the biggest year` : none,
            technical: 'IRS Form 990 Schedule I, is_government_grantee = true',
          },
        ],
      };
    }

    case 'equal-access':
      return { ...base, ...equalAccessOverview(store, t.yr, t.counties) };

    default: {
      const urgent = urgentRequests(await loadSupremeCourt());
      const rules = stateRules(store);
      const changes = ruleChanges(store);
      const sinceLast = changedSinceLastElection(store, rules.year);
      return {
        ...base,
        caseLimit: 60,
        intro: `Between the ${rules.year - 2} and ${rules.year} elections, ${countOf(sinceLast.length, 'voting rule')} changed in ${countStates([...new Set(sinceLast.map((c) => c.abbr))])}. On Election Day ${rules.year}, ${countStates(rules.fix)} had to let voters fix a mail ballot problem, and ${countStates(rules.sameDay)} let people register and vote that day.`,
        kpis: [
          {
            label: 'Rule changes on record',
            value: n(changes.past),
            detail: `Took effect ${yearSpan(changes.years)}. One law can change several rules, and many changes are only to a detail.${changes.coming > 0 ? ` ${n(changes.coming)} more have a later date.` : ''}`,
            technical: 'law-in-force-events, without the rules already in force when the table starts',
          },
          {
            label: 'Changes made by a court',
            value: n(changes.byCourt),
            detail: `Of the rule changes on record.${changes.byCourtStopped > 0 ? ` A court later stopped or paused ${n(changes.byCourtStopped)} of them.` : ''}`,
            technical: 'is_judicial_override = true; stopped: ends_kind in (stayed, vacated, reversed, enjoined)',
          },
          {
            label: 'Court records on voting',
            value: n(store.purcellCases.length),
            detail: 'Combined across four overlapping court lists, with duplicates and non-election cases removed.',
            technical: 'purcell-litigation-cases (oncePerLawsuit)',
          },
          {
            label: 'Urgent Supreme Court requests',
            value: n(urgent.length),
            detail: `In election cases, ${yearSpan(urgent.map((r) => Number(r.Year)))}`,
            technical: 'scotus-shadow-docket-elections, docket numbers with an A',
          },
        ],
      };
    }
  }
}

// ---------------------------------------------------------------------------------------------
// Panels: one extra look at each topic
// ---------------------------------------------------------------------------------------------

/** What the typical county of each state spends, the highest first. States count different costs, so no number covers them all. */
const spendingByState = (counties: CountyYearRecord[]) =>
  groupSum(counties.filter((c) => c.spendingPerVoter !== null), (c) => c.stateAbbr, () => 1)
    .map((g) => ({ abbr: g.key, count: g.rows.length, median: computeQuantiles(g.rows.map((c) => c.spendingPerVoter))!.median }))
    .sort((a, b) => b.median - a.median);

/** Every survey reason, plus what offices wrote in, as shares of all rejected ballots in eligible counties (B8). */
export const mailReasonShares = (counties: CountyYearRecord[]) =>
  reasonShares(counties.filter((c) => isEligibleMailReasonCounty(c)).map((c) => ({ rejected: c.mailRej!, reasons: c.mailRejReasons! })), MAIL_REASONS);

export function reasonShares(
  places: ReadonlyArray<{ rejected: number; reasons: MailReason[] }>,
  kinds: MailReasonKind[],
): Array<{ label: string; value: number; formatted: string }> {
  const rejected = places.reduce((sum, p) => sum + p.rejected, 0);
  if (rejected === 0) return [];
  const total = (matches: (r: MailReason) => boolean) =>
    places.reduce((sum, p) => sum + p.reasons.filter(matches).reduce((s, r) => s + r.count, 0), 0);
  const known = new Set(kinds.map((r) => r.key));
  return [
    ...kinds.map((r) => ({ label: r.label, value: total((x) => x.key === r.key) / rejected })),
    { label: 'Another reason the office wrote in', value: total((x) => !known.has(x.key)) / rejected },
  ]
    .filter((r) => r.value >= 0.005)
    .sort((a, b) => b.value - a.value)
    .map((r) => ({ ...r, formatted: percent(r.value) }));
}

/** Panel for why provisional ballots were rejected; null when no eligible reasons exist so no empty or NaN% panel is emitted. */
export function provisionalReasonsPanel(store: CoreStore, year: number): DataPanel | null {
  const refused = rejectedForReasons(store, year);
  const provBars = reasonShares(refused.places, PROVISIONAL_REASONS);
  const provCovered = refused.places.reduce((sum, p) => sum + p.rejected, 0);
  if (provBars.length === 0 || refused.rejected <= 0 || provCovered <= 0) return null;
  return {
    id: 'provisional-reasons',
    eyebrow: `Federal election survey, ${year}`,
    heading: 'Why were provisional ballots rejected?',
    text: "Voters get a provisional ballot when their name or eligibility can't be confirmed at the polls. An office checks it after Election Day. Of those rejected, the share turned down for each reason.",
    bars: provBars,
    note:
      `Covers ${percent(provCovered / refused.rejected)} of the rejected ballots, from counties whose reasons add up.` +
      (refused.leftOut.length > 0 ? ` It leaves out most or all of ${joinWords(refused.leftOut)}.` : '') +
      ' Offices can add reasons of their own, such as registering too late.',
  };
}

async function panelsFor(
  store: CoreStore,
  slug: string,
  t: Totals,
  moneyPromise?: Promise<MoneyTables>,
): Promise<DataPanel[]> {
  const shares = (
    items: Array<{ label: string; of: (c: CountyYearRecord) => number | null }>,
    whole: (c: CountyYearRecord) => number | null,
    eligible: CountyYearRecord[] = t.counties,
  ) =>
    items
      .map((i) => ({ label: i.label, ...sumPairedRatio(eligible, i.of, whole) }))
      .flatMap((r) => (r.rate === null ? [] : [{ label: r.label, value: r.rate, formatted: percent(r.rate) }]))
      .sort((a, b) => b.value - a.value);

  switch (slug) {
    case 'mail-voting': {
      const onTime = [...store.statesByAbbr.values()]
        .filter((s) => !s.isTerritory)
        .flatMap((s) => {
          const own = t.counties.filter((c) => c.stateAbbr === s.abbr);
          const days = computeQuantiles(own.map((c) => c.uspsAvgDays))?.median ?? null;
          return days === null ? [] : [{ ...s, days }];
        })
        .sort((a, b) => b.days - a.days)
        .slice(0, MAX_ROWS);
      const [extraPanels, squeezePanels, deepPanels] = await Promise.all([
        darkGoldMailPanels(store),
        mailSqueezePanel(store),
        mailRejectionsDeepPanels(store),
      ]);
      return [
        {
          id: 'reasons',
          eyebrow: `Federal election survey, ${t.yr}`,
          heading: 'Why were mail ballots rejected?',
          text: `Of the mail ballots rejected, the share turned down for each reason. ${await statesHighByRepeats(store, t.yr)}`.trim(),
          bars: mailReasonShares(t.counties.filter((c) => usableIn(store, c.stateAbbr, t.yr, 'mail_rejection_rate') !== null)).slice(0, MAX_ROWS),
          note: 'Covers counties that broke down their rejections and whose numbers of mail ballots add up, or are off by less than 1%. Offices can add reasons of their own, such as a missing or wrong voter ID number.',
        },
        {
          id: 'mail-speed',
          eyebrow: `Postal Service, matched to ${t.yr}`,
          heading: 'Where did the mail take longest?',
          text: 'Average days to deliver election mail, in the typical county of each state.',
          bars: onTime.map((s) => ({ label: s.name, value: s.days, formatted: `${s.days.toFixed(1)} days`, to: statePath(s.abbr) })),
        },
        ...extraPanels,
        ...squeezePanels,
        ...deepPanels,
      ];
    }

    case 'voter-rolls':
      return [
        {
          id: 'reasons',
          eyebrow: `Federal election survey, ${t.yr}`,
          heading: 'Why were people taken off the list?',
          text: 'Of the people taken off the list, the share removed for each reason.',
          bars: shares(
            [
              { label: 'Did not answer an address check, then did not vote', of: (c) => c.removA12e },
              { label: 'Moved away', of: (c) => c.removMoved },
              { label: 'Died', of: (c) => c.removDeath },
            ],
            (c) => c.removTot,
            t.counties.filter((c) => isEligibleRemovalReasonCounty(c) && usableIn(store, c.stateAbbr, t.yr, 'purge_rate') !== null),
          ),
          note: 'Each share covers only counties that reported that reason. Other reasons, such as asking to be removed, are not shown.',
        },
        ...(await motorVehiclePanels(store)),
        ...(await churnEricPanels(store)),
        ...(await ericRctOutreachPanels(store)),
      ];

    case 'polling-places': {
      const [base, shocks, subcounty] = await Promise.all([
        pollingPlacePanels(store, {
          label: SHOW_LIVE_WAIT_TIMES ? 'How long are the lines right now?' : 'See past Election Day busy hours and county portals',
          to: '/wait-times',
        }),
        pollingShocksPanels(store),
        subcountyAccessPanels(store),
      ]);
      return [...base, ...shocks, ...subcounty];
    }

    case 'votes': {
      const ways = await waysPeopleVoted(store, t.yr);
      const provPanel = provisionalReasonsPanel(store, t.yr);
      return [
        ...newestTurnoutPanels(store),
        {
          id: 'how-people-voted',
          eyebrow: `Federal election survey, ${t.yr}`,
          heading: 'How did people vote?',
          text: 'The share of ballots cast each way.',
          bars: ways.bars,
          note:
            `This covers ${percent(ways.covered)} of ballots, from offices whose numbers add up.` +
            (ways.leftOut.length > 0 ? ` It leaves out ${joinWords(ways.leftOut)}, which did not count every way or counted some ballots twice.` : '') +
            ' Mail includes places that send every voter a ballot.' +
            (ways.noEarly.length > 0
              ? ` ${joinWords(ways.noEarly)} reported no votes cast in person before Election Day. If voters there filled in a ballot at an election office, it is in another bar, such as mail.`
              : ''),
        },
        ...(provPanel ? [provPanel] : []),
      ];
    }

    case 'money': {
      const [{ payments, grants }, budgetPanels, outlierPanels, grantReceiptsPanels] = await Promise.all([
        moneyPromise ?? loadMoney(),
        darkGoldMoneyPanel(store),
        moneyOutliersPanels(store),
        buildGrantReceiptsPanels(store),
      ]);
      const payers = groupSum(payments, (r) => `${str(r.jurisdiction_name)}, ${str(r.State_Abbr)}`, (r) => cleanNumeric(r.award_or_paid_usd)).slice(0, MAX_ROWS);
      const years = groupSum(grants, (r) => str(r.tax_year), (r) => cleanNumeric(r.total_grant_usd)).sort((a, b) => a.key.localeCompare(b.key));
      return [
        {
          id: 'state-spending',
          eyebrow: `State-published county budgets, four years to ${t.yr}`,
          heading: 'How much do counties spend on elections?',
          text: 'Yearly spending for each active registered voter, in the typical county of each state.',
          bars: spendingByState(t.counties).map((s) => ({
            label: `${nameOf(store, s.abbr)} (${countOf(s.count, 'county', 'counties')})`,
            value: s.median,
            formatted: formatMeasureValue(s.median, 'dollars'),
            to: statePath(s.abbr),
          })),
          note: 'Each state counts different costs, so compare counties within one state.',
        },
        {
          id: 'vendors',
          eyebrow: 'Public checkbooks',
          heading: 'Who gets paid?',
          text: 'What offices with a public checkbook paid to election equipment and service companies. These are the largest totals.',
          table: {
            columns: ['Office', 'Budget years', 'Total paid', 'Paid the most to'],
            rows: payers.map((p) => [
              { text: p.key, to: officePath(store, str(p.rows[0]!.jurisdiction_name), str(p.rows[0]!.State_Abbr)) },
              { text: yearSpan(p.rows.map((r) => Number(r.Year))) },
              { text: usd(p.sum), sort: p.sum },
              { text: groupSum(p.rows, (r) => str(r.vendor_parent_lineage), (r) => cleanNumeric(r.award_or_paid_usd))[0]?.key ?? 'Not recorded' },
            ]),
          },
          note: 'We have the checkbooks of only these offices, and each covers different years. Do not add these up or rank companies by them.',
        },
        {
          id: 'grants',
          eyebrow: 'Tax filings of the groups that gave grants',
          heading: 'How much came from private grants?',
          text: 'Grants from private groups to public offices for running elections, by the year of the tax filing.',
          table: {
            columns: ['Year', 'Offices that got one', 'Total', 'Groups that gave'],
            rows: years.map((y) => [
              { text: y.key },
              { text: n(officesGranted(y.rows)), sort: officesGranted(y.rows) },
              { text: usd(y.sum), sort: y.sum },
              { text: joinWords([...new Set(y.rows.map((r) => str(r.funder_name)))].sort()) },
            ]),
          },
          note: 'Many states have since banned or limited private grants for elections.',
        },
        ...budgetPanels,
        ...outlierPanels,
        ...grantReceiptsPanels,
      ];
    }

    case 'machines': {
      const [officePanels, auditPanels, residualPanels] = await Promise.all([
        darkGoldDreOfficePanel(store),
        auditabilityPanels(store),
        residualCvrScannersPanels(store),
      ]);
      return [...votingMethodsPanels(store), ...officePanels, ...auditPanels, ...residualPanels];
    }

    case 'records': {
      const [equipmentPanels, recPanels] = await Promise.all([
        equipmentGapPanels(store),
        reconciliationPanels(store),
      ]);
      return [
        ...missingForStatesPanels(store),
        ...reportingTrendPanels(store),
        ...equipmentPanels,
        ...recPanels,
      ];
    }

    case 'equal-access':
      return [
        ...equalAccessPanels(store, t.yr, t.counties),
        ...(await buildAccessGapsPanels(store, t.yr, t.counties)),
      ];

    case 'laws': {
      const rules = stateRules(store);
      const [urgentRows, lawsPanels, purcellCitationsPanel, shiftsPanel] = await Promise.all([
        loadSupremeCourt(),
        darkGoldLawsPanels(store),
        buildPurcellCitationsPanel(store),
        buildLawsCourtsPanel(store),
      ]);
      const changes = changedSinceLastElection(store, rules.year);
      const urgent = urgentRequests(urgentRows).slice(0, MAX_ROWS);
      return [
        {
          id: 'in-force',
          eyebrow: `State voting rules on Election Day ${rules.year}`,
          heading: 'How many states had each rule?',
          text: 'Counting the 50 states and D.C.',
          bars: [
            { label: 'Must let voters fix a mail ballot problem', value: rules.fix },
            { label: 'Let people register and vote on Election Day', value: rules.sameDay },
            { label: 'Must check results with an audit', value: rules.audit },
          ].map((r) => ({ label: r.label, value: r.value.length, formatted: countStates(r.value) })).sort((a, b) => b.value - a.value),
          note:
            [
              rules.sameDayEarlyOnly.length
                ? `We don't count ${joinWords(rules.sameDayEarlyOnly.map((s) => nameOf(store, s)))} for Election Day registration, because people there can register and vote the same day only during early voting.`
                : '',
              rules.noRegistration.length ? `We don't count ${joinWords(rules.noRegistration.map((s) => nameOf(store, s)))} either way, because voters there don't have to register.` : '',
            ]
              .filter(Boolean)
              .join(' ') || undefined,
          link: { label: 'See the rules in your state', to: '/places#states' },
        },
        ruleChangesPanel(changes, rules.year - 2, rules.year, (abbr) => ({ name: nameOf(store, abbr), to: statePath(abbr) })),
        {
          id: 'supreme-court',
          eyebrow: 'Supreme Court orders',
          heading: 'What did the Supreme Court decide in a hurry?',
          text: `The ${urgent.length} most recent urgent requests on our list of election cases. The Court often answers these in a few lines, without a hearing.`,
          table: {
            columns: ['Date', 'State', 'Who asked', 'Against', 'Answer'],
            rows: urgent.map((r) => [
              { text: str(r.date) },
              is50StateOrDc(store, str(r.State_Abbr))
                ? { text: nameOf(store, str(r.State_Abbr)), to: statePath(str(r.State_Abbr)) }
                : { text: 'Not recorded', missing: true as const },
              { text: str(r.petitioner) },
              { text: str(r.respondent) },
              { text: outcome(r) },
            ]),
          },
          note: 'From a research list of Supreme Court orders. A few cases may be missing, mostly recent ones.',
        },
        ...lawsPanels,
        ...(purcellCitationsPanel ? [purcellCitationsPanel] : []),
        ...(shiftsPanel ? [shiftsPanel] : []),
      ];
    }

    default:
      return [];
  }
}

export function visibleTopicPanels(panels: DataPanel[], hasVendorLedger: boolean): DataPanel[] {
  return panels.filter((p) =>
    !(hasVendorLedger && p.id === 'vendors') && (Boolean(p.trend) || (p.bars?.length ?? 0) > 0 || (p.table?.rows.length ?? 0) > 0),
  );
}

export async function buildTopicDetail(
  store: CoreStore,
  slug: string,
  getStateUnusual?: (measureKey: string, year: number) => Promise<ReadonlySet<string>>,
): Promise<TopicDetailResponse | null> {
  const meta = TOPIC_BY_SLUG[slug];
  if (!meta) return null;
  const totals = nationalTotals(store);
  const lead = meta.leadQuestion ? questionPageSpec(store, meta.leadQuestion) : null;
  const moneyPromise = slug === 'money' ? loadMoney() : undefined;
  const [spec, panels, mailEssay, voterRollEssay, moneyData] = await Promise.all([
    lead
      ? { ...lead, title: meta.title, topic: meta.name, findings: store.findings.filter((f) => f.topicSlug === slug) }
      : newTopicSpec(store, slug, totals, moneyPromise),
    panelsFor(store, slug, totals, moneyPromise),
    slug === 'mail-voting' ? buildTopicMailEssayInput(store) : Promise.resolve(null),
    slug === 'voter-rolls' ? buildTopicVoterRollEssayInput(store) : Promise.resolve(null),
    moneyPromise ?? Promise.resolve(null),
  ]);
  const vendorLedger =
    slug === 'money' && moneyData ? buildTopicVendorLedgerPayload(store, moneyData) : null;
  const unusualStates =
    spec.config.tileMeasure && getStateUnusual
      ? await getStateUnusual(spec.config.tileMeasure, store.latestYear)
      : undefined;
  const page = buildPage(store, spec, unusualStates);
  return {
    ...page,
    slug,
    name: meta.name,
    sources: meta.sources,
    // The laws page has no rate of its own, so its years come from the rules themselves.
    yearSpan: page.measures.length > 0 ? page.yearSpan : yearSpan(ruleChanges(store).years),
    panels: visibleTopicPanels(panels, !!vendorLedger),
    ...(mailEssay ? { mailEssay } : {}),
    ...(voterRollEssay ? { voterRollEssay } : {}),
    ...(vendorLedger ? { vendorLedger } : {}),
    narrower: buildQuestionOverviews(store).filter((q) => meta.narrower.includes(q.slug)),
    tables: tablesForTopic(store.catalog, slug),
    companionTables: companionTablesFor(store.catalog, TOPIC_COMPANION_TABLES[slug] ?? []),
    reportingBars: slug === 'records' ? reportingBars(store) : [],
    showElectionResults: SHOW_ELECTION_RESULTS && slug === ELECTION_RESULTS_TOPIC,
    notListed: [...store.findingsById.values()].filter((f) => f.topicSlug === slug && !store.findings.includes(f)).map(toCardSummary),
  };
}
