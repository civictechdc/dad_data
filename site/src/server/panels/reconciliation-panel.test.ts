// Unit tests for Story 1 (`/topics/records` cross-source reconciliation panel).
import assert from 'node:assert/strict';
import test from 'node:test';
import { buildCoreStoreFromTables } from '../data-service.js';
import { clearDdkCacheForTest, configureDdkClientForTest } from '../ddk-client.js';
import { buildReconciliationPanels, reconciliationPanels } from './reconciliation-panel.js';

type Row = Record<string, unknown>;

function makeStore() {
  return buildCoreStoreFromTables({
    dimStates: [
      { State_Abbr: 'GA', state_full: 'Georgia', state_fips: '13', is_territory: false },
      { State_Abbr: 'MI', state_full: 'Michigan', state_fips: '26', is_territory: false },
      { State_Abbr: 'NC', state_full: 'North Carolina', state_fips: '37', is_territory: false },
      { State_Abbr: 'PR', state_full: 'Puerto Rico', state_fips: '72', is_territory: true },
      { State_Abbr: 'VA', state_full: 'Virginia', state_fips: '51', is_territory: false },
    ],
    dimCounties: [
      { county_fips_2022: '13003', State_Abbr: 'GA', county_name: 'Atkinson County' },
      { county_fips_2022: '13089', State_Abbr: 'GA', county_name: 'DeKalb County' },
      { county_fips_2022: '13135', State_Abbr: 'GA', county_name: 'Gwinnett County' },
      { county_fips_2022: '26159', State_Abbr: 'MI', county_name: 'Van Buren County' },
      { county_fips_2022: '37001', State_Abbr: 'NC', county_name: 'Alamance County' },
      { county_fips_2022: '51001', State_Abbr: 'VA', county_name: 'Accomack County' },
    ],
    errataRows: [],
    ericTimeline: [],
  });
}

function baseRow(overrides: Row = {}): Row {
  return {
    Year: 2024, State_Abbr: 'GA', geo_code: '13003', election_date: '2024-11-05', election_type: 'general',
    trust_lane: 'official', contest_category: 'candidate', county_fips_2022: '13003', geo_grain: 'county',
    canonical_geo_label: 'Atkinson County, GA', enr_n_contests: null, enr_top_contest_votes: null,
    enr_election_date_count: 1, enr_contest_category_count: 1, enr_is_single_contest: false,
    cvr_trust_lane: 'official', cvr_is_privacy_masked: false, cvr_top_contest_ballots_evaluated: 3067,
    cvr_n_contests: 16, cvr_all_contests_ballot_evaluations: 40000, cvr_county_total_ballots: 3067,
    benchmark_eavs_turnout_tot: 3067, statutory_noise_regime: 'none_known', enr_vs_cvr_top_ratio: null,
    enr_vs_eavs_turnout_ratio: null, enr_vs_cvr_all_contests_ratio: null,
    stage_reconciliation_status: 'enr_contest_scope_unknown',
    ...overrides,
  };
}

test('empty or missing table returns [] cleanly without throwing', async () => {
  const store = makeStore();
  let requestedTable = '';
  const panels = await reconciliationPanels(store, async (tableName) => {
    requestedTable = tableName;
    return [];
  });
  assert.equal(requestedTable, 'stage-reconciliation-county');
  assert.deepEqual(panels, []);
  assert.deepEqual(buildReconciliationPanels(store, []), []);
});

test('default loader skips network fetch when catalog omits stage-reconciliation-county', async (t) => {
  clearDdkCacheForTest();
  t.after(() => clearDdkCacheForTest());
  let fetchCalls = 0;
  configureDdkClientForTest({
    fetchFn: async () => {
      fetchCalls += 1;
      throw new Error('unexpected network fetch');
    },
  });
  const panels = await reconciliationPanels(makeStore());
  assert.deepEqual(panels, []);
  assert.equal(fetchCalls, 0);
});

