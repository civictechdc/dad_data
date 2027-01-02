/**
 * Unit tests for Story 12 panels on `/topics/voter-rolls`:
 * column pruning, plain-English copy, D.C. counting, county links,
 * RCT math + 95% ranges, k>=11 suppression, sentinel exclusion, and 0-fetch offline guard.
 */
import assert from 'node:assert/strict';
import test from 'node:test';
import { buildCoreStoreFromTables } from '../data-service.js';
import { clearDdkCacheForTest, configureDdkClientForTest } from '../ddk-client.js';
import {
  CEA_COLUMNS, CEA_DOI_URL, CEA_TABLE, RCT_COLUMNS, RCT_DOI_URL, RCT_TABLE,
  computeProportionDiff, ericRctOutreachPanels, type OptionalTableLoader,
} from './eric-rct-outreach-panel.js';

function makeStore() {
  return buildCoreStoreFromTables({
    dimStates: [
      { State_Abbr: 'DC', state_full: 'District of Columbia', state_fips: '11', is_territory: false },
      { State_Abbr: 'NV', state_full: 'Nevada', state_fips: '32', is_territory: false },
      { State_Abbr: 'PA', state_full: 'Pennsylvania', state_fips: '42', is_territory: false },
      { State_Abbr: 'TX', state_full: 'Texas', state_fips: '48', is_territory: false },
      { State_Abbr: 'PR', state_full: 'Puerto Rico', state_fips: '72', is_territory: true },
    ],
    dimCounties: [
      { county_fips_2022: '42101', State_Abbr: 'PA', county_name: 'Philadelphia County' },
      { county_fips_2022: '42077', State_Abbr: 'PA', county_name: 'Lehigh County' },
      { county_fips_2022: '42011', State_Abbr: 'PA', county_name: 'Berks County' },
    ],
    errataRows: [],
    ericTimeline: [],
    mart3: [{ Year: 2024, State_Abbr: 'PA', county_fips_2022: '42101' }],
  });
}

const makeLoader = (tables: Record<string, Array<Record<string, unknown>>>): OptionalTableLoader =>
  async (name) => tables[name] ?? [];

const rctRow = (
  State_Abbr: string, stratum_name: string, treatment_arm: string, eligible_n: number,
  registered_n: number, turnout_n: number, dem_registered_n: number, rep_registered_n: number,
  turnout_among_registered_denom_n = registered_n, is_k11_suppressed = false,
): Record<string, unknown> => ({
  State_Abbr, stratum_name, treatment_arm, eligible_n, registered_n, turnout_n,
  turnout_among_registered_denom_n, dem_registered_n, rep_registered_n, is_k11_suppressed,
});

const SAMPLE_RCT_ROWS: Array<Record<string, unknown>> = [
  rctRow('NV', 'statewide', 'control', 9784, 429, 588, 158, 110, 804),
  rctRow('NV', 'statewide', 'treatment', 185609, 9728, 12663, 3621, 2226, 16609),
  rctRow('PA', 'all_pa', 'control', 119891, 8741, 6420, 2972, 3625),
  rctRow('PA', 'all_pa', 'treatment', 2277493, 189785, 142150, 64672, 80440),
  rctRow('PA', 'philly', 'control', 14125, 899, 615, 575, 121),
  rctRow('PA', 'philly', 'treatment', 262985, 19249, 13273, 12599, 2734),
  rctRow('PA', 'lehigh', 'control', 3495, 260, 182, 97, 87),
  rctRow('PA', 'lehigh', 'treatment', 67378, 4967, 3638, 2008, 1650),
  rctRow('PA', 'berks', 'control', 4489, 279, 195, 109, 100),
  rctRow('PA', 'berks', 'treatment', 84687, 5699, 4266, 2003, 2299),
  rctRow('PA', 'restofstate', 'control', 97782, 7303, 5428, 2191, 3317),
  rctRow('PA', 'restofstate', 'treatment', 1862443, 159870, 120973, 48062, 73757),
];

