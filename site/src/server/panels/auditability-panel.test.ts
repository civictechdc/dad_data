import assert from 'node:assert/strict';
import test from 'node:test';
import { buildCoreStoreFromTables, type CoreStoreTableInputs } from '../data-service.js';
import { clearDdkCacheForTest, configureDdkClientForTest } from '../ddk-client.js';
import { auditabilityPanels, type OptionalPanelLoader } from './auditability-panel.js';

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

const makeStore = (inputs: Partial<CoreStoreTableInputs> = {}) => ({
  ...buildCoreStoreFromTables({ dimStates: DIM_STATES, ...inputs }),
  equipmentYear: 2024,
});

const FORBIDDEN = /\b(HMPB|BMD|DRE|RLA|CVR|EAVS|NaN|undefined)\b|No years|\bnull\b/;
const assertPlainPanel = (panel: Awaited<ReturnType<typeof auditabilityPanels>>[number]) => {
  const blob = JSON.stringify(panel);
  assert.doesNotMatch(blob, FORBIDDEN);
  assert.doesNotMatch(blob, /"sort":null/);
};

function makeLoader(tables: Record<string, Record<string, unknown>[]>): OptionalPanelLoader {
  return async (name) => tables[name] ?? [];
}

test('audit laws panel uses exact Verified Voting categories, binding notes, and post-year update note', async () => {
  const store = makeStore({
    mart5: [
      { Year: 2024, State_Abbr: 'CO', vv_audit_main_code: 'ARLA', vv_audit_main_text: 'Risk-Limiting Audit', vv_audit_is_binding: true },
      { Year: 2024, State_Abbr: 'PA', vv_audit_main_code: 'ARLA', vv_audit_main_text: 'Risk-Limiting Audit', vv_audit_is_binding: false },
      { Year: 2024, State_Abbr: 'DC', vv_audit_main_code: 'APEA', vv_audit_main_text: 'Post-Election Audit', vv_audit_is_binding: true },
      { Year: 2024, State_Abbr: 'NC', vv_audit_main_code: 'APEA', vv_audit_main_text: 'Post-Election Audit', vv_audit_is_binding: true },
      { Year: 2024, State_Abbr: 'TX', vv_audit_main_code: 'AODP', vv_audit_main_text: 'Optional, Discretionary, or Partial', vv_audit_is_binding: false },
      { Year: 2024, State_Abbr: 'LA', vv_audit_main_code: 'ANON', vv_audit_main_text: 'No Post-Election Audit Law', vv_audit_is_binding: false },
      { Year: 2024, State_Abbr: 'PR', vv_audit_main_code: 'ANON', vv_audit_main_text: 'No Post-Election Audit Law', vv_audit_is_binding: false },
    ],
  });
  const loader = makeLoader({
    'verified-voting-audit-recount-laws': [
      { State_Abbr: 'LA', audit_statute_required_flag: true, audit_law_modified_date: '2024-10-30' },
      { State_Abbr: 'PA', audit_statute_required_flag: true, audit_law_modified_date: '2025-10-31' },
      { State_Abbr: 'PR', audit_statute_required_flag: false, audit_law_modified_date: '2026-01-01' },
    ],
  });

  const panels = await auditabilityPanels(store, loader);
  const laws = panels.find((p) => p.id === 'post-election-audit-laws');
  assert.ok(laws);
  assertPlainPanel(laws);
  assert.match(laws.text, /5 states and D\.C\./);
  assert.match(laws.text, /binding in 2 states and D\.C\./);
  assert.doesNotMatch(laws.text, /\.\./);
  assert.deepEqual(
    laws.bars?.map((b) => [b.label, b.value]),
    [
      ['Post-Election Audit', 2],
      ['Risk-Limiting Audit', 2],
      ['No Post-Election Audit Law', 1],
      ['Optional, Discretionary, or Partial', 1],
    ],
  );
  assert.match(laws.note ?? '', /Pennsylvania.*state directive/);
  assert.match(laws.note ?? '', /Louisiana’s 2022 audit law/);
  assert.match(laws.note ?? '', /updated 1 state page after 2024/);
  assert.match(laws.note ?? '', /not legal advice/);
});

test('overlapping statute flags fallback refuses to fabricate mutually exclusive totals', async () => {
  const store = makeStore({ mart5: [] });
  const loader = makeLoader({
    'verified-voting-audit-recount-laws': [
      { State_Abbr: 'CA', audit_statute_required_flag: true, rla_authorized_or_required_flag: true, traditional_audit_flag: true },
      { State_Abbr: 'NE', audit_statute_required_flag: false, rla_authorized_or_required_flag: false, traditional_audit_flag: false },
    ],
  });
  const panels = await auditabilityPanels(store, loader);
  const laws = panels.find((p) => p.id === 'post-election-audit-laws');
  assert.ok(laws);
  assertPlainPanel(laws);
  assert.match(laws.note ?? '', /flags overlap/i);
  assert.deepEqual(
    laws.bars?.map((b) => [b.label, b.value]),
    [
      ['Statute requires a post-election audit', 1],
      ['Traditional audit noted', 1],
      ['Risk-limiting audit authorized or required', 1],
      ['No statutory audit requirement recorded', 1],
    ],
  );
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
  });

  const panels = await auditabilityPanels(store, makeLoader({}));
  const panel = panels.find((p) => p.id === 'audit-checks-and-paperless');
  assert.ok(panel?.table);
  assertPlainPanel(panel);

  const byState = new Map(panel.table.rows.map((r) => [r[0]!.text, r]));
  assert.deepEqual([...byState.keys()], ['Louisiana', 'Texas', 'Arkansas', 'North Carolina', 'Rhode Island', 'Nevada', 'Colorado']);
  assert.equal(byState.get('Oklahoma'), undefined);
  assert.equal(byState.get('Louisiana')?.[1]?.text, 'No Post-Election Audit Law');
  assert.equal(byState.get('Louisiana')?.[2]?.text, '64');
  assert.equal(byState.get('Texas')?.[2]?.text, '17 (1 more in federal survey only)');
  assert.equal(byState.get('Arkansas')?.[2]?.text, '0 in list (2 in federal survey only)');
  assert.equal(byState.get('North Carolina')?.[4]?.text, 'Vote-count check: 75');
  assert.equal(byState.get('North Carolina')?.[4]?.sort, undefined);
  assert.equal(byState.get('Rhode Island')?.[4]?.text, 'Margin check: 25');
  assert.equal(byState.get('Nevada')?.[4]?.text, 'Vote-count check: 0 — Checks agree');
  assert.equal(byState.get('Nevada')?.[4]?.sort, 0);
  assert.equal(byState.get('Colorado')?.[3]?.text, '63 official reports archived');
  assert.equal(byState.get('Colorado')?.[4]?.missing, true);
  assert.match(panel.note ?? '', /Oklahoma \(77 offices\) keeps/);
  assert.match(panel.note ?? '', /Georgia’s contest-level/);
});

