/**
 * Unit tests for Story 6 `/topics/equal-access` panels (`access-gaps-panel.ts`).
 * Covers k >= 11 + <100% disclosure guards, negative disparities & zero-crossing CIs,
 * no serialized `"sort":null`, optional MAE column projection, offline catalog short-circuit,
 * modeled vs. self-reported basis disclosure, and VRA Section 203 scope/missingness honesty.
 */
import assert from 'node:assert/strict';
import test from 'node:test';
import type { CoreStore, CountyYearRecord } from '../core-store.js';
import { ACCESS_GAPS_OPTIONAL_COLUMNS, ACCESS_GAPS_TABLE_ALIAS, buildAccessGapsPanels } from './access-gaps-panel.js';

function makeStore(counties: CountyYearRecord[] = []): CoreStore {
  return {
    statesByAbbr: new Map([
      ['FL', { abbr: 'FL', name: 'Florida', fips: '12', isTerritory: false, eavsReportingGrain: 'county' }],
      ['NC', { abbr: 'NC', name: 'North Carolina', fips: '37', isTerritory: false, eavsReportingGrain: 'county' }],
      ['SC', { abbr: 'SC', name: 'South Carolina', fips: '45', isTerritory: false, eavsReportingGrain: 'county' }],
      ['NY', { abbr: 'NY', name: 'New York', fips: '36', isTerritory: false, eavsReportingGrain: 'county' }],
      ['MS', { abbr: 'MS', name: 'Mississippi', fips: '28', isTerritory: false, eavsReportingGrain: 'county' }],
      ['CA', { abbr: 'CA', name: 'California', fips: '06', isTerritory: false, eavsReportingGrain: 'county' }],
      ['OH', { abbr: 'OH', name: 'Ohio', fips: '39', isTerritory: false, eavsReportingGrain: 'county' }],
    ]),
    countiesByFips: new Map([
      ['12086', { fips: '12086', name: 'Miami-Dade County', stateAbbr: 'FL' }],
      ['12011', { fips: '12011', name: 'Broward County', stateAbbr: 'FL' }],
      ['37183', { fips: '37183', name: 'Wake County', stateAbbr: 'NC' }],
      ['36047', { fips: '36047', name: 'Kings County', stateAbbr: 'NY' }],
      ['28011', { fips: '28011', name: 'Bolivar County', stateAbbr: 'MS' }],
      ['06037', { fips: '06037', name: 'Los Angeles County', stateAbbr: 'CA' }],
      ['39049', { fips: '39049', name: 'Franklin County', stateAbbr: 'OH' }],
    ]),
    languageHelp: [
      { LEVEL: 'County', ST: '36', CNTY: '047', LANGUAGE: 'Hispanic' },
      { LEVEL: 'County', ST: '36', CNTY: '047', LANGUAGE: 'Chinese' },
    ],
    countiesByYear: new Map([[2024, counties]]),
  } as unknown as CoreStore;
}

function birdieRow(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    Year: 2020,
    election_type: 'primary',
    State_Abbr: 'FL',
    geo_level: 'county',
    geo_id: '12086',
    county_fips_2022: '12086',
    return_channel_scope: 'all_mail_absentee_county_agg',
    outcome_metric: 'rej_total_mail_rate',
    race_group: 'black_nh',
    estimator_method: 'self_reported_exact',
    denominator_n: 15274,
    numerator_n: 537,
    rate_est: 0.0352,
    disparity_vs_white_pp: 1.95,
    disparity_ci95_lo_pp: 1.63,
    disparity_ci95_hi_pp: 2.28,
    is_k11_suppressed: false,
    suppression_reason: 'none',
    birdie_validation_mae_pp: null,
    birdie_race_free_states_status: 'gated_on_tract_bg_priors',
    source_dataset_id: 'fl_healthy_elections_2020p_mail',
    ...overrides,
  };
}

function countyRec(overrides: Partial<CountyYearRecord>): CountyYearRecord {
  return {
    year: 2024,
    stateAbbr: 'NY',
    fips: '36047',
    countyName: 'Kings County',
    rates: {},
    censusShares: [],
    languageTowns: null,
    lifMailCure: null,
    ...overrides,
  } as unknown as CountyYearRecord;
}

test('default loader short-circuits offline when store.catalog lacks table, and custom loader projects optional columns', async () => {
  assert.deepEqual(await buildAccessGapsPanels(makeStore(), 2024, []), []);
  let seenCols: string[] | undefined;
  let seenOpts: string[] | undefined;
  await buildAccessGapsPanels(makeStore(), 2024, [], async (alias, cols, opts) => {
    assert.equal(alias, ACCESS_GAPS_TABLE_ALIAS);
    seenCols = cols;
    seenOpts = opts?.optionalColumns;
    return [];
  });
  for (const col of ACCESS_GAPS_OPTIONAL_COLUMNS) {
    assert.ok(seenCols?.includes(col), `missing projected optional column ${col}`);
    assert.ok(seenOpts?.includes(col), `missing optionalColumns entry ${col}`);
  }
});

