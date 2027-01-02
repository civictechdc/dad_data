import assert from 'node:assert/strict';
import test from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { checksWords, notListedWords } from './checks-words.js';
import { ChecksAgree } from './client/components/UiPrimitives.js';
import { FindingDetailPage } from './client/pages/FindingDetailPage.js';
import { byChecks } from './server/finding-rules.js';
import { fixRuleSentence, notAskedYet } from './server/place-notes.js';
import { toCardSummary } from './server/views.js';
import type { FindingDetail } from './server/types.js';

test('checksWords and notListedWords handle zero-data comparisons and singular/plural counts', () => {
  const counts = (kind: 'place' | 'pattern', checksAgree: number, checksTotal: number, checksNoData: number) => ({ kind, checksAgree, checksTotal, checksNoData });
  for (const none of [counts('place', 0, 0, 0), counts('pattern', 0, 1, 1), counts('place', 0, 2, 2)]) {
    assert.equal(checksWords(none), 'Nothing compared');
    assert.equal(notListedWords(none), 'Not on our findings list: nothing compared');
  }
  assert.equal(checksWords(counts('place', 1, 1, 0)), 'Stands out in 1 of 1 comparison');
  assert.equal(checksWords(counts('place', 0, 2, 1)), 'Stands out in 0 of 1 comparison, 1 not compared');
  assert.equal(checksWords(counts('place', 4, 5, 1)), 'Stands out in 4 of 4 comparisons, 1 not compared');
  assert.equal(checksWords(counts('place', 3, 5, 1)), 'Stands out in 3 of 4 comparisons, 1 not compared');
  assert.equal(checksWords(counts('place', 4, 5, 0)), 'Stands out in 4 of 5 comparisons');
  assert.equal(checksWords(counts('pattern', 2, 2, 0)), 'Holds up in 2 of 2 comparisons');

  assert.equal(notListedWords(counts('pattern', 1, 1, 0)), 'Not on our findings list: only 1 comparison', 'one of one never reads as a perfect score');
  assert.equal(notListedWords(counts('pattern', 1, 2, 0)), 'Not on our findings list: holds up in only 1 of 2 comparisons');
  assert.equal(notListedWords(counts('place', 1, 3, 0)), 'Not on our findings list: stands out in only 1 of 3 comparisons');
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
    'In 2024, Texas had a statewide rule for telling voters about a ballot problem. They had until 6 days after Election Day to fix it.',
  );
  assert.equal(
    fixRuleSentence('North Carolina', 2024, 'cure_mismatch_only', 9),
    "In 2024, North Carolina had a statewide rule for telling voters about a signature that didn't match. They had until 9 days after Election Day to fix it.",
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
  assert.match(darkHtml, /nothing compared/);
  assert.match(lightHtml, /text-\[var\(--ink-soft\)\]/);

  const withNoData = {
    ...detail,
    id: 'mail-48157-2024',
    kind: 'place' as const,
    listed: true,
    subtitle: 'Sample subtitle.',
    secondSource: null,
    measureKey: 'mail_rejection_rate',
    measureLabel: 'Mail ballots rejected',
    measureUnit: 'percent' as const,
    value: 0.05,
    peerMedian: 0.01,
    peerP25: 0.005,
    peerP75: 0.02,
    peerGroupLabel: 'similar counties',
    peerCount: 40,
    wilsonCI: null,
    zScore: 3,
    numerator: 100,
    denominator: 2000,
    reportingScore: 0.95,
    checksAgree: 1,
    checksTotal: 2,
    checksNoData: 1,
    series: [],
    basis: [],
    context: [],
    unknowns: [],
    action: { heading: 'What can I do?', body: 'Check with your office.', links: [] },
    glossary: [],
    nextLinks: [],
    checks: [
      { id: 'same-state', source: 'Same state', verdict: 'agrees' as const, plainSummary: 'Higher.', technicalDetail: 'x' },
      { id: 'state-records', source: 'State files', verdict: 'no_data' as const, plainSummary: 'No separate state file.', technicalDetail: 'y' },
    ],
  } as unknown as FindingDetail;
  const pageHtml = renderToStaticMarkup(
    React.createElement(
      MemoryRouter,
      { initialEntries: ['/findings/mail-48157-2024'] },
      React.createElement(
        Routes,
        null,
        React.createElement(Route, {
          path: '/findings/:id',
          element: React.createElement<{ initialData?: FindingDetail | null }>(FindingDetailPage, { initialData: withNoData }),
        }),
      ),
    ),
  );
  assert.match(pageHtml, />Not compared</);
  assert.match(pageHtml, /We couldn(?:&#x27;|')t compare one of them\./);
  assert.match(pageHtml, /Stands out in 1 of 1 comparison, 1 not compared/);
  assert.doesNotMatch(pageHtml, /Too little data|too little data/);
});
