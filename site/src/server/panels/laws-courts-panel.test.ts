import assert from 'node:assert/strict';
import test from 'node:test';
import type { CoreStore } from '../core-store.js';
import type { OptionalTableLoader } from '../bench-context.js';
import { clearDdkCacheForTest, configureDdkClientForTest } from '../ddk-client.js';
import {
  buildLawsCourtsPanel,
  FJC_LATE_FILING_COLUMNS,
  LAW_PANEL_COLUMNS,
  PURCELL_LITIGATION_COLUMNS,
  TRACKED_RULE_COLUMNS,
} from './laws-courts-panel.js';

type Row = Record<string, unknown>;

function makeStore(latestYear = 2024): CoreStore {
  return {
    latestYear,
    statesByAbbr: new Map([
      ['NC', { abbr: 'NC', name: 'North Carolina', isTerritory: false }],
      ['GA', { abbr: 'GA', name: 'Georgia', isTerritory: false }],
      ['PA', { abbr: 'PA', name: 'Pennsylvania', isTerritory: false }],
      ['AZ', { abbr: 'AZ', name: 'Arizona', isTerritory: false }],
      ['DC', { abbr: 'DC', name: 'District of Columbia', isTerritory: false }],
      ['PR', { abbr: 'PR', name: 'Puerto Rico', isTerritory: true }],
    ]),
  } as unknown as CoreStore;
}

function ruleRow(
  abbr: string,
  year: number,
  electionDate: string,
  overrides: Partial<Record<(typeof TRACKED_RULE_COLUMNS)[number], string | null>> = {},
): Row {
  const base: Row = {
    State_Abbr: abbr,
    Year: year,
    election_date: electionDate,
    has_tpm_election_row: true,
  };
  for (const col of TRACKED_RULE_COLUMNS) {
    base[col] = overrides[col] !== undefined ? overrides[col] : 'baseline';
  }
  return base;
}

function loaderOf(tables: Record<string, Row[]>): OptionalTableLoader {
  return async (name, cols) => {
    if (name === 'law-in-force-master-panel') assert.deepEqual(cols, [...LAW_PANEL_COLUMNS]);
    if (name === 'federal-voting-judges-summary') assert.deepEqual(cols, [...FJC_LATE_FILING_COLUMNS]);
    if (name === 'purcell-litigation-cases') assert.deepEqual(cols, [...PURCELL_LITIGATION_COLUMNS]);
    return tables[name] ?? [];
  };
}

test('returns null cleanly when all optional tables are empty', async () => {
  const panel = await buildLawsCourtsPanel(makeStore(), async () => []);
  assert.equal(panel, null);
});

