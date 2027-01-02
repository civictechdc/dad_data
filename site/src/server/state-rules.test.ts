// Rules of a past election with what replaced them, and the comparisons that must keep like with like. No network.

import assert from 'node:assert/strict';
import test from 'node:test';
import { formatPolicyRuleValue } from './analytics.js';
import { isSameKindOfElection, kindOfElection } from './election-kind.js';
import { byChecks } from './finding-rules.js';
import { indexLaws, lawBehind } from './law-in-force.js';
import { paperlessThenAndNow } from './question-pages.js';
import { readLastDaysToFix, rulesOfState, type RuleHistory } from './state-rules.js';
import { surveyToCome, yearToCome } from './survey-to-come.js';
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

test('a rule names the law that was behind it on that Election Day, and none where the law says something else', () => {
  const from = (event_id: string, value: string, effective_date: string, more = {}) => ({
    ...event(event_id, value, effective_date), source_name: `Law ${event_id}`, source_url: `https://law.example/${event_id}`, ...more,
  });
  const lawOf = (...events: Array<Record<string, unknown>>) =>
    rulesOfState(history({ lawsByRule: indexLaws(events) }), 'NH', 2024, '2026-12-29').find((r) => r.label === 'Voter ID rule')!.law?.name;
  const old = from('old', 'non_strict_photo', '2016-01-01', { effective_precision: 'on_or_before' });
  assert.deepEqual(
    rulesOfState(history({ lawsByRule: indexLaws([old]) }), 'NH', 2024, '2026-12-29').find((r) => r.label === 'Voter ID rule')!.law,
    { name: 'Law old', url: 'https://law.example/old' },
  );
  const cases: Array<[string, string | undefined, Array<Record<string, unknown>>]> = [
    ['the newest law with the same rule', 'Law new', [old, from('new', 'non_strict_photo', '2022-07-01')]],
    ['a law from Election Day on', 'Law new', [old, from('new', 'non_strict_photo', '2024-11-05')]],
    ['a law that came later', 'Law old', [old, from('new', 'strict_photo', '2024-11-06')]],
    ['an order that had ended', 'Law old', [old, from('new', 'strict_photo', '2020-07-01', { end_date: '2024-11-05' })]],
    ['an order that ended the day after', 'Law new', [old, from('new', 'non_strict_photo', '2020-07-01', { end_date: '2024-11-06' })]],
    ['an order with a malformed end_date fails closed', 'Law old', [old, from('new', 'non_strict_photo', '2020-07-01', { end_date: '2024' })]],
    ['the newest law says something else', undefined, [old, from('new', 'strict_photo', '2022-07-01')]],
    ['two laws of one day', 'Law b', [old, from('a', 'strict_photo', '2022-07-01'), from('b', 'non_strict_photo', '2022-07-01')]],
    ['another state or rule', undefined, [{ ...old, State_Abbr: 'VT' }, { ...old, policy: 'drop_boxes' }]],
    ['no date', undefined, [{ ...old, effective_date: '2016' }]],
  ];
  for (const [why, name, events] of cases) assert.equal(lawOf(...events), name, why);
  const unsafe = history({ lawsByRule: indexLaws([{ ...old, source_url: 'javascript:alert(1)' }]) });
  assert.deepEqual(rulesOfState(unsafe, 'NH', 2024).find((r) => r.label === 'Voter ID rule')!.law, { name: 'Law old', url: '' });
});

