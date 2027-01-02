import type { CatalogPublisher } from './catalog.js';
import type { DreAuditRow } from './core-store.js';
import type { HeldBack, HeldCount } from './held-back.js';
import type { KnownError } from './known-errors.js';
import type { DataLine } from './show-data.js';
import type { Missing } from './offices.js';
import type { CountyPressKitProvenance, PressKitMeasureSource } from './county-press-kit.js';
import type { StateRule } from './state-rules.js';
import type { SurveyToCome } from './survey-to-come.js';
import type { TrendView } from './survey-series.js';
import type { TurnoutKpis, WithBasis } from './turnout.js';
import type { DistrictSummary, QuestionOverview } from './types-companions.js';

export type { StateRule, SurveyToCome };

/** How a measure's value is written. `points` is a gap between two shares. */
export type MeasureUnit =
  | 'percent'
  | 'per1k'
  | 'per100k'
  | 'minutes'
  | 'ratio'
  | 'score'
  | 'dollars'
  | 'points';

export type PeerStatus = 'higher' | 'lower' | 'typical' | 'not_reported' | 'no_comparison';

export interface QuantileSummary {
  count: number;
  median: number;
  p25: number;
  p75: number;
  p10: number;
  p90: number;
  mean: number;
  sd: number;
  iqr: number;
}

export interface PeerComparison {
  status: PeerStatus;
  label: string;
  value: number | null;
  peerMedian: number | null;
  peerP25: number | null;
  peerP75: number | null;
  peerCount: number;
  ratio: number | null;
  zScore: number | null;
  diff: number | null;
}

export interface WilsonCI {
  rate: number;
  low: number;
  high: number;
  n: number;
}

export type CheckVerdict = 'agrees' | 'differs' | 'no_data';

/** One comparison with another place, another year or a separate record. Only these are counted in "stands out in N of M comparisons". */
export interface CheckItem {
  id: string;
  source: string;
  verdict: CheckVerdict;
  agrees: boolean;
  /** Uses a record other than the one the headline comes from. */
  outside?: boolean;
  plainSummary: string;
  technicalDetail: string;
}

/** Background that helps a reader but neither supports nor weakens a finding. Never counted. */
export interface ContextNote {
  id: string;
  source: string;
  plainSummary: string;
  technicalDetail: string;
}

export interface FindingAction {
  heading: string;
  body: string;
  links: Array<{ label: string; href: string }>;
}

export interface TimeSeriesPoint {
  year: number;
  value: number | null;
  peerMedian: number | null;
  peerP25: number | null;
  peerP75: number | null;
  numerator?: number | null;
  denominator?: number | null;
  /** Share of the place's voters covered when some offices are missing (< 95%). */
  partialCoverage?: number | null;
  coverageNote?: string | null;
}

export interface FindingCardSummary {
  id: string;
  kind: 'place' | 'pattern';
  kindLabel: string;
  questionSlug: string;
  questionTitle: string;
  topicSlug: string;
  topicName: string;
  title: string;
  plainSentence: string;
  placeName: string;
  stateAbbr: string | null;
  countyFips: string | null;
  year: number;
  checksAgree: number;
  checksTotal: number;
  /** Checks with nothing to compare. They neither agree nor disagree, so the count says so. */
  checksNoData: number;
  /** False for a page we keep though too few checks agree. Set once the findings are ranked. */
  listed?: boolean;
  /** Agreeing checks that use a record other than the one the headline comes from. */
  outsideAgree: number;
  /** Abbreviations of every state the finding is about. */
  statesNamed: string[];
  status: PeerStatus;
  statusLabel: string;
  headlineNumber: string;
  technicalStat: string;
}

export interface StateMultipleItem {
  stateAbbr: string;
  stateName: string;
  /** The number beside the name, where it isn't the line's latest one. */
  headline?: string;
  eventYear: number | null;
  /** How its line moved, in a few words. Empty where the section's text says it for every state. */
  tag: string;
  tone: 'orange' | 'blue' | 'neutral';
  beforeValue: number | null;
  afterValue: number | null;
  formattedBefore: string;
  formattedAfter: string;
  points: Array<{ year: number; value: number | null }>;
}

