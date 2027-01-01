// Rejected mail ballots of voters whose other ballot was accepted, and what the pages say about them.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { classifyVsPeers } from './analytics.js';
import { readCounts, type Office } from './offices.js';
import { standsOutIn } from './place-words.js';
import { REPEATS_LEFT_OUT, repeatsIn, sayRepeats } from './repeat-ballots.js';
import type { StateMeasureCompare } from './types.js';
import { notInSummary } from './unusual-numbers.js';

const office = (surveyRow: string, returned: number, rejected: number) =>
  ({
    ...readCounts({ mail_ret: returned, mail_rej_tot: rejected }),
    surveyRow, held: new Set(), heldInCounty: new Set(), heldInState: new Set(), rejected: new Set(), zeros: new Set(), size: returned,
  }) as unknown as Office;

/** A place that rejected 300 of 10,000 mail ballots. */
const rate = (over: Partial<StateMeasureCompare> = {}) =>
  ({
    key: 'mail_rejection_rate', label: 'Mail ballots rejected', unit: 'percent', status: 'higher', plainSentence: 'About 3 in every 100 were rejected.',
    value: 0.03, numerator: 300, denominator: 10_000, ...over,
  }) as StateMeasureCompare;

/** Compared with ten places that reject between 0.5 and 1.4 in 100. */
const compare = (v: number) => classifyVsPeers(v, Array.from({ length: 10 }, (_, i) => 0.005 + 0.001 * i));

test('a rate that is high only by such ballots says so, and the opening does not rest on it', () => {
  const said = sayRepeats(rate(), 200, compare);
  assert.equal(
    said.plainSentence,
    'About 3 in every 100 were rejected. Of these 300 rejected ballots, 200 were from voters who already had another ballot accepted. Without those, about 1 in every 100 were rejected.',
  );
  assert.equal(said.onlyByRepeats, true);
  assert.deepEqual([said.value, said.numerator, said.status], [0.03, 300, 'higher'], 'the number stays as the office gave it');
  assert.equal(standsOutIn('Test County', 2024, 'similar counties', [said], new Set()), '');
  assert.equal(notInSummary([said], new Set()), REPEATS_LEFT_OUT);
  assert.ok(!notInSummary([said], new Set([said.key])).includes(REPEATS_LEFT_OUT), 'a doubtful number is already explained');
});

test('a rate that is high without them too keeps its place in the opening', () => {
  const said = sayRepeats(rate(), 100, compare);
  assert.match(said.plainSentence, /100 were from voters .* Without those, about 2 in every 100 were rejected\.$/);
  assert.equal(said.onlyByRepeats, undefined);
  assert.match(standsOutIn('Test County', 2024, 'similar counties', [said], new Set()), /rejected/);
  assert.equal(notInSummary([said], new Set()), '');
});

test('a rate that is not higher than most is never called high by them', () => {
  const low = sayRepeats(rate({ value: 0.001, numerator: 100, denominator: 100_000, status: 'lower' }), 60, compare);
  assert.match(low.plainSentence, /Of these 100 rejected ballots, 60 were from voters/);
  assert.equal(low.onlyByRepeats, undefined);
  assert.equal(notInSummary([low], new Set()), '');
});

test('it says nothing about a few such ballots, or where nobody counted them', () => {
  const m = rate();
  for (const repeats of [null, 0, 29]) assert.equal(sayRepeats(m, repeats, compare), m);
  const small = rate({ numerator: 12, denominator: 400 });
  assert.equal(sayRepeats(small, 10, compare), small);
});

test('the ballots are added up only when the offices give the rate its number', () => {
  const offices = [office('a', 5000, 200), office('b', 5000, 100)];
  const repeats = new Map([['a', 150], ['elsewhere', 900]]);
  assert.equal(repeatsIn(offices, 'state', 300, repeats), 150);
  assert.equal(repeatsIn(offices, 'state', 299, repeats), null);
  assert.equal(repeatsIn(offices, 'state', null, repeats), null);
  assert.equal(repeatsIn(offices, 'state', 300, new Map([['b', 120]])), 100, 'never more than the office rejected');
});