test('lawBehind prefers an active same-day temporary overlay (NJ 2020), guards malformed end_date, and normalizes lowercase abbr', () => {
  const permanent = {
    event_id: 'nj-c71', State_Abbr: 'NJ', policy: 'mail_receipt_deadline', value: 'postmark_grace',
    effective_date: '2020-08-28', is_temporary: false, source_name: 'P.L.2020, c.71', source_url: 'https://law.example/c71',
  };
  const temporary = {
    event_id: 'nj-c72', State_Abbr: 'NJ', policy: 'mail_receipt_deadline', value: 'postmark_grace',
    effective_date: '2020-08-28', end_date: '2020-11-11', is_temporary: true, source_name: 'P.L.2020, c.72', source_url: 'https://law.example/c72',
  };
  const panel = new Map([
    ['2020:NJ', { ...law, tpm_mail_receipt_deadline: 'postmark_grace', tpm_mail_receipt_deadline_days: 7 }],
    ['2022:NJ', { ...law, tpm_mail_receipt_deadline: 'postmark_grace', tpm_mail_receipt_deadline_days: 6 }],
  ]);
  for (const events of [[permanent, temporary], [temporary, permanent]]) {
    const lawsByRule = indexLaws(events);
    // Lowercase 'nj' resolves cleanly in both lawBehind and rulesOfState, picking temporary P.L.2020, c.72 on 2020 Election Day.
    assert.deepEqual(lawBehind(lawsByRule, 'nj', 2020, 'mail_receipt_deadline', 'postmark_grace'), {
      name: 'P.L.2020, c.72',
      url: 'https://law.example/c72',
    });
    assert.equal(
      rulesOfState(history({ lawPanelByStateYear: panel, lawsByRule }), 'nj', 2020, '2026-12-29')
        .find((r) => r.label === 'Mail ballot deadline')?.law?.name,
      'P.L.2020, c.72',
    );
    // After the temporary overlay ended on 2020-11-11, 2022 falls back to permanent P.L.2020, c.71.
    assert.equal(lawBehind(lawsByRule, 'nj', 2022, 'mail_receipt_deadline', 'postmark_grace')?.name, 'P.L.2020, c.71');
  }
  // Non-empty malformed end_date fails closed (matching rule-changes.ts & state-rules.ts).
  const malformedEnd = indexLaws([{ ...permanent, end_date: '2024-Q4' }]);
  assert.equal(lawBehind(malformedEnd, 'nj', 2024, 'mail_receipt_deadline', 'postmark_grace'), undefined);
});

test('source table links emit only when catalog.tableMap includes each alias, and fall back to plain text when omitted', () => {
  const fullCatalog = {
    tableMap: new Map<string, unknown>([
      ['law-in-force-elections', {}],
      ['verified-voting-audit-recount-laws', {}],
      ['policy-survey', {}],
    ]),
  };
  const lastDaysToFix = new Map([['2024:NH', '2024-11-10']]);
  const withTables = rulesOfState(history({ lastDaysToFix, catalog: fullCatalog }), 'NH', 2024, '2026-12-29');
  assert.equal(withTables.find((r) => r.label === 'Voter ID rule')?.table, 'law-in-force-elections');
  assert.equal(withTables.find((r) => r.label === 'Last day to fix a mail ballot')?.table, 'policy-survey');
  assert.equal(withTables.find((r) => r.label === 'Checking results after the election')?.table, 'verified-voting-audit-recount-laws');
  assert.equal(withTables.find((r) => r.label === 'Shares voter lists through ERIC')?.table, undefined);

  const partial = rulesOfState(
    history({ lastDaysToFix, catalog: { tableMap: new Map([['verified-voting-audit-recount-laws', {}]]) } }),
    'NH',
    2024,
    '2026-12-29',
  );
  assert.equal(partial.find((r) => r.label === 'Voter ID rule')?.table, undefined);
  assert.equal(partial.find((r) => r.label === 'Last day to fix a mail ballot')?.table, undefined);
  assert.equal(partial.find((r) => r.label === 'Checking results after the election')?.table, 'verified-voting-audit-recount-laws');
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
  const catalog = { tableMap: new Map<string, unknown>([['law-in-force-elections', {}]]) };
  const rules = rulesOfState(history({ lawPanelByStateYear: panel, lawEvents: [event('a', 'election_day', '2026-03-20', 'mail_receipt_deadline')], catalog }), 'NH', 2024, '2026-12-29');
  assert.deepEqual(rules.find((r) => r.label === 'Mail ballot deadline'), {
    label: 'Mail ballot deadline',
    value: 'Can arrive up to 4 days after Election Day if mailed on time',
    source: 'Times, Places and Manner, a list of state voting laws',
    table: 'law-in-force-elections',
    since: 'Changed March 20, 2026: Must arrive by Election Day',
  });
});

