/**
 * The nine topics, in the reader's words. Shared by the server and the client so that a topic has
 * one name everywhere. Nothing here depends on the data: numbers, years and counts are added by
 * the server from the live tables.
 */
export interface TopicMeta {
  slug: string;
  /** Menu name. */
  name: string;
  /** Heading, always the reader's own question. */
  title: string;
  shortDesc: string;
  /** Who keeps the records, finishing the sentence "From ...". */
  sources: string;
  /** The older question page this topic took over, if any. Its address leads here. */
  leadQuestion: string | null;
  /** Question pages that sit inside this topic and keep their own address. */
  narrower: string[];
  /** Catalog tags whose tables belong to this topic. */
  tableTags: string[];
  /** Tables that belong here although the catalog tags them for another subject. */
  extraTables: string[];
  whyItMatters: string[];
}

/** Set to false to take election results off the site. Nothing else depends on them. */
export const SHOW_ELECTION_RESULTS = true;
/** The one topic that shows election results, as background. */
export const ELECTION_RESULTS_TOPIC = 'votes';
/** Where readers can ask about their own vote or an office's numbers. */
export const ELECTION_OFFICE_LINK = {
  label: 'Find your election office',
  href: 'https://www.usa.gov/state-election-office',
};
/** What the box with those results says, on the page and in search. */
export const ELECTION_RESULTS_BOX = {
  title: 'How did people vote for president?',
  text: 'This site is about how elections are run, not who won. Results are here to help you read the other numbers. We never use them to pick or rank a finding.',
  names: ['election results', 'presidential results', 'who won', 'winner', 'Democrat', 'Republican'],
};
/** Set to true during an election cycle to surface live wait-time links across navigation and pages. The /wait-times route and API remain intact for direct inspection and pre-election testing. */
export const SHOW_LIVE_WAIT_TIMES = false;

