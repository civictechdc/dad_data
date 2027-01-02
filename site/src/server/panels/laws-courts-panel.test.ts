import assert from 'node:assert/strict';
import test from 'node:test';
import type { CoreStore } from '../core-store.js';
import type { OptionalTableLoader } from '../bench-context.js';
import { clearDdkCacheForTest, configureDdkClientForTest } from '../ddk-client.js';
import { buildLawsCourtsPanel, FEDERAL_COURT_COLUMNS, LAW_PANEL_COLUMNS, LAWSUIT_COLUMNS, LEGISLATION_COLUMNS } from './laws-courts-panel.js';

type Row = Record<string, unknown>;

const RULE_FIELDS = LAW_PANEL_COLUMNS.filter((c) => !['State_Abbr', 'Year', 'election_date', 'has_tpm_election_row'].includes(c));
const COLUMNS: Record<string, readonly string[]> = {
  'law-in-force-master-panel': LAW_PANEL_COLUMNS,
  'state-election-legislation': LEGISLATION_COLUMNS,
  'federal-voting-judges-summary': FEDERAL_COURT_COLUMNS,
  'purcell-litigation-cases': LAWSUIT_COLUMNS,
};

const makeStore = (lawEvents: Row[] = []): CoreStore =>
  ({
    latestYear: 2024,
    lawEvents,
    statesByAbbr: new Map(
      [['NC', 'North Carolina'], ['GA', 'Georgia'], ['PA', 'Pennsylvania'], ['HI', 'Hawaii'], ['DC', 'District of Columbia'], ['PR', 'Puerto Rico']].map(
        ([abbr, name]) => [abbr, { abbr, name, isTerritory: abbr === 'PR' }],
      ),
    ),
  }) as unknown as CoreStore;

/** The rules of one state in the elections of 2022 and 2024, all the same but for what is given for 2024. */
const rules = (abbr: string, now: Row = {}, then: Row = {}): Row[] =>
  [2022, 2024, 2026].map((year) => ({
    ...Object.fromEntries(RULE_FIELDS.map((c) => [c, c.endsWith('_days') ? null : 'baseline'])),
    State_Abbr: abbr, Year: year, has_tpm_election_row: true,
    election_date: { 2022: '2022-11-08', 2024: '2024-11-05', 2026: '2026-11-03' }[year],
    // What changes after the survey's newest election doesn't belong here.
    ...(year === 2022 ? then : year === 2024 ? now : { tpm_drop_boxes: 'prohibited' }),
  }));

let id = 0;
const lawsuit = (State_Abbr: string, date_filed: string, more: Row = {}): Row => ({ case_uid: `dd:${(id += 1)}`, source_feed: 'democracy_docket', State_Abbr, date_filed, topics: 'Registration', ...more });

const loaderOf = (tables: Record<string, Row[]>): OptionalTableLoader => async (name, cols) => {
  assert.deepEqual(cols, [...COLUMNS[name]!]);
  return tables[name] ?? [];
};

const LAWS = [
  ...rules('NC', { tpm_voter_identification: 'non_strict_photo', tpm_student_id: 'some' }, { tpm_student_id: 'unknown' }),
  ...rules('GA'),
  ...rules('PA', { tpm_mail_cure: 'notice_and_cure' }, { tpm_mail_cure: 'no_notice' }),
  // Business days: another number, but no new law, so no change.
  ...rules('HI', { tpm_mail_receipt_deadline: 'postmark_grace', tpm_mail_receipt_deadline_days: 7 }, { tpm_mail_receipt_deadline: 'postmark_grace', tpm_mail_receipt_deadline_days: 8 }),
];

