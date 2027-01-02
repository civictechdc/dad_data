// Unit tests for election-to-election voting rule comparisons, date/end_date guards, and panel output. No network.

import assert from 'node:assert/strict';
import test from 'node:test';
import { formatPolicyRuleValue } from './analytics.js';
import { buildCoreStoreFromTables } from './data-service.js';
import { questionPageSpec } from './question-pages.js';
import { ruleChangesPanel, rulesChangedBetween, rulesElection } from './rule-changes.js';
import { changedSinceLastElection, stateRules } from './topic-pages.js';

const panelRow = (State_Abbr: string, Year: number, more: Record<string, unknown> = {}) => ({
  State_Abbr,
  Year,
  tpm_mail_cure: 'notice_and_cure',
  vv_audit_statute_required_flag: true,
  vv_rla_authorized_or_required_flag: false,
  ...more,
});

test('rulesElection guards empty, non-finite, and future-only year lists without returning -Infinity', () => {
  assert.equal(rulesElection([2022, 2024, 2026], '2026-11-02'), 2024);
  assert.equal(rulesElection([2022, 2024, 2026], '2026-11-03'), 2026);
  assert.equal(rulesElection([], '2026-11-03'), null);
  assert.equal(rulesElection([Number.NaN, Infinity, -Infinity], '2026-11-03'), null);
  assert.equal(rulesElection([2028, 2030], '2026-11-03'), 2028);
  assert.equal(rulesElection([], '2026-11-03', 2024), 2024);
  assert.equal(rulesElection([2028, 2030], '2026-11-03', 2024), 2024);
  assert.equal(rulesElection([Number.NaN, 2024, Infinity], '2026-11-03'), 2024);
});

test('rulesChangedBetween excludes stayed, enjoined, repealed, expired, and malformed end_date events on or before Election Day', () => {
  const rows = [
    panelRow('OH', 2024, { tpm_mail_receipt_deadline: 'postmark_grace', tpm_mail_receipt_deadline_days: 4 }),
    panelRow('OH', 2026, { tpm_mail_receipt_deadline: 'election_day' }),
    panelRow('CA', 2024, { tpm_mail_cure_days: 26 }),
    panelRow('CA', 2026, { tpm_mail_cure_days: 22 }),
    panelRow('NC', 2024, { tpm_mail_receipt_deadline: 'postmark_grace', tpm_mail_receipt_deadline_days: 3 }),
    panelRow('NC', 2026, { tpm_mail_receipt_deadline: 'postmark_grace', tpm_mail_receipt_deadline_days: 1 }),
  ];
  const events = [
    // Enjoined before Election Day 2026 (2026-11-03) -> must NOT match
    { State_Abbr: 'OH', policy: 'mail_receipt_deadline', value: 'election_day', effective_date: '2026-06-01', end_date: '2026-09-15', ends_kind: 'enjoined', is_temporary: false },
    // Ended ON Election Day 2026 -> query_law_in_force excludes end_date <= toDay
    { State_Abbr: 'OH', policy: 'mail_receipt_deadline', value: 'election_day', effective_date: '2026-04-01', end_date: '2026-11-03', ends_kind: 'expired', is_temporary: false },
    // Malformed end_date -> fails closed
    { State_Abbr: 'OH', policy: 'mail_receipt_deadline', value: 'election_day', effective_date: '2026-05-01', end_date: '2026-Q4', is_temporary: false },
    // Still active on Election Day 2026 (end_date after 2026-11-03) -> matches
    { State_Abbr: 'OH', policy: 'mail_receipt_deadline', value: 'election_day', effective_date: '2026-03-20', end_date: '2026-12-31', is_temporary: false },
    // Days-only change whose only event was stayed before Election Day -> excluded (no active new law)
    { State_Abbr: 'CA', policy: 'mail_cure', value: 'notice_and_cure', effective_date: '2026-01-01', end_date: '2026-08-01', ends_kind: 'stayed', is_temporary: false },
    // Lowercase abbr + active 1-day postmark_grace change
    { State_Abbr: 'nc', policy: 'mail_receipt_deadline', value: 'postmark_grace', effective_date: '2025-10-01', is_temporary: false },
  ];

  const changes = rulesChangedBetween(rows, events, 2024, 2026);
  assert.deepEqual(
    changes.map((c) => [c.abbr, c.rule, c.after, c.since]),
    [
      ['NC', 'Mail ballot deadline', 'Can arrive up to 1 day after Election Day if mailed on time', '2025-10-01'],
      ['OH', 'Mail ballot deadline', 'Must arrive by Election Day', '2026-03-20'],
    ],
  );
  assert.equal(formatPolicyRuleValue('postmark_grace', 1, 'mail_receipt_deadline'), 'Can arrive up to 1 day after Election Day if mailed on time');
});

