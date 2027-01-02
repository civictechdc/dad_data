import type { indexAuditability } from './auditability.js';
import {
  computePeerBucket,
  cleanNumeric,
  computeQuantiles,
  COUNTY_AND_BOARD_EAVS_STATES,
  MUNICIPALITY_AND_COUNTY_ADMIN_STATES,
  MUNICIPALITY_EAVS_STATES,
  STATEWIDE_EAVS_STATES,
  str,
  type SurveyWait,
} from './analytics.js';
import type { DdkCatalogState } from './catalog.js';
import type { CensusShare } from './census-shares.js';
import type { LanguageTowns } from './equal-access-panels.js';
import type { LawsByRule } from './law-in-force.js';
import { heldBackForState, unexplainedInState, wrongCounts, type HeldBack, type HeldCount } from './held-back.js';
import type { MailReason } from './mail-reasons.js';
import { MEASURE_SPECS, type MeasureSpec } from './measure-specs.js';
import type { RejectedFor } from './provisional-reasons.js';
import { isPaperlessForAll } from './paperless.js';
import { addUp, filedCounts, isChecked, isRateKey, kindOf, noMetric, RATES, surveyNumber, whyUnusable, type Metric, type Missing, type Office, type OfficeCounts, type RateKey } from './offices.js';
import { published, ratioOf, weightedRatio, type Place, type Unit } from './state-rate-math.js';
import { extractRegistryMetrics } from './registry-context.js';
import type { TurnoutGap } from './survey-estimates.js';
import type { NewestTurnout } from './newest-turnout.js';
import type { ReportingTrend } from './survey-series.js';
import { HIGH_REPORTING_THRESHOLD, LOW_REPORTING_THRESHOLD, SURVEY_ITEM_YEAR } from './thresholds.js';
import { BASIS_WORDS, commonBasis, turnoutOn, type DenominatorBasis, type TurnoutFacts, type WithBasis } from './turnout.js';
import type { CompanionCoverage } from './topics.js';
import type { FindingDetail, MeasureOption, RegistryMetrics, VcuJurisdictionRow } from './types.js';

export { boolVal, normalizeFips, str } from './analytics.js';
export { HIGH_REPORTING_THRESHOLD, LOW_REPORTING_THRESHOLD, MEASURE_SPECS, SURVEY_ITEM_YEAR, type MeasureSpec };

export interface CountyYearRecord extends RegistryMetrics {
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
  /** Set when the federal file's numbers for this county-year conflict with other records. */
  heldBack: HeldBack | null;
  /**
   * Voters used to pick similar counties: registered voters, or ballots cast where the county gave no such count.
   * The nearest election's count when this year's is missing. Null when there is no count to go by.
   */
  groupVoters: number | null;
  /** The county's survey rates, added up from its offices. */
  rates: Partial<Record<RateKey, Metric>>;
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
  /** Null where too few voters answered, undefined in years that the survey of waits doesn't cover. */
  waitMinutes: number | null | undefined;
  // Mart 7
  provRej: number | null;
  ruralPct: number | null;
  sviThemes: number | null;
  vraCaseCount: number | null;
  // Scorecard
  reportingPct: number | null;
  reportingTier: string | null;
  // Polling places, money and local context
  electionDayVoters: number | null;
  earlyVoters: number | null;
  pollWorkers: number | null;
  /** Those in offices that also gave their voters, which the voters per poll worker divide by. */
  workersWithVoters: number | null;
  /** Whether it had fewer than half as many polling places as precincts. */
  sharedPlaces: boolean | null;
  pollingPlaces: number | null;
  /** Published precinct count from county_polling_shock_features; undefined when the column is absent in an older catalog. */
  pollingPrecincts?: number | null;
  /** Published 2020-to-2024 counting-change flag from county_polling_shock_features, when present. */
  pollingPlaceChangeMayBePrecincts: boolean | null;
  dropboxes: number | null;
  /** Only where the budget covers elections alone and can be compared with other counties. */
  spendingPerVoter: number | null;
  censusShares: CensusShare[];
  /** Cities and towns that must offer voting help in another language. Null before the first list we have. */
  languageTowns: LanguageTowns | null;
  hasTribalLand: boolean | null;
  /** Tribal land as a share of the county's land, from 0 to 1. */
  tribalLandShare: number | null;
  /** Major disasters declared before the election that year. */
  disasterCount: number | null;
}

