import assert from 'node:assert/strict';
import test from 'node:test';
import type { CoreStore, CountyYearRecord } from '../core-store.js';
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
      ['PR', { abbr: 'PR', name: 'Puerto Rico', isTerritory: true }],
    ]),
    countiesByFips: new Map(counties.map(([fips, stateAbbr, name]) => [fips, { fips, stateAbbr, name }])),
    countyYearMap: new Map<string, CountyYearRecord>(),
    officesByStateYear: new Map<string, Office[]>(),
    ...extra,
  } as unknown as CoreStore;
}

function makeLoader(tables: Record<string, Row[]>): OptionalTableLoader {
  return async (name) => tables[name] ?? [];
}

function shockRow(overrides: Row): Row {
  return {
    Year: 2024,
    State_Abbr: 'MO',
    county_fips_2022: '29510',
    eavs_pollplace_ed_2020: 100,
    eavs_pollplace_ed_2024: 70,
    eavs_pollplace_change_may_be_precincts: false,
    vote_center_indicator: false,
    precincts_per_ed_site_2024: 1.5,
    eavs_mail_share_2024: null,
    eavs_turnout_tot_2024: 100_000,
    eavs_active_voters_2024: 150_000,
    noaa_ed_prcp_mean_mm: 0,
    noaa_ed_heavy_rain_flag: false,
    noaa_ed_freeze_flag: false,
    ...overrides,
  };
}

function waitRow(overrides: Row): Row {
  return {
    Year: 2024,
    State_Abbr: 'MO',
    county_fips_2022: '29510',
    spae_direct_wait_valid_n: 16,
    spae_direct_wait_n_band: '10_to_29',
    spae_direct_wait_low_n_flag: true,
    spae_direct_wait_mean_minutes: 24.8,
    spae_state_wait_valid_n: 180,
    spae_state_wait_low_n_flag: false,
    spae_state_wait_mean_minutes: 13.8,
    ...overrides,
  };
}

