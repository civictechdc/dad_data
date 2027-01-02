import assert from 'node:assert/strict';
import test from 'node:test';
import { keep, withRetiredMarks } from '../csv-parse.js';
import { loadCorrections, loadDoubtfulRows, loadErrata } from './sources.js';
import { plainErratum, withBasis } from './errata-text.js';

test('The long lists of errors are read once per mode, frozen, and never serve stale retired marks across DAD_REHEARSAL_DIR toggles', (t) => {
  const prior = process.env.DAD_REHEARSAL_DIR;
  t.after(() => {
    if (prior === undefined) delete process.env.DAD_REHEARSAL_DIR;
    else process.env.DAD_REHEARSAL_DIR = prior;
  });

  delete process.env.DAD_REHEARSAL_DIR;
  const liveErrata = loadErrata();
  const liveCorrections = loadCorrections();
  assert.equal(loadErrata(), liveErrata);
  assert.equal(loadCorrections(), liveCorrections);
  assert.equal(Object.isFrozen(liveErrata), true);
  assert.equal(Object.isFrozen(liveCorrections), true);

  process.env.DAD_REHEARSAL_DIR = 'rehearsal-toggle-test';
  const rehearsalErrata = loadErrata();
  const rehearsalCorrections = loadCorrections();
  assert.notEqual(rehearsalErrata, liveErrata);
  assert.notEqual(rehearsalCorrections, liveCorrections);
  assert.equal(loadErrata(), rehearsalErrata);
  assert.equal(loadCorrections(), rehearsalCorrections);
  assert.equal(Object.isFrozen(rehearsalErrata), true);

  process.env.DAD_REHEARSAL_DIR = '   ';
  assert.equal(loadErrata(), liveErrata);
  assert.equal(loadCorrections(), liveCorrections);

  // Verify retired marks are dropped when DAD_REHEARSAL_DIR turns on and restored when it turns off.
  let reads = 0;
  const key = () => Boolean(process.env.DAD_REHEARSAL_DIR?.trim());
  const loadDemo = keep(() => {
    reads += 1;
    const retired = key() ? [] : [{ erratum_id: 'RETIRED_MARK', evidence_summary: 'Waiting for release' }];
    return withRetiredMarks([{ erratum_id: 'BASE_MARK', evidence_summary: 'Active' }], retired);
  }, key);

  delete process.env.DAD_REHEARSAL_DIR;
  const withRetired = loadDemo();
  assert.deepEqual(withRetired.map((r) => r.erratum_id), ['BASE_MARK', 'RETIRED_MARK']);
  assert.equal(loadDemo(), withRetired);
  assert.equal(reads, 1);

  process.env.DAD_REHEARSAL_DIR = 'rehearsal-toggle-test';
  const withoutRetired = loadDemo();
  assert.deepEqual(withoutRetired.map((r) => r.erratum_id), ['BASE_MARK']);
  assert.equal(loadDemo(), withoutRetired);
  assert.equal(reads, 2);

  delete process.env.DAD_REHEARSAL_DIR;
  assert.equal(loadDemo(), withRetired);
  assert.equal(reads, 2);
});

test('keep() caches an empty list after one read and retries cleanly after a thrown read', () => {
  let emptyReads = 0;
  const loadEmpty = keep(() => {
    emptyReads += 1;
    return [];
  });
  const firstEmpty = loadEmpty();
  assert.deepEqual(firstEmpty, []);
  assert.equal(loadEmpty(), firstEmpty);
  assert.equal(emptyReads, 1);
  assert.equal(Object.isFrozen(firstEmpty), true);

  let attempts = 0;
  const loadFlaky = keep(() => {
    attempts += 1;
    if (attempts === 1) throw new Error('transient read error');
    return [{ erratum_id: 'OK_1' }];
  });
  assert.throws(() => loadFlaky(), /transient read error/);
  const ok = loadFlaky();
  assert.deepEqual(ok, [{ erratum_id: 'OK_1' }]);
  assert.equal(loadFlaky(), ok);
  assert.equal(attempts, 2);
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
