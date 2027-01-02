import assert from 'node:assert/strict';
import test from 'node:test';
import type { CoreStore } from '../core-store.js';
import type { OptionalTableLoader } from '../bench-context.js';
import { clearDdkCacheForTest, configureDdkClientForTest } from '../ddk-client.js';
import {
  buildLawsCourtsPanel,
  FJC_LATE_FILING_COLUMNS,
  LAW_PANEL_COLUMNS,
  LEGISLATION_COLUMNS,
  PURCELL_LITIGATION_COLUMNS,
} from './laws-courts-panel.js';

type Row = Record<string, unknown>;

const RULE_FIELDS = LAW_PANEL_COLUMNS.filter(
  (c) => !['State_Abbr', 'Year', 'election_date', 'has_tpm_election_row'].includes(c),
);

function makeStore(latestYear = 2024, lawEvents: Row[] = []): CoreStore {
  return {
    latestYear,
    lawEvents,
    statesByAbbr: new Map([
      ['NC', { abbr: 'NC', name: 'North Carolina', isTerritory: false }],
      ['GA', { abbr: 'GA', name: 'Georgia', isTerritory: false }],
      ['PA', { abbr: 'PA', name: 'Pennsylvania', isTerritory: false }],
      ['AZ', { abbr: 'AZ', name: 'Arizona', isTerritory: false }],
      ['HI', { abbr: 'HI', name: 'Hawaii', isTerritory: false }],
      ['DC', { abbr: 'DC', name: 'District of Columbia', isTerritory: false }],
      ['PR', { abbr: 'PR', name: 'Puerto Rico', isTerritory: true }],
    ]),
  } as unknown as CoreStore;
}

function ruleRow(
  abbr: string,
  year: number,
  electionDate: string,
  overrides: Record<string, string | number | null> = {},
): Row {
  const base: Row = { State_Abbr: abbr, Year: year, election_date: electionDate, has_tpm_election_row: true };
  for (const col of RULE_FIELDS) {
    base[col] = overrides[col] !== undefined ? overrides[col] : col.endsWith('_days') ? null : 'baseline';
  }
  return base;
}

function loaderOf(tables: Record<string, Row[]>): OptionalTableLoader {
  return async (name, cols) => {
    if (name === 'law-in-force-master-panel') assert.deepEqual(cols, [...LAW_PANEL_COLUMNS]);
    if (name === 'state-election-legislation') assert.deepEqual(cols, [...LEGISLATION_COLUMNS]);
    if (name === 'federal-voting-judges-summary') assert.deepEqual(cols, [...FJC_LATE_FILING_COLUMNS]);
    if (name === 'purcell-litigation-cases') assert.deepEqual(cols, [...PURCELL_LITIGATION_COLUMNS]);
    return tables[name] ?? [];
  };
}

test('returns null cleanly when all optional tables are empty', async () => {
  assert.equal(await buildLawsCourtsPanel(makeStore(), async () => []), null);
});

