// Turnout in an election that the federal survey hasn't reported on yet: which counts are only estimates, and what the pages say.
import assert from 'node:assert/strict';
import test from 'node:test';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { DataPanels } from '../client/components/DataPanels.js';
import { ElectionToCome } from '../client/components/ElectionToCome.js';
import { buildCoreStoreFromTables, getMethodPayload, withCoreStoreForTest } from './data-service.js';
import { newestTurnoutOf, newestTurnoutPanels, readNewestTurnout, withTurnout } from './newest-turnout.js';
import { behindTurnout } from './place-words.js';
import { noMetric } from './state-rate-math.js';
import { surveyToCome } from './survey-to-come.js';

const NAMES = { AZ: 'Arizona', MI: 'Michigan', MO: 'Missouri', OK: 'Oklahoma', TX: 'Texas' };
const turnout = (State_Abbr: string, ballots_counted: number, turnout_rate: number, is_count_estimated: boolean, count_status: string | null, count_source_url: string | null = null, is_count_doubtful = false) =>
  ({ Year: 2026, State_Abbr, ballots_counted, turnout_rate, is_count_estimated, is_count_doubtful, count_status, count_source_url });
const ROWS = [
  turnout('AZ', 2_608_919, 0.4673, false, 'Official', 'https://results.example.gov/az'),
  turnout('MI', 4_849_519, 0.6221, false, 'Official?', 'javascript:alert(1)'),
  turnout('MO', 2_125_000, 0.4419, true, null),
  turnout('OK', 1_124_000, 0.3708, true, 'Official', 'https://results.example.gov/ok'),
  turnout('TX', 9_975_000, 0.4699, true, null, 'https://results.example.gov/tx'),
  { Year: 2024, State_Abbr: 'AZ', ballots_counted: 3_428_011, turnout_rate: 0.636, is_count_estimated: false, count_status: null, count_source_url: null },
];
const before = (State_Abbr: string, rate: number | null) => ({ Year: 2022, State_Abbr, uf_vep: 1_000_001, uf_total_ballots_counted: rate && rate * 1_000_001, uf_vep_turnout_rate: rate });
const storeWith = (stateTurnoutRows: Array<Record<string, unknown>>) =>
  buildCoreStoreFromTables({
    dimStates: Object.entries(NAMES).map(([State_Abbr, state_full]) => ({ State_Abbr, state_full, is_territory: false })),
    dimCounties: [], errataRows: [], ericTimeline: [], stateTurnoutRows,
    mart1: [before('AZ', 0.4929), before('MI', 0.591), before('MO', null), before('OK', 0.399), before('TX', 0.418)],
    // The years that a store covers are those with a county.
    mart2: [2022, 2024].map((Year) => ({ Year, State_Abbr: 'AZ', county_fips_2022: '04001', eavs_turnout_tot: 100 })),
  });
const store = storeWith(ROWS);

test('only an election newer than the federal survey is the newest, and pages without one say nothing', () => {
  assert.equal(store.newestTurnout?.year, 2026);
  assert.equal(readNewestTurnout(ROWS, 2026), null, 'once the survey covers it, its own pages have the numbers');
  const without = storeWith([]);
  assert.deepEqual([without.newestTurnout, newestTurnoutOf(without, 'AZ', 'Arizona'), newestTurnoutPanels(without)], [null, null, []]);
});

test('the table gives both shares, a change that fits them, and which counts are only estimates', () => {
  const [panel] = newestTurnoutPanels(store);
  assert.equal(panel!.table?.firstRows, 10);
  const rows = panel!.table!.rows.map((r) => r.map((c) => c.text));
  assert.deepEqual(rows, [
    ['Michigan', '62.2%', '59.1%', '+3.1 points', '4,849,519', 'Marked “Official?”'],
    ['Texas', '47.0%', '41.8%', '+5.2 points', '9,975,000', 'No, an estimate'],
    ['Arizona', '46.7%', '49.3%', '−2.6 points', '2,608,919', 'Yes'],
    ['Missouri', '44.2%', 'No number', 'No number', '2,125,000', 'No, an estimate'],
    ['Oklahoma', '37.1%', '39.9%', '−2.8 points', '1,124,000', 'No, an estimate'],
  ]);
  assert.match(panel!.text, /^5 states counted about 20\.7 million ballots\. In the typical state, about 47 in every 100 eligible citizens voted\. In 2022, also without a race for president, it was \d+ in 100\.$/);
  assert.match(panel!.note!, /In 3 states the number of ballots is an estimate too/);
  assert.match(panel!.note!, /For Oklahoma, the Election Lab calls the count official, but it is a round number/);
  const html = renderToStaticMarkup(createElement(MemoryRouter, null, createElement(DataPanels, { panels: [panel!], showNumbers: false })));
  assert.match(html, /href="https:\/\/results\.example\.gov\/az"/);
  assert.doesNotMatch(html, /javascript:|example\.gov\/(ok|tx)/, 'no unsafe link, and no source for a number that is not on that page');
});

