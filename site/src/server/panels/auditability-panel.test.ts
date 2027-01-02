import assert from 'node:assert/strict';
import test from 'node:test';
import { buildCoreStoreFromTables, type CoreStoreTableInputs } from '../data-service.js';
import { clearDdkCacheForTest, configureDdkClientForTest, validateParquetColumns } from '../ddk-client.js';
import {
  AUDIT_LAWS_COLUMNS,
  AUDIT_LAWS_OPTIONAL_COLUMNS,
  auditabilityPanels,
  type OptionalPanelLoader,
} from './auditability-panel.js';

const DIM_STATES = [
  { State_Abbr: 'AR', state_full: 'Arkansas', state_fips: '05', is_territory: false },
  { State_Abbr: 'CA', state_full: 'California', state_fips: '06', is_territory: false },
  { State_Abbr: 'CO', state_full: 'Colorado', state_fips: '08', is_territory: false },
  { State_Abbr: 'DC', state_full: 'District of Columbia', state_fips: '11', is_territory: false },
  { State_Abbr: 'LA', state_full: 'Louisiana', state_fips: '22', is_territory: false },
  { State_Abbr: 'NC', state_full: 'North Carolina', state_fips: '37', is_territory: false },
  { State_Abbr: 'NE', state_full: 'Nebraska', state_fips: '31', is_territory: false },
  { State_Abbr: 'NV', state_full: 'Nevada', state_fips: '32', is_territory: false },
  { State_Abbr: 'OK', state_full: 'Oklahoma', state_fips: '40', is_territory: false },
  { State_Abbr: 'PA', state_full: 'Pennsylvania', state_fips: '42', is_territory: false },
  { State_Abbr: 'PR', state_full: 'Puerto Rico', state_fips: '72', is_territory: true },
  { State_Abbr: 'RI', state_full: 'Rhode Island', state_fips: '44', is_territory: false },
  { State_Abbr: 'TX', state_full: 'Texas', state_fips: '48', is_territory: false },
];

const makeStore = (inputs: Partial<CoreStoreTableInputs> = {}, tableAliases: string[] = []) => {
  const base = buildCoreStoreFromTables({ dimStates: DIM_STATES, ...inputs });
  const tableMap = new Map(tableAliases.map((a) => [a, { url: '', rows: 0, sizeBytes: 0, sha256: null }]));
  return { ...base, catalog: { ...base.catalog, tableMap }, equipmentYear: 2024 };
};

const FORBIDDEN = /\b(HMPB|BMD|DRE|RLA|CVR|EAVS|NaN|undefined)\b|No years|\bnull\b/;
const assertPlainPanel = (panel: Awaited<ReturnType<typeof auditabilityPanels>>[number]) => {
  const blob = JSON.stringify(panel);
  assert.doesNotMatch(blob, FORBIDDEN);
  assert.doesNotMatch(blob, /"sort":null/);
};

const makeLoader = (tables: Record<string, Record<string, unknown>[]>): OptionalPanelLoader =>
  async (name) => tables[name] ?? [];

test('audit laws column projection validates against both 6-column native DDK and 31-column legacy schemas', () => {
  const nativeDdk = [
    'State_Abbr', 'audit_statute_required_flag', 'rla_authorized_or_required_flag',
    'recount_automatic_close_margin_flag', 'recount_candidate_initiated_flag', 'recount_voter_initiated_flag',
  ];
  const legacy31 = [
    ...nativeDdk, 'traditional_audit_flag', 'audit_binding_flag', 'audit_law_modified_date',
    'jurisdiction_name', 'has_audit_law_record',
  ];
  const opts = { optionalColumns: [...AUDIT_LAWS_OPTIONAL_COLUMNS] };
  assert.deepEqual(
    validateParquetColumns('verified-voting-audit-recount-laws', nativeDdk, [...AUDIT_LAWS_COLUMNS], opts),
    ['State_Abbr', 'audit_statute_required_flag', 'rla_authorized_or_required_flag'],
  );
  assert.deepEqual(
    validateParquetColumns('verified-voting-audit-recount-laws', legacy31, [...AUDIT_LAWS_COLUMNS], opts),
    [...AUDIT_LAWS_COLUMNS],
  );
});