test('separates enacted vs introduced bills, excludes US Congress and territories, and keeps NULLs honest', async () => {
  const panel = await buildLawsCourtsPanel(
    makeStore(2024),
    loaderOf({
      'law-in-force-master-panel': [
        ruleRow('NC', 2022, '2022-11-08', { tpm_mail_receipt_deadline: 'postmark_grace', tpm_voter_identification: 'none', tpm_student_id: null }),
        ruleRow('NC', 2024, '2024-11-05', { tpm_mail_receipt_deadline: 'election_day', tpm_voter_identification: 'non_strict_photo', tpm_student_id: 'some' }),
        ruleRow('GA', 2022, '2022-11-08'),
        ruleRow('GA', 2024, '2024-11-05'),
        // Future incomplete 2026 row must NOT shift anchor away from store.latestYear (2024).
        ruleRow('GA', 2026, '2026-11-03', { tpm_drop_boxes: 'prohibited' }),
        ruleRow('DC', 2022, '2022-11-08', { tpm_mail_cure: 'no_notice' }),
        ruleRow('DC', 2024, '2024-11-05', { tpm_mail_cure: 'notice_and_cure' }),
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
        // Two circuit rows in GA sum cleanly; PR territory excluded.
        { Year: 2024, federal_circuit: '11', State_Abbr: 'GA', fjc_voting_cases_filed_count: 16, purcell_fjc_case_count: 9 },
        { Year: 2024, federal_circuit: 'UNKNOWN', State_Abbr: 'GA', fjc_voting_cases_filed_count: 1, purcell_fjc_case_count: 1 },
        { Year: 2024, federal_circuit: '4', State_Abbr: 'NC', fjc_voting_cases_filed_count: 8, purcell_fjc_case_count: 3 },
        { Year: 2024, federal_circuit: '1', State_Abbr: 'PR', fjc_voting_cases_filed_count: 5, purcell_fjc_case_count: 4 },
        { Year: 2026, federal_circuit: '11', State_Abbr: 'GA', fjc_voting_cases_filed_count: 2, purcell_fjc_case_count: 1 },
      ],
      'purcell-litigation-cases': [
        // FJC rows MUST be excluded from formal Purcell / emergency counts even if flagged.
        { case_uid: 'fjc:1', source_feed: 'fjc_idb_nos_441', State_Abbr: 'NC', Year: 2024, date_filed: '2024-10-15', purcell_mentioned_flag: true, emergency_relief_flag: true },
        // Duplicate case_uid counted once.
        { case_uid: 'dd:1', source_feed: 'democracy_docket', State_Abbr: 'NC', Year: 2024, date_filed: '2024-09-01', purcell_mentioned_flag: false, emergency_relief_flag: true },
        { case_uid: 'dd:1', source_feed: 'democracy_docket', State_Abbr: 'NC', Year: 2024, date_filed: '2024-09-01', purcell_mentioned_flag: false, emergency_relief_flag: true },
        // Post-election filing (after 2024-11-05) excluded from pre-election window.
        { case_uid: 'dd:post', source_feed: 'democracy_docket', State_Abbr: 'NC', Year: 2024, date_filed: '2024-11-20', purcell_mentioned_flag: true, emergency_relief_flag: true },
        // Pre-election formal Purcell mention in AZ.
        { case_uid: 'dd:az', source_feed: 'democracy_docket', State_Abbr: 'AZ', Year: 2024, date_filed: '2024-09-17', purcell_mentioned_flag: true, emergency_relief_flag: false },
        // Null-state SCOTUS row excluded from state counts.
        { case_uid: 'scdb:1', source_feed: 'scdb_2026_01', State_Abbr: null, Year: 2024, date_filed: '2024-10-01', purcell_mentioned_flag: true, emergency_relief_flag: true },
      ],
    }),
  );

  assert.ok(panel);
  assert.equal(panel.id, 'laws-shifts-and-late-cases');
  assert.match(panel.eyebrow, /2022 to 2024/);
  assert.match(panel.heading, /^In 2022–2024,/);
  assert.match(panel.text, /last cycle with full federal survey and court-docket records/);
  assert.match(panel.note!, /omit Verified Voting audit laws and newer election changes shown above/);
  assert.deepEqual(panel.table!.columns, [
    'State',
    'Rules changed (2022–2024)',
    'Enacted bills (NCSL, 2023–2024)',
    'Introduced bills (NCSL, 2023–2024)',
    'FJC 60-day filings (2024)',
    'Purcell text mentions (before 2024 vote)',
    'Emergency filings (before 2024 vote)',
  ]);

  const rowsByState = new Map(panel.table!.rows.map((r) => [r[0]!.text, r]));
  assert.equal(rowsByState.has('Puerto Rico'), false);
  assert.equal(rowsByState.has('US'), false);
  assert.equal(rowsByState.size, 4);

  // NC: tpm_student_id null -> 'some' must NOT count as a change (2, not 3); enacted=6, introduced=48; FJC 60d=3; Purcell=0; emergency=1.
  const nc = rowsByState.get('North Carolina')!;
  assert.equal(nc[0]!.to, '/places/nc');
  assert.deepEqual(nc.slice(1).map((c) => c.text), ['2', '6', '48', '3', '0', '1']);

  // GA: NCSL nulls stay 'Not recorded' (missing: true), never coerced to 0; FJC circuits summed = 10.
  const ga = rowsByState.get('Georgia')!;
  assert.equal(ga[2]!.text, 'Not recorded');
  assert.equal(ga[2]!.missing, true);
  assert.equal(ga[3]!.text, 'Not recorded');
  assert.equal(ga[3]!.missing, true);
  assert.equal(ga[4]!.text, '10');

  // AZ: 1 formal Purcell mention, 0 emergency filings, missing rule shift -> 'Not recorded'.
  const az = rowsByState.get('Arizona')!;
  assert.equal(az[1]!.text, 'Not recorded');
  assert.equal(az[1]!.missing, true);
  assert.equal(az[5]!.text, '1');
  assert.equal(az[6]!.text, '0');

  // Ordered by rule shifts first (NC 2, DC 1, GA 0, AZ null).
  assert.deepEqual(
    panel.table!.rows.map((r) => r[0]!.text),
    ['North Carolina', 'District of Columbia', 'Georgia', 'Arizona'],
  );

  // Explicit separation disclosures in text + note; zero causal or partisan language.
  assert.match(panel.note!, /Introduced bills are not enacted law/);
  assert.match(panel.note!, /filing-timing count, not Purcell orders/);
  assert.match(panel.note!, /excluding FJC dockets/);
  assert.match(panel.note!, /359 federal election bills introduced and 2 enacted/);
  assert.match(panel.note!, /Territories are not included/);
  assert.match(panel.text, /Georgia \(10\)/);
  assert.match(panel.text, /1 case text mentioning the Purcell rule \(Arizona\)/);
  assert.doesNotMatch(`${panel.text} ${panel.note}`, /\bcaused\b|\brestrictiveness\b|\bNaN\b|\bundefined\b/i);
  assert.doesNotMatch(JSON.stringify(panel), /NaN|undefined|null|No years/);
});

