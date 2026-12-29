// One lawsuit reported by several trackers has to reach a page once.

import test from 'node:test';
import assert from 'node:assert/strict';
import { formatCourtDetail } from './analytics.js';
import { getCoreStore, getStateDetail } from './data-service.js';
import { oncePerLawsuit, shownName } from './lawsuits.js';

const row = (case_uid: string, source_feed: string, case_parties: string, more = {}) => ({
  case_uid, source_feed, case_parties, case_name: case_parties, State_Abbr: 'AZ', court_name: null, date_filed: '2020-08-26', Year: 2020, status: 'Decided', ...more,
});

test('three reports of one lawsuit become one, with the name for readers and the court', () => {
  const [only, ...rest] = oncePerLawsuit([
    row('fjc_idb_441:70:3:2008222:2020-08-26:1', 'fjc_idb_nos_441', 'YAZZIE, ET AL v. HOBBS', { court_name: 'D. Ariz.', status: 'terminated' }),
    row('healthy_elections_2020:1:2', 'healthy_elections_2020', 'Yazzie et al v. Hobbs, 3:20-cv-08222-GMS (D. Ariz.)', { status: 'Open when last checked, in 2020 or 2021' }),
    row('democracy_docket:2309', 'democracy_docket', 'Yazzie v. Hobbs', { case_name: 'Navajo Nation Mail-in Ballot Challenge' }),
  ]);
  assert.equal(rest.length, 0);
  assert.equal(only!.case_name, 'Navajo Nation Mail-in Ballot Challenge');
  assert.equal(only!.court_name, 'D. Ariz.');
  assert.equal(only!.status, 'Decided');
});

test('a case checked last in 2020 takes the newer status from the courts', () => {
  const [only] = oncePerLawsuit([
    row('healthy_elections_2020:1:2', 'healthy_elections_2020', 'Yazzie et al v. Hobbs, 3:20-cv-08222-GMS (D. Ariz.)', { status: 'Open when last checked, in 2020 or 2021' }),
    row('fjc_idb_441:70:3:2008222:2020-08-26:1', 'fjc_idb_nos_441', 'YAZZIE, ET AL v. HOBBS', { status: 'terminated' }),
  ]);
  assert.equal(only!.status, 'terminated');
});

test('a reopened case keeps its first day and has its newest status', () => {
  const [only, ...rest] = oncePerLawsuit([
    row('fjc_idb_441:13:2:2500137:2025-11-21:2', 'fjc_idb_nos_441', 'PRINCE v. X', { date_filed: '2025-11-21', status: 'pending_or_open' }),
    row('fjc_idb_441:13:2:2500137:2025-01-08:1', 'fjc_idb_nos_441', 'PRINCE v. X', { date_filed: '2025-01-08', status: 'terminated' }),
  ]);
  assert.equal(rest.length, 0);
  assert.deepEqual([only!.date_filed, only!.status], ['2025-01-08', 'pending_or_open']);
});

test('different lawsuits filed on one day stay apart', () => {
  const cases = [
    row('fjc_idb_441:29:4:1900300:2019-06-28:1', 'fjc_idb_nos_441', 'JONES, ET AL v. DESANTIS, ET AL'),
    row('fjc_idb_441:29:4:1900301:2019-06-28:2', 'fjc_idb_nos_441', 'RAYSOR, ET AL v. LEE, ET AL'),
    row('democracy_docket:6509', 'democracy_docket', 'Jones v. DeSantis'),
  ];
  assert.equal(oncePerLawsuit(cases).length, 2);
});

test('one lawsuit is found when the office changed hands, or when an appeal turned the names around', () => {
  const pair = (court: string, tracker: string) =>
    oncePerLawsuit([row('fjc_idb_441:1:1:2000001:2020-08-26:1', 'fjc_idb_nos_441', court), row('democracy_docket:1', 'democracy_docket', tracker)]).length;
  assert.equal(pair('GOLDMAN v. NORTHAM, ET AL', 'Goldman v. Brink'), 1);
  assert.equal(pair('ROBINSON, ET AL v. ARDOIN, ET AL', 'Ardoin v. Robinson'), 1);
  assert.equal(pair('THE CONCERNED BLACK CLE, ET AL v. RAFFENSPERGER, ET AL', 'Concerned Black Clergy v. Raffensperger'), 1);
  assert.equal(pair('USA v. PAWTUCKET, ET AL', 'United States v. City of Pawtucket'), 1);
  assert.equal(pair('KENNEDY v. BENSON', 'Republican National Committee v. Benson'), 2);
  assert.equal(pair('UNITED STATES OF AMERICA v. STATE OF OREGON, ET AL', 'United States of America v. Weber'), 2);
});

