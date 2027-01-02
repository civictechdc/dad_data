import assert from 'node:assert/strict';
import test from 'node:test';
import { MIN_PEERS } from '../analytics.js';
import { buildCoreStoreFromTables } from '../data-service.js';
import { attachQuestionHistory, buildQuestionDetail } from '../question-pages.js';
import { overseasBallotsPanels } from './overseas-ballots-panel.js';

const STATES = Array.from({ length: MIN_PEERS }, (_, i) => `S${String.fromCharCode(65 + i)}`);
const store = buildCoreStoreFromTables({
  dimStates: [...STATES, 'NY', 'DC', 'VA', 'GU'].map((abbr) => ({ State_Abbr: abbr, state_full: `State of ${abbr}`, is_territory: abbr === 'GU' })),
});
const row = (Year: number | null, State_Abbr: string, rejected: number, more: Record<string, unknown> = {}) => ({
  Year,
  State_Abbr,
  overseas_ballots_counted: 1000 - rejected,
  overseas_ballots_rejected: rejected,
  rejected_not_needed: null,
  rejection_rate: rejected / 1000,
  is_outcome_unclear: false,
  ...more,
});
const panels = (rows: Array<Record<string, unknown>>) => overseasBallotsPanels(store, async () => rows);
const everywhere = (Year: number, rejected: number, more = {}) => STATES.map((s) => row(Year, s, rejected, more));
const ROWS = [
  ...everywhere(2008, 60), ...everywhere(2020, 20), ...everywhere(2024, 40, { rejected_not_needed: 50 }), ...everywhere(2010, 50), ...everywhere(2022, 30),
  // Without a number in 2008 and with an unclear one in 2020, these two stay out of the typical state in every election.
  row(2008, 'NY', 0, { overseas_ballots_counted: null, overseas_ballots_rejected: null, rejection_rate: null, is_outcome_unclear: null }),
  row(2020, 'NY', 900),
  row(2024, 'NY', 900),
  row(2008, 'DC', 900),
  row(2020, 'DC', 900, { is_outcome_unclear: true }),
  row(2024, 'DC', 10),
  row(2024, 'GU', 999),
];

test('the typical state is the same group of states in every election, those with clear numbers each time', async () => {
  const [panel] = await panels(ROWS);
  assert.equal(
    panel!.text,
    'In 2008, the typical state rejected about 6 in every 100 ballots that came back from the military and abroad. In 2024 it was 4 in 100. The lowest was 2 in 100, in 2020. ' +
      'This compares the same states every time: 10 states with clear numbers for all of these elections. In all 11 states and D.C. with clear numbers for 2024, the typical one rejected 4 in 100.',
  );
  assert.deepEqual(panel!.trend!.map((v) => v.lines[0]!.points.map((p) => [p.year, p.value])), [[[2008, 0.06], [2020, 0.02], [2024, 0.04]]]);
  assert.match(panel!.note!, /Of the ballots rejected in 2024, about 500 were backups/);
  const json = JSON.stringify(panel);
  assert.doesNotMatch(json, /NaN|Infinity|"sort":null/);
});

test('the table has every state, newest election first, and says where a number is missing or unclear', async () => {
  const [panel] = await panels(ROWS);
  assert.deepEqual(panel!.table!.columns, ['State', 'Rejected, 2024', 'Rejected, 2020', 'Rejected, 2008', 'Ballots, 2024']);
  const cells = new Map(panel!.table!.rows.map((r) => [r[0]!.text, r.slice(1).map((c) => c.text)]));
  assert.deepEqual(cells.get('State of NY'), ['90.0%', '90.0%', 'No number', '1,000']);
  assert.deepEqual(cells.get('State of DC'), ['1.0%', '90.0%, unclear', '90.0%', '1,000']);
  assert.equal(cells.has('State of GU'), false);
});

test('unclear states rank below verified clear states and partial coverage withholds partial ballot counts', async () => {
  const rows = [
    ...everywhere(2008, 60),
    ...everywhere(2024, 40, { rejected_not_needed: 3 }),
    // Lowercase abbr with high unclear 2024 rate must still rank below every clear state.
    row(2008, 'ny', 10),
    row(2024, 'ny', 950, { is_outcome_unclear: true }),
    // Partial coverage (< 80%): counts exist in SQL, but rate is null, so ballot count is withheld.
    row(2008, 'dc', 20),
    row(2024, 'dc', 10, { overseas_ballots_counted: 120, overseas_ballots_rejected: 10, rejection_rate: null }),
    // Valid 0% rate with 0 ballots renders "0" rather than "No number".
    row(2008, 'va', 0, { overseas_ballots_counted: 0, overseas_ballots_rejected: 0, rejection_rate: 0 }),
    row(2024, 'va', 0, { overseas_ballots_counted: 0, overseas_ballots_rejected: 0, rejection_rate: 0 }),
    // Null / zero / fractional years must never enter presidential elections.
    row(null, 'NY', 500),
    row(0, 'NY', 500),
    row(2024.5, 'NY', 500),
  ];
  const [panel] = await panels(rows);
  assert.deepEqual(panel!.table!.columns, ['State', 'Rejected, 2024', 'Rejected, 2008', 'Ballots, 2024']);
  const order = panel!.table!.rows.map((r) => r[0]!.text);
  const nyIdx = order.indexOf('State of NY');
  const vaIdx = order.indexOf('State of VA');
  const dcIdx = order.indexOf('State of DC');
  assert.ok(vaIdx >= 0 && nyIdx > vaIdx, 'unclear NY should rank below verified clear VA (0.0%)');
  assert.ok(dcIdx > nyIdx, 'missing DC should rank below unclear NY');
  const byState = new Map(panel!.table!.rows.map((r) => [r[0]!.text, r]));
  assert.equal(byState.get('State of DC')![3]!.text, 'No number');
  assert.equal(byState.get('State of DC')![3]!.missing, true);
  assert.equal(byState.get('State of VA')![3]!.text, '0');
  assert.equal(byState.get('State of VA')![3]!.sort, 0);
  // 10 states * 3 = 30 (< 100): exact count shown instead of "about 0".
  assert.match(panel!.note!, /Of the ballots rejected in 2024, 30 were backups/);
  assert.doesNotMatch(panel!.note!, /about 0/);
  const json = JSON.stringify(panel);
  assert.doesNotMatch(json, /NaN|Infinity|"sort":null/);
});

test('lowest-year tie with latest election does not repeat the latest rate', async () => {
  const rows = [...everywhere(2008, 60), ...everywhere(2020, 40), ...everywhere(2024, 40)];
  const [panel] = await panels(rows);
  assert.doesNotMatch(panel!.text, /The lowest was/);
});

test('without the table, with one election or with too few states there is no panel, and history is omitted', async () => {
  assert.deepEqual(await panels([]), []);
  assert.deepEqual(await panels(everywhere(2024, 40)), []);
  assert.deepEqual(await panels(ROWS.filter((r) => r.State_Abbr !== STATES[0])), []);
  const page = buildQuestionDetail(store, 'uocava');
  const attached = await attachQuestionHistory(store, 'uocava', page, async () => []);
  assert.ok(attached);
  assert.equal('history' in attached, false);
});