test('days-only changes to mail ballot deadline and cure window ignore ended, enjoined, or mismatched events', () => {
  const dc2022 = { ...law, tpm_mail_receipt_deadline: 'postmark_grace', tpm_mail_receipt_deadline_days: 7 };
  const dc2024 = { ...law, tpm_mail_receipt_deadline: 'postmark_grace', tpm_mail_receipt_deadline_days: 10 };
  const panel = new Map([['2022:DC', dc2022], ['2024:DC', dc2024]]);
  const activeEvent = event('dc-1', 'postmark_grace', '2023-07-01', 'mail_receipt_deadline', 'DC');
  assert.equal(
    rulesOfState(history({ lawPanelByStateYear: panel, lawEvents: [activeEvent] }), 'DC', 2022, '2026-12-29').find((r) => r.label === 'Mail ballot deadline')?.since,
    'Changed by the 2024 election: Can arrive up to 10 days after Election Day if mailed on time',
  );
  // Ended before Election Day 2024, listed in endedRules, or mismatched value -> no since note
  const blockedCases: Array<[string, Partial<RuleHistory>]> = [
    ['ended before Election Day', { lawPanelByStateYear: panel, lawEvents: [{ ...activeEvent, end_date: '2024-06-01', ends_kind: 'enjoined' }] }],
    ['ended on Election Day', { lawPanelByStateYear: panel, lawEvents: [{ ...activeEvent, end_date: '2024-11-05', ends_kind: 'expired' }] }],
    ['in endedRules', { lawPanelByStateYear: panel, lawEvents: [activeEvent], endedRules: new Map([['dc-1', 'Blocked by a court']]) }],
    [
      'mismatched value in window (with later same-value event so changedSince defers)',
      {
        lawPanelByStateYear: panel,
        lawEvents: [
          event('dc-2', 'election_day', '2023-07-01', 'mail_receipt_deadline', 'DC'),
          event('dc-3', 'postmark_grace', '2025-01-01', 'mail_receipt_deadline', 'DC'),
        ],
      },
    ],
    ['malformed effective_date', { lawPanelByStateYear: panel, lawEvents: [event('dc-4', 'postmark_grace', '2024-11', 'mail_receipt_deadline', 'DC')] }],
  ];
  for (const [why, more] of blockedCases) {
    assert.equal(
      rulesOfState(history(more), 'DC', 2022, '2026-12-29').find((r) => r.label === 'Mail ballot deadline')?.since,
      undefined,
      why,
    );
  }
  // Mail cure days-only change also ignores events stayed/ended before Election Day
  const curePanel = new Map([['2024:NH', law], ['2026:NH', { ...law, tpm_mail_cure_days: 6 }]]);
  const endedCure = { ...event('c-1', 'notice_and_cure', '2026-01-01', 'mail_cure'), end_date: '2026-08-01', ends_kind: 'stayed' };
  assert.equal(sinceOf(history({ lawPanelByStateYear: curePanel, lawEvents: [endedCure] }), 'Fixing a mail ballot problem'), undefined);
});

