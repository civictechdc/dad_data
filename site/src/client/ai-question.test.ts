import assert from 'node:assert/strict';
import test from 'node:test';
import type { StateMeasureCompare } from '../server/types';
import { quoteOf } from '../inconsistent';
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

test('aiMessage uses per-measure within-state phrasing for election spending on county and state pages', () => {
  const countyText = aiMessage(
    {
      ...place,
      measures: [
        measure({ key: 'mail_rejection_rate' }),
        measure({
          key: 'spending_per_voter',
          label: 'Election spending per voter, per year',
          formattedValue: '$4.38',
          value: 4.38,
          statusLabel: 'Lower than most',
          plainSentence: '$4.38 a year per active registered voter. The typical county in the state: $8.02, from 73 with a number.',
          source: 'State-published county budgets',
        }),
      ],
    },
    'How does spending compare?',
    'https://example.org',
  );
  assert.match(countyText, /Mail ballots rejected: 4\.14% \(higher than most, next to similar counties\)\./);
  assert.match(countyText, /Election spending per voter, per year: \$4\.38 \(lower than most, next to other counties in the state\)\./);
  assert.doesNotMatch(countyText, /Election spending per voter, per year: \$4\.38 \(lower than most, next to similar counties\)/);

  const stateText = aiMessage(
    {
      ...place,
      name: 'Michigan',
      comparedWith: 'other states',
      measures: [
        measure({
          key: 'spending_per_voter',
          label: 'Election spending per voter, per year',
          formattedValue: '$10.20',
          value: 10.2,
          statusLabel: 'Not compared across states',
          plainSentence: '$10.20 a year per active registered voter.',
          source: 'State-published county budgets',
        }),
      ],
    },
    'How much did Michigan spend?',
    'https://example.org',
  );
  assert.match(stateText, /Election spending per voter, per year: \$10\.20 \(not compared across states\)\./);
  assert.doesNotMatch(stateText, /next to other states/);
});

test('no_comparison measures omit ", next to ..." so rough and small-sample labels read cleanly', () => {
  const text = aiMessage(
    {
      ...place,
      comparedWith: 'other states',
      measures: [
        measure({
          label: 'Turnout gap, disability',
          formattedValue: '30.5 points',
          value: 0.305,
          status: 'no_comparison',
          statusLabel: 'Too rough to compare',
          plainSentence: 'Turnout was 30.5 points lower.',
        }),
        measure({
          label: 'Average wait to vote in person',
          formattedValue: '24.1 min',
          value: 24.1,
          status: 'no_comparison',
          statusLabel: 'Too few answers to compare',
          plainSentence: 'Average wait was 24.1 minutes.',
        }),
      ],
    },
    'What should I know?',
    'https://example.org',
  );
  assert.match(text, /- Turnout gap, disability: 30\.5 points \(too rough to compare\)\. /);
  assert.match(text, /- Average wait to vote in person: 24\.1 min \(too few answers to compare\)\. /);
  assert.doesNotMatch(text, /too rough to compare, next to/i);
  assert.doesNotMatch(text, /too few answers to compare, next to/i);
});

test('quoteOf caps long office lists and frames office comments neutrally', () => {
  assert.equal(
    quoteOf({
      questions: 'A9',
      topic: 'Voters taken off the list',
      words: 'Standard note.',
      offices: ['Town 1', 'Town 2', 'Town 3', 'Town 4', 'Town 5', 'Town 6'],
    }),
    'On question A9 (Voters taken off the list), 6 offices here wrote: “Standard note.” (office comment on this section of the survey)',
  );
  assert.equal(
    quoteOf({ questions: 'B5 to B8', topic: 'Mail ballots', words: 'See note.', offices: ['Town A', 'Town B'] }),
    'On questions B5 to B8 (Mail ballots), Town A, Town B wrote: “See note.” (office comment on this section of the survey)',
  );
});
