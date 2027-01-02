// Unit tests for Story 5 (`/topics/money`): same-size peer comparison, general-government proxy & contract-ceiling
// exclusions, operating-vs-capital separation, NULL/zero denominator guards, grant overlap, and empty fallback.
import assert from 'node:assert/strict';
import test from 'node:test';
import { UNUSUAL } from '../../inconsistent.js';
import { buildCoreStoreFromTables } from '../data-service.js';
import { clearDdkCacheForTest, configureDdkClientForTest } from '../ddk-client.js';
import { MONEY_OUTLIERS_PANEL_ID, moneyOutliersPanels, type MoneyOutliersLoader } from './money-outliers-panel.js';

type Row = Record<string, unknown>;

const store = buildCoreStoreFromTables({
  dimStates: [
    { State_Abbr: 'NY', state_fips: '36', state_full: 'New York', is_territory: false },
    { State_Abbr: 'WI', state_fips: '55', state_full: 'Wisconsin', is_territory: false },
  ],
  dimCounties: [
    { county_fips_2022: '36025', State_Abbr: 'NY', county_name: 'DELAWARE COUNTY' },
    { county_fips_2022: '36115', State_Abbr: 'NY', county_name: 'WASHINGTON COUNTY' },
  ],
  errataRows: [],
  ericTimeline: [],
});

function nyRow(idx: number, overrides: Row = {}): Row {
  const fips = String(36031 + idx * 2).padStart(5, '0');
  return {
    Year: 2024,
    State_Abbr: 'NY',
    county_fips_2022: fips,
    county_name: `COUNTY ${idx}`,
    source_system: 'ny_osc_st3',
    coa_scope_grade: 'election_only',
    authority_coverage_tier: 'county_gov_full_authority',
    spend_basis: 'actual_expenditure',
    cost_class: 'split_op_cap',
    election_spend_total_usd: 1_000_000,
    eavs_active_voters: 50_000,
    cycle4_window_start_year: 2021,
    cycle4_years_observed: 4,
    cycle4_operating_spend_usd: 3_600_000,
    cycle4_capital_spend_usd: 200_000,
    cycle4_total_spend_usd: 3_800_000,
    cycle4_operating_spend_per_active_voter: 18,
    cycle4_total_spend_per_active_voter: 19,
    is_headline_comparable: true,
    is_preferred_source: true,
    eavs_denominator_anomaly_flag: false,
    data_quality_flag: null,
    ...overrides,
  };
}

function loaderFrom(budgets: Row[], mart6: Row[] = []): MoneyOutliersLoader {
  return async (table) => {
    if (table === 'county-election-budgets-harmonized') return budgets;
    if (table === 'mart-6-governance-finance-shocks') return mart6;
    return [];
  };
}

test('empty or all-excluded budget tables return [] without crashing', async () => {
  assert.deepEqual(await moneyOutliersPanels(store, loaderFrom([])), []);
  assert.deepEqual(
    await moneyOutliersPanels(
      store,
      loaderFrom([nyRow(1, { coa_scope_grade: 'general_admin_proxy', State_Abbr: 'WI', county_fips_2022: '55001' })]),
    ),
    [],
  );
});