test('marks absent FJC and Purcell tables as Not recorded instead of coercing to zero', async () => {
  const panel = await buildLawsCourtsPanel(
    makeStore(2024),
    loaderOf({
      'law-in-force-master-panel': [
        ruleRow('NC', 2022, '2022-11-08', { tpm_early_voting: 'none' }),
        ruleRow('NC', 2024, '2024-11-05', { tpm_early_voting: 'available' }),
      ],
    }),
  );
  assert.ok(panel);
  const nc = panel.table!.rows[0]!;
  assert.equal(nc[1]!.text, '1');
  for (const idx of [2, 3, 4, 5, 6]) {
    assert.equal(nc[idx]!.text, 'Not recorded');
    assert.equal(nc[idx]!.missing, true);
  }
  assert.doesNotMatch(JSON.stringify(panel), /NaN|undefined|null|No years/);
});

test('falls back cleanly when law-in-force-master-panel is absent and notes off-table FJC leader', async () => {
  const extraStates = Array.from({ length: 11 }, (_, i) => `S${i}`);
  const store = {
    latestYear: 2024,
    statesByAbbr: new Map([
      ['GA', { abbr: 'GA', name: 'Georgia', isTerritory: false }],
      ...extraStates.map((s, i) => [s, { abbr: s, name: `State ${i}`, isTerritory: false }] as const),
    ]),
  } as unknown as CoreStore;

  const panel = await buildLawsCourtsPanel(
    store,
    loaderOf({
      'law-in-force-master-panel': [
        ruleRow('GA', 2022, '2022-11-08'),
        ruleRow('GA', 2024, '2024-11-05'),
        ...extraStates.flatMap((s) => [
          ruleRow(s, 2022, '2022-11-08', { tpm_drop_boxes: 'none' }),
          ruleRow(s, 2024, '2024-11-05', { tpm_drop_boxes: 'required' }),
        ]),
      ],
      'federal-voting-judges-summary': [
        { Year: 2024, federal_circuit: '11', State_Abbr: 'GA', fjc_voting_cases_filed_count: 17, purcell_fjc_case_count: 10 },
      ],
    }),
  );
  assert.ok(panel);
  assert.equal(panel.table!.rows.length, 10);
  assert.match(panel.note!, /Not shown in the top 10 by rule shifts: Georgia had 10 FJC 60-day filings/);

  // Without law-in-force-master-panel at all, panel still renders from FJC filings alone.
  const fjcOnly = await buildLawsCourtsPanel(
    makeStore(2024),
    loaderOf({
      'federal-voting-judges-summary': [
        { Year: 2024, federal_circuit: '11', State_Abbr: 'GA', fjc_voting_cases_filed_count: 10, purcell_fjc_case_count: 4 },
      ],
    }),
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
