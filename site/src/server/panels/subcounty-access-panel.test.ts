import assert from 'node:assert/strict';
import test from 'node:test';
import type { CoreStore } from '../core-store.js';
import { clearDdkCacheForTest, configureDdkClientForTest } from '../ddk-client.js';
import {
  CHEN_BUILDINGS_COLUMNS,
  CHEN_WAITS_COLUMNS,
  NC_PLACES_COLUMNS,
  subcountyAccessPanels,
  type OptionalTableLoader,
} from './subcounty-access-panel.js';

function makeStore(): CoreStore {
  return {
    statesByAbbr: new Map([
      ['MI', { abbr: 'MI', name: 'Michigan', isTerritory: false }],
      ['NC', { abbr: 'NC', name: 'North Carolina', isTerritory: false }],
      ['SC', { abbr: 'SC', name: 'South Carolina', isTerritory: false }],
      ['VA', { abbr: 'VA', name: 'Virginia', isTerritory: false }],
      ['AK', { abbr: 'AK', name: 'Alaska', isTerritory: false }],
      ['DC', { abbr: 'DC', name: 'District of Columbia', isTerritory: false }],
      ['GU', { abbr: 'GU', name: 'Guam', isTerritory: true }],
    ]),
    countiesByFips: new Map([
      ['37183', { fips: '37183', name: 'Wake County', stateAbbr: 'NC' }],
      ['37047', { fips: '37047', name: 'Columbus County', stateAbbr: 'NC' }],
    ]),
  } as unknown as CoreStore;
}

function makeLoader(tables: Record<string, Record<string, unknown>[]>): OptionalTableLoader {
  return async (name) => tables[name] ?? [];
}

test('empty tables fall back cleanly without errors or NaN', async () => {
  const panels = await subcountyAccessPanels(makeStore(), makeLoader({}));
  assert.deepEqual(panels, []);
  assert.doesNotMatch(JSON.stringify(panels), /NaN|undefined|null|No years/);
});

test('default loader performs zero HTTP fetches when store.catalog.tableMap omits aliases', async () => {
  let fetches = 0;
  clearDdkCacheForTest();
  configureDdkClientForTest({
    fetchFn: async () => {
      fetches += 1;
      throw new Error('unexpected network fetch');
    },
  });
  try {
    const storeWithoutTables = { ...makeStore(), catalog: { tableMap: new Map() } } as unknown as CoreStore;
    assert.deepEqual(await subcountyAccessPanels(storeWithoutTables), []);
    assert.deepEqual(await subcountyAccessPanels(makeStore()), []);
    assert.equal(fetches, 0);
  } finally {
    clearDdkCacheForTest();
  }
});

test('requested projections exclude street addresses, coordinates, and restricted tables', async () => {
  const seen: Array<{ name: string; cols: string[] | undefined }> = [];
  await subcountyAccessPanels(makeStore(), async (name, cols) => {
    seen.push({ name, cols });
    return [];
  });
  assert.deepEqual(
    seen.map((s) => s.name).sort(),
    ['chen-2016-polling-buildings', 'chen-2016-site-bg-wait-summary', 'nc-2020-2026-polling-places'],
  );
  assert.equal(CHEN_BUILDINGS_COLUMNS.includes('street_address' as never), false);
  assert.equal(CHEN_BUILDINGS_COLUMNS.includes('facility_name' as never), false);
  assert.equal(CHEN_WAITS_COLUMNS.includes('polling_place_id' as never), false);
  assert.equal(NC_PLACES_COLUMNS.includes('street_address' as never), false);
});

