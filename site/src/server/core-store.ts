import {
  computePeerBucket,
  cleanNumeric,
  computeQuantiles,
  COUNTY_AND_BOARD_EAVS_STATES,
  KNOWN_PARTIAL_COUNTY_REGISTRY_FEEDS,
  MUNICIPALITY_AND_COUNTY_ADMIN_STATES,
  MUNICIPALITY_EAVS_STATES,
  MIN_WAIT_ANSWERS,
  STATEWIDE_EAVS_STATES,
  type SurveyWait,
} from './analytics.js';
import type { DdkCatalogState } from './catalog.js';
import { heldBackForState, unexplainedInState, wrongCounts, type HeldBack, type HeldCount } from './held-back.js';
import type { MailReason } from './mail-reasons.js';
import { addUp, filedCounts, isChecked, isRateKey, kindOf, mainReason, MIN_COVERAGE, noMetric, RATES, surveyNumber, whyUnusable, type Metric, type Missing, type Office, type OfficeCounts, type RateKey } from './offices.js';
import { HIGH_REPORTING_THRESHOLD, LOW_REPORTING_THRESHOLD, SURVEY_ITEM_YEAR } from './thresholds.js';
import type { FindingDetail, MeasureOption, MeasureUnit, VcuJurisdictionRow } from './types.js';

export { HIGH_REPORTING_THRESHOLD, LOW_REPORTING_THRESHOLD, SURVEY_ITEM_YEAR };
/** Fewest survey answers a county needs before we show its own wait-time average. */

export interface MeasureSpec {
  key: string;
  label: string;
  shortLabel: string;
  unit: MeasureUnit;
  topicSlug: string;
  description: string;
  formula: string;
  eavsItems: string;
  source: string;
  nounPlural: string;
  /** For a share: what happened to them, after nounPlural. */
  said?: string;
  levelSupport: 'both' | 'state';
  /** For a count per something, what it is counted per, e.g. "poll worker". */
  per?: string;
}

