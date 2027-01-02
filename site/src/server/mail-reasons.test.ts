// Why ballots were rejected comes from the survey table, which still has the numbers that the list of corrections leaves out.

import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';
import { buildCoreStoreFromTables } from './data-service.js';
import { mailReasonsByCounty, withUnusual } from './mail-reasons.js';
import { provisionalReasons, provisionalReasonsByPlace, rejectedForReasons } from './provisional-reasons.js';
import { mailReasonShares, provisionalReasonsPanel } from './topic-pages.js';

const office = <Counts extends Record<string, number>>(FIPSCode: string, Jurisdiction_Name: string, counts: Counts) =>
  ({ Year: 2024, State_Abbr: 'IL', FIPSCode, Jurisdiction_Name, county_fips: FIPSCode.slice(0, 5), ...counts });

test('reasons that the list of corrections leaves out stay out of the county and of the national breakdown', () => {
  // What Madison County, Illinois filed for 2024: 513 rejected ballots, and reasons for 604. The list leaves the reasons out.
  const madison = office('1711900000', 'MADISON COUNTY', {
    mail_rej_tot: 513, mail_rej_late: 59, mail_rej_novotersign: 325, mail_rej_nomatchsign: 146, mail_rej_missballot: 1, mail_rej_death: 25, mail_rej_othcounted: 48,
  });
  const sound = office('1799900000', 'SOUND COUNTY', { mail_rej_tot: 100, mail_rej_late: 40, mail_rej_death: 60 });
  const rows = [madison, sound];
  const counties = rows.map((r) => ({ State_Abbr: 'IL', county_fips_2022: r.county_fips }));
  const store = buildCoreStoreFromTables({
    dimStates: [{ State_Abbr: 'IL', state_fips: '17', state_full: 'Illinois', is_territory: false }],
    dimCounties: counties.map((c, i) => ({ ...c, county_name: rows[i]!.Jurisdiction_Name })),
    timeseries: rows.map((r) => ({ ...r, eavs_row_id: `2024|IL|${r.FIPSCode}|${r.Jurisdiction_Name}|1`, regist_tot: 180_000, turnout_tot: 130_000, mail_trans_tot: 20_000, mail_ret: 17_728 })),
    mart2: counties.map((c, i) => ({ Year: 2024, ...c, eavs_mail_ret: 17_728, eavs_mail_rej_tot: rows[i]!.mail_rej_tot, eavs_mail_rejection_rate: rows[i]!.mail_rej_tot / 17_728 })),
    mailReasonRows: rows,
    errataRows: [],
    ericTimeline: [],
  });
  const [own, other] = ['17119', '17999'].map((fips) => store.countyYearMap.get(`2024:${fips}`)!);
  assert.deepEqual([own!.mailRej, own!.rates.mail_rejection_rate!.value, own!.mailRejReasons], [513, 513 / 17_728, null], 'the total is right, so it stays');
  assert.deepEqual(other!.mailRejReasons!.map((r) => [r.key, r.count]), [['died', 60], ['late', 40]]);
  assert.deepEqual(mailReasonShares([own!, other!]).map((r) => [r.label, r.formatted]), [['Voter had died', '60%'], ['Arrived too late', '40%']]);
});

test('a county has reasons only if none of its numbers behind them is on the list of corrections', () => {
  const offices = [office('5500100001', 'TOWN OF A', { mail_rej_tot: 6, mail_rej_late: 6 }), office('5500100002', 'TOWN OF B', { mail_rej_tot: 4, mail_rej_late: 1, mail_rej_oth1: 3 })];
  const reasons = (line: Record<string, string>) => {
    const { State_Abbr, FIPSCode, Jurisdiction_Name } = offices[1]!;
    const own = { Year: '2024', State_Abbr, FIPSCode, Jurisdiction_Name, canonical_geo_id: '5500100002', level: 'row', action: 'blank', columns: 'mail_rej_late' };
    return mailReasonsByCounty(offices, [{ ...own, ...line }]).get('55001')?.reasons.map((r) => r.count) ?? null;
  };
  // One town's reason, all its reasons, its own words or its total. Next to that, the county's total.
  for (const columns of ['mail_rej_late', 'regist_tot;mail_rej_*', 'mail_rej_oth1', 'mail_rej_tot']) assert.equal(reasons({ columns }), null, columns);
  assert.equal(reasons({ level: 'county_total', FIPSCode: '', Jurisdiction_Name: '', canonical_geo_id: '55001' }), null);
  // Another number, another office of that code or year, and a number that the state's own count replaced say nothing about them.
  const elsewhere: Array<Record<string, string>> = [{ columns: 'mail_ret;mail_cure_*' }, { Jurisdiction_Name: 'TOWN OF C' }, { FIPSCode: '5500100003' }, { Year: '2022' }, { action: 'set' }];
  for (const line of elsewhere) assert.deepEqual(reasons(line), [7, 3], JSON.stringify(line));
});

