import assert from 'node:assert/strict';
import test from 'node:test';
import type { StateMeasureCompare } from '../server/types';
import { aiMessage, type PlaceFacts } from './ai-question';

const measure = (over: Partial<StateMeasureCompare>) =>
  ({ label: 'Mail ballots rejected', formattedValue: '4.14%', value: 0.0414, statusLabel: 'Higher than most', plainSentence: 'About 4.1 in every 100.', source: 'Federal survey', ...over }) as StateMeasureCompare;

const place: PlaceFacts = {
  name: 'Example County, Texas',
  path: '/places/tx/48000',
  year: 2024,
  comparedWith: 'similar counties',
  measures: [measure({}), measure({ label: 'Drop boxes', value: null, formattedValue: 'No number', statusLabel: 'No number', plainSentence: 'The survey has none.' })],
  registered: '2,693,055',
  ballots: '1,567,713',
  stateName: 'Texas',
  rules: [{ label: 'Drop boxes', value: 'Prohibited' }],
  history: [],
  notes: [],
};

test('the message holds the question, the numbers, where they come from and how to treat gaps', () => {
  const text = aiMessage(place, '  Did mail ballots count? ', 'https://example.org');
  assert.match(text, /^My question is about how elections were run in Example County, Texas: Did mail ballots count\?\n/);
  assert.match(text, /in the 2024 election, from https:\/\/example\.org\/places\/tx\/48000\n/);
  assert.match(text, /- Mail ballots rejected: 4\.14% \(higher than most, next to similar counties\)\. About 4\.1 in every 100\. Source: Federal survey\./);
  assert.match(text, /- Drop boxes: No number\. The survey has none\.\n/);
  assert.match(text, /It does not mean zero/);
  assert.match(text, /Texas rules in effect for the 2024 election:\n- Drop boxes: Prohibited/);
});

test('a heading with nothing under it is left out', () => {
  const text = aiMessage({ ...place, rules: [] }, 'Why?', 'https://example.org');
  assert.doesNotMatch(text, /rules in effect|Earlier elections|What to know/);
});