test('audit laws panel handles exact categories, null binding honesty, D.C. update note, and KPI reconciliation', async () => {
  const store = makeStore({
    mart5: [
      { Year: 2024, State_Abbr: 'CO', vv_audit_main_code: 'ARLA', vv_audit_main_text: 'Risk-Limiting Audit', vv_audit_is_binding: true },
      { Year: 2024, State_Abbr: 'PA', vv_audit_main_code: 'ARLA', vv_audit_main_text: 'Risk-Limiting Audit', vv_audit_is_binding: false },
      { Year: 2024, State_Abbr: 'NV', vv_audit_main_code: 'ARLA', vv_audit_main_text: 'Risk-Limiting Audit', vv_audit_is_binding: null },
      { Year: 2024, State_Abbr: 'DC', vv_audit_main_code: 'APEA', vv_audit_main_text: 'Post-Election Audit', vv_audit_is_binding: true },
      { Year: 2024, State_Abbr: 'NC', vv_audit_main_code: 'APEA', vv_audit_main_text: 'Post-Election Audit', vv_audit_is_binding: true },
      { Year: 2024, State_Abbr: 'TX', vv_audit_main_code: 'AODP', vv_audit_main_text: 'Optional, Discretionary, or Partial', vv_audit_is_binding: false },
      { Year: 2024, State_Abbr: 'LA', vv_audit_main_code: 'ANON', vv_audit_main_text: 'No Post-Election Audit Law', vv_audit_is_binding: false },
      { Year: 2024, State_Abbr: 'PR', vv_audit_main_code: 'ANON', vv_audit_main_text: 'No Post-Election Audit Law', vv_audit_is_binding: false },
    ],
  }, ['verified-voting-audit-recount-laws']);
  const loader = makeLoader({
    'verified-voting-audit-recount-laws': [
      { State_Abbr: 'LA', audit_statute_required_flag: true, audit_law_modified_date: '2024-10-30' },
      { State_Abbr: 'PA', audit_statute_required_flag: true, audit_law_modified_date: '2025-10-31' },
      { State_Abbr: 'DC', audit_statute_required_flag: true, audit_law_modified_date: '2025-11-01' },
      { State_Abbr: 'PR', audit_statute_required_flag: false, audit_law_modified_date: '2026-01-01' },
    ],
  });

  const panels = await auditabilityPanels(store, loader);
  const laws = panels.find((p) => p.id === 'post-election-audit-laws');
  assert.ok(laws);
  assertPlainPanel(laws);
  assert.match(laws.text, /6 states and D\.C\./);
  assert.match(laws.text, /can change the official result in 2 states and D\.C\./);
  assert.doesNotMatch(laws.text, /\.\./);
  assert.match(laws.note ?? '', /Nevada and Pennsylvania \(not listed as able to change the result\)/);
  assert.match(laws.note ?? '', /Pennsylvania.*state directive/);
  assert.match(laws.note ?? '', /Louisiana’s 2022 audit law/);
  assert.match(laws.note ?? '', /changed its pages on 1 state and D\.C\. since 2024\./);
  assert.match(laws.note ?? '', /each state is in one group only/);
  assert.equal(laws.link?.to, '/data/verified-voting-audit-recount-laws');

  // When verified-voting-audit-recount-laws is absent from catalog tableMap, link falls back safely.
  const fallbackLaws = (await auditabilityPanels(makeStore({
    mart5: [{ Year: 2024, State_Abbr: 'CO', vv_audit_main_code: 'ARLA', vv_audit_main_text: 'Risk-Limiting Audit', vv_audit_is_binding: true }],
  }), loader)).find((p) => p.id === 'post-election-audit-laws');
  assert.equal(fallbackLaws?.link?.to, '/data/mart-5-tech-audits-certification');
});

test('overlapping statute flags fallback refuses to fabricate mutually exclusive totals', async () => {
  const store = makeStore({ mart5: [] });
  const loader = makeLoader({
    'verified-voting-audit-recount-laws': [
      { State_Abbr: 'CA', audit_statute_required_flag: true, rla_authorized_or_required_flag: true, traditional_audit_flag: true },
      { State_Abbr: 'NE', audit_statute_required_flag: false, rla_authorized_or_required_flag: false, traditional_audit_flag: false },
    ],
  });
  const laws = (await auditabilityPanels(store, loader)).find((p) => p.id === 'post-election-audit-laws');
  assert.ok(laws);
  assertPlainPanel(laws);
  assert.match(laws.note ?? '', /flags overlap/i);
  assert.equal(laws.link?.to, '/data/mart-5-tech-audits-certification');
});