test('excludes general-government proxies, contract ceilings, null/zero voters, negative totals, and duplicate conflicts', async () => {
  const peerBase = Array.from({ length: 12 }, (_, i) =>
    nyRow(i + 1, {
      cycle4_total_spend_per_active_voter: 18 + (i % 3),
      cycle4_operating_spend_per_active_voter: 17 + (i % 3),
    }),
  );
  const budgets: Row[] = [
    ...peerBase,
    // Low & high dedicated-budget outliers in same size band (25k–99,999 voters)
    nyRow(20, {
      county_fips_2022: '36115',
      county_name: 'WASHINGTON COUNTY',
      cycle4_total_spend_per_active_voter: 9.5,
      cycle4_operating_spend_per_active_voter: 9,
      cycle4_capital_spend_usd: 100_000,
      cycle4_total_spend_usd: 1_900_000,
    }),
    nyRow(21, {
      county_fips_2022: '36079',
      county_name: 'PUTNAM COUNTY',
      cycle4_total_spend_per_active_voter: 32,
      cycle4_operating_spend_per_active_voter: 31,
      cycle4_capital_spend_usd: 200_000,
      cycle4_total_spend_usd: 6_400_000,
    }),
    // Capital-driven flip: total is higher than peers, operating is typical!
    nyRow(22, {
      county_fips_2022: '36025',
      county_name: 'DELAWARE COUNTY',
      cycle4_total_spend_per_active_voter: 26,
      cycle4_operating_spend_per_active_voter: 18.5,
      cycle4_capital_spend_usd: 1_500_000,
      cycle4_total_spend_usd: 5_200_000,
    }),
    // Must be strictly excluded:
    nyRow(30, { State_Abbr: 'WI', county_fips_2022: '55001', coa_scope_grade: 'general_admin_proxy', cycle4_total_spend_per_active_voter: 991 }),
    nyRow(31, { county_fips_2022: '36199', award_or_paid_basis: 'contract_ceiling_award', cycle4_total_spend_per_active_voter: 882 }),
    nyRow(38, { county_fips_2022: '36187', spend_basis: 'contract_ceiling_award', cycle4_total_spend_per_active_voter: 883 }),
    nyRow(32, { county_fips_2022: '36197', eavs_active_voters: 0, cycle4_total_spend_per_active_voter: 773 }),
    nyRow(33, { county_fips_2022: '36195', eavs_active_voters: null, cycle4_total_spend_per_active_voter: 664 }),
    nyRow(34, { county_fips_2022: '36193', election_spend_total_usd: -500, cycle4_total_spend_per_active_voter: 551 }),
    nyRow(35, { county_fips_2022: '36191', eavs_denominator_anomaly_flag: true, cycle4_total_spend_per_active_voter: 442 }),
    // Conflicting duplicate FIPS
    nyRow(36, { county_fips_2022: '36189', cycle4_total_spend_per_active_voter: 1 }),
    nyRow(37, { county_fips_2022: '36189', cycle4_total_spend_per_active_voter: 331 }),
    // Same-year 2020 budget for Delaware County and Washington County grant shares (must NOT be summed with 2024!)
    nyRow(50, { Year: 2020, county_fips_2022: '36025', election_spend_total_usd: 500_000, cycle4_total_spend_per_active_voter: 15 }),
    nyRow(51, { Year: 2020, county_fips_2022: '36115', election_spend_total_usd: 400_000, cycle4_total_spend_per_active_voter: 10 }),
  ];
  const mart6: Row[] = [
    // Overlapping 2020 IRS 990 + CTCL: MUST use IRS 990 ($100k = 20%), NOT $100k + $95k = $195k!
    { Year: 2020, State_Abbr: 'NY', county_fips_2022: '36025', irs990_election_grants_usd: 100_000, ctcl_grant_amount_usd: 95_000 },
    // Sub-0.5% share + $999,600 rounding check ($1.0M, never $1000k)
    { Year: 2020, State_Abbr: 'NY', county_fips_2022: '36115', irs990_election_grants_usd: 1_000, ctcl_grant_amount_usd: null },
    { Year: 2024, State_Abbr: 'NY', county_fips_2022: '36025', irs990_election_grants_usd: 999_600, hava_state_total_award_amount: 1_369_621 },
  ];

  const [panel] = await moneyOutliersPanels(store, loaderFrom(budgets, mart6));
  assert.ok(panel);
  assert.equal(panel.id, MONEY_OUTLIERS_PANEL_ID);
  assert.doesNotMatch(JSON.stringify(panel), /NaN|undefined|null/);

  const serialized = JSON.stringify(panel.table!.rows);
  for (const excluded of ['991', '882', '883', '773', '664', '551', '442', '331', '36189', '36187', '55001']) {
    assert.ok(!serialized.includes(excluded), `expected excluded token ${excluded} to be absent`);
  }

  const byCounty = new Map(panel.table!.rows.map((r) => [r[0]!.text, r]));
  const low = byCounty.get('Washington County, NY');
  assert.ok(low);
  assert.equal(low[0]!.to, '/places/ny/36115');
  assert.equal(low[5]!.text, '2019–2020: $1k (<1% of 2020)');
  assert.match(low[6]!.text, new RegExp(UNUSUAL));
  assert.match(low[6]!.text, /lower/);

  const high = byCounty.get('Putnam County, NY');
  assert.ok(high);
  assert.match(high[6]!.text, /higher/);

  const delaware = byCounty.get('Delaware County, NY');
  assert.ok(delaware);
  assert.match(delaware[4]!.text, /\$18\.50 op · 29% capital \(op: typical\)/);
  assert.equal(delaware[5]!.text, '2023–2024: $1.0M; 2019–2020: $100k (20% of 2020)');

  assert.match(panel.note!, /1 general-government stand-in row \(state general-government totals, not election-only\)/);
  assert.doesNotMatch(panel.note!, /Code 89/);
  assert.match(panel.note!, /2 contract-ceiling rows/);
  assert.match(panel.note!, /3 missing\/zero voter or negative-spend rows/);
  assert.match(panel.note!, /2 conflicting duplicate county rows/);
  assert.match(panel.note!, /Center for Tech and Civic Life \(CTCL\)/);
  assert.match(panel.note!, /never subtracted from local budgets/);
  assert.match(panel.note!, /Help America Vote Act \(HAVA\) state grant in 2024 was \$1\.4M \(state total, not county share\)/);
  assert.doesNotMatch(panel.note!, /Never compare across state lines/);
  assert.doesNotMatch(panel.note!, /California|Michigan|Washington/);
});

