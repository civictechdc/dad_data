import assert from 'node:assert/strict';
import test from 'node:test';
import type { CoreStore } from '../core-store.js';
import { clearDdkCacheForTest, configureDdkClientForTest } from '../ddk-client.js';
import type { OptionalPanelLoader, Row } from '../topic-panels.js';
import { CVR_FORENSICS_COLUMNS, residualCvrScannersPanels, RI_DS200_COLUMNS } from './residual-cvr-scanners-panel.js';

function makeStore(): CoreStore {
  const statesByAbbr = new Map([
    ['CA', { abbr: 'CA', name: 'California', isTerritory: false }],
    ['CO', { abbr: 'CO', name: 'Colorado', isTerritory: false }],
    ['AK', { abbr: 'AK', name: 'Alaska', isTerritory: false }],
    ['MD', { abbr: 'MD', name: 'Maryland', isTerritory: false }],
    ['RI', { abbr: 'RI', name: 'Rhode Island', isTerritory: false }],
    ['DC', { abbr: 'DC', name: 'District of Columbia', isTerritory: false }],
    ['PR', { abbr: 'PR', name: 'Puerto Rico', isTerritory: true }],
  ]);
  const countiesByFips = new Map([
    ['06075', { fips: '06075', stateAbbr: 'CA', name: 'San Francisco County' }],
    ['08041', { fips: '08041', stateAbbr: 'CO', name: 'El Paso County' }],
    ['11001', { fips: '11001', stateAbbr: 'DC', name: 'District of Columbia' }],
    ['24510', { fips: '24510', stateAbbr: 'MD', name: 'Baltimore city' }],
    ['44007', { fips: '44007', stateAbbr: 'RI', name: 'Providence County' }],
    ['44003', { fips: '44003', stateAbbr: 'RI', name: 'Kent County' }],
  ]);
  return { statesByAbbr, countiesByFips } as unknown as CoreStore;
}

const makeLoader = (tables: Record<string, Row[]>): OptionalPanelLoader => async (name) => tables[name] ?? [];

function cvrRow(overrides: Partial<Row> = {}): Row {
  return {
    Year: 2024, State_Abbr: 'CO', geo_code: '08041', election_type: 'general', trust_lane: 'official',
    county_fips_2022: '08041', geo_grain: 'county', canonical_geo_label: 'El Paso County, CO',
    residual_reporting_mode: 'separable_explicit', partial_cvr_coverage: false,
    reconciled_vs_official: true, reconciliation_grade: 'reconciled_strict_1pct',
    top_contest_name: 'Presidential Electors', top_contest_ballots_evaluated: 100000,
    top_contest_residual_votes: 1500, all_contests_ballot_evaluations: 1000000,
    all_contests_undervotes: 120000, all_contests_overvotes: 200,
    all_contests_residual_votes: 120200, is_suppressed: false, ...overrides,
  };
}

function riRow(overrides: Partial<Row> = {}): Row {
  return {
    state_abbr: 'RI', county_fips_2022: '44007', municipality_name: 'Providence', election_year: 2018,
    total_scans: 1000, jam_scans: 2, non_jam_error_scans: 78, no_error_scan_type_count: 920,
    duration_mean_sec: 3.2,
    ballot_sheets: 1, bilingual_ballot_flag: true,
    top_error_scan_type: 'Automatically rejected Ballot with Unreadable mark', ...overrides,
  };
}

test('empty tables gracefully yield zero panels and omit unused columns', async () => {
  assert.equal((CVR_FORENSICS_COLUMNS as readonly string[]).includes('top_contest_residual_vote_rate'), false);
  assert.equal((CVR_FORENSICS_COLUMNS as readonly string[]).includes('all_contests_residual_vote_rate'), false);
  assert.equal((RI_DS200_COLUMNS as readonly string[]).includes('successful_scans'), false);
  assert.deepEqual(await residualCvrScannersPanels(makeStore(), makeLoader({})), []);
});