test('exact ±1% / ±5% IEEE-754 boundaries and sub-0.0005% crossings match status labels exactly', () => {
  const store = makeStore();
  const [panel] = buildReconciliationPanels(store, [
    baseRow({ geo_code: '13003', county_fips_2022: '13003', canonical_geo_label: 'Atkinson County, GA', cvr_county_total_ballots: 10100, benchmark_eavs_turnout_tot: 10000 }),
    baseRow({ geo_code: '13089', county_fips_2022: '13089', canonical_geo_label: 'DeKalb County, GA', cvr_county_total_ballots: 9900, benchmark_eavs_turnout_tot: 10000 }),
    baseRow({ geo_code: '13135', county_fips_2022: '13135', canonical_geo_label: 'Gwinnett County, GA', cvr_county_total_ballots: 10500, benchmark_eavs_turnout_tot: 10000 }),
    baseRow({ State_Abbr: 'MI', geo_code: '26159', county_fips_2022: '26159', canonical_geo_label: 'Van Buren County, MI', cvr_county_total_ballots: 9500, benchmark_eavs_turnout_tot: 10000 }),
    baseRow({ State_Abbr: 'VA', geo_code: '51001', county_fips_2022: '51001', canonical_geo_label: 'Accomack County, VA', cvr_county_total_ballots: 1050004, benchmark_eavs_turnout_tot: 1000000 }),
    baseRow({ State_Abbr: 'NC', geo_code: '37001', county_fips_2022: '37001', canonical_geo_label: 'Alamance County, NC', statutory_noise_regime: 'none_known', cvr_county_total_ballots: 1010004, benchmark_eavs_turnout_tot: 1000000 }),
  ]);
  assert.ok(panel);
  const byCounty = new Map(panel.table!.rows.map((r) => [r[0]!.text, r]));
  assert.deepEqual(byCounty.get('Atkinson County, GA')!.slice(4), [{ text: '+100 (+1.00%)', sort: 100 }, { text: 'Within 1%' }]);
  assert.deepEqual(byCounty.get('DeKalb County, GA')!.slice(4), [{ text: '−100 (−1.00%)', sort: -100 }, { text: 'Within 1%' }]);
  assert.deepEqual(byCounty.get('Gwinnett County, GA')!.slice(4), [{ text: '+500 (+5.00%)', sort: 500 }, { text: 'Within 5%' }]);
  assert.deepEqual(byCounty.get('Van Buren County, MI')!.slice(4), [{ text: '−500 (−5.00%)', sort: -500 }, { text: 'Within 5%' }]);
  assert.deepEqual(byCounty.get('Accomack County, VA')!.slice(4), [{ text: '+50,004 (+5.0004%)', sort: 50004 }, { text: 'Ballot records higher by more than 5%' }]);
  assert.deepEqual(byCounty.get('Alamance County, NC')!.slice(4), [{ text: '+10,004 (+1.0004%)', sort: 10004 }, { text: 'Within 5%' }]);
  assert.match(panel.text, /In 5 of 6 cases, the difference is 5% or less\. In 2 it’s 1% or less\. It’s more than 5% in 1\./);
});

