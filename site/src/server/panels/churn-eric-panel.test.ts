import assert from 'node:assert/strict';
import test from 'node:test';
import type { CoreStore } from '../core-store.js';
import { churnEricPanels, computeLeaveOneOutLeverage, summarizeUtahCohorts, type ChurnEricTableLoader } from './churn-eric-panel.js';
import type { Row } from '../topic-panels.js';

function makeStore(countyYearOverrides: Record<string, Record<string, unknown>> = {}): CoreStore {
  const states = [
    ['CA', 'California'], ['CO', 'Colorado'], ['DC', 'District of Columbia'], ['FL', 'Florida'],
    ['IL', 'Illinois'], ['MD', 'Maryland'], ['PR', 'Puerto Rico'], ['TX', 'Texas'], ['UT', 'Utah'], ['VA', 'Virginia'],
  ] as const;
  return {
    statesByAbbr: new Map(
      states.map(([abbr, name]) => [abbr, { abbr, name, isTerritory: abbr === 'PR', eavsReportingGrain: 'county' }]),
    ),
    countiesByFips: new Map([
      ['06039', { fips: '06039', name: 'Madera County', stateAbbr: 'CA' }],
      ['06081', { fips: '06081', name: 'San Mateo County', stateAbbr: 'CA' }],
      ['11001', { fips: '11001', name: 'District of Columbia', stateAbbr: 'DC' }],
      ['17127', { fips: '17127', name: 'Massac County', stateAbbr: 'IL' }],
      ['48011', { fips: '48011', name: 'Armstrong County', stateAbbr: 'TX' }],
    ]),
    countyYearMap: new Map(Object.entries(countyYearOverrides)),
  } as unknown as CoreStore;
}

const loaderFor = (tables: Record<string, Row[]>): ChurnEricTableLoader => async (name) => tables[name] ?? [];

test('churnEricPanels returns empty cleanly without hitting network when catalog lacks tables or tables are empty', async () => {
  assert.deepEqual(await churnEricPanels(makeStore()), []);
  assert.deepEqual(await churnEricPanels(makeStore(), loaderFor({})), []);
});

