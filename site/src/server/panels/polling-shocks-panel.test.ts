import assert from 'node:assert/strict';
import test from 'node:test';
import type { CoreStore, CountyYearRecord } from '../core-store.js';
import { clearDdkCacheForTest, configureDdkClientForTest } from '../ddk-client.js';
import type { Office } from '../offices.js';
import { pollingShocksPanels, type OptionalTableLoader } from './polling-shocks-panel.js';

type Row = Record<string, unknown>;

function makeStore(counties: Array<[fips: string, abbr: string, name: string]>, extra?: Partial<CoreStore>): CoreStore {
  return {
    statesByAbbr: new Map([
      ['MO', { abbr: 'MO', name: 'Missouri', isTerritory: false }],
      ['UT', { abbr: 'UT', name: 'Utah', isTerritory: false }],
      ['GA', { abbr: 'GA', name: 'Georgia', isTerritory: false }],
      ['PA', { abbr: 'PA', name: 'Pennsylvania', isTerritory: false }],
      ['IL', { abbr: 'IL', name: 'Illinois', isTerritory: false }],
      ['AR', { abbr: 'AR', name: 'Arkansas', isTerritory: false }],
      ['ME', { abbr: 'ME', name: 'Maine', isTerritory: false }],
      ['PR', { abbr: 'PR', name: 'Puerto Rico', isTerritory: true }],
    ]),
    countiesByFips: new Map(counties.map(([fips, stateAbbr, name]) => [fips, { fips, stateAbbr, name }])),
    countyYearMap: new Map<string, CountyYearRecord>(),
    officesByStateYear: new Map<string, Office[]>(),
    ...extra,
  } as unknown as CoreStore;
}

const makeLoader = (tables: Record<string, Row[]>): OptionalTableLoader => async (name) => tables[name] ?? [];

const shockRow = (overrides: Row): Row => ({
  Year: 2024, State_Abbr: 'MO', county_fips_2022: '29510',
  eavs_pollplace_ed_2020: 100, eavs_pollplace_ed_2024: 70,
  eavs_pollplace_change_may_be_precincts: false, vote_center_indicator: false,
  precincts_per_ed_site_2024: 1.5, eavs_mail_share_2024: null,
  eavs_turnout_tot_2024: 100_000, eavs_active_voters_2024: 150_000,
  noaa_ed_prcp_mean_mm: 0, noaa_ed_heavy_rain_flag: false, noaa_ed_freeze_flag: false,
  ...overrides,
});

const waitRow = (overrides: Row): Row => ({
  Year: 2024, State_Abbr: 'MO', county_fips_2022: '29510',
  spae_direct_wait_valid_n: 16, spae_direct_wait_n_band: '10_to_29', spae_direct_wait_low_n_flag: true,
  spae_direct_wait_mean_minutes: 24.8,
  spae_state_wait_valid_n: 180, spae_state_wait_low_n_flag: false, spae_state_wait_mean_minutes: 13.8,
  ...overrides,
});