export const TOPICS: TopicMeta[] = [
  {
    slug: 'mail-voting',
    name: 'Mail voting',
    title: 'Did mail ballots count?',
    shortDesc: 'Rejections and why, whether voters could fix a problem, and how long the mail took.',
    sources: 'the federal survey, state ballot files and the Postal Service',
    leadQuestion: 'mail',
    narrower: [],
    tableTags: ['mail-voting-usps'],
    extraTables: [
      'mail-lifecycle-funnel-7state',
      'mail-ballot-state-totals',
      'usps-rto-county-exposure-2026',
      'usps-spm-county-rollup',
      'me-absentee-panel-cohorts',
      'nv-washoe-mail-cure-transit',
    ],
    whyItMatters: [],
  },
  {
    slug: 'voter-rolls',
    name: 'Voter rolls',
    title: 'Who gets taken off the voter list?',
    shortDesc: 'Removals, sudden jumps, and states leaving ERIC, a group that shares voter list records.',
    sources: 'the federal survey, ERIC and state rules',
    leadQuestion: 'removals',
    narrower: [],
    tableTags: ['voter-rolls-eric'],
    extraTables: ['ut-nvra-panel-cohorts'],
    whyItMatters: [],
  },
  {
    slug: 'polling-places',
    name: 'Polling places and lines',
    title: 'Could people get to a polling place without a long wait?',
    shortDesc: 'How many polling places opened, how many voters each one served, drop boxes and wait times.',
    sources: 'the federal survey, a national voter survey and county feeds',
    leadQuestion: null,
    narrower: [],
    tableTags: ['polling-access-waits'],
    extraTables: ['silver-fl-evid-hourly-checkins'],
    whyItMatters: [
      'When a polling place closes, its voters go somewhere else. The places that stay open serve more people, and lines can grow.',
      'Fewer polling places is not always worse. Some counties moved to vote centers, where any voter in the county can go.',
    ],
  },
  {
    slug: 'machines',
    name: 'Machines and poll workers',
    title: 'Were there enough poll workers, and can the count be checked?',
    shortDesc: 'Voting equipment, machines with no paper record, staffing and audit laws.',
    sources: 'the federal survey, Verified Voting and state laws',
    leadQuestion: 'equipment',
    narrower: [],
    tableTags: ['voting-equipment-audits'],
    extraTables: [
      'verified-voting-dre-audit-2024-jurisdiction',
      'silver-ga-rla-audit-summary',
      'eac-notices-of-clarification',
      'eac-engineering-change-orders',
    ],
    whyItMatters: [],
  },
  {
    slug: 'votes',
    name: 'Votes cast and counted',
    title: 'How many people voted, and were their votes counted?',
    shortDesc: 'Turnout, provisional ballots, military and overseas ballots, and ballots with no countable vote.',
    sources: 'the federal survey, the Census and certified results',
    leadQuestion: null,
    narrower: ['provisional', 'uocava'],
    tableTags: ['turnout-benchmarks'],
    extraTables: [
      'silver-ces-state-year',
      'silver-openelections-county-summary',
      'silver-state-precinct-turnout-excel',
      'silver-tx-2024-vtd-county-summary',
      'federated-fec-election-summary',
    ],
    whyItMatters: [
      'Most ballots are counted without a problem. The ones that are not tend to come from provisional ballots and from voters far from home.',
      'Turnout shows how many eligible people took part. It does not show why others did not.',
    ],
  },
  {
    slug: 'money',
    name: 'Money',
    title: 'What do elections cost, and who gets paid?',
    shortDesc: 'Election spending per voter, payments to vendors, and private grants.',
    sources: 'county budgets, open checkbooks and grant records',
    leadQuestion: null,
    narrower: [],
    tableTags: ['election-finance-vendors'],
    extraTables: [
      'county-election-budgets-harmonized',
      'federated-irs-election-finance',
      'federated-fec-election-summary',
    ],
    whyItMatters: [
      'Local governments pay for most of what happens on Election Day: staff, machines, buildings and printing.',
      'No national record of election spending exists. We have budgets that can be compared from only some states, so this page covers part of the country.',
    ],
  },
  {
    slug: 'equal-access',
    name: 'Equal access',
    title: 'Could everyone vote as easily?',
    shortDesc: 'Voters with disabilities, tribal land, language help, and the local context behind them.',
    sources: 'the Census and language-assistance records',
    leadQuestion: null,
    narrower: [],
    tableTags: [],
    extraTables: [
      'disability-turnout-state',
      'mart-7-equity-disability-tribal-litigation',
      'vra-sec203',
      'mail-lifecycle-birdie-disparities-k11',
      'nc-mail-arrival-county-race-k11',
    ],
    whyItMatters: [
      'Two people in the same county can face very different trips to vote. A step, a form in one language or a long drive can stop one of them.',
      'A gap in turnout shows that something differs between groups. It does not show the cause.',
    ],
  },
  {
    slug: 'laws',
    name: 'Laws and courts',
    title: 'Which laws and court cases changed how people vote?',
    shortDesc: 'The rules in force on each election day, lawsuits, and Supreme Court emergency orders.',
    sources: 'state law and court records',
    leadQuestion: null,
    narrower: [],
    tableTags: ['election-laws-litigation'],
    extraTables: [
      'state-election-legislation',
      'federal-voting-judges-summary',
      'federated-fjc-judges',
      'federated-openstates-summary',
      'federal-election-authority-anchors',
    ],
    whyItMatters: [
      'States set most voting rules, so two neighbors across a state line can face different ones. Courts can change a rule weeks before a vote.',
      'A change near an odd number is a clue, not a cause.',
    ],
  },
  {
    slug: 'records',
    name: 'How complete the records are',
    title: 'How complete are the records?',
    shortDesc: 'A reporting score for every state and county, and where records disagree.',
    sources: 'the federal survey and its policy survey',
    leadQuestion: 'missing',
    narrower: [],
    tableTags: ['data-transparency'],
    extraTables: [
      'verified-voting-dre-audit-2024-jurisdiction',
      'federated-cisa-dotgov-coverage',
      'eac-eavs-2026-crosswalk',
    ],
    whyItMatters: [],
  },
];

export const TOPIC_BY_SLUG: Record<string, TopicMeta> = Object.fromEntries(TOPICS.map((t) => [t.slug, t]));

/** Tables about places rather than a topic: maps, place lists, precincts and districts. */
export const PLACE_TABLES = { slug: 'places', name: 'Maps and place lists' } as const;

/** Non-throwing variant of `topicOfQuestion` returning null for unknown slugs. */
export function safeTopicOfQuestion(questionSlug: string): TopicMeta | null {
  return TOPICS.find((t) => t.leadQuestion === questionSlug || t.narrower.includes(questionSlug)) ?? null;
}

export function topicOfQuestion(questionSlug: string): TopicMeta {
  const topic = safeTopicOfQuestion(questionSlug);
  if (!topic) throw new Error(`No topic holds the question "${questionSlug}"`);
  return topic;
}

