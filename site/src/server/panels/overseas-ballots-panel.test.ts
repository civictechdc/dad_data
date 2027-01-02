import assert from 'node:assert/strict';
import test from 'node:test';
import { MIN_PEERS } from '../analytics.js';
import { buildCoreStoreFromTables } from '../data-service.js';
import { overseasBallotsPanels } from './overseas-ballots-panel.js';

const STATES = Array.from({ length: MIN_PEERS }, (_, i) => `S${String.fromCharCode(65 + i)}`);
const store = buildCoreStoreFromTables({
  dimStates: [...STATES, 'NY', 'DC', 'GU'].map((abbr) => ({ State_Abbr: abbr, state_full: `State of ${abbr}`, is_territory: abbr === 'GU' })),
});
const row = (Year: number, State_Abbr: string, rejected: number, more: Record<string, unknown> = {}) => ({
  Year, State_Abbr, ballots_counted: 1000 - rejected, ballots_rejected: rejected, rejected_not_needed: null, rejection_rate: rejected / 1000, is_outcome_unclear: false, ...more,
});
const panels = (rows: Array<Record<string, unknown>>) => overseasBallotsPanels(store, async () => rows);
const everywhere = (Year: number, rejected: number, more = {}) => STATES.map((s) => row(Year, s, rejected, more));
const ROWS = [
  ...everywhere(2008, 60), ...everywhere(2020, 20), ...everywhere(2024, 40, { rejected_not_needed: 50 }), ...everywhere(2010, 50), ...everywhere(2022, 30),
  // Without a number in 2008 and with an unclear one in 2020, these two stay out of the typical state in every election.
  row(2008, 'NY', 0, { ballots_counted: null, ballots_rejected: null, rejection_rate: null, is_outcome_unclear: null }), row(2020, 'NY', 900), row(2024, 'NY', 900),
  row(2008, 'DC', 900), row(2020, 'DC', 900, { is_outcome_unclear: true }), row(2024, 'DC', 10),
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
});

test('the table has every state, newest election first, and says where a number is missing or unclear', async () => {
  const [panel] = await panels(ROWS);
  assert.deepEqual(panel!.table!.columns, ['State', 'Rejected, 2024', 'Rejected, 2020', 'Rejected, 2008', 'Ballots, 2024']);
  const cells = new Map(panel!.table!.rows.map((r) => [r[0]!.text, r.slice(1).map((c) => c.text)]));
  assert.deepEqual(cells.get('State of NY'), ['90.0%', '90.0%', 'No number', '1,000']);
  assert.deepEqual(cells.get('State of DC'), ['1.0%', '90.0%, unclear', '90.0%', '1,000']);
  assert.equal(cells.has('State of GU'), false);
});

test('without the table, with one election or with too few states there is no panel', async () => {
  assert.deepEqual(await panels([]), []);
  assert.deepEqual(await panels(everywhere(2024, 40)), []);
  assert.deepEqual(await panels(ROWS.filter((r) => r.State_Abbr !== STATES[0])), []);
});