test('0-day Election Day cure deadlines format explicitly and are not dropped as falsy when tightened', () => {
  assert.equal(formatPolicyRuleValue('notice_and_cure', 0, 'mail_cure'), 'Voters are told and can fix it, by Election Day');
  assert.equal(formatPolicyRuleValue('notice_and_cure', '0', 'mail_cure'), 'Voters are told and can fix it, by Election Day');
  assert.equal(formatPolicyRuleValue('notice_and_cure', null, 'mail_cure'), 'Voters are told and can fix it');
  assert.equal(formatPolicyRuleValue('notice_and_cure', 3, 'mail_cure'), 'Voters are told and can fix it, until 3 days after Election Day');
  assert.equal(formatPolicyRuleValue('postmark_grace', 0, 'mail_receipt_deadline'), 'Can arrive after Election Day if mailed on time');

  const panel = new Map([['2024:NH', law], ['2026:NH', { ...law, tpm_mail_cure_days: 0 }]]);
  const lawEvents = [event('a', 'notice_and_cure', '2025-07-01', 'mail_cure')];
  assert.equal(
    sinceOf(history({ lawPanelByStateYear: panel, lawEvents }), 'Fixing a mail ballot problem'),
    'Changed by the 2026 election: Voters are told and can fix it, by Election Day',
  );
  const rules2026 = rulesOfState(history({ lawPanelByStateYear: panel, lawEvents }), 'NH', 2026, '2026-12-29');
  assert.equal(rules2026.find((r) => r.label === 'Fixing a mail ballot problem')?.value, 'Voters are told and can fix it, by Election Day');
  // Null later days still omits the days-only change note.
  const nullLaterPanel = new Map<string, Record<string, unknown>>([['2024:NH', law], ['2026:NH', { ...law, tpm_mail_cure_days: null }]]);
  assert.equal(sinceOf(history({ lawPanelByStateYear: nullLaterPanel, lawEvents }), 'Fixing a mail ballot problem'), undefined);
});

test('a state\'s own last day to fix a ballot stands next to the law, and overrules a deadline of zero days', () => {
  const answer = (State_Abbr: string | null, Year: number | null, cure_deadline: string | null, cure_use = 1) => ({ State_Abbr, Year, cure_use, cure_deadline });
  const lastDaysToFix = readLastDaysToFix([
    answer('NH', 2022, '11/16/2022'), answer('NH', 2024, '11/10/2024'), answer('VT', 2024, '11/05/2024'),
    answer('ME', 2024, null, 2), answer('OH', 2024, '11/09/2024', 2), answer('PA', 2024, '13/40/2024'),
    answer(' az ', 2024, '11/10/2024'), answer('', 2024, '11/10/2024'), answer('CA', null, '11/10/2024'),
  ]);
  assert.deepEqual([...lastDaysToFix], [
    ['2022:NH', '2022-11-16'],
    ['2024:NH', '2024-11-10'],
    ['2024:VT', '2024-11-05'],
    ['2024:AZ', '2024-11-10'],
  ]);

  const zero = { ...law, tpm_mail_cure: 'notice_and_cure', tpm_mail_cure_days: 0 };
  const lawPanelByStateYear = new Map(['NH', 'VT', 'ME', 'AZ'].flatMap((abbr) => [2020, 2024, 2026].map((year) => [`${year}:${abbr}`, zero] as const)));
  const fix = (abbr: string, year: number) =>
    rulesOfState(history({ lawPanelByStateYear, lastDaysToFix }), abbr, year, '2026-12-29').filter((r) => /fix/i.test(r.label)).map((r) => r.value);
  // Arizona's case: a signature that doesn't match can be fixed for days after the election, a missing one can't.
  assert.deepEqual(fix('NH', 2024), ['Voters are told and can fix it', 'The state says November 10, 2024']);
  // The Commission hasn't asked about these years, so the nearest answer with a 0-day law decides, and no day is shown.
  assert.deepEqual(fix('NH', 2020), ['Voters are told and can fix it']);
  assert.deepEqual(fix('NH', 2026), ['Voters are told and can fix it']);
  assert.deepEqual(fix('VT', 2024), ['Voters are told and can fix it, by Election Day', 'The state says November 5, 2024']);
  assert.deepEqual(fix('ME', 2024), ['Voters are told and can fix it, by Election Day']);
  // Lowercase state abbreviation resolves both the law row and the survey last-day row with Title Case source label.
  const azLower = rulesOfState(history({ lawPanelByStateYear, lastDaysToFix }), 'az', 2024, '2026-12-29');
  assert.deepEqual(azLower.find((r) => r.label === 'Last day to fix a mail ballot'), {
    label: 'Last day to fix a mail ballot',
    value: 'The state says November 10, 2024',
    source: 'State answers to the Election Assistance Commission',
  });
  assert.equal(azLower.find((r) => r.label === 'Fixing a mail ballot problem')?.value, 'Voters are told and can fix it');
});