test('excludes suppressed rows, k<11, 100% disclosure (15/15), null counts, and suppressed White refs; never emits sort:null', async () => {
  const rows = [
    birdieRow({ race_group: 'white_nh', numerator_n: 500, denominator_n: 30000, rate_est: 0.0167, disparity_vs_white_pp: null, disparity_ci95_lo_pp: null, disparity_ci95_hi_pp: null }),
    birdieRow({ disparity_ci95_lo_pp: null, disparity_ci95_hi_pp: null }),
    // Suppressed flag with leaked numbers
    birdieRow({ geo_id: '12011', county_fips_2022: '12011', is_k11_suppressed: true, suppression_reason: 'k11_suppressed', numerator_n: 8, denominator_n: 200 }),
    // Small numerator (1..10) & small complement (den - num < 11)
    birdieRow({ geo_id: '12011', county_fips_2022: '12011', race_group: 'hispanic', numerator_n: 5, denominator_n: 250, rate_est: 0.02, disparity_vs_white_pp: 0.5 }),
    birdieRow({ geo_id: '12011', county_fips_2022: '12011', race_group: 'asian_nh', numerator_n: 196, denominator_n: 200, rate_est: 0.98, disparity_vs_white_pp: 96.0 }),
    // Planted negative control: 100% attribute disclosure (15/15, complement = 0)
    birdieRow({ geo_id: '12011', county_fips_2022: '12011', race_group: 'aian_other_nh', numerator_n: 15, denominator_n: 15, rate_est: 1, disparity_vs_white_pp: 98.3 }),
    // Null count must never coerce to 0
    birdieRow({ geo_id: '12011', county_fips_2022: '12011', race_group: 'hispanic', numerator_n: null, denominator_n: 300, rate_est: 0 }),
    // Suppressed White reference row
    birdieRow({ State_Abbr: 'NC', Year: 2024, election_type: 'general', geo_id: '37183', county_fips_2022: '37183', return_channel_scope: 'mail_only_excl_dropbox_uocava', outcome_metric: 'late_arrival_t3_t0_share', race_group: 'white_nh', is_k11_suppressed: true, suppression_reason: 'k11_suppressed', numerator_n: null, denominator_n: null, rate_est: null, disparity_vs_white_pp: null }),
    birdieRow({ State_Abbr: 'NC', Year: 2024, election_type: 'general', geo_id: '37183', county_fips_2022: '37183', return_channel_scope: 'mail_only_excl_dropbox_uocava', outcome_metric: 'late_arrival_t3_t0_share', race_group: 'black_nh', numerator_n: 100, denominator_n: 500, rate_est: 0.2, disparity_vs_white_pp: 5.0 }),
    // All-zero final vs early slices (must NOT lump NC 2024 signature mismatch into early counts)
    birdieRow({ State_Abbr: 'NC', Year: 2024, election_type: 'general', geo_id: '37183', county_fips_2022: '37183', return_channel_scope: 'mail_only_excl_dropbox_uocava', outcome_metric: 'rej_signature_mismatch_rate', source_dataset_id: 'nc_absentee_panel_2024g_domestic_mail', race_group: 'white_nh', numerator_n: 0, denominator_n: 500, rate_est: 0, disparity_vs_white_pp: null }),
    birdieRow({ State_Abbr: 'NC', Year: 2024, election_type: 'general', geo_id: '37183', county_fips_2022: '37183', return_channel_scope: 'mail_only_excl_dropbox_uocava', outcome_metric: 'rej_signature_mismatch_rate', source_dataset_id: 'nc_absentee_panel_2024g_domestic_mail', race_group: 'black_nh', numerator_n: 0, denominator_n: 200, rate_est: 0, disparity_vs_white_pp: 0 }),
    birdieRow({ State_Abbr: 'SC', Year: 2026, election_type: 'general', geo_id: '45001', county_fips_2022: '45001', outcome_metric: 'rej_total_mail_rate', source_dataset_id: 'sc_absentee_race_2026g', race_group: 'white_nh', numerator_n: 0, denominator_n: 120, rate_est: 0, disparity_vs_white_pp: null }),
    birdieRow({ State_Abbr: 'SC', Year: 2026, election_type: 'general', geo_id: '45001', county_fips_2022: '45001', outcome_metric: 'rej_total_mail_rate', source_dataset_id: 'sc_absentee_race_2026g', race_group: 'black_nh', numerator_n: 0, denominator_n: 120, rate_est: 0, disparity_vs_white_pp: 0 }),
  ];
  const panels = await buildAccessGapsPanels(makeStore(), 2024, [], async () => rows);
  assert.equal(panels.length, 1);
  const p = panels[0]!;
  assert.equal(p.table!.rows.length, 1);
  assert.equal(p.table!.rows[0]![1]!.text, '2020 primary');
  assert.deepEqual(p.table!.rows[0]![7], { text: 'Not recorded', missing: true });
  assert.match(p.text, /no modeled race estimates/);
  assert.match(p.note!, /6 of 13 entries in this file are hidden/);
  assert.match(p.note!, /South Carolina 2026 general \(mail ballots rejected\) are from early counts/);
  assert.match(p.note!, /North Carolina 2024 general \(signature mismatch rejection\) show 0 recorded events\./);
  assert.match(p.note!, /Florida and South Carolina include drop boxes \(and Florida covers presidential primaries only\)/);
  assert.doesNotMatch(JSON.stringify(p), /NaN|undefined|null|Broward/);
});