export const MEASURE_SPECS: Record<string, MeasureSpec> = {
  mail_rejection_rate: {
    key: 'mail_rejection_rate',
    label: 'Mail ballots rejected',
    shortLabel: 'Mail rejection',
    unit: 'percent',
    topicSlug: 'mail-voting',
    description: 'Of the mail ballots sent back, the share not counted.',
    formula: 'Rejected mail ballots ÷ Returned mail ballots (C9a ÷ C1b)',
    eavsItems: 'C1b, C9a, C9b–C9t',
    source: 'Federal election survey (EAVS)',
    nounPlural: 'returned mail ballots',
    said: 'were rejected',
    levelSupport: 'both',
  },
  mail_return_rate: {
    key: 'mail_return_rate',
    label: 'Mail ballots returned',
    shortLabel: 'Mail return',
    unit: 'percent',
    topicSlug: 'mail-voting',
    description: 'Of the mail ballots sent to voters, the share that came back.',
    formula: 'Returned mail ballots ÷ Transmitted mail ballots (C1b ÷ C1a)',
    eavsItems: 'C1a, C1b',
    source: 'Federal election survey (EAVS)',
    nounPlural: 'sent mail ballots',
    said: 'came back',
    levelSupport: 'both',
  },
  purge_rate: {
    key: 'purge_rate',
    label: 'Taken off the voter list',
    shortLabel: 'Taken off the list',
    unit: 'percent',
    topicSlug: 'voter-rolls',
    description: 'Of the people on the voter list, the share taken off in the two years before the election.',
    formula: 'Total removals ÷ Total registered voters (A12a ÷ A1a)',
    eavsItems: 'A1a, A12a–A12k',
    source: 'Federal election survey (EAVS)',
    nounPlural: 'registered voters',
    said: 'were taken off the list',
    levelSupport: 'both',
  },
  nonvoting_removal_rate: {
    key: 'nonvoting_removal_rate',
    label: 'Removed after no reply and no vote',
    shortLabel: 'Removed after no reply and no vote',
    unit: 'percent',
    topicSlug: 'voter-rolls',
    description: 'Of the people on the voter list, the share taken off after not answering a mailed address check and not voting in two federal general elections.',
    formula: 'Failure-to-respond removals ÷ Total registered voters (A12e ÷ A1a)',
    eavsItems: 'A1a, A12e, A10a',
    source: 'Federal election survey (EAVS)',
    nounPlural: 'registered voters',
    said: 'were taken off after not answering an address check and not voting',
    levelSupport: 'both',
  },
  provisional_rejection_per_1k: {
    key: 'provisional_rejection_per_1k',
    label: 'Provisional ballots rejected per 1,000 votes',
    shortLabel: 'Provisional ballots rejected',
    unit: 'per1k',
    topicSlug: 'votes',
    description: 'Provisional ballots not counted, for every 1,000 votes cast.',
    formula: '(Rejected provisional ballots ÷ Total turnout) × 1,000 (E1d ÷ F1a)',
    eavsItems: 'E1a, E1d, F1a',
    source: 'Federal election survey (EAVS)',
    nounPlural: 'votes cast',
    levelSupport: 'both',
  },
  uocava_rejection_rate: {
    key: 'uocava_rejection_rate',
    label: 'Military and overseas ballots rejected',
    shortLabel: 'Military and overseas',
    unit: 'percent',
    topicSlug: 'votes',
    description: 'Of the ballots sent back by military and overseas voters, the share not counted. Shown for states only.',
    formula: 'Rejected UOCAVA ballots ÷ Returned UOCAVA ballots (B24a ÷ B11a)',
    eavsItems: 'B5a, B11a, B24a',
    source: 'Federal election survey (EAVS)',
    nounPlural: 'returned overseas and military ballots',
    said: 'were rejected',
    levelSupport: 'state',
  },
  wait_minutes: {
    key: 'wait_minutes',
    label: 'Average wait at the polls',
    shortLabel: 'Wait at the polls',
    unit: 'minutes',
    topicSlug: 'polling-places',
    description: `Direct weighted average wait to vote in person from a national survey of about 200 voters per state (not a modeled estimate). Where fewer than ${MIN_WAIT_ANSWERS} people in a county answered, we show the average for the whole state.`,
    formula: `Direct weighted SPAE mean for the county (n ≥ ${MIN_WAIT_ANSWERS}), else for the state (no MRP model)`,
    eavsItems: 'SPAE question 12',
    source: 'Survey of the Performance of American Elections (MIT)',
    nounPlural: 'in-person voters',
    levelSupport: 'both',
  },
  voters_per_pollworker: {
    key: 'voters_per_pollworker',
    label: 'Voters per poll worker',
    shortLabel: 'Voters / poll worker',
    unit: 'ratio',
    topicSlug: 'machines',
    description: 'People who voted in person, on Election Day or early, for each poll worker. For a state, this is its middle county (or middle city or town in states where towns run elections).',
    formula: 'In-person voters, Election Day and early ÷ Total poll workers ((F1b + F1f) ÷ D7a)',
    eavsItems: 'D7a, F1b, F1f',
    source: 'Federal election survey (EAVS)',
    nounPlural: 'voters',
    per: 'poll worker',
    levelSupport: 'both',
  },
  reporting_score: {
    key: 'reporting_score',
    label: 'Reporting score',
    shortLabel: 'Reporting score',
    unit: 'score',
    topicSlug: 'records',
    description: 'Of the federal survey questions that apply to an office, the share it answered with a number.',
    formula: 'Reported applicable items ÷ Total applicable items',
    eavsItems: 'All applicable EAVS sections A–F',
    source: 'Our reporting scorecard, from EAVS',
    nounPlural: 'survey questions',
    levelSupport: 'both',
  },
  turnout_rate: {
    key: 'turnout_rate',
    label: 'Voter turnout',
    shortLabel: 'Turnout',
    unit: 'percent',
    topicSlug: 'votes',
    description: 'Of the people eligible to vote, the share who cast a ballot. Shown for states only.',
    formula: 'Total ballots counted ÷ Voting-eligible population (UF VEP / CVAP)',
    eavsItems: 'F1a + UF VEP',
    source: 'EAVS and the UF Election Lab',
    nounPlural: 'eligible voters',
    said: 'cast a ballot',
    levelSupport: 'state',
  },
  voters_per_polling_place: {
    key: 'voters_per_polling_place',
    label: 'Voters per polling place',
    shortLabel: 'Voters / polling place',
    unit: 'ratio',
    topicSlug: 'polling-places',
    description: 'People who voted in person on Election Day, for each polling place open that day.',
    formula: 'Election Day in-person voters ÷ Election Day polling places (F1b ÷ D3a)',
    eavsItems: 'F1b, D3a',
    source: 'Federal election survey (EAVS)',
    nounPlural: 'voters',
    per: 'polling place',
    levelSupport: 'both',
  },
  dropboxes_per_100k: {
    key: 'dropboxes_per_100k',
    label: 'Drop boxes per 100,000 voters',
    shortLabel: 'Drop boxes',
    unit: 'per100k',
    topicSlug: 'polling-places',
    description: 'Ballot drop boxes for every 100,000 active registered voters. Some states do not allow them.',
    formula: '(Drop boxes ÷ Active registered voters) × 100,000 (C3a ÷ A1b)',
    eavsItems: 'C3a, A1b',
    source: 'Federal election survey (EAVS)',
    nounPlural: 'registered voters',
    levelSupport: 'both',
  },
  spending_per_voter: {
    key: 'spending_per_voter',
    label: 'Election spending per voter, per year',
    shortLabel: 'Spending per voter',
    unit: 'dollars',
    topicSlug: 'money',
    description:
      'What local offices spent on elections in a year, for each active registered voter. It is averaged over four years, because buying machines makes one year look high. For a state, this is its middle county.',
    formula: '(Four years of election spending ÷ 4) ÷ Active registered voters',
    eavsItems: 'State and county budgets, A1b',
    source: 'State-published county budgets',
    nounPlural: 'active registered voters',
    levelSupport: 'both',
  },
  disability_turnout_gap: {
    key: 'disability_turnout_gap',
    label: 'Turnout gap for voters with disabilities',
    shortLabel: 'Disability turnout gap',
    unit: 'points',
    topicSlug: 'equal-access',
    description:
      'Turnout of people without a disability, minus turnout of people with one. Estimated from a Census survey and shown for states only.',
    formula: 'Turnout without a disability − Turnout with a disability (CPS, adjusted to official turnout)',
    eavsItems: 'Census CPS Voting Supplement',
    source: 'Census voting survey, adjusted to official turnout',
    nounPlural: 'eligible voters',
    levelSupport: 'state',
  },
  no_president_vote_rate: {
    key: 'no_president_vote_rate',
    label: 'Ballots with no countable vote for president',
    shortLabel: 'No countable vote',
    unit: 'percent',
    topicSlug: 'votes',
    description:
      'Of all ballots, the share with no vote for president that could be counted. The voter skipped it, or marked too many choices. Few states publish this.',
    formula: 'Ballots with no countable vote for president ÷ All ballots in the presidential returns',
    eavsItems: 'MIT Election Data and Science Lab returns',
    source: 'Certified results, from MIT Election Lab',
    nounPlural: 'ballots',
    said: 'had no countable vote for president',
    levelSupport: 'state',
  },
};