export interface StateMultiplesSection {
  heading: string;
  /** Word before the year on the dashed line, e.g. "Left". */
  eventWord?: string;
  description: string;
  unit: MeasureUnit;
  initialVisibleCount: number;
  items: StateMultipleItem[];
}

export interface AuditabilityDetails {
  /** Whether each vote leaves paper that people can check, and the ways to vote that this is about. */
  paper: string;
  marking: string[];
  law: string;
  results: string[];
  countyResults: string[];
  voteCountDifference: number | null;
  records: string;
  county: boolean;
}

export interface FindingDetail extends FindingCardSummary {
  auditability?: AuditabilityDetails;
  subtitle: string;
  measureKey: string;
  measureLabel: string;
  measureUnit: MeasureUnit;
  value: number | null;
  peerMedian: number | null;
  peerP25: number | null;
  peerP75: number | null;
  peerGroupLabel: string;
  peerCount: number;
  wilsonCI: WilsonCI | null;
  formattedWilsonCI?: string | null;
  zScore: number | null;
  numerator: number | null;
  denominator: number | null;
  reportingScore: number | null;
  series: TimeSeriesPoint[];
  seriesLabel?: string;
  seriesDescription?: string;
  csvExportUrl?: string;
  groupComparison?: {
    groupALabel: string;
    groupBLabel: string;
    eventYear: number;
    eventLabel: string;
    points: Array<{
      year: number;
      groupA: number | null;
      groupB: number | null;
      groupACount: number;
      groupBCount: number;
    }>;
  };
  stateMultiples?: StateMultiplesSection;
  /** The headline's own comparison and the parts of its number. Shown, never counted. */
  basis: ContextNote[];
  checks: CheckItem[];
  /** What another record gives for the very same number, or that we have none. Null where the checks already say it. */
  secondSource: string | null;
  context: ContextNote[];
  unknowns: string[];
  action: FindingAction;
  glossary: Array<{ term: string; plain: string; officialCode?: string }>;
  nextLinks: Array<{ label: string; description: string; to: string }>;
}

/** A measure the reader can pick, with the years the data covers. */
export interface MeasureOption {
  key: string;
  label: string;
  /** What the measure counts, in a sentence or two. */
  description: string;
  unit: MeasureUnit;
  topicSlug: string;
  levelSupport: 'both' | 'state';
  years: number[];
}

export interface StateReportingBar {
  stateAbbr: string;
  stateName: string;
  reportedPct: number;
  notAvailablePct: number;
  blankPct: number;
  /** Share of asked cells marked “does not apply” (-88), excluded from the score denominator. */
  notApplicablePct?: number;
  tier: string;
  jurisdictions: number;
}

export interface HomeSummaryResponse {
  catalogVersion: string;
  activeReleaseId: string;
  datasetCount: number;
  latestYear: number;
  surveyToCome: SurveyToCome | null;
  yearSpan: string;
  jurisdictionCount: number;
  stateCount: number;
  findings: FindingCardSummary[];
  /** Tables that hold one publisher's records, before anything is combined. */
  sourceCount: number;
  topics: TopicCardData[];
  dataLayers: DataLibraryResponse['layers'];
  questions: QuestionOverview[];
  reportingBars: StateReportingBar[];
  reportingSummary: {
    lowThresholdPct: number;
    highThresholdPct: number;
    /** Share of questions that counts as "left out" below the low threshold, in words. */
    lowShareWords: string;
    lowestState: string | null;
    medianPct: number;
    statesAbove90: number;
    statesBelow80: number;
    year: number;
  };
  liveWaitStatus: {
    activeElection: boolean;
    electionName: string | null;
    electionDate: string | null;
    feedCount: number;
  };
}

export interface StateTileDatum extends WithBasis {
  stateAbbr: string;
  stateName: string;
  value: number | null;
  formattedValue: string;
  level: 0 | 1 | 2 | 3 | 4;
  statusLabel: string;
  numerator?: number | null;
  denominator?: number | null;
  reportingPct?: number | null;
  /** Share of the state's voters behind the number, when some counties are missing from it. */
  partialCoverage?: number | null;
  /** True when the state's outlier band depends on an unusual reported count (Decision A2). */
  usesUnusual?: boolean;
}

