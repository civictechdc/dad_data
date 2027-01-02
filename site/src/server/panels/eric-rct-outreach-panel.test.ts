/**
 * Unit tests for Story 12 panels on `/topics/voter-rolls`:
 * RCT treatment-vs-control math, 95% CIs, sample-size pairing, k>=11 suppression,
 * NULL/sentinel exclusion, explicit publisher attribution, and empty-table fallback.
 */
import assert from 'node:assert/strict';
import test from 'node:test';
import { buildCoreStoreFromTables } from '../data-service.js';
import {
  CEA_DOI_URL,
  CEA_TABLE,
  computeProportionDiff,
  ericRctOutreachPanels,
  RCT_DOI_URL,
  RCT_TABLE,
  type OptionalTableLoader,
} from './eric-rct-outreach-panel.js';

function makeStore() {
  return buildCoreStoreFromTables({
    dimStates: [
      { State_Abbr: 'NV', state_full: 'Nevada', state_fips: '32', is_territory: false },
      { State_Abbr: 'PA', state_full: 'Pennsylvania', state_fips: '42', is_territory: false },
      { State_Abbr: 'TX', state_full: 'Texas', state_fips: '48', is_territory: false },
      { State_Abbr: 'PR', state_full: 'Puerto Rico', state_fips: '72', is_territory: true },
    ],
    dimCounties: [],
    errataRows: [],
    ericTimeline: [],
    mart3: [{ Year: 2024, State_Abbr: 'PA', county_fips_2022: '42101' }],
  });
}

function makeLoader(tables: Record<string, Array<Record<string, unknown>>>): OptionalTableLoader {
  return async (name) => tables[name] ?? [];
}

const SAMPLE_RCT_ROWS: Array<Record<string, unknown>> = [
  {
    State_Abbr: 'NV',
    stratum_name: 'statewide',
    treatment_arm: 'control',
    eligible_n: 9784,
    registered_n: 429,
    turnout_n: 588,
    turnout_among_registered_denom_n: 804,
    turnout_among_registered_n: 588,
    dem_registered_n: 158,
    rep_registered_n: 110,
    other_registered_n: 161,
    is_k11_suppressed: false,
  },
  {
    State_Abbr: 'NV',
    stratum_name: 'statewide',
    treatment_arm: 'treatment',
    eligible_n: 185609,
    registered_n: 9728,
    turnout_n: 12663,
    turnout_among_registered_denom_n: 16609,
    turnout_among_registered_n: 12663,
    dem_registered_n: 3621,
    rep_registered_n: 2226,
    other_registered_n: 3881,
    is_k11_suppressed: false,
  },
  {
    State_Abbr: 'PA',
    stratum_name: 'all_pa',
    treatment_arm: 'control',
    eligible_n: 119891,
    registered_n: 8741,
    turnout_n: 6420,
    turnout_among_registered_denom_n: 8741,
    turnout_among_registered_n: 6420,
    dem_registered_n: 2972,
    rep_registered_n: 3625,
    other_registered_n: 2144,
    is_k11_suppressed: false,
  },
  {
    State_Abbr: 'PA',
    stratum_name: 'all_pa',
    treatment_arm: 'treatment',
    eligible_n: 2277493,
    registered_n: 189785,
    turnout_n: 142150,
    turnout_among_registered_denom_n: 189785,
    turnout_among_registered_n: 142150,
    dem_registered_n: 64672,
    rep_registered_n: 80440,
    other_registered_n: 44673,
    is_k11_suppressed: false,
  },
  {
    State_Abbr: 'PA',
    stratum_name: 'philly',
    treatment_arm: 'control',
    eligible_n: 14125,
    registered_n: 899,
    turnout_n: 615,
    turnout_among_registered_denom_n: 899,
    turnout_among_registered_n: 615,
    dem_registered_n: 575,
    rep_registered_n: 121,
    other_registered_n: 203,
    is_k11_suppressed: false,
  },
  {
    State_Abbr: 'PA',
    stratum_name: 'philly',
    treatment_arm: 'treatment',
    eligible_n: 262985,
    registered_n: 19249,
    turnout_n: 13273,
    turnout_among_registered_denom_n: 19249,
    turnout_among_registered_n: 13273,
    dem_registered_n: 12599,
    rep_registered_n: 2734,
    other_registered_n: 3916,
    is_k11_suppressed: false,
  },
];

