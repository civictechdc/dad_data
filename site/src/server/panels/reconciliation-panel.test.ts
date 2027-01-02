// Unit tests for Story 1 (`/topics/records` cross-source reconciliation panel).
import assert from 'node:assert/strict';
import test from 'node:test';
import { buildCoreStoreFromTables } from '../data-service.js';
import { buildReconciliationPanels, reconciliationPanels } from './reconciliation-panel.js';

type Row = Record<string, unknown>;

function makeStore() {
  return buildCoreStoreFromTables({
    dimStates: [
      { State_Abbr: 'GA', state_full: 'Georgia', state_fips: '13', is_territory: false },
      { State_Abbr: 'MI', state_full: 'Michigan', state_fips: '26', is_territory: false },
      { State_Abbr: 'NC', state_full: 'North Carolina', state_fips: '37', is_territory: false },
      { State_Abbr: 'PR', state_full: 'Puerto Rico', state_fips: '72', is_territory: true },
    ],
    dimCounties: [
      { county_fips_2022: '13003', State_Abbr: 'GA', county_name: 'Atkinson County' },
      { county_fips_2022: '13089', State_Abbr: 'GA', county_name: 'DeKalb County' },
      { county_fips_2022: '13135', State_Abbr: 'GA', county_name: 'Gwinnett County' },
      { county_fips_2022: '26159', State_Abbr: 'MI', county_name: 'Van Buren County' },
      { county_fips_2022: '37001', State_Abbr: 'NC', county_name: 'Alamance County' },
    ],
    errataRows: [],
    ericTimeline: [],
  });
}