test('retains negative disparities (cure_completion_rate) and zero-crossing CIs, with clean prose and no double negative', async () => {
  const rows = [
    birdieRow({ geo_level: 'state', geo_id: 'NC', county_fips_2022: null, State_Abbr: 'NC', Year: 2026, election_type: 'general', return_channel_scope: 'mail_only_excl_dropbox_uocava', outcome_metric: 'cure_completion_rate', race_group: 'white_nh', numerator_n: 221, denominator_n: 414, rate_est: 0.5338, disparity_vs_white_pp: null, disparity_ci95_lo_pp: null, disparity_ci95_hi_pp: null }),
    birdieRow({ geo_level: 'state', geo_id: 'NC', county_fips_2022: null, State_Abbr: 'NC', Year: 2026, election_type: 'general', return_channel_scope: 'mail_only_excl_dropbox_uocava', outcome_metric: 'cure_completion_rate', race_group: 'black_nh', numerator_n: 53, denominator_n: 101, rate_est: 0.5248, disparity_vs_white_pp: -0.9064, disparity_ci95_lo_pp: -11.6632, disparity_ci95_hi_pp: 9.7161 }),
    birdieRow({ State_Abbr: 'NC', Year: 2026, election_type: 'general', geo_id: '37183', county_fips_2022: '37183', return_channel_scope: 'mail_only_excl_dropbox_uocava', outcome_metric: 'cure_completion_rate', race_group: 'white_nh', numerator_n: 221, denominator_n: 414, rate_est: 0.5338, disparity_vs_white_pp: null, disparity_ci95_lo_pp: null, disparity_ci95_hi_pp: null }),
    birdieRow({ State_Abbr: 'NC', Year: 2026, election_type: 'general', geo_id: '37183', county_fips_2022: '37183', return_channel_scope: 'mail_only_excl_dropbox_uocava', outcome_metric: 'cure_completion_rate', race_group: 'black_nh', numerator_n: 53, denominator_n: 101, rate_est: 0.5248, disparity_vs_white_pp: -0.9064, disparity_ci95_lo_pp: -11.6632, disparity_ci95_hi_pp: 9.7161 }),
  ];
  const [p] = await buildAccessGapsPanels(makeStore(), 2024, [], async () => rows);
  assert.ok(p);
  assert.match(p.text, /0\.9 points lower than White voters, 95% range \u221211\.7 points to \+9\.7 points/);
  assert.doesNotMatch(p.text, /-\d+\.\d+\s*pts|\u2212\d+\.\d+\s*points\s+lower/);
  assert.equal(p.table!.rows[0]![6]!.text, '\u22120.9 pts');
  assert.equal(p.table!.rows[0]![6]!.sort, -0.9064);
  assert.equal(p.table!.rows[0]![7]!.text, '\u221211.7 pts to +9.7 pts');
  assert.equal(p.table!.rows[0]![7]!.sort, -11.6632);
  assert.doesNotMatch(p.note!, /exclude voters recorded as Hispanic.*South Carolina/);
});