export interface CountyYearRecord {
  year: number;
  stateAbbr: string;
  fips: string;
  countyName: string;
  isPartial: boolean;
  droppedMuniVoterShare: number | null;
  countyRollupCompletenessTier: string | null;
  eavsJurisdictionCount: number | null;
  geoReportingGrain: string | null;
  isStatisticalCountyRollup: boolean;
  excludedErrataVoterShare: number | null;
  pworkerStatutoryFloorFlag: boolean;
  registryIsPartialCountyFeed: boolean;
  registryCoveredJurisdictionName: string | null;
  /** Set when the federal file's numbers for this county-year conflict with other records. */
  heldBack: HeldBack | null;
  /**
   * Voters used to pick similar counties: registered voters, or ballots cast where the county gave no such count.
   * The nearest election's count when this year's is missing. Null when there is no count to go by.
   */
  groupVoters: number | null;
  /** The county's survey rates, added up from its offices. */
  rates: Partial<Record<RateKey, Metric>>;
  /** Set when a town was moved between this county and another. */
  townsMovedNote: string | null;
  alfinHasCountyGov: boolean | null;
  alfinUnitScope: string | null;
  // Mart 2
  mailTrans: number | null;
  mailRet: number | null;
  mailRej: number | null;
  mailRejLate: number | null;
  mailRejNoSig: number | null;
  mailRejMismatch: number | null;
  /** Every reason the county gave, largest first. Read for the newest election only. */
  mailRejReasons: MailReason[] | null;
  mailCureTot: number | null;
  mailCureCount: number | null;
  mailCureSuccess: number | null;
  /** Rejection rate in the state's own mail ballot file, where one is published. */
  stateAdminMailRejRate: number | null;
  uspsOnTimePct: number | null;
  uspsAvgDays: number | null;
  lifMailCure: boolean | null;
  lifAllMail: boolean | null;
  // Mart 3
  registTot: number | null;
  registActv: number | null;
  removTot: number | null;
  removMoved: number | null;
  removDeath: number | null;
  removA12e: number | null;
  confNotcTot: number | null;
  ericMember: boolean | null;
  expectedChurnRate: number | null;
  purgeChurnRatio: number | null;
  excessPurgeFlag: boolean;
  // Mart 4
  turnoutTot: number | null;
  votersPerPollworker: number | null;
  /** Why there is no number of voters for each poll worker, when the county did report its poll workers. */
  pollWorkersMissing: Missing | null;
  dropboxShare: number | null;
  siteLoadSpikePct: number | null;
  waitMinutes: number | null;
  // Mart 7
  provRej: number | null;
  ruralPct: number | null;
  sviThemes: number | null;
  disabilityRate: number | null;
  vraCaseCount: number | null;
  // Scorecard
  reportingPct: number | null;
  reportingTier: string | null;
  // Polling places, money and local context
  electionDayVoters: number | null;
  earlyVoters: number | null;
  /** True where any voter in the county can use any polling place. */
  voteCenters: boolean | null;
  pollingPlaces: number | null;
  dropboxes: number | null;
  /** Only where the budget covers elections alone and can be compared with other counties. */
  spendingPerVoter: number | null;
  limitedEnglishRate: number | null;
  noInternetRate: number | null;
  hasTribalLand: boolean | null;
  /** Major disasters declared before the election that year. */
  disasterCount: number | null;
}

/** Starting values for the fields that not every county-year has a row for. */
export const NO_LOCAL_DETAIL = {
  electionDayVoters: null,
  earlyVoters: null,
  voteCenters: null,
  pollingPlaces: null,
  dropboxes: null,
  spendingPerVoter: null,
  limitedEnglishRate: null,
  noInternetRate: null,
  hasTribalLand: null,
  disasterCount: null,
} satisfies Partial<CountyYearRecord>;

export interface StateMeta {
  abbr: string;
  name: string;
  fips: string;
  isTerritory: boolean;
  eavsReportingGrain: string;
  adminAuthorityGrain: string;
  hasCountyElectionAdmin: boolean;
}

export interface CountyMeta {
  fips: string;
  stateAbbr: string;
  name: string;
  eavsReportingGrain?: string | null;
  isStatisticalCountyRollup?: boolean | null;
}

export interface CoreStore {
  loadedAt: number;
  catalog: DdkCatalogState;
  statesByAbbr: Map<string, StateMeta>;
  countiesByFips: Map<string, CountyMeta>;
  countyYearMap: Map<string, CountyYearRecord>; // key = `${year}:${fips}`
  countiesByYear: Map<number, CountyYearRecord[]>;
  countyHistoryByFips: Map<string, CountyYearRecord[]>;
  vcuRows: VcuJurisdictionRow[];
  vcuByStateYear: Map<string, VcuJurisdictionRow[]>;
  vcuByCountyYear: Map<string, VcuJurisdictionRow[]>;
  /** Every survey row, by year and state. State and national rates add these up. */
  officesByStateYear: Map<string, Office[]>;
  /** The survey's own row for each city or town. */
  officeOfTown: Map<VcuJurisdictionRow, Office>;
  mart1ByStateYear: Map<string, Record<string, any>>;
  mart5ByStateYear: Map<string, Record<string, any>>;
  scoreStateByStateYear: Map<string, Record<string, any>>;
  /** Turnout with and without a disability, and the gap between them, by state and year. */
  disabilityByStateYear: Map<string, { withDisability: number; without: number; gap: number }>;
  /** Places that must offer voting help in a language, from the Census. */
  languageHelp: Array<Record<string, any>>;
  lawPanelByStateYear: Map<string, Record<string, any>>;
  lawEvents: Array<Record<string, any>>;
  /** When and how each rule stopped, by event id. Rules still in force have no entry. */
  endedRules: Map<string, string>;
  purcellCases: Array<Record<string, any>>;
  vvInventory: Array<Record<string, any>>;
  vvDreAudit: Array<Record<string, any>>;
  /** Every county, with its own wait or its state's, or null where too few voters answered in both. */
  waitsByFips: Map<string, SurveyWait | null>;
  waitsByState: Map<string, SurveyWait>;
  /** Election year the wait-time table covers, read from its Year column. */
  waitYear: number;
  /** Year of the newest Verified Voting inventory in the catalog. */
  equipmentYear: number;
  /** Years with at least one reported value, per measure. Filled on first use. */
  measureYears: Map<string, number[]>;
  errataRows: Array<Record<string, string>>;
  errataByState: Map<string, Array<Record<string, string>>>;
  ericTimeline: Array<Record<string, string>>;
  /** The findings that are listed: most of their checks agree. */
  findings: FindingDetail[];
  /** Also holds those whose checks disagree. They have a page but are never listed. */
  findingsById: Map<string, FindingDetail>;
  latestYear: number;
  availableYears: number[];
}