test('Georgia audit summary avoids cross-scope double counting and filters null or malformed rows', async () => {
  const store = makeStore({ mart5: [] });
  const loader = makeLoader({
    'silver-ga-rla-audit-summary': [
      { Year: 2024, State_Abbr: 'GA', geo_code: 'STATE:GA', county_fips_2022: null, report_scope: 'statewide', contest_name: 'President', n_batches: 159, sum_original: 9999, sum_audit: 9999, abs_diff: 0, net_diff: 0, ballots_cast_original: 10000, ballots_cast_audit: 10000 },
      { Year: 2024, State_Abbr: 'GA', geo_code: '13121', county_fips_2022: '13121', report_scope: 'county', contest_name: 'President', n_batches: 3, sum_original: 500, sum_audit: 500, abs_diff: 0, net_diff: 0, ballots_cast_original: 505, ballots_cast_audit: 505 },
      { Year: 2024, State_Abbr: 'GA', geo_code: '13089', county_fips_2022: '13089', report_scope: 'county', contest_name: 'President', n_batches: 2, sum_original: 300, sum_audit: 300, abs_diff: 0, net_diff: 0, ballots_cast_original: null, ballots_cast_audit: null },
      { Year: 2024, State_Abbr: 'GA', geo_code: 'STATE:GA', county_fips_2022: null, report_scope: 'statewide', contest_name: 'Senate', n_batches: 1, sum_original: 200, sum_audit: 198, abs_diff: 2, net_diff: -2, ballots_cast_original: null, ballots_cast_audit: null },
      { Year: 2024, State_Abbr: 'GA', geo_code: '13001', county_fips_2022: '13001', report_scope: 'county', contest_name: 'NullContest', n_batches: 1, sum_original: null, sum_audit: 10, abs_diff: 0, net_diff: 0 },
      { Year: 2022, State_Abbr: 'GA', geo_code: '13121', county_fips_2022: '13121', report_scope: 'county', contest_name: 'OldContest', n_batches: 1, sum_original: 100, sum_audit: 100, abs_diff: 0, net_diff: 0 },
      { Year: 2024, State_Abbr: 'FL', geo_code: '12086', county_fips_2022: '12086', report_scope: 'county', contest_name: 'Ignored', n_batches: 1, sum_original: 100, sum_audit: 100, abs_diff: 0, net_diff: 0 },
    ],
  });

  const panels = await auditabilityPanels(store, loader);
  const ga = panels.find((p) => p.id === 'ga-rla-audit-summary');
  assert.ok(ga?.table);
  assertPlainPanel(ga);
  assert.match(ga.text, /checks agree on 1 of 2/);
  assert.match(ga.note ?? '', /Ballots-cast counts are kept separate/);
  assert.equal(ga.table.rows.length, 2);
  assert.equal(ga.table.rows[0]?.[0]?.text, 'President');
  assert.equal(ga.table.rows[0]?.[1]?.text, 'county');
  assert.equal(ga.table.rows[0]?.[2]?.text, '2');
  assert.equal(ga.table.rows[0]?.[3]?.text, '800');
  assert.equal(ga.table.rows[0]?.[4]?.text, '800');
  assert.equal(ga.table.rows[0]?.[7]?.text, 'Checks agree');
  assert.equal(ga.table.rows[1]?.[0]?.text, 'Senate');
  assert.equal(ga.table.rows[1]?.[1]?.text, 'statewide');
  assert.equal(ga.table.rows[1]?.[6]?.text, '-2');
  assert.equal(ga.table.rows[1]?.[7]?.text, '2 vote difference');
});

test('empty tables return no panels cleanly', async () => {
  const store = makeStore({ mart5: [], vvDreAudit: [] });
  const panels = await auditabilityPanels(store, makeLoader({}));
  assert.deepEqual(panels, []);
});

test('default loader performs zero HTTP fetches when store.catalog.tableMap omits aliases', async () => {
  const store = makeStore({ mart5: [], vvDreAudit: [] });
  let fetchCount = 0;
  clearDdkCacheForTest();
  configureDdkClientForTest({
    fetchFn: async () => {
      fetchCount += 1;
      throw new Error('Unexpected network fetch during offline auditabilityPanels');
    },
  });
  try {
    const panels = await auditabilityPanels(store);
    assert.deepEqual(panels, []);
    assert.equal(fetchCount, 0);
  } finally {
    clearDdkCacheForTest();
  }
});
