import assert from 'node:assert/strict';
import test from 'node:test';
import type { CoreStore } from '../core-store.js';
import { clearDdkCacheForTest, configureDdkClientForTest } from '../ddk-client.js';
import type { OptionalPanelLoader, Row } from '../topic-panels.js';
import { mailRejectionsDeepPanels } from './mail-rejections-deep-panel.js';

const assertCleanSerialization = (panels: unknown) => {
  assert.doesNotMatch(JSON.stringify(panels), /\b(?:NaN|undefined|null)\b|No years/);
};

function fakeStore(tableAliases: readonly string[] = []): CoreStore {
  const statesByAbbr = new Map([
    ['DC', { abbr: 'DC', name: 'District of Columbia', isTerritory: false }],
    ['NV', { abbr: 'NV', name: 'Nevada', isTerritory: false }],
    ['CO', { abbr: 'CO', name: 'Colorado', isTerritory: false }],
    ['WA', { abbr: 'WA', name: 'Washington', isTerritory: false }],
    ['CA', { abbr: 'CA', name: 'California', isTerritory: false }],
    ['PA', { abbr: 'PA', name: 'Pennsylvania', isTerritory: false }],
    ['AZ', { abbr: 'AZ', name: 'Arizona', isTerritory: false }],
    ['GA', { abbr: 'GA', name: 'Georgia', isTerritory: false }],
  ]);
  const countiesByFips = new Map([
    ['42101', { fips: '42101', stateAbbr: 'PA', name: 'Philadelphia County' }],
    ['04013', { fips: '04013', stateAbbr: 'AZ', name: 'Maricopa County' }],
    ['13121', { fips: '13121', stateAbbr: 'GA', name: 'Fulton County' }],
  ]);
  const tableMap = new Map(tableAliases.map((a) => [a, {}]));
  return { statesByAbbr, countiesByFips, catalog: { tableMap } } as unknown as CoreStore;
}

const loaderOf = (tables: Record<string, Row[]>): OptionalPanelLoader =>
  async (name) => tables[name] ?? [];

test('returns empty array cleanly with zero network fetches when catalog omits aliases', async () => {
  let fetches = 0;
  clearDdkCacheForTest();
  configureDdkClientForTest({
    fetchFn: async () => {
      fetches += 1;
      throw new Error('Unexpected HTTP fetch during offline test');
    },
  });
  try {
    const panels = await mailRejectionsDeepPanels(fakeStore([]));
    assert.deepEqual(panels, []);
    assert.equal(fetches, 0);
    assertCleanSerialization(panels);
  } finally {
    clearDdkCacheForTest();
  }
});

test('balanced-panel signature trend handles D.C. accurately, drops unused sigrej_pct, and flags leave-one-out', async () => {
  const requestedColumns: Record<string, string[]> = {};
  const loader: OptionalPanelLoader = async (name, cols) => {
    requestedColumns[name] = cols ?? [];
    if (name !== 'street-50state-sigrej-2010-2022') return [];
    return [
      { Year: 2020, State_Abbr: 'NV', absmail_total: 1000, sigrej_count: 5, all_cures_count: 99 },
      { Year: 2022, State_Abbr: 'NV', absmail_total: 1000, sigrej_count: 10, all_cures_count: 99 },
      { Year: 2020, State_Abbr: 'CO', absmail_total: 1000, sigrej_count: 2 },
      { Year: 2022, State_Abbr: 'CO', absmail_total: 1000, sigrej_count: 2 },
      { Year: 2020, State_Abbr: 'DC', absmail_total: 1000, sigrej_count: 2 },
      { Year: 2022, State_Abbr: 'DC', absmail_total: 1000, sigrej_count: 2 },
      { Year: 2020, State_Abbr: 'CA', absmail_total: 5000, sigrej_count: 40 },
      { Year: 2022, State_Abbr: 'CA', absmail_total: null, sigrej_count: null },
    ];
  };
  const panels = await mailRejectionsDeepPanels(fakeStore(), loader);
  assert.equal(panels.length, 1);
  assert.ok(!requestedColumns['street-50state-sigrej-2010-2022']!.includes('all_cures_count'));
  assert.ok(!requestedColumns['street-50state-sigrej-2010-2022']!.includes('sigrej_pct'));
  assert.match(panels[0]!.text, /2 states and D\.C\. reporting every election/);
  assert.match(panels[0]!.text, /of 3 states and D\.C\. in the file/);
  assert.match(panels[0]!.text, /Removing Nevada accounts for over half/);
  assert.match(panels[0]!.trend![0]!.ranked!.heading, /top 3 of 2 states and D\.C\. reporting/);
  assert.match(panels[0]!.note!, /California has no 2022 count/);
  assertCleanSerialization(panels);
});