export function str(v: unknown): string {
  return v === null || v === undefined ? '' : String(v).trim();
}

export function boolVal(v: unknown): boolean | null {
  if (typeof v === 'boolean') return v;
  if (v === 'true' || v === 'True' || v === 1) return true;
  if (v === 'false' || v === 'False' || v === 0) return false;
  return null;
}

export function normalizeFips(raw: unknown): string {
  const s = str(raw).replace(/\.0$/, '');
  if (!s) return '';
  return s.padStart(5, '0');
}

export function inferStateGrain(abbr: string): {
  eavsReportingGrain: string;
  adminAuthorityGrain: string;
  hasCountyElectionAdmin: boolean;
} {
  if (STATEWIDE_EAVS_STATES.has(abbr)) {
    return {
      eavsReportingGrain: 'statewide',
      adminAuthorityGrain: 'statewide',
      hasCountyElectionAdmin: false,
    };
  }
  if (MUNICIPALITY_EAVS_STATES.has(abbr)) {
    return {
      eavsReportingGrain: 'municipality',
      adminAuthorityGrain: 'municipality',
      hasCountyElectionAdmin: false,
    };
  }
  if (MUNICIPALITY_AND_COUNTY_ADMIN_STATES.has(abbr)) {
    return {
      eavsReportingGrain: 'county',
      adminAuthorityGrain: 'municipality_and_county',
      hasCountyElectionAdmin: true,
    };
  }
  if (COUNTY_AND_BOARD_EAVS_STATES.has(abbr)) {
    return {
      eavsReportingGrain: 'county_and_board',
      adminAuthorityGrain: 'mixed',
      hasCountyElectionAdmin: true,
    };
  }
  return {
    eavsReportingGrain: 'county',
    adminAuthorityGrain: 'county',
    hasCountyElectionAdmin: true,
  };
}

export function inferStatisticalCountyRollup(stateAbbr: string, year: number): boolean {
  if (!MUNICIPALITY_EAVS_STATES.has(stateAbbr)) return false;
  if (year === 2006) return false;
  if (stateAbbr === 'WI' && (year === 2008 || year === 2010)) return false;
  return true;
}

export function buildStateGovernanceBanner(st: StateMeta): string | null {
  if (MUNICIPALITY_EAVS_STATES.has(st.abbr)) {
    if (st.abbr === 'MA') {
      return 'Cities and towns run elections in Massachusetts and file separate federal reports. County areas below group town totals for comparison; 9 of 14 counties have no county government.';
    }
    if (st.abbr === 'CT') {
      return "Cities and towns run elections in Connecticut and file separate federal reports. The 9 areas below group town totals using Connecticut's 2022 planning regions.";
    }
    if (st.abbr === 'WI') {
      return 'Cities, villages, and towns run elections in Wisconsin and file separate federal reports. County areas below group municipal totals for comparison.';
    }
    return `Cities and towns run elections in ${st.name} and file separate federal reports. County areas below group town totals for comparison.`;
  }
  if (MUNICIPALITY_AND_COUNTY_ADMIN_STATES.has(st.abbr)) {
    return 'Cities and townships run elections in Michigan, while the state rolls up federal EAVS reports to 83 counties. County figures below combine local clerk offices.';
  }
  if (COUNTY_AND_BOARD_EAVS_STATES.has(st.abbr)) {
    return `Elections in ${st.name} are run by county offices plus separate city election boards. County areas below combine county and municipal board reports.`;
  }
  if (STATEWIDE_EAVS_STATES.has(st.abbr)) {
    return 'Alaska runs elections statewide and files federal EAVS counts for the whole state rather than by borough. Survey answers about waits in 2024 appear by borough below.';
  }
  return null;
}

const one = (value: number | null, missing: Missing = 'not_reported'): Metric =>
  value === null ? noMetric(missing) : { value, numerator: null, denominator: null, coverage: 1, missing: null };

/** A town's rate needs at least this many ballots or voters behind it. */
export const MIN_TOWN_BASE = 30;

/** Where a town's row keeps each rate that town pages show. */
export const TOWN_RATES = {
  mail_rejection_rate: 'mailRejectionRate',
  mail_return_rate: 'mailReturnRate',
  purge_rate: 'purgeRate',
  nonvoting_removal_rate: 'nonvotingRemovalRate',
  provisional_rejection_per_1k: 'provRejPer1k',
} as const satisfies Partial<Record<RateKey, keyof VcuJurisdictionRow>>;

export const townCounts = (v: VcuJurisdictionRow): OfficeCounts => ({
  registered: v.registeredVoters,
  removed: v.removTot,
  removedNotVoting: v.removA12e,
  ballots: v.turnoutTotal,
  mailSent: v.mailTrans,
  mailReturned: v.mailRet,
  mailRejected: v.mailRej,
  provisionalRejected: v.provRej,
});