test('building panel uses 6 columns, excludes pseudo footprints, suppresses 2/20 over-30 rate, and discloses coverage', async () => {
  const buildings = [
    { state_name: 'Michigan', county_fips_2020: '26163', facility_category: 'School', precincts_in_poll: 2, building_match: 1, pseudo_building: 0, building_area_m2: 4000 },
    { state_name: 'Michigan', county_fips_2020: '26163', facility_category: 'School', precincts_in_poll: 1, building_match: 1, pseudo_building: 0, building_area_m2: 6000 },
    // Pseudo building must NOT shift median footprint size.
    { state_name: 'Michigan', county_fips_2020: '26163', facility_category: 'School', precincts_in_poll: -99, building_match: 0, pseudo_building: 1, building_area_m2: 999999 },
    { state_name: 'North Carolina', county_fips_2020: '37183', facility_category: 'Religious', precincts_in_poll: 1, building_match: 1, pseudo_building: 0, building_area_m2: 1200 },
    { state_name: 'Virginia', county_fips_2020: '51059', facility_category: 'Commercial', precincts_in_poll: 1, building_match: 1, pseudo_building: 0, building_area_m2: 900 },
    // Territory rows must be excluded.
    { state_name: 'Guam', county_fips_2020: '66010', facility_category: 'Public', precincts_in_poll: 1, building_match: 1, pseudo_building: 0, building_area_m2: 500 },
  ];
  const waits = [
    // School: 12/40 over 30 min -> numerator (12) and complement (28) both >= 11 -> shown (30.0%).
    { state_abbr: 'MI', block_group_fips: '261630001001', voter_obs_n: 40, wait_mean_minutes: 15, wait_over_30min_count: 12, facility_category: 'School', bg_race_black_share: 0.1, bg_race_hispanic_share: 0.1, bg_race_white_share: 0.7, bg_poverty_share: 0.05 },
    // Commercial planted negative control: 2/20 over 30 min -> numerator 2 < 11 -> MUST be suppressed!
    { state_abbr: 'VA', block_group_fips: '510590001001', voter_obs_n: 20, wait_mean_minutes: 18, wait_over_30min_count: 2, facility_category: 'Commercial', bg_race_black_share: 0.1, bg_race_hispanic_share: 0.1, bg_race_white_share: 0.7, bg_poverty_share: 0.05 },
    // Religious: only 5 visits (< 11) -> wait columns suppressed.
    { state_abbr: 'MI', block_group_fips: '261630002001', voter_obs_n: 5, wait_mean_minutes: 25, wait_over_30min_count: 2, facility_category: 'Religious', bg_race_black_share: 0.7, bg_race_hispanic_share: 0.1, bg_race_white_share: 0.1, bg_poverty_share: 0.25 },
  ];
  const panels = await subcountyAccessPanels(makeStore(), makeLoader({
    'chen-2016-polling-buildings': buildings,
    'chen-2016-site-bg-wait-summary': waits,
  }));
  const panel = panels.find((p) => p.id === 'chen-2016-buildings-waits')!;
  assert.ok(panel);
  assert.match(panel.eyebrow, /Chen and others, 2022/);
  assert.equal(panel.table!.columns.length, 6);
  assert.deepEqual(panel.table!.columns, ['Building type', 'Polling places', '2+ precincts', 'Typical size (square meters)', 'Average time', 'Over 30 minutes']);
  assert.match(panel.text, /about 25 in every 100 served two or more precincts/);
  assert.match(panel.note!, /3 of these 5 polling places \(65 smartphone visits\)/);
  assert.match(panel.note!, /Voters without location-sharing smartphones are not in the data/);
  assert.match(panel.note!, /not 2024 or 2026/);
  assert.match(panel.note!, /1 grouped placeholder excluded/);
  // Alphabetical full state name sorting (District of Columbia before Florida, not by postal code)
  assert.match(panel.note!, /Delaware, District of Columbia, Florida/);
  const rows = Object.fromEntries(panel.table!.rows.map((r) => [r[0]!.text, r]));
  assert.equal(rows['Public buildings'], undefined);
  assert.deepEqual(rows['Schools']!.map((c) => c.text), ['Schools', '3 (60.0%)', '50.0%', '5,000', '15.0 minutes', '30.0%']);
  assert.equal(rows['Schools']![1]!.sort, 3);
  // Commercial 2/20 negative control: average time shown, Over 30 minutes MUST be suppressed.
  assert.equal(rows['Commercial spaces']![4]!.text, '18.0 minutes');
  assert.equal(rows['Commercial spaces']![5]!.missing, true);
  assert.equal(rows['Churches and religious sites']![4]!.missing, true);
  assert.equal(rows['Churches and religious sites']![5]!.missing, true);
  assert.doesNotMatch(JSON.stringify(panels), /NaN|undefined|null|No years/);
  assert.equal(panel.link?.to, '/data/chen-2016-polling-buildings');
});