const SAMPLE_CEA_ROWS: Array<Record<string, unknown>> = [
  { Year: 2012, State_Abbr: 'DC', eric_score: 1, cea: 55 },
  { Year: 2014, State_Abbr: 'DC', eric_score: 1, cea: 57 },
  { Year: 2016, State_Abbr: 'PA', eric_score: 1, cea: 60 },
  { Year: 2016, State_Abbr: 'DC', eric_score: 1, cea: 64 },
  { Year: 2018, State_Abbr: 'PA', eric_score: 1, cea: 61 },
  { Year: 2020, State_Abbr: 'PA', eric_score: 1, cea: 58 },
  { Year: 2020, State_Abbr: 'NV', eric_score: 1, cea: 68 },
  { Year: 2020, State_Abbr: 'DC', eric_score: 1, cea: 70 },
  { Year: 2020, State_Abbr: 'TX', eric_score: null, cea: 52 },
  // Sentinels, nulls, out-of-range scores, and territories must be excluded cleanly.
  { Year: 2020, State_Abbr: 'TX', eric_score: null, cea: -99 },
  { Year: 2020, State_Abbr: 'TX', eric_score: null, cea: null },
  { Year: 2020, State_Abbr: 'TX', eric_score: null, cea: 145 },
  { Year: 2020, State_Abbr: 'PR', eric_score: null, cea: 95 },
];

test('column projections omit unused fields while keeping k>=11 suppression column', () => {
  assert.deepEqual(RCT_COLUMNS, [
    'State_Abbr', 'stratum_name', 'treatment_arm', 'eligible_n', 'registered_n', 'turnout_n',
    'turnout_among_registered_denom_n', 'dem_registered_n', 'rep_registered_n', 'is_k11_suppressed',
  ]);
  assert.deepEqual(CEA_COLUMNS, ['Year', 'State_Abbr', 'eric_score', 'cea']);
});

test('computeProportionDiff returns exact difference and Wald 95% range, rejecting invalid counts', () => {
  const paReg = computeProportionDiff(189785, 2277493, 8741, 119891)!;
  assert.ok(Math.abs(paReg.diff - 0.010423) < 0.0001);
  assert.ok(Math.abs(paReg.ciLow - 0.00891) < 0.0002);
  assert.ok(Math.abs(paReg.ciHigh - 0.01194) < 0.0002);
  assert.equal(computeProportionDiff(-99, 100, 10, 100), null);
  assert.equal(computeProportionDiff(120, 100, 10, 100), null);
  assert.equal(computeProportionDiff(10, 0, 10, 100), null);
  assert.equal(computeProportionDiff(null, 100, 10, 100), null);
});