test('falls back cleanly when mart-6 is empty and separates operating-only from unsplit budgets', async () => {
  const multiStore = buildCoreStoreFromTables({
    dimStates: [
      { State_Abbr: 'CA', state_fips: '06', state_full: 'California', is_territory: false },
      { State_Abbr: 'WA', state_fips: '53', state_full: 'Washington', is_territory: false },
    ],
    dimCounties: [],
    errataRows: [],
    ericTimeline: [],
  });
  const waRows = Array.from({ length: 12 }, (_, i) =>
    nyRow(i + 1, {
      State_Abbr: 'WA',
      county_fips_2022: String(53001 + i * 2).padStart(5, '0'),
      cost_class: 'operating',
      cycle4_capital_spend_usd: null,
      cycle4_total_spend_per_active_voter: i === 11 ? 45 : 15 + (i % 2),
      cycle4_operating_spend_per_active_voter: i === 11 ? 45 : 15 + (i % 2),
    }),
  );
  const caRows = Array.from({ length: 12 }, (_, i) =>
    nyRow(i + 1, {
      State_Abbr: 'CA',
      county_fips_2022: String(6001 + i * 2).padStart(5, '0'),
      cost_class: 'unsplit',
      cycle4_operating_spend_usd: null,
      cycle4_capital_spend_usd: null,
      cycle4_operating_spend_per_active_voter: null,
      cycle4_total_spend_per_active_voter: i === 0 ? 5 : 22 + (i % 2),
    }),
  );
  const [panel] = await moneyOutliersPanels(multiStore, loaderFrom([...waRows, ...caRows], []));
  assert.ok(panel);
  assert.doesNotMatch(JSON.stringify(panel), /NaN|undefined|null/);
  const texts = panel.table!.rows.map((r) => r[4]!.text);
  assert.ok(texts.includes('Operating only (capital left out)'));
  assert.ok(texts.includes('Unsplit (operating + capital)'));
  assert.ok(panel.table!.rows.every((r) => r[5]!.text === 'No grant record'));
  assert.match(panel.note!, /Never compare across state lines: California reports one combined total and Washington reports operating costs only\./);
  assert.doesNotMatch(panel.note!, /Michigan|New York|Help America Vote Act/);
});