test('counts lawsuits by the day they were filed, next to the rules each state changed', async () => {
  const twice = lawsuit('GA', '2024-10-01');
  const panel = (await buildLawsCourtsPanel(
    makeStore(),
    loaderOf({
      'law-in-force-master-panel': LAWS,
      'state-election-legislation': [
        { Year: 2022, State_Abbr: 'GA', ncsl_enacted_count: 50 }, { Year: 2023, State_Abbr: 'GA', ncsl_enacted_count: 5 }, { Year: 2024, State_Abbr: 'GA', ncsl_enacted_count: 1 },
        { Year: 2024, State_Abbr: 'PA', ncsl_enacted_count: null },
      ],
      'federal-voting-judges-summary': [
        { Year: 2024, State_Abbr: 'GA', purcell_fjc_case_count: 3 }, { Year: 2024, State_Abbr: 'PR', purcell_fjc_case_count: 9 }, { Year: 2022, State_Abbr: 'GA', purcell_fjc_case_count: 9 },
      ],
      'purcell-litigation-cases': [
        twice, twice,
        lawsuit('GA', '2024-09-06'), // the 60th day before
        lawsuit('GA', '2024-11-05'), // Election Day
        lawsuit('PA', '2024-10-20', { topics: 'Vote by Mail; In-Person Voting' }),
        // Left out: too early, too late, right after the election before, a territory, and the court records.
        lawsuit('PA', '2024-09-05'), lawsuit('PA', '2024-11-06'), lawsuit('NC', '2022-11-14'), lawsuit('PR', '2024-10-01'),
        lawsuit('NC', '2024-10-01', { source_feed: 'fjc_idb_nos_441' }),
      ],
    }),
  ))!;
  assert.equal(panel.id, 'laws-shifts-and-late-cases');
  assert.match(panel.heading, /new voting rules.*before the 2024 election\?$/);
  assert.match(panel.text, /^Democracy Docket lists 4 lawsuits about voting from the last 60 days before the 2024 election\. 2 states had changed a voting rule since 2022, and got 1 of them, about 0\.5 each\. 2 states had changed none, and got 3, about 1\.5 each\./);
  assert.match(panel.text, /At least half were in one state: Georgia \(3, after changing no rule\)\. The most common subject was registration \(3\)\./);
  assert.deepEqual(panel.table!.columns, ['State', 'Lawsuits in the last 60 days', 'Rules changed, 2022 to 2024', 'Bills passed, 2023 and 2024']);
  assert.deepEqual(panel.table!.rows.map((r) => r.map((c) => c.text)), [
    ['Georgia', '3', '0', '6'],
    ['Pennsylvania', '1', '1', 'Not recorded'],
    ['North Carolina', '0', '1', 'Not recorded'],
    ['Hawaii', '0', '0', 'Not recorded'],
  ]);
  assert.equal(panel.table!.rows[0]![0]!.to, '/places/ga');
  assert.equal(panel.table!.rows[1]![3]!.missing, true);
  assert.match(panel.note!, /3 voting-rights lawsuits filed with federal trial courts/);
  assert.match(panel.note!, /chooses which ones it lists, so some are missing/);
  assert.match(panel.note!, /about something else than a changed rule/);
  assert.doesNotMatch(panel.text + panel.note, /\bcaused\b|urgent|Purcell/i);
  assert.doesNotMatch(JSON.stringify(panel), /NaN|undefined|null|No years/);
});

test('counts a change in the number of days only with a new law behind it', async () => {
  const days = (abbr: string) => rules(abbr, { tpm_mail_cure: 'notice_and_cure', tpm_mail_cure_days: 2 }, { tpm_mail_cure: 'notice_and_cure', tpm_mail_cure_days: 1 });
  const panel = (await buildLawsCourtsPanel(
    makeStore([{ State_Abbr: 'DC', policy: 'mail_cure', value: 'notice_and_cure', effective_date: '2023-05-01', end_date: '', is_temporary: false }]),
    loaderOf({ 'law-in-force-master-panel': [...days('DC'), ...days('PA')], 'purcell-litigation-cases': [lawsuit('DC', '2024-10-01')] }),
  ))!;
  assert.deepEqual(panel.table!.rows.map((r) => [r[0]!.text, r[2]!.text]), [['District of Columbia', '1'], ['Pennsylvania', '0']]);
  assert.match(panel.text, /1 lawsuit about voting from.*D\.C\. had changed a voting rule since 2022, and got 1 of them/);
  assert.match(panel.text, /At least half were in D\.C\.: District of Columbia \(1, after changing 1 rule\)\./);
  assert.doesNotMatch(panel.text, /one state: District of Columbia/);
});