test('filters to major drops coinciding with weather/disaster shocks, excludes precinct artifacts and territories, and reports baseline medians', async () => {
  const store = makeStore([
    ['29510', 'MO', 'St. Louis city'],
    ['29095', 'MO', 'Jackson County'],
    ['13121', 'GA', 'Fulton County'],
    ['49035', 'UT', 'Salt Lake County'],
    ['05119', 'AR', 'Pulaski County'],
    ['42003', 'PA', 'Allegheny County'],
    ['17031', 'IL', 'Cook County'],
    ['17097', 'IL', 'Lake County'],
    ['17043', 'IL', 'DuPage County'],
    ['17089', 'IL', 'Kane County'],
    ['17197', 'IL', 'Will County'],
    ['17119', 'IL', 'Madison County'],
    ['72127', 'PR', 'San Juan'],
  ]);
  const loader = makeLoader({
    'county-polling-shock-features': [
      // Included: major drop + heavy rain + 2 storms + vote center proxy + null mail share
      shockRow({ county_fips_2022: '29510', eavs_pollplace_ed_2020: 100, eavs_pollplace_ed_2024: 70, vote_center_indicator: true, precincts_per_ed_site_2024: 2.6, noaa_ed_heavy_rain_flag: true, noaa_ed_prcp_mean_mm: 105.5 }),
      // Included: >= 10 drop via FEMA disaster + n >= 30 (not small sample)
      shockRow({ State_Abbr: 'GA', county_fips_2022: '13121', eavs_pollplace_ed_2020: 254, eavs_pollplace_ed_2024: 177, eavs_mail_share_2024: 0.05 }),
      // Included: freeze + extreme precincts/site
      shockRow({ State_Abbr: 'UT', county_fips_2022: '49035', eavs_pollplace_ed_2020: 61, eavs_pollplace_ed_2024: 30, vote_center_indicator: true, precincts_per_ed_site_2024: 32.8, noaa_ed_freeze_flag: true }),
      // Included: heavy rain (4th shock drop)
      shockRow({ State_Abbr: 'AR', county_fips_2022: '05119', eavs_pollplace_ed_2020: 116, eavs_pollplace_ed_2024: 91, noaa_ed_heavy_rain_flag: true, noaa_ed_prcp_mean_mm: 14.5 }),
      // Included: 5th shock drop so median n = 5 is emitted
      shockRow({ county_fips_2022: '29095', eavs_pollplace_ed_2020: 224, eavs_pollplace_ed_2024: 204, noaa_ed_heavy_rain_flag: true, noaa_ed_prcp_mean_mm: 12.8 }),
      // Excluded: precinct-counting change artifact
      shockRow({ State_Abbr: 'PA', county_fips_2022: '42003', eavs_pollplace_ed_2020: 1323, eavs_pollplace_ed_2024: 797, eavs_pollplace_change_may_be_precincts: true, noaa_ed_heavy_rain_flag: true }),
      // Excluded: territory
      shockRow({ State_Abbr: 'PR', county_fips_2022: '72127', eavs_pollplace_ed_2020: 100, eavs_pollplace_ed_2024: 50, noaa_ed_heavy_rain_flag: true }),
      // Excluded from shock drops: minor 1-site drop (2%)
      shockRow({ State_Abbr: 'IL', county_fips_2022: '17031', eavs_pollplace_ed_2020: 50, eavs_pollplace_ed_2024: 49, noaa_ed_heavy_rain_flag: true }),
      // Baseline non-drop, no shock (5 counties -> median emitted)
      ...['17097', '17043', '17089', '17197', '17119'].map((fips) =>
        shockRow({ State_Abbr: 'IL', county_fips_2022: fips, eavs_pollplace_ed_2020: 100, eavs_pollplace_ed_2024: 100 }),
      ),
    ],
    'polling-wait-times-mrp-county': [
      waitRow({ county_fips_2022: '29510', spae_direct_wait_valid_n: 16, spae_direct_wait_low_n_flag: true, spae_direct_wait_mean_minutes: 24.8, spae_state_wait_mean_minutes: 13.8 }),
      waitRow({ State_Abbr: 'GA', county_fips_2022: '13121', spae_direct_wait_valid_n: 31, spae_direct_wait_n_band: '30_plus', spae_direct_wait_low_n_flag: false, spae_direct_wait_mean_minutes: 16.7, spae_state_wait_mean_minutes: 11.7 }),
      waitRow({ State_Abbr: 'UT', county_fips_2022: '49035', spae_direct_wait_valid_n: 14, spae_direct_wait_low_n_flag: true, spae_direct_wait_mean_minutes: 27.2, spae_state_wait_mean_minutes: 24.1 }),
      waitRow({ State_Abbr: 'AR', county_fips_2022: '05119', spae_direct_wait_valid_n: 25, spae_direct_wait_low_n_flag: true, spae_direct_wait_mean_minutes: 17.9, spae_state_wait_mean_minutes: 8.0 }),
      waitRow({ county_fips_2022: '29095', spae_direct_wait_valid_n: 21, spae_direct_wait_low_n_flag: true, spae_direct_wait_mean_minutes: 30.2, spae_state_wait_mean_minutes: 13.8 }),
      ...['17097', '17043', '17089', '17197', '17119'].map((fips) =>
        waitRow({ State_Abbr: 'IL', county_fips_2022: fips, spae_direct_wait_valid_n: 35, spae_direct_wait_n_band: '30_plus', spae_direct_wait_low_n_flag: false, spae_direct_wait_mean_minutes: 11.0, spae_state_wait_mean_minutes: 10.9 }),
      ),
    ],
    'mart-6-governance-finance-shocks': [
      { Year: 2024, State_Abbr: 'MO', county_fips_2022: '29510', fema_has_pre_election_dr: false, noaa_election_day_event_count: 2 },
      { Year: 2024, State_Abbr: 'GA', county_fips_2022: '13121', fema_has_pre_election_dr: true, noaa_election_day_event_count: null },
    ],
  });

  const panels = await pollingShocksPanels(store, loader);
  assert.equal(panels.length, 1);
  const p = panels[0]!;
  assert.equal(p.id, 'polling-shocks');
  // 13 input rows minus PA artifact (1) and PR territory (1) = 11 comparable.
  assert.match(p.text, /Of 11 counties with comparable Election Day counts/);
  assert.match(p.text, /5 reported at least 5% or 10 fewer polling places/);
  assert.match(p.text, /median wait was 24\.8 minutes, compared with 11\.0 minutes across 5 counties with no drop and no recorded shock/);

  const rows = p.table!.rows;
  assert.equal(rows.length, 5);
  // Sorted by county - state wait gap: MO 29095 (+16.4), MO 29510 (+11.0), AR 05119 (+9.9), GA 13121 (+5.0), UT 49035 (+3.1).
  assert.equal(rows[0]![0]!.to, '/places/mo/29095');
  assert.equal(rows[1]![0]!.text, 'St. Louis city, MO');
  assert.equal(rows[1]![1]!.text, '100 to 70 (−30.0%)');
  assert.match(rows[1]![2]!.text, /Heavy rain \(4\.2 in \/ 105\.5 mm\); 2 storms/);
  // Missing mail share is omitted (never printed as 0%); vote center proxy uses cautious wording.
  assert.match(rows[1]![3]!.text, /2\.6 precincts\/site \(possible vote centers or shared sites\)/);
  assert.doesNotMatch(rows[1]![3]!.text, /0% by mail|appears to use vote centers/);
  assert.equal(rows[1]![4]!.text, '24.8 min (16 answers, small sample)');
  assert.equal(rows[3]![4]!.text, '16.7 min (31 answers)');
  assert.equal(rows[3]![2]!.text, 'Pre-election disaster');
  assert.match(rows[3]![3]!.text, /5% by mail/);
});