export interface StateTileMapData {
  measureKey: string;
  measureLabel: string;
  /** What the measure counts, in a sentence or two. */
  description: string;
  year: number;
  unit: string;
  legend: Array<{ level: number; label: string }>;
  states: StateTileDatum[];
  /** Optional guidance note shown above the map (e.g. why a measure is not ranked across states). */
  note?: string;
}

/** One extra look at a topic: a short text with bars, a table, or both. */
export interface DataPanel {
  id: string;
  /** Who published the numbers, and for when. */
  eyebrow: string;
  heading: string;
  text: string;
  bars?: Array<{ label: string; value: number; formatted: string; to?: string }>;
  /** `href` is a page on another site. `sort` is the number behind a cell's text. `missing` marks a cell that says there is no value, so it sorts last. */
  table?: { columns: string[]; rows: Array<Array<{ text: string; to?: string; href?: string; sort?: number | null; missing?: true }>>; firstRows?: number };
  /** Lines over the years, and the ways to count that the reader can switch between. */
  trend?: TrendView[];
  /** What the numbers leave out. */
  note?: string;
  link?: { label: string; to: string };
  /** A document on another site that the note is about. */
  source?: { label: string; href: string };
}

export interface TopicCardData {
  slug: string;
  name: string;
  title: string;
  shortDesc: string;
  sources: string;
  findingCount: number;
  /** What is waiting on the topic's page, e.g. "3 places stand out". */
  leadsLine: string;
}

export interface TableSummary {
  alias: string;
  name: string;
  layer: string;
  layerName: string;
  description: string;
  topics: Array<{ slug: string; name: string }>;
  rows: number;
  sizeBytes: number;
  columnCount: number;
  /** Who released the original data. */
  publishers: string[];
  rowMeaning: string;
  geography: string;
  years: string;
  origin: string;
  warnings: string[];
  fileCount: number;
  /** Direct Parquet download URL for single-file tables; null when split across multiple files. */
  parquetUrl: string | null;
  /** Live DDK web-viewer URL for this table. */
  ddkViewerUrl: string;
}

export interface DataLibraryTheme {
  slug: string;
  name: string;
  description: string;
  count: number;
  aliases: string[];
}

export interface DataLibraryResponse {
  releaseId: string;
  layers: Array<{ layer: string; name: string; plain: string; count: number; examples: string[] }>;
  topics: Array<{ slug: string; name: string; count: number }>;
  themes: DataLibraryTheme[];
  tables: TableSummary[];
}

export interface TableDetailResponse extends TableSummary {
  releaseId: string;
  rowMeaning: string;
  warnings: string[];
  technicalNotes: string[];
  sources: CatalogPublisher[];
  /** Tables in this library that it was made from. */
  madeFrom: Array<{ alias: string; name: string }>;
  joins?: Array<import('./catalog.js').CatalogJoin & { name: string | null }>;
  geography: string;
  years: string;
  citation: string;
  origin: string;
  columns: Array<{ name: string; type: string; description: string }>;
  /** True when a column in the table states the license of each row. */
  hasLicenseColumn: boolean;
  files: Array<{ name: string; url: string; rows: number; sizeBytes: number }>;
  tableCorrections?: import('./table-corrections-meta.js').TableCorrectionsInfo | null;
}
export type { TableCorrectionEntry, TableCorrectionScope, TableCorrectionsInfo, TableCorrectionSummary } from './table-corrections-meta.js';

export interface TopicVendorLedgerPayload {
  rows: import('./county-press-kit.js').VendorPaymentInputRow[];
  portalCount: number;
  grantLinks: import('./county-press-kit.js').GrantEntityLinks[];
  courtCases: Array<{ title: string; court: string; href: string }>;
}

export interface TopicDetailResponse extends QuestionDetailResponse {
  name: string;
  sources: string;
  panels: DataPanel[];
  mailEssay?: import('./mail-roll-essay.js').Act1MailEssayInput | null;
  voterRollEssay?: import('./mail-roll-essay.js').Act2VoterRollInput | null;
  vendorLedger?: TopicVendorLedgerPayload | null;
  narrower: QuestionOverview[];
  tables: TableSummary[];
  companionTables: TableSummary[];
  reportingBars: StateReportingBar[];
  showElectionResults: boolean;
  /** Looked into, but half or more of the checks disagree. Linked, never counted as findings. */
  notListed: FindingCardSummary[];
}