/** Non-throwing variant of `questionPath` returning null for unknown slugs. */
export function safeQuestionPath(questionSlug: string): string | null {
  const topic = safeTopicOfQuestion(questionSlug);
  if (!topic) return null;
  return topic.leadQuestion === questionSlug ? `/topics/${topic.slug}` : `/questions/${questionSlug}`;
}

/** Where a question lives now: its topic's page if it leads the topic, or its own page inside it. */
export function questionPath(questionSlug: string): string {
  const path = safeQuestionPath(questionSlug);
  if (!path) throw new Error(`No topic holds the question "${questionSlug}"`);
  return path;
}

/** Which topics a catalog table belongs to. New tables land by their tags. */
export function topicsOfTable(alias: string, tags: string[]): string[] {
  const topics = TOPICS.filter(
    (t) => t.extraTables.includes(alias) || t.tableTags.some((tag) => tags.includes(tag)),
  ).map((t) => t.slug);
  return topics.length > 0 ? topics : [PLACE_TABLES.slug];
}

export type LayerKey = 'answers' | 'linked' | 'source' | 'unlabeled';

/** The catalog's layers in reader words, from ready-made to raw. */
export const LAYER_LABELS: Record<LayerKey, { name: string; plain: string }> = {
  answers: {
    name: 'Ready to use',
    plain: 'One table per topic, by state, county or district, with the sources already combined.',
  },
  linked: {
    name: 'Matched to places',
    plain: 'Each source lined up to the same states, counties and districts, plus scores and estimates.',
  },
  source: {
    name: 'As published',
    plain: 'Each dataset close to how its publisher released it, cleaned up but not combined.',
  },
  unlabeled: { name: 'Not labeled', plain: 'The catalog does not say how this table was made.' },
};

/** Curated plain-English groupings for high-value companion datasets alongside core survey tables. */
export interface CuratedThemeDef {
  slug: string;
  name: string;
  description: string;
  aliases: string[];
}

/** These public summaries can arrive in separate catalog releases. */
export const ELECTION_RECORD_TABLES = {
  marks: 'cvr-county-forensics-summary',
  methods: 'cvr-county-ballot-method-summary',
  results: 'enr-ballot-mode-county-summary',
  coverage: 'silver-election-data-coverage',
  comparison: 'stage-reconciliation-county',
} as const;