const SAMPLE_CEA_ROWS: Array<Record<string, unknown>> = [
  { Year: 2016, State_Abbr: 'PA', source_fip_code: '42101', county_fips_2022: '42101', geo_resolution: 'county', eric_score: 1, cea: 60 },
  { Year: 2020, State_Abbr: 'PA', source_fip_code: '42101', county_fips_2022: '42101', geo_resolution: 'county', eric_score: 1, cea: 58 },
  { Year: 2020, State_Abbr: 'NV', source_fip_code: '32003', county_fips_2022: '32003', geo_resolution: 'county', eric_score: 1, cea: 68 },
  { Year: 2020, State_Abbr: 'TX', source_fip_code: '48113', county_fips_2022: '48113', geo_resolution: 'county', eric_score: null, cea: 52 },
  // Sentinels, nulls, out-of-range scores, and territories must be excluded cleanly.
  { Year: 2020, State_Abbr: 'TX', source_fip_code: '48201', county_fips_2022: '48201', geo_resolution: 'county', eric_score: null, cea: -99 },
  { Year: 2020, State_Abbr: 'TX', source_fip_code: '48001', county_fips_2022: '48001', geo_resolution: 'county', eric_score: null, cea: null },
  { Year: 2020, State_Abbr: 'TX', source_fip_code: '48003', county_fips_2022: '48003', geo_resolution: 'county', eric_score: null, cea: 145 },
  { Year: 2020, State_Abbr: 'PR', source_fip_code: '72001', county_fips_2022: '72001', geo_resolution: 'county', eric_score: null, cea: 95 },
];

test('computeProportionDiff returns exact difference and Wald 95% CI, rejecting invalid counts', () => {
  const paReg = computeProportionDiff(189785, 2277493, 8741, 119891)!;
  assert.ok(Math.abs(paReg.diff - 0.010423) < 0.0001);
  assert.ok(Math.abs(paReg.ciLow - 0.00891) < 0.0002);
  assert.ok(Math.abs(paReg.ciHigh - 0.01194) < 0.0002);

  assert.equal(computeProportionDiff(-99, 100, 10, 100), null);
  assert.equal(computeProportionDiff(120, 100, 10, 100), null);
  assert.equal(computeProportionDiff(10, 0, 10, 100), null);
  assert.equal(computeProportionDiff(null, 100, 10, 100), null);
});

test('RCT panel reports exact treatment-vs-control sample sizes, lifts, 95% CIs, scope, and avoids double-counting PA strata', async () => {
  const panels = await ericRctOutreachPanels(
    makeStore(),
    makeLoader({ [RCT_TABLE]: SAMPLE_RCT_ROWS, [CEA_TABLE]: SAMPLE_CEA_ROWS }),
  );
  assert.equal(panels.length, 2);

  const rct = panels[0]!;
  assert.equal(rct.id, 'eric-ebu-rct');
  assert.match(rct.text, /2,592,777 eligible people/);
  assert.match(rct.text, /95%/);
  assert.match(rct.text, /1\.0 points in Pennsylvania/);
  assert.match(rct.text, /0\.9 points in Nevada/);
  assert.match(rct.text, /cross zero in every studied state/);
  assert.equal(rct.link?.to, `/data/${RCT_TABLE}`);
  assert.equal(rct.source?.href, RCT_DOI_URL);
  assert.match(rct.note ?? '', /other states or later elections could differ/i);
  assert.match(rct.note ?? '', /not additional people/i);
  assert.match(rct.note ?? '', /Nevada, more people in the study group are counted as voting than as newly registering/i);

  const rows = rct.table!.rows;
  assert.equal(rows.length, 3);
  assert.equal(rows[0]![0]!.text, 'Nevada (statewide)');
  assert.equal(rows[0]![0]!.to, '/places/nv');
  assert.equal(rows[0]![1]!.text, '185,609 / 9,784');
  assert.equal(rows[0]![2]!.text, '5.2% vs. 4.4%');
  assert.match(rows[0]![3]!.text, /^\+0\.9 pp \(\+0\.4 to \+1\.3\)$/);
  assert.match(rows[0]![5]!.text, /38\.1% vs\. 41\.0% \(\u22123\.0 pp, \u22129\.0 to \+3\.0\)/);

  assert.equal(rows[1]![0]!.text, 'Pennsylvania (whole state)');
  assert.equal(rows[1]![0]!.to, '/places/pa');
  assert.equal(rows[1]![1]!.text, '2,277,493 / 119,891');
  assert.equal(rows[1]![2]!.text, '8.3% vs. 7.3%');
  assert.match(rows[1]![3]!.text, /^\+1\.0 pp \(\+0\.9 to \+1\.2\)$/);
  assert.match(rows[1]![4]!.text, /^6\.2% vs\. 5\.4% \(\+0\.9 pp, \+0\.8 to \+1\.0\)$/);
  assert.match(rows[1]![5]!.text, /^55\.4% vs\. 54\.9% \(\+0\.5 pp, \u22120\.7 to \+1\.7\)$/);

  assert.equal(rows[2]![0]!.text, 'Philadelphia');
  assert.ok(!JSON.stringify(rct).includes('NaN'));
  assert.ok(!JSON.stringify(rct).includes('undefined'));
});