/** Starting values for the fields that not every county-year has a row for. */
export const NO_LOCAL_DETAIL = {
  electionDayVoters: null,
  earlyVoters: null,
  pollWorkers: null,
  workersWithVoters: null,
  sharedPlaces: null,
  pollingPlaces: null,
  pollingPrecincts: undefined,
  pollingPlaceChangeMayBePrecincts: null,
  dropboxes: null,
  spendingPerVoter: null,
  censusShares: [],
  languageTowns: null,
  hasTribalLand: null,
  tribalLandShare: null,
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
  companionCoverage: CompanionCoverage;
  statesByAbbr: Map<string, StateMeta>;
  countiesByFips: Map<string, CountyMeta>;
  countyYearMap: Map<string, CountyYearRecord>; // key = `${year}:${fips}`
  countiesByYear: Map<number, CountyYearRecord[]>;
  countyHistoryByFips: Map<string, CountyYearRecord[]>;
  vcuRows: VcuJurisdictionRow[];
  vcuByStateYear: Map<string, VcuJurisdictionRow[]>;
  vcuByCountyYear: Map<string, VcuJurisdictionRow[]>;
  /** Why provisional ballots were rejected in the newest year, by county code, or by state where that reports as one office. */
  provisionalReasons: Map<string, RejectedFor>;
  /** Every survey row, by year and state. State and national rates add these up. */
  officesByStateYear: Map<string, Office[]>;
  /** The survey's own row for each city or town. */
  officeOfTown: Map<VcuJurisdictionRow, Office>;
  mart1ByStateYear: Map<string, Record<string, any>>;
  mart5ByStateYear: Map<string, Record<string, any>>;
  scoreStateByStateYear: Map<string, Record<string, any>>;
  /** How fully each state answered, old and new questions apart. Empty until a release has the table. */
  reportingTrend: ReportingTrend;
  /** Turnout in an election that the federal survey hasn't reported on yet. Null until a release has the table. */
  newestTurnout: NewestTurnout | null;
  /** Turnout with and without a disability, and the gap between them, by state and year. */
  disabilityByStateYear: Map<string, TurnoutGap>;
  /** Places that must offer voting help in a language, from the Census. */
  languageHelp: Array<Record<string, any>>;
  lawPanelByStateYear: Map<string, Record<string, any>>;
  /** The laws behind the rules, the ones from before 2016 included. `lawEvents` has only the changes since. */
  lawsByRule: LawsByRule;
  lawEvents: Array<Record<string, any>>;
  endedRules: Map<string, string>;
  purcellCases: Array<Record<string, any>>;
  vvInventory: Array<Record<string, any>>;
  auditability: ReturnType<typeof indexAuditability>;
  vvDreAudit: Array<Record<string, any>>;
  /** Every county, with its own wait or its state's, or null where too few voters answered in both. */
  waitsByFips: Map<string, SurveyWait | null>;
  waitsByState: Map<string, SurveyWait>;
  /** Election year the wait-time table covers, read from its Year column. */
  waitYear: number;
  equipmentYear: number;
  /** Years with at least one reported value, per measure. Filled on first use. */
  measureYears: Map<string, number[]>;
  errataRows: ReadonlyArray<Readonly<Record<string, string>>>;
  errataByState: Map<string, Array<Readonly<Record<string, string>>>>;
  ericTimeline: Array<Record<string, string>>;
  /** By "2024:AZ". See `readLastDaysToFix`. */
  lastDaysToFix: ReadonlyMap<string, string>;
  /** The findings that are listed: most of their checks agree. */
  findings: FindingDetail[];
  /** Also holds those whose checks disagree. They have a page but are never listed. */
  findingsById: Map<string, FindingDetail>;
  latestYear: number;
  availableYears: number[];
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
    return 'Alaska runs elections statewide and files federal EAVS counts for the whole state rather than by borough. Each borough’s page shows its average wait in 2024, or the state’s.';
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
  provisionalCast: v.provTot ?? null,
  provisionalCounted: v.provCounted ?? null,
  provisionalCountedInPart: v.provCountedInPart ?? null,
  provisionalOther: v.provOther ?? null,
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
    return ratioOf(v.votersPerPollworker, v.pollWorkers, whyNoWorkerRate(v));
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
  /** Of those, the offices where everyone who votes in person uses such a machine. In the others, only some voters do. */
  forAllVoters: number;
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
 * (which are NOT counted as discrepancies in the upstream audit), tells offices where all voters use them
 * from those that keep some for voters with a disability, and exposes the two-way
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
      const standalone = cleanNumeric(r.verifier_standalone_paperless_dre_count) ?? 0;
      // Without the list of offices (with valid FIPS and marking method), the count can't be split.
      const listed = store.vvInventory.filter(
        (o) => str(o.State_Abbr).toUpperCase() === abbr && str(o.fips_10_digit) && str(o.verifier_ed_marking_method),
      );
      const forAll = listed.length > 0 ? new Set(listed.filter(isPaperlessForAll).map((o) => str(o.fips_10_digit))).size : standalone;
      return {
        stateAbbr: abbr,
        stateName: store.statesByAbbr.get(abbr)?.name ?? abbr,
        eavsPaperless: comparable > 0 ? (rawEavs ?? 0) : null,
        verifiedStandalone: standalone,
        forAllVoters: Math.min(forAll, standalone),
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
  const forAllTotal = allRows.reduce((s, r) => s + r.forAllVoters, 0);
  const forAllStates = allRows.filter((r) => r.forAllVoters > 0);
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
    forAllTotal,
    forAllStates,
    hybridTotal,
    hybridStates,
    totalDiscrepancies,
    discrepancyStates,
    missingEavsStates,
  };
}

