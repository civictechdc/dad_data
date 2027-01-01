import assert from 'node:assert/strict';
import test from 'node:test';
import { label as countLabel } from './changed-numbers.js';
import { buildCoreStoreFromTables, getCountyDetail, withCoreStoreForTest } from './data-service.js';
import { dropBoxNote } from './drop-boxes.js';
import { wrongCounts } from './held-back.js';
import { addUp, kindOf, type Office } from './offices.js';
import type { StateMeasureCompare } from './types.js';
import { measureUses, tellUnusual, usesUnusualMeasure } from './unusual-numbers.js';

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

test('sentinels on early drop boxes never fall back to total boxes and stay preserved when total is absent', () => {
  for (const sentinel of [-88, -77]) {
    const inline = offices(row('059', 10, sentinel));
    assert.equal(inline[0]!.dropBoxesEarly, null);
    assert.equal(inline[0]!.dropBoxesCompared, 0);
    assert.equal(addUp(inline, 'dropboxes_per_100k').value, 0);
    assert.equal(dropBoxNote(inline, 'county'), 'This leaves out 10 more boxes that were there on Election Day only.');
    const fromCodes = [
      ...buildCoreStoreFromTables({
        timeseries: [row('059', 10, null)],
        answerCodes: [{ eavs_row_id: row('059', 10, null).eavs_row_id, dropbox_ev_tot: sentinel }],
      }).officesByStateYear.get('2024:VA')!,
    ];
    assert.equal(fromCodes[0]!.dropBoxesCompared, 0);
    assert.equal(addUp(fromCodes, 'dropboxes_per_100k').value, 0);
  }
  assert.equal(rate(row('059', null, -88)).missing, 'not_applicable');
  assert.equal(rate(row('059', null, -77)).missing, 'not_applicable');
  assert.equal(rate(row('059', null, -99)).missing, 'not_available');
  assert.equal(
    addUp(
      [
        ...buildCoreStoreFromTables({
          timeseries: [row('059', null, null)],
          answerCodes: [{ eavs_row_id: row('059', null, null).eavs_row_id, dropbox_ev_tot: -99 }],
        }).officesByStateYear.get('2024:VA')!,
      ],
      'dropboxes_per_100k',
    ).missing,
    'not_available',
  );
});

test('unusual, held-back, and changed guards match both drop_boxes and drop_boxes_early, and addUp excludes held fallbacks from filed', async () => {
  const dropMeasure = { key: 'dropboxes_per_100k', label: 'Drop boxes', value: 12, status: 'higher', plainSentence: '12 per 100k.' } as StateMeasureCompare;
  for (const [count, num] of [['dropBoxes', 1199], ['dropBoxesEarly', 1197], ['dropBoxesEarly', 76]] as const) {
    assert.equal(measureUses('dropboxes_per_100k', (c) => c === count), true, count);
    assert.equal(usesUnusualMeasure([{ count, number: num, isAgainstSurveys: true, others: null, why: null }], 'dropboxes_per_100k'), true, `${count}=${num}`);
    const { doubtful, measures } = tellUnusual([dropMeasure], { note: 'n', counts: [count], numbers: [], reasons: [], places: [], files: [] });
    assert.ok(doubtful.has('dropboxes_per_100k'), `${count}=${num}`);
    assert.match(measures[0]!.plainSentence, /Based on an unusual reported count/);
    assert.equal(measures[0]!.status, 'no_comparison');
    assert.equal(measures[0]!.statusLabel, 'Unusual, not proven wrong');
  }
  assert.equal(measureUses('dropboxes_per_100k', (c) => c === 'dropBoxes' || c === 'dropBoxesEarly' ? false : c === 'mailSent'), false);

  for (const held of ['drop_boxes', 'drop_boxes_early'] as const) {
    assert.equal(measureUses('dropboxes_per_100k', (c) => wrongCounts({ counts: [held] }).has(kindOf(c))), true, `held=${held}`);
  }
  for (const lbl of [countLabel('dropBoxes'), countLabel('dropBoxesEarly')]) {
    assert.equal(measureUses('dropboxes_per_100k', (c) => lbl === countLabel(c)), true, `changed=${lbl}`);
  }

  // A held-back dropbox_tot fallback must never enter metric.filed when active voters are missing.
  const heldFallback: Office = {
    ...offices(row('059', 10, null, { regist_actv: null }))[0]!,
    held: new Set(['drop_boxes']),
    heldInCounty: new Set(['drop_boxes']),
    heldInState: new Set(['drop_boxes']),
  };
  assert.equal(addUp([heldFallback], 'dropboxes_per_100k').filed, undefined);

  // County detail surfaces both usesHeldCount and drop_boxes_early in describeFiled.
  const ksRows = [
    { Year: 2022, State_Abbr: 'KS', FIPSCode: '2017300000', county_fips: '20173', eavs_row_id: '2022|KS|2017300000|SEDGWICK COUNTY|1', Jurisdiction_Name: 'SEDGWICK COUNTY', regist_tot: 320_000, regist_actv: 310_000, dropbox_tot: 14, dropbox_ev_tot: 30 },
    { Year: 2024, State_Abbr: 'KS', FIPSCode: '2017300000', county_fips: '20173', eavs_row_id: '2024|KS|2017300000|SEDGWICK COUNTY|1', Jurisdiction_Name: 'SEDGWICK COUNTY', regist_tot: 325_000, regist_actv: 315_000, dropbox_tot: 15, dropbox_ev_tot: 15 },
  ];
  const ksStore = buildCoreStoreFromTables({
    dimStates: [{ State_Abbr: 'KS', state_fips: '20', state_full: 'Kansas', is_territory: false }],
    dimCounties: [{ county_fips_2022: '20173', State_Abbr: 'KS', county_name: 'Sedgwick County' }],
    mart4: [
      { Year: 2022, State_Abbr: 'KS', county_fips_2022: '20173' },
      { Year: 2024, State_Abbr: 'KS', county_fips_2022: '20173' },
    ],
    timeseries: ksRows,
  });
  const detail = await withCoreStoreForTest(ksStore, () => getCountyDetail('20173', 2022));
  assert.ok(detail);
  const dropMetric = detail.measures.find((m) => m.key === 'dropboxes_per_100k');
  assert.equal(dropMetric?.usesHeldCount, true);
  assert.ok(
    detail.inconsistent?.numbers.some((n) => n.label.toLowerCase().includes('before election day') && n.others.some((o) => o.label === 'In 2024' && o.value === '15')),
    `expected 2024 drop_boxes_early=15 in inconsistent.numbers: ${JSON.stringify(detail.inconsistent?.numbers)}`,
  );
});

test('a marked number before Election Day gives no rate', () => {
  // Sedgwick County, Kansas, 2022: 14 boxes in all, 30 before Election Day. Both corrections.csv and the errata list it.
  const sedgwick = [...buildCoreStoreFromTables({ timeseries: [{ Year: 2022, State_Abbr: 'KS', FIPSCode: '2017300000', county_fips: '20173', eavs_row_id: '2022|KS|2017300000|SEDGWICK COUNTY|1', Jurisdiction_Name: 'SEDGWICK COUNTY', regist_tot: 320_000, regist_actv: 310_000, dropbox_tot: 14, dropbox_ev_tot: 30 }] }).officesByStateYear.get('2022:KS')!];
  assert.ok(sedgwick[0]!.held.has('drop_boxes_early'));
  assert.equal(addUp(sedgwick, 'dropboxes_per_100k').missing, 'inconsistent');
  assert.equal(dropBoxNote(sedgwick, 'county'), '');
});