function baseRow(overrides: Row = {}): Row {
  return {
    Year: 2024,
    State_Abbr: 'GA',
    geo_code: '13003',
    election_date: '2024-11-05',
    election_type: 'general',
    trust_lane: 'official',
    contest_category: 'candidate',
    county_fips_2022: '13003',
    geo_grain: 'county',
    canonical_geo_label: 'Atkinson County, GA',
    enr_total_votes: 3067,
    enr_n_contests: null,
    enr_top_contest_votes: null,
    enr_election_date_count: 1,
    enr_contest_category_count: 1,
    enr_is_single_contest: false,
    cvr_trust_lane: 'official',
    cvr_is_privacy_masked: false,
    cvr_top_contest_ballots_evaluated: 3067,
    cvr_n_contests: 16,
    cvr_all_contests_ballot_evaluations: 40000,
    cvr_county_total_ballots: 3067,
    benchmark_eavs_turnout_tot: 3067,
    statutory_noise_regime: 'none_known',
    enr_vs_cvr_top_ratio: null,
    enr_vs_eavs_turnout_ratio: null,
    enr_vs_cvr_all_contests_ratio: null,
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

test('ballot-vs-survey panel shows exact Checks agree matches, gaps, county links, and deduplicates contest categories', () => {
  const store = makeStore();
  const rows: Row[] = [
    baseRow({ geo_code: '13003', county_fips_2022: '13003', canonical_geo_label: 'Atkinson County, GA', cvr_county_total_ballots: 3067, benchmark_eavs_turnout_tot: 3067 }),
    baseRow({ geo_code: '13089', county_fips_2022: '13089', canonical_geo_label: 'DeKalb County, GA', cvr_county_total_ballots: 366133, benchmark_eavs_turnout_tot: 370440 }),
    // Same county-election in candidate + ballot_measure must appear once.
    baseRow({ State_Abbr: 'MI', geo_code: '26159', county_fips_2022: '26159', canonical_geo_label: 'Van Buren County, MI', contest_category: 'candidate', cvr_county_total_ballots: 41235, benchmark_eavs_turnout_tot: 41450 }),
    baseRow({ State_Abbr: 'MI', geo_code: '26159', county_fips_2022: '26159', canonical_geo_label: 'Van Buren County, MI', contest_category: 'ballot_measure', cvr_county_total_ballots: 41235, benchmark_eavs_turnout_tot: 41450 }),
    // Genuine >5% gap outside NC.
    baseRow({ geo_code: '13135', county_fips_2022: '13135', canonical_geo_label: 'Gwinnett County, GA', cvr_county_total_ballots: 9000, benchmark_eavs_turnout_tot: 10000 }),
    // NC >5% gap must be labeled with NC privacy rule, never overcount/shortfall.
    baseRow({
      State_Abbr: 'NC', geo_code: '37001', county_fips_2022: '37001', canonical_geo_label: 'Alamance County, NC',
      cvr_county_total_ballots: 1080, benchmark_eavs_turnout_tot: 1000,
      statutory_noise_regime: 'nc_gs_163_132_5g_small_precinct_masking',
    }),
    // Territory must be excluded.
    baseRow({ State_Abbr: 'PR', geo_code: '72001', county_fips_2022: '72001', canonical_geo_label: 'Adjuntas, PR', cvr_county_total_ballots: 500, benchmark_eavs_turnout_tot: 1000 }),
    // Equal-contest ENR ratio stays out of main table and is noted separately.
    baseRow({
      Year: 2025, geo_code: '13003', county_fips_2022: '13003', election_date: '2025-11-04',
      enr_n_contests: 3, cvr_n_contests: 3, cvr_county_total_ballots: 500, benchmark_eavs_turnout_tot: null,
      enr_vs_cvr_all_contests_ratio: 0.998, stage_reconciliation_status: 'enr_multi_contest_unguarded',
    }),
    // Unknown-date row tests singular grammar in the exclusion summary.
    baseRow({
      Year: 2022, State_Abbr: 'GA', geo_code: '13003', election_date: 'unknown',
      enr_n_contests: null, cvr_county_total_ballots: null, benchmark_eavs_turnout_tot: null,
      stage_reconciliation_status: 'enr_date_unknown',
    }),
  ];

  const panels = buildReconciliationPanels(store, rows);
  assert.equal(panels.length, 1);
  const panel = panels[0]!;
  assert.equal(panel.id, 'record-reconciliation');
  assert.equal(panel.table!.rows.length, 5, 'Van Buren duplicate, PR row, and null-EAVS equal-contest row must not inflate rows');
  assert.equal(panel.link?.to, '/data/stage-reconciliation-county');

  const byCounty = new Map(panel.table!.rows.map((r) => [r[0]!.text, r]));
  assert.equal(byCounty.get('Gwinnett County, GA')![0]!.to, '/places/ga/13135');
  assert.equal(byCounty.get('Gwinnett County, GA')![6]!.text, 'Ballot records lower (over 5%)');
  assert.equal(byCounty.get('DeKalb County, GA')![5]!.text, '−4,307 (−1.2%)');
  assert.equal(byCounty.get('DeKalb County, GA')![6]!.text, 'Within 5% (check difference)');
  assert.equal(byCounty.get('Van Buren County, MI')![0]!.to, '/places/mi/26159');
  assert.equal(byCounty.get('Van Buren County, MI')![6]!.text, 'Checks agree (within 1%)');
  assert.equal(byCounty.get('Atkinson County, GA')![5]!.text, '0 (0.0%)');
  assert.equal(byCounty.get('Atkinson County, GA')![6]!.text, 'Checks agree (exact match)');
  assert.equal(byCounty.get('Alamance County, NC')![6]!.text, 'NC privacy rule applies');

  // Non-NC >5% gap sorts ahead of NC privacy-masked gap.
  assert.equal(panel.table!.rows[0]![0]!.text, 'Gwinnett County, GA');
  assert.match(panel.text, /3 of 5 official county-election checks/);
  assert.match(panel.text, /2 are within 1%, including 1 exact match\./);
  assert.match(panel.text, /1 shows a gap above 5% outside North Carolina privacy masking/);
  assert.match(panel.note!, /1 has no election date/);
  assert.match(panel.note!, /1 county election with the same number of contests/);
  assert.match(panel.note!, /NC G\.S\. § 163-132\.5G/);
  assert.match(panel.note!, /provisional ballots/);
  assert.match(panel.note!, /military and overseas ballots/);
  assert.match(panel.note!, /part of an election/);

  const copy = JSON.stringify(panel).toLowerCase();
  for (const banned of ['fraud', 'rigged', 'stolen', 'wrong', 'corrupt', 'suspicious', 'nan', 'undefined']) {
    assert.ok(!copy.includes(banned), `panel copy must not contain "${banned}"`);
  }
});

test('Richmond-style -0.95% gap prints two decimals beside Checks agree (within 1%), and plural exact matches work', () => {
  const store = makeStore();
  const panels = buildReconciliationPanels(store, [
    baseRow({ geo_code: '13003', county_fips_2022: '13003', canonical_geo_label: 'Atkinson County, GA', cvr_county_total_ballots: 3067, benchmark_eavs_turnout_tot: 3067 }),
    baseRow({ geo_code: '13089', county_fips_2022: '13089', canonical_geo_label: 'DeKalb County, GA', cvr_county_total_ballots: 1440, benchmark_eavs_turnout_tot: 1440 }),
    baseRow({ geo_code: '13135', county_fips_2022: '13135', canonical_geo_label: 'Gwinnett County, GA', cvr_county_total_ballots: 83591, benchmark_eavs_turnout_tot: 84396 }),
  ]);
  const panel = panels[0]!;
  assert.match(panel.text, /2 exact matches/);
  assert.equal(panel.table!.rows[0]![5]!.text, '−805 (−0.95%)');
  assert.equal(panel.table!.rows[0]![6]!.text, 'Checks agree (within 1%)');
});

test('NULL, privacy-masked, mismatched trust-lane, multi-date, and non-general rows are never coerced to 0', () => {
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
  ];
  assert.deepEqual(buildReconciliationPanels(store, rows), []);
});

test('single-contest verified ratios render in dedicated single-race panel while multi-contest ratios are excluded', () => {
  const store = makeStore();
  const rows: Row[] = [
    // Valid single-contest row comparing ENR top votes with CVR and EAVS.
    baseRow({
      geo_code: '13003', county_fips_2022: '13003', canonical_geo_label: 'Atkinson County, GA',
      enr_n_contests: 1, enr_is_single_contest: true, enr_top_contest_votes: 1000,
      cvr_top_contest_ballots_evaluated: 1000, cvr_county_total_ballots: null,
      benchmark_eavs_turnout_tot: 1080,
      enr_vs_cvr_top_ratio: 1, enr_vs_eavs_turnout_ratio: 1000 / 1080,
      stage_reconciliation_status: 'rolloff_or_shortfall_gt_5pct',
    }),
    // Multi-contest row with top ratio MUST be excluded from single-race panel.
    baseRow({
      geo_code: '13089', county_fips_2022: '13089', canonical_geo_label: 'DeKalb County, GA',
      enr_n_contests: 5, enr_is_single_contest: false, enr_top_contest_votes: 500,
      cvr_top_contest_ballots_evaluated: 1000, cvr_county_total_ballots: null,
      benchmark_eavs_turnout_tot: null, enr_vs_cvr_top_ratio: 0.5,
      stage_reconciliation_status: 'enr_multi_contest_unguarded',
    }),
    // Non-official lane stays labeled clearly when shown.
    baseRow({
      geo_code: '13135', county_fips_2022: '13135', canonical_geo_label: 'Gwinnett County, GA',
      trust_lane: 'civic_reference', cvr_trust_lane: 'civic_reference',
      enr_n_contests: 1, enr_is_single_contest: true, enr_top_contest_votes: 2000,
      cvr_top_contest_ballots_evaluated: 1990, cvr_county_total_ballots: null,
      benchmark_eavs_turnout_tot: null, enr_vs_cvr_top_ratio: 2000 / 1990,
      stage_reconciliation_status: 'matched_within_5pct',
    }),
  ];

  const panels = buildReconciliationPanels(store, rows);
  assert.equal(panels.length, 1);
  const single = panels[0]!;
  assert.equal(single.id, 'reconciliation-single-race');
  assert.equal(single.table!.rows.length, 3, 'multi-contest DeKalb row must be excluded');
  assert.ok(single.table!.rows.every((r) => !r[0]!.text.includes('DeKalb')));
  assert.ok(single.table!.rows.some((r) => r[0]!.text.includes('civic or academic reference')));
  assert.match(single.text, /1 of 2 official single-race comparisons/);
  assert.match(single.text, /1 shows a gap above 5%/);
  assert.match(single.note!, /1 separate non-official check is kept apart/);
});