test('ballot-vs-survey panel uses 6 cols, deduplicates categories, tracks no_comparable_counts, and guards NC copy', () => {
  const store = makeStore();
  const rows: Row[] = [
    baseRow({ geo_code: '13003', county_fips_2022: '13003', canonical_geo_label: 'Atkinson County, GA', cvr_county_total_ballots: 3067, benchmark_eavs_turnout_tot: 3067 }),
    baseRow({ geo_code: '13089', county_fips_2022: '13089', canonical_geo_label: 'DeKalb County, GA', cvr_county_total_ballots: 366133, benchmark_eavs_turnout_tot: 370440 }),
    baseRow({ State_Abbr: 'MI', geo_code: '26159', county_fips_2022: '26159', canonical_geo_label: 'Van Buren County, MI', contest_category: 'candidate', cvr_county_total_ballots: 41235, benchmark_eavs_turnout_tot: 41450 }),
    baseRow({ State_Abbr: 'MI', geo_code: '26159', county_fips_2022: '26159', canonical_geo_label: 'Van Buren County, MI', contest_category: 'ballot_measure', cvr_county_total_ballots: 41235, benchmark_eavs_turnout_tot: 41450 }),
    baseRow({ geo_code: '13135', county_fips_2022: '13135', canonical_geo_label: 'Gwinnett County, GA', cvr_county_total_ballots: 9000, benchmark_eavs_turnout_tot: 10000 }),
    baseRow({
      State_Abbr: 'NC', geo_code: '37001', county_fips_2022: '37001', canonical_geo_label: 'Alamance County, NC',
      cvr_county_total_ballots: 1080, benchmark_eavs_turnout_tot: 1000,
      statutory_noise_regime: 'nc_gs_163_132_5g_small_precinct_masking',
    }),
    baseRow({ State_Abbr: 'PR', geo_code: '72001', county_fips_2022: '72001', canonical_geo_label: 'Adjuntas, PR', cvr_county_total_ballots: 500, benchmark_eavs_turnout_tot: 1000 }),
    baseRow({
      Year: 2025, geo_code: '13003', county_fips_2022: '13003', election_date: '2025-11-04',
      enr_n_contests: 3, cvr_n_contests: 3, cvr_county_total_ballots: 500, benchmark_eavs_turnout_tot: null,
      enr_vs_cvr_all_contests_ratio: 0.998, stage_reconciliation_status: 'enr_multi_contest_unguarded',
    }),
    baseRow({
      Year: 2022, geo_code: '13003', election_date: 'unknown', enr_n_contests: null,
      cvr_county_total_ballots: null, benchmark_eavs_turnout_tot: null, stage_reconciliation_status: 'enr_date_unknown',
    }),
    baseRow({
      Year: 2023, State_Abbr: 'VA', geo_code: '51001', county_fips_2022: '51001', election_date: '2023-11-07',
      enr_n_contests: 1, enr_is_single_contest: true, cvr_county_total_ballots: null,
      benchmark_eavs_turnout_tot: null, stage_reconciliation_status: 'no_comparable_counts',
    }),
    baseRow({
      Year: 2024, State_Abbr: 'VA', geo_code: '51001', county_fips_2022: '51001',
      cvr_is_privacy_masked: true, cvr_county_total_ballots: null, benchmark_eavs_turnout_tot: null,
      stage_reconciliation_status: 'masked_for_privacy',
    }),
  ];

  const [panel] = buildReconciliationPanels(store, rows);
  assert.ok(panel);
  assert.equal(panel.id, 'record-reconciliation');
  assert.equal(panel.eyebrow, 'Ballot records and federal survey, 2024');
  assert.equal(panel.heading, 'Do the ballot records fit the federal survey?');
  assert.deepEqual(panel.table!.columns, ['County', 'Election day', 'Ballots in the records', 'Voters in the survey', 'Difference', 'How close']);
  assert.equal(panel.table!.rows.length, 5);
  assert.deepEqual(panel.table!.rows[0]![1], { text: 'November 5, 2024', sort: 20241105 });
  assert.equal(panel.link?.to, '/data/stage-reconciliation-county');

  const byCounty = new Map(panel.table!.rows.map((r) => [r[0]!.text, r]));
  assert.equal(byCounty.get('Gwinnett County, GA')![0]!.to, '/places/ga/13135');
  assert.equal(byCounty.get('Gwinnett County, GA')![5]!.text, 'Ballot records lower by more than 5%');
  assert.equal(byCounty.get('DeKalb County, GA')![4]!.text, '−4,307 (−1.2%)');
  assert.equal(byCounty.get('Van Buren County, MI')![5]!.text, 'Within 1%');
  assert.equal(byCounty.get('Atkinson County, GA')![4]!.text, '0 (0.0%)');
  assert.equal(byCounty.get('Atkinson County, GA')![5]!.text, 'The same');
  assert.equal(byCounty.get('Alamance County, NC')![5]!.text, 'Changed for privacy');

  assert.match(panel.text, /In 3 of 5 cases, the difference is 5% or less\. In 2 it’s 1% or less, and in 1 the numbers are the same\./);
  assert.match(panel.text, /Apart from North Carolina, which changes its counts for privacy, it’s more than 5% in 1\./);
  assert.match(panel.note!, /We can’t compare the votes in a single race yet\./);
  assert.match(panel.note!, /1 has no other count to compare with/);
  assert.match(panel.note!, /1 has no election day/);
  assert.match(panel.note!, /We left out 1 row where the number of ballots is hidden for privacy\./);
  assert.ok(!panel.note!.includes('The table shows'), 'no truncation note when rows <= 10');
  assert.doesNotMatch(JSON.stringify(panel), /EAVS|contest|state-year|archived|third-party|privacy masking/, 'no insider words');

  const copy = JSON.stringify(panel).toLowerCase();
  for (const banned of ['fraud', 'rigged', 'stolen', 'wrong', 'corrupt', 'suspicious', 'nan', 'undefined']) {
    assert.ok(!copy.includes(banned), `panel copy must not contain "${banned}"`);
  }
});