test('0-day cure deadlines only drop "by Election Day" when the survey year also had 0 days in the law table', () => {
  const cure = (days: number) => ({ ...law, tpm_mail_cure: 'notice_and_cure', tpm_mail_cure_days: days });
  const lastDaysToFix = readLastDaysToFix([
    { State_Abbr: 'FL', Year: 2022, cure_use: 1, cure_deadline: '11/10/2022' },
    { State_Abbr: 'GA', Year: 2024, cure_use: 1, cure_deadline: '11/08/2024' },
    { State_Abbr: 'AZ', Year: 2024, cure_use: 1, cure_deadline: '11/10/2024' },
    { State_Abbr: 'TX', Year: 2026, cure_use: 1, cure_deadline: '11/09/2026' },
  ]);
  const lawPanelByStateYear = new Map([
    // Historical statutory expansion (FL/GA shape): 2018 was 0 days, 2022 expanded to 2 days.
    ['2018:FL', cure(0)],
    ['2022:FL', cure(2)],
    // Forward tightening: 2024 had 3 days + post-Election-Day survey answer, 2026 tightened to 0 days.
    ['2024:GA', cure(3)],
    ['2026:GA', cure(0)],
    // True split-deadline 0 (AZ shape): 2024 had 0 days + post-Election-Day survey answer, carried into 2026.
    ['2024:AZ', cure(0)],
    ['2026:AZ', cure(0)],
    // Future transition into a split-deadline 0 (daysChangedSince consistency).
    ['2024:TX', cure(5)],
    ['2026:TX', cure(0)],
  ]);
  const lawEvents = [
    event('ga-tight', 'notice_and_cure', '2025-07-01', 'mail_cure', 'GA'),
    event('tx-split', 'notice_and_cure', '2025-09-01', 'mail_cure', 'TX'),
  ];
  const h = history({ lawPanelByStateYear, lawEvents, lastDaysToFix });
  const cureRule = (abbr: string, year: number) =>
    rulesOfState(h, abbr, year, '2026-12-29').find((r) => r.label === 'Fixing a mail ballot problem')!;

  assert.equal(cureRule('FL', 2018).value, 'Voters are told and can fix it, by Election Day');
  assert.equal(cureRule('GA', 2026).value, 'Voters are told and can fix it, by Election Day');
  assert.equal(cureRule('GA', 2024).since, 'Changed by the 2026 election: Voters are told and can fix it, by Election Day');
  assert.equal(cureRule('AZ', 2026).value, 'Voters are told and can fix it');
  assert.equal(cureRule('TX', 2026).value, 'Voters are told and can fix it');
  assert.equal(cureRule('TX', 2024).since, 'Changed by the 2026 election: Voters are told and can fix it');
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
  assert.equal(paperlessThenAndNow(both), 'Of the offices that answered the federal survey, 20 in 100 had at least one machine without paper in 2016 and 25 in 100 in 2024.');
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
  // yearToCome forwards today and guards non-integer inputs.
  assert.equal(yearToCome(2024, '2026-11-03'), null);
  assert.equal(yearToCome(2024, '2026-11-04'), 2026);
  for (const bad of [Number.NaN, Number.POSITIVE_INFINITY, 2024.5]) {
    assert.equal(surveyToCome(bad, '2026-11-04'), null);
    assert.equal(yearToCome(bad, '2026-11-04'), null);
  }
});
