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
      ['AK', { abbr: 'AK', name: 'Alaska', isTerritory: false }],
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
  const loader: OptionalTableLoader = async (name, cols) => {
    seen.push({ name, cols });
    return [];
  };
  await subcountyAccessPanels(makeStore(), loader);
  assert.deepEqual(
    seen.map((s) => s.name).sort(),
    ['chen-2016-polling-buildings', 'chen-2016-site-bg-wait-summary', 'nc-2020-2026-polling-places'],
  );
  assert.equal(CHEN_BUILDINGS_COLUMNS.includes('street_address' as never), false);
  assert.equal(CHEN_BUILDINGS_COLUMNS.includes('facility_name' as never), false);
  assert.equal(CHEN_WAITS_COLUMNS.includes('polling_place_id' as never), false);
  assert.equal(NC_PLACES_COLUMNS.includes('street_address' as never), false);
});

test('building panel aggregates shares, excludes pseudo footprints, and guards small wait buckets', async () => {
  const buildings = [
    { state_name: 'Michigan', county_fips_2020: '26163', facility_category: 'School', precincts_in_poll: 2, prec_to_poll_type: 'Many-to-one', building_match: 1, pseudo_building: 0, building_area_m2: 4000 },
    { state_name: 'Michigan', county_fips_2020: '26163', facility_category: 'School', precincts_in_poll: 1, prec_to_poll_type: 'One-to-one', building_match: 1, pseudo_building: 0, building_area_m2: 6000 },
    // Pseudo building must NOT shift the median footprint size.
    { state_name: 'Michigan', county_fips_2020: '26163', facility_category: 'School', precincts_in_poll: -99, prec_to_poll_type: 'One-to-one', building_match: 0, pseudo_building: 1, building_area_m2: 999999 },
    { state_name: 'North Carolina', county_fips_2020: '37183', facility_category: 'Religious', precincts_in_poll: 1, prec_to_poll_type: 'One-to-one', building_match: 1, pseudo_building: 0, building_area_m2: 1200 },
    // Territory rows must be excluded.
    { state_name: 'Guam', county_fips_2020: '66010', facility_category: 'Public', precincts_in_poll: 1, prec_to_poll_type: 'One-to-one', building_match: 1, pseudo_building: 0, building_area_m2: 500 },
  ];
  const waits = [
    { state_abbr: 'MI', block_group_fips: '261630001001', voter_obs_n: 20, wait_mean_minutes: 15, wait_over_30min_count: 2, facility_category: 'School', bg_race_black_share: 0.1, bg_race_hispanic_share: 0.1, bg_race_white_share: 0.7, bg_poverty_share: 0.05 },
    { state_abbr: 'MI', block_group_fips: '261630002001', voter_obs_n: 5, wait_mean_minutes: 25, wait_over_30min_count: 2, facility_category: 'Religious', bg_race_black_share: 0.7, bg_race_hispanic_share: 0.1, bg_race_white_share: 0.1, bg_poverty_share: 0.25 },
  ];
  const panels = await subcountyAccessPanels(makeStore(), makeLoader({
    'chen-2016-polling-buildings': buildings,
    'chen-2016-site-bg-wait-summary': waits,
  }));
  const panel = panels.find((p) => p.id === 'chen-2016-buildings-waits')!;
  assert.ok(panel);
  assert.match(panel.eyebrow, /2016/);
  assert.match(panel.text, /about 33 in every 100 served two or more precincts/);
  assert.match(panel.note!, /not 2024 or 2026/);
  assert.match(panel.note!, /Alaska/);
  assert.match(panel.note!, /1 grouped placeholders excluded/);
  const rows = Object.fromEntries(panel.table!.rows.map((r) => [r[0]!.text, r]));
  assert.equal(rows['Public buildings'], undefined); // Guam excluded
  assert.deepEqual(rows['Schools']!.map((c) => c.text), ['Schools', '3', '75.0%', '50.0%', '5,000', '15.0 min', '10.0%']);
  // Religious has only 5 visits (< 11), so wait columns must be marked missing rather than shown.
  assert.equal(rows['Churches and religious sites']![5]!.missing, true);
  assert.equal(rows['Churches and religious sites']![6]!.missing, true);
  assert.doesNotMatch(JSON.stringify(panels), /NaN|undefined|null|No years/);
  assert.equal(panel.link?.to, '/data/chen-2016-polling-buildings');
});