export type {
  DistrictDetailResponse,
  DistrictManskiBounds,
  DistrictMeasure,
  DistrictSummary,
  QuestionOverview,
} from './types-companions.js';

export interface ZipPlace {
  zip: string;
  /** The post office's name for the area, which may not be the town the reader lives in. */
  city: string;
  stateAbbr: string;
  /** Counties with homes in this ZIP code, largest share of its homes first. */
  counties: Array<{
    fips: string;
    name: string;
    stateAbbr: string;
    share: number;
    /** Congressional districts in this county's part of the ZIP code, main one first. Empty when we can't tell. */
    districts: Array<{ name: string; code: string }>;
    /** Whether the site has pages for this state's districts. */
    hasDistricts: boolean;
  }>;
  /** Where the area's letters are sorted. */
  mail: { city: string; stateAbbr: string; miles: number | null } | null;
}

/** ZIP codes are answered in groups that share their first three digits. */
export interface ZipAreaResponse {
  prefix: string;
  /** Lowest and highest weekly share of election mail delivered on time, in percent. */
  electionMail: { from: string; to: string; weeks: number; lowPct: number; highPct: number } | null;
  zips: Record<string, ZipPlace>;
}

export interface ElectionResultsResponse {
  years: number[];
  year: number;
  state: { abbr: string; name: string } | null;
  rows: Array<{ name: string; to: string | null; democrat: number; republican: number; other: number; total: number }>;
  states: Array<{ abbr: string; name: string }>;
}

export interface QuestionDetailResponse {
  slug: string;
  title: string;
  topic: string;
  plainIntro: string;
  whyItMatters: string[];
  yearSpan: string;
  latestYear: number;
  kpis: Array<{
    label: string;
    value: string;
    detail: string;
    technical: string;
  }>;
  findings: FindingCardSummary[];
  /** How the question's numbers changed over the years, where a table has them. */
  history?: DataPanel[];
  /** Null where no single rate sums up the page. */
  tileMap: StateTileMapData | null;
  measures: Array<{
    key: string;
    plainName: string;
    description: string;
    formula: string;
    coveragePct: number;
    source: string;
    eavsItems: string;
    exploreKey?: string;
  }>;
  lawsAndCourts: {
    /** How many are on record; the lists hold the newest. */
    lawEventTotal: number;
    courtCaseTotal: number;
    lawEvents: Array<{
      id: string;
      stateAbbr: string;
      stateName: string;
      policy: string;
      value: string;
      direction: string;
      effectiveDate: string;
      isJudicialOverride: boolean;
      /** When and how the rule stopped, or empty while it is in force. */
      ended: string;
      /** The law, court order or other record behind the change. */
      source?: { name: string; url: string };
      notes: string;
    }>;
    courtCases: Array<{
      id: string;
      stateAbbr: string;
      caseName: string;
      courtName: string;
      year: number | null;
      dateFiled: string;
      status: string;
      topics: string;
      emergencyRelief: boolean;
      summary: string;
      /** Who wrote the summary, and their page about the case. Both empty when there is none. */
      summaryBy: string;
      summaryUrl: string;
    }>;
  };
  equipmentBreakdown?: {
    year: number;
    totalJurisdictions: number;
    markingMethods: Array<{ label: string; count: number; sharePct: number }>;
    manufacturers: Array<{ label: string; count: number; sharePct: number }>;
    auditStatesCount: number;
    rlaStatesCount: number;
    paperlessDiscrepancies: DreAuditRow[];
  };
  about: {
    sources: string[];
    limitations: string[];
    methodNote: string;
  };
}