test('the postcard experiment says what the cards did, with the results of both groups and links to the counties', async () => {
  const panels = await ericRctOutreachPanels(
    makeStore(),
    makeLoader({ [RCT_TABLE]: SAMPLE_RCT_ROWS, [CEA_TABLE]: SAMPLE_CEA_ROWS }),
  );
  assert.equal(panels.length, 2);

  const rct = panels[0]!;
  assert.equal(rct.id, 'eric-ebu-rct');
  assert.match(rct.heading, /\?$/);
  assert.match(rct.text, /Nevada and Pennsylvania sent postcards to 2,463,102 of them\. 129,675 others, picked at random, got none\./);
  assert.match(rct.text, /In Nevada, 5\.2% of the people who got a card registered, and 4\.4% of the others\. In Pennsylvania, it was 8\.3% and 7\.3%\./);
  assert.match(rct.text, /More of them voted, too: 6\.8% instead of 6\.0% in Nevada and 6\.2% instead of 5\.4% in Pennsylvania\./);
  assert.match(rct.text, /Neither big party clearly gained/);
  assert.match(rct.note ?? '', /Others could see different results/);
  assert.match(rct.note ?? '', /Where the range includes zero, chance alone/);
  assert.match(rct.note ?? '', /Whole households got a card or none/);
  // Nevada let people register on Election Day only from 2020 on, so that can't be why more people voted than registered.
  assert.match(rct.note ?? '', /two counts of registered people in Nevada\..*smaller one \(9,728 with a card and 429 without\).*larger one \(16,609 and 804\).*doesn't say how the two counts differ/);
  assert.doesNotMatch(rct.note ?? '', /on Election Day/);
  assert.equal(rct.link?.to, `/data/${RCT_TABLE}`);
  assert.equal(rct.source?.href, RCT_DOI_URL);
  assert.equal(rct.table!.columns.length, 5);

  const rctText = JSON.stringify(rct);
  assert.doesNotMatch(rctText, /\bpp\b|95% CI|Rep\.|D\+R|\breg\.|\blift\b|dataset|Rows in /i);
  assert.doesNotMatch(rctText, /NaN|undefined|null|No years/);

  const rows = rct.table!.rows;
  assert.equal(rows.length, 6);
  assert.deepEqual([rows[0]![0]!.text, rows[0]![0]!.to], ['Nevada (statewide)', '/places/nv']);
  assert.equal(rows[0]![4]!.text, '185,609 and 9,784');
  assert.equal(rows[0]![1]!.text, '5.2% and 4.4% (+0.9 points, +0.4 to +1.3)');
  assert.equal(rows[0]![3]!.text, '38.1% and 41.0% (\u22123.0 points, \u22129.0 to +3.0)');
  assert.deepEqual([rows[1]![0]!.text, rows[1]![0]!.to], ['Pennsylvania (whole state)', '/places/pa']);
  assert.equal(rows[1]![1]!.text, '8.3% and 7.3% (+1.0 points, +0.9 to +1.2)');
  assert.equal(rows[1]![2]!.text, '6.2% and 5.4% (+0.9 points, +0.8 to +1.0)');
  assert.equal(rows[1]![3]!.text, '55.4% and 54.9% (+0.5 points, \u22120.7 to +1.7)');
  assert.deepEqual([rows[2]![0]!.text, rows[2]![0]!.to], ['Philadelphia', '/places/pa/42101']);
  assert.deepEqual([rows[3]![0]!.text, rows[3]![0]!.to], ['Lehigh County', '/places/pa/42077']);
  assert.deepEqual([rows[4]![0]!.text, rows[4]![0]!.to], ['Berks County', '/places/pa/42011']);
  assert.equal(rows[5]![0]!.text, 'Rest of Pennsylvania');
  assert.equal('to' in rows[5]![0]!, false);
});

test('RCT panel excludes suppressed and sentinel rows and handles unpaired strata safely', async () => {
  const dirtyRows: Array<Record<string, unknown>> = [
    rctRow('PA', 'lehigh', 'control', 500, -99, 30, 0, 0),
    rctRow('PA', 'lehigh', 'treatment', 500, 40, 600, 20, 20),
    rctRow('PA', 'berks', 'control', 8, 1, 1, 0, 0, 1, true),
    rctRow('PA', 'berks', 'treatment', 100, 20, 15, 0, 0),
  ];
  const [rct] = await ericRctOutreachPanels(makeStore(), makeLoader({ [RCT_TABLE]: dirtyRows }));
  assert.ok(rct);
  assert.equal(rct.table!.rows.length, 1);
  const row = rct.table!.rows[0]!;
  assert.equal(row[0]!.text, 'Lehigh County');
  assert.equal(row[1]!.missing, true);
  assert.equal(row[2]!.missing, true);
  assert.equal(row[3]!.missing, true);
  assert.doesNotMatch(rct.text, /registered, and|voted, too/);
  assert.match(rct.note ?? '', /1 group is hidden because fewer than 11 people/);
  assert.doesNotMatch(JSON.stringify([rct]), /NaN|undefined|null|No years/);
});

test('RCT panel enforces defense-in-depth k>=11 suppression when is_k11_suppressed is false, checks control two-counts, and reports turnout without regDiff', async () => {
  const rows: Array<Record<string, unknown>> = [
    // Valid paired NV stratum where control alone has turnoutRegDenom > registered, and registered_n is missing on treatment (regDiff null, turnoutDiff positive).
    rctRow('NV', 'statewide', 'control', 10000, 429, 500, 158, 110, 804, false),
    rctRow('NV', 'statewide', 'treatment', 10000, -99, 800, 200, 150, 800, false),
    // Unflagged k<11 cell (count of 5) must still be suppressed and omitted even with is_k11_suppressed: false.
    rctRow('PA', 'berks', 'control', 500, 5, 20, 0, 0, 20, false),
    rctRow('PA', 'berks', 'treatment', 500, 40, 30, 15, 15, 40, false),
  ];
  const [rct] = await ericRctOutreachPanels(makeStore(), makeLoader({ [RCT_TABLE]: rows }));
  assert.ok(rct);
  assert.equal(rct.table!.rows.length, 1);
  assert.equal(rct.table!.rows[0]![0]!.text, 'Nevada (statewide)');
  assert.match(rct.text, /More of the people who got a card voted: 8\.0% instead of 5\.0% in Nevada\./);
  assert.match(rct.note ?? '', /two counts of registered people in Nevada\..*smaller one \(429 of the people who got no card\).*larger one \(804\)/);
  assert.match(rct.note ?? '', /1 group is hidden because fewer than 11 people/);
});

test('the researchers\' scores are shown as theirs, for at most 4 years, and ERIC isn\'t given credit for them', async () => {
  const [cea] = await ericRctOutreachPanels(makeStore(), makeLoader({ [CEA_TABLE]: SAMPLE_CEA_ROWS }));
  assert.ok(cea);
  assert.equal(cea.id, 'ritter-tolbert-cea');
  assert.equal(cea.eyebrow, 'Ritter and Tolbert (2024), 2014 to 2020');
  assert.deepEqual(cea.table!.columns, [
    'Group', 'Places scored in 2020', 'Middle score, 2014', 'Middle score, 2016', 'Middle score, 2018', 'Middle score, 2020',
  ]);
  assert.match(cea.text, /gave 4 counties and cities a score from 0 to 100 for 2020.*It isn't our grade\. The middle score of all places was 63\.0 in 2020, and 57\.0 in 2014\./);
  assert.match(cea.note ?? '', /one of the 19 measures\. So states in ERIC score higher for that alone/);
  assert.match(cea.note ?? '', /in ERIC each year: D\.C\. in 2014 and 2 states and D\.C\. in 2020\./);
  assert.match(cea.note ?? '', /Each place counts the same, whatever its number of voters/);
  assert.equal(cea.link?.to, `/data/${CEA_TABLE}`);
  assert.equal(cea.source?.href, CEA_DOI_URL);

  const byLabel = new Map(cea.table!.rows.map((r) => [r[0]!.text, r]));
  assert.equal(byLabel.get('In ERIC (2 states and D.C. in 2020)')?.[1]?.text, '3');
  assert.equal(byLabel.get('In ERIC (2 states and D.C. in 2020)')?.[5]?.text, '68.0');
  assert.equal(byLabel.get('Not in ERIC (1 state in 2020)')?.[1]?.text, '1');
  assert.equal(byLabel.get('Not in ERIC (1 state in 2020)')?.[5]?.text, '52.0');
  assert.equal(byLabel.get('Not in ERIC (1 state in 2020)')?.[3]?.missing, true);
  assert.equal(byLabel.get('All places (3 states and D.C. in 2020)')?.[1]?.text, '4');
  assert.doesNotMatch(JSON.stringify([cea]), /dataset|Rows in |NaN|undefined|null|No years/i);
});

test('default loader performs 0 HTTP fetches when store.catalog.tableMap omits both aliases', async (t) => {
  clearDdkCacheForTest();
  let fetches = 0;
  configureDdkClientForTest({
    fetchFn: async () => {
      fetches += 1;
      throw new Error('Unexpected network fetch in offline unit test');
    },
  });
  t.after(() => clearDdkCacheForTest());

  assert.deepEqual(await ericRctOutreachPanels(makeStore()), []);
  assert.equal(fetches, 0);
});

test('ericRctOutreachPanels falls back cleanly to [] when optional tables are absent or invalid', async () => {
  assert.deepEqual(await ericRctOutreachPanels(makeStore(), makeLoader({})), []);
  assert.deepEqual(
    await ericRctOutreachPanels(makeStore(), makeLoader({
      [RCT_TABLE]: [{ State_Abbr: 'PA', stratum_name: 'all_pa', treatment_arm: 'treatment', eligible_n: 0 }],
      [CEA_TABLE]: [{ Year: 2020, State_Abbr: 'TX', cea: -99, eric_score: null }],
    })),
    [],
  );
});