test('explicitly distinguishes direct weighted survey averages from modeled estimates and avoids causal wording', async () => {
  const store = makeStore([['29510', 'MO', 'St. Louis city']]);
  const [p] = await pollingShocksPanels(
    store,
    makeLoader({
      'county-polling-shock-features': [shockRow({ noaa_ed_heavy_rain_flag: true, noaa_ed_prcp_mean_mm: 20 })],
      'polling-wait-times-mrp-county': [waitRow({})],
    }),
  );
  assert.ok(p);
  assert.match(p.note!, /direct weighted averages/i);
  assert.match(p.note!, /not modeled estimates/i);
  assert.match(p.note!, /“mrp”/);
  assert.match(p.note!, /COVID-19/);
  assert.match(p.note!, /mail voting/);
  assert.match(p.note!, /vote centers/);
  assert.match(p.note!, /do not show cause/i);
  assert.doesNotMatch(`${p.heading} ${p.text} ${p.note}`, /\bcaused\b|\bled to\b|\bbecause of\b|appears to use vote centers/i);
});

test('fails closed on suppressed 1–9 SPAE cells, sentinel negatives, NaN, and implausible turnout', async () => {
  const store = makeStore([
    ['29510', 'MO', 'St. Louis city'],
    ['29095', 'MO', 'Jackson County'],
    ['13121', 'GA', 'Fulton County'],
    ['05119', 'AR', 'Pulaski County'],
  ]);
  const [p] = await pollingShocksPanels(
    store,
    makeLoader({
      'county-polling-shock-features': [
        // Suppressed 1_to_9 row with a planted non-null mean — must NEVER leak!
        shockRow({ county_fips_2022: '29510', noaa_ed_heavy_rain_flag: true, noaa_ed_prcp_mean_mm: Number.NaN }),
        // Negative sentinel polling places (-99) — excluded.
        shockRow({ county_fips_2022: '29095', eavs_pollplace_ed_2020: -99, eavs_pollplace_ed_2024: 50, noaa_ed_heavy_rain_flag: true }),
        // Implausible turnout (< 0.1) — excluded.
        shockRow({ State_Abbr: 'GA', county_fips_2022: '13121', eavs_turnout_tot_2024: 500, eavs_active_voters_2024: 100_000, noaa_ed_heavy_rain_flag: true }),
        // Valid county, n < 10 even without band tag — must fail closed.
        shockRow({ State_Abbr: 'AR', county_fips_2022: '05119', eavs_pollplace_ed_2020: 100, eavs_pollplace_ed_2024: 80, noaa_ed_freeze_flag: true }),
      ],
      'polling-wait-times-mrp-county': [
        waitRow({ county_fips_2022: '29510', spae_direct_wait_valid_n: null, spae_direct_wait_n_band: '1_to_9', spae_direct_wait_mean_minutes: 99.9 }),
        waitRow({ State_Abbr: 'AR', county_fips_2022: '05119', spae_direct_wait_valid_n: 7, spae_direct_wait_n_band: null, spae_direct_wait_mean_minutes: 88.8 }),
      ],
    }),
  );
  assert.ok(p);
  assert.equal(p.table!.rows.length, 2);
  const stLouis = p.table!.rows.find((r) => r[0]!.text === 'St. Louis city, MO')!;
  assert.equal(stLouis[2]!.text, 'Heavy rain');
  assert.equal(stLouis[4]!.text, 'Not shown (1–9 answers)');
  assert.equal(stLouis[4]!.missing, true);
  const pulaski = p.table!.rows.find((r) => r[0]!.text === 'Pulaski County, AR')!;
  assert.equal(pulaski[4]!.text, 'No survey answers');
  assert.doesNotMatch(JSON.stringify(p), /99\.9|88\.8|NaN|undefined/);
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

  // Empty shock table -> []
  assert.deepEqual(await pollingShocksPanels(store, makeLoader({})), []);

  // Only artifact county -> []
  assert.deepEqual(
    await pollingShocksPanels(
      store,
      makeLoader({
        'county-polling-shock-features': [
          shockRow({ State_Abbr: 'PA', county_fips_2022: '42003', eavs_pollplace_change_may_be_precincts: undefined, noaa_ed_heavy_rain_flag: true }),
        ],
      }),
    ),
    [],
  );

  // Missing wait & mart-6 tables -> still renders ranked by largest % drop.
  const [fallback] = await pollingShocksPanels(
    store,
    makeLoader({
      'county-polling-shock-features': [shockRow({ eavs_pollplace_ed_2020: 100, eavs_pollplace_ed_2024: 60, noaa_ed_freeze_flag: true })],
    }),
  );
  assert.ok(fallback);
  assert.equal(fallback.table!.rows[0]![4]!.text, 'No survey answers');
  assert.match(fallback.note!, /largest percentage drop/i);
});