/** A number that conflicts with another record, as the federal file has it. */
export interface InconsistentNumber {
  /** What it counts. */
  label: string;
  filed: string;
  comparison?: string;
  /** Numbers to hold it against: another source's, or the same place's in other years. */
  others: Array<{ label: string; value: string; /** The page that has this number. */ path?: string }>;
  /** The same office's number in each of its other surveys. */
  years?: Array<{ year: number; value: string; path: string }>;
  /** The lowest and highest of those, for a one-line summary. */
  range?: { value: string; surveys: string };
}

/** A file that a box's numbers come from. */
export interface ComparedFile {
  name: string;
  /** The publisher's address. Null where the list of errors gives only a name. */
  url: string | null;
  /** The same data in our library. */
  copy: { name: string; path: string } | null;
  /** The office's row in the file. Empty for a total of many offices. */
  rows: string[];
}

/** What offices wrote into the survey about the questions behind a box's numbers. */
export interface OfficeComment {
  /** The survey's numbers for the questions, such as "A9" or "B5 to B8". */
  questions: string;
  /** What the questions are about. */
  topic: string;
  /** The comment as the office wrote it. */
  words: string;
  /** The offices of this page with these words. Empty where the page is about one office. */
  offices: string[];
  /** How many offices of the state have the same words there, these included. */
  alike: number;
}

/** What a state wrote about its offices' numbers in one election. */
export interface StateComment extends OfficeComment {
  year: number;
}

/** What a place's page says about its inconsistent numbers. */
export interface InconsistentNumbers {
  /** What is wrong, and what the page does about it. */
  note: string;
  numbers: InconsistentNumber[];
  /** What each conflicts with, from the public list of known errors. */
  reasons: string[];
  /** The office's answers to related questions in the same survey. */
  answers?: string | null;
  /** What the offices wrote about these numbers in the same survey. */
  comments?: OfficeComment[];
  /** The places whose inconsistent numbers are in this total. */
  towns?: Array<{ name: string; path: string }>;
  /** Where to look the numbers up. */
  files: ComparedFile[];
}

/** What a place's page says about the numbers that our tables changed. */
export interface ChangedNumbers extends InconsistentNumbers {
  /** The places behind changed totals: a county's cities and towns, and a state's places with the state's own count. */
  places: Array<{ name: string; path: string }>;
  /** The public tables that list these numbers. */
  tables: ChangeList[];
}

/** What a place's page says about numbers that are far from the same office's other surveys, and still used. */
export interface UnusualNumbers {
  explanations?: string[];
  note: string;
  /** The counts that are unusual here, by the name the site's code gives them. */
  counts: string[];
  numbers: InconsistentNumber[];
  /** What we found for the numbers that we read one by one. */
  reasons: string[];
  /** What the offices wrote about these numbers in the same survey. */
  comments?: OfficeComment[];
  /** The offices behind a county or a state, with the numbers' names. */
  places: Array<{ name: string; path: string | null; numbers: string }>;
  /** Where to look the numbers up. */
  files: ComparedFile[];
  /** Post-release manual review supplement metadata when overlaid reviews are present (Decision A5 / B12). */
  postReleaseReviews?: import('./post-release-reviews.js').PostReleaseReviewsMeta;
}

export type ChangeList = 'survey-changed-values' | 'survey-unanswered-numbers' | 'survey-inconsistent-numbers';

export interface StateMeasureCompare extends WithBasis {
  key: string;
  topicSlug: string;
  label: string;
  /** Who collected the numbers. */
  source: string;
  unit: MeasureUnit;
  value: number | null;
  formattedValue: string;
  peerMedian: number | null;
  peerP25: number | null;
  peerP75: number | null;
  formattedPeerMedian: string;
  status: PeerStatus;
  statusLabel: string;
  plainSentence: string;
  numerator: number | null;
  denominator: number | null;
  wilsonCI: WilsonCI | null;
  zScore: number | null;
  /** Share of the place's voters covered when some offices are missing (< 95%). */
  partialCoverage?: number | null;
  coverageNote?: string | null;
  mailGap?: number | null;
  mailGapNote?: string | null;
  /** For a state's ratio: the range that the middle half of its counties or towns are in. */
  spread?: DataLine | null;
  /** What "Show the numbers" lists behind the number. */
  data?: DataLine[];
  /** Distinguishes gaps in individual answers from missing whole towns. */
  countyRollupCompletenessTier?: string | null;
  /** When all offices are included, did we leave out a wrong answer without a replacement? */
  partialAnswersExcluded?: boolean;
  /** True when the measure rests on an unusual reported count (Decision A2). */
  usesUnusual?: boolean;
  /** True when the denominator reflects active registered voters only (M6 / M3). */
  activeOnly?: boolean;
  /** Share of voters covered when a state rate passes threshold (< 99.5%) so readers see coverage right beside the rate (A3). */
  voterCoverage?: number | null;
  /** Reason a measure has no value, when `value === null`. */
  missing?: Missing | null;
  /** Set when removing flagged unusual counties flips a state's outlier band (Decision A2). */
  stateSensitivityNote?: string | null;
  /** It is higher than most only because of mail ballots from voters who already had another ballot accepted. */
  onlyByRepeats?: true;
}