test("a state's page says how sure its number is", () => {
  const arizona = newestTurnoutOf(store, 'AZ', 'Arizona')!;
  assert.equal(arizona.text, '46.7% of the citizens in Arizona who could vote did so in November 2026, compared with 49.3% in 2022.');
  assert.equal(arizona.source.href, 'https://results.example.gov/az');
  const missouri = newestTurnoutOf(store, 'MO', 'Missouri')!;
  assert.equal(missouri.text, 'About 44% of the citizens in Missouri who could vote did so in November 2026. The 2026 number rests on an estimate of 2,125,000 ballots, and not on a final count.');
  assert.match(missouri.source.label, /UF Election Lab/);
});

test('the note on the election to come points to turnout only once the site has it', () => {
  const toCome = surveyToCome(2024, '2027-01-02');
  const said = (s: typeof store) => renderToStaticMarkup(createElement(MemoryRouter, null, createElement(ElectionToCome, { toCome: withTurnout(toCome, s.newestTurnout)!, link: '' }))).replace(/<[^>]+>/g, '').replace(/\s+/g, ' ');
  assert.match(said(store), /2026 voting rules, turnout in every state and some state and postal records are already on the topic pages\.$/);
  assert.match(said(storeWith([])), /2026 voting rules and some state and postal records are already on the topic pages\.$/);
});

test("a round number of ballots is called the Election Lab's estimate, and another one its count", () => {
  const of = (numerator: number) => behindTurnout({ ...noMetric('not_reported'), value: 0.57, numerator, denominator: 20_000_000, denominatorBasis: 'uf_vep' }, null);
  assert.equal(of(11_400_000), "This uses the UF Election Lab's estimate of ballots, 11,400,000.");
  assert.equal(of(3_428_011), "This uses the UF Election Lab's count of ballots, 3,428,011.");
});

test('getMethodPayload wires surveyToCome.hasTurnout from store.newestTurnout', async () => {
  await withCoreStoreForTest(store, async () => {
    const method = await getMethodPayload();
    assert.equal(method.surveyToCome?.hasTurnout, true);
  });
  await withCoreStoreForTest(storeWith([]), async () => {
    const method = await getMethodPayload();
    assert.equal(method.surveyToCome?.hasTurnout, false);
  });
});

test('planted doubtful counts are excluded from totals, medians, panel rows, and state pages (Rule 3)', () => {
  const withDoubtful = storeWith([
    ...ROWS,
    turnout('va', 99_000_001, 0.99, false, 'Official', 'https://results.example.gov/va', true),
  ]);
  assert.equal(withDoubtful.newestTurnout?.byState.has('VA'), false);
  assert.equal(newestTurnoutOf(withDoubtful, 'VA', 'Virginia'), null);
  const [panel] = newestTurnoutPanels(withDoubtful);
  assert.equal(panel!.table!.rows.length, 5);
  assert.doesNotMatch(panel!.text, /99|119|120/, 'doubtful ballots must not inflate the national total');
  assert.match(panel!.text, /^5 states counted about 20\.7 million ballots\. In the typical state, about 47 in every 100 eligible citizens voted\./);
  // Lowercase State_Abbr on a clean row normalizes to uppercase.
  const normalized = readNewestTurnout([turnout('az', 2_608_919, 0.4673, false, 'Official')], 2024);
  assert.equal(normalized?.byState.has('AZ'), true);
});