test('projects only used columns and separates enacted bills, FJC 60-day filings, and litigation trackers', async () => {
  assert.equal((LEGISLATION_COLUMNS as readonly string[]).includes('source_coverage'), false);
  assert.equal((FJC_LATE_FILING_COLUMNS as readonly string[]).includes('federal_circuit'), false);
  assert.equal((FJC_LATE_FILING_COLUMNS as readonly string[]).includes('fjc_voting_cases_filed_count'), false);
  assert.equal((LAW_PANEL_COLUMNS as readonly string[]).includes('vv_audit_statute_required_flag'), false);
  assert.equal((LAW_PANEL_COLUMNS as readonly string[]).includes('vv_rla_authorized_or_required_flag'), false);
  assert.equal((PURCELL_LITIGATION_COLUMNS as readonly string[]).includes('purcell_mentioned_flag'), false);

  const panel = await buildLawsCourtsPanel(
    makeStore(2024, [
      { State_Abbr: 'DC', policy: 'mail_cure', value: 'notice_and_cure', effective_date: '2023-07-01', end_date: '', is_temporary: false },
    ]),
    loaderOf({
      'law-in-force-master-panel': [
        ruleRow('NC', 2022, '2022-11-08', { tpm_mail_receipt_deadline: 'postmark_grace', tpm_voter_identification: 'none', tpm_student_id: 'unknown' }),
        ruleRow('NC', 2024, '2024-11-05', { tpm_mail_receipt_deadline: 'election_day', tpm_voter_identification: 'non_strict_photo', tpm_student_id: 'some' }),
        ruleRow('GA', 2022, '2022-11-08'),
        ruleRow('GA', 2024, '2024-11-05'),
        // Future 2026 row must NOT pull anchor away from store.latestYear (2024).
        ruleRow('GA', 2026, '2026-11-03', { tpm_drop_boxes: 'prohibited' }),
        // DC: categorical shift + days-only cure window shift backed by an active lawEvent.
        ruleRow('DC', 2022, '2022-11-08', { tpm_mail_cure: 'no_notice', tpm_mail_cure_days: 1 }),
        ruleRow('DC', 2024, '2024-11-05', { tpm_mail_cure: 'notice_and_cure', tpm_mail_cure_days: 2 }),
        // HI: business-day numeric shift with NO lawEvent must NOT count as a rule change.
        ruleRow('HI', 2022, '2022-11-08', { tpm_mail_receipt_deadline: 'postmark_grace', tpm_mail_receipt_deadline_days: 8 }),
        ruleRow('HI', 2024, '2024-11-05', { tpm_mail_receipt_deadline: 'postmark_grace', tpm_mail_receipt_deadline_days: 7 }),
      ],
      'state-election-legislation': [
        { Year: 2023, jurisdiction_code: 'US', State_Abbr: null, is_federal_congress: true, legiscan_bill_count: 359, legiscan_enacted_count: 2, ncsl_bill_count: null, ncsl_enacted_count: null },
        { Year: 2023, jurisdiction_code: 'NC', State_Abbr: 'NC', is_federal_congress: false, legiscan_bill_count: 159, legiscan_enacted_count: 46, ncsl_bill_count: 40, ncsl_enacted_count: 5 },
        { Year: 2024, jurisdiction_code: 'NC', State_Abbr: 'NC', is_federal_congress: false, legiscan_bill_count: null, legiscan_enacted_count: null, ncsl_bill_count: 8, ncsl_enacted_count: 1 },
        { Year: 2023, jurisdiction_code: 'GA', State_Abbr: 'GA', is_federal_congress: false, legiscan_bill_count: 100, legiscan_enacted_count: 10, ncsl_bill_count: null, ncsl_enacted_count: null },
        { Year: 2023, jurisdiction_code: 'PR', State_Abbr: 'PR', is_federal_congress: false, legiscan_bill_count: 50, legiscan_enacted_count: 4, ncsl_bill_count: 20, ncsl_enacted_count: 3 },
        { Year: 2023, jurisdiction_code: 'DC', State_Abbr: 'DC', is_federal_congress: false, legiscan_bill_count: 12, legiscan_enacted_count: 1, ncsl_bill_count: 10, ncsl_enacted_count: 2 },
      ],
      'federal-voting-judges-summary': [
        { Year: 2024, State_Abbr: 'GA', purcell_fjc_case_count: 9 },
        { Year: 2024, State_Abbr: 'GA', purcell_fjc_case_count: 1 },
        { Year: 2024, State_Abbr: 'NC', purcell_fjc_case_count: 3 },
        { Year: 2024, State_Abbr: 'PR', purcell_fjc_case_count: 4 },
        { Year: 2026, State_Abbr: 'GA', purcell_fjc_case_count: 1 },
      ],
      'purcell-litigation-cases': [
        { case_uid: 'fjc:1', source_feed: 'fjc_idb_nos_441', State_Abbr: 'NC', Year: 2024, date_filed: '2024-10-15', purcell_mentioned_flag: true, emergency_relief_flag: true },
        { case_uid: 'dd:1', source_feed: 'democracy_docket', State_Abbr: 'NC', Year: 2024, date_filed: '2024-09-01', purcell_mentioned_flag: false, emergency_relief_flag: true },
        { case_uid: 'dd:1', source_feed: 'democracy_docket', State_Abbr: 'NC', Year: 2024, date_filed: '2024-09-01', purcell_mentioned_flag: false, emergency_relief_flag: true },
        { case_uid: 'dd:post', source_feed: 'democracy_docket', State_Abbr: 'NC', Year: 2024, date_filed: '2024-11-20', purcell_mentioned_flag: true, emergency_relief_flag: true },
        { case_uid: 'dd:az', source_feed: 'democracy_docket', State_Abbr: 'AZ', Year: 2024, date_filed: '2024-09-17', purcell_mentioned_flag: true, emergency_relief_flag: false },
        { case_uid: 'scdb:1', source_feed: 'scdb_2026_01', State_Abbr: null, Year: 2024, date_filed: '2024-10-01', purcell_mentioned_flag: true, emergency_relief_flag: true },
      ],
    }),
  );

  assert.ok(panel);
  assert.equal(panel.id, 'laws-shifts-and-late-cases');
  assert.match(panel.eyebrow, /Voting rules, state bills, federal trial-court dockets and litigation trackers, 2022 to 2024/);
  assert.match(panel.heading, /^In 2022–2024,/);
  assert.deepEqual(panel.table!.columns, [
    'State',
    'Rules changed (2022–2024)',
    'Bills passed (2023–2024)',
    'Bills introduced (2023–2024)',
    'Federal 60-day filings (2024)',
    'Urgent court filings (before 2024 vote)',
  ]);

  const rowsByState = new Map(panel.table!.rows.map((r) => [r[0]!.text, r]));
  assert.equal(rowsByState.has('Puerto Rico'), false);
  assert.equal(rowsByState.has('Hawaii'), false);
  // AZ only had purcell_mentioned_flag=true (no emergency filing or rule/bill/FJC rows) and must be excluded.
  assert.equal(rowsByState.has('Arizona'), false);
  assert.equal(rowsByState.size, 3);

  // NC: 'unknown' -> 'some' must NOT count (2, not 3); passed=6, introduced=48; FJC 60d=3; urgent=1.
  const nc = rowsByState.get('North Carolina')!;
  assert.equal(nc[0]!.to, '/places/nc');
  assert.deepEqual(nc.slice(1).map((c) => c.text), ['2', '6', '48', '3', '1']);

  const ga = rowsByState.get('Georgia')!;
  assert.equal(ga[2]!.text, 'Not recorded');
  assert.equal(ga[2]!.missing, true);
  assert.equal(ga[3]!.text, 'Not recorded');
  assert.equal(ga[3]!.missing, true);
  assert.equal(ga[4]!.text, '10');

  assert.deepEqual(panel.table!.rows.map((r) => r[0]!.text), ['North Carolina', 'District of Columbia', 'Georgia']);

  // Exact countStates, singular grammar, federal-opinions pointer (no broken Purcell keyword count), and R1 caveats.
  assert.match(panel.text, /Across 3 states and D\.C\. in the 2022–2024 cycle/);
  assert.match(panel.text, /1 state and D\.C\. changed at least one voting rule \(3 rule changes total\)/);
  assert.match(panel.text, /1 urgent court filing; federal court decisions citing the Purcell rule \(warning against late rule changes before a vote\) are counted separately in the federal-opinions panel on this page\./);
  assert.doesNotMatch(panel.text, /case text|mentioning the Purcell rule|Arizona/);
  assert.doesNotMatch(panel.note!, /Purcell-mention/);
  assert.match(panel.note!, /Federal court opinions citing Purcell v\. Gonzalez are counted separately from CourtListener/);
  assert.match(panel.text, /Federal Judicial Center \(FJC\)/);
  assert.match(panel.note!, /National Conference of State Legislatures \(NCSL\)/);
  assert.match(panel.note!, /civil voting-rights docket code/);
  assert.match(panel.note!, /D\.C\. filings often name federal agencies/);
  assert.match(panel.note!, /primarily Democracy Docket in 2022–2024/);
  assert.match(panel.note!, /do not show that one caused the other/);
  assert.match(panel.note!, /359 federal election bills introduced and 2 enacted/);
  assert.match(panel.note!, /Territories are not included/);
  assert.doesNotMatch(JSON.stringify(panel), /NaN|undefined|null|No years/);
});