export interface CountyGridTile {
  fips: string;
  countyName: string;
  value: number | null;
  formattedValue: string;
  status: PeerStatus;
  statusLabel: string;
  registeredVoters: number | null;
  reportingPct: number | null;
  hasErrata: boolean;
  /** Share of the county's voters covered when some local offices are missing (< 95%). */
  partialCoverage?: number | null;
  coverageNote?: string | null;
  /** The number rests on one that is unusual, but not proven wrong. */
  usesUnusual?: boolean;
}

export interface VcuJurisdictionRow {
  year: number;
  stateAbbr: string;
  canonicalGeoId: string;
  jurisdictionName: string;
  /** The name in the survey, where it says more: "Boston City" for Boston. */
  surveyName?: string;
  countyFips: string | null;
  primaryCountyFips?: string | null;
  vcuAdminGrain: string | null;
  isMultiCountyVcu: boolean;
  registeredVoters: number | null;
  turnoutTotal: number | null;
  mailTrans: number | null;
  mailRet: number | null;
  mailRej: number | null;
  removTot?: number | null;
  removA12e?: number | null;
  mailRejectionRate: number | null;
  mailReturnRate: number | null;
  purgeRate: number | null;
  nonvotingRemovalRate: number | null;
  votersPerPollworker: number | null;
  pollWorkers: number | null;
  provTot?: number | null;
  provCounted?: number | null;
  provCountedInPart?: number | null;
  provOther?: number | null;
  provRej: number | null;
  provRejPer1k: number | null;
  reportingPct?: number | null;
  reportingTier?: string | null;
  hasUpstreamErrataFlag?: boolean;
  /** Set when the federal file's numbers for this office conflict with other records. */
  heldBack: HeldBack | null;
  smallNSuppressedFlag: boolean;
  pworkerStatutoryFloorFlag: boolean;
  /** Why there is no number of voters for each poll worker, when the office did report its poll workers. */
  pollWorkersMissing: Missing | null;
}

/** One city, town or other local election office that reports to the federal survey on its own. */
export interface TownDetailResponse {
  id: string;
  name: string;
  kind: string;
  stateAbbr: string;
  stateName: string;
  /** The county it is in, or the main one when it crosses county lines. */
  county: { fips: string; name: string; crossesCountyLines: boolean } | null;
  year: number;
  availableYears: number[];
  yearToCome: number | null;
  /** Set when the reader asked for a year this place has no record for. */
  missingYear: number | null;
  /** Offices in the state with a record that year, this one included. */
  officeCount: number;
  canCompare: boolean;
  registeredVoters: number | null;
  turnoutTotal: number | null;
  mailReturned: number | null;
  reportingPct: number | null;
  summarySentence: string;
  heldBack: HeldBack | null;
  inconsistent: InconsistentNumbers | null;
  changed: ChangedNumbers | null;
  unusual: UnusualNumbers | null;
  errata: KnownError[];
  /** The numbers as a page writes them, with the reason where one is missing. */
  shown: Record<string, string>;
  measures: StateMeasureCompare[];
  history: Array<{
    year: number;
    registeredVoters: number | null;
    turnoutTotal: number | null;
    mailRejectionRate: number | null;
    purgeRate: number | null;
    /** The numbers as a table writes them, with the reason where one is missing. */
    shown: Record<string, string>;
  }>;
}

