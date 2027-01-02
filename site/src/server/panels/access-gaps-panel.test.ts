/**
 * Unit tests for Story 6 `/topics/equal-access` panels (`access-gaps-panel.ts`).
 * Covers k >= 11 suppression defense-in-depth, suppressed White reference blocking,
 * self-reported vs. modeled race-basis disclosure, NULL/sentinel handling, VRA § 203
 * scope separation + missingness reporting, and empty-table fallback.
 */
import assert from 'node:assert/strict';
import test from 'node:test';
import type { CoreStore, CountyYearRecord } from '../core-store.js';
import { buildAccessGapsPanels } from './access-gaps-panel.js';

function makeStore(counties: CountyYearRecord[] = []): CoreStore {
  const statesByAbbr = new Map([
    ['FL', { abbr: 'FL', name: 'Florida', fips: '12', isTerritory: false, eavsReportingGrain: 'county' }],
    ['NC', { abbr: 'NC', name: 'North Carolina', fips: '37', isTerritory: false, eavsReportingGrain: 'county' }],
    ['NY', { abbr: 'NY', name: 'New York', fips: '36', isTerritory: false, eavsReportingGrain: 'county' }],
    ['MS', { abbr: 'MS', name: 'Mississippi', fips: '28', isTerritory: false, eavsReportingGrain: 'county' }],
    ['CA', { abbr: 'CA', name: 'California', fips: '06', isTerritory: false, eavsReportingGrain: 'county' }],
    ['OH', { abbr: 'OH', name: 'Ohio', fips: '39', isTerritory: false, eavsReportingGrain: 'county' }],
  ]);
  const countiesByFips = new Map([
    ['12086', { fips: '12086', name: 'Miami-Dade County', stateAbbr: 'FL' }],
    ['12011', { fips: '12011', name: 'Broward County', stateAbbr: 'FL' }],
    ['37183', { fips: '37183', name: 'Wake County', stateAbbr: 'NC' }],
    ['36047', { fips: '36047', name: 'Kings County', stateAbbr: 'NY' }],
    ['28011', { fips: '28011', name: 'Bolivar County', stateAbbr: 'MS' }],
    ['06037', { fips: '06037', name: 'Los Angeles County', stateAbbr: 'CA' }],
    ['39049', { fips: '39049', name: 'Franklin County', stateAbbr: 'OH' }],
  ]);
  return {
    statesByAbbr,
    countiesByFips,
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

test('empty table and missing languageTowns degrade gracefully to []', async () => {
  const panels = await buildAccessGapsPanels(makeStore(), 2024, [], async () => []);
  assert.deepEqual(panels, []);
});

test('strictly excludes suppressed rows, k<11 numerators/complements, null counts, and rows without unsuppressed White reference', async () => {
  const rows = [
    // Valid county pair
    birdieRow({ race_group: 'white_nh', numerator_n: 500, denominator_n: 30000, rate_est: 0.0167, disparity_vs_white_pp: null, disparity_ci95_lo_pp: null, disparity_ci95_hi_pp: null }),
    birdieRow(),
    // Upstream-flagged suppressed row (even if a bug left numbers non-null)
    birdieRow({ geo_id: '12011', county_fips_2022: '12011', is_k11_suppressed: true, suppression_reason: 'k11_suppressed', numerator_n: 8, denominator_n: 200 }),
    // Defense-in-depth: unmarked small numerator (1..10) must be excluded
    birdieRow({ geo_id: '12011', county_fips_2022: '12011', race_group: 'hispanic', numerator_n: 5, denominator_n: 250, rate_est: 0.02, disparity_vs_white_pp: 0.5 }),
    // Defense-in-depth: unmarked small complement (den - num = 4) must be excluded
    birdieRow({ geo_id: '12011', county_fips_2022: '12011', race_group: 'asian_nh', numerator_n: 196, denominator_n: 200, rate_est: 0.98, disparity_vs_white_pp: 96.0 }),
    // Null count must never coerce to 0
    birdieRow({ geo_id: '12011', county_fips_2022: '12011', race_group: 'aian_other_nh', numerator_n: null, denominator_n: 300, rate_est: 0 }),
    // Disparity whose White reference row is suppressed must never render
    birdieRow({ State_Abbr: 'NC', Year: 2024, election_type: 'general', geo_id: '37183', county_fips_2022: '37183', outcome_metric: 'late_arrival_t3_t0_share', race_group: 'white_nh', is_k11_suppressed: true, suppression_reason: 'k11_suppressed', numerator_n: null, denominator_n: null, rate_est: null, disparity_vs_white_pp: null }),
    birdieRow({ State_Abbr: 'NC', Year: 2024, election_type: 'general', geo_id: '37183', county_fips_2022: '37183', outcome_metric: 'late_arrival_t3_t0_share', race_group: 'black_nh', numerator_n: 100, denominator_n: 500, rate_est: 0.2, disparity_vs_white_pp: 5.0 }),
    // Valid statewide row for summary
    birdieRow({ geo_level: 'state', geo_id: 'FL', county_fips_2022: null, race_group: 'white_nh', numerator_n: 11348, denominator_n: 1057412, rate_est: 0.0107, disparity_vs_white_pp: null, disparity_ci95_lo_pp: null, disparity_ci95_hi_pp: null }),
    birdieRow({ geo_level: 'state', geo_id: 'FL', county_fips_2022: null, race_group: 'black_nh', numerator_n: 2740, denominator_n: 118209, rate_est: 0.0232, disparity_vs_white_pp: 1.2447, disparity_ci95_lo_pp: 1.1582, disparity_ci95_hi_pp: 1.3342 }),
  ];
  const panels = await buildAccessGapsPanels(makeStore(), 2024, [], async () => rows);
  assert.equal(panels.length, 1);
  const p = panels[0]!;
  assert.equal(p.id, 'mail-outcome-gaps-by-race');
  assert.equal(p.table!.rows.length, 1);
  assert.equal(p.table!.rows[0]![0]!.text, 'Miami-Dade County, FL');
  assert.equal(p.table!.rows[0]![0]!.to, '/places/fl/12086');
  assert.equal(p.table!.rows[0]![4]!.text, 'Self-reported');
  assert.match(p.text, /Florida's 2020 primary election/);
  assert.match(p.text, /no modeled race estimates/);
  assert.match(p.note!, /5 of 10 entries in this file are hidden/);
  assert.doesNotMatch(p.note!, /caused|because of race/i);
  assert.doesNotMatch(JSON.stringify(p), /NaN|undefined|Broward|Wake/);
});

test('distinguishes modeled vs self-reported race basis and blocks cross-basis comparisons', async () => {
  const rows = [
    // Self-reported FL pair
    birdieRow({ race_group: 'white_nh', numerator_n: 500, denominator_n: 30000, rate_est: 0.0167, disparity_vs_white_pp: null }),
    birdieRow(),
    // Modeled NC pair with validation MAE
    birdieRow({ State_Abbr: 'NC', Year: 2024, election_type: 'general', geo_id: '37183', county_fips_2022: '37183', return_channel_scope: 'mail_only_excl_dropbox_uocava', outcome_metric: 'rej_objective_envelope_rate', estimator_method: 'birdie_imputed_v1', birdie_validation_mae_pp: 1.8, race_group: 'white_nh', numerator_n: 30, denominator_n: 1500, rate_est: 0.02, disparity_vs_white_pp: null, disparity_ci95_lo_pp: null, disparity_ci95_hi_pp: null }),
    birdieRow({ State_Abbr: 'NC', Year: 2024, election_type: 'general', geo_id: '37183', county_fips_2022: '37183', return_channel_scope: 'mail_only_excl_dropbox_uocava', outcome_metric: 'rej_objective_envelope_rate', estimator_method: 'birdie_imputed_v1', birdie_validation_mae_pp: 1.8, race_group: 'black_nh', numerator_n: 48, denominator_n: 1200, rate_est: 0.04, disparity_vs_white_pp: 2.0, disparity_ci95_lo_pp: 0.8, disparity_ci95_hi_pp: 3.2 }),
    // Mismatched estimator_method: modeled Broward row must NOT compare against self-reported Broward White row
    birdieRow({ geo_id: '12011', county_fips_2022: '12011', race_group: 'white_nh', estimator_method: 'self_reported_exact', numerator_n: 200, denominator_n: 20000, rate_est: 0.01, disparity_vs_white_pp: null }),
    birdieRow({ geo_id: '12011', county_fips_2022: '12011', race_group: 'black_nh', estimator_method: 'birdie_imputed_v1', numerator_n: 400, denominator_n: 15000, rate_est: 0.0267, disparity_vs_white_pp: 1.67 }),
  ];
  const panels = await buildAccessGapsPanels(makeStore(), 2024, [], async () => rows);
  const tableRows = panels[0]!.table!.rows;
  assert.equal(tableRows.length, 2);
  assert.equal(tableRows.find((r) => r[0]!.text === 'Miami-Dade County, FL')![4]!.text, 'Self-reported');
  assert.equal(tableRows.find((r) => r[0]!.text === 'Wake County, NC')![4]!.text, 'Modeled estimate');
  assert.match(panels[0]!.text, /never compared directly against self-reported reference groups/);
  assert.match(panels[0]!.text, /1\.8 points/);
  assert.match(panels[0]!.note!, /drop-box/);
});

test('VRA 203 panel weights by returned ballots, separates statewide scope, and reports missing counties without coercing to 0', async () => {
  const counties = [
    countyRec({
      stateAbbr: 'NY', fips: '36047', countyName: 'Kings County',
      languageTowns: { scope: 'county', count: 0, places: [], languages: [] },
      rates: { mail_rejection_rate: { value: 5000 / 80000, numerator: 5000, denominator: 80000, coverage: 1, missing: null } },
      censusShares: [{ label: 'Adults who speak limited English', share: 0.236, margin: 0.005 }],
      lifMailCure: true,
    }),
    countyRec({
      stateAbbr: 'MS', fips: '28011', countyName: 'Bolivar County',
      languageTowns: { scope: 'county', count: 0, places: [], languages: [] },
      rates: { mail_rejection_rate: { value: null, numerator: null, denominator: null, coverage: 0, missing: 'not_reported' } },
      lifMailCure: null,
    }),
    countyRec({
      stateAbbr: 'CA', fips: '06037', countyName: 'Los Angeles County',
      languageTowns: { scope: 'statewide', count: 0, places: [], languages: [] },
      rates: { mail_rejection_rate: { value: 10000 / 1000000, numerator: 10000, denominator: 1000000, coverage: 1, missing: null } },
    }),
    countyRec({
      stateAbbr: 'OH', fips: '39049', countyName: 'Franklin County',
      languageTowns: { scope: 'none', count: 0, places: [], languages: [] },
      rates: { mail_rejection_rate: { value: 1000 / 100000, numerator: 1000, denominator: 100000, coverage: 1, missing: null } },
    }),
  ];
  const panels = await buildAccessGapsPanels(makeStore(counties), 2024, counties, async () => []);
  assert.equal(panels.length, 1);
  const p = panels[0]!;
  assert.equal(p.id, 'vra203-mail-rejections');
  assert.equal(p.table!.rows.length, 1);
  assert.equal(p.table!.rows[0]![0]!.text, 'Kings County, NY');
  assert.equal(p.table!.rows[0]![0]!.to, '/places/ny/36047');
  assert.equal(p.table!.rows[0]![1]!.text, 'Spanish and Chinese');
  assert.equal(p.table!.rows[0]![5]!.text, 'Yes');
  assert.match(p.text, /6\.25% in 1 whole-county VRA Section 203 county/);
  assert.match(p.text, /1\.00% in 1 county in statewide-covered states/);
  assert.match(p.text, /1\.00% in 1 uncovered county/);
  assert.match(p.note!, /1 whole-county Section 203 county \(MS\) had no usable mail-rejection rate in 2024 and is left out rather than treated as zero/);
  assert.match(p.note!, /do not show why ballots were rejected/);
});