test('validates calendar ISO dates, normalizes state and source_feed, isolates blank case_uid, and guards missing rule states', async () => {
  const invalidElectionOnly = LAWS.map((r) => (r.Year === 2024 ? { ...r, election_date: '2024-02-31' } : r));
  assert.equal(
    await buildLawsCourtsPanel(
      makeStore(),
      loaderOf({
        'law-in-force-master-panel': invalidElectionOnly,
        'purcell-litigation-cases': [lawsuit('GA', '2024-10-01')],
      }),
    ),
    null,
  );

  const mixedDates = [
    ...rules('GA').map((r) => (r.Year === 2024 ? { ...r, election_date: '2024-02-31' } : r)),
    ...rules('PA', { tpm_mail_cure: 'notice_and_cure' }, { tpm_mail_cure: 'no_notice' }),
  ];
  const panel = (await buildLawsCourtsPanel(
    makeStore(),
    loaderOf({
      'law-in-force-master-panel': mixedDates,
      'purcell-litigation-cases': [
        // Lowercase state + mixed-case source_feed + blank case_uid rows must stay distinct.
        lawsuit(' ga ', '2024-10-01', { source_feed: ' Democracy_Docket ', case_uid: '' }),
        lawsuit('ga', '2024-10-02', { source_feed: 'Democracy_Docket', case_uid: '   ' }),
        // Malformed / partial / impossible calendar dates must be rejected.
        lawsuit('GA', '2024-10-XX'),
        lawsuit('GA', '2024-10'),
        lawsuit('GA', '2024-02-31'),
        // D.C. has lawsuits without a matching rule-change entry: must never claim "after changing no rule".
        lawsuit('dc', '2024-10-05', { source_feed: 'Democracy_Docket' }),
        lawsuit('dc', '2024-10-06', { source_feed: 'Democracy_Docket' }),
        lawsuit('dc', '2024-10-07', { source_feed: 'Democracy_Docket' }),
      ],
    }),
  ))!;
  assert.ok(panel);
  assert.match(panel.text, /^Democracy Docket lists 5 lawsuits about voting/);
  assert.match(panel.text, /At least half were in D\.C\.: District of Columbia \(3, rules not recorded\)\./);
  assert.doesNotMatch(panel.text, /District of Columbia \(3, after changing no rule\)/);
  const gaRow = panel.table!.rows.find((r) => r[0]!.text === 'Georgia')!;
  assert.equal(gaRow[1]!.text, '2');
});

test('shows nothing without the rules or without lawsuits', async () => {
  assert.equal(await buildLawsCourtsPanel(makeStore(), loaderOf({})), null);
  assert.equal(await buildLawsCourtsPanel(makeStore(), loaderOf({ 'law-in-force-master-panel': LAWS })), null);
  assert.equal(await buildLawsCourtsPanel(makeStore(), loaderOf({ 'purcell-litigation-cases': [lawsuit('GA', '2024-10-01')] })), null);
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
    const emptyCatalogStore = { ...makeStore(), catalog: { tableMap: new Map() } } as unknown as CoreStore;
    assert.equal(await buildLawsCourtsPanel(emptyCatalogStore), null);
    assert.equal(await buildLawsCourtsPanel(makeStore()), null);
    assert.equal(fetches, 0);
  } finally {
    clearDdkCacheForTest();
  }
});