export const DATA_LIBRARY_THEMES: CuratedThemeDef[] = [
  {
    slug: 'laws-and-courts',
    name: 'Voting laws and court cases',
    description: 'The voting rules in force on each Election Day, election bills in the states, voting-rights lawsuits in federal courts, and emergency orders of the Supreme Court.',
    aliases: [
      'law-in-force-elections',
      'state-election-legislation',
      'federal-voting-judges-summary',
      'federated-fjc-judges',
      'federated-openstates-summary',
      'federal-election-authority-anchors',
      'covi-raw-statutory-1996-2024',
      'courtlistener-purcell-citations',
      'scotus-shadow-docket-elections',
      'law-in-force-events',
      'verified-voting-audit-recount-laws',
      'jansa-dori-2004-2024',
    ],
  },
  {
    slug: 'voter-rolls-eric',
    name: 'Voter lists',
    description: 'How many voters were taken off the lists, and why. What changed after states left ERIC, a group that shares voter list records. Places with unusually many changes, a test of mailings inviting people to register, and split 2024 survey series put back together.',
    aliases: [
      'eric-exit-multistate-panel-2009-2026',
      'sentinel-churn-anomaly-scores',
      'sentinel-voter-churn-k11',
      'ut-nvra-panel-cohorts',
      'mcdonald-eric-ebu-rct-summary',
      'mart-3-list-maintenance-policy',
      'continuity-series-state',
    ],
  },
  {
    slug: 'mail-and-usps',
    name: 'Mail ballots and the Postal Service',
    description: 'How much of the mail arrives on time in each county, which counties sit far from a mail plant where pickup can be later, and what happened to mail ballots in states that publish their own records: returned, late, rejected or fixed. Also how many ballots from the military and abroad were rejected since 2008.',
    aliases: [
      'overseas-ballots-state',
      'usps-rto-county-exposure-2026',
      'usps-spm-county-rollup',
      'usps-district-tail-variance-fy21-fy26',
      'mail-lifecycle-funnel-7state',
      'mail-ballot-state-totals',
      'mail-lifecycle-birdie-disparities-k11',
      'me-absentee-panel-cohorts',
      'nv-washoe-mail-cure-transit',
      'tx-sb1-mail-rejections-county',
      'wa-signature-late-rejections',
      'nc-mail-arrival-county-race-k11',
    ],
  },
  {
    slug: 'machines-and-audits',
    name: 'Voting machines and audits',
    description: 'What people vote on in each place, where votes leave no paper record, each state’s laws on audits and recounts, blank or over-marked ballots by voting method, and how often ballot scanners jammed in Rhode Island in 2018.',
    aliases: [
      'voting-methods-state',
      'verified-voting-dre-audit-2024-jurisdiction',
      'verified-voting-dre-audit-2024-state',
      'verified-voting-2024',
      'verified-voting-audit-recount-laws',
      'mart-5-tech-audits-certification',
      'silver-ga-rla-audit-summary',
      'eac-notices-of-clarification',
      'eac-engineering-change-orders',
      'ri-2018-ds200-scanner-calibration',
      ELECTION_RECORD_TABLES.marks,
      ELECTION_RECORD_TABLES.methods,
    ],
  },
  {
    slug: 'funding-and-waits',
    name: 'Budgets, grants and waiting times',
    description: 'What counties spend on elections, grants from four private foundations, what governments pay election companies, and polling-place check-ins and estimated wait times.',
    aliases: [
      'county-election-budgets-harmonized',
      'irs-990-funder-filings-summary',
      'irs-990-election-grants-2021-2025',
      'federated-irs-election-finance',
      'federated-fec-election-summary',
      'election-vendor-checkbooks',
      'chen-2016-county-wait-times',
      'polling-wait-times-mrp-county',
      'tenex-hourly-checkins-2024-2026',
      'silver-fl-evid-hourly-checkins',
      'nc-2020-2026-early-vote-site-daily',
    ],
  },
  {
    slug: 'reporting-and-core',
    name: 'The federal survey, errors and election records',
    description: 'The federal election survey, how fully offices answered it, conflicts, unusual numbers, changes, and office comments. Also archived election records and results, checks comparing reported votes with ballots, and how well ZIP codes fit congressional districts.',
    aliases: [
      'transparency-scorecard-state',
      'transparency-scorecard-jurisdiction',
      'transparency-trend-state',
      'federated-cisa-dotgov-coverage',
      'cd-zcta-manski-bounds',
      'eac-eavs-2026-crosswalk',
      'silver-ces-state-year',
      'silver-openelections-county-summary',
      'silver-state-precinct-turnout-excel',
      'silver-tx-2024-vtd-county-summary',
      'silver-geojson-precinct-coverage',
      'timeseries',
      'policy-survey',
      'survey-inconsistent-numbers',
      'survey-changed-values',
      'survey-unanswered-numbers',
      'survey-answer-codes',
      'survey-unusual-numbers',
      'survey-office-comments',
      ELECTION_RECORD_TABLES.results,
      ELECTION_RECORD_TABLES.coverage,
      ELECTION_RECORD_TABLES.comparison,
    ],
  },
];