test('uses disjoint weather/disaster counts, drop floor >= 3, 2x2 medians, and 30+ before 10-29 ranking', async () => {
  const store = makeStore([
    ['29510', 'MO', 'St. Louis city'],
    ['29095', 'MO', 'Jackson County'],
    ['13121', 'GA', 'Fulton County'],
    ['49035', 'UT', 'Salt Lake County'],
    ['05119', 'AR', 'Pulaski County'],
    ['23031', 'ME', 'York County'],
    ['42003', 'PA', 'Allegheny County'],
    ['17031', 'IL', 'Cook County'],
    ['17097', 'IL', 'Lake County'],
    ['17043', 'IL', 'DuPage County'],
    ['17089', 'IL', 'Kane County'],
    ['17197', 'IL', 'Will County'],
    ['17119', 'IL', 'Madison County'],
    ['17143', 'IL', 'Peoria County'],
    ['17163', 'IL', 'St. Clair County'],
    ['17201', 'IL', 'Winnebago County'],
    ['17113', 'IL', 'McLean County'],
    ['17019', 'IL', 'Champaign County'],
    ['72127', 'PR', 'San Juan'],
  ]);
  const [p] = await pollingShocksPanels(
    store,
    makeLoader({
      'county-polling-shock-features': [
        // BOTH weather (heavy rain + 2 storms) AND FEMA disaster -> disjoint bothN = 1.
        shockRow({ county_fips_2022: '29510', eavs_pollplace_ed_2020: 100, eavs_pollplace_ed_2024: 70, vote_center_indicator: true, precincts_per_ed_site_2024: 2.6, noaa_ed_heavy_rain_flag: true, noaa_ed_prcp_mean_mm: 105.5 }),
        // FEMA only, n=31 (30+ tier 0 -> MUST rank above all 10-29 small-sample rows!).
        shockRow({ State_Abbr: 'GA', county_fips_2022: '13121', eavs_pollplace_ed_2020: 254, eavs_pollplace_ed_2024: 177, eavs_mail_share_2024: 0.05 }),
        // Weather only, small-sample state UT (stateN=30 < 100 -> must NOT rank by gap!).
        shockRow({ State_Abbr: 'UT', county_fips_2022: '49035', eavs_pollplace_ed_2020: 61, eavs_pollplace_ed_2024: 30, vote_center_indicator: true, precincts_per_ed_site_2024: 32.8, noaa_ed_freeze_flag: true }),
        // Weather only, 10-29 with comparable state (AR stateN=180).
        shockRow({ State_Abbr: 'AR', county_fips_2022: '05119', eavs_pollplace_ed_2020: 116, eavs_pollplace_ed_2024: 91, noaa_ed_heavy_rain_flag: true, noaa_ed_prcp_mean_mm: 14.5 }),
        // Weather only, 10-29 with comparable state (MO stateN=180).
        shockRow({ county_fips_2022: '29095', eavs_pollplace_ed_2020: 224, eavs_pollplace_ed_2024: 204, noaa_ed_heavy_rain_flag: true, noaa_ed_prcp_mean_mm: 12.8 }),
        // Excluded from major drops by B2 floor: 31 -> 29 (-6.5%, only -2 sites < MIN_DROP_FLOOR=3).
        shockRow({ State_Abbr: 'ME', county_fips_2022: '23031', eavs_pollplace_ed_2020: 31, eavs_pollplace_ed_2024: 29, noaa_ed_freeze_flag: true }),
        // Excluded: precinct-counting change artifact and territory.
        shockRow({ State_Abbr: 'PA', county_fips_2022: '42003', eavs_pollplace_ed_2020: 1323, eavs_pollplace_ed_2024: 797, eavs_pollplace_change_may_be_precincts: true, noaa_ed_heavy_rain_flag: true }),
        shockRow({ State_Abbr: 'PR', county_fips_2022: '72127', eavs_pollplace_ed_2020: 100, eavs_pollplace_ed_2024: 50, noaa_ed_heavy_rain_flag: true }),
        // 4th 2x2 cell: 5 no-drop WITH weather.
        ...['17097', '17043', '17089', '17197', '17119'].map((fips) =>
          shockRow({ State_Abbr: 'IL', county_fips_2022: fips, eavs_pollplace_ed_2020: 100, eavs_pollplace_ed_2024: 100, noaa_ed_heavy_rain_flag: true }),
        ),
        // Baseline: 5 no-drop WITHOUT weather/disaster.
        ...['17143', '17163', '17201', '17113', '17019'].map((fips) =>
          shockRow({ State_Abbr: 'IL', county_fips_2022: fips, eavs_pollplace_ed_2020: 100, eavs_pollplace_ed_2024: 100 }),
        ),
        // Minor 1-site drop with weather (excluded from major drops).
        shockRow({ State_Abbr: 'IL', county_fips_2022: '17031', eavs_pollplace_ed_2020: 50, eavs_pollplace_ed_2024: 49, noaa_ed_heavy_rain_flag: true }),
      ],
      'polling-wait-times-mrp-county': [
        waitRow({ county_fips_2022: '29510', spae_direct_wait_valid_n: 16, spae_direct_wait_low_n_flag: true, spae_direct_wait_mean_minutes: 24.8, spae_state_wait_mean_minutes: 13.8 }),
        waitRow({ State_Abbr: 'GA', county_fips_2022: '13121', spae_direct_wait_valid_n: 31, spae_direct_wait_n_band: '30_plus', spae_direct_wait_low_n_flag: false, spae_direct_wait_mean_minutes: 16.7, spae_state_wait_mean_minutes: 11.7 }),
        waitRow({ State_Abbr: 'UT', county_fips_2022: '49035', spae_direct_wait_valid_n: 14, spae_direct_wait_low_n_flag: true, spae_direct_wait_mean_minutes: 27.2, spae_state_wait_valid_n: 30, spae_state_wait_low_n_flag: true, spae_state_wait_mean_minutes: 24.1 }),
        waitRow({ State_Abbr: 'AR', county_fips_2022: '05119', spae_direct_wait_valid_n: 25, spae_direct_wait_low_n_flag: true, spae_direct_wait_mean_minutes: 17.9, spae_state_wait_mean_minutes: 8.0 }),
        waitRow({ county_fips_2022: '29095', spae_direct_wait_valid_n: 21, spae_direct_wait_low_n_flag: true, spae_direct_wait_mean_minutes: 30.2, spae_state_wait_mean_minutes: 13.8 }),
        ...['17097', '17043', '17089', '17197', '17119'].map((fips) =>
          waitRow({ State_Abbr: 'IL', county_fips_2022: fips, spae_direct_wait_valid_n: 35, spae_direct_wait_n_band: '30_plus', spae_direct_wait_low_n_flag: false, spae_direct_wait_mean_minutes: 14.0, spae_state_wait_mean_minutes: 10.9 }),
        ),
        ...['17143', '17163', '17201', '17113', '17019'].map((fips) =>
          waitRow({ State_Abbr: 'IL', county_fips_2022: fips, spae_direct_wait_valid_n: 35, spae_direct_wait_n_band: '30_plus', spae_direct_wait_low_n_flag: false, spae_direct_wait_mean_minutes: 11.0, spae_state_wait_mean_minutes: 10.9 }),
        ),
      ],
      'mart-6-governance-finance-shocks': [
        { Year: 2024, State_Abbr: 'MO', county_fips_2022: '29510', fema_has_pre_election_dr: true, noaa_election_day_event_count: 2 },
        { Year: 2024, State_Abbr: 'GA', county_fips_2022: '13121', fema_has_pre_election_dr: true, noaa_election_day_event_count: null },
      ],
    }),
  );
  assert.ok(p);
  // Disjoint arithmetic: 3 weather-only + 1 FEMA-only + 1 both === 5.
  assert.match(p.text, /5 reported at least 5% and 3 fewer polling places, or 10 or more fewer/);
  assert.match(p.text, /3 with Election Day heavy rain, freezing weather, or a recorded storm only; 1 with a pre-election federal disaster declaration only; 1 with both/);
  assert.match(p.text, /Of those 5 counties, 2 also had more than 2 precincts per site\./);
  assert.match(p.text, /14\.0 minutes across 5 counties with no drop and a weather or disaster record/);
  assert.match(p.text, /11\.0 minutes across 5 counties with no drop and no weather or disaster record/);
  assert.deepEqual(p.table!.columns, ['County', 'Polling places (2020–24)', 'Weather or disaster', 'Precincts/site & mail', 'County wait (2024)', 'State wait (2024)']);
  // Ranking: GA (30+) first, then comparable-state 10-29 by gap (MO 29095 +16.4, MO 29510 +11.0, AR 05119 +9.9), then small-state UT last.
  assert.deepEqual(p.table!.rows.map((r) => r[0]!.to), ['/places/ga/13121', '/places/mo/29095', '/places/mo/29510', '/places/ar/05119', '/places/ut/49035']);
  assert.equal(p.table!.rows[4]![5]!.text, '24.1 min (30 answers, small sample)');
  assert.match(p.table!.rows[4]![2]!.text, /Freezing \(≤ 32 °F \/ 0 °C\)/);
  assert.match(p.table!.rows[2]![3]!.text, /2\.6 precincts\/site \(possible vote centers or shared sites\)/);
  assert.doesNotMatch(p.text, /drop counties|recorded shock/i);
  assert.doesNotMatch(JSON.stringify(p), /"sort":null|\bNaN\b|\bundefined\b|No years/);
});