test('rulesChangedBetween supports is_temporary (bool and string), picks latest active event, and ignores future or malformed dates', () => {
  const rows = [
    panelRow('ga', 2024, { tpm_voter_identification: 'non_strict_photo' }),
    panelRow('GA', 2026, { tpm_voter_identification: 'strict_photo' }),
    panelRow('AZ', 2024, { tpm_drop_boxes: 'permitted' }),
    panelRow('AZ', 2026, { tpm_drop_boxes: 'prohibited' }),
    panelRow('WI', 2024, { tpm_early_voting: 'not_available' }),
    panelRow('WI', 2026, { tpm_early_voting: 'available' }),
  ];
  const events = [
    // Multiple active events for GA -> should pick the latest <= 2026-11-03 (2026-09-01), ignoring future 2026-11-04
    { State_Abbr: 'GA', policy: 'voter_id', value: 'strict_photo', effective_date: '2025-05-01', is_temporary: false },
    { State_Abbr: 'ga', policy: 'voter_id', value: 'strict_photo', effective_date: '2026-09-01', is_temporary: true },
    { State_Abbr: 'GA', policy: 'voter_id', value: 'strict_photo', effective_date: '2026-11-04', is_temporary: false },
    // String 'true' via boolVal parity with law-status.ts
    { State_Abbr: 'AZ', policy: 'drop_boxes', value: 'prohibited', effective_date: '2026-02-10', is_temporary: 'true' },
    // Partial / malformed dates must never match
    { State_Abbr: 'WI', policy: 'early_voting', value: 'available', effective_date: '2026-11', is_temporary: false },
    { State_Abbr: 'WI', policy: 'early_voting', value: 'available', effective_date: '2025-Q1', is_temporary: false },
    { State_Abbr: 'WI', policy: 'early_voting', value: 'available', effective_date: '2026-02-30', is_temporary: false },
  ];

  const changes = rulesChangedBetween(rows, events, 2024, 2026);
  assert.deepEqual(
    changes.map((c) => [c.abbr, c.since, c.isTemporary]),
    [
      ['AZ', '2026-02-10', true],
      ['GA', '2026-09-01', true],
      ['WI', null, false],
    ],
  );

  const panel = ruleChangesPanel(changes, 2024, 2026, (abbr) => ({ name: abbr, to: `/places/${abbr.toLowerCase()}` }));
  assert.match(panel.text, /^We compared the rules of each state and D\.C\. on Election Day 2024 with those on Election Day 2026\. 3 rules had changed\.$/);
  assert.deepEqual(
    panel.table!.rows.map((r) => r[4]),
    [
      { text: 'February 10, 2026, for a limited time', sort: Date.parse('2026-02-10') },
      { text: 'September 1, 2026, for a limited time', sort: Date.parse('2026-09-01') },
      { text: 'No date on our list', missing: true },
    ],
  );
  assert.doesNotMatch(JSON.stringify(panel), /"sort":null|NaN/);
  assert.equal(panel.table!.columns.length, 5, 'no column for sentences that the release does not have');
  assert.doesNotMatch(panel.note!, /AI tools/);

  // With the publisher's sentences, each row has the one of the law that made the rule, not of an earlier one.
  const said = events.map((e) => ({ ...e, source_summary: `${e.State_Abbr} ${e.effective_date}` }));
  const withWords = ruleChangesPanel(rulesChangedBetween(rows, said, 2024, 2026), 2024, 2026, (abbr) => ({ name: abbr, to: '/' }));
  assert.equal(withWords.table!.columns[5], 'What changed');
  assert.deepEqual(withWords.table!.rows.map((r) => r[5]!.text), ['AZ 2026-02-10', 'ga 2026-09-01', 'Not on our list']);
  assert.match(withWords.note!, /in the words of Times, Places and Manner, whose authors .* with the help of AI tools\.$/);
});

test('ruleChangesPanel omits sort on malformed since dates and handles zero changes and Not recorded audits cleanly', () => {
  const rows = [
    panelRow('AL', 2024, { vv_audit_statute_required_flag: null, vv_rla_authorized_or_required_flag: null }),
    panelRow('AL', 2026, { vv_audit_statute_required_flag: true, vv_rla_authorized_or_required_flag: false }),
    panelRow('AK', 2024, { vv_audit_statute_required_flag: true, vv_rla_authorized_or_required_flag: false }),
    panelRow('AK', 2026, { vv_audit_statute_required_flag: null, vv_rla_authorized_or_required_flag: null }),
  ];
  const emptyChanges = rulesChangedBetween(rows, [], 2024, 2026);
  assert.deepEqual(emptyChanges, []);

  const emptyPanel = ruleChangesPanel(emptyChanges, 2024, 2026, (abbr) => ({ name: abbr, to: `/places/${abbr.toLowerCase()}` }));
  assert.deepEqual(emptyPanel.table!.rows, []);
  assert.match(emptyPanel.text, /0 rules had changed\.$/);

  // Even if a caller passes a malformed since string directly, sort must never serialize as null/NaN.
  const malformedPanel = ruleChangesPanel(
    [{ abbr: 'WI', rule: 'Early in-person voting', before: 'Not offered', after: 'Available', since: '2025-Q1', isTemporary: false, what: '' }],
    2024,
    2026,
    (abbr) => ({ name: abbr, to: `/places/${abbr.toLowerCase()}` }),
  );
  const cell = malformedPanel.table!.rows[0]![4]!;
  assert.equal('sort' in cell, false);
  assert.doesNotMatch(JSON.stringify(malformedPanel), /"sort":null|NaN/);
});