export interface VcuListResponse {
  stateAbbr?: string;
  stateName?: string;
  year: number;
  availableYears: number[];
  townLevelAvailable: boolean;
  totalCount: number;
  rows: VcuJurisdictionRow[];
}

export interface StateDetailResponse {
  auditability?: AuditabilityDetails;
  stateAbbr: string;
  stateName: string;
  stateFips: string;
  year: number;
  availableYears: number[];
  yearToCome: number | null;
  measureKey: string;
  measureLabel: string;
  measureOptions: MeasureOption[];
  /** What was found for the chosen measure, against similar counties. */
  gridSentence: string;
  summarySentence: string;
  /** Turnout in an election the federal survey hasn't reported on yet, on the newest year's page. */
  newestTurnout?: { text: string; source: { label: string; href: string } } | null;
  eavsReportingGrain?: string;
  adminAuthorityGrain?: string;
  hasCountyElectionAdmin?: boolean;
  isStatisticalCountyRollupState?: boolean;
  governanceBanner?: string | null;
  vcuAvailable?: boolean;
  vcuCount?: number;
  kpis: TurnoutKpis & {
    registeredVoters: number | null;
    turnoutTotal: number | null;
    shown: Record<string, string>;
    countyCount: number;
    reportingPct: number | null;
    reportingTier: string;
  };
  /** The totals that conflict with other records, and why. */
  heldBack: { counts: HeldCount[]; note: string } | null;
  inconsistent: InconsistentNumbers | null;
  changed: ChangedNumbers | null;
  unusual: UnusualNumbers | null;
  /** The state's own totals that are unusual, apart from those of its offices. */
  unusualTotal: UnusualNumbers | null;
  /** Said above the state's findings: where the state itself stands, and when no single county is listed. */
  findingsNote: string | null;
  districts: DistrictSummary[];
  measures: StateMeasureCompare[];
  /** Turnout of eligible citizens and of voting-age citizens, where the state has them. Two states can only be compared on the same one. */
  turnouts: StateMeasureCompare[];
  findings: FindingCardSummary[];
  countyGrid: CountyGridTile[];
  /** No measure has a number for any of its areas that year, as where a state files one report. */
  noAreaNumbers: boolean;
  furthestCounties: CountyGridTile[];
  rules: StateRule[];
  changeLog: Array<{
    date: string;
    category: 'law' | 'eric' | 'court';
    title: string;
    detail: string;
    /** True for a rule set by a court. */
    byCourt?: boolean;
    /** When and how the rule stopped. Missing while it is in force. */
    ended?: string;
    /** The law, court order or other record behind a rule. */
    source?: { name: string; url: string };
  }>;
  /** Court cases on record. The change list has only the newest. */
  courtCaseTotal: number;
  companionTables: TableSummary[];
  errata: KnownError[];
}

// Official 2026 lists shown as background, separate from the survey for the selected year.
export interface RegistryMetrics {
  registryPollingSiteCount: number | null;
  registryDropboxCount: number | null;
  registryEarlyVoteSiteCount: number | null;
  registryAdaAccessibleShare: number | null;
  registryIsPartialCountyFeed: boolean;
  registryCoveredJurisdictionName: string | null;
}