/** Curated companion tables surfaced contextually on each topic page. */
export const TOPIC_COMPANION_TABLES: Record<string, string[]> = {
  'mail-voting': [
    'usps-rto-county-exposure-2026',
    'usps-spm-county-rollup',
    'usps-district-tail-variance-fy21-fy26',
    'mail-lifecycle-funnel-7state',
    'mail-lifecycle-birdie-disparities-k11',
    'me-absentee-panel-cohorts',
    'nv-washoe-mail-cure-transit',
    'tx-sb1-mail-rejections-county',
    'wa-signature-late-rejections',
    'nc-mail-arrival-county-race-k11',
  ],
  'voter-rolls': [
    'eric-exit-multistate-panel-2009-2026',
    'sentinel-churn-anomaly-scores',
    'sentinel-voter-churn-k11',
    'ut-nvra-panel-cohorts',
    'mcdonald-eric-ebu-rct-summary',
  ],
  'polling-places': [
    'chen-2016-county-wait-times',
    'polling-wait-times-mrp-county',
    'tenex-hourly-checkins-2024-2026',
    'silver-fl-evid-hourly-checkins',
    'nc-2020-2026-early-vote-site-daily',
  ],
  machines: [
    'verified-voting-dre-audit-2024-jurisdiction',
    'voting-methods-state',
    'verified-voting-dre-audit-2024-state',
    'verified-voting-audit-recount-laws',
    'silver-ga-rla-audit-summary',
    'eac-notices-of-clarification',
    'eac-engineering-change-orders',
    'ri-2018-ds200-scanner-calibration',
    ELECTION_RECORD_TABLES.marks,
    ELECTION_RECORD_TABLES.coverage,
  ],
  votes: [
    'mart-1-turnout-residual-votes',
    'state-turnout',
    'overseas-ballots-state',
    ELECTION_RECORD_TABLES.marks,
    ELECTION_RECORD_TABLES.methods,
    ELECTION_RECORD_TABLES.results,
    ELECTION_RECORD_TABLES.comparison,
    'mart-8-cd-rollups-cvr-forensics',
    'cd-zcta-manski-bounds',
    'mart-9-vcu-jurisdictions',
    'silver-ces-state-year',
    'silver-openelections-county-summary',
    'silver-state-precinct-turnout-excel',
    'silver-tx-2024-vtd-county-summary',
    'federated-fec-election-summary',
    'state-cvap-1yr',
    'county-cvap-5yr',
  ],
  money: [
    'county-election-budgets-harmonized',
    'irs-990-funder-filings-summary',
    'irs-990-election-grants-2021-2025',
    'federated-irs-election-finance',
    'federated-fec-election-summary',
    'election-vendor-checkbooks',
    'dataverse-ritter-tolbert-cea-index',
  ],
  'equal-access': [
    'disability-turnout-state',
    'mail-lifecycle-birdie-disparities-k11',
    'vra-sec203',
    'mart-7-equity-disability-tribal-litigation',
    'nc-mail-arrival-county-race-k11',
  ],
  laws: [
    'law-in-force-elections',
    'state-election-legislation',
    'federal-voting-judges-summary',
    'federated-fjc-judges',
    'federated-openstates-summary',
    'federal-election-authority-anchors',
    'covi-raw-statutory-1996-2024',
    'courtlistener-purcell-citations',
    'verified-voting-audit-recount-laws',
    'jansa-dori-2004-2024',
    'policy-survey',
  ],
  records: [
    'transparency-scorecard-state',
    'transparency-scorecard-jurisdiction',
    'federated-cisa-dotgov-coverage',
    'eac-eavs-2026-crosswalk',
    'silver-geojson-precinct-coverage',
    ELECTION_RECORD_TABLES.coverage,
    ELECTION_RECORD_TABLES.comparison,
    'verified-voting-dre-audit-2024-jurisdiction',
    'verified-voting-dre-audit-2024-state',
    'policy-survey',
    'eavs-geo-bridge',
  ],
};

/** Companion tables shown on the live/past wait times page. */
export const WAIT_TIME_COMPANION_TABLES = [
  'polling-wait-times-mrp-county',
  'chen-2016-county-wait-times',
  'tenex-hourly-checkins-2024-2026',
  'silver-fl-evid-hourly-checkins',
  'nc-2020-2026-early-vote-site-daily',
];

export const TERRITORIES = ['AS', 'GU', 'MP', 'PR', 'VI'];
const NON_PR_TERRITORIES = ['AS', 'GU', 'MP', 'VI'];

// The catalog describes these tables by state count. Only their rows identify the actual places.
const ELECTION_RECORD_COMPANIONS = Object.values(ELECTION_RECORD_TABLES).map((alias) => ({
  alias, excludeStates: TERRITORIES, checkCoverage: true,
}));
export type CompanionCoverage = ReadonlyMap<string, ReadonlySet<string>>;

export interface CompanionCoverageSpec {
  readonly alias: string;
  readonly columns: readonly string[];
  readonly stateColumn: string;
  readonly countyColumn: string | null;
}

interface ScopedCompanion {
  alias: string;
  checkCoverage?: boolean;
  /** Override when the source Parquet uses a non-default state column name (e.g., lowercase `state_abbr`). */
  stateColumn?: string;
  /** Set null for state-only coverage tables without `county_fips_2022`. */
  countyColumn?: string | null;
  /** When set, show only for these states so narrow panels never appear under unrelated states. */
  states?: string[];
  /** When set, omit for jurisdictions missing from the table (e.g., D.C. or territories). */
  excludeStates?: string[];
  /** When set for a state, restrict county-level display strictly to these 5-digit county FIPS codes. */
  countiesByState?: Record<string, string[]>;
}