test('stateRules and changedSinceLastElection exclude territories and fall back to store.latestYear when panel has no held years', () => {
  const dimStates = [
    { State_Abbr: 'OH', state_fips: '39', state_full: 'Ohio', is_territory: false },
    { State_Abbr: 'DC', state_fips: '11', state_full: 'District of Columbia', is_territory: false },
    { State_Abbr: 'PR', state_fips: '72', state_full: 'Puerto Rico', is_territory: true },
  ];
  const store = buildCoreStoreFromTables({
    dimStates,
    mart1: [{ Year: 2024, State_Abbr: 'OH', eavs_turnout_tot: 100 }],
    lawPanel: [
      panelRow('OH', 2024, { tpm_mail_receipt_deadline: 'postmark_grace', tpm_mail_receipt_deadline_days: 4, tpm_same_day_registration: 'no' }),
      panelRow('OH', 2026, { tpm_mail_receipt_deadline: 'election_day', tpm_same_day_registration: 'no' }),
      panelRow('DC', 2024, { tpm_mail_receipt_deadline: 'postmark_grace', tpm_mail_receipt_deadline_days: 7, tpm_same_day_registration: 'yes' }),
      panelRow('DC', 2026, { tpm_mail_receipt_deadline: 'postmark_grace', tpm_mail_receipt_deadline_days: 10, tpm_same_day_registration: 'yes' }),
      panelRow('PR', 2024, { tpm_mail_receipt_deadline: 'postmark_grace', tpm_mail_receipt_deadline_days: 5, tpm_same_day_registration: 'yes' }),
      panelRow('PR', 2026, { tpm_mail_receipt_deadline: 'election_day', tpm_same_day_registration: 'yes' }),
    ],
    lawEvents: [
      { State_Abbr: 'OH', policy: 'mail_receipt_deadline', value: 'election_day', effective_date: '2026-03-20', is_temporary: false },
      { State_Abbr: 'DC', policy: 'mail_receipt_deadline', value: 'postmark_grace', effective_date: '2025-07-01', is_temporary: false },
      { State_Abbr: 'PR', policy: 'mail_receipt_deadline', value: 'election_day', effective_date: '2026-03-20', is_temporary: false },
    ],
  });

  const rules = stateRules(store);
  assert.deepEqual(rules.sameDay, ['DC']);
  assert.ok(!rules.sameDay.includes('PR'));
  const changes = changedSinceLastElection(store, 2026);
  assert.deepEqual(changes.map((c) => c.abbr), ['DC', 'OH']);

  // Empty lawPanel falls back cleanly to store.latestYear (never -Infinity)
  const emptyStore = buildCoreStoreFromTables({
    dimStates,
    mart1: [{ Year: 2024, State_Abbr: 'OH', eavs_turnout_tot: 100 }],
    lawPanel: [],
  });
  assert.equal(stateRules(emptyStore).year, 2024);

  // Equipment KPI #3 explicitly states the survey year so it never contradicts /topics/laws
  const equipSpec = questionPageSpec(store, 'equipment')!;
  const rlaKpi = equipSpec.kpis.find((k) => k.label === 'States that allow or require the strongest audits')!;
  assert.equal(rlaKpi.detail, 'In 2024. Officials call these “risk-limiting audits”');
});

test('rulesChangedBetween detects tightening a mail-cure deadline from positive days to 0 (by Election Day)', () => {
  const rows = [
    panelRow('CT', 2024, { tpm_mail_cure: 'notice_and_cure', tpm_mail_cure_days: 3 }),
    panelRow('CT', 2026, { tpm_mail_cure: 'notice_and_cure', tpm_mail_cure_days: 0 }),
    panelRow('DE', 2024, { tpm_mail_cure: 'notice_and_cure', tpm_mail_cure_days: null }),
    panelRow('DE', 2026, { tpm_mail_cure: 'notice_and_cure', tpm_mail_cure_days: 0 }),
    panelRow('VT', 2024, { tpm_mail_cure: 'notice_and_cure', tpm_mail_cure_days: 2 }),
    panelRow('VT', 2026, { tpm_mail_cure: 'notice_and_cure', tpm_mail_cure_days: 0 }),
  ];
  const events = [
    { State_Abbr: 'CT', policy: 'mail_cure', value: 'notice_and_cure', effective_date: '2025-07-01', is_temporary: false },
    { State_Abbr: 'DE', policy: 'mail_cure', value: 'notice_and_cure', effective_date: '2025-08-01', is_temporary: false },
  ];
  const changes = rulesChangedBetween(rows, events, 2024, 2026);
  assert.deepEqual(
    changes.map((c) => [c.abbr, c.before, c.after, c.since]),
    [
      ['CT', 'Voters are told and can fix it, until 3 days after Election Day', 'Voters are told and can fix it, by Election Day', '2025-07-01'],
      ['DE', 'Voters are told and can fix it', 'Voters are told and can fix it, by Election Day', '2025-08-01'],
    ],
  );
});