test('execution panel separates standalone vs hybrid paperless machines and keeps variance kinds distinct', async () => {
  const store = makeStore({
    mart5: [
      { Year: 2024, State_Abbr: 'LA', vv_audit_main_code: 'ANON', vv_audit_main_text: 'No Post-Election Audit Law', vv_audit_is_binding: false },
      { Year: 2024, State_Abbr: 'TX', vv_audit_main_code: 'AODP', vv_audit_main_text: 'Optional, Discretionary, or Partial', vv_audit_is_binding: false },
      { Year: 2024, State_Abbr: 'AR', vv_audit_main_code: 'APEA', vv_audit_main_text: 'Post-Election Audit', vv_audit_is_binding: false },
      {
        Year: 2024, State_Abbr: 'NC', vv_audit_main_code: 'APEA', vv_audit_main_text: 'Post-Election Audit', vv_audit_is_binding: true,
        has_state_rla_audit_data: true, state_rla_contests_audited: 1, state_rla_batches_or_precincts_audited: 200,
        state_rla_tally_abs_variance: 75,
      },
      {
        Year: 2024, State_Abbr: 'RI', vv_audit_main_code: 'ARLA', vv_audit_main_text: 'Risk-Limiting Audit', vv_audit_is_binding: true,
        has_state_rla_audit_data: true, state_rla_contests_audited: 1, state_rla_batches_or_precincts_audited: 21,
        state_rla_margin_abs_variance: 25,
      },
      {
        Year: 2024, State_Abbr: 'CO', vv_audit_main_code: 'ARLA', vv_audit_main_text: 'Risk-Limiting Audit', vv_audit_is_binding: true,
        silver_official_audit_pdf_count: 63,
      },
      {
        Year: 2024, State_Abbr: 'NV', vv_audit_main_code: 'ARLA', vv_audit_main_text: 'Risk-Limiting Audit', vv_audit_is_binding: false,
        has_state_rla_audit_data: true, state_rla_contests_audited: 1, state_rla_batches_or_precincts_audited: 10,
        state_rla_tally_abs_variance: 0,
      },
    ],
    vvDreAudit: [
      { Year: 2024, State_Abbr: 'LA', verifier_standalone_paperless_dre_count: 64, verifier_hybrid_paperless_dre_count: 0, eavs_only_paperless_dre: 0, comparable_jurisdictions: 64, overall_agreement_rate: 1 },
      { Year: 2024, State_Abbr: 'TX', verifier_standalone_paperless_dre_count: 17, verifier_hybrid_paperless_dre_count: 0, eavs_only_paperless_dre: 1, comparable_jurisdictions: 254, overall_agreement_rate: 0.98 },
      { Year: 2024, State_Abbr: 'AR', verifier_standalone_paperless_dre_count: 0, verifier_hybrid_paperless_dre_count: 0, eavs_only_paperless_dre: 2, comparable_jurisdictions: 75, overall_agreement_rate: 0.97 },
      { Year: 2024, State_Abbr: 'OK', verifier_standalone_paperless_dre_count: 0, verifier_hybrid_paperless_dre_count: 77, eavs_only_paperless_dre: 0, comparable_jurisdictions: 77, overall_agreement_rate: 1 },
    ],
    vvInventory: [
      ...Array.from({ length: 64 }, (_, i) => ({
        State_Abbr: 'LA', fips_10_digit: `22${String(i * 2 + 1).padStart(3, '0')}00000`,
        verifier_ed_marking_method: 'DREs without VVPAT for all voters', verifier_has_paperless_dre: true,
      })),
      ...Array.from({ length: 3 }, (_, i) => ({
        State_Abbr: 'TX', fips_10_digit: `48${String(i * 2 + 1).padStart(3, '0')}00000`,
        verifier_ed_marking_method: 'DREs without VVPAT for all voters', verifier_has_paperless_dre: true,
      })),
      ...Array.from({ length: 14 }, (_, i) => ({
        State_Abbr: 'TX', fips_10_digit: `48${String((i + 10) * 2 + 1).padStart(3, '0')}00000`,
        verifier_ed_marking_method: 'Ballot Marking Devices for all voters', verifier_has_paperless_dre: true,
      })),
    ],
  });
  const panel = (await auditabilityPanels(store, makeLoader({}))).find((p) => p.id === 'audit-checks-and-paperless');
  assert.ok(panel?.table);
  assertPlainPanel(panel);

  const byState = new Map(panel.table.rows.map((r) => [r[0]!.text, r]));
  assert.deepEqual([...byState.keys()], ['Louisiana', 'Texas', 'Arkansas', 'North Carolina', 'Rhode Island', 'Nevada', 'Colorado']);
  assert.equal(byState.get('Oklahoma'), undefined);
  assert.equal(byState.get('Louisiana')?.[1]?.text, 'No law about a check');
  assert.equal(byState.get('Louisiana')?.[2]?.text, '64');
  assert.equal(byState.get('Louisiana')?.[2]?.sort, 64);
  assert.equal(byState.get('Louisiana')?.[3]?.missing, true);
  assert.equal(byState.get('Texas')?.[2]?.text, '3, and 14 only for voters with a disability (1 more only in the federal survey)');
  assert.equal(byState.get('Texas')?.[2]?.sort, 3);
  assert.equal(byState.get('Arkansas')?.[2]?.text, '0 in Verified Voting (2 only in the federal survey)');
  assert.equal(byState.get('North Carolina')?.[4]?.text, '75 votes');
  assert.equal(byState.get('North Carolina')?.[4]?.sort, undefined);
  assert.equal(byState.get('Rhode Island')?.[4]?.text, '25 votes in the winning margin');
  assert.equal(byState.get('Nevada')?.[4]?.text, 'None');
  assert.equal(byState.get('Colorado')?.[3]?.text, '63 official reports in our archive');
  assert.equal(byState.get('Colorado')?.[4]?.missing, true);
  assert.match(panel.text, /In 2024, voting in person left no paper record in 67 election offices of Louisiana and Texas\./);
  assert.match(panel.text, /whose checks of the 2024 count are in our data: Colorado, Nevada, North Carolina and Rhode Island\./);
  assert.match(panel.note ?? '', /doesn’t mean that nobody checked/);
  assert.match(panel.note ?? '', /Not counted here: Oklahoma \(77 offices\)/);

  // Ordering must rank higher forAll above higher standalone-only counts (5 forAll/5 standalone ranks above 3 forAll/17 standalone).
  const orderStore = makeStore({
    vvDreAudit: [
      { Year: 2024, State_Abbr: 'AR', verifier_standalone_paperless_dre_count: 5, verifier_hybrid_paperless_dre_count: 0, eavs_only_paperless_dre: 0, comparable_jurisdictions: 75, overall_agreement_rate: 1 },
      { Year: 2024, State_Abbr: 'TX', verifier_standalone_paperless_dre_count: 17, verifier_hybrid_paperless_dre_count: 0, eavs_only_paperless_dre: 0, comparable_jurisdictions: 254, overall_agreement_rate: 1 },
    ],
    vvInventory: [
      ...Array.from({ length: 5 }, (_, i) => ({
        State_Abbr: 'AR', fips_10_digit: `05${String(i * 2 + 1).padStart(3, '0')}00000`,
        verifier_ed_marking_method: 'DREs without VVPAT for all voters',
      })),
      ...Array.from({ length: 3 }, (_, i) => ({
        State_Abbr: 'TX', fips_10_digit: `48${String(i * 2 + 1).padStart(3, '0')}00000`,
        verifier_ed_marking_method: 'DREs without VVPAT for all voters',
      })),
      ...Array.from({ length: 14 }, (_, i) => ({
        State_Abbr: 'TX', fips_10_digit: `48${String((i + 10) * 2 + 1).padStart(3, '0')}00000`,
        verifier_ed_marking_method: 'Ballot Marking Devices for all voters', verifier_has_paperless_dre: true,
      })),
    ],
  });
  const orderPanel = (await auditabilityPanels(orderStore, makeLoader({}))).find((p) => p.id === 'audit-checks-and-paperless');
  assert.deepEqual(orderPanel?.table?.rows.map((r) => [r[0]!.text, r[2]!.sort]), [['Arkansas', 5], ['Texas', 3]]);
});

