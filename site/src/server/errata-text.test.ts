import assert from 'node:assert/strict';
import test from 'node:test';
import { loadCsvFile } from '../csv-data.js';
import { plainErratum } from './errata-text.js';

const said = loadCsvFile('upstream_errata.csv').map((e) => plainErratum(e.evidence_summary || e.pipeline_handling || ''));

test('Every known error is described in words, without column names or row codes', () => {
  assert.ok(said.length > 1000);
  for (const text of said) {
    assert.ok(text.trim(), 'a known error needs a description');
    assert.doesNotMatch(text, /\b[a-z]+_(tot|count|rej|ret|ed|ev)\b|\b\d{4}\|[A-Z]{2}\||\bNULL\b|= ?-(99|88)\b/, text);
  }
});

test('The numbers in a description stay as they were', () => {
  assert.equal(plainErratum('Bexar 2012|TX|4802900000: regist_tot=8,995'), 'Bexar: registered voters: 8,995');
});