test('counts days-only statutory shifts via rulesChangedBetween and ignores audit-flag diffs and singular grammar', async () => {
  const panel = await buildLawsCourtsPanel(
    makeStore(2024, [
      { State_Abbr: 'DC', policy: 'mail_cure', value: 'notice_and_cure', effective_date: '2023-05-01', end_date: '', is_temporary: false },
    ]),
    loaderOf({
      'law-in-force-master-panel': [
        { ...ruleRow('DC', 2022, '2022-11-08', { tpm_mail_cure: 'notice_and_cure', tpm_mail_cure_days: 1 }), vv_audit_statute_required_flag: false },
        { ...ruleRow('DC', 2024, '2024-11-05', { tpm_mail_cure: 'notice_and_cure', tpm_mail_cure_days: 2 }), vv_audit_statute_required_flag: true },
        ruleRow('HI', 2022, '2022-11-08', { tpm_mail_receipt_deadline: 'postmark_grace', tpm_mail_receipt_deadline_days: 8 }),
        ruleRow('HI', 2024, '2024-11-05', { tpm_mail_receipt_deadline: 'postmark_grace', tpm_mail_receipt_deadline_days: 7 }),
      ],
      'federal-voting-judges-summary': [{ Year: 2024, State_Abbr: 'DC', purcell_fjc_case_count: 1 }],
    }),
  );
  assert.ok(panel);
  assert.equal(panel.table!.rows.length, 1);
  assert.equal(panel.table!.rows[0]![0]!.text, 'District of Columbia');
  assert.equal(panel.table!.rows[0]![1]!.text, '1');
  assert.match(panel.text, /Across 1 state and D\.C\./);
  assert.match(panel.text, /D\.C\. changed at least one voting rule \(1 rule change total\)/);
  assert.match(panel.text, /1 federal voting-rights case was filed/);
  assert.doesNotMatch(JSON.stringify(panel), /NaN|undefined|null|No years/);
});