test('neighborhood panel enforces k>=11 on notes/LOO/over30, distinguishes true 0 from Under 11, and relabels other majority', async () => {
  const waits = [
    // MI: Black longer than white (both >= 200 obs)
    { state_abbr: 'MI', block_group_fips: '261630001001', voter_obs_n: 200, wait_mean_minutes: 30, wait_over_30min_count: 60, facility_category: 'School', bg_race_black_share: 0.7, bg_race_hispanic_share: 0.05, bg_race_white_share: 0.2, bg_poverty_share: 0.25 },
    { state_abbr: 'MI', block_group_fips: '261630002001', voter_obs_n: 200, wait_mean_minutes: 20, wait_over_30min_count: 20, facility_category: 'School', bg_race_black_share: 0.1, bg_race_hispanic_share: 0.05, bg_race_white_share: 0.8, bg_poverty_share: 0.05 },
    // DC: counts via countStates() as "1 state and D.C." (never "2 states")
    { state_abbr: 'DC', block_group_fips: '110010001001', voter_obs_n: 200, wait_mean_minutes: 18, wait_over_30min_count: 20, facility_category: 'Religious', bg_race_black_share: 0.6, bg_race_hispanic_share: 0.05, bg_race_white_share: 0.3, bg_poverty_share: 0.15 },
    { state_abbr: 'DC', block_group_fips: '110010002001', voter_obs_n: 200, wait_mean_minutes: 22, wait_over_30min_count: 40, facility_category: 'Religious', bg_race_black_share: 0.1, bg_race_hispanic_share: 0.05, bg_race_white_share: 0.8, bg_poverty_share: 0.05 },
    // Other-majority block group with 5 visits (< 11 -> Under 11, NOT 0!)
    { state_abbr: 'MI', block_group_fips: '261630005001', voter_obs_n: 5, wait_mean_minutes: 12, wait_over_30min_count: 0, facility_category: 'Public', bg_race_black_share: 0.1, bg_race_hispanic_share: 0.1, bg_race_white_share: 0.2, bg_poverty_share: 0.1 },
    // Invalid sentinel row + missing-demo row with ONLY 4 visits (< 11 -> must not print "4 visits"!)
    { state_abbr: 'MI', block_group_fips: '261630003001', voter_obs_n: -99, wait_mean_minutes: 50, wait_over_30min_count: 1, facility_category: 'Public', bg_race_black_share: 0.9, bg_race_hispanic_share: 0.0, bg_race_white_share: 0.1, bg_poverty_share: 0.2 },
    { state_abbr: 'MI', block_group_fips: '261630004001', voter_obs_n: 4, wait_mean_minutes: 99, wait_over_30min_count: 4, facility_category: 'Public', bg_race_black_share: null, bg_race_hispanic_share: null, bg_race_white_share: null, bg_poverty_share: null },
  ];
  const [panel] = await subcountyAccessPanels(makeStore(), makeLoader({ 'chen-2016-site-bg-wait-summary': waits }));
  assert.ok(panel);
  assert.equal(panel.id, 'chen-2016-neighborhood-waits');
  assert.match(panel.text, /majority-Black Census neighborhoods \(block groups\) averaged 24\.0 minutes/);
  assert.match(panel.text, /Within the 1 state and D\.C\./);
  assert.match(panel.text, /longer stays in 1 and shorter stays in 1/);
  assert.match(panel.note!, /Other or no single majority.*1 row/);
  assert.match(panel.note!, /Voters without location-sharing smartphones are not in the data/);
  assert.match(panel.note!, /busier polling places/);
  assert.match(panel.note!, /1 row \(under 11 visits\) missing neighborhood demographics/);
  assert.match(panel.note!, /1 row with unusable counts or times/);
  assert.doesNotMatch(panel.note!, /\(4 visits\)/);
  assert.doesNotMatch(panel.text + panel.note, /NaN|undefined|caused|because/);
  assert.doesNotMatch(JSON.stringify([panel]), /NaN|undefined|null|No years/);
  const byLabel = Object.fromEntries(panel.table!.rows.map((r) => [r[0]!.text, r]));
  assert.equal(byLabel['Majority-Black block group (50%+)']![4]!.text, '20.0%');
  // Hispanic has TRUE 0 visits -> numCell(0), NOT "Under 11"!
  assert.equal(byLabel['Majority-Hispanic block group (50%+)']![1]!.text, '0');
  assert.equal(byLabel['Majority-Hispanic block group (50%+)']![2]!.text, '0');
  assert.equal(byLabel['Majority-Hispanic block group (50%+)']![3]!.missing, true);
  // Other/no single majority has 5 visits (1..10) -> "Under 11"
  assert.equal(byLabel['Other or no single majority']![2]!.text, 'Under 11');
  assert.equal(byLabel['Other or no single majority']![2]!.missing, true);
  assert.equal(panel.link?.to, '/data/chen-2016-site-bg-wait-summary');
});