test('RCT panel excludes suppressed and sentinel rows and handles unpaired strata safely', async () => {
  const dirtyRows: Array<Record<string, unknown>> = [
    {
      State_Abbr: 'PA',
      stratum_name: 'lehigh',
      treatment_arm: 'control',
      eligible_n: 500,
      registered_n: -99,
      turnout_n: 30,
      dem_registered_n: 0,
      rep_registered_n: 0,
      is_k11_suppressed: false,
    },
    {
      State_Abbr: 'PA',
      stratum_name: 'lehigh',
      treatment_arm: 'treatment',
      eligible_n: 500,
      registered_n: 40,
      turnout_n: 600, // exceeds eligible_n -> invalid proportion
      dem_registered_n: 20,
      rep_registered_n: 20,
      is_k11_suppressed: false,
    },
    {
      State_Abbr: 'PA',
      stratum_name: 'berks',
      treatment_arm: 'control',
      eligible_n: 8,
      registered_n: 1,
      turnout_n: 1,
      is_k11_suppressed: true,
    },
    {
      State_Abbr: 'PA',
      stratum_name: 'berks',
      treatment_arm: 'treatment',
      eligible_n: 100,
      registered_n: 10,
      turnout_n: 5,
      is_k11_suppressed: false,
    },
  ];
  const [rct] = await ericRctOutreachPanels(makeStore(), makeLoader({ [RCT_TABLE]: dirtyRows }));
  assert.ok(rct);
  assert.equal(rct.table!.rows.length, 1);
  const row = rct.table!.rows[0]!;
  assert.equal(row[0]!.text, 'Lehigh County');
  assert.equal(row[2]!.missing, true);
  assert.equal(row[3]!.missing, true);
  assert.equal(row[4]!.missing, true);
  assert.equal(row[5]!.missing, true);
  assert.match(rct.note ?? '', /1 group row was hidden because fewer than 11 people/i);
});

test('Ritter-Tolbert panel attributes researchers, preserves NULL eric_score, filters sentinels, and notes circularity', async () => {
  const [cea] = await ericRctOutreachPanels(makeStore(), makeLoader({ [CEA_TABLE]: SAMPLE_CEA_ROWS }));
  assert.ok(cea);
  assert.equal(cea.id, 'ritter-tolbert-cea');
  assert.match(cea.eyebrow, /Ritter and Tolbert \(2024\)/);
  assert.match(cea.text, /0-to-100 County Election Administration Index/);
  assert.match(cea.text, /not a Civic Tech DC grade/i);
  assert.match(cea.note ?? '', /include ERIC membership as one of the 19 measures/i);
  assert.match(cea.note ?? '', /blank \(not 0\)/i);
  assert.equal(cea.link?.to, `/data/${CEA_TABLE}`);
  assert.equal(cea.source?.href, CEA_DOI_URL);

  const byLabel = new Map(cea.table!.rows.map((r) => [r[0]!.text, r]));
  // TX had 4 rows, 3 invalid (-99, null, 145); PR excluded as territory -> 3 valid rows in 2020.
  assert.equal(byLabel.get('All places in dataset (3 in 2020)')?.[1]?.text, '3');
  assert.equal(byLabel.get('States not flagged in ERIC (1 in 2020)')?.[1]?.text, '1');
  assert.equal(byLabel.get('States not flagged in ERIC (1 in 2020)')?.[3]?.text, '52.0');
  assert.equal(byLabel.get('States not flagged in ERIC (1 in 2020)')?.[2]?.missing, true);
  assert.equal(byLabel.get('ERIC-member states (2 in 2020)')?.[3]?.text, '63.0');
  assert.equal(byLabel.get('Pennsylvania')?.[2]?.text, '60.0');
  assert.equal(byLabel.get('Pennsylvania')?.[3]?.text, '58.0');
  assert.equal(byLabel.get('Nevada')?.[3]?.text, '68.0');
});

test('ericRctOutreachPanels falls back cleanly to [] when optional tables are absent or empty', async () => {
  const panels = await ericRctOutreachPanels(makeStore(), makeLoader({}));
  assert.deepEqual(panels, []);

  const invalidOnly = await ericRctOutreachPanels(
    makeStore(),
    makeLoader({
      [RCT_TABLE]: [{ State_Abbr: 'PA', stratum_name: 'all_pa', treatment_arm: 'treatment', eligible_n: 0 }],
      [CEA_TABLE]: [{ Year: 2020, State_Abbr: 'TX', cea: -99, eric_score: null }],
    }),
  );
  assert.deepEqual(invalidOnly, []);
});
