import assert from 'node:assert/strict';
import test from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { checksWords, notListedWords } from './checks-words.js';
import { ChecksAgree } from './client/components/UiPrimitives.js';
import { byChecks } from './server/finding-rules.js';
import { fixRuleSentence, notAskedYet } from './server/place-notes.js';
import { toCardSummary } from './server/views.js';
import type { FindingDetail } from './server/types.js';

test('checksWords and notListedWords handle zero-data checks and singular/plural counts', () => {
  assert.equal(checksWords({ checksAgree: 0, checksTotal: 0, checksNoData: 0 }), 'no check has data');
  assert.equal(checksWords({ checksAgree: 0, checksTotal: 1, checksNoData: 1 }), 'no check has data');
  assert.equal(checksWords({ checksAgree: 0, checksTotal: 2, checksNoData: 2 }), 'no check has data');
  assert.equal(checksWords({ checksAgree: 1, checksTotal: 1, checksNoData: 0 }), '1 of 1 check agrees');
  assert.equal(checksWords({ checksAgree: 0, checksTotal: 1, checksNoData: 0 }), '0 of 1 check agrees');
  assert.equal(checksWords({ checksAgree: 0, checksTotal: 2, checksNoData: 1 }), '0 of 1 check agrees, 1 has no data');
  assert.equal(checksWords({ checksAgree: 1, checksTotal: 2, checksNoData: 1 }), '1 check agrees, 1 has no data');
  assert.equal(checksWords({ checksAgree: 4, checksTotal: 5, checksNoData: 1 }), '4 checks agree, 1 has no data');
  assert.equal(checksWords({ checksAgree: 3, checksTotal: 5, checksNoData: 1 }), '3 of 4 checks agree, 1 has no data');
  assert.equal(checksWords({ checksAgree: 4, checksTotal: 5, checksNoData: 0 }), '4 of 5 checks agree');

  assert.equal(notListedWords({ checksAgree: 0, checksTotal: 1, checksNoData: 1 }), 'Not on our findings list: no check has enough data');
  assert.equal(notListedWords({ checksAgree: 0, checksTotal: 3, checksNoData: 3 }), 'Not on our findings list: no check has enough data');
  assert.equal(notListedWords({ checksAgree: 1, checksTotal: 1, checksNoData: 0 }), 'Not on our findings list: only 1 check');
  assert.equal(notListedWords({ checksAgree: 0, checksTotal: 1, checksNoData: 0 }), 'Not on our findings list: only 1 check');
  assert.equal(notListedWords({ checksAgree: 1, checksTotal: 3, checksNoData: 0 }), 'Not on our findings list: only 1 of 3 checks agree');
});

test('byChecks guards checksTotal === 0 so NaN never corrupts sort order', () => {
  const row = (id: string, checksAgree: number, checksTotal: number, statesNamed: string[]) =>
    ({ id, checksAgree, checksTotal, zScore: null, statesNamed }) as unknown as FindingDetail;
  const sorted = [
    row('zero-a', 0, 0, ['TX']),
    row('zero-b', 0, 0, ['TX', 'CA']),
    row('one-of-two', 1, 2, ['TX']),
    row('zero-of-one', 0, 1, ['TX', 'NY', 'FL']),
  ].sort(byChecks);
  assert.deepEqual(sorted.map((r) => r.id), ['one-of-two', 'zero-of-one', 'zero-b', 'zero-a']);
});

test('notAskedYet fails closed unless explicitly allowlisted, and fixRuleSentence uses canonical fields only', () => {
  assert.equal(notAskedYet('48157').length, 1);
  assert.equal(notAskedYet('99999').length, 1);
  assert.deepEqual(notAskedYet('48157', new Set(['48157'])), []);
  assert.match(notAskedYet('06081', new Set(['48157']))[0]!, /We haven't asked its election office/);

  assert.equal(
    fixRuleSentence('Texas', 2024, 'notice_and_cure', 6),
    'In 2024, Texas had a statewide rule for telling voters about a ballot problem and giving them 6 days to fix it.',
  );
  assert.equal(
    fixRuleSentence('North Carolina', 2024, 'cure_mismatch_only', 9),
    "In 2024, North Carolina had a statewide rule for telling voters about a signature that didn't match and giving them 9 days to fix it.",
  );
  assert.match(fixRuleSentence('Alabama', 2024, 'no_notice', null), /no statewide rule/);
});

test('toCardSummary preserves listed flag and ChecksAgree respects dark prop when unlisted', () => {
  const detail = {
    id: 'unlisted-1',
    kind: 'pattern',
    kindLabel: 'Pattern',
    questionSlug: 'records',
    questionTitle: 'Records',
    topicSlug: 'records',
    topicName: 'Records',
    title: 'Sample',
    plainSentence: 'Sample sentence.',
    placeName: 'All states',
    stateAbbr: null,
    countyFips: null,
    year: 2024,
    checksAgree: 0,
    checksTotal: 1,
    checksNoData: 1,
    outsideAgree: 0,
    listed: false,
    statesNamed: ['TX'],
    status: 'typical',
    statusLabel: 'Typical',
    headlineNumber: '10%',
    technicalStat: 'n=10',
  } as unknown as FindingDetail;

  const summary = toCardSummary(detail);
  assert.equal(summary.listed, false);
  const darkHtml = renderToStaticMarkup(React.createElement(ChecksAgree, { finding: summary, dark: true }));
  const lightHtml = renderToStaticMarkup(React.createElement(ChecksAgree, { finding: summary, dark: false }));
  assert.match(darkHtml, /text-\[var\(--on-night-muted\)\]/);
  assert.match(darkHtml, /no check has enough data/);
  assert.match(lightHtml, /text-\[var\(--ink-soft\)\]/);
});