test('fails closed on stateN null, small-N 1-9 county cells, sentinels, and CoreStore-blanked Rule-3 counties', async () => {
  const blanked2024 = { year: 2024, fips: '13121', stateAbbr: 'GA', countyName: 'Fulton County', pollingPlaces: null, registTot: 100_000, turnoutTot: 70_000 } as unknown as CountyYearRecord;
  const lowTurnout2024 = { year: 2024, fips: '29095', stateAbbr: 'MO', countyName: 'Jackson County', pollingPlaces: 200, registTot: 100_000, turnoutTot: 5_000 } as unknown as CountyYearRecord;
  const store = makeStore(
    [['29510', 'MO', 'St. Louis city'], ['29095', 'MO', 'Jackson County'], ['13121', 'GA', 'Fulton County'], ['05119', 'AR', 'Pulaski County']],
    { countyYearMap: new Map([['2024:13121', blanked2024], ['2024:29095', lowTurnout2024]]) },
  );
  const [p] = await pollingShocksPanels(
    store,
    makeLoader({
      'county-polling-shock-features': [
        shockRow({ county_fips_2022: '29510', noaa_ed_heavy_rain_flag: true, noaa_ed_prcp_mean_mm: Number.NaN }),
        shockRow({ county_fips_2022: '29095', eavs_pollplace_ed_2020: 220, eavs_pollplace_ed_2024: 180, noaa_ed_heavy_rain_flag: true }),
        shockRow({ State_Abbr: 'GA', county_fips_2022: '13121', eavs_pollplace_ed_2020: 250, eavs_pollplace_ed_2024: 170, noaa_ed_heavy_rain_flag: true }),
        shockRow({ State_Abbr: 'AR', county_fips_2022: '05119', eavs_pollplace_ed_2020: 100, eavs_pollplace_ed_2024: 80, noaa_ed_freeze_flag: true }),
      ],
      'polling-wait-times-mrp-county': [
        waitRow({ county_fips_2022: '29510', spae_direct_wait_valid_n: null, spae_direct_wait_n_band: '1_to_9', spae_direct_wait_mean_minutes: 99.9, spae_state_wait_valid_n: null, spae_state_wait_mean_minutes: 77.7 }),
        waitRow({ State_Abbr: 'AR', county_fips_2022: '05119', spae_direct_wait_valid_n: 7, spae_direct_wait_n_band: null, spae_direct_wait_mean_minutes: 88.8, spae_state_wait_valid_n: 120, spae_state_wait_mean_minutes: 8.0 }),
      ],
    }),
  );
  assert.ok(p);
  assert.equal(p.table!.rows.length, 2);
  const stLouis = p.table!.rows.find((r) => r[0]!.text === 'St. Louis city, MO')!;
  assert.equal(stLouis[4]!.text, 'Not shown (1–9 answers)');
  assert.equal(stLouis[5]!.text, 'No survey answers');
  const pulaski = p.table!.rows.find((r) => r[0]!.text === 'Pulaski County, AR')!;
  assert.equal(pulaski[4]!.text, 'Not shown (1–9 answers)');
  assert.doesNotMatch(JSON.stringify(p), /99\.9|88\.8|77\.7|NaN|undefined/);
  assert.match(p.note!, /direct weighted averages/i);
  assert.match(p.note!, /not modeled estimates/i);
  assert.match(p.note!, /County pages show a county’s own average only at 30 or more answers\./);
  assert.doesNotMatch(`${p.heading} ${p.text} ${p.note}`, /\bcaused\b|\bled to\b|\bbecause of\b|appears to use vote centers/i);
});