const STATE_SCOPED_COMPANIONS: ScopedCompanion[] = [
  { alias: 'transparency-scorecard-state' },
  ...ELECTION_RECORD_COMPANIONS,
  { alias: 'verified-voting-dre-audit-2024-state' },
  { alias: 'law-in-force-elections', excludeStates: TERRITORIES },
  { alias: 'state-election-legislation', excludeStates: TERRITORIES },
  { alias: 'disability-turnout-state', excludeStates: TERRITORIES },
  { alias: 'state-turnout', excludeStates: TERRITORIES },
  { alias: 'voting-methods-state' },
  { alias: 'overseas-ballots-state' },
  { alias: 'federal-voting-judges-summary', excludeStates: NON_PR_TERRITORIES },
  { alias: 'federated-openstates-summary', excludeStates: NON_PR_TERRITORIES },
  { alias: 'cd-zcta-manski-bounds', excludeStates: NON_PR_TERRITORIES },
  { alias: 'federated-cisa-dotgov-coverage', checkCoverage: true },
  { alias: 'silver-ces-state-year', excludeStates: TERRITORIES },
  { alias: 'silver-openelections-county-summary', excludeStates: TERRITORIES, checkCoverage: true, countyColumn: null },
  { alias: 'covi-raw-statutory-1996-2024', excludeStates: ['DC', ...TERRITORIES] },
  { alias: 'courtlistener-purcell-citations', excludeStates: ['AS'] },
  { alias: 'verified-voting-audit-recount-laws', excludeStates: ['AS', 'GU', 'MP', 'PR'] },
  { alias: 'eric-exit-multistate-panel-2009-2026', states: ['CO', 'FL', 'MD', 'VA'] },
  { alias: 'mail-lifecycle-birdie-disparities-k11', states: ['FL', 'NC', 'SC'] },
  { alias: 'sentinel-voter-churn-k11', states: ['NC', 'NV'] },
  { alias: 'me-absentee-panel-cohorts', states: ['ME'] },
  { alias: 'ut-nvra-panel-cohorts', states: ['UT'] },
  { alias: 'nv-washoe-mail-cure-transit', states: ['NV'] },
  { alias: 'silver-fl-evid-hourly-checkins', states: ['FL'], checkCoverage: true, stateColumn: 'state_abbr' },
  { alias: 'silver-ga-rla-audit-summary', states: ['GA'] },
  { alias: 'silver-tx-2024-vtd-county-summary', states: ['TX'] },
  { alias: 'silver-state-precinct-turnout-excel', states: ['CA', 'CO', 'ID', 'WI'], checkCoverage: true },
  { alias: 'nc-mail-arrival-county-race-k11', states: ['NC'] },
  { alias: 'tx-sb1-mail-rejections-county', states: ['TX'] },
  { alias: 'wa-signature-late-rejections', states: ['WA'] },
  { alias: 'wi-md-or-az-mail-returns-2024-2026', states: ['AZ', 'MD', 'OR', 'WI'] },
  { alias: 'mcdonald-eric-ebu-rct-summary', states: ['NV', 'PA'] },
  { alias: 'ri-2018-ds200-scanner-calibration', states: ['RI'] },
];