test('churn panel enforces CoreStore corrections, D.C. counting, separate missing obs/exp notes, and Utah k>=11 guard', async () => {
  const store = makeStore({
    '2024:06085': { heldBack: { counts: ['removed'], official: {} }, rates: {} },
    '2024:06069': { heldBack: null, rates: { purge_rate: { missing: 'inconsistent' } } },
  });
  const martRows: Row[] = [
    // Valid clean elevated flagged county (2x+ excess)
    {
      Year: 2024, State_Abbr: 'CA', county_fips_2022: '06039',
      has_upstream_errata_flag: false, is_partial_county_reporting: false,
      voter_churn_rate: 0.30, sentinel_expected_churn_rate: 0.12,
      sentinel_churn_anomaly_z: 6.4, sentinel_churn_anomaly_flag: true, excess_purge_anomaly_flag: true,
    },
    // Valid clean non-flagged D.C. row (ensures "1 state and D.C.", not "2 states")
    {
      Year: 2024, State_Abbr: 'DC', county_fips_2022: '11001',
      has_upstream_errata_flag: false, is_partial_county_reporting: false,
      voter_churn_rate: 0.21, sentinel_expected_churn_rate: 0.20,
      sentinel_churn_anomaly_z: 0.3, sentinel_churn_anomaly_flag: false, excess_purge_anomaly_flag: false,
    },
    // Valid clean non-flagged county
    {
      Year: 2024, State_Abbr: 'CA', county_fips_2022: '06081',
      has_upstream_errata_flag: false, is_partial_county_reporting: false,
      voter_churn_rate: 0.08, sentinel_expected_churn_rate: 0.14,
      sentinel_churn_anomaly_z: -1.2, sentinel_churn_anomaly_flag: false, excess_purge_anomaly_flag: false,
    },
    // Flagged county at or below expected rate (excluded from table, disclosed)
    {
      Year: 2024, State_Abbr: 'TX', county_fips_2022: '48011',
      has_upstream_errata_flag: false, is_partial_county_reporting: false,
      voter_churn_rate: 0.13, sentinel_expected_churn_rate: 0.15,
      sentinel_churn_anomaly_z: 1.7, sentinel_churn_anomaly_flag: true, excess_purge_anomaly_flag: false,
    },
    // Upstream errata flagged county (must be excluded and disclosed)
    {
      Year: 2024, State_Abbr: 'IL', county_fips_2022: '17127',
      has_upstream_errata_flag: true, is_partial_county_reporting: false,
      voter_churn_rate: 0.45, sentinel_expected_churn_rate: 0.14,
      sentinel_churn_anomaly_z: 9.4, sentinel_churn_anomaly_flag: true, excess_purge_anomaly_flag: true,
    },
    // Planted negative controls: CoreStore heldBack 'removed' and purge_rate inconsistent
    {
      Year: 2024, State_Abbr: 'CA', county_fips_2022: '06085',
      has_upstream_errata_flag: false, is_partial_county_reporting: false,
      voter_churn_rate: 0.42, sentinel_expected_churn_rate: 0.12,
      sentinel_churn_anomaly_z: 8.5, sentinel_churn_anomaly_flag: true, excess_purge_anomaly_flag: true,
    },
    {
      Year: 2024, State_Abbr: 'CA', county_fips_2022: '06069',
      has_upstream_errata_flag: false, is_partial_county_reporting: false,
      voter_churn_rate: 0.40, sentinel_expected_churn_rate: 0.12,
      sentinel_churn_anomaly_z: 8.1, sentinel_churn_anomaly_flag: true, excess_purge_anomaly_flag: true,
    },
    // Sentinel negative observed rate (distinct missing-obs note)
    {
      Year: 2024, State_Abbr: 'TX', county_fips_2022: '48001',
      has_upstream_errata_flag: false, is_partial_county_reporting: false,
      voter_churn_rate: -99, sentinel_expected_churn_rate: 0.14,
      sentinel_churn_anomaly_z: 5.0, sentinel_churn_anomaly_flag: true,
    },
    // Territory row (excluded)
    {
      Year: 2024, State_Abbr: 'PR', county_fips_2022: '72001',
      has_upstream_errata_flag: false, is_partial_county_reporting: false,
      voter_churn_rate: 0.50, sentinel_expected_churn_rate: 0.10,
      sentinel_churn_anomaly_z: 8.0, sentinel_churn_anomaly_flag: true,
    },
    // Null expected rate (distinct missing-exp note)
    {
      Year: 2024, State_Abbr: 'TX', county_fips_2022: '48003',
      has_upstream_errata_flag: false, is_partial_county_reporting: false,
      voter_churn_rate: 0.12, sentinel_expected_churn_rate: null,
      sentinel_churn_anomaly_z: 3.4, sentinel_churn_anomaly_flag: true,
    },
  ];
  const utRows: Row[] = [
    {
      Year: 2026, State_Abbr: 'UT', snapshot_date: '2026-07-01', is_all_suppressed: false,
      removal_reason: 'voters_removed_public', panel_removal_records: 150, k_suppressed: false,
      gold_overlap_guard: 'do_not_union_with_ut_nvra_monthly',
    },
    {
      Year: 2026, State_Abbr: 'UT', snapshot_date: 'bad-date', is_all_suppressed: false,
      removal_reason: 'voters_removed_public', panel_removal_records: 500, k_suppressed: false,
      gold_overlap_guard: 'do_not_union_with_ut_nvra_monthly',
    },
    {
      Year: 2026, State_Abbr: 'UT', snapshot_date: '2026-07-01', is_all_suppressed: false,
      removal_reason: 'voters_removed_private', panel_removal_records: 5, k_suppressed: false,
      gold_overlap_guard: 'do_not_union_with_ut_nvra_monthly',
    },
    {
      Year: 2026, State_Abbr: 'UT', snapshot_date: null, is_all_suppressed: true,
      removal_reason: 'ALL_SUPPRESSED', panel_removal_records: null, k_suppressed: true,
      gold_overlap_guard: 'do_not_union_with_ut_nvra_monthly',
    },
    {
      Year: 2026, State_Abbr: 'UT', snapshot_date: '2026-07-01', is_all_suppressed: false,
      removal_reason: 'voters_removed_public', panel_removal_records: 9999, k_suppressed: false,
      gold_overlap_guard: 'WRONG_GUARD',
    },
  ];

  const [panel] = await churnEricPanels(store, loaderFor({ 'mart-3-list-maintenance-policy': martRows, 'ut-nvra-panel-cohorts': utRows }));
  assert.ok(panel);
  assert.equal(panel.id, 'expected-churn-vs-removals');
  assert.equal(panel.table?.columns.length, 5);
  assert.equal(panel.table?.rows.length, 1);
  assert.equal(panel.table?.rows[0]?.[0]?.text, 'Madera County, California');
  assert.equal(panel.table?.rows[0]?.[4]?.text, 'Unusual, not proven wrong');
  for (const row of panel.table?.rows ?? []) {
    for (const cell of row) assert.notEqual(cell.sort, null);
  }
  assert.doesNotMatch(JSON.stringify(panel), /Massac|06085|06069|purge|fraud|\bNaN\b|\bundefined\b/i);
  assert.match(panel.text, /in 2 states and D\.C\./);
  assert.match(panel.text, /1 county stood out well above expected, including 1 county above twice that mark/i);
  assert.match(panel.note ?? '', /3 other flagged county records were left out because of any known survey error or partial reporting/i);
  assert.match(panel.note ?? '', /1 flagged county lacked a usable observed removal rate/i);
  assert.match(panel.note ?? '', /1 flagged county lacked a matching expected rate from moves and deaths/i);
  assert.match(panel.note ?? '', /1 flagged county sat at or below its expected rate/i);
  assert.match(panel.note ?? '', /Utah’s Jul 2026 snapshots \(150 public\)/);
  assert.match(panel.note ?? '', /privacy class, not removal reason/i);
  assert.match(panel.note ?? '', /2 cells are hidden under privacy rules for groups under 11 \(including 1 pooled row\)/i);
  assert.doesNotMatch(panel.note ?? '', /9,999|500/);
});