test('Georgia panel prefers complete statewide over partial counties, keeps county-only rows, and guards partial net_diff (V5-11-M4)', async () => {
  const store = makeStore({ mart5: [] });
  const extraContests = Array.from({ length: 10 }, (_, i) => ({
    Year: 2024, State_Abbr: 'GA', geo_code: 'STATE:GA', county_fips_2022: null, report_scope: 'statewide',
    contest_name: `Race ${i + 1}`, n_batches: 1, sum_original: 100 - i, sum_audit: 100 - i, abs_diff: 0, net_diff: 0,
  }));
  const loader = makeLoader({
    'silver-ga-rla-audit-summary': [
      // Partial county rows (2 counties, 800 votes) alongside complete statewide (9,999 votes) MUST prefer statewide.
      { Year: 2024, State_Abbr: 'GA', geo_code: 'STATE:GA', county_fips_2022: null, report_scope: 'statewide', contest_name: 'President', n_batches: 159, sum_original: 9999, sum_audit: 9999, abs_diff: 0, net_diff: 0, ballots_cast_original: 10000, ballots_cast_audit: 10000 },
      { Year: 2024, State_Abbr: 'GA', geo_code: '13121', county_fips_2022: '13121', report_scope: 'county', contest_name: 'President', n_batches: 3, sum_original: 500, sum_audit: 500, abs_diff: 0, net_diff: 0, ballots_cast_original: 505, ballots_cast_audit: 505 },
      { Year: 2024, State_Abbr: 'GA', geo_code: '13089', county_fips_2022: '13089', report_scope: 'county', contest_name: 'President', n_batches: 2, sum_original: 300, sum_audit: 300, abs_diff: 0, net_diff: null },
      // County-only contest (no statewide row) aggregates county rows and flags missing net_diff honestly.
      { Year: 2024, State_Abbr: 'GA', geo_code: '13121', county_fips_2022: '13121', report_scope: 'county', contest_name: 'District Attorney', n_batches: 3, sum_original: 500, sum_audit: 500, abs_diff: 0, net_diff: 0 },
      { Year: 2024, State_Abbr: 'GA', geo_code: '13089', county_fips_2022: '13089', report_scope: 'county', contest_name: 'District Attorney', n_batches: 2, sum_original: 300, sum_audit: 300, abs_diff: 0, net_diff: null },
      { Year: 2024, State_Abbr: 'GA', geo_code: 'STATE:GA', county_fips_2022: null, report_scope: 'statewide', contest_name: 'Senate', n_batches: 1, sum_original: 200, sum_audit: 198, abs_diff: 2, net_diff: -2 },
      { Year: 2024, State_Abbr: 'GA', geo_code: '13001', county_fips_2022: '13001', report_scope: 'county', contest_name: 'NullContest', n_batches: 1, sum_original: null, sum_audit: 10, abs_diff: 0, net_diff: 0 },
      ...extraContests,
    ],
  });
  const ga = (await auditabilityPanels(store, loader)).find((p) => p.id === 'ga-rla-audit-summary');
  assert.ok(ga?.table);
  assertPlainPanel(ga);
  assert.equal(ga.heading, 'What did Georgia’s post-election audit comparisons find?');
  assert.deepEqual(ga.table.columns, ['Contest', 'Reports checked', 'Original votes', 'Audit votes', 'Total difference', 'Net change']);
  assert.equal(ga.table.rows.length, 10);
  assert.match(ga.note ?? '', /Showing the 10 largest contests by original votes\. Open the full table for all 13\./);
  assert.match(ga.note ?? '', /Ballots-cast counts are kept separate/);
  assert.equal(ga.table.rows[0]?.[0]?.text, 'President');
  assert.equal(ga.table.rows[0]?.[1]?.text, 'Statewide');
  assert.equal(ga.table.rows[0]?.[2]?.text, '9,999');
  assert.equal(ga.table.rows[0]?.[4]?.text, '0 — Checks agree');
  assert.equal(ga.table.rows[0]?.[5]?.text, '0');
  assert.equal(ga.table.rows[1]?.[0]?.text, 'District Attorney');
  assert.equal(ga.table.rows[1]?.[1]?.text, '2 counties');
  assert.equal(ga.table.rows[1]?.[2]?.text, '800');
  assert.equal(ga.table.rows[1]?.[5]?.missing, true);
  assert.equal(ga.table.rows[2]?.[0]?.text, 'Senate');
  assert.equal(ga.table.rows[2]?.[1]?.text, 'Statewide');
  assert.equal(ga.table.rows[2]?.[4]?.text, '2');
  assert.equal(ga.table.rows[2]?.[5]?.text, '\u22122');
});