const COUNTY_SCOPED_COMPANIONS: ScopedCompanion[] = [
  { alias: 'usps-rto-county-exposure-2026' },
  { alias: 'usps-spm-county-rollup' },
  { alias: 'verified-voting-dre-audit-2024-jurisdiction' },
  { alias: 'transparency-scorecard-jurisdiction' },
  { alias: 'federated-cisa-dotgov-coverage', checkCoverage: true },
  ...ELECTION_RECORD_COMPANIONS,
  { alias: 'polling-wait-times-mrp-county', excludeStates: TERRITORIES },
  {
    alias: 'county-election-budgets-harmonized',
    excludeStates: ['AK', 'DC', 'DE', 'MA', 'ME', 'NH', 'RI', 'VT', ...TERRITORIES],
  },
  {
    alias: 'chen-2016-county-wait-times',
    excludeStates: ['AK', 'CO', 'HI', 'OR', 'WA', ...TERRITORIES],
  },
  // VA rows in the ERIC panel are statewide only (county_fips_2022 = NULL).
  { alias: 'eric-exit-multistate-panel-2009-2026', states: ['CO', 'FL', 'MD'] },
  { alias: 'mail-lifecycle-birdie-disparities-k11', states: ['FL', 'NC', 'SC'] },
  { alias: 'me-absentee-panel-cohorts', states: ['ME'] },
  { alias: 'ut-nvra-panel-cohorts', states: ['UT'] },
  // Live Washoe County mail cure/transit/UOCAVA table covers Washoe County (32031) only.
  { alias: 'nv-washoe-mail-cure-transit', states: ['NV'], countiesByState: { NV: ['32031'] } },
  // Live EViD hourly check-in table covers 12 Florida counties; coverage check prevents leaking to uncovered FL counties.
  { alias: 'silver-fl-evid-hourly-checkins', states: ['FL'], checkCoverage: true, stateColumn: 'state_abbr' },
  { alias: 'silver-ga-rla-audit-summary', states: ['GA'] },
  { alias: 'silver-tx-2024-vtd-county-summary', states: ['TX'] },
  // Covers CO, WI, ID, and El Dorado County CA (06017); coverage check prevents leaking to uncovered CA counties.
  { alias: 'silver-state-precinct-turnout-excel', states: ['CA', 'CO', 'ID', 'WI'], checkCoverage: true },
  { alias: 'nc-mail-arrival-county-race-k11', states: ['NC'] },
  { alias: 'tx-sb1-mail-rejections-county', states: ['TX'] },
  { alias: 'wa-signature-late-rejections', states: ['WA'] },
  // Live Parquet covers all 100 NC counties, but only Washoe County (32031) in NV.
  { alias: 'sentinel-voter-churn-k11', states: ['NC', 'NV'], countiesByState: { NV: ['32031'] } },
];

/** Deduplicated place-coverage specs for every companion table marked `checkCoverage: true`. */
export const COMPANION_COVERAGE_SPECS: readonly CompanionCoverageSpec[] = (() => {
  const seen = new Map<string, CompanionCoverageSpec>();
  for (const entry of [...STATE_SCOPED_COMPANIONS, ...COUNTY_SCOPED_COMPANIONS]) {
    if (!entry.checkCoverage || seen.has(entry.alias)) continue;
    const stateColumn = entry.stateColumn ?? 'State_Abbr';
    const countyColumn = entry.countyColumn === undefined ? 'county_fips_2022' : entry.countyColumn;
    const columns = countyColumn ? [stateColumn, countyColumn] : [stateColumn];
    seen.set(entry.alias, { alias: entry.alias, columns, stateColumn, countyColumn });
  }
  return [...seen.values()];
})();

function matchingAliases(list: ScopedCompanion[], stateAbbr: string, countyFips?: string, coverage?: CompanionCoverage): string[] {
  const abbr = stateAbbr.toUpperCase();
  const normalizedFips = countyFips ? countyFips.padStart(5, '0') : undefined;
  const place = normalizedFips ? `${abbr}:${normalizedFips}` : abbr;
  return list
    .filter((entry) => {
      if (entry.checkCoverage && coverage && !coverage.get(entry.alias)?.has(place)) return false;
      if (entry.states && !entry.states.includes(abbr)) return false;
      if (entry.excludeStates && entry.excludeStates.includes(abbr)) return false;
      const allowedCounties = entry.countiesByState?.[abbr];
      if (allowedCounties && (!normalizedFips || !allowedCounties.includes(normalizedFips))) return false;
      return true;
    })
    .map((entry) => entry.alias);
}

/** Without a loaded catalog, callers can enumerate candidates for configuration checks. */
export const companionAliasesForState = (stateAbbr: string, coverage?: CompanionCoverage): string[] =>
  matchingAliases(STATE_SCOPED_COMPANIONS, stateAbbr, undefined, coverage);
export const companionAliasesForCounty = (stateAbbr: string, countyFips?: string, coverage?: CompanionCoverage): string[] =>
  matchingAliases(COUNTY_SCOPED_COMPANIONS, stateAbbr, countyFips, coverage);

/** District-level companion tables (Manski ZCTA bounds + CD rollups), fail-closed on uncovered territories. */
export function companionAliasesForDistrict(stateAbbr: string, _code: string): string[] {
  const abbr = stateAbbr.toUpperCase();
  if (NON_PR_TERRITORIES.includes(abbr)) return [];
  if (abbr === 'PR') return ['cd-zcta-manski-bounds'];
  return ['cd-zcta-manski-bounds', 'mart-8-cd-rollups-cvr-forensics'];
}