export function getMetricFromVcu(v: VcuJurisdictionRow, key: string): Metric {
  if (key === 'reporting_score') return one(v.reportingPct ?? null);
  if (key in TOWN_RATES) {
    const [rate, counts] = [key as keyof typeof TOWN_RATES, townCounts(v)];
    const [value, numerator, denominator] = [v[TOWN_RATES[rate]], counts[RATES[rate].part], counts[RATES[rate].whole]];
    if (value !== null) return { value, numerator: numerator!, denominator: denominator!, coverage: 1, missing: null };
    const held = wrongCounts(v.heldBack);
    const missing = whyUnusable(counts, rate, held) ?? (denominator! < MIN_TOWN_BASE ? 'too_small' : 'mismatch');
    return { ...noMetric(missing), ...(missing === 'incomplete' && !held.has(kindOf(RATES[rate].part)) && { filed: numerator! }) };
  }
  if (key === 'voters_per_pollworker') {
    return one(v.votersPerPollworker, whyNoWorkerRate(v));
  }
  return noMetric('not_reported');
}

export function is50StateOrDc(store: CoreStore, stateAbbr: string): boolean {
  const st = store.statesByAbbr.get(stateAbbr.trim().toUpperCase());
  return Boolean(st && !st.isTerritory);
}

/**
 * Canonical 50-state + D.C. county/borough count (excludes 91 U.S. territory subdivisions).
 */
export function getNonTerritoryCountyCount(store: CoreStore): number {
  let count = 0;
  for (const c of store.countiesByFips.values()) {
    if (is50StateOrDc(store, c.stateAbbr)) count += 1;
  }
  return count;
}

/**
 * Canonical county universe for a given year & measure across 50 states + D.C.
 * For county datasets outside the survey like wait_minutes (polling-wait-times-mrp-county),
 * unions in Alaska's 30 boroughs so Explore, StatePage, Places, and WaitTimes share
 * the exact same 3,144-county universe.
 */
export function getCountyUniverseForMeasure(
  store: CoreStore,
  year: number,
  measureKey: string,
): CountyYearRecord[] {
  const base = (store.countiesByYear.get(year) ?? []).filter((c) => is50StateOrDc(store, c.stateAbbr));
  if (year === store.waitYear && measureKey === 'wait_minutes') {
    const present = new Set(base.map((c) => c.fips));
    const extras: CountyYearRecord[] = [];
    for (const fips of store.waitsByFips.keys()) {
      if (present.has(fips)) continue;
      const meta = store.countiesByFips.get(fips);
      if (!meta || !is50StateOrDc(store, meta.stateAbbr)) continue;
      extras.push(buildSyntheticCountyRecord(store, meta, year));
    }
    return [...base, ...extras];
  }
  return base;
}

export interface DreAuditRow {
  stateAbbr: string;
  stateName: string;
  eavsPaperless: number | null;
  verifiedStandalone: number;
  verifiedHybrid: number;
  agreePaperless: number;
  eavsOnly: number;
  verifierOnly: number;
  eavsMissing: number;
  comparableJurisdictions: number;
  discrepancyCount: number;
  agreementPct: number | null;
}

/**
 * Canonical EAVS vs Verified Voting paperless DRE audit builder (50 states + D.C.).
 * Keeps standalone paperless DREs strictly separated from hybrid optical-scan/assistive DREs
 * (which are NOT counted as discrepancies in the upstream audit) and exposes the two-way
 * EAVS-only vs Verified-Voting-only breakdown plus states with missing EAVS equipment items.
 */
export function buildDreAuditSummary(store: CoreStore) {
  const allRows: DreAuditRow[] = store.vvDreAudit
    .filter((r) => is50StateOrDc(store, str(r.State_Abbr)))
    .map((r) => {
      const abbr = str(r.State_Abbr).toUpperCase();
      const comparable = cleanNumeric(r.comparable_jurisdictions) ?? 0;
      const rawEavs = cleanNumeric(r.eavs_paperless_dre_count);
      const rawAgree = cleanNumeric(r.overall_agreement_rate, { maxRate: 1 });
      return {
        stateAbbr: abbr,
        stateName: store.statesByAbbr.get(abbr)?.name ?? abbr,
        eavsPaperless: comparable > 0 ? (rawEavs ?? 0) : null,
        verifiedStandalone: cleanNumeric(r.verifier_standalone_paperless_dre_count) ?? 0,
        verifiedHybrid: cleanNumeric(r.verifier_hybrid_paperless_dre_count) ?? 0,
        agreePaperless: cleanNumeric(r.agree_paperless_dre) ?? 0,
        eavsOnly: cleanNumeric(r.eavs_only_paperless_dre) ?? 0,
        verifierOnly: cleanNumeric(r.verifier_only_paperless_dre) ?? 0,
        eavsMissing: cleanNumeric(r.eavs_missing) ?? 0,
        comparableJurisdictions: comparable,
        discrepancyCount: cleanNumeric(r.discrepancy_count) ?? 0,
        agreementPct: comparable > 0 && rawAgree !== null ? Math.round(rawAgree * 1000) / 10 : null,
      };
    });

  const notableRows = allRows
    .filter(
      (r) =>
        r.discrepancyCount > 0 ||
        r.verifiedStandalone > 0 ||
        r.verifiedHybrid > 0 ||
        (r.eavsPaperless ?? 0) > 0 ||
        r.eavsMissing > 0,
    )
    .sort(
      (a, b) =>
        b.discrepancyCount - a.discrepancyCount ||
        b.verifiedStandalone - a.verifiedStandalone ||
        b.verifiedHybrid - a.verifiedHybrid ||
        b.eavsMissing - a.eavsMissing,
    );

  const standaloneTotal = allRows.reduce((s, r) => s + r.verifiedStandalone, 0);
  const standaloneStates = allRows.filter((r) => r.verifiedStandalone > 0);
  const hybridTotal = allRows.reduce((s, r) => s + r.verifiedHybrid, 0);
  const hybridStates = allRows.filter((r) => r.verifiedHybrid > 0);
  const totalDiscrepancies = allRows.reduce((s, r) => s + r.discrepancyCount, 0);
  const discrepancyStates = allRows.filter((r) => r.discrepancyCount > 0);
  const missingEavsStates = allRows.filter((r) => r.eavsMissing > 0);

  return {
    allRows,
    notableRows,
    standaloneTotal,
    standaloneStates,
    hybridTotal,
    hybridStates,
    totalDiscrepancies,
    discrepancyStates,
    missingEavsStates,
  };
}

