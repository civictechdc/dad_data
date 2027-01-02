import assert from 'node:assert/strict';
import test from 'node:test';
import type { CoreStore } from '../core-store.js';
import { clearDdkCacheForTest, configureDdkClientForTest } from '../ddk-client.js';
import {
  CHEN_BUILDINGS_COLUMNS,
  CHEN_WAITS_COLUMNS,
  DISASTER_COLUMNS,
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
    countyYearMap: new Map(),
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
    ['chen-2016-polling-buildings', 'chen-2016-site-bg-wait-summary', 'nc-2020-2026-polling-places', 'openfema-disasters'],
  );
  assert.equal(CHEN_BUILDINGS_COLUMNS.includes('street_address' as never), false);
  assert.equal(CHEN_BUILDINGS_COLUMNS.includes('facility_name' as never), false);
  assert.equal(CHEN_WAITS_COLUMNS.includes('polling_place_id' as never), false);
  assert.equal(NC_PLACES_COLUMNS.includes('street_address' as never), false);
});

test('building panel leaves out made-up building outlines and small groups, and says what it covers', async () => {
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
  assert.deepEqual(panel.table!.columns, ['Building', 'Polling places', 'Average time there', 'Longer than 30 minutes', 'For 2 or more precincts', 'Typical size (square feet)']);
  assert.match(panel.text, /^Of 5 polling places in 2016, about 60 in every 100 were schools, 20 were .* About 25 in every 100 served two or more precincts, the areas/);
  assert.match(panel.note!, /65 visits with a smartphone to 3 of the places/);
  assert.match(panel.note!, /don't compare it with the waits in line.*People without a smartphone that shares its location aren't in the data/);
  assert.match(panel.note!, /from 2016, not from a later election/);
  assert.match(panel.note!, /sizes come from 4 places/);
  // Alphabetical full state name sorting (District of Columbia before Florida, not by postal code)
  assert.match(panel.note!, /Delaware, District of Columbia, Florida/);
  const rows = Object.fromEntries(panel.table!.rows.map((r) => [r[0]!.text, r]));
  assert.equal(rows['Public buildings'], undefined);
  assert.deepEqual(rows['Schools']!.map((c) => c.text), ['Schools', '3 (60.0%)', '15.0 minutes', '30.0%', '50.0%', '53,820']);
  assert.equal(rows['Schools']![1]!.sort, 3);
  // Commercial 2/20 negative control: average time shown, Over 30 minutes MUST be suppressed.
  assert.equal(rows['Commercial spaces']![2]!.text, '18.0 minutes');
  assert.equal(rows['Commercial spaces']![3]!.missing, true);
  assert.equal(rows['Churches and other religious sites']![2]!.missing, true);
  assert.equal(rows['Churches and other religious sites']![3]!.missing, true);
  assert.doesNotMatch(JSON.stringify(panels), /NaN|undefined|null|No years/);
  assert.equal(panel.link?.to, '/data/chen-2016-polling-buildings');
});