/** The size and rural share that a county is compared within. Null when we don't know its size. */
export const peerGroupOf = (c: CountyYearRecord) =>
  computePeerBucket(c.groupVoters, c.ruralPct, { isStatisticalCountyRollup: c.isStatisticalCountyRollup });

/** A mistake in any of these spoils the voters per poll worker. Voters in person are a part of the ballots cast. */
const VOTERS_IN_PERSON: readonly HeldCount[] = ['ballots', 'election_day', 'early_voting'];
export const BEHIND_WORKER_RATE: readonly HeldCount[] = ['poll_workers', ...VOTERS_IN_PERSON];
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
      return r.waitMinutes === undefined ? noMetric('not_reported') : one(r.waitMinutes, 'few_answers');
    case 'voters_per_pollworker':
      return ratioOf(r.votersPerPollworker, r.workersWithVoters, whyNoWorkerRate(r));
    case 'spending_per_voter':
      return ratioOf(r.spendingPerVoter, r.registActv);
    case 'reporting_score':
      return one(r.reportingPct);
    default:
      return noMetric('not_reported');
  }
}

/** The counties behind a ratio that no survey office gives for a whole state, or the towns where those run elections. */
export function ratioPlaces(store: CoreStore, stateAbbr: string, year: number, key: string): { places: Place[]; unit: Unit } | null {
  if (key !== 'voters_per_pollworker' && key !== 'spending_per_voter') return null;
  const towns = key === 'voters_per_pollworker' && MUNICIPALITY_EAVS_STATES.has(stateAbbr) ? (store.vcuByStateYear.get(`${year}:${stateAbbr}`) ?? []) : [];
  if (towns.length) {
    return { unit: 'town', places: towns.map((v) => ({ metric: getMetricFromVcu(v, key), size: v.turnoutTotal ?? v.registeredVoters ?? 0, county: v.primaryCountyFips ?? v.canonicalGeoId })) };
  }
  const counties = getCountyUniverseForMeasure(store, year, key).filter((c) => c.stateAbbr === stateAbbr);
  return { unit: 'county', places: counties.map((c) => ({ metric: getMetricFromCounty(c, key), size: c.turnoutTot ?? c.registTot ?? 0, county: c.fips })) };
}

