import assert from 'node:assert/strict';
import test from 'node:test';
import { checkTestWords, finiteNumber, type CheckTest } from './check-test.js';

test('finiteNumber rejects empty, whitespace, and non-finite strings while preserving 0 and negatives', () => {
  assert.equal(finiteNumber(undefined), null);
  assert.equal(finiteNumber(''), null);
  assert.equal(finiteNumber('   '), null);
  assert.equal(finiteNumber('NaN'), null);
  assert.equal(finiteNumber('Infinity'), null);
  assert.equal(finiteNumber('0'), 0);
  assert.equal(finiteNumber('-3'), -3);
  assert.equal(finiteNumber('0.7383'), 0.7383);
});

test('checkTestWords returns null for missing, zero, or negative planted/caught counts', () => {
  assert.equal(checkTestWords(null), null);
  assert.equal(checkTestWords(undefined), null);
  assert.equal(checkTestWords({ planted: '0', caught: '0' }), null);
  assert.equal(checkTestWords({ planted: '-5', caught: '3' }), null);
  assert.equal(checkTestWords({ planted: '50', caught: '-1' }), null);
  assert.equal(checkTestWords({ planted: '50', caught: '' }), null);
});

test('checkTestWords handles caught: 0, legacy 3-column rows, and whitespace-only dates', () => {
  assert.equal(
    checkTestWords({ date: '2026-12-26', planted: '50', caught: '39' }),
    'To test our checks, we put 50 made-up mistakes into a copy of the survey on December 26, 2026. The checks caught 39.',
  );
  assert.equal(
    checkTestWords({ date: '   ', planted: '50', caught: '0' }),
    'To test our checks, we put 50 made-up mistakes into a copy of the survey. The checks caught 0.',
  );
  assert.equal(
    checkTestWords({ date: '', planted: '50', caught: '0', voter_weighted_recall: '0' }),
    'To test our checks, we put 50 made-up mistakes into a copy of the survey. The checks caught 0 (0.0% of the mistakes, covering 0.0% of the registered voters at those offices).',
  );
});

test('checkTestWords pairs unweighted and voter-weighted recall before realistic policy changes and handles singular/zero shocks', () => {
  const full: CheckTest = {
    date: '2027-01-01',
    planted: '60',
    caught: '45',
    unweighted_recall: '0.75',
    voter_weighted_recall: '0.7383',
    small_recall: '0.7368',
    medium_recall: '0.75',
    large_recall: '0.7619',
    shock_cases: '6',
    shock_false_positives: '0',
    shock_fp_rate: '0',
    rules_checked: '37',
    rule_tables: '28',
    seed: '20270101',
    git_sha: '4c94125f',
    corpus_mode: 'real_eavs_survey',
  };
  assert.equal(
    checkTestWords(full),
    "To test our checks, we put 60 made-up mistakes into a copy of the survey on January 1, 2027. The checks caught 45 (75.0% of the mistakes, covering 73.8% of the registered voters at those offices). We also made up 6 changes that can really happen, such as a state's switch to voting by mail. The checks took none of them for mistakes.",
  );

  assert.equal(
    checkTestWords({
      planted: '60',
      caught: '47',
      voter_weighted_recall: '0.8420',
      shock_cases: '1',
      shock_false_positives: '1',
    }),
    "To test our checks, we put 60 made-up mistakes into a copy of the survey. The checks caught 47 (78.3% of the mistakes, covering 84.2% of the registered voters at those offices). We also made up 1 change that can really happen, such as a state's switch to voting by mail. The checks took 1 of them for a mistake.",
  );
});

test('checkTestWords ignores negative recall or negative/zero shock inputs cleanly', () => {
  assert.equal(
    checkTestWords({
      planted: '60',
      caught: '45',
      voter_weighted_recall: '-0.1',
      shock_cases: '-2',
      shock_false_positives: '1',
    }),
    'To test our checks, we put 60 made-up mistakes into a copy of the survey. The checks caught 45.',
  );
  assert.equal(
    checkTestWords({
      planted: '60',
      caught: '45',
      shock_cases: '6',
      shock_false_positives: '-1',
    }),
    'To test our checks, we put 60 made-up mistakes into a copy of the survey. The checks caught 45.',
  );
  assert.equal(
    checkTestWords({
      planted: '60',
      caught: '45',
      shock_cases: '0',
      shock_false_positives: '0',
    }),
    'To test our checks, we put 60 made-up mistakes into a copy of the survey. The checks caught 45.',
  );
});