test('distinguishes modeled (fractional counts allowed) vs self-reported race basis and blocks cross-basis comparisons', async () => {
  const rows = [
    birdieRow({ race_group: 'white_nh', numerator_n: 500, denominator_n: 30000, rate_est: 0.0167, disparity_vs_white_pp: null }),
    birdieRow(),
    birdieRow({ State_Abbr: 'NC', Year: 2024, election_type: 'general', geo_id: '37183', county_fips_2022: '37183', return_channel_scope: 'mail_only_excl_dropbox_uocava', outcome_metric: 'rej_objective_envelope_rate', estimator_method: 'birdie_imputed_v1', birdie_validation_mae_pp: 1.8, race_group: 'white_nh', numerator_n: 30.4, denominator_n: 1500, rate_est: 0.0203, disparity_vs_white_pp: null }),
    birdieRow({ State_Abbr: 'NC', Year: 2024, election_type: 'general', geo_id: '37183', county_fips_2022: '37183', return_channel_scope: 'mail_only_excl_dropbox_uocava', outcome_metric: 'rej_objective_envelope_rate', estimator_method: 'birdie_imputed_v1', birdie_validation_mae_pp: 1.8, race_group: 'black_nh', numerator_n: 48.2, denominator_n: 1200, rate_est: 0.0402, disparity_vs_white_pp: 2.0, disparity_ci95_lo_pp: 0.8, disparity_ci95_hi_pp: 3.2 }),
    // Mismatched basis must NOT compare
    birdieRow({ geo_id: '12011', county_fips_2022: '12011', race_group: 'white_nh', estimator_method: 'self_reported_exact', numerator_n: 200, denominator_n: 20000, rate_est: 0.01, disparity_vs_white_pp: null }),
    birdieRow({ geo_id: '12011', county_fips_2022: '12011', race_group: 'black_nh', estimator_method: 'birdie_imputed_v1', numerator_n: 400, denominator_n: 15000, rate_est: 0.0267, disparity_vs_white_pp: 1.67 }),
  ];
  const [p] = await buildAccessGapsPanels(makeStore(), 2024, [], async () => rows);
  assert.ok(p);
  assert.equal(p.table!.rows.length, 2);
  assert.match(p.text, /never compared directly against self-reported reference groups/);
  assert.match(p.text, /1\.8 points/);
  assert.doesNotMatch(p.note!, /where voters report race when registering/);
});

test('VRA Section 203 panel uses full names, cut-list honesty, dynamic scopes, and Not-required guard', async () => {
  const counties = [
    countyRec({ stateAbbr: 'NY', fips: '36047', countyName: 'Kings County', languageTowns: { scope: 'county', count: 0, places: [], languages: [] }, rates: { mail_rejection_rate: { value: 5000 / 80000, numerator: 5000, denominator: 80000, coverage: 1, missing: null } }, censusShares: [{ label: 'Adults who speak limited English', share: 0.236, margin: 0.005 }], lifMailCure: true }),
    countyRec({ stateAbbr: 'MS', fips: '28011', countyName: 'Bolivar County', languageTowns: { scope: 'county', count: 0, places: [], languages: [] }, rates: { mail_rejection_rate: { value: null, numerator: null, denominator: null, coverage: 0, missing: 'not_reported' } } }),
    countyRec({ stateAbbr: 'CA', fips: '06037', countyName: 'Los Angeles County', languageTowns: { scope: 'statewide', count: 0, places: [], languages: [] }, rates: { mail_rejection_rate: { value: 10000 / 1000000, numerator: 10000, denominator: 1000000, coverage: 1, missing: null } } }),
    countyRec({ stateAbbr: 'OH', fips: '39049', countyName: 'Franklin County', languageTowns: { scope: 'none', count: 0, places: [], languages: [] }, rates: { mail_rejection_rate: { value: 1000 / 100000, numerator: 1000, denominator: 100000, coverage: 1, missing: null } } }),
  ];
  const [p] = await buildAccessGapsPanels(makeStore(counties), 2024, counties, async () => []);
  assert.ok(p);
  assert.match(p.text, /Voting Rights Act Section 203/);
  assert.match(p.text, /highest-rejection whole-county Section 203 county/);
  assert.match(p.note!, /California is grouped under statewide coverage/);
  assert.match(p.note!, /\(Mississippi\) had no usable mail-rejection rate in 2024/);
  assert.doesNotMatch(JSON.stringify(p), /NaN|undefined|null/);
  // Without statewide-covered rows, omit statewide wording cleanly.
  const [noSw] = await buildAccessGapsPanels(makeStore(counties.filter((c) => c.stateAbbr !== 'CA')), 2024, counties.filter((c) => c.stateAbbr !== 'CA'), async () => []);
  assert.doesNotMatch(noSw!.note!, /statewide-covered/);
  // Whole-county row missing from store.languageHelp renders "Not listed" (missing: true), never "Not required".
  const unlisted = [countyRec({ stateAbbr: 'MS', fips: '28011', countyName: 'Bolivar County', languageTowns: { scope: 'county', count: 0, places: [], languages: [] }, rates: { mail_rejection_rate: { value: 200 / 10000, numerator: 200, denominator: 10000, coverage: 1, missing: null } } })];
  const [unlistedPanel] = await buildAccessGapsPanels(makeStore(unlisted), 2024, unlisted, async () => []);
  assert.deepEqual(unlistedPanel!.table!.rows[0]![1], { text: 'Not listed', missing: true });
});