test('summarizeUtahCohorts returns null when only suppressed or undated rows exist', () => {
  assert.equal(
    summarizeUtahCohorts([
      {
        State_Abbr: 'UT', snapshot_date: '2026-07-01', is_all_suppressed: false,
        removal_reason: 'voters_removed_public', panel_removal_records: 4,
        k_suppressed: false, gold_overlap_guard: 'do_not_union_with_ut_nvra_monthly',
      },
      {
        State_Abbr: 'UT', snapshot_date: '', is_all_suppressed: false,
        removal_reason: 'voters_removed_public', panel_removal_records: 40,
        k_suppressed: false, gold_overlap_guard: 'do_not_union_with_ut_nvra_monthly',
      },
    ]),
    null,
  );
});

test('ERIC panel computes annualized shifts, singular control phrasing, leave-one-out leverage, and excludes MD county double counts', async () => {
  const ericRows: Row[] = [
    {
      State_Abbr: 'FL', geo_level: 'county', Year: 2019, Month: 1, period_granularity: 'monthly',
      period_start_date: '2019-01-01', period_end_date: '2019-01-31',
      eric_treatment_group: 'eric_exit_2023', eric_membership_status: 'pre_eric_join',
      eric_exit_date: '2023-03-06', removed_total: 1000, removed_nvra_mail_verif: null,
    },
    {
      State_Abbr: 'FL', geo_level: 'county', Year: 2022, Month: 1, period_granularity: 'monthly',
      period_start_date: '2022-01-01', period_end_date: '2022-01-31',
      eric_treatment_group: 'eric_exit_2023', eric_membership_status: 'active_eric',
      eric_exit_date: '2023-03-06', removed_total: 5000, removed_nvra_mail_verif: null,
    },
    {
      State_Abbr: 'FL', geo_level: 'county', Year: 2024, Month: 1, period_granularity: 'monthly',
      period_start_date: '2024-01-01', period_end_date: '2024-01-31',
      eric_treatment_group: 'eric_exit_2023', eric_membership_status: 'ex_eric',
      eric_exit_date: '2023-03-06', removed_total: 5000, removed_nvra_mail_verif: null,
    },
    {
      State_Abbr: 'VA', geo_level: 'state', Year: 2022, Month: null, period_granularity: 'annual_sep_aug',
      period_start_date: '2021-09-01', period_end_date: '2022-08-31',
      eric_treatment_group: 'eric_exit_2023', eric_membership_status: 'active_eric',
      eric_exit_date: '2023-05-11', removed_total: 100000, removed_nvra_mail_verif: null,
    },
    {
      State_Abbr: 'VA', geo_level: 'state', Year: 2023, Month: null, period_granularity: 'annual_sep_aug',
      period_start_date: '2022-09-01', period_end_date: '2023-08-31',
      eric_treatment_group: 'eric_exit_2023', eric_membership_status: 'transition_exit_year',
      eric_exit_date: '2023-05-11', removed_total: 999999, removed_nvra_mail_verif: null,
    },
    {
      State_Abbr: 'VA', geo_level: 'state', Year: 2024, Month: null, period_granularity: 'annual_sep_aug',
      period_start_date: '2023-09-01', period_end_date: '2024-08-31',
      eric_treatment_group: 'eric_exit_2023', eric_membership_status: 'ex_eric',
      eric_exit_date: '2023-05-11', removed_total: 220000, removed_nvra_mail_verif: 60000,
    },
    {
      State_Abbr: 'MD', geo_level: 'state', Year: 2022, Month: 1, period_granularity: 'monthly',
      period_start_date: '2022-01-01', period_end_date: '2022-01-31',
      eric_treatment_group: 'eric_active_control', eric_membership_status: 'active_eric',
      eric_exit_date: null, removed_total: 20000, removed_nvra_mail_verif: 5000,
    },
    {
      State_Abbr: 'MD', geo_level: 'county', Year: 2022, Month: 1, period_granularity: 'monthly',
      period_start_date: '2022-01-01', period_end_date: '2022-01-31',
      eric_treatment_group: 'eric_active_control', eric_membership_status: 'active_eric',
      eric_exit_date: null, removed_total: 88888, removed_nvra_mail_verif: null,
    },
    {
      State_Abbr: 'MD', geo_level: 'state', Year: 2024, Month: 1, period_granularity: 'monthly',
      period_start_date: '2024-01-01', period_end_date: '2024-01-31',
      eric_treatment_group: 'eric_active_control', eric_membership_status: 'active_eric',
      eric_exit_date: null, removed_total: 18000, removed_nvra_mail_verif: 4000,
    },
    {
      State_Abbr: 'CO', geo_level: 'county', Year: 2026, Month: 11, period_granularity: 'monthly',
      period_start_date: '2026-11-01', period_end_date: '2026-11-30',
      eric_treatment_group: 'eric_active_control', eric_membership_status: 'active_eric',
      eric_exit_date: null, removed_total: null, removed_nvra_mail_verif: null,
    },
  ];

  const [panel] = await churnEricPanels(makeStore(), loaderFor({ 'eric-exit-multistate-panel-2009-2026': ericRows }));
  assert.ok(panel);
  assert.equal(panel.id, 'eric-exit-state-panel');
  assert.equal(panel.table?.rows.length, 3);
  assert.equal(panel.table?.rows[0]?.[2]?.text, '60,000');
  assert.equal(panel.table?.rows[1]?.[4]?.text, '+120.0%');
  assert.equal(panel.table?.rows[2]?.[2]?.text, '240,000');
  assert.match(panel.text, /alongside 1 state that stayed\./);
  assert.match(panel.text, /Virginia accounts for 100\.0% of the combined yearly change\./);
  assert.match(panel.text, /Without Virginia, the other state averaged 60,000/);
  assert.match(panel.note ?? '', /exit year is kept out/i);
  assert.match(panel.note ?? '', /Colorado has voter counts only/i);
  assert.match(panel.note ?? '', /0 of 1 member year and 1 of 1 after leaving/i);
  assert.doesNotMatch(panel.text, /\bcaused\b|\bled to\b|pooled annualized|purge/i);
});

