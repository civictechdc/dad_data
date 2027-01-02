// Rules of a past election with what replaced them, and the comparisons that must keep like with like. No network.

import assert from 'node:assert/strict';
import test from 'node:test';
import { isSameKindOfElection, kindOfElection } from './election-kind.js';
import { byChecks } from './finding-rules.js';
import { paperlessThenAndNow } from './question-pages.js';
import { ruleChangesPanel, rulesChangedBetween, rulesElection } from './rule-changes.js';
import { rulesOfState, type RuleHistory } from './state-rules.js';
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
  const lawEvents = [event('a', 'notice_and_cure', '2026-01-01', 'mail_cure')];
  assert.match(sinceOf(history({ lawPanelByStateYear: panel, lawEvents }), 'Fixing a mail ballot problem')!, /^Changed by the 2026 election: .*until 6 days after Election Day/);
  assert.equal(sinceOf(history({ lawPanelByStateYear: panel, lawEvents }), 'Fixing a mail ballot problem', '2026-10-01'), undefined);
  assert.equal(sinceOf(history({ lawPanelByStateYear: panel }), 'Fixing a mail ballot problem'), undefined, 'business days fall differently each year');
  const ericTimeline = [{ state_abbr: 'NH', join_date: '2025-06-01' }];
  assert.equal(sinceOf(history({ ericTimeline }), 'Shares voter lists through ERIC'), 'Joined since then');
  assert.equal(sinceOf(history({ ericTimeline: [{ state_abbr: 'NH', join_date: '2020-01-01', exit_effective_date: '2025-02-01' }] }), 'Shares voter lists through ERIC'), 'Left since then');
});

test('the deadline for mail ballots says how late they may arrive, and that it changed', () => {
  const panel = new Map([['2024:NH', { ...law, tpm_mail_receipt_deadline: 'postmark_grace', tpm_mail_receipt_deadline_days: 4 }]]);
  const rules = rulesOfState(history({ lawPanelByStateYear: panel, lawEvents: [event('a', 'election_day', '2026-03-20', 'mail_receipt_deadline')] }), 'NH', 2024, '2026-12-29');
  assert.deepEqual(rules.find((r) => r.label === 'Mail ballot deadline'), {
    label: 'Mail ballot deadline',
    value: 'Can arrive up to 4 days after Election Day if mailed on time',
    source: 'State voting rules',
    since: 'Changed March 20, 2026: Must arrive by Election Day',
  });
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

test('the newest election with rules is one that has been held', () => {
  assert.equal(rulesElection([2022, 2024, 2026], '2026-11-02'), 2024);
  assert.equal(rulesElection([2022, 2024, 2026], '2026-11-03'), 2026);
});

test('a rule counts as changed between two elections only where it reads differently', () => {
  const row = (State_Abbr: string, Year: number, more: object) => ({ State_Abbr, Year, tpm_mail_cure: 'notice_and_cure', vv_audit_statute_required_flag: true, vv_rla_authorized_or_required_flag: false, ...more });
  const rows = [
    row('OH', 2024, { tpm_mail_receipt_deadline: 'postmark_grace', tpm_mail_receipt_deadline_days: 4, tpm_voter_identification: 'strict_photo' }),
    row('OH', 2026, { tpm_mail_receipt_deadline: 'election_day', tpm_voter_identification: 'strict_photo' }),
    // Five business days, which Veterans Day makes longer in some years. No law changed.
    row('HI', 2024, { tpm_mail_cure_days: 8 }),
    row('HI', 2026, { tpm_mail_cure_days: 7 }),
    row('CA', 2024, { tpm_mail_cure_days: 26 }),
    row('CA', 2026, { tpm_mail_cure_days: 22 }),
    row('AL', 2024, { vv_audit_statute_required_flag: false }),
    row('AL', 2026, {}),
    // Not recorded in one year is a gap in the table, not a change.
    row('TX', 2024, {}),
    row('TX', 2026, { tpm_drop_boxes: 'prohibited' }),
  ];
  const events = [
    { State_Abbr: 'OH', policy: 'mail_receipt_deadline', value: 'election_day', effective_date: '2026-03-20', is_temporary: false },
    { State_Abbr: 'OH', policy: 'voter_id', value: 'strict_photo', effective_date: '2026-11-03', is_temporary: false },
    { State_Abbr: 'CA', policy: 'mail_cure', value: 'notice_and_cure', effective_date: '2026-01-01', is_temporary: false },
  ];
  const changes = rulesChangedBetween(rows, events, 2024, 2026);
  assert.deepEqual(changes.map((c) => [c.abbr, c.rule, c.before, c.after, c.since]), [
    ['AL', 'Checking results after the election', 'State law did not require an audit', 'State law requires an audit', null],
    ['CA', 'Fixing a mail ballot problem', 'Voters are told and can fix it, until 26 days after Election Day', 'Voters are told and can fix it, until 22 days after Election Day', '2026-01-01'],
    ['OH', 'Mail ballot deadline', 'Can arrive up to 4 days after Election Day if mailed on time', 'Must arrive by Election Day', '2026-03-20'],
  ]);
  const panel = ruleChangesPanel(changes, 2024, 2026, (abbr) => ({ name: abbr, to: `/places/${abbr.toLowerCase()}` }));
  assert.deepEqual(panel.table!.rows.map((r) => r[4]!.text), ['No date on our list', 'January 1, 2026', 'March 20, 2026']);
  assert.match(panel.text, /3 rules had changed\.$/);
});