test('an unusual reason keeps its count and its mark, without a range once offices are added up', () => {
  const offices = [office('5500100001', 'TOWN OF A', { mail_rej_tot: 300, mail_rej_late: 300 }), office('5500100002', 'TOWN OF B', { mail_rej_tot: 5, mail_rej_late: 1, mail_rej_death: 4 })]
    .map((o, i) => ({ ...o, eavs_row_id: `row ${i}` }));
  const own = { level: 'office', eavs_row_id: 'row 0', question: 'mail_rej_late', number: 300, lowest_other: 3, highest_other: 3, other_surveys: 1 };
  const reasons = (rows: typeof offices, line: Record<string, unknown>) =>
    mailReasonsByCounty(withUnusual(rows, [{ ...own, ...line }]), []).get('55001')!.reasons.map((r) => [r.key, r.count, r.unusual]);
  assert.deepEqual(reasons([offices[0]!], {}), [['late', 300, '3 in 1 other survey with a number']]);
  assert.deepEqual(reasons([offices[0]!], { lowest_other: null }), [['late', 300, '']], 'contradicted by its own answers, so without a range');
  assert.deepEqual(reasons([offices[0]!], { lowest_other: 10, highest_other: 2 }), [['late', 300, '']], 'inverted range is rejected');
  assert.deepEqual(reasons(offices, {}), [['late', 301, ''], ['died', 4, undefined]]);
  for (const line of [{ level: 'state' }, { eavs_row_id: 'row 9' }, { question: 'mail_ret' }, { number: 299 }]) {
    assert.deepEqual(reasons([offices[0]!], line), [['late', 300, undefined]], JSON.stringify(line));
  }
});

test('a place has reasons for its rejected provisional ballots only if they add up and none is on the list of corrections', () => {
  const towns = [
    office('5500100001', 'TOWN OF A', { prov_rej: 6, prov_rej_notreginstate: 6 }),
    { ...office('5500100002', 'TOWN OF B', { prov_rej: 4, prov_rej_wrongprecinct: 1, prov_rej_oth1: 2, prov_rej_oth2: 1 }), prov_rej_oth1_str: 'REGISTERED LATE', prov_rej_oth2_str: '0' },
  ];
  const reasons = (rows: Array<Record<string, unknown>>, corrections: Array<Record<string, string>> = [], place = '55001') =>
    provisionalReasonsByPlace(rows, corrections).get(place)?.reasons.map((r) => [r.key, r.count]) ?? null;
  assert.deepEqual(reasons(towns), [['not-registered', 6], ['own:registered late', 2], ['wrong-precinct', 1], ['other', 1]], 'a 0 as the reason says nothing');
  for (const wrong of [{ prov_rej: 5 }, { prov_rej_id: 1 }, { prov_rej_oth1: null }]) assert.equal(reasons([towns[0]!, { ...towns[1]!, ...wrong }]), null, JSON.stringify(wrong));
  assert.equal(reasons([office('5500100001', 'TOWN OF A', { prov_rej: 0, prov_rej_notreginstate: 0 })]), null, 'nothing was rejected');
  const line = { Year: '2024', State_Abbr: 'IL', FIPSCode: '5500100002', Jurisdiction_Name: 'TOWN OF B', canonical_geo_id: '5500100002', level: 'row', action: 'blank' };
  assert.equal(reasons(towns, [{ ...line, columns: 'prov_rej_wrongprecinct' }]), null);
  assert.equal(reasons(towns, [{ ...line, columns: 'mail_rej_late' }])!.length, 4);
  // Alaska reports as one office, without a county.
  const alaska = { ...office('0200000000', 'STATE OF ALASKA', { prov_rej: 3, prov_rej_id: 3 }), State_Abbr: 'AK', county_fips: null };
  assert.deepEqual(reasons([alaska], [], 'AK'), [['no-id', 3]]);
});