test('uses 2020 CTCL fallback when IRS 990 is null and never drops a state peer group on capital credit', async () => {
  const rows = [
    ...Array.from({ length: 12 }, (_, i) =>
      nyRow(i + 1, {
        cycle4_total_spend_per_active_voter: 18 + (i % 2),
        cycle4_operating_spend_per_active_voter: 17 + (i % 2),
      }),
    ),
    nyRow(25, {
      county_fips_2022: '36115',
      county_name: 'WASHINGTON COUNTY',
      cycle4_total_spend_per_active_voter: 9,
      cycle4_operating_spend_per_active_voter: 9.5,
      cycle4_capital_spend_usd: -50_000,
      cycle4_total_spend_usd: 1_800_000,
    }),
    nyRow(50, { Year: 2020, county_fips_2022: '36115', election_spend_total_usd: 400_000 }),
  ];
  const mart6: Row[] = [
    { Year: 2020, State_Abbr: 'NY', county_fips_2022: '36115', irs990_election_grants_usd: null, ctcl_grant_amount_usd: 40_000 },
  ];
  const [panel] = await moneyOutliersPanels(store, loaderFrom(rows, mart6));
  assert.ok(panel);
  const waRow = panel.table!.rows.find((r) => r[0]!.text === 'Washington County, NY');
  assert.ok(waRow);
  assert.match(waRow[4]!.text, /net capital credit/);
  assert.equal(waRow[5]!.text, '2020: $40k (10% of 2020)');
  assert.doesNotMatch(panel.text, /Equipment buys can push/);
});

test('small peer groups below MIN_PEERS (10 others) do not emit unusual outlier flags', async () => {
  const smallGroup = Array.from({ length: 6 }, (_, i) =>
    nyRow(i + 1, {
      eavs_active_voters: 5_000,
      cycle4_total_spend_per_active_voter: i === 5 ? 80 : 20,
    }),
  );
  assert.deepEqual(await moneyOutliersPanels(store, loaderFrom(smallGroup)), []);
});

test('default loader makes zero network calls when store.catalog.tableMap lacks budget tables', async (t) => {
  clearDdkCacheForTest();
  t.after(() => clearDdkCacheForTest());
  let fetchCalls = 0;
  configureDdkClientForTest({
    fetchFn: async () => { fetchCalls += 1; throw new Error('unexpected network fetch'); },
  });
  assert.deepEqual(await moneyOutliersPanels(store), []);
  assert.equal(fetchCalls, 0);
});

test('multi-state HAVA note avoids degenerate ranges when rounded values match and shows range when distinct', async () => {
  const ms = buildCoreStoreFromTables({
    dimStates: [
      { State_Abbr: 'CA', state_fips: '06', state_full: 'California', is_territory: false },
      { State_Abbr: 'WA', state_fips: '53', state_full: 'Washington', is_territory: false },
    ],
    dimCounties: [], errataRows: [], ericTimeline: [],
  });
  const rows = [
    ...Array.from({ length: 12 }, (_, i) => nyRow(i + 1, { State_Abbr: 'CA', county_fips_2022: String(6001 + i * 2).padStart(5, '0'), cost_class: 'unsplit', cycle4_operating_spend_per_active_voter: null, cycle4_total_spend_per_active_voter: i === 0 ? 5 : 22 })),
    ...Array.from({ length: 12 }, (_, i) => nyRow(i + 1, { State_Abbr: 'WA', county_fips_2022: String(53001 + i * 2).padStart(5, '0'), cost_class: 'operating', cycle4_total_spend_per_active_voter: i === 11 ? 45 : 15, cycle4_operating_spend_per_active_voter: i === 11 ? 45 : 15 })),
  ];
  const [eq] = await moneyOutliersPanels(ms, loaderFrom(rows, [{ Year: 2024, State_Abbr: 'CA', county_fips_2022: '06001', hava_state_total_award_amount: 1_410_000 }, { Year: 2024, State_Abbr: 'WA', county_fips_2022: '53001', hava_state_total_award_amount: 1_440_000 }]));
  assert.match(eq!.note!, /were \$1\.4M in each of these states/);
  const [rng] = await moneyOutliersPanels(ms, loaderFrom(rows, [{ Year: 2024, State_Abbr: 'CA', county_fips_2022: '06001', hava_state_total_award_amount: 2_372_446 }, { Year: 2024, State_Abbr: 'WA', county_fips_2022: '53001', hava_state_total_award_amount: 1_000_000 }]));
  assert.match(rng!.note!, /ranged from \$1\.0M to \$2\.4M across these states/);
});