const stateMetrics = new WeakMap<CoreStore, Map<string, Metric>>();

/** The middle of the states' average waits. */
export const getTypicalWait = (store: CoreStore): number | null => computeQuantiles([...store.waitsByState.values()].map((w) => w.minutes))?.median ?? null;

/** A state's number for one measure, or the reason there isn't one. Turnout is of eligible citizens, unless the caller asks for the other basis. */
export function computeStateMetric(store: CoreStore, stateAbbr: string, year: number, key: string, basis: DenominatorBasis = 'uf_vep'): Metric {
  const known = stateMetrics.get(store) ?? new Map<string, Metric>();
  stateMetrics.set(store, known);
  const id = `${year}:${stateAbbr}:${key}${key === 'turnout_rate' ? `:${basis}` : ''}`;
  const metric = known.get(id) ?? stateMetric(store, stateAbbr, year, key, basis);
  known.set(id, metric);
  return metric;
}

/** The number for a state's own page. Its turnout can be of voting-age citizens where nobody has estimated the eligible ones, and then says so. */
export const ownStateMetric = (store: CoreStore, stateAbbr: string, year: number, key: string): Metric =>
  computeStateMetric(store, stateAbbr, year, key, commonBasis((basis) => [computeStateMetric(store, stateAbbr, year, key, basis)]));

/** Every state's number for one measure and year, D.C. included. A map, ranking or median takes its numbers here, because here all turnouts have one basis. */
export function metricsByState(store: CoreStore, year: number, key: string, basis?: DenominatorBasis): ReadonlyMap<string, Metric> {
  const states = [...store.statesByAbbr.values()].filter((s) => !s.isTerritory);
  const on = (b: DenominatorBasis) => states.map((s) => computeStateMetric(store, s.abbr, year, key, b));
  const metrics = on(basis ?? commonBasis(on));
  return new Map(states.map((s, i) => [s.abbr, metrics[i]!]));
}

/** A measure's words for these numbers. Turnout's say whose turnout it is. */
export function wordsFor(key: string, numbers: Iterable<WithBasis>): MeasureSpec {
  const basis = [...numbers].find((n) => n.denominatorBasis)?.denominatorBasis;
  return { ...MEASURE_SPECS[key]!, ...(basis && BASIS_WORDS[basis]) };
}

function turnoutFacts(store: CoreStore, stateAbbr: string, year: number): TurnoutFacts {
  const m1 = store.mart1ByStateYear.get(`${year}:${stateAbbr}`);
  const offices = store.officesByStateYear.get(`${year}:${stateAbbr}`) ?? [];
  const held = stateHeldBack(store, stateAbbr, year);
  const ballots = cleanNumeric(m1?.eavs_turnout_tot);
  return {
    uf: { rate: cleanNumeric(m1?.uf_vep_turnout_rate), ballots: cleanNumeric(m1?.uf_total_ballots_counted), eligible: cleanNumeric(m1?.uf_vep) },
    survey: { rate: cleanNumeric(m1?.eavs_turnout_rate_cvap), ballots, votingAge: cleanNumeric(m1?.eavs_cvap_est) },
    surveyTotal: offices.reduce((sum, o) => sum + (surveyNumber(o, 'ballots') ?? 0), 0),
    official: held?.official?.ballots ?? (offices.some((o) => o.official.has('ballots')) ? ballots : null),
    isWrong: wrongCounts(held).has('ballots'),
  };
}

