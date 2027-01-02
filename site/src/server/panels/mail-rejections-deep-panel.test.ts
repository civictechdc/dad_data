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
    ['MD', { abbr: 'MD', name: 'Maryland', isTerritory: false }],
    ['WI', { abbr: 'WI', name: 'Wisconsin', isTerritory: false }],
    ['OR', { abbr: 'OR', name: 'Oregon', isTerritory: false }],
  ]);
  const tableMap = new Map(tableAliases.map((a) => [a, {}]));
  return { statesByAbbr, catalog: { tableMap } } as unknown as CoreStore;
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
  assert.match(panels[0]!.text, /2 states and D\.C\. with a count for every election/);
  assert.match(panels[0]!.text, /More than half of that change comes from Nevada alone/);
  assert.match(panels[0]!.trend![0]!.ranked!.heading, /The highest shares in 2022, of 2 states and D\.C\. with a count/);
  assert.match(panels[0]!.note!, /3 states and D\.C\. in all\. California has no count for 2022\./);
  assertCleanSerialization(panels);
});

test('WA general vs primary comparison contrasts signature mismatches with late arrivals, and the newest counts take one snapshot per place', async () => {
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
        { State_Abbr: 'WI', Year: 2026, election_label: '2026 General', geo_level: 'county', county_fips_2022: '55001', report_date: '2026-11-04', party_group: 'ALL', ballots_sent: 700, ballots_returned: 650, ballots_accepted: null, in_person_absentee: 200 },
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
  assert.deepEqual(panels.map((p) => p.id), ['mail-signature-history-vs-late', 'mail-returns-newest']);
  assert.ok(!requestedColumns['wa-signature-late-rejections']!.includes('name_race_category'));
  assert.ok(!requestedColumns['wi-md-or-az-mail-returns-2024-2026']!.includes('source_feed'));
  const [wa, newest] = panels;
  assert.equal(wa!.eyebrow, 'State records, 2024');
  assert.match(wa!.text, /more ballots failed over the signature in the 2024 general, and more came too late in the 2024 primary\./);
  const cells = new Map(newest!.table!.rows.map((r) => [r[0]!.text, r.slice(1).map((c) => c.text)]));
  assert.deepEqual(cells.get('Maryland'), ['2026 general', 'November 22, 2026', '1,000', '900 (90.0% of those sent)', '891 (99.0% of those returned)']);
  // 200 of the 700 sent and 650 returned were cast in person, so they never were in the mail.
  assert.deepEqual(cells.get('Wisconsin'), ['2026 general', 'November 4, 2026', '500', '450 (90.0% of those sent)', 'Not in the file']);
  assert.match(newest!.note!, /Wisconsin’s file also has 200 absentee ballots that voters cast in person/);
  assert.deepEqual(cells.get('Oregon'), ['2024 general', 'November 5, 2024', 'Not in the file', '1,500', 'Not in the file']);
  assert.deepEqual(cells.get('Maricopa County, Arizona'), ['2026 primary', 'August 17, 2026', '1,000', '420 (42.0% of those sent)', 'Not in the file']);
  assertCleanSerialization(panels);
});

test('the precinct file, which counts provisional ballots, is never read for the mail topic', async () => {
  const asked: string[] = [];
  const loader: OptionalPanelLoader = async (name) => { asked.push(name); return []; };
  assert.deepEqual(await mailRejectionsDeepPanels(fakeStore(), loader), []);
  assert.ok(!asked.includes('ucs-7county-precinct-rejections'));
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
  assert.equal(panels[0]!.eyebrow, 'U.S. Postal Service, 2024–2026');
  assert.match(panels[0]!.text, /highest in October to December 2024: 4\.90% in the whole country, and from 2\.60% to 8\.60% by postal district/);
  assert.match(panels[0]!.bars![1]!.formatted, /4\.90% \(from 2\.60% to 8\.60% by district\)/);
  assert.match(panels[0]!.note!, /A postal district covers many counties/);
  assert.doesNotMatch(panels[0]!.note!, /\bUSPS\b/);
  assert.match(panels[0]!.note!, /1 older quarter isn’t here, because the districts were different then/);
  assert.match(panels[0]!.note!, /inspector general found that these scores leave out 40\.1% of the mail/);
  assertCleanSerialization(panels);
});

test('negative sentinel in_person_absentee never adds to sent/returned, dropped places omit in-person notes, and multi-state notes join cleanly (#350)', async () => {
  const sentinelPanels = await mailRejectionsDeepPanels(
    fakeStore(),
    loaderOf({
      'wi-md-or-az-mail-returns-2024-2026': [
        { State_Abbr: 'WI', Year: 2026, election_label: '2026 General', geo_level: 'county', county_fips_2022: '55001', report_date: '2026-11-04', party_group: 'ALL', ballots_sent: 700, ballots_returned: 650, ballots_accepted: null, in_person_absentee: -99 },
        { State_Abbr: 'MD', Year: 2026, election_label: '2026 General', geo_level: 'county', county_fips_2022: '24001', report_date: '2026-11-22', party_group: 'ALL', ballots_sent: 200, ballots_returned: 200, ballots_accepted: null, in_person_absentee: 200 },
      ],
    }),
  );
  assert.equal(sentinelPanels.length, 1);
  const wiCells = sentinelPanels[0]!.table!.rows[0]!.map((c) => c.text);
  // -99 sentinel must NOT inflate 700/650 to 799/749; MD (returned=0 after subtracting 200) must be dropped with no orphaned note.
  assert.deepEqual(wiCells, ['Wisconsin', '2026 general', 'November 4, 2026', '700', '650 (92.9% of those sent)', 'Not in the file']);
  assert.doesNotMatch(sentinelPanels[0]!.note!, /cast in person/);
  assertCleanSerialization(sentinelPanels);

  const multiPanels = await mailRejectionsDeepPanels(
    fakeStore(),
    loaderOf({
      'wi-md-or-az-mail-returns-2024-2026': [
        { State_Abbr: 'MD', Year: 2026, election_label: '2026 General', geo_level: 'county', county_fips_2022: '24001', report_date: '2026-11-22', party_group: 'ALL', ballots_sent: 1000, ballots_returned: 900, ballots_accepted: null, in_person_absentee: 100 },
        { State_Abbr: 'WI', Year: 2026, election_label: '2026 General', geo_level: 'county', county_fips_2022: '55001', report_date: '2026-11-04', party_group: 'ALL', ballots_sent: 700, ballots_returned: 650, ballots_accepted: null, in_person_absentee: 200 },
      ],
    }),
  );
  assert.match(multiPanels[0]!.note!, /Maryland’s file also has 100 absentee ballots.*Wisconsin’s file also has 200 absentee ballots/);
  assertCleanSerialization(multiPanels);
});