test('neighborhood wait panel excludes sentinels/nulls, checks within-state and LOO, and includes ecological-fallacy guard', async () => {
  const waits = [
    // MI: Black longer than white (both >= 200 obs)
    { state_abbr: 'MI', block_group_fips: '261630001001', voter_obs_n: 200, wait_mean_minutes: 30, wait_over_30min_count: 60, facility_category: 'School', bg_race_black_share: 0.7, bg_race_hispanic_share: 0.05, bg_race_white_share: 0.2, bg_poverty_share: 0.25 },
    { state_abbr: 'MI', block_group_fips: '261630002001', voter_obs_n: 200, wait_mean_minutes: 20, wait_over_30min_count: 20, facility_category: 'School', bg_race_black_share: 0.1, bg_race_hispanic_share: 0.05, bg_race_white_share: 0.8, bg_poverty_share: 0.05 },
    // SC: White longer than Black (tests non-uniform within-state note)
    { state_abbr: 'SC', block_group_fips: '450190001001', voter_obs_n: 200, wait_mean_minutes: 18, wait_over_30min_count: 20, facility_category: 'Religious', bg_race_black_share: 0.6, bg_race_hispanic_share: 0.05, bg_race_white_share: 0.3, bg_poverty_share: 0.15 },
    { state_abbr: 'SC', block_group_fips: '450190002001', voter_obs_n: 200, wait_mean_minutes: 22, wait_over_30min_count: 40, facility_category: 'Religious', bg_race_black_share: 0.1, bg_race_hispanic_share: 0.05, bg_race_white_share: 0.8, bg_poverty_share: 0.05 },
    // Invalid rows that must be excluded and counted
    { state_abbr: 'MI', block_group_fips: '261630003001', voter_obs_n: -99, wait_mean_minutes: 50, wait_over_30min_count: 1, facility_category: 'Public', bg_race_black_share: 0.9, bg_race_hispanic_share: 0.0, bg_race_white_share: 0.1, bg_poverty_share: 0.2 },
    { state_abbr: 'MI', block_group_fips: '261630004001', voter_obs_n: 50, wait_mean_minutes: 99, wait_over_30min_count: 99, facility_category: 'Public', bg_race_black_share: null, bg_race_hispanic_share: null, bg_race_white_share: null, bg_poverty_share: null },
  ];
  const [panel] = await subcountyAccessPanels(makeStore(), makeLoader({ 'chen-2016-site-bg-wait-summary': waits }));
  assert.ok(panel);
  assert.equal(panel.id, 'chen-2016-neighborhood-waits');
  // Black: (200*30 + 200*18)/400 = 24.0; White: (200*20 + 200*22)/400 = 21.0
  assert.match(panel.text, /majority-Black block groups averaged 24\.0 min/);
  assert.match(panel.text, /majority-white block groups/);
  assert.match(panel.text, /21\.0 min/);
  assert.match(panel.text, /longer stays in 1 and shorter stays in 1/);
  assert.match(panel.text, /Dropping the single state with the largest shift \(Michigan\)/);
  assert.match(panel.note!, /not the background of individual voters/);
  assert.match(panel.note!, /2016, not 2024 or 2026/);
  assert.match(panel.note!, /1 row \(50 visits\) missing neighborhood demographics/);
  assert.match(panel.note!, /1 row with unusable counts or times/);
  assert.doesNotMatch(panel.text + panel.note, /NaN|undefined|caused|because/);
  assert.doesNotMatch(JSON.stringify([panel]), /NaN|undefined|null|No years/);
  const byLabel = Object.fromEntries(panel.table!.rows.map((r) => [r[0]!.text, r]));
  // over30 for Black: (60+20)/400 = 20.0%
  assert.equal(byLabel['Majority-Black block group (50%+)']![4]!.text, '20.0%');
  // Missing Hispanic & Mixed groups have 0 obs -> marked Under 11
  assert.equal(byLabel['Majority-Hispanic block group (50%+)']![2]!.missing, true);
  assert.equal(panel.link?.to, '/data/chen-2016-site-bg-wait-summary');
});

