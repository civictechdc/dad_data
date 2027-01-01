// Why ballots were rejected comes from the survey table, which still has the numbers that the list of corrections leaves out.

import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';
import { buildCoreStoreFromTables } from './data-service.js';
import { mailReasonsByCounty, withUnusual } from './mail-reasons.js';
import { mailReasonShares } from './topic-pages.js';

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

test('each module that goes by the list of corrections can be the first to load', async () => {
  // The tests load the data service first. That hid that `blanked-numbers.ts` and `held-back.ts` each waited for the other.
  const load = (module: string) =>
    promisify(execFile)(process.execPath, ['--import', 'tsx', fileURLToPath(new URL(module, import.meta.url))], { cwd: new URL('../..', import.meta.url) });
  await Promise.all(['./blanked-numbers.ts', './held-back.ts', './mail-reasons.ts', './topic-essays.ts'].map(load));
});
