import assert from 'node:assert/strict';
import test from 'node:test';
import type { CoreStore } from '../core-store.js';
import { clearDdkCacheForTest, configureDdkClientForTest } from '../ddk-client.js';
import type { OptionalPanelLoader, Row } from '../topic-panels.js';
import { CVR_FORENSICS_COLUMNS, CVR_METHODS_COLUMNS, residualCvrScannersPanels, RI_DS200_COLUMNS } from './residual-cvr-scanners-panel.js';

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

function methodRow(overrides: Partial<Row> = {}): Row {
  return {
    Year: 2024, State_Abbr: 'CO', geo_code: '08041', election_type: 'general', trust_lane: 'official',
    voting_method_group: 'mail_absentee', ballots_cast: 90000, county_total_ballots: 100000,
    ballot_share: 0.9, is_suppressed: false, ...overrides,
  };
}

function riRow(overrides: Partial<Row> = {}): Row {
  return {
    state_abbr: 'RI', county_fips_2022: '44007', municipality_name: 'Providence', election_year: 2018,
    total_scans: 1000, jam_scans: 2, non_jam_error_scans: 78, no_error_scan_type_count: 920,
    duration_mean_sec: 3.2, duration_median_sec: 3.0, duration_p99_sec: 12.0,
    ballot_sheets: 1, bilingual_ballot_flag: true,
    top_error_scan_type: 'Automatically rejected Ballot with Unreadable mark', ...overrides,
  };
}

test('empty tables gracefully yield zero panels and omit unused columns', async () => {
  assert.equal((CVR_FORENSICS_COLUMNS as readonly string[]).includes('top_contest_residual_vote_rate'), false);
  assert.equal((CVR_FORENSICS_COLUMNS as readonly string[]).includes('all_contests_residual_vote_rate'), false);
  assert.equal((CVR_METHODS_COLUMNS as readonly string[]).includes('county_fips_2022'), false);
  assert.equal((RI_DS200_COLUMNS as readonly string[]).includes('successful_scans'), false);
  assert.deepEqual(await residualCvrScannersPanels(makeStore(), makeLoader({})), []);
});

test('isolates official lane, uses 6 cols, full state names, D.C. counting, and plain copy', async () => {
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
  const methods: Row[] = [
    methodRow(),
    methodRow({ voting_method_group: 'in_person_ed', ballots_cast: 10000, ballot_share: 0.1 }),
    methodRow({ State_Abbr: 'DC', geo_code: '11001', voting_method_group: 'mail_absentee', ballots_cast: 30000, county_total_ballots: 50000, ballot_share: 0.6 }),
    methodRow({ trust_lane: 'third_party_mirror', voting_method_group: 'early_in_person', ballots_cast: 50000, ballot_share: 0.5 }),
  ];
  const panels = await residualCvrScannersPanels(makeStore(), makeLoader({
    'cvr-county-forensics-summary': rows,
    'cvr-county-ballot-method-summary': methods,
  }));
  assert.equal(panels.length, 1);
  const p = panels[0]!;
  assert.equal(p.table?.columns.length, 6);
  assert.equal(p.table?.rows.length, 2);
  assert.match(p.eyebrow, /\(1 state and D\.C\.\)/);
  assert.match(p.note ?? '', /across 1 state and D\.C\./);
  const coRow = p.table!.rows[0]!;
  const dcRow = p.table!.rows[1]!;
  assert.equal(coRow[0]!.text, 'El Paso County, Colorado');
  assert.equal(coRow[0]!.to, '/places/co/08041');
  assert.equal(coRow[2]!.text, '12.0%');
  assert.equal(coRow[3]!.text, '0.02%');
  assert.equal(coRow[4]!.text, '1.5%');
  assert.equal(coRow[5]!.text, '90% mail, 10% Election Day');
  assert.equal(dcRow[0]!.text, 'District of Columbia');
  assert.equal(dcRow[0]!.to, '/places/dc/11001');
  assert.match(p.text, /On the 2 records led by president/);
  assert.match(p.note ?? '', /2 third-party or civic-reference records/);
  assert.match(p.note ?? '', /1 official record that lists only candidate choices/);
  assert.match(p.note ?? '', /2 conflicting records were excluded/);
  assert.match(p.note ?? '', /combine blank and over-marked counts/);
  assert.doesNotMatch(p.note ?? '', /Presidential Electors|unbenchmarked|forensics|calibration/i);
  assert.doesNotMatch(`${p.heading} ${p.text} ${p.note}`, /\b(fraud|rigged|thrown out|tossed|caused|drove)\b/i);
  assert.doesNotMatch(JSON.stringify(panels), /NaN|undefined|null|No years/);
});