test('Wisconsin multi-county cities fold into their primary county without double-counting', () => {
  const milwaukeeCity = {
    Year: 2024, State_Abbr: 'WI', FIPSCode: '53000', Jurisdiction_Name: 'CITY OF MILWAUKEE - MULTIPLE COUNTIES',
    eavs_row_id: '2024|WI|53000|CITY OF MILWAUKEE - MULTIPLE COUNTIES|1', county_fips: null,
    regist_tot: 300_000, turnout_tot: 250_000, prov_tot: 150, prov_countfull: 26, prov_rej: 124, prov_rej_tot: 124, prov_rej_id: 124,
  };
  const brownDeer = {
    Year: 2024, State_Abbr: 'WI', FIPSCode: '10375', Jurisdiction_Name: 'VILLAGE OF BROWN DEER - MILWAUKEE COUNTY',
    eavs_row_id: '2024|WI|10375|VILLAGE OF BROWN DEER - MILWAUKEE COUNTY|1', county_fips: '55079',
    regist_tot: 10_000, turnout_tot: 8_000, prov_tot: 42, prov_countfull: 4, prov_rej: 38, prov_rej_tot: 38, prov_rej_id: 38,
  };
  const store = buildCoreStoreFromTables({
    dimStates: [{ State_Abbr: 'WI', state_fips: '55', state_full: 'Wisconsin', is_territory: false }],
    dimCounties: [{ State_Abbr: 'WI', county_fips_2022: '55079', county_name: 'Milwaukee County' }],
    dimVcu: [{ State_Abbr: 'WI', canonical_geo_id: 'WI_53000', Jurisdiction_Name: 'CITY OF MILWAUKEE - MULTIPLE COUNTIES', fips_10_digit: '53000', county_fips_2022: null, is_multi_county_vcu: true }],
    mart9: [{ Year: 2024, State_Abbr: 'WI', canonical_geo_id: 'WI_53000', Jurisdiction_Name: 'CITY OF MILWAUKEE - MULTIPLE COUNTIES', fips_10_digit: '53000', county_fips_2022: null, primary_county_fips: '55079', is_multi_county_vcu: true, eavs_regist_tot: 300_000, eavs_turnout_tot: 250_000, eavs_prov_rej: 124 }],
    timeseries: [milwaukeeCity, brownDeer],
    mart7: [{ Year: 2024, State_Abbr: 'WI', county_fips_2022: '55079', eavs_turnout_tot: 258_000, eavs_regist_tot: 310_000, eavs_prov_rej: 162 }],
    provisionalReasonRows: [milwaukeeCity, brownDeer],
    errataRows: [],
    ericTimeline: [],
  });
  assert.equal(store.provisionalReasons.get('WI'), undefined, 'multi-county WI city must never key under WI');
  const mke = store.countyYearMap.get('2024:55079')!;
  assert.deepEqual(provisionalReasons(store, mke).map((r) => [r.key, r.count]), [['no-id', 162]]);
  const refused = rejectedForReasons(store, 2024);
  assert.equal(refused.rejected, 162, 'no double-counting of 124 multi-county rejected ballots');
  assert.deepEqual(refused.places.map((p) => p.rejected), [162]);
  assert.deepEqual(refused.leftOut, []);
});

test('a statewide state whose provisional reasons do not add up still counts in rejected and leftOut', () => {
  const alaska = {
    Year: 2024, State_Abbr: 'AK', FIPSCode: '0200000000', Jurisdiction_Name: 'STATE OF ALASKA',
    eavs_row_id: '2024|AK|0200000000|STATE OF ALASKA|1', county_fips: null,
    regist_tot: 600_000, turnout_tot: 350_000, prov_tot: 1_000, prov_countfull: 648, prov_rej: 352, prov_rej_tot: 352, prov_rej_id: 100,
  };
  const store = buildCoreStoreFromTables({
    dimStates: [{ State_Abbr: 'AK', state_fips: '02', state_full: 'Alaska', is_territory: false }],
    dimCounties: [],
    timeseries: [alaska],
    provisionalReasonRows: [alaska],
    errataRows: [],
    ericTimeline: [],
  });
  assert.equal(store.provisionalReasons.get('AK'), undefined);
  const refused = rejectedForReasons(store, 2024);
  assert.equal(refused.rejected, 352);
  assert.deepEqual(refused.places, []);
  assert.deepEqual(refused.leftOut, ['Alaska']);
});