test('rounding boundaries never contradict status labels and zero NC rows emit zero phantom NC text', () => {
  const store = makeStore();
  const rows: Row[] = [
    baseRow({ geo_code: '13003', county_fips_2022: '13003', canonical_geo_label: 'Atkinson County, GA', cvr_county_total_ballots: 10104, benchmark_eavs_turnout_tot: 10000 }),
    baseRow({ geo_code: '13089', county_fips_2022: '13089', canonical_geo_label: 'DeKalb County, GA', cvr_county_total_ballots: 10504, benchmark_eavs_turnout_tot: 10000 }),
    baseRow({ geo_code: '13135', county_fips_2022: '13135', canonical_geo_label: 'Gwinnett County, GA', cvr_county_total_ballots: 9496, benchmark_eavs_turnout_tot: 10000 }),
    baseRow({ State_Abbr: 'MI', geo_code: '26159', county_fips_2022: '26159', canonical_geo_label: 'Van Buren County, MI', cvr_county_total_ballots: 9998, benchmark_eavs_turnout_tot: 10000 }),
    baseRow({ State_Abbr: 'VA', geo_code: '51001', county_fips_2022: '51001', canonical_geo_label: 'Accomack County, VA', cvr_county_total_ballots: 83591, benchmark_eavs_turnout_tot: 84396 }),
  ];
  const [panel] = buildReconciliationPanels(store, rows);
  assert.ok(panel);
  const byCounty = new Map(panel.table!.rows.map((r) => [r[0]!.text, r]));
  assert.equal(byCounty.get('Atkinson County, GA')![4]!.text, '+104 (+1.04%)');
  assert.equal(byCounty.get('Atkinson County, GA')![5]!.text, 'Within 5%');
  assert.equal(byCounty.get('DeKalb County, GA')![4]!.text, '+504 (+5.04%)');
  assert.equal(byCounty.get('DeKalb County, GA')![5]!.text, 'Ballot records higher by more than 5%');
  assert.equal(byCounty.get('Gwinnett County, GA')![4]!.text, '−504 (−5.04%)');
  assert.equal(byCounty.get('Gwinnett County, GA')![5]!.text, 'Ballot records lower by more than 5%');
  assert.equal(byCounty.get('Van Buren County, MI')![4]!.text, '−2 (−0.02%)');
  assert.equal(byCounty.get('Accomack County, VA')![4]!.text, '−805 (−0.95%)');
  assert.ok(!panel.text.includes('the same'), 'omit 0 exact matches');
  assert.ok(!JSON.stringify(panel).includes('North Carolina'), 'no phantom NC text when 0 NC rows');
});