test('falls back to store mayBePrecincts when optional flag is absent and handles empty tables gracefully', async () => {
  const c2020 = { year: 2020, fips: '42003', stateAbbr: 'PA', countyName: 'Allegheny County', pollingPlaces: 100, registTot: null, turnoutTot: null } as unknown as CountyYearRecord;
  const c2024 = { year: 2024, fips: '42003', stateAbbr: 'PA', countyName: 'Allegheny County', pollingPlaces: 50, registTot: null, turnoutTot: null } as unknown as CountyYearRecord;
  const store = makeStore([['42003', 'PA', 'Allegheny County'], ['29510', 'MO', 'St. Louis city']], {
    countyYearMap: new Map([['2020:42003', c2020], ['2024:42003', c2024]]),
    officesByStateYear: new Map([
      ['2020:PA', [{ year: 2020, stateAbbr: 'PA', countyFips: '42003', pollingPlaces: 100, precincts: 100 } as unknown as Office]],
      ['2024:PA', [{ year: 2024, stateAbbr: 'PA', countyFips: '42003', pollingPlaces: 50, precincts: 102 } as unknown as Office]],
    ]),
  });
  assert.deepEqual(await pollingShocksPanels(store, makeLoader({})), []);
  assert.deepEqual(
    await pollingShocksPanels(store, makeLoader({ 'county-polling-shock-features': [shockRow({ State_Abbr: 'PA', county_fips_2022: '42003', eavs_pollplace_change_may_be_precincts: undefined, noaa_ed_heavy_rain_flag: true })] })),
    [],
  );
  const [fallback] = await pollingShocksPanels(
    store,
    makeLoader({ 'county-polling-shock-features': [shockRow({ eavs_pollplace_ed_2020: 100, eavs_pollplace_ed_2024: 60, noaa_ed_freeze_flag: true })] }),
  );
  assert.ok(fallback);
  assert.equal(fallback.table!.rows[0]![4]!.text, 'No survey answers');
  assert.match(fallback.note!, /largest percentage drop/i);
  assert.doesNotMatch(JSON.stringify(fallback), /"sort":null|\bNaN\b|\bundefined\b|No years/);
});

test('default loader makes zero HTTP fetches when store.catalog omits shock tables', async () => {
  let fetchCalls = 0;
  clearDdkCacheForTest();
  configureDdkClientForTest({
    fetchFn: async () => {
      fetchCalls += 1;
      throw new Error('Unexpected network fetch');
    },
  });
  try {
    const emptyCatalogStore = makeStore([['29510', 'MO', 'St. Louis city']], {
      catalog: { tableMap: new Map() } as unknown as CoreStore['catalog'],
    });
    assert.deepEqual(await pollingShocksPanels(emptyCatalogStore), []);
    assert.equal(fetchCalls, 0);
  } finally {
    clearDdkCacheForTest();
  }
});