function stateMetric(store: CoreStore, stateAbbr: string, year: number, key: string, basis: DenominatorBasis): Metric {
  if (isRateKey(key)) {
    if (!isChecked(key, year)) return noMetric('other_years');
    const offices = usableIn(store, stateAbbr, year, key);
    return offices ? addUp(offices, key, 'state') : noMetric('inconsistent');
  }
  const m1 = store.mart1ByStateYear.get(`${year}:${stateAbbr}`);
  if (key === 'turnout_rate') return turnoutOn(basis, turnoutFacts(store, stateAbbr, year));
  if (key === 'no_president_vote_rate') {
    const [blank, votes] = [cleanNumeric(m1?.medsl_pres_residual_votes), cleanNumeric(m1?.medsl_pres_total_votes)];
    return published(cleanNumeric(m1?.medsl_pres_residual_vote_rate), blank, blank === null || votes === null ? null : blank + votes);
  }
  if (key === 'disability_turnout_gap') return one(store.disabilityByStateYear.get(`${year}:${stateAbbr}`)?.gap ?? null);
  if (key === 'reporting_score') {
    const sc = store.scoreStateByStateYear.get(`${year}:${stateAbbr}`);
    return published(cleanNumeric(sc?.reported_of_applicable_share), cleanNumeric(sc?.reported), cleanNumeric(sc?.applicable_cells));
  }
  if (key === 'wait_minutes') return year === store.waitYear ? one(store.waitsByState.get(stateAbbr)?.minutes ?? null, 'few_answers') : noMetric('not_reported');
  const ratio = ratioPlaces(store, stateAbbr, year, key);
  return ratio ? weightedRatio(ratio.places, ratio.unit) : noMetric('not_reported');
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

/** A state's registered voters and ballots cast, unless wrong local numbers throw the total off. */
export function stateTotals(store: CoreStore, stateAbbr: string, year: number) {
  const m1 = store.mart1ByStateYear.get(`${year}:${stateAbbr}`);
  const heldBack = stateHeldBack(store, stateAbbr, year);
  const held = new Set(heldBack?.counts);
  return {
    registeredVoters: held.has('registered') ? null : cleanNumeric(m1?.eavs_regist_tot) || null,
    turnoutTotal: held.has('ballots') ? (heldBack?.official?.ballots ?? null) : cleanNumeric(m1?.eavs_turnout_tot) || null,
  };
}

/** A state's offices, or null when its total is wrong and nothing shows which offices are to blame. */
export function usableIn(store: CoreStore, stateAbbr: string, year: number, key: RateKey): Office[] | null {
  const unknown = untraceable(store, stateAbbr, year);
  return RATES[key].uses.some((count) => unknown.has(count)) ? null : (store.officesByStateYear.get(`${year}:${stateAbbr}`) ?? []);
}

/** The country's rate, and how many offices in the 50 states and D.C. gave numbers that a state's rate would count, in how many counties (plus statewide-reporting states like Alaska). */
export function nationalRate(store: CoreStore, year: number, key: RateKey): Metric & { offices: number; counties: number; statewideStates: string[] } {
  const offices = [...store.statesByAbbr.values()].flatMap((st) => (st.isTerritory ? [] : (usableIn(store, st.abbr, year, key) ?? [])));
  const counted = offices.filter((o) => whyUnusable(o, key, o.heldInState, o.rejected, o) === null);
  const statewideStates = [...new Set(counted.filter((o) => o.statewide && o.countyFips === null).map((o) => o.stateAbbr))].sort();
  return { ...addUp(offices, key, 'state'), offices: counted.length, counties: new Set(counted.flatMap((o) => o.countyFips ?? [])).size, statewideStates };
}

export function buildSyntheticCountyRecord(
  store: CoreStore,
  meta: { fips: string; name: string; stateAbbr: string },
  year: number,
): CountyYearRecord {
  const stMeta = store.statesByAbbr.get(meta.stateAbbr);
  const defaultRollup = inferStatisticalCountyRollup(meta.stateAbbr, year);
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
    ...extractRegistryMetrics({ county_fips_2022: meta.fips }, year),
    heldBack: null,
    groupVoters: null,
    rates: {},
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
    waitMinutes: year === store.waitYear ? (store.waitsByFips.get(meta.fips)?.minutes ?? null) : undefined,
    provRej: null,
    ruralPct: null,
    sviThemes: null,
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
      : store.availableYears.filter((yr) => states.some((s) => ownStateMetric(store, s.abbr, yr, measureKey).value !== null));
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
