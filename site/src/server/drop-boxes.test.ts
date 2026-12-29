import assert from 'node:assert/strict';
import test from 'node:test';
import { buildCoreStoreFromTables } from './data-service.js';
import { dropBoxNote } from './drop-boxes.js';
import { addUp, type Office } from './offices.js';

/** A county's row of the survey: its boxes on any day, before Election Day and at how many polling places. */
const row = (code: string, dropbox_tot: number | null, dropbox_ev_tot: number | null, more: Record<string, unknown> = {}) =>
  ({ Year: 2024, State_Abbr: 'VA', FIPSCode: `51${code}00000`, county_fips: `51${code}`, eavs_row_id: `2024|VA|51${code}00000|COUNTY ${code}|1`, Jurisdiction_Name: `COUNTY ${code}`, regist_tot: 100_000, regist_actv: 100_000, dropbox_tot, dropbox_ev_tot, ...more });
const offices = (...rows: Array<ReturnType<typeof row>>): Office[] => [...buildCoreStoreFromTables({ timeseries: rows }).officesByStateYear.get('2024:VA')!];
const rate = (...rows: Array<ReturnType<typeof row>>) => addUp(offices(...rows), 'dropboxes_per_100k');

test('a box at each polling place doesn’t put a county ahead of one that counts only the others', () => {
  // As Fairfax County files it: 280 boxes, 264 of them at polling places on Election Day only.
  const atEachPlace = [row('059', 280, 16, { pollplace_ed_tot: 246 })];
  assert.equal(rate(...atEachPlace).value, 16);
  assert.equal(rate(...atEachPlace).value, rate(row('061', 16, 16)).value);
  assert.equal(dropBoxNote(offices(...atEachPlace), 'county'), 'This leaves out 264 more boxes that were there on Election Day only.');
  assert.equal(dropBoxNote(offices(row('061', 16, 16)), 'county'), '');
  assert.match(dropBoxNote(offices(row('061', 17, 16)), 'county'), /one more box that was there/);
});

test('an office that gave only one of the two numbers still has a rate', () => {
  const onlyTotal = [row('059', 30, null)];
  assert.equal(rate(...onlyTotal).numerator, 30);
  assert.equal(dropBoxNote(offices(...onlyTotal), 'county'), 'Where an office gave no number for the days before Election Day, this counts all of its boxes.');
  assert.equal(rate(row('059', null, 1)).value, 1, 'as Iowa’s counties in 2022');
  assert.equal(dropBoxNote(offices(row('059', null, 1)), 'county'), '');
  assert.equal(rate(row('059', 0, null)).value, 0);
  assert.equal(dropBoxNote(offices(row('059', 0, null)), 'county'), '', 'No box, so nothing to explain.');
  assert.equal(rate(row('059', null, null)).missing, 'not_reported');
});

test('more boxes before Election Day than in all is told and not hidden', () => {
  const both = offices(row('059', 15, 17), row('061', 40, 10));
  assert.equal(addUp(both, 'dropboxes_per_100k').numerator, 27);
  assert.equal(dropBoxNote(both, 'county'), 'This leaves out 30 more boxes that were there on Election Day only. The survey has 2 more boxes for these days than in all, so one of the two numbers is off.');
});

test('"does not apply" to all boxes covers the days before Election Day, unless the office gave a number for them', () => {
  assert.equal(rate(row('059', -88, null)).missing, 'not_applicable');
  assert.equal(rate(row('059', -88, 3)).value, 3);
  assert.equal(rate(row('059', -99, null)).missing, 'not_available');
});

test('a marked number before Election Day gives no rate', () => {
  // Sedgwick County, Kansas, 2022: 14 boxes in all, 30 before Election Day. Both corrections.csv and the errata list it.
  const sedgwick = [...buildCoreStoreFromTables({ timeseries: [{ Year: 2022, State_Abbr: 'KS', FIPSCode: '2017300000', county_fips: '20173', eavs_row_id: '2022|KS|2017300000|SEDGWICK COUNTY|1', Jurisdiction_Name: 'SEDGWICK COUNTY', regist_tot: 320_000, regist_actv: 310_000, dropbox_tot: 14, dropbox_ev_tot: 30 }] }).officesByStateYear.get('2022:KS')!];
  assert.ok(sedgwick[0]!.held.has('drop_boxes_early'));
  assert.equal(addUp(sedgwick, 'dropboxes_per_100k').missing, 'inconsistent');
  assert.equal(dropBoxNote(sedgwick, 'county'), '');
});