test('NC panel enforces November general election dates, excludes primaries, and notes 2020-2026 drift', async () => {
  const ncRows = [
    // Planted primary negative control (2020-03-03) and mismatched-year date -> MUST be excluded!
    { election_year: 2020, election_dt: '2020-03-03', state_abbr: 'NC', county_fips_2022: '37183', county_name: 'WAKE', polling_place_id: 'PRIM', polling_place_name: 'PRIMARY SITE', site_key_norm: '37183|999 PRIM RD|27601' },
    { election_year: 2020, election_dt: '2021-11-02', state_abbr: 'NC', county_fips_2022: '37183', county_name: 'WAKE', polling_place_id: 'MIS', polling_place_name: 'MISMATCH', site_key_norm: '37183|888 MIS RD|27601' },
    { election_year: 2020, election_dt: '2020-11-03', state_abbr: 'NC', county_fips_2022: '37183', county_name: 'WAKE', polling_place_id: 'P1', polling_place_name: 'OAK SCHOOL', site_key_norm: '37183|100 MAIN ST|27601' },
    { election_year: 2020, election_dt: '2020-11-03', state_abbr: 'NC', county_fips_2022: '37183', county_name: 'WAKE', polling_place_id: 'P2', polling_place_name: 'OAK SCHOOL', site_key_norm: '37183|100 MAIN ST|27601' },
    { election_year: 2024, election_dt: '2024-11-05', state_abbr: 'NC', county_fips_2022: '37183', county_name: 'WAKE', polling_place_id: 'P1', polling_place_name: 'OAK SCHOOL', site_key_norm: '37183|100 MAIN ST|27601' },
    { election_year: 2024, election_dt: '2024-11-05', state_abbr: 'NC', county_fips_2022: '37183', county_name: 'WAKE', polling_place_id: 'P3', polling_place_name: 'NEW HALL', site_key_norm: '37183|200 ELM ST|27601' },
    { election_year: 2026, election_dt: '2026-11-03', state_abbr: 'NC', county_fips_2022: '37183', county_name: 'WAKE', polling_place_id: 'P1', polling_place_name: 'OAK SCHOOL', site_key_norm: '37183|100 MAIN ST|27601' },
    { election_year: 2026, election_dt: '2026-11-03', state_abbr: 'NC', county_fips_2022: '37183', county_name: 'WAKE', polling_place_id: 'P3', polling_place_name: 'NEW HALL', site_key_norm: '37183|200 ELM ST|27601' },
    { election_year: 2020, election_dt: '2020-11-03', state_abbr: 'NC', county_fips_2022: '37047', county_name: 'COLUMBUS', polling_place_id: 'C1', polling_place_name: 'TOWN HALL', site_key_norm: '37047|1 HWY 74|28431' },
    { election_year: 2020, election_dt: '2020-11-03', state_abbr: 'NC', county_fips_2022: '37047', county_name: 'COLUMBUS', polling_place_id: 'C2', polling_place_name: 'FIRE DEPT', site_key_norm: '37047|2 RD|28431' },
    { election_year: 2024, election_dt: '2024-11-05', state_abbr: 'NC', county_fips_2022: '37047', county_name: 'COLUMBUS', polling_place_id: 'C1', polling_place_name: 'TOWN HALL', site_key_norm: '37047|1 US HWY 74|28431' },
    { election_year: 2026, election_dt: '2026-11-03', state_abbr: 'NC', county_fips_2022: '37047', county_name: 'COLUMBUS', polling_place_id: 'C1', polling_place_name: 'TOWN HALL', site_key_norm: '37047|1 US HWY 74|28431' },
    { election_year: 2026, election_dt: '2026-11-03', state_abbr: 'NC', county_fips_2022: '37', county_name: 'BAD', polling_place_id: 'X', polling_place_name: 'X', site_key_norm: 'bad' },
  ];
  const [panel] = await subcountyAccessPanels(makeStore(), makeLoader({ 'nc-2020-2026-polling-places': ncRows }));
  assert.ok(panel);
  assert.match(panel.eyebrow, /North Carolina only/);
  assert.doesNotMatch(panel.eyebrow, /NC only/);
  assert.match(panel.text, /from 3 in 2020 to 3 in 2026/); // Primary and mismatched-year excluded!
  assert.match(panel.text, /1 county had fewer addresses.*1 county had more/);
  assert.match(panel.note!, /COVID-19/);
  assert.match(panel.note!, /pre-election filings/);
  assert.match(panel.note!, /between 2020 and 2024, 1 of 1 polling-place ID with changed addresses/);
  assert.match(panel.note!, /between 2020 and 2026, 1 of 1 polling-place ID did/);
  assert.match(panel.note!, /3 rows with missing codes, non-November dates or missing addresses excluded/);
  assert.doesNotMatch(JSON.stringify([panel]), /NaN|undefined|null|No years/);
  const rows = panel.table!.rows;
  assert.equal(rows[0]![0]!.to, '/places/nc/37047');
  assert.equal(rows[0]!.at(-1)!.text, '−1');
  assert.equal(rows[1]![0]!.to, '/places/nc/37183');
  assert.equal(rows[1]![1]!.text, '1'); // Primary row excluded AND 2 precincts deduplicated!
  assert.equal(rows[1]!.at(-1)!.text, '+1');
  assert.equal(panel.link?.to, '/data/nc-2020-2026-polling-places');
});