export interface CountyDetailResponse extends RegistryMetrics {
  auditability?: AuditabilityDetails;
  fips: string;
  countyName: string;
  stateAbbr: string;
  stateName: string;
  year: number;
  availableYears: number[];
  yearToCome: number | null;
  /** Null when we don't know the county's size, so there is nothing to compare it with. */
  peerGroupLabel: string | null;
  /** What the label means in numbers, such as "75,000 to 250,000 voters, and under 25% of people in rural areas". */
  peerGroupRange?: string;
  peerCount: number;
  /** The similar counties nearest in number of voters, nearest first. */
  similarCounties: Array<{ fips: string; name: string; stateAbbr: string }>;
  /** Congressional districts with adults in this county, and the share of its adults in each, largest first. */
  districts: Array<{ name: string; code: string; share: number }>;
  /** The Congress those districts elect. */
  districtCongress: number;
  registeredVoters: number | null;
  turnoutTotal: number | null;
  ruralPct: number | null;
  formattedRuralPct: string;
  statewideEavsOnly?: boolean;
  geoReportingGrain?: string | null;
  isStatisticalCountyRollup?: boolean;
  droppedMuniVoterShare?: number | null;
  countyRollupCompletenessTier?: string | null;
  eavsJurisdictionCount?: number | null;
  alfinHasCountyGov?: boolean | null;
  alfinUnitScope?: string | null;
  pworkerStatutoryFloorFlag?: boolean;
  heldBack: HeldBack | null;
  inconsistent: InconsistentNumbers | null;
  changed: ChangedNumbers | null;
  unusual: UnusualNumbers | null;
  /** The numbers as a page writes them, with the reason where one is missing. */
  shown: Record<string, string>;
  unknowns?: string[];
  /** The largest place whose voters the county's numbers miss, because it crosses county lines. */
  crossingCity: { id: string; name: string; registeredVoters: number; others: number } | null;
  constituentVcus?: Array<VcuJurisdictionRow & { shown: Record<string, string> }>;
  /** Set when the reader asked for a year this county has no data for. */
  missingYear: number | null;
  waitYear: number;
  reportingPct: number | null;
  reportingTier: string;
  hasLiveWaitFeed: boolean;
  liveWaitFeedId: string | null;
  summarySentence: string;
  /** Facts about the place, shown as background and never ranked. */
  localContext: Array<{ label: string; value: string; detail: string }>;
  measures: Array<StateMeasureCompare & PressKitMeasureSource>;
  history: Array<{
    year: number;
    mailRejectionRate: number | null;
    purgeRate: number | null;
    /** The numbers as a table writes them, with the reason where one is missing. */
    shown: Record<string, string>;
    mailReturnRate: number | null;
    turnoutTotal: number | null;
    /** True when offices in this historical year reported active voters only (M6). */
    activeOnly?: boolean;
    /** Measure keys whose count in this historical year is marked unusual (M6). */
    unusualMeasures?: string[];
  }>;
  findings: FindingCardSummary[];
  rules: StateRule[];
  changeLog: Array<{
    date: string;
    category: 'law' | 'eric' | 'court';
    title: string;
    detail: string;
    /** True for a rule set by a court. */
    byCourt?: boolean;
    /** When and how the rule stopped. Missing while it is in force. */
    ended?: string;
    /** The law, court order or other record behind a rule. */
    source?: { name: string; url: string };
  }>;
  /** Court cases on record. The change list has only the newest. */
  courtCaseTotal: number;
  companionTables: TableSummary[];
  activeReleaseId?: string | null;
  pressKitProvenance?: CountyPressKitProvenance;
  errata: KnownError[];
}

export type { ExploreLevel, ExploreResponse, ExploreRow } from './explore.js';

export interface SearchResponse {
  query: string;
  jargonNote: string | null;
  /** Set where a word was misspelled: the words as typed, and the search that was answered instead. */
  spelling?: { wrong: string[]; used: string };
  /** Set where the places only match by name, and none is clearly the one meant. */
  placesNote?: string | null;
  /** Set where nothing has all the words of the search. */
  wordsNote?: string | null;
  /** Where to ask about one's own vote, for a search such as "where do I vote". */
  ownVote?: { label: string; href: string } | null;
  bestMatch: {
    kind: string;
    title: string;
    subtitle: string;
    to: string;
    badge: string;
  } | null;
  groups: {
    places: Array<{ title: string; subtitle: string; to: string; badge: string }>;
    /** Charts, rules and pages that answer the search, best first. `from` is the page they are on. */
    answers?: Array<{ title: string; from: string; text: string; to: string }>;
    topics: Array<{ slug: string; name: string; title: string; shortDesc: string; sources: string; to: string }>;
    findings: FindingCardSummary[];
    questions: QuestionOverview[];
    measures: Array<{ key: string; title: string; subtitle: string; to: string; officialCode: string }>;
    datasets: Array<{ alias: string; title: string; layer: string; rows: number; description: string }>;
  };
  totalCount: number;
  liveRows?: import('./ddk-search-client.js').DdkLiveSearchPayload;
}