test('Georgia panel prefers complete 159-county coverage over statewide, rejects partial 159-county ballots, and drops impossible abs_diff < |net_diff| (V5-11-M4)', async () => {
  const store = makeStore({ mart5: [] });
  const complete159 = Array.from({ length: 159 }, (_, i) => ({
    Year: 2024, State_Abbr: 'GA', geo_code: `13${String(i * 2 + 1).padStart(3, '0')}`,
    county_fips_2022: `13${String(i * 2 + 1).padStart(3, '0')}`, report_scope: 'county',
    contest_name: 'Governor', n_batches: 1, sum_original: 100, sum_audit: 100, abs_diff: 0, net_diff: 0,
    ballots_cast_original: 105, ballots_cast_audit: 105,
  }));
  const partialBallots159 = Array.from({ length: 159 }, (_, i) => ({
    Year: 2024, State_Abbr: 'GA', geo_code: `13${String(i * 2 + 1).padStart(3, '0')}`,
    county_fips_2022: `13${String(i * 2 + 1).padStart(3, '0')}`, report_scope: 'county',
    contest_name: 'Secretary of State', n_batches: 1, sum_original: 10, sum_audit: 10, abs_diff: 0, net_diff: 0,
  }));
  const loader = makeLoader({
    'silver-ga-rla-audit-summary': [
      { Year: 2024, State_Abbr: 'GA', geo_code: 'STATE:GA', county_fips_2022: null, report_scope: 'statewide', contest_name: 'Governor', n_batches: 159, sum_original: 15900, sum_audit: 15900, abs_diff: 0, net_diff: 0, ballots_cast_original: 16695, ballots_cast_audit: 16695 },
      ...complete159,
      { Year: 2024, State_Abbr: 'GA', geo_code: 'STATE:GA', county_fips_2022: null, report_scope: 'statewide', contest_name: 'Secretary of State', n_batches: 159, sum_original: 50000, sum_audit: 50000, abs_diff: 0, net_diff: 0 },
      ...partialBallots159,
      // Mathematically impossible rows: abs_diff < |net_diff| or abs_diff < |audit - orig|.
      { Year: 2024, State_Abbr: 'GA', geo_code: 'STATE:GA', county_fips_2022: null, report_scope: 'statewide', contest_name: 'ImpossibleNegativeNet', n_batches: 1, sum_original: 500, sum_audit: 495, abs_diff: 2, net_diff: -5 },
      { Year: 2024, State_Abbr: 'GA', geo_code: 'STATE:GA', county_fips_2022: null, report_scope: 'statewide', contest_name: 'ImpossiblePositiveNet', n_batches: 1, sum_original: 500, sum_audit: 504, abs_diff: 1, net_diff: 4 },
      { Year: 2024, State_Abbr: 'GA', geo_code: 'STATE:GA', county_fips_2022: null, report_scope: 'statewide', contest_name: 'ImpossibleNullNet', n_batches: 1, sum_original: 500, sum_audit: 510, abs_diff: 2, net_diff: null },
    ],
  });
  const ga = (await auditabilityPanels(store, loader)).find((p) => p.id === 'ga-rla-audit-summary');
  assert.ok(ga?.table);
  assertPlainPanel(ga);
  const byContest = new Map(ga.table.rows.map((r) => [r[0]!.text, r]));
  assert.deepEqual([...byContest.keys()], ['Secretary of State', 'Governor']);
  assert.equal(byContest.get('Governor')?.[1]?.text, '159 counties');
  assert.equal(byContest.get('Governor')?.[2]?.text, '15,900');
  assert.equal(byContest.get('Secretary of State')?.[1]?.text, 'Statewide');
  assert.equal(byContest.get('Secretary of State')?.[2]?.text, '50,000');
});

test('empty tables return no panels cleanly and default loader performs zero HTTP fetches offline', async () => {
  const store = makeStore({ mart5: [], vvDreAudit: [] });
  assert.deepEqual(await auditabilityPanels(store, makeLoader({})), []);
  let fetchCount = 0;
  clearDdkCacheForTest();
  configureDdkClientForTest({
    fetchFn: async () => { fetchCount += 1; throw new Error('Unexpected fetch'); },
  });
  try {
    assert.deepEqual(await auditabilityPanels(store), []);
    assert.equal(fetchCount, 0);
  } finally {
    clearDdkCacheForTest();
  }
});