test('neighborhood panel compares mostly Black with mostly white neighborhoods, and never prints a small count', async () => {
  const waits = [
    // MI: Black longer than white (both >= 200 obs)
    { state_abbr: 'MI', block_group_fips: '261630001001', voter_obs_n: 200, wait_mean_minutes: 30, wait_over_30min_count: 60, facility_category: 'School', bg_race_black_share: 0.7, bg_race_hispanic_share: 0.05, bg_race_white_share: 0.2, bg_poverty_share: 0.25 },
    { state_abbr: 'MI', block_group_fips: '261630002001', voter_obs_n: 200, wait_mean_minutes: 20, wait_over_30min_count: 20, facility_category: 'School', bg_race_black_share: 0.1, bg_race_hispanic_share: 0.05, bg_race_white_share: 0.8, bg_poverty_share: 0.05 },
    // DC: counts via countStates() as "1 state and D.C." (never "2 states")
    { state_abbr: 'DC', block_group_fips: '110010001001', voter_obs_n: 200, wait_mean_minutes: 18, wait_over_30min_count: 20, facility_category: 'Religious', bg_race_black_share: 0.6, bg_race_hispanic_share: 0.05, bg_race_white_share: 0.3, bg_poverty_share: 0.15 },
    { state_abbr: 'DC', block_group_fips: '110010002001', voter_obs_n: 200, wait_mean_minutes: 22, wait_over_30min_count: 40, facility_category: 'Religious', bg_race_black_share: 0.1, bg_race_hispanic_share: 0.05, bg_race_white_share: 0.8, bg_poverty_share: 0.05 },
    // Other-majority block group with 5 visits (too few to print, but not 0)
    { state_abbr: 'MI', block_group_fips: '261630005001', voter_obs_n: 5, wait_mean_minutes: 12, wait_over_30min_count: 0, facility_category: 'Public', bg_race_black_share: 0.1, bg_race_hispanic_share: 0.1, bg_race_white_share: 0.2, bg_poverty_share: 0.1 },
    // Invalid sentinel row + missing-demo row with ONLY 4 visits (< 11 -> must not print "4 visits"!)
    { state_abbr: 'MI', block_group_fips: '261630003001', voter_obs_n: -99, wait_mean_minutes: 50, wait_over_30min_count: 1, facility_category: 'Public', bg_race_black_share: 0.9, bg_race_hispanic_share: 0.0, bg_race_white_share: 0.1, bg_poverty_share: 0.2 },
    { state_abbr: 'MI', block_group_fips: '261630004001', voter_obs_n: 4, wait_mean_minutes: 99, wait_over_30min_count: 4, facility_category: 'Public', bg_race_black_share: null, bg_race_hispanic_share: null, bg_race_white_share: null, bg_poverty_share: null },
  ];
  const [panel] = await subcountyAccessPanels(makeStore(), makeLoader({ 'chen-2016-site-bg-wait-summary': waits }));
  assert.ok(panel);
  assert.equal(panel.id, 'chen-2016-neighborhood-waits');
  assert.match(panel.heading, /\?$/);
  assert.match(panel.text, /spent 24\.0 minutes on average at polling places in mostly Black neighborhoods, and 21\.0 minutes at polling places in mostly white ones/);
  assert.match(panel.text, /took longer in mostly Black neighborhoods in 1 of the 1 state and D\.C\./);
  // The study gives each polling place the people who live around it. It doesn't know where its voters live.
  assert.match(panel.note!, /block group that a polling place is in.*doesn't say who the voters were or where they lived/);
  assert.match(panel.note!, /majority-Asian, Native or other neighborhoods appear under "Other or no single majority" \(1 polling place\)/);
  assert.doesNotMatch(panel.text + panel.note, /people from/i);
  assert.match(panel.note!, /People without a smartphone that shares its location aren't in the data/);
  assert.match(panel.note!, /left out fewer than 11 visits in neighborhoods without these numbers/);
  assert.match(panel.note!, /left out 1 row without a usable number of visits or time/);
  assert.doesNotMatch(panel.note!, /\b4 visits/);
  assert.doesNotMatch(panel.text + panel.note, /NaN|undefined|caused|because/);
  assert.doesNotMatch(JSON.stringify([panel]), /NaN|undefined|null|No years/);
  const byLabel = Object.fromEntries(panel.table!.rows.map((r) => [r[0]!.text, r]));
  assert.equal(byLabel['Mostly Black']![2]!.text, '20.0%');
  // Hispanic has TRUE 0 visits -> numCell(0), not "Fewer than 11"
  assert.equal(byLabel['Mostly Hispanic']![4]!.text, '0');
  assert.equal(byLabel['Mostly Hispanic']![3]!.text, '0');
  assert.equal(byLabel['Mostly Hispanic']![1]!.missing, true);
  // Other/no single majority has 5 visits (1 to 10)
  assert.equal(byLabel['Other or no single majority']![3]!.text, 'Fewer than 11');
  assert.equal(byLabel['Other or no single majority']![3]!.missing, true);
  assert.equal(panel.link?.to, '/data/chen-2016-site-bg-wait-summary');
});

test('NC panel enforces November general election dates, excludes primaries, and says which moves may only be a new spelling', async () => {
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
  assert.match(panel.eyebrow, /North Carolina State Board of Elections, November 2020, 2024 and 2026/);
  assert.match(panel.heading, /\?$/);
  assert.match(panel.text, /3 addresses for 2020 and 3 for 2026/); // Primary and mismatched-year excluded!
  assert.match(panel.text, /2 of the addresses from 2020 aren't on the list for 2026, and 2 on it are new/);
  assert.doesNotMatch(panel.text, /disaster/);
  assert.match(panel.note!, /Of all 2 counties, 1 had fewer addresses in 2026 than in 2020, and 1 had more\. In 1 of the 1, the county also had fewer precincts/);
  assert.match(panel.note!, /at least 1 of the 2 addresses that left the list, a place with the same name is new/);
  assert.match(panel.note!, /The state makes each list before the election, so later changes are missing\./);
  assert.match(panel.note!, /left out 3 rows without an address or for another kind of election/);
  assert.ok(panel.table!.rows.length <= 10);
  assert.doesNotMatch(JSON.stringify([panel]), /NaN|undefined|null|No years/);
  const rows = panel.table!.rows;
  assert.equal(rows[0]![0]!.to, '/places/nc/37047');
  assert.equal(rows[0]!.at(-1)!.text, '−1');
  assert.equal(rows[1]![0]!.to, '/places/nc/37183');
  assert.equal(rows[1]![1]!.text, '1'); // Primary row excluded AND 2 precincts deduplicated!
  assert.equal(rows[1]!.at(-1)!.text, '+1');
  assert.equal(panel.link?.to, '/data/nc-2020-2026-polling-places');
});

test('NC panel tells a fall for one election in a disaster area from places that are gone for good', async () => {
  const day: Record<number, string> = { 2022: '2022-11-08', 2024: '2024-11-05', 2026: '2026-11-03' };
  const place = (fips: string, year: number, precinct: number, address: number) => ({
    election_year: year, election_dt: day[year], state_abbr: 'NC', county_fips_2022: fips, county_name: `COUNTY ${fips.slice(-1)}`,
    polling_place_id: `P${precinct}`, polling_place_name: `HALL ${address}`, site_key_norm: `${fips}:${address} MAIN ST:28700`,
  });
  // Counties 1 to 3 share buildings in 2024 only. County 4 loses a place for good.
  const dipping = ['37001', '37002', '37003'].flatMap((f) => [
    place(f, 2022, 1, 1), place(f, 2022, 2, 2), place(f, 2024, 1, 1), place(f, 2024, 2, 1), place(f, 2026, 1, 1), place(f, 2026, 2, 2),
  ]);
  const closing = [place('37004', 2022, 1, 1), place('37004', 2022, 2, 2), place('37004', 2024, 1, 1), place('37004', 2026, 1, 1)];
  const storm = (fips: string, declared = '2024-09-28') => ({
    disaster_number: 4827, election_year: 2024, county_fips_2020: fips, incident_type: 'Tropical Storm', incident_begin_date: '2024-09-25', declaration_date: declared,
  });
  const show = async (disasters: Record<string, unknown>[], store = makeStore()) =>
    (await subcountyAccessPanels(store, makeLoader({ 'nc-2020-2026-polling-places': [...dipping, ...closing], 'openfema-disasters': disasters })))[0]!;

  const panel = await show(['37001', '37002', '37003', '37004'].map((f) => storm(f)));
  assert.match(panel.text, /In 2024, 3 counties had fewer addresses for that election only, and were in the federal disaster area of a tropical storm that began on September 25, 2024: County 1, County 2 and County 3\./);
  assert.match(panel.text, /Their 6 precincts voted at 3 addresses, after 6 in 2022 and before 6 in 2026\./);
  assert.equal(panel.source?.label, "The disaster on FEMA's website");
  assert.equal(panel.source?.href, 'https://www.fema.gov/disaster/4827');
  assert.ok(panel.table!.rows.length <= 10);
  assert.doesNotMatch(panel.note!, /federal survey/);

  // The survey is only quoted where it has a number for each of these counties.
  const filed = new Map([2020, 2024].flatMap((y) => ['37001', '37002', '37003'].map((f) => [`${y}:${f}`, { pollingPlaces: 3 }] as const)));
  const withSurvey = await show(['37001', '37002', '37003'].map((f) => storm(f)), { ...makeStore(), countyYearMap: filed } as unknown as CoreStore);
  assert.match(withSurvey.note!, /federal survey doesn't show the change of 2024: these 3 counties reported 9 polling places for 2020 and 9 for 2024/);

  // Negative controls: declared ON or after Election Day, empty incident_type, non-numeric disaster_number, malformed dates, or < 3 counties.
  assert.doesNotMatch((await show(['37001', '37002', '37003'].map((f) => storm(f, '2024-11-05')))).text, /disaster/);
  assert.doesNotMatch((await show(['37001', '37002', '37003'].map((f) => storm(f, '2024-11-20')))).text, /disaster/);
  assert.doesNotMatch((await show(['37001', '37002', '37003'].map((f) => ({ ...storm(f), incident_type: '   ' })))).text, /disaster/);
  assert.doesNotMatch((await show(['37001', '37002', '37003'].map((f) => ({ ...storm(f), disaster_number: '../evil' })))).text, /disaster/);
  assert.doesNotMatch((await show(['37001', '37002', '37003'].map((f) => ({ ...storm(f), incident_begin_date: '2024-09-31' })))).text, /disaster/);
  assert.doesNotMatch((await show(['37001', '37002'].map((f) => storm(f)))).text, /disaster/);
  assert.deepEqual([...DISASTER_COLUMNS].sort(), ['county_fips_2020', 'declaration_date', 'disaster_number', 'election_year', 'incident_begin_date', 'incident_type']);
});

test('NC panel enforces hard 10-row cap on ties, prioritizes storm counties on ties, and ignores blank/short polling_place_name', async () => {
  const day: Record<number, string> = { 2022: '2022-11-08', 2024: '2024-11-05', 2026: '2026-11-03' };
  // 12 counties all tied at swing = 1; counties 10..12 are storm-dip counties (would be omitted alphabetically without dip priority).
  const ncRows: Record<string, unknown>[] = [];
  for (let i = 1; i <= 12; i += 1) {
    const fips = `37${String(i).padStart(3, '0')}`;
    const name = `COUNTY ${String(i).padStart(2, '0')}`;
    const isDip = i >= 10;
    // Every county has 2 sites in 2022 and 1 in 2024; dip counties recover to 2 in 2026, others stay at 1 (delta = -1).
    ncRows.push(
      { election_year: 2022, election_dt: day[2022], state_abbr: 'NC', county_fips_2022: fips, county_name: name, polling_place_id: 'P1', polling_place_name: '', site_key_norm: `${fips}|1 OLD ST|28000` },
      { election_year: 2022, election_dt: day[2022], state_abbr: 'NC', county_fips_2022: fips, county_name: name, polling_place_id: 'P2', polling_place_name: '---', site_key_norm: `${fips}|2 OLD ST|28000` },
      { election_year: 2024, election_dt: day[2024], state_abbr: 'NC', county_fips_2022: fips, county_name: name, polling_place_id: 'P1', polling_place_name: 'ABC', site_key_norm: `${fips}|1 OLD ST|28000` },
      { election_year: 2026, election_dt: day[2026], state_abbr: 'NC', county_fips_2022: fips, county_name: name, polling_place_id: 'P1', polling_place_name: '', site_key_norm: `${fips}|3 NEW ST|28000` },
    );
    if (isDip) {
      ncRows.push({ election_year: 2026, election_dt: day[2026], state_abbr: 'NC', county_fips_2022: fips, county_name: name, polling_place_id: 'P2', polling_place_name: 'REAL BUILDING', site_key_norm: `${fips}|4 NEW ST|28000` });
    }
  }
  const disasters = ['37010', '37011', '37012'].map((fips) => ({
    disaster_number: 4827, election_year: 2024, county_fips_2020: fips, incident_type: 'Tropical Storm', incident_begin_date: '2024-09-25', declaration_date: '2024-09-28',
  }));
  const [panel] = await subcountyAccessPanels(makeStore(), makeLoader({ 'nc-2020-2026-polling-places': ncRows, 'openfema-disasters': disasters }));
  assert.ok(panel);
  assert.equal(panel.table!.rows.length, 10);
  assert.ok(panel.table!.rows.length <= 10);
  const shown = panel.table!.rows.map((r) => r[0]!.text);
  // All 3 storm-dip counties must stay inside the 10-row cap even though their delta is 0 and names sort last.
  assert.ok(shown.includes('County 10'));
  assert.ok(shown.includes('County 11'));
  assert.ok(shown.includes('County 12'));
  assert.match(panel.note!, /2 other counties also changed by 1 address/);
  // Blank / punctuation / <4-char names must NEVER trigger a bogus "same name" prefix match.
  assert.doesNotMatch(panel.note!, /place with the same name is new/);
});