test('provisionalReasonsPanel returns null instead of Covers NaN% or empty bars when no reason rows exist', () => {
  const county = {
    Year: 2024, State_Abbr: 'IL', FIPSCode: '1799900000', Jurisdiction_Name: 'SOUND COUNTY',
    eavs_row_id: '2024|IL|1799900000|SOUND COUNTY|1', county_fips: '17999',
    regist_tot: 100_000, turnout_tot: 80_000, prov_tot: 200, prov_countfull: 100, prov_rej: 100,
  };
  const store = buildCoreStoreFromTables({
    dimStates: [{ State_Abbr: 'IL', state_fips: '17', state_full: 'Illinois', is_territory: false }],
    dimCounties: [{ State_Abbr: 'IL', county_fips_2022: '17999', county_name: 'Sound County' }],
    timeseries: [county],
    mart7: [{ Year: 2024, State_Abbr: 'IL', county_fips_2022: '17999', eavs_turnout_tot: 80_000, eavs_regist_tot: 100_000, eavs_prov_rej: 100 }],
    provisionalReasonRows: [],
    errataRows: [],
    ericTimeline: [],
  });
  const panel = provisionalReasonsPanel(store, 2024);
  assert.equal(panel, null);
  assert.doesNotMatch(JSON.stringify(panel), /NaN/);
});