test('WA general vs primary comparison contrasts signature mismatches with late arrivals and scopes 4-state snapshots', async () => {
  const requestedColumns: Record<string, string[]> = {};
  const waRows: Row[] = [];
  for (let i = 1; i <= 39; i++) {
    const fips = `53${String(i * 2 - 1).padStart(3, '0')}`;
    waRows.push({ Year: 2024, election_label: 'General Nov  5 2024', State_Abbr: 'WA', county_fips_2022: fips, total_votes: 1000, rejected_total: 10, sig_mismatch_rej: 6, too_late_rej: 1 });
    waRows.push({ Year: 2024, election_label: 'Primary Aug  6 2024', State_Abbr: 'WA', county_fips_2022: fips, total_votes: 1000, rejected_total: 12, sig_mismatch_rej: 2, too_late_rej: 8 });
  }
  const loader: OptionalPanelLoader = async (name, cols) => {
    requestedColumns[name] = cols ?? [];
    if (name === 'wa-signature-late-rejections') return waRows;
    if (name === 'wi-md-or-az-mail-returns-2024-2026') {
      return [
        // MD earlier snapshot & primary must NOT be summed alongside latest general snapshot
        { State_Abbr: 'MD', Year: 2026, election_label: '2026 Primary', geo_level: 'county', county_fips_2022: '24001', report_date: '2026-06-30', party_group: 'ALL', ballots_sent: 500, ballots_returned: 400, ballots_accepted: 390 },
        { State_Abbr: 'MD', Year: 2026, election_label: '2026 General', geo_level: 'county', county_fips_2022: '24001', report_date: '2026-11-10', party_group: 'ALL', ballots_sent: 1000, ballots_returned: 800, ballots_accepted: 790 },
        { State_Abbr: 'MD', Year: 2026, election_label: '2026 General', geo_level: 'county', county_fips_2022: '24001', report_date: '2026-11-22', party_group: 'ALL', ballots_sent: 1000, ballots_returned: 900, ballots_accepted: 891 },
        { State_Abbr: 'MD', Year: 2026, election_label: '2026 General', geo_level: 'county', county_fips_2022: '24001', report_date: '2026-11-22', party_group: 'DEM', ballots_sent: 600, ballots_returned: 550, ballots_accepted: 545 },
        // WI daily cumulative & earlier date must NOT be summed alongside latest general county snapshot
        { State_Abbr: 'WI', Year: 2026, election_label: '2026 General', geo_level: 'county', county_fips_2022: '55001', report_date: '2026-11-04', party_group: 'ALL', ballots_sent: 500, ballots_returned: 450, ballots_accepted: null },
        { State_Abbr: 'WI', Year: 2026, election_label: '2026 General', geo_level: 'county', county_fips_2022: '55001', report_date: '2026-11-01', party_group: 'ALL', ballots_sent: 500, ballots_returned: 300, ballots_accepted: null },
        { State_Abbr: 'WI', Year: 2026, election_label: '2026 General', geo_level: 'county_daily_cumulative', county_fips_2022: '55001', report_date: '2026-11-03', party_group: 'ALL', ballots_sent: 500, ballots_returned: 400, ballots_accepted: null },
        // OR daily cumulative uses latest date formatted plainly (not ISO)
        { State_Abbr: 'OR', Year: 2024, election_label: 'Nov 5 2024 General', geo_level: 'state_daily_cumulative', county_fips_2022: null, report_date: '2024-11-04', party_group: 'ALL', ballots_sent: null, ballots_returned: 1000, ballots_accepted: null },
        { State_Abbr: 'OR', Year: 2024, election_label: 'Nov 5 2024 General', geo_level: 'state_daily_cumulative', county_fips_2022: null, report_date: '2024-11-05', party_group: 'ALL', ballots_sent: null, ballots_returned: 1500, ballots_accepted: null },
        { State_Abbr: 'AZ', Year: 2026, election_label: '2026 Primary', geo_level: 'county', county_fips_2022: '04013', report_date: '2026-08-17', party_group: 'ALL', ballots_sent: 1000, ballots_returned: 420, ballots_accepted: null },
        { State_Abbr: 'AZ', Year: 2026, election_label: '2026 Primary', geo_level: 'precinct', county_fips_2022: '04013', report_date: '2026-08-17', party_group: 'ALL', ballots_sent: 1000, ballots_returned: 420, ballots_accepted: null },
      ];
    }
    return [];
  };
  const panels = await mailRejectionsDeepPanels(fakeStore(), loader);
  assert.equal(panels.length, 1);
  assert.ok(!requestedColumns['wa-signature-late-rejections']!.includes('name_race_category'));
  assert.ok(!requestedColumns['wi-md-or-az-mail-returns-2024-2026']!.includes('source_feed'));
  assert.equal(panels[0]!.eyebrow, 'State records, 2024–2026');
  assert.match(panels[0]!.text, /ran about 6 times as high as late arrivals/);
  assert.match(panels[0]!.text, /pattern flipped: late arrivals/);
  assert.match(panels[0]!.note!, /2026 general: 891 of 900 returned ballots accepted, 99\.0%/);
  assert.match(panels[0]!.note!, /450 of 500 sent returned/);
  assert.match(panels[0]!.note!, /Election Day snapshot Nov\. 5, 2024 before postmark-grace arrivals: 1,500 returned/);
  assert.match(panels[0]!.note!, /Maricopa County, Arizona.*420 of 1,000/);
  assert.doesNotMatch(panels[0]!.note!, /\(\(\d/);
  assertCleanSerialization(panels);
});

test('precinct spread enforces Rule-3 exclusions (0-1 scale mismatch and zero-heavy filing) and reports full blank count', async () => {
  const requestedColumns: Record<string, string[]> = {};
  const ucsRows: Row[] = [
    // Valid 0–100 county-year (Philadelphia 2024, 11 valid precincts + 1 null + 1 out-of-range)
    ...Array.from({ length: 11 }, (_, i) => ({ Year: 2024, State_Abbr: 'PA', county_fips_2022: '42101', county_name: 'Philadelphia', rej_pct: i * 2, pv_rej_count: 5 })),
    { Year: 2024, State_Abbr: 'PA', county_fips_2022: '42101', county_name: 'Philadelphia', rej_pct: null, pv_rej_count: null },
    { Year: 2024, State_Abbr: 'PA', county_fips_2022: '42101', county_name: 'Philadelphia', rej_pct: 120, pv_rej_count: 1 },
    // Maricopa-like 0–1 scale mismatch (integer pv/rej_pct, max <= 1) -> must be excluded under Rule 3
    ...Array.from({ length: 12 }, (_, i) => { const pv = i + 5; const d = pv + 10; return { Year: 2020, State_Abbr: 'AZ', county_fips_2022: '04013', county_name: 'Maricopa', rej_pct: pv / d, pv_rej_count: pv }; }),
    // Fulton-like incomplete zero-heavy filing (55 precincts, sum pv_rej_count === 1) -> must be excluded under Rule 3
    ...Array.from({ length: 55 }, (_, i) => ({ Year: 2016, State_Abbr: 'GA', county_fips_2022: '13121', county_name: 'Fulton', rej_pct: i === 0 ? 5.56 : 0, pv_rej_count: i === 0 ? 1 : 0 })),
    // Blank-only county (contributes to full-file blank count)
    { Year: 2024, State_Abbr: 'AZ', county_fips_2022: '04013', county_name: 'Maricopa', rej_pct: null, pv_rej_count: null },
    // Border sliver (< 10 precincts)
    { Year: 2016, State_Abbr: 'AZ', county_fips_2022: '04015', county_name: 'Maricopa, AZ', rej_pct: 1.5, pv_rej_count: 3 },
  ];
  const loader: OptionalPanelLoader = async (name, cols) => {
    requestedColumns[name] = cols ?? [];
    return name === 'ucs-7county-precinct-rejections' ? ucsRows : [];
  };
  const panels = await mailRejectionsDeepPanels(fakeStore(), loader);
  assert.equal(panels.length, 1);
  assert.ok(!requestedColumns['ucs-7county-precinct-rejections']!.includes('white_pct'));
  assert.deepEqual(panels[0]!.table!.columns, ['County', 'Year', 'Precincts', 'Median', '90th percentile']);
  assert.equal(panels[0]!.table!.rows.length, 1);
  assert.equal(panels[0]!.table!.rows[0]![0]!.text, 'Philadelphia County, Pennsylvania');
  assert.equal(panels[0]!.table!.rows[0]![0]!.to, '/places/pa/42101');
  assert.match(panels[0]!.note!, /3 of 82 rows have blank or out-of-range rates/);
  assert.match(panels[0]!.note!, /2 blank rows inside displayed county-years/);
  assert.match(panels[0]!.note!, /0–1 vs\. 0–100 scale mismatch.*Maricopa County, Arizona \(2020\)/);
  assert.match(panels[0]!.note!, /incomplete zero-heavy rejection counts.*Fulton County, Georgia \(2016\)/);
  assert.match(panels[0]!.note!, /mixes provisional-ballot and mail-ballot/);
  assertCleanSerialization(panels);
});

test('USPS tail variance excludes legacy fy2021-q1, expands agency name, derives district counts and years, drops unused cols', async () => {
  const requestedColumns: Record<string, string[]> = {};
  const makeDistricts = (qc: string, start: string, end: string, count: number, lo: number, hi: number, nat: number): Row[] => [
    { quarter_code: qc, delivery_window_start: start, delivery_window_end: end, geo_level: 'national', three_to_five_day_beyond_3d_tail_pct: nat, oig_unbarcoded_excl_pct: 40.1, oig_caveat_report_id: '24-143-R25' },
    { quarter_code: qc, delivery_window_start: start, delivery_window_end: end, geo_level: 'area', three_to_five_day_beyond_3d_tail_pct: 99, oig_unbarcoded_excl_pct: 40.1, oig_caveat_report_id: '24-143-R25' },
    ...Array.from({ length: count }, (_, i) => ({
      quarter_code: qc, delivery_window_start: start, delivery_window_end: end, geo_level: 'district',
      three_to_five_day_beyond_3d_tail_pct: i === 0 ? lo : i === count - 1 ? hi : (lo + hi) / 2,
      oig_unbarcoded_excl_pct: 40.1, oig_caveat_report_id: '24-143-R25',
    })),
  ];
  const loader: OptionalPanelLoader = async (name, cols) => {
    requestedColumns[name] = cols ?? [];
    if (name !== 'usps-district-tail-variance-fy21-fy26') return [];
    return [
      ...makeDistricts('fy2021-q1', '2020-10-01', '2020-12-31', 12, 5.1, 15.7, 8.7),
      ...makeDistricts('fy2025-q1', '2024-10-01', '2024-12-31', 48, 2.6, 8.6, 4.9),
      ...makeDistricts('fy2026-q4', '2026-07-01', '2026-09-30', 50, 0.6, 3.6, 1.7),
    ];
  };
  const panels = await mailRejectionsDeepPanels(fakeStore(), loader);
  assert.equal(panels.length, 1);
  assert.ok(!requestedColumns['usps-district-tail-variance-fy21-fy26']!.includes('district_name'));
  assert.equal(panels[0]!.eyebrow, 'Postal districts (2024–2026)');
  assert.match(panels[0]!.text, /48–50 postal districts/);
  assert.match(panels[0]!.bars![1]!.formatted, /4\.90% \(districts 2\.60%–8\.60%\)/);
  assert.match(panels[0]!.note!, /U\.S\. Postal Service districts are large multi-county/);
  assert.doesNotMatch(panels[0]!.note!, /\bUSPS\b/);
  assert.match(panels[0]!.note!, /1 earlier quarter using legacy districts is excluded/);
  assert.match(panels[0]!.note!, /24-143-R25.*40\.1%/);
  assertCleanSerialization(panels);
});