test('NC multi-cycle panel deduplicates shared sites, tracks turnover and format drift, and links counties', async () => {
  const ncRows = [
    // Wake: 2 precincts share ONE address in 2020; gains a site in 2024 and keeps both in 2026.
    { election_year: 2020, election_dt: '2020-11-03', state_abbr: 'NC', county_fips_2022: '37183', county_name: 'WAKE', polling_place_id: 'P1', polling_place_name: 'OAK SCHOOL', site_key_norm: '37183|100 MAIN ST|27601' },
    { election_year: 2020, election_dt: '2020-11-03', state_abbr: 'NC', county_fips_2022: '37183', county_name: 'WAKE', polling_place_id: 'P2', polling_place_name: 'OAK SCHOOL', site_key_norm: '37183|100 MAIN ST|27601' },
    { election_year: 2024, election_dt: '2024-11-05', state_abbr: 'NC', county_fips_2022: '37183', county_name: 'WAKE', polling_place_id: 'P1', polling_place_name: 'OAK SCHOOL', site_key_norm: '37183|100 MAIN ST|27601' },
    { election_year: 2024, election_dt: '2024-11-05', state_abbr: 'NC', county_fips_2022: '37183', county_name: 'WAKE', polling_place_id: 'P3', polling_place_name: 'NEW HALL', site_key_norm: '37183|200 ELM ST|27601' },
    { election_year: 2026, election_dt: '2026-11-03', state_abbr: 'NC', county_fips_2022: '37183', county_name: 'WAKE', polling_place_id: 'P1', polling_place_name: 'OAK SCHOOL', site_key_norm: '37183|100 MAIN ST|27601' },
    { election_year: 2026, election_dt: '2026-11-03', state_abbr: 'NC', county_fips_2022: '37183', county_name: 'WAKE', polling_place_id: 'P3', polling_place_name: 'NEW HALL', site_key_norm: '37183|200 ELM ST|27601' },
    // Columbus: same ID & name, different street string in 2024 (format drift!), then drops one site by 2026.
    { election_year: 2020, election_dt: '2020-11-03', state_abbr: 'NC', county_fips_2022: '37047', county_name: 'COLUMBUS', polling_place_id: 'C1', polling_place_name: 'TOWN HALL', site_key_norm: '37047|1 HWY 74|28431' },
    { election_year: 2020, election_dt: '2020-11-03', state_abbr: 'NC', county_fips_2022: '37047', county_name: 'COLUMBUS', polling_place_id: 'C2', polling_place_name: 'FIRE DEPT', site_key_norm: '37047|2 RD|28431' },
    { election_year: 2024, election_dt: '2024-11-05', state_abbr: 'NC', county_fips_2022: '37047', county_name: 'COLUMBUS', polling_place_id: 'C1', polling_place_name: 'TOWN HALL', site_key_norm: '37047|1 US HWY 74|28431' },
    { election_year: 2026, election_dt: '2026-11-03', state_abbr: 'NC', county_fips_2022: '37047', county_name: 'COLUMBUS', polling_place_id: 'C1', polling_place_name: 'TOWN HALL', site_key_norm: '37047|1 US HWY 74|28431' },
    // Bad FIPS row must be excluded and counted
    { election_year: 2026, election_dt: '2026-11-03', state_abbr: 'NC', county_fips_2022: '37', county_name: 'BAD', polling_place_id: 'X', polling_place_name: 'X', site_key_norm: 'bad' },
  ];
  const [panel] = await subcountyAccessPanels(makeStore(), makeLoader({ 'nc-2020-2026-polling-places': ncRows }));
  assert.ok(panel);
  assert.equal(panel.id, 'nc-polling-place-shifts');
  assert.match(panel.eyebrow, /NC only/);
  assert.match(panel.note!, /North Carolina only/);
  assert.match(panel.note!, /1 of 1 polling-place IDs with changed addresses kept the exact same building name/);
  assert.match(panel.note!, /1 row with missing codes or addresses excluded/);
  const rows = panel.table!.rows;
  assert.equal(rows[0]![0]!.to, '/places/nc/37047');
  assert.equal(rows[0]!.at(-1)!.text, '−1');
  assert.equal(rows[1]![0]!.to, '/places/nc/37183');
  assert.equal(rows[1]![1]!.text, '1'); // 2 precincts at 1 address counted once!
  assert.equal(rows[1]!.at(-1)!.text, '+1');
  assert.doesNotMatch(JSON.stringify([panel]), /NaN|undefined|null|No years/);
  assert.equal(panel.link?.to, '/data/nc-2020-2026-polling-places');
});