test('enforces k >= 11 suppression incl. upper-tail complements and Hidden top-contest cells', async () => {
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
      top_contest_name: 'BM#2 - 24TEST', top_contest_ballots_evaluated: 500, top_contest_residual_votes: 495,
      all_contests_overvotes: 0, all_contests_undervotes: 1000, all_contests_residual_votes: 1000,
    }),
    cvrRow({
      Year: 2020, State_Abbr: 'CO', geo_code: '08041', canonical_geo_label: 'El Paso County, CO',
      top_contest_name: 'BM#1 - 23AMLS', top_contest_ballots_evaluated: 5000, top_contest_residual_votes: 200,
      all_contests_overvotes: 0, all_contests_undervotes: 1000, all_contests_residual_votes: 1000,
    }),
  ];
  const methods: Row[] = [
    methodRow({ State_Abbr: 'AK', geo_code: 'STATE:AK', voting_method_group: 'mail_absentee', ballots_cast: 5, county_total_ballots: 500, ballot_share: 0.01 }),
    methodRow({ State_Abbr: 'AK', geo_code: 'STATE:AK', voting_method_group: 'in_person_ed', ballots_cast: 495, county_total_ballots: 500, ballot_share: 0.99 }),
    methodRow({ State_Abbr: 'AK', geo_code: 'STATE:AK', voting_method_group: 'early_in_person', ballots_cast: 40, county_total_ballots: 50, ballot_share: 0.8 }),
  ];
  const panels = await residualCvrScannersPanels(makeStore(), makeLoader({
    'cvr-county-forensics-summary': rows,
    'cvr-county-ballot-method-summary': methods,
  }));
  assert.equal(panels.length, 1);
  const p = panels[0]!;
  assert.equal(p.table?.rows.length, 3);
  const akRow = p.table!.rows.find((r) => r[0]!.text.startsWith('Alaska'))!;
  const mdRow = p.table!.rows.find((r) => r[0]!.text.startsWith('Baltimore'))!;
  const coRow = p.table!.rows.find((r) => r[0]!.text.startsWith('El Paso'))!;
  assert.equal(akRow[0]!.to, '/places/ak');
  assert.equal(akRow[3]!.text, '0.00%');
  assert.equal(akRow[4]!.text, 'Hidden');
  assert.equal(akRow[5]!.text, 'Not split by method');
  assert.equal(mdRow[4]!.text, 'Hidden');
  assert.equal(coRow[0]!.text, 'El Paso County, Colorado');
  assert.match(p.note ?? '', /El Paso County, Colorado \(2020: Ballot Measure 1\)/);
  assert.doesNotMatch(p.note ?? '', /BM#1|23AMLS/);
  assert.match(p.note ?? '', /5 privacy-hidden official records/);
  assert.doesNotMatch(JSON.stringify(panels), /NaN|undefined|null|No years/);
});

test('RI 2018 DS200 panel uses 6 cols, mean-vs-median note, small-N caveat, and k>=11 bar rollup', async () => {
  const riRows: Row[] = [
    riRow(),
    riRow({ municipality_name: 'Central Falls', ballot_sheets: 2, bilingual_ballot_flag: true, total_scans: 500, jam_scans: 0, non_jam_error_scans: 55, no_error_scan_type_count: 445 }),
    riRow({ municipality_name: 'North Smithfield', ballot_sheets: 2, bilingual_ballot_flag: false, total_scans: 500, jam_scans: 1, non_jam_error_scans: 49, no_error_scan_type_count: 450 }),
    riRow({ municipality_name: 'Warwick', county_fips_2022: '44003', ballot_sheets: 1, bilingual_ballot_flag: false, total_scans: 1000, jam_scans: 1, non_jam_error_scans: 60, no_error_scan_type_count: 939, duration_mean_sec: null, top_error_scan_type: 'Voter Accepted Blank Ballot' }),
    riRow({ total_scans: 100, jam_scans: 5, non_jam_error_scans: 10, no_error_scan_type_count: 90 }),
    riRow({ total_scans: -99 }),
  ];
  const panels = await residualCvrScannersPanels(makeStore(), makeLoader({ 'ri-2018-ds200-scanner-calibration': riRows }));
  assert.equal(panels.length, 2);
  const [barPanel, tablePanel] = panels;
  assert.match(barPanel!.eyebrow, /optical ballot scanners/);
  assert.match(barPanel!.text, /Election Systems & Software \(ES&S\) DS200/);
  assert.doesNotMatch(`${barPanel!.text} ${tablePanel!.text}`, /auto-rejected|non-normal alert/i);
  assert.equal(barPanel!.bars?.length, 1);
  assert.match(barPanel!.bars![0]!.label, /^Other alert/);
  assert.equal(tablePanel!.table?.columns.length, 6);
  assert.equal(tablePanel!.table?.columns[5], 'Average scan time');
  assert.equal(tablePanel!.table?.rows.length, 4);
  assert.equal(tablePanel!.table!.rows[0]![1]!.text, '1 (1 town)');
  assert.equal(tablePanel!.table!.rows[3]![4]!.text, '11.0%');
  assert.match(tablePanel!.text, /1 town: 1 scanner, 1 jam/);
  assert.match(tablePanel!.note ?? '', /typical scanner average \(pulled up by stops\)/);
  assert.match(tablePanel!.note ?? '', /middle single scan took 3\.0 sec and the 99th-percentile scan took 12\.0 sec/);
  assert.match(tablePanel!.note ?? '', /2 rows excluded/);
  assert.match(tablePanel!.note ?? '', /Providence County/);
  assert.doesNotMatch(JSON.stringify(panels), /NaN|undefined|null|No years/);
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