test('NULL, privacy-masked, conflicting duplicate, mismatched lane, and non-general rows fail closed', () => {
  const store = makeStore();
  const rows: Row[] = [
    baseRow({ cvr_county_total_ballots: null, benchmark_eavs_turnout_tot: 1000 }),
    baseRow({ cvr_county_total_ballots: 1000, benchmark_eavs_turnout_tot: null }),
    baseRow({ cvr_county_total_ballots: 1000, benchmark_eavs_turnout_tot: 0 }),
    baseRow({ cvr_is_privacy_masked: true, stage_reconciliation_status: 'masked_for_privacy', cvr_county_total_ballots: 100, benchmark_eavs_turnout_tot: 200 }),
    baseRow({ trust_lane: 'official', cvr_trust_lane: 'third_party_mirror', cvr_county_total_ballots: 100, benchmark_eavs_turnout_tot: 200 }),
    baseRow({ enr_election_date_count: 2, stage_reconciliation_status: 'enr_multi_date_ambiguous' }),
    baseRow({ election_date: 'unknown', stage_reconciliation_status: 'enr_date_unknown' }),
    baseRow({ election_type: 'primary' }),
    baseRow({ geo_grain: 'city', geo_code: 'CITY:13001' }),
    baseRow({ geo_grain: 'state', geo_code: 'STATE:GA', county_fips_2022: null }),
    baseRow({ cvr_county_total_ballots: -99, benchmark_eavs_turnout_tot: 1000 }),
    baseRow({ cvr_county_total_ballots: Number.NaN, benchmark_eavs_turnout_tot: 1000 }),
    // Conflicting duplicate counts under the same county-election key must fail closed.
    baseRow({ geo_code: '13089', county_fips_2022: '13089', contest_category: 'candidate', cvr_county_total_ballots: 5000, benchmark_eavs_turnout_tot: 5000 }),
    baseRow({ geo_code: '13089', county_fips_2022: '13089', contest_category: 'ballot_measure', cvr_county_total_ballots: 4999, benchmark_eavs_turnout_tot: 5000 }),
  ];
  assert.deepEqual(buildReconciliationPanels(store, rows), []);
});

test('single-race panel isolates official lane, verifies ratio consistency, and separates non-official lanes when official is empty', () => {
  const store = makeStore();
  const rows: Row[] = [
    baseRow({
      geo_code: '13003', county_fips_2022: '13003', canonical_geo_label: 'Atkinson County, GA',
      enr_n_contests: 1, enr_is_single_contest: true, enr_top_contest_votes: 1000,
      cvr_top_contest_ballots_evaluated: 1000, cvr_county_total_ballots: null, benchmark_eavs_turnout_tot: 1080,
      enr_vs_cvr_top_ratio: 1, enr_vs_eavs_turnout_ratio: 1000 / 1080,
      stage_reconciliation_status: 'rolloff_or_shortfall_gt_5pct',
    }),
    // Multi-contest row and inconsistent ratio must be excluded.
    baseRow({
      geo_code: '13089', county_fips_2022: '13089', enr_n_contests: 5, enr_is_single_contest: false,
      enr_top_contest_votes: 500, cvr_top_contest_ballots_evaluated: 1000, cvr_county_total_ballots: null,
      benchmark_eavs_turnout_tot: null, enr_vs_cvr_top_ratio: 0.5,
    }),
    baseRow({
      State_Abbr: 'VA', geo_code: '51001', county_fips_2022: '51001', enr_n_contests: 1,
      enr_is_single_contest: true, enr_top_contest_votes: 1000, cvr_top_contest_ballots_evaluated: 1000,
      cvr_county_total_ballots: null, benchmark_eavs_turnout_tot: null, enr_vs_cvr_top_ratio: 0.85,
    }),
    // Non-official lane stays out of the official panel.
    baseRow({
      geo_code: '13135', county_fips_2022: '13135', canonical_geo_label: 'Gwinnett County, GA',
      trust_lane: 'civic_reference', cvr_trust_lane: 'civic_reference', enr_n_contests: 1,
      enr_is_single_contest: true, enr_top_contest_votes: 2000, cvr_top_contest_ballots_evaluated: 1990,
      cvr_county_total_ballots: null, benchmark_eavs_turnout_tot: null, enr_vs_cvr_top_ratio: 2000 / 1990,
    }),
  ];
  const [single] = buildReconciliationPanels(store, rows);
  assert.ok(single);
  assert.equal(single.id, 'reconciliation-single-race');
  assert.equal(single.table!.rows.length, 2, 'only consistent official single-race rows');
  assert.equal(single.table!.columns.length, 7);
  assert.match(single.text, /We can compare the two in Georgia 2024 \(1 county\)\. In 1 of 2 cases, the difference is 5% or less\./);
  assert.match(single.text, /This says nothing about other places\./);
  assert.match(single.note!, /The ballot records may be about a different race\./);
  assert.match(single.note!, /The full table also has 1 comparison with files from others\./);

  // Non-official-only rows get one separate panel per lane.
  const nonOfficialPanels = buildReconciliationPanels(store, [
    baseRow({ geo_code: '13003', county_fips_2022: '13003', trust_lane: 'civic_reference', cvr_trust_lane: 'civic_reference', cvr_county_total_ballots: 1000, benchmark_eavs_turnout_tot: 1000 }),
    baseRow({ geo_code: '13089', county_fips_2022: '13089', trust_lane: 'third_party_mirror', cvr_trust_lane: 'third_party_mirror', cvr_county_total_ballots: 1000, benchmark_eavs_turnout_tot: 1000 }),
  ]);
  assert.deepEqual(nonOfficialPanels.map((p) => p.id), ['record-reconciliation-civic_reference', 'record-reconciliation-third_party_mirror']);
  assert.equal(nonOfficialPanels[0]!.heading, 'Do the ballot records fit the federal survey, in files from nonprofits and universities?');
  assert.equal(nonOfficialPanels[1]!.heading, 'Do the ballot records fit the federal survey, in copies kept by others?');
  assert.match(nonOfficialPanels[0]!.text, /In the one case, the numbers are the same\. This says nothing about other places\./);
});