/**
 * Canonical EAVS reporting completeness summary across 50 states + D.C.
 * Shared across Home, Missing Data question, and Missing Data finding so thresholds
 * (statesBelow80) and medians never diverge.
 */
export function buildStateReportingSummary(store: CoreStore, year: number) {
  const states = Array.from(store.statesByAbbr.values())
    .filter((s) => !s.isTerritory)
    .map((st) => {
      const row = store.scoreStateByStateYear.get(`${year}:${st.abbr}`);
      const rep = cleanNumeric(row?.reported_of_applicable_share, { maxRate: 1 }) ?? 0;
      const na = cleanNumeric(row?.not_available_of_applicable_share, { maxRate: 1 }) ?? 0;
      const blank = cleanNumeric(row?.blank_and_anomaly_of_applicable_share, { maxRate: 1 }) ?? 0;
      const nappl = cleanNumeric(row?.not_applicable_share, { maxRate: 1 }) ?? 0;
      return {
        stateAbbr: st.abbr,
        stateName: st.name,
        reported: rep,
        reportedPct: Math.round(rep * 1000) / 10,
        notAvailablePct: Math.round(na * 1000) / 10,
        blankPct: Math.round(blank * 1000) / 10,
        notApplicablePct: Math.round(nappl * 1000) / 10,
        tier: str(row?.completeness_tier) || 'unscored',
        jurisdictions: cleanNumeric(row?.jurisdictions) ?? 0,
      };
    });
  const q = computeQuantiles(states.map((s) => s.reported));
  const below80 = states.filter((s) => s.reported < LOW_REPORTING_THRESHOLD).sort((a, b) => a.reported - b.reported);
  const above90 = states.filter((s) => s.reported >= HIGH_REPORTING_THRESHOLD);
  const sortedAsc = [...states].sort((a, b) => a.reported - b.reported);
  const sortedDesc = [...states].sort((a, b) => b.reportedPct - a.reportedPct);
  return {
    states: sortedDesc,
    sortedAsc,
    below80,
    above90Count: above90.length,
    below80Count: below80.length,
    median: q?.median ?? null,
    medianPct: Math.round(((q?.median ?? 0) * 1000)) / 10,
    p25: q?.p25 ?? null,
    p75: q?.p75 ?? null,
    lowestState: sortedAsc[0] ?? null,
  };
}

/** The size and rural share that a county is compared within. Null when we don't know its size. */
export const peerGroupOf = (c: CountyYearRecord) =>
  computePeerBucket(c.groupVoters, c.ruralPct, { isStatisticalCountyRollup: c.isStatisticalCountyRollup });

/** A mistake in any of these spoils the voters per poll worker. */
const VOTERS_IN_PERSON: readonly HeldCount[] = ['ballots', 'election_day', 'early_voting'];
function whyNoWorkerRate(r: Pick<CountyYearRecord, 'pworkerStatutoryFloorFlag' | 'heldBack' | 'pollWorkersMissing'>): Missing {
  if (r.pworkerStatutoryFloorFlag) return 'worked_out';
  const held = r.heldBack?.counts ?? [];
  // A mistake in the voters isn't why there is no rate where nobody filed the poll workers.
  const spoiled =
    held.includes('poll_workers') ||
    (r.pollWorkersMissing !== null &&
      r.pollWorkersMissing !== 'not_applicable' &&
      r.pollWorkersMissing !== 'not_available' &&
      VOTERS_IN_PERSON.some((count) => held.includes(count)));
  return spoiled ? 'inconsistent' : (r.pollWorkersMissing ?? 'not_reported');
}

export function getMetricFromCounty(r: CountyYearRecord, key: string): Metric {
  if (isRateKey(key)) return r.rates[key] ?? noMetric('not_reported');
  switch (key) {
    case 'wait_minutes':
      return one(r.waitMinutes, 'few_answers');
    case 'voters_per_pollworker': {
      return one(r.votersPerPollworker, whyNoWorkerRate(r));
    }
    case 'spending_per_voter':
      return one(r.spendingPerVoter);
    case 'reporting_score':
      return one(r.reportingPct);
    default:
      return noMetric('not_reported');
  }
}

/** A rate that comes ready-made for the whole state. Counts that don't give that rate are not shown beside it. */
function published(rate: number | null, numerator: number | null, denominator: number | null): Metric {
  if (rate === null) return noMetric('not_reported');
  if (rate > 1) return noMetric('mismatch');
  const fits = numerator !== null && denominator && Math.abs(numerator / denominator - rate) <= 0.002;
  return { ...one(rate), numerator: fits ? numerator : null, denominator: fits ? denominator : null };
}

/** The middle county or town, when the ones with a number hold enough of the state's voters. */
function middleOf(places: Array<{ metric: Metric; size: number }>): Metric {
  if (places.length === 0) return noMetric('no_counties');
  const known = places.filter((p) => p.metric.value !== null);
  if (known.length === 0) {
    const without = new Map<Missing, number>();
    for (const { metric, size } of places) without.set(metric.missing!, (without.get(metric.missing!) ?? 0) + size);
    return noMetric(mainReason(without));
  }
  const voters = (list: typeof places) => list.reduce((sum, p) => sum + p.size, 0);
  // Places where the item does not apply (-88) or has none to count do not reduce state coverage.
  const applicable = places.filter(
    (p) => p.metric.value !== null || (p.metric.missing !== 'not_applicable' && p.metric.missing !== 'none_to_count'),
  );
  const all = voters(applicable);
  const coverage = all > 0 ? voters(known) / all : 1;
  return coverage < MIN_COVERAGE ? noMetric('few_offices', coverage) : { ...one(computeQuantiles(known.map((p) => p.metric.value))!.median), coverage };
}

