// The words that stand in a table in place of a number are explained below it, and only the ones in that table.

import test from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { UNUSUAL_NOTED, WORD_MEANINGS } from '../missing-words.js';
import { MISSING_LABEL } from '../server/missing.js';
import { WordsInTable } from './components/WordsInTable.js';

const read = (rows: Array<Record<string, string>>, columns = ['ballots', 'purge_rate']) =>
  renderToStaticMarkup(<WordsInTable rows={rows.map((shown) => ({ shown }))} columns={columns} open="Open a year for the details." />).replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').replaceAll('&#x27;', "'").trim();

test('explains the words in the table, each once, and says where the details are', () => {
  assert.equal(
    read([{ ballots: '1,200', purge_rate: 'Inconsistent' }, { ballots: 'No number', purge_rate: 'Inconsistent' }, { ballots: '1,300', purge_rate: 'Too few reported' }]),
    'Inconsistent: the numbers in the federal survey conflict with other records. ' +
      'Too few reported: the offices with numbers we can use have less than 80% of the voters. Open a year for the details.',
  );
  const unusual = renderToStaticMarkup(<WordsInTable rows={[{ shown: { ballots: '1,200' }, unusualMeasures: ['purge_rate'] }]} columns={['ballots']} open="Open a year for the details." />);
  assert.match(unusual, /Unusual count noted:<\/strong> we doubt a number behind that year/);
  assert.match(read([{ ballots: '14,029 (inconsistent)', purge_rate: '5.20%' }]), /^Inconsistent: the numbers/, 'a marked number too');
});

test('says nothing under a table with numbers only, or about a column that the table leaves out', () => {
  assert.equal(read([{ ballots: '1,200', purge_rate: '5.20%' }, { ballots: 'No number', purge_rate: 'Not asked' }]), '');
  assert.equal(read([{ ballots: '1,200', purge_rate: '5.20%', registered: 'Not available' }]), '');
});

test('the words are the ones that the server writes', () => {
  const labels = new Set(Object.values(MISSING_LABEL));
  assert.deepEqual(WORD_MEANINGS.map(([word]) => word).filter((word) => !labels.has(word)), [UNUSUAL_NOTED]);
});