test('computeLeaveOneOutLeverage detects sign reversal and sorts drivers by absolute share descending', () => {
  const result = computeLeaveOneOutLeverage([
    {
      abbr: 'FL', isExit: true, exitDate: '2023-03-06', isMonthly: true,
      before: { count: 1, sum: 100, annualized: 100, firstStart: '', lastEnd: '', nvraCycles: 0, nvraSum: 0 },
      after: { count: 1, sum: 90, annualized: 90, firstStart: '', lastEnd: '', nvraCycles: 0, nvraSum: 0 },
      transitionCount: 0, preJoinCount: 0, pctChange: -0.1,
    },
    {
      abbr: 'VA', isExit: true, exitDate: '2023-05-11', isMonthly: false,
      before: { count: 1, sum: 50, annualized: 50, firstStart: '', lastEnd: '', nvraCycles: 0, nvraSum: 0 },
      after: { count: 1, sum: 100, annualized: 100, firstStart: '', lastEnd: '', nvraCycles: 0, nvraSum: 0 },
      transitionCount: 0, preJoinCount: 0, pctChange: 1.0,
    },
  ]);
  assert.ok(result);
  assert.equal(result.drivers[0]?.abbr, 'VA');
  assert.equal(result.drivers[0]?.reverses, true);

  const multi = computeLeaveOneOutLeverage([
    {
      abbr: 'MO', isExit: true, exitDate: '2023-03-06', isMonthly: false,
      before: { count: 1, sum: 100, annualized: 100, firstStart: '', lastEnd: '', nvraCycles: 0, nvraSum: 0 },
      after: { count: 1, sum: 120, annualized: 120, firstStart: '', lastEnd: '', nvraCycles: 0, nvraSum: 0 },
      transitionCount: 0, preJoinCount: 0, pctChange: 0.2,
    },
    {
      abbr: 'VA', isExit: true, exitDate: '2023-05-11', isMonthly: false,
      before: { count: 1, sum: 100, annualized: 100, firstStart: '', lastEnd: '', nvraCycles: 0, nvraSum: 0 },
      after: { count: 1, sum: 30, annualized: 30, firstStart: '', lastEnd: '', nvraCycles: 0, nvraSum: 0 },
      transitionCount: 0, preJoinCount: 0, pctChange: -0.7,
    },
    {
      abbr: 'FL', isExit: true, exitDate: '2023-03-06', isMonthly: true,
      before: { count: 1, sum: 100, annualized: 100, firstStart: '', lastEnd: '', nvraCycles: 0, nvraSum: 0 },
      after: { count: 1, sum: 160, annualized: 160, firstStart: '', lastEnd: '', nvraCycles: 0, nvraSum: 0 },
      transitionCount: 0, preJoinCount: 0, pctChange: 0.6,
    },
  ]);
  assert.ok(multi);
  assert.deepEqual(multi.drivers.map((d) => d.abbr), ['FL', 'MO']);
});