test('provisional reasons cite E1d, exclude blanked/mismatched E3a (prov_rej_tot), and enforce Rule-3 outcome eligibility', () => {
  // Blanked prov_rej_tot (GA 13275 shape) or prov_rej_tot !== prov_rej (AR 05143 shape) must be excluded.
  const gaRow = { ...office('1327500000', 'THOMAS COUNTY', { prov_rej: 1, prov_rej_tot: 1, prov_rej_notreginstate: 1 }), State_Abbr: 'GA' };
  const gaBlank = { Year: '2024', State_Abbr: 'GA', FIPSCode: '1327500000', Jurisdiction_Name: 'THOMAS COUNTY', canonical_geo_id: '13275', level: 'row', action: 'blank', columns: 'prov_rej_tot' };
  assert.equal(provisionalReasonsByPlace([gaRow], [gaBlank]).get('13275'), undefined, 'blanked prov_rej_tot excludes place');
  const arRow = { ...office('0514300000', 'WASHINGTON COUNTY', { prov_rej: 579, prov_rej_tot: 578, prov_rej_notreginstate: 579 }), State_Abbr: 'AR' };
  assert.equal(provisionalReasonsByPlace([arRow], []).get('05143'), undefined, 'prov_rej_tot !== prov_rej excludes place');

  // Unusable provisional outcomes (TX 48449 shape: prov_rej reported without prov_countfull/prov_tot -> provisional_share_rejected is null)
  // and impossible prov_rej > ballots (mismatch) must be excluded under Rule 3, while valid counties stay eligible and findings cite E1d.
  const txBad = {
    Year: 2024, State_Abbr: 'TX', FIPSCode: '4844900000', Jurisdiction_Name: 'TITUS COUNTY',
    eavs_row_id: '2024|TX|4844900000|TITUS COUNTY|1', county_fips: '48449',
    regist_tot: 20_000, turnout_tot: 10_249, prov_tot: null, prov_countfull: null, prov_rej: 4, prov_rej_tot: 4, prov_rej_oth1: 4, prov_rej_oth1_str: 'NOT REGISTERED',
  };
  const txMismatch = {
    Year: 2024, State_Abbr: 'TX', FIPSCode: '4899900000', Jurisdiction_Name: 'MISMATCH COUNTY',
    eavs_row_id: '2024|TX|4899900000|MISMATCH COUNTY|1', county_fips: '48999',
    regist_tot: 1_000, turnout_tot: 50, prov_tot: 100, prov_countfull: 40, prov_rej: 60, prov_rej_tot: 60, prov_rej_id: 60,
  };
  const peersForYear = (Year: number) => Array.from({ length: 12 }, (_, i) => {
    const fips = `48${String(101 + i * 2).padStart(3, '0')}`;
    const rej = i === 0 ? 500 : 10 + (i % 3) * 5;
    return {
      Year, State_Abbr: 'TX', FIPSCode: `${fips}00000`, Jurisdiction_Name: `PEER ${i} COUNTY`,
      eavs_row_id: `${Year}|TX|${fips}00000|PEER ${i} COUNTY|1`, county_fips: fips,
      regist_tot: 40_000, turnout_tot: 30_000, prov_tot: 1_000, prov_countfull: 1_000 - rej, prov_rej: rej, prov_rej_tot: rej, prov_rej_wrongprecinct: rej,
    };
  });
  const peers = peersForYear(2024);
  const priorPeers = peersForYear(2022);
  // Clayton County IA (19043) shape: prov_tot (8) < prov_rej (10) is blanked in corrections.csv, so provisional_share_rejected (10/13) stays valid under Rule 3.
  const claytonShape = {
    Year: 2024, State_Abbr: 'IA', FIPSCode: '1904300000', Jurisdiction_Name: 'CLAYTON COUNTY',
    eavs_row_id: '2024|IA|1904300000|CLAYTON COUNTY|1', county_fips: '19043',
    regist_tot: 12_000, turnout_tot: 9_461, prov_tot: 8, prov_countfull: 3, prov_rej: 10, prov_rej_tot: 10, prov_rej_wrongprecinct: 8, prov_rej_id: 2,
  };
  const rows2024 = [txBad, txMismatch, claytonShape, ...peers];
  const allRows = [...rows2024, ...priorPeers];
  const store = buildCoreStoreFromTables({
    dimStates: [
      { State_Abbr: 'TX', state_fips: '48', state_full: 'Texas', is_territory: false },
      { State_Abbr: 'IA', state_fips: '19', state_full: 'Iowa', is_territory: false },
    ],
    dimCounties: rows2024.map((r) => ({ State_Abbr: r.State_Abbr, county_fips_2022: r.county_fips, county_name: r.Jurisdiction_Name })),
    scoreJuris: allRows.map((r) => ({ Year: r.Year, State_Abbr: r.State_Abbr, FIPSCode: r.FIPSCode, Jurisdiction_Name: r.Jurisdiction_Name, county_fips: r.county_fips, reported_of_applicable_share: 1 })),
    timeseries: allRows,
    mart7: allRows.map((r) => ({ Year: r.Year, State_Abbr: r.State_Abbr, county_fips_2022: r.county_fips, eavs_turnout_tot: r.turnout_tot, eavs_regist_tot: r.regist_tot, eavs_prov_rej: r.prov_rej, pdb_pct_rural_pop_cen_2020: 50 })),
    provisionalReasonRows: rows2024,
    errataRows: [],
    ericTimeline: [],
  });
  assert.deepEqual(provisionalReasons(store, store.countyYearMap.get('2024:48449')!), [], 'unusable provisional outcomes excluded');
  assert.deepEqual(provisionalReasons(store, store.countyYearMap.get('2024:48999')!), [], 'prov_rej > ballots mismatch excluded');
  assert.deepEqual(provisionalReasons(store, store.countyYearMap.get('2024:19043')!).map((r) => [r.key, r.count]), [['wrong-precinct', 8], ['no-id', 2]], 'blanked prov_tot county with valid outcomes stays eligible');
  const refused = rejectedForReasons(store, 2024);
  const expectedPeerRej = peers.reduce((s, r) => s + r.prov_rej, 0);
  assert.equal(refused.rejected, expectedPeerRej + 10, 'only Rule-3-eligible counties count in rejectedForReasons');
  const finding = store.findingsById.get('provisional-48101-2024')!;
  assert.ok(finding, 'high-provisional peer county generates a provisional finding');
  assert.match(finding.context.find((n) => n.id === 'reasons')!.technicalDetail!, /of 500 rejected \(E1d\)/);
});

test('each module that goes by the list of corrections can be the first to load', async () => {
  // The tests load the data service first. That hid that `blanked-numbers.ts` and `held-back.ts` each waited for the other.
  const load = (module: string) =>
    promisify(execFile)(process.execPath, ['--import', 'tsx', fileURLToPath(new URL(module, import.meta.url))], { cwd: new URL('../..', import.meta.url) });
  await Promise.all(['./blanked-numbers.ts', './held-back.ts', './mail-reasons.ts', './provisional-reasons.ts', './topic-essays.ts'].map(load));
});
