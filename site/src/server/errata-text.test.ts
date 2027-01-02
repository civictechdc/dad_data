import assert from 'node:assert/strict';
import test from 'node:test';
import { loadCorrections, loadDoubtfulRows, loadErrata } from './sources.js';
import { plainErratum, withBasis } from './errata-text.js';

test('The long lists of errors are read once, since several answers on one page ask for them', () => {
  assert.equal(loadErrata(), loadErrata());
  assert.equal(loadCorrections(), loadCorrections());
});

const said = loadErrata().map((e) => plainErratum(e.evidence_summary || e.pipeline_handling || ''));

test('Every known error is described in words, without column names or row codes', () => {
  assert.ok(said.length > 1000);
  for (const text of said) {
    assert.ok(text.trim(), 'a known error needs a description');
    assert.doesNotMatch(text, /\b[a-z]\w*_\w+|\b\d{4}\|[A-Z]{2}\||\bNULL\b|= ?-?\d/, text);
  }
});

test('The numbers in a description stay as they were', () => {
  assert.equal(plainErratum('Bexar 2012|TX|4802900000: regist_tot=8,995'), 'Bexar: registered voters: 8,995');
  assert.equal(plainErratum('One town (2012|WI|22450: sent 39). 2012|WI|5509722450. We mark it too.'), 'One town (sent 39). We mark it too.');
});

test('A place that stands in the list for two reasons reads as one sentence, and says each number once', () => {
  assert.equal(
    plainErratum('Norton County (2016|KS|2013700000: count_tot=6, prov_rej_id=0, 2016|KS|2013700000: count_tot=6, remov_death=0).'),
    'Norton County (overseas and military ballots counted: 6, provisional ballots rejected because of a missing or wrong ID: 0, voters removed because they died: 0).',
  );
  assert.equal(plainErratum('Kent County (reg_rej=0, in person: 5, reg_dup=0, in person: 5).'), 'Kent County (registration forms rejected: 0, in person: 5, duplicate registration forms: 0, in person: 5).');
  for (const text of said) assert.doesNotMatch(text, /[a-zA-Z]=\d|, *: /, text);
});

test('A mark that rests on a judgment call says so', () => {
  assert.match(withBasis('Far below its usual.', { basis: 'judgment' }), /^Far below its usual\. This is our judgment call/);
  assert.equal(withBasis('More ballots than voters.', { basis: 'contradiction' }), 'More ballots than voters.');
  assert.equal(withBasis('From a list without the column.', {}), 'From a list without the column.');
});

test('No text says that voters were taken off a list just for not voting, where the survey also asks about an unanswered notice', () => {
  const texts = [
    ...loadErrata().map((e) => ({ id: e.erratum_id, years: e.years, text: e.evidence_summary })),
    ...loadDoubtfulRows().map((d) => ({ id: `${d.eavs_row_id || d.State_Abbr} ${d.question}`, years: d.Year, text: d.unusual })),
  ];
  // In 2006 the survey asked only about "failure to vote in two consecutive Federal general elections".
  const banned = /for not voting|not having voted|because they didn't vote|voters who didn't vote/i;
  const wrong = texts.filter((t) => t.years?.trim() !== '2006' && banned.test(t.text ?? ''));
  assert.deepEqual(wrong.map((t) => t.id), []);
});
