import assert from 'node:assert/strict';
import test from 'node:test';
import { buildCoreStoreFromTables } from '../data-service.js';
import { votingMethodsPanels } from './voting-methods-panel.js';

const on = (Year: number, State_Abbr: string, voting_method: string, registered_voters: number | null, leaves_paper: boolean | null = true, offices = 10) =>
  ({ Year, State_Abbr, voting_method, leaves_paper, offices, offices_some_without_paper: 0, registered_voters });
const [HAND, MARKER, TOUCH, LEVER, PUNCH] =
  ['Paper ballot marked by hand', 'Machine that marks a paper ballot', 'Electronic machine without a paper record', 'Lever machine', 'Punch card'];
const dimStates = [['LA', 'Louisiana'], ['NY', 'New York'], ['OH', 'Ohio'], ['GU', 'Guam']]
  .map(([State_Abbr, state_full]) => ({ State_Abbr, state_full, is_territory: State_Abbr === 'GU' }));
const panels = (methods: Array<Record<string, unknown>>) => votingMethodsPanels(buildCoreStoreFromTables({ dimStates, auditabilityInputs: { methods } }));

const ROWS = [
  on(2006, 'LA', TOUCH!, 300, false), on(2006, 'NY', LEVER!, 100, false), on(2006, 'OH', HAND!, 595), on(2006, 'OH', PUNCH!, 5), on(2006, 'GU', TOUCH!, 9000, false),
  on(2016, 'LA', TOUCH!, 300, false), on(2016, 'NY', HAND!, 100), on(2016, 'OH', HAND!, 600),
  on(2026, 'LA', TOUCH!, 20, false, 2), on(2026, 'LA', HAND!, 280), on(2026, 'NY', MARKER!, 100), on(2026, 'OH', HAND!, 600),
];

test('the chart counts registered voters where voting in person left no paper, lever machines included and territories not', () => {
  const [panel] = panels(ROWS);
  assert.equal(
    panel!.text,
    'In 2006, about 40 in every 100 registered voters lived where voting in person left no paper record. In 2026 it was 2 in 100, all of them in Louisiana. ' +
      'With a paper record, officials can count the votes again without relying on the machine.',
  );
  const [none, common] = panel!.trend!;
  assert.deepEqual(none!.lines[0]!.points.map((p) => [p.year, p.value, p.detail]), [[2006, 0.4, '20 election offices'], [2016, 0.3, '10 election offices'], [2026, 0.02, '2 election offices']]);
  // The chart has two colors. What the other ways add up to goes in the note.
  assert.deepEqual(common!.lines.map((l) => l.label), [HAND, MARKER]);
  assert.deepEqual(common!.lines[1]!.points.map((p) => p.value), [0, 0, 0.1]);
  assert.equal(common!.note, 'In 2026, about 2 in every 100 registered voters lived where another way was the usual one.');
  assert.match(panel!.note!, /For most states, the list for 2026 still has the number of registered voters from 2016\.$/);
});

test('the table has each state that ever had such a place, and the last election that it did', () => {
  const [panel] = panels(ROWS);
  assert.deepEqual(panel!.table!.columns, ['State', 'No paper record, 2006', 'No paper record, 2016', 'No paper record, 2026', 'Last election with such a place']);
  assert.deepEqual(panel!.table!.rows.map((r) => r.map((c) => c.text)), [
    ['Louisiana', '100%', '100%', '7%', '2026, the newest list'],
    ['New York', '100%', 'None', 'None', '2006'],
  ]);
});

test('once every state votes on paper the text says so, and without the table there is no panel', () => {
  const [panel] = panels(ROWS.filter((r) => r.Year !== 2026 || r.leaves_paper));
  assert.match(panel!.text, /In 2026 there was no such place\./);
  assert.deepEqual(panels([]), []);
  assert.deepEqual(panels(ROWS.filter((r) => r.Year === 2026)), []);
});

test('missing snapshot years and null/zero registered voters never emit NaN or sort:null', () => {
  // NY is missing 2016; LA has registered_voters: null in 2016 and 0 in 2026.
  const sparse = [
    on(2006, 'LA', TOUCH!, 300, false),
    on(2006, 'NY', LEVER!, 100, false),
    on(2006, 'OH', HAND!, 600),
    on(2016, 'LA', TOUCH!, null, false),
    on(2016, 'OH', HAND!, 600),
    on(2026, 'LA', TOUCH!, 0, false, 2),
    on(2026, 'NY', HAND!, 100),
    on(2026, 'OH', HAND!, 600),
  ];
  const result = panels(sparse);
  const serialized = JSON.stringify(result);
  assert.ok(!serialized.includes('NaN'), serialized);
  assert.ok(!serialized.includes('Infinity'), serialized);
  assert.ok(!serialized.includes('"sort":null'), serialized);
  const [panel] = result;
  const laRow = panel!.table!.rows.find((r) => r[0]!.text === 'Louisiana')!;
  const nyRow = panel!.table!.rows.find((r) => r[0]!.text === 'New York')!;
  assert.deepEqual(laRow[2], { text: 'Not recorded', missing: true });
  assert.deepEqual(laRow[3], { text: 'Not recorded', missing: true });
  assert.ok(!('sort' in laRow[2]!) && !('sort' in laRow[3]!));
  assert.deepEqual(nyRow[2], { text: 'Not recorded', missing: true });
  assert.ok(!('sort' in nyRow[2]!));

  // Whole-year missing voter counts produce null trend points and honest prose with zero NaN.
  const zeroYears = [
    on(2006, 'LA', TOUCH!, null, false),
    on(2006, 'OH', HAND!, 0),
    on(2016, 'LA', TOUCH!, 300, false),
    on(2016, 'OH', HAND!, 700),
    on(2026, 'LA', TOUCH!, 0, false, 2),
    on(2026, 'OH', HAND!, null),
  ];
  const zeroResult = panels(zeroYears);
  const zeroJson = JSON.stringify(zeroResult);
  assert.ok(!zeroJson.includes('NaN'), zeroJson);
  assert.ok(!zeroJson.includes('Infinity'), zeroJson);
  assert.ok(!zeroJson.includes('"sort":null'), zeroJson);
  const [zeroPanel] = zeroResult;
  assert.deepEqual(
    zeroPanel!.trend![0]!.lines[0]!.points.map((p) => [p.year, p.value]),
    [[2006, null], [2016, 0.3], [2026, null]],
  );
  assert.equal(zeroPanel!.trend![1]!.note, undefined);
  assert.match(zeroPanel!.text, /In 2006, registered-voter counts were not recorded/);
  assert.match(zeroPanel!.text, /In 2026, places without a paper record remained in Louisiana, though registered-voter counts were not recorded\./);
});