test('counts races left blank only in the offices\' own records that fit the official totals', async () => {
  const rows: Row[] = [
    cvrRow(),
    cvrRow({
      State_Abbr: 'DC', geo_code: '11001', county_fips_2022: '11001',
      canonical_geo_label: 'District of Columbia, DC',
      top_contest_name: 'President and Vice President', top_contest_ballots_evaluated: 50000, top_contest_residual_votes: 500,
    }),
    // Must stay excluded from official totals:
    cvrRow({ State_Abbr: 'CA', geo_code: '06075', trust_lane: 'third_party_mirror', all_contests_overvotes: 50000, all_contests_residual_votes: 170000 }),
    cvrRow({ State_Abbr: 'MD', geo_code: '24510', trust_lane: 'civic_reference', all_contests_overvotes: 9000, all_contests_residual_votes: 129000 }),
    cvrRow({ State_Abbr: 'CA', geo_code: '06075', residual_reporting_mode: 'candidate_selections_only', all_contests_undervotes: null, all_contests_overvotes: null, all_contests_residual_votes: null }),
    cvrRow({ State_Abbr: 'CA', geo_code: '06075', partial_cvr_coverage: true }),
    cvrRow({ State_Abbr: 'CA', geo_code: '06075', reconciliation_grade: 'overcount_quarantined', reconciled_vs_official: false }),
    cvrRow({ State_Abbr: 'CA', geo_code: '06075', all_contests_undervotes: 1000, all_contests_overvotes: 200, all_contests_residual_votes: 5000 }),
    cvrRow({ State_Abbr: 'MD', geo_code: '24510', all_contests_undervotes: -99, all_contests_overvotes: 20, all_contests_residual_votes: -79 }),
  ];
  const panels = await residualCvrScannersPanels(makeStore(), makeLoader({ 'cvr-county-forensics-summary': rows }));
  assert.equal(panels.length, 1);
  const p = panels[0]!;
  assert.equal(p.heading, 'How often do voters leave a race blank?');
  assert.match(p.text, /^In 2 sets of ballot records from 1 state and D\.C\., voters left 12\.0% of the races on their ballots blank\. Marking too many candidates was rare: 0\.02%\./);
  assert.match(p.text, /In the race for president, blanks and too many marks together were 1\.3%\./);
  assert.match(p.text, /The records don't say why/);
  assert.deepEqual(p.table!.columns, ['Place', 'Races left blank', 'Too many marks', 'No valid vote for president', 'Years']);
  assert.deepEqual(p.table!.rows.map((r) => r.map((c) => c.text)), [
    ['El Paso County, Colorado', '12.0%', '0.02%', '1.5%', '2024'],
    ['District of Columbia', '12.0%', '0.02%', '1.0%', '2024'],
  ]);
  assert.equal(p.table!.rows[0]![0]!.to, '/places/co/08041');
  assert.equal(p.table!.rows[1]![0]!.to, '/places/dc/11001');
  assert.match(p.note ?? '', /2 from other groups, because they can hold the same ballots; 1 with only the votes for candidates; 2 that put blanks and too many marks together, .*; 2 with numbers that don't add up\./);
  assert.doesNotMatch(JSON.stringify(p), /Presidential Electors|unbenchmarked|contest|reconciled/i);
  assert.doesNotMatch(`${p.heading} ${p.text} ${p.note}`, /\b(fraud|rigged|thrown out|tossed|caused|drove)\b/i);
  assert.doesNotMatch(JSON.stringify(panels), /NaN|undefined|null|No years/);
});

test('hides groups of 1 to 10 ballots, also when the rest gives them away, and shows only the race for president', async () => {
  const rows: Row[] = [
    cvrRow({ State_Abbr: 'CO', geo_code: '08041', is_suppressed: true, all_contests_overvotes: null, all_contests_undervotes: null }),
    cvrRow({ State_Abbr: 'CA', geo_code: '06075', canonical_geo_label: 'San Francisco County, CA', all_contests_undervotes: 5, all_contests_overvotes: 0, all_contests_residual_votes: 5 }),
    cvrRow({ State_Abbr: 'MD', geo_code: '24510', canonical_geo_label: 'Baltimore city, MD', all_contests_undervotes: 500, all_contests_overvotes: 4, all_contests_residual_votes: 504 }),
    // Upper-tail complement leak (evals - residual === 5) and tiny denominator (evals === 10):
    cvrRow({ State_Abbr: 'CO', geo_code: '08042', all_contests_ballot_evaluations: 100, all_contests_undervotes: 95, all_contests_overvotes: 0, all_contests_residual_votes: 95 }),
    cvrRow({ State_Abbr: 'CO', geo_code: '08043', all_contests_ballot_evaluations: 10, all_contests_undervotes: 0, all_contests_overvotes: 0, all_contests_residual_votes: 0 }),
    cvrRow({
      State_Abbr: 'AK', geo_code: 'STATE:AK', geo_grain: 'state', county_fips_2022: null,
      canonical_geo_label: 'Alaska (Statewide)', top_contest_name: 'BM#1 - 23AMLS',
      top_contest_residual_votes: 3, all_contests_overvotes: 0, all_contests_undervotes: 1000, all_contests_residual_votes: 1000,
    }),
    cvrRow({
      State_Abbr: 'MD', geo_code: '24510', canonical_geo_label: 'Baltimore city, MD',
      top_contest_ballots_evaluated: 500, top_contest_residual_votes: 495,
      all_contests_overvotes: 0, all_contests_undervotes: 1000, all_contests_residual_votes: 1000,
    }),
    cvrRow({
      Year: 2020, State_Abbr: 'CO', geo_code: '08041', canonical_geo_label: 'El Paso County, CO',
      top_contest_name: 'BM#1 - 23AMLS', top_contest_ballots_evaluated: 5000, top_contest_residual_votes: 200,
      all_contests_overvotes: 0, all_contests_undervotes: 1000, all_contests_residual_votes: 1000,
    }),
  ];
  const panels = await residualCvrScannersPanels(makeStore(), makeLoader({ 'cvr-county-forensics-summary': rows }));
  assert.equal(panels.length, 1);
  const p = panels[0]!;
  const byPlace = new Map(p.table!.rows.map((r) => [r[0]!.text, r]));
  assert.deepEqual([...byPlace.keys()].sort(), ['Alaska (statewide)', 'Baltimore city, Maryland', 'El Paso County, Colorado']);
  const ak = byPlace.get('Alaska (statewide)')!;
  assert.equal(ak[0]!.to, '/places/ak');
  assert.equal(ak[2]!.text, '0.00%');
  assert.deepEqual(ak[3], { text: 'Not in our tables', missing: true });
  assert.deepEqual(byPlace.get('Baltimore city, Maryland')![3], { text: 'Hidden', missing: true });
  assert.doesNotMatch(p.text, /race for president/);
  assert.match(p.note ?? '', /The column on president leaves out Alaska \(2024\) and El Paso County, Colorado \(2020\)\./);
  assert.match(p.note ?? '', /5 where a group of 1 to 10 ballots is hidden for privacy/);
  assert.doesNotMatch(JSON.stringify(panels), /NaN|undefined|null|No years|BM#1|23AMLS/);
});

test('says how often Rhode Island\'s scanners stopped, with jams apart, by kind of ballot', async () => {
  const riRows: Row[] = [
    riRow(),
    riRow({ municipality_name: 'Central Falls', ballot_sheets: 2, bilingual_ballot_flag: true, total_scans: 500, jam_scans: 0, non_jam_error_scans: 55, no_error_scan_type_count: 445 }),
    riRow({ municipality_name: 'North Smithfield', ballot_sheets: 2, bilingual_ballot_flag: false, total_scans: 500, jam_scans: 1, non_jam_error_scans: 49, no_error_scan_type_count: 450 }),
    riRow({ municipality_name: 'Warwick', county_fips_2022: '44003', ballot_sheets: 1, bilingual_ballot_flag: false, total_scans: 1000, jam_scans: 1, non_jam_error_scans: 60, no_error_scan_type_count: 939, duration_mean_sec: null, top_error_scan_type: 'Voter Accepted Blank Ballot' }),
    riRow({ total_scans: 100, jam_scans: 5, non_jam_error_scans: 10, no_error_scan_type_count: 90 }),
    riRow({ total_scans: -99 }),
  ];
  const panels = await residualCvrScannersPanels(makeStore(), makeLoader({ 'ri-2018-ds200-scanner-calibration': riRows }));
  assert.equal(panels.length, 1);
  const p = panels[0]!;
  assert.match(p.text, /^In 2018, ballots went into 4 scanners in Rhode Island 3,000 times\. Paper jams were rare \(0\.13%\), but on 8\.1% the scanner stopped for something else\./);
  assert.match(p.text, /It was 10\.4% where the ballot had two sheets, and 6\.9% where it had one\./);
  // No message is the most common one on 11 scanners or more, so they stand together.
  assert.deepEqual(p.bars, [{ label: 'Something else', value: 4, formatted: '4 (100%)' }]);
  assert.deepEqual(p.table!.columns, ['Ballot', 'Stopped for something else', 'Jammed', 'Seconds for a ballot', 'Times a ballot went in', 'Scanners']);
  assert.deepEqual(p.table!.rows.map((r) => r.map((c) => c.text)), [
    ['1 sheet, English only', '6.0%', '0.10%', 'Not in our tables', '1,000', '1 (1 town)'],
    ['1 sheet, two languages', '7.8%', '0.20%', '3.2', '1,000', '1 (1 town)'],
    ['2 sheets, English only', '9.8%', '0.20%', '3.2', '500', '1 (1 town)'],
    ['2 sheets, two languages', '11.0%', '0.00%', '3.2', '500', '1 (1 town)'],
  ]);
  assert.match(p.note ?? '', /All the towns with two sheets or two languages are in Providence County, so we can't tell/);
  assert.match(p.note ?? '', /not the time that voters waited in line/);
  assert.match(p.note ?? '', /2 scanners are left out/);
  assert.doesNotMatch(JSON.stringify(p), /NaN|undefined|null|No years|percentile|non-jam|optical/);
});

test('offline guard makes zero network fetches when store.catalog.tableMap omits panel aliases', async () => {
  let fetchCalls = 0;
  clearDdkCacheForTest();
  configureDdkClientForTest({
    fetchFn: async () => {
      fetchCalls += 1;
      throw new Error('Unexpected network fetch during offline panel test');
    },
  });
  try {
    const storeWithEmptyCatalog = { ...makeStore(), catalog: { tableMap: new Map() } } as unknown as CoreStore;
    assert.deepEqual(await residualCvrScannersPanels(storeWithEmptyCatalog), []);
    assert.deepEqual(await residualCvrScannersPanels(makeStore()), []);
    assert.equal(fetchCalls, 0);
  } finally {
    clearDdkCacheForTest();
  }
});

test('a state with a hidden presidential county leaks zero presidential counts into the top-line rate', async () => {
  const twoCountyHiddenState: Row[] = [
    cvrRow({ State_Abbr: 'CO', geo_code: '08041', county_fips_2022: '08041', top_contest_ballots_evaluated: 100000, top_contest_residual_votes: 5000 }),
    cvrRow({ State_Abbr: 'CO', geo_code: '08005', county_fips_2022: '08005', canonical_geo_label: 'Arapahoe County, CO', top_contest_ballots_evaluated: 100, top_contest_residual_votes: 5 }),
  ];
  const [alone] = await residualCvrScannersPanels(makeStore(), makeLoader({ 'cvr-county-forensics-summary': twoCountyHiddenState }));
  assert.ok(alone);
  assert.deepEqual(alone.table!.rows[0]![3], { text: 'Hidden', missing: true });
  assert.doesNotMatch(alone.text, /race for president/);

  const withOtherState = [
    ...twoCountyHiddenState,
    cvrRow({
      State_Abbr: 'DC', geo_code: '11001', county_fips_2022: '11001', canonical_geo_label: 'District of Columbia, DC',
      top_contest_name: 'President and Vice President', top_contest_ballots_evaluated: 50000, top_contest_residual_votes: 500,
    }),
  ];
  const [combined] = await residualCvrScannersPanels(makeStore(), makeLoader({ 'cvr-county-forensics-summary': withOtherState }));
  assert.ok(combined);
  const byPlace = new Map(combined.table!.rows.map((r) => [r[0]!.text, r]));
  assert.deepEqual(byPlace.get('Colorado (2 counties)')![3], { text: 'Hidden', missing: true });
  assert.equal(byPlace.get('District of Columbia')![3]!.text, '1.0%');
  assert.match(combined.text, /In the race for president, blanks and too many marks together were 1\.0%\./);
});

test('empty top_contest_name is omitted from otherTopRace, long lists cap at 4, empty municipality_name does not inflate towns, and 2+ specialCounties keep caveat', async () => {
  const cvrRows: Row[] = [
    cvrRow({ State_Abbr: 'CO', geo_code: '08041', top_contest_name: '', top_contest_ballots_evaluated: 1000, top_contest_residual_votes: 20 }),
    cvrRow({ State_Abbr: 'CA', geo_code: '06075', canonical_geo_label: 'San Francisco County, CA', top_contest_name: 'Governor' }),
    cvrRow({ State_Abbr: 'MD', geo_code: '24510', canonical_geo_label: 'Baltimore city, MD', top_contest_name: 'Mayor' }),
    cvrRow({ State_Abbr: 'AK', geo_code: 'STATE:AK', geo_grain: 'state', county_fips_2022: null, canonical_geo_label: 'Alaska (Statewide)', top_contest_name: 'Proposition 1' }),
    cvrRow({ State_Abbr: 'DC', geo_code: '11001', canonical_geo_label: 'District of Columbia, DC', top_contest_name: 'Delegate' }),
    cvrRow({ State_Abbr: 'RI', geo_code: '44007', canonical_geo_label: 'Providence County, RI', top_contest_name: 'U.S. Senate' }),
  ];
  const riRows: Row[] = [
    riRow({ municipality_name: 'Providence', county_fips_2022: '44007', ballot_sheets: 2, bilingual_ballot_flag: true }),
    riRow({ municipality_name: '', county_fips_2022: '44007', ballot_sheets: 2, bilingual_ballot_flag: true }),
    riRow({ municipality_name: 'Warwick', county_fips_2022: '44003', ballot_sheets: 1, bilingual_ballot_flag: true }),
  ];
  const [blankPanel, scannerPanel] = await residualCvrScannersPanels(makeStore(), makeLoader({
    'cvr-county-forensics-summary': cvrRows,
    'ri-2018-ds200-scanner-calibration': riRows,
  }));
  assert.ok(blankPanel && scannerPanel);
  assert.doesNotMatch(blankPanel.note ?? '', /El Paso County/);
  assert.match(blankPanel.note ?? '', /leaves out [^.]* and 1 other\./);
  const twoSheetRow = scannerPanel.table!.rows.find((r) => r[0]!.text === '2 sheets, two languages')!;
  assert.equal(twoSheetRow[5]!.text, '2 (1 town)');
  assert.match(scannerPanel.note ?? '', /All the towns with two sheets or two languages are in Kent County and Providence County, so we can't tell/);
});

test('per-(State_Abbr, Year) grain overlap guard keeps county rows over overlapping state rollups without double-counting (V5-11-M4)', async () => {
  const rows: Row[] = [
    // Overlapping state + county rows for CO 2024: county rows must win, state row must NOT double-count.
    cvrRow({
      Year: 2024, State_Abbr: 'CO', geo_code: 'STATE:CO', geo_grain: 'state', county_fips_2022: null,
      canonical_geo_label: 'Colorado (Statewide)',
      all_contests_ballot_evaluations: 2_000_000, all_contests_undervotes: 400_000,
      all_contests_overvotes: 4000, all_contests_residual_votes: 404_000,
      top_contest_ballots_evaluated: 200_000, top_contest_residual_votes: 10_000,
    }),
    cvrRow({
      Year: 2024, State_Abbr: 'CO', geo_code: '08041', geo_grain: 'county', county_fips_2022: '08041',
      canonical_geo_label: 'El Paso County, CO',
      all_contests_ballot_evaluations: 1_000_000, all_contests_undervotes: 100_000,
      all_contests_overvotes: 1000, all_contests_residual_votes: 101_000,
      top_contest_ballots_evaluated: 100_000, top_contest_residual_votes: 1000,
    }),
    // State-only row for AK 2024 (no sub-state rows exist for AK:2024) must still be kept.
    cvrRow({
      Year: 2024, State_Abbr: 'AK', geo_code: 'STATE:AK', geo_grain: 'state', county_fips_2022: null,
      canonical_geo_label: 'Alaska (Statewide)',
      all_contests_ballot_evaluations: 1_000_000, all_contests_undervotes: 50_000,
      all_contests_overvotes: 500, all_contests_residual_votes: 50_500,
      top_contest_ballots_evaluated: 100_000, top_contest_residual_votes: 2000,
    }),
    // Overlapping state + city rows for MD 2024: sub-state city row must win over state rollup.
    cvrRow({
      Year: 2024, State_Abbr: 'MD', geo_code: 'STATE:MD', geo_grain: 'state', county_fips_2022: null,
      canonical_geo_label: 'Maryland (Statewide)',
      all_contests_ballot_evaluations: 3_000_000, all_contests_undervotes: 600_000,
      all_contests_overvotes: 6000, all_contests_residual_votes: 606_000,
      top_contest_ballots_evaluated: 300_000, top_contest_residual_votes: 15_000,
    }),
    cvrRow({
      Year: 2024, State_Abbr: 'MD', geo_code: '24510', geo_grain: 'city', county_fips_2022: '24510',
      canonical_geo_label: 'Baltimore city, MD',
      all_contests_ballot_evaluations: 1_000_000, all_contests_undervotes: 150_000,
      all_contests_overvotes: 1500, all_contests_residual_votes: 151_500,
      top_contest_ballots_evaluated: 100_000, top_contest_residual_votes: 3000,
    }),
  ];
  const [panel] = await residualCvrScannersPanels(makeStore(), makeLoader({ 'cvr-county-forensics-summary': rows }));
  assert.ok(panel?.table);
  // Total records = 3 (CO county + AK state + MD city), NOT 5; blank rate = (100k + 50k + 150k) / 3M = 10.0%.
  assert.match(panel.text, /^In 3 sets of ballot records from 3 states, voters left 10\.0% of the races on their ballots blank\./);
  assert.match(panel.text, /In the race for president, blanks and too many marks together were 2\.0%\./);
  const byPlace = new Map(panel.table.rows.map((r) => [r[0]!.text, r]));
  assert.equal(byPlace.get('El Paso County, Colorado')![1]!.text, '10.0%');
  assert.equal(byPlace.get('El Paso County, Colorado')![3]!.text, '1.0%');
  assert.equal(byPlace.get('Alaska (statewide)')![1]!.text, '5.0%');
  assert.equal(byPlace.get('Baltimore city, Maryland')![1]!.text, '15.0%');
});