test('the same court and docket number is one lawsuit, filed on the day the court has', () => {
  const [only, ...rest] = oncePerLawsuit([
    row('fjc_idb_441:42:5:2001006:2020-10-01:1', 'fjc_idb_nos_441', 'TEXAS NAACP v. ABBOTT, ET AL', { docket_number: '2001006', court_name: 'W.D. Tex.', date_filed: '2020-10-01' }),
    row('healthy_elections_2020:3:4', 'healthy_elections_2020', 'LULAC v. Abbott, No. 5:20-cv-01006 (W.D. Tex.)', { docket_number: '5:20-cv-01006', date_filed: '2020-10-05' }),
    row('healthy_elections_2020:3:5', 'healthy_elections_2020', 'Other v. Case, No. 5:20-cv-01006 (S.D. Tex.)', { docket_number: '5:20-cv-01006', date_filed: '2020-10-05' }),
  ]);
  assert.equal(rest.length, 1);
  const joined = [only!, ...rest].find((c) => c.court_name === 'W.D. Tex.')!;
  assert.match(joined.case_name, /^LULAC/);
  assert.equal(joined.date_filed, '2020-10-01');
});

test('a job discrimination suit filed under the code for voting is left out', async () => {
  assert.equal(oncePerLawsuit([row('a', 'fjc_idb_nos_441', 'X v. Y', { is_voting_rights_case: false })]).length, 0);
  assert.ok(!(await getCoreStore()).purcellCases.some((c) => /FEDERAL EXPRESS/i.test(c.case_name)));
});

test('one person suing two counties on one day has two lawsuits', () => {
  const cases = [
    row('democracy_docket:1', 'democracy_docket', 'Ziccarelli v. Allegheny County Board of Elections'),
    row('healthy_elections_2020:1:1', 'healthy_elections_2020', 'Ziccarelli v. Westmoreland County Board of Elections, No. 4152 (Penn. Ct. Common Pleas)'),
  ];
  assert.equal(oncePerLawsuit(cases).length, 2);
});

test("the Justice Department's suit against Delaware is listed once", async () => {
  const suits = (await getCoreStore()).purcellCases.filter((c) => c.State_Abbr === 'DE' && String(c.date_filed).startsWith('2025-12-02'));
  assert.equal(suits.length, 1);
  assert.equal(suits[0]!.court_name, 'D. Del.');
});

test('a status with two parts that read the same is shown once', () => {
  assert.equal(formatCourtDetail(null, 'Decided; Victory'), 'Decided');
});

test('the date a state joined ERIC is no more exact than the record', async () => {
  const joined = async (abbr: string) => (await getStateDetail(abbr, 2024))!.changeLog.find((c) => c.title.endsWith('joined ERIC'))?.date;
  assert.equal(await joined('CO'), '2012');
  assert.equal(await joined('MN'), '2014-09');
});

test('a name that the courts cut after 30 characters stands as filed, with a note', () => {
  const filed = 'KANSAS APPLESEED CENTER, ET AL v. KANSAS SECRETARY OF STA, ET AL';
  const { name, note } = shownName(row('fjc_idb_441:83:5:2104087:2021-08-17:1', 'fjc_idb_nos_441', filed));
  assert.equal(name, filed);
  assert.equal(note, "The courts' list cuts names after 30 characters");
  assert.equal(shownName(row('fjc_idb_441:69:3:2201234:2022-06-28:1', 'fjc_idb_nos_441', 'LEAGUE OF WOMEN VOTERS , ET AL v. NOEM, ET AL')).name, 'LEAGUE OF WOMEN VOTERS, ET AL v. NOEM, ET AL');
  assert.equal(shownName(row('fjc_idb_441:70:3:2008222:2020-08-26:1', 'fjc_idb_nos_441', 'YAZZIE, ET AL v. HOBBS')).note, '');
  assert.equal(shownName(row('fjc_idb_441:70:3:2008222:2020-08-26:2', 'fjc_idb_nos_441', 'SHORT NAME V. OTHER SHORT NAME')).note, '');
  assert.equal(shownName(row('fjc_idb_441:70:3:2008222:2020-08-26:3', 'fjc_idb_nos_441', 'SHORT NAME VS. OTHER SHORT NAME')).note, '');
  assert.equal(shownName(row('democracy_docket:1', 'democracy_docket', 'Ziccarelli v. Allegheny County Board of Elections')).note, '');
});

test("no name in the courts' list is longer than the space it has", async () => {
  const sides = (await getCoreStore()).purcellCases.filter((c) => String(c.case_uid).startsWith('fjc_idb_441:')).flatMap((c) => String(c.case_name).split(' v. '));
  assert.ok(sides.length > 5_000);
  assert.equal(Math.max(...sides.map((side) => side.length)), 30);
});