test('non-ISO election_date omits sort so NaN or JSON sort: null is never emitted', () => {
  const store = makeStore();
  const [panel] = buildReconciliationPanels(store, [
    baseRow({ election_date: '2024/11/05', cvr_county_total_ballots: 3067, benchmark_eavs_turnout_tot: 3067 }),
  ]);
  assert.ok(panel);
  const dateCell = panel.table!.rows[0]![1]!;
  assert.deepEqual(dateCell, { text: '2024/11/05' });
  assert.equal('sort' in dateCell, false);
  assert.doesNotMatch(JSON.stringify(panel), /"sort"\s*:\s*null|NaN/);
});

test('howClose handles NC-only >5% gaps and single-row cases cleanly without awkward counts', () => {
  const store = makeStore();
  const [ncOnlyOver5] = buildReconciliationPanels(store, [
    baseRow({ geo_code: '13003', county_fips_2022: '13003', cvr_county_total_ballots: 1005, benchmark_eavs_turnout_tot: 1000 }),
    baseRow({
      State_Abbr: 'NC', geo_code: '37001', county_fips_2022: '37001', canonical_geo_label: 'Alamance County, NC',
      cvr_county_total_ballots: 1100, benchmark_eavs_turnout_tot: 1000,
      statutory_noise_regime: 'nc_gs_163_132_5g_small_precinct_masking',
    }),
  ]);
  assert.ok(ncOnlyOver5);
  assert.match(ncOnlyOver5.text, /Apart from North Carolina, which changes its counts for privacy, none is more than 5%\./);
  assert.doesNotMatch(ncOnlyOver5.text, /more than 5% in 0/);

  const singleCases: Array<[Row, RegExp]> = [
    [baseRow({ cvr_county_total_ballots: 1000, benchmark_eavs_turnout_tot: 1000 }), /In the one case, the numbers are the same\. This says nothing about other places\.$/],
    [baseRow({ cvr_county_total_ballots: 1005, benchmark_eavs_turnout_tot: 1000 }), /In the one case, the difference is 1% or less\. This says nothing about other places\.$/],
    [baseRow({ cvr_county_total_ballots: 1030, benchmark_eavs_turnout_tot: 1000 }), /In the one case, the difference is 5% or less\. This says nothing about other places\.$/],
    [baseRow({ cvr_county_total_ballots: 1100, benchmark_eavs_turnout_tot: 1000 }), /In the one case, the difference is more than 5%\. This says nothing about other places\.$/],
    [
      baseRow({
        State_Abbr: 'NC', geo_code: '37001', county_fips_2022: '37001', canonical_geo_label: 'Alamance County, NC',
        cvr_county_total_ballots: 1100, benchmark_eavs_turnout_tot: 1000,
        statutory_noise_regime: 'nc_gs_163_132_5g_small_precinct_masking',
      }),
      /In the one case, the difference is more than 5%, in North Carolina, which changes its counts for privacy\. This says nothing about other places\.$/,
    ],
  ];
  for (const [row, pattern] of singleCases) {
    const [p] = buildReconciliationPanels(store, [row]);
    assert.ok(p);
    assert.match(p.text, pattern);
    assert.doesNotMatch(p.text, /In 1 it’s/);
  }
});
