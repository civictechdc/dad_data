// Rules of a past election with what replaced them, and the comparisons that must keep like with like. No network.

import assert from 'node:assert/strict';
import test from 'node:test';
import { isSameKindOfElection, kindOfElection } from './election-kind.js';
import { byChecks } from './finding-rules.js';
import { paperlessThenAndNow } from './question-pages.js';
import { rulesOfState, type RuleHistory } from './state-rules.js';
import { surveyToCome } from './survey-to-come.js';
import type { FindingDetail } from './types.js';

const law = { tpm_voter_identification: 'non_strict_photo', tpm_mail_cure: 'notice_and_cure', tpm_mail_cure_days: 3, tpm_mail_eligibility: 'no_excuse' };
const event = (event_id: string, value: string, effective_date: string, policy = 'voter_id', State_Abbr = 'NH') => ({ event_id, State_Abbr, policy, value, effective_date });

const history = (more: Partial<RuleHistory> = {}): RuleHistory => ({
  lawEvents: [],
  endedRules: new Map(),
  lawPanelByStateYear: new Map([['2024:NH', law]]),
  ericTimeline: [],
  ...more,
});
const sinceOf = (h: RuleHistory, label: string, today = '2026-12-29') => rulesOfState(h, 'NH', 2024, today).find((r) => r.label === label)!.since;

test('a rule that changed after the election says when, and what it is now', () => {
  assert.match(sinceOf(history({ lawEvents: [event('a', 'strict_photo', '2025-05-05')] }), 'Voter ID rule')!, /^Changed May 5, 2025: /);
  assert.equal(sinceOf(history(), 'Voter ID rule'), undefined);
});

test('a rule replaces nothing where it is on hold, has not started, came before, reads the same or belongs elsewhere', () => {
  const cases: Array<[string, Partial<RuleHistory>]> = [
    ['on hold', { lawEvents: [event('a', 'strict_photo', '2025-05-05')], endedRules: new Map([['a', 'Put on hold by a court']]) }],
    ['not started', { lawEvents: [event('a', 'strict_photo', '2027-01-01')] }],
    ['before the election', { lawEvents: [event('a', 'strict_photo', '2024-06-01')] }],
    ['on Election Day', { lawEvents: [event('a', 'strict_photo', '2024-11-05')] }],
    ['the same rule', { lawEvents: [event('a', 'non_strict_photo', '2025-05-05')] }],
    ['another state', { lawEvents: [event('a', 'strict_photo', '2025-05-05', 'voter_id', 'VT')] }],
    ['another rule', { lawEvents: [event('a', 'strict_photo', '2025-05-05', 'drop_boxes')] }],
  ];
  for (const [why, more] of cases) assert.equal(sinceOf(history(more), 'Voter ID rule'), undefined, why);
});

test('the days to fix a ballot and ERIC membership say what changed, and a later table that has not happened yet does not', () => {
  const panel = new Map([['2024:NH', law], ['2026:NH', { ...law, tpm_mail_cure_days: 6 }]]);
  assert.match(sinceOf(history({ lawPanelByStateYear: panel }), 'Fixing a mail ballot problem')!, /^Changed by the 2026 election: .*until 6 days after Election Day/);
  assert.equal(sinceOf(history({ lawPanelByStateYear: panel }), 'Fixing a mail ballot problem', '2026-10-01'), undefined);
  const ericTimeline = [{ state_abbr: 'NH', join_date: '2025-06-01' }];
  assert.equal(sinceOf(history({ ericTimeline }), 'Shares voter lists through ERIC'), 'Joined since then');
  assert.equal(sinceOf(history({ ericTimeline: [{ state_abbr: 'NH', join_date: '2020-01-01', exit_effective_date: '2025-02-01' }] }), 'Shares voter lists through ERIC'), 'Left since then');
});

test('a presidential year is only ever compared with presidential years', () => {
  assert.deepEqual([2024, 2022, 2008, 2010].map(kindOfElection), ['presidential', 'midterm', 'presidential', 'midterm']);
  assert.ok(isSameKindOfElection(2024, 2020) && !isSameKindOfElection(2024, 2022));
});

test('on a tie, the finding with a second source comes first, then the one further from similar counties', () => {
  const f = (id: string, outsideAgree: number, zScore: number) => ({ id, kind: 'place', checksAgree: 4, checksTotal: 5, outsideAgree, zScore, statesNamed: ['NC'] }) as unknown as FindingDetail;
  assert.deepEqual([f('far', 0, 9), f('near', 1, 2.3), f('further', 1, 2.5)].sort(byChecks).map((x) => x.id), ['further', 'near', 'far']);
});

test('paperless machines are compared over time only where two years have a share', () => {
  const states = new Map(['LA', 'TX', 'PR'].map((abbr) => [abbr, { abbr, isTerritory: abbr === 'PR' }] as const));
  const row = (using: number | null, all: number) => ({ eavs_paperless_dre_jurisdictions: using, eavs_jurisdiction_count: all });
  const store = (rows: Array<[string, Record<string, unknown>]>) =>
    ({ statesByAbbr: states, mart5ByStateYear: new Map(rows), availableYears: [2024, 2022, 2020, 2018, 2016], equipmentYear: 2024 }) as unknown as Parameters<typeof paperlessThenAndNow>[0];
  // Texas left 2024 blank, so it is in neither count that year. A territory never counts.
  const both = store([['2016:LA', row(64, 64)], ['2016:TX', row(0, 254)], ['2024:LA', row(16, 64)], ['2024:TX', row(null, 254)], ['2024:PR', row(1, 1)]]);
  assert.equal(paperlessThenAndNow(both), 'Of the offices that answered the federal survey, 20 in 100 had such machines in 2016 and 25 in 100 in 2024.');
  assert.equal(paperlessThenAndNow(store([['2024:LA', row(16, 64)]])), '');
  assert.equal(paperlessThenAndNow(store([])), '');
});

test('an election is named as not out yet from the day after it until its numbers are here', () => {
  assert.equal(surveyToCome(2024, '2026-11-03'), null);
  const winter = surveyToCome(2024, '2026-11-04')!;
  assert.equal(winter.year, 2026);
  assert.equal(winter.text, 'Looking for the 2026 election? The federal survey’s numbers aren’t out yet. Its report is due by June 30, 2027.');
  assert.deepEqual(winter.sources.map((s) => s.label), ['The law that sets the date', 'The survey’s schedule for 2026']);
  assert.equal(
    surveyToCome(2024, '2027-07-01')!.text,
    'Looking for the 2026 election? The federal survey’s report was due by June 30, 2027. Its numbers aren’t in our tables yet.',
  );
  // With the numbers of 2026 in our tables, the next election is 2028. We have no schedule for it.
  assert.equal(surveyToCome(2026, '2027-07-01'), null);
  assert.deepEqual(surveyToCome(2026, '2028-11-08')!.sources.map((s) => s.label), ['The law that sets the date']);
});