const stateMetrics = new WeakMap<CoreStore, Map<string, Metric>>();

/** The middle of the states' average waits. */
export const getTypicalWait = (store: CoreStore): number | null => computeQuantiles([...store.waitsByState.values()].map((w) => w.minutes))?.median ?? null;

/** A state's number for one measure, or the reason there isn't one. */
export function computeStateMetric(store: CoreStore, stateAbbr: string, year: number, key: string): Metric {
  const known = stateMetrics.get(store) ?? new Map<string, Metric>();
  stateMetrics.set(store, known);
  const id = `${year}:${stateAbbr}:${key}`;
  const metric = known.get(id) ?? stateMetric(store, stateAbbr, year, key);
  known.set(id, metric);
  return metric;
}

function stateMetric(store: CoreStore, stateAbbr: string, year: number, key: string): Metric {
  if (isRateKey(key)) {
    if (!isChecked(key, year)) return noMetric('other_years');
    const offices = usableIn(store, stateAbbr, year, key);
    return offices ? addUp(offices, key, 'state') : noMetric('inconsistent');
  }
  const m1 = store.mart1ByStateYear.get(`${year}:${stateAbbr}`);
  if (key === 'turnout_rate') {
    // The outside count of ballots is sometimes the survey's own total, so it can be wrong in the same way.
    // That total comes from the offices, since the answer tables leave a wrong one blank.
    const offices = store.officesByStateYear.get(`${year}:${stateAbbr}`) ?? [];
    const surveyTotal = offices.reduce((sum, o) => sum + (surveyNumber(o, 'ballots') ?? 0), 0);
    const outside = m1?.uf_vep_turnout_rate != null && cleanNumeric(m1.uf_total_ballots_counted) !== surveyTotal;
    const stateHeld = stateHeldBack(store, stateAbbr, year);
    if (!outside && wrongCounts(stateHeld).has('ballots')) return noMetric('inconsistent');
    if (m1?.uf_vep_turnout_rate != null) {
      const eligible = cleanNumeric(m1.uf_vep);
      const officialBallots =
        stateHeld?.official?.ballots ??
        (offices.some((o) => o.official.has('ballots')) ? cleanNumeric(m1.eavs_turnout_tot) : null);
      if (!outside && officialBallots && eligible) return published(officialBallots / eligible, officialBallots, eligible);
      return published(cleanNumeric(m1.uf_vep_turnout_rate), cleanNumeric(m1.uf_total_ballots_counted), eligible);
    }
    return published(
      cleanNumeric(m1?.eavs_turnout_rate_cvap),
      stateHeld?.official?.ballots ?? cleanNumeric(m1?.eavs_turnout_tot),
      cleanNumeric(m1?.eavs_cvap_est),
    );
  }
  if (key === 'no_president_vote_rate') {
    const [blank, votes] = [cleanNumeric(m1?.medsl_pres_residual_votes), cleanNumeric(m1?.medsl_pres_total_votes)];
    return published(cleanNumeric(m1?.medsl_pres_residual_vote_rate), blank, blank === null || votes === null ? null : blank + votes);
  }
  if (key === 'disability_turnout_gap') return one(store.disabilityByStateYear.get(`${year}:${stateAbbr}`)?.gap ?? null);
  if (key === 'reporting_score') {
    const sc = store.scoreStateByStateYear.get(`${year}:${stateAbbr}`);
    return published(cleanNumeric(sc?.reported_of_applicable_share), cleanNumeric(sc?.reported), cleanNumeric(sc?.applicable_cells));
  }
  if (key === 'voters_per_pollworker' && MUNICIPALITY_EAVS_STATES.has(stateAbbr)) {
    const towns = store.vcuByStateYear.get(`${year}:${stateAbbr}`) ?? [];
    if (towns.length) return middleOf(towns.map((v) => ({ metric: getMetricFromVcu(v, key), size: v.turnoutTotal ?? v.registeredVoters ?? 0 })));
  }
  if (key === 'wait_minutes') return one(year === store.waitYear ? (store.waitsByState.get(stateAbbr)?.minutes ?? null) : null, 'few_answers');
  const counties = getCountyUniverseForMeasure(store, year, key).filter((c) => c.stateAbbr === stateAbbr);
  return middleOf(counties.map((c) => ({ metric: getMetricFromCounty(c, key), size: c.turnoutTot ?? c.registTot ?? 0 })));
}

/**
 * Totals that are wrong for the state with nothing to show which offices are to blame. A total that is only short
 * because offices left the question blank is not one of them: the other offices' numbers still hold.
 */
function untraceable(store: CoreStore, stateAbbr: string, year: number): ReadonlySet<HeldCount> {
  const offices = store.officesByStateYear.get(`${year}:${stateAbbr}`) ?? [];
  const answers: Partial<Record<HeldCount, keyof OfficeCounts>> = {
    registered: 'registered', active: 'active', removed: 'removed', removed_not_voting: 'removedNotVoting', ballots: 'ballots', election_day: 'electionDay',
  };
  const leftBlank = (count: HeldCount) => answers[count] !== undefined && offices.some((o) => o.size > 0 && o[answers[count]!] == null);
  return new Set([...unexplainedInState(year, stateAbbr)].filter((count) => !leftBlank(count)));
}