test('marks absent optional tables as Not recorded and falls back cleanly without law-in-force-master-panel', async () => {
  const onlyLaw = await buildLawsCourtsPanel(
    makeStore(2024),
    loaderOf({
      'law-in-force-master-panel': [
        ruleRow('NC', 2022, '2022-11-08', { tpm_early_voting: 'none' }),
        ruleRow('NC', 2024, '2024-11-05', { tpm_early_voting: 'available' }),
      ],
    }),
  );
  assert.ok(onlyLaw);
  for (const idx of [2, 3, 4, 5]) {
    assert.equal(onlyLaw.table!.rows[0]![idx]!.text, 'Not recorded');
    assert.equal(onlyLaw.table!.rows[0]![idx]!.missing, true);
  }
  assert.doesNotMatch(JSON.stringify(onlyLaw), /NaN|undefined|null|No years/);

  const fjcOnly = await buildLawsCourtsPanel(
    makeStore(2024),
    loaderOf({ 'federal-voting-judges-summary': [{ Year: 2024, State_Abbr: 'GA', purcell_fjc_case_count: 4 }] }),
  );
  assert.ok(fjcOnly);
  assert.equal(fjcOnly.table!.rows[0]![0]!.text, 'Georgia');
  assert.equal(fjcOnly.table!.rows[0]![1]!.text, 'Not recorded');
  assert.equal(fjcOnly.table!.rows[0]![4]!.text, '4');
  assert.doesNotMatch(JSON.stringify(fjcOnly), /NaN|undefined|null|No years/);
});

test('issues zero network fetches when default loader runs against a catalog missing the aliases', async () => {
  let fetches = 0;
  clearDdkCacheForTest();
  configureDdkClientForTest({
    fetchFn: async () => {
      fetches += 1;
      throw new Error('unexpected network fetch');
    },
  });
  try {
    const emptyCatalogStore = { ...makeStore(2024), catalog: { tableMap: new Map() } } as unknown as CoreStore;
    assert.equal(await buildLawsCourtsPanel(emptyCatalogStore), null);
    assert.equal(await buildLawsCourtsPanel(makeStore(2024)), null);
    assert.equal(fetches, 0);
  } finally {
    clearDdkCacheForTest();
  }
});