/** The state totals that conflict with other records, and why. */
export function stateHeldBack(store: CoreStore, stateAbbr: string, year: number): HeldBack | null {
  const offices = (store.officesByStateYear.get(`${year}:${stateAbbr}`) ?? []).filter((o) => o.size > 0);
  const [first] = offices;
  const everywhere = new Set([...(first?.heldInState ?? [])].filter((count) => offices.every((o) => o.heldInState.has(count) && !o.official.has(count))));
  return heldBackForState(year, stateAbbr, store.statesByAbbr.get(stateAbbr)?.name ?? stateAbbr, untraceable(store, stateAbbr, year), everywhere, (kinds) =>
    filedCounts(store.officesByStateYear.get(`${year}:${stateAbbr}`) ?? [], kinds),
  );
}

/** A state's offices, or null when its total is wrong and nothing shows which offices are to blame. */
export function usableIn(store: CoreStore, stateAbbr: string, year: number, key: RateKey): Office[] | null {
  const unknown = untraceable(store, stateAbbr, year);
  return RATES[key].uses.some((count) => unknown.has(count)) ? null : (store.officesByStateYear.get(`${year}:${stateAbbr}`) ?? []);
}

/** The country's rate: every office in the 50 states and D.C. that a state's rate would count, and how many counties they are in. */
export function nationalRate(store: CoreStore, year: number, key: RateKey): Metric & { counties: number } {
  const offices = [...store.statesByAbbr.values()].flatMap((st) => (st.isTerritory ? [] : (usableIn(store, st.abbr, year, key) ?? [])));
  const counted = offices.filter((o) => whyUnusable(o, key, o.heldInState, o.rejected) === null);
  return { ...addUp(offices, key, 'state'), counties: new Set(counted.flatMap((o) => o.countyFips ?? [])).size };
}

export function buildSyntheticCountyRecord(
  store: CoreStore,
  meta: { fips: string; name: string; stateAbbr: string },
  year: number,
): CountyYearRecord {
  const stMeta = store.statesByAbbr.get(meta.stateAbbr);
  const defaultRollup = inferStatisticalCountyRollup(meta.stateAbbr, year);
  const knownPartialFeedCity = KNOWN_PARTIAL_COUNTY_REGISTRY_FEEDS[meta.fips] ?? null;
  return {
    year,
    stateAbbr: meta.stateAbbr,
    fips: meta.fips,
    countyName: meta.name,
    isPartial: false,
    droppedMuniVoterShare: null,
    countyRollupCompletenessTier: null,
    eavsJurisdictionCount: null,
    geoReportingGrain: defaultRollup
      ? 'municipality_rollup'
      : (stMeta?.eavsReportingGrain ?? 'county'),
    isStatisticalCountyRollup: defaultRollup,
    excludedErrataVoterShare: null,
    pworkerStatutoryFloorFlag:
      meta.stateAbbr === 'MA' && (year === 2022 || year === 2024),
    registryIsPartialCountyFeed: Boolean(knownPartialFeedCity),
    registryCoveredJurisdictionName: knownPartialFeedCity,
    heldBack: null,
    groupVoters: null,
    rates: {},
    townsMovedNote: null,
    alfinHasCountyGov: null,
    alfinUnitScope: null,
    mailTrans: null,
    mailRet: null,
    mailRej: null,
    mailRejLate: null,
    mailRejNoSig: null,
    mailRejMismatch: null,
    mailRejReasons: null,
    mailCureTot: null,
    mailCureCount: null,
    mailCureSuccess: null,
    stateAdminMailRejRate: null,
    uspsOnTimePct: null,
    uspsAvgDays: null,
    lifMailCure: null,
    lifAllMail: null,
    registTot: null,
    registActv: null,
    removTot: null,
    removMoved: null,
    removDeath: null,
    removA12e: null,
    confNotcTot: null,
    ericMember: null,
    expectedChurnRate: null,
    purgeChurnRatio: null,
    excessPurgeFlag: false,
    turnoutTot: null,
    votersPerPollworker: null,
    pollWorkersMissing: null,
    dropboxShare: null,
    siteLoadSpikePct: null,
    waitMinutes: year === store.waitYear ? (store.waitsByFips.get(meta.fips)?.minutes ?? null) : null,
    provRej: null,
    ruralPct: null,
    sviThemes: null,
    disabilityRate: null,
    vraCaseCount: null,
    reportingPct: null,
    reportingTier: null,
    ...NO_LOCAL_DETAIL,
  };
}


/** Years, newest first, with at least one reported value for the measure in the 50 states and D.C. */
export function getAvailableYearsForMeasure(
  store: CoreStore,
  measureKey: string,
  level?: 'county' | 'state' | 'town',
): number[] {
  if (level === 'town' && store.vcuRows.length > 0) {
    const townYears = Array.from(new Set(store.vcuRows.map((r) => r.year))).sort((a, b) => b - a);
    if (measureKey === 'wait_minutes') return [store.waitYear];
    if (measureKey === 'reporting_score') return townYears.filter((yr) => yr >= 2020);
    return townYears;
  }
  const cached = store.measureYears.get(measureKey);
  if (cached) return cached;
  const states = Array.from(store.statesByAbbr.values()).filter((s) => !s.isTerritory);
  const years =
    measureKey === 'wait_minutes'
      ? [store.waitYear]
      : store.availableYears.filter((yr) => states.some((s) => computeStateMetric(store, s.abbr, yr, measureKey).value !== null));
  store.measureYears.set(measureKey, years);
  return years;
}

/** The measures a page offers, with the years each one covers. */
export function buildMeasureOptions(store: CoreStore, keys: string[] = Object.keys(MEASURE_SPECS)): MeasureOption[] {
  return keys.map((key) => {
    const spec = MEASURE_SPECS[key]!;
    return {
      key,
      label: spec.label,
      description: spec.description,
      unit: spec.unit,
      topicSlug: spec.topicSlug,
      levelSupport: spec.levelSupport,
      years: getAvailableYearsForMeasure(store, key),
    };
  });
}
