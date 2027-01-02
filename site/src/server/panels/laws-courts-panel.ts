/**
 * Cross-cycle synthesis panel for `/topics/laws`: Election Day voting-rule shifts
 * (`law-in-force-master-panel`), enacted vs. introduced state election bills
 * (`state-election-legislation`), 60-day pre-election federal trial-court filing counts
 * (`federal-voting-judges-summary`), and separate litigation-record Purcell / emergency-relief
 * counts (`purcell-litigation-cases`, excluding FJC dockets).
 * Pure functional transforms with DI-injectable optional Parquet loader; zero global side effects.
 */
import { cleanNumeric } from '../analytics.js';
import { STATE_LEGISLATION_PANEL_COLUMNS, type OptionalTableLoader } from '../bench-context.js';
import { boolVal, is50StateOrDc, str, type CoreStore } from '../core-store.js';
import { countOf, joinWords } from '../narrative.js';
import { loadOptionalParquetTable } from '../sources.js';
import type { DataPanel } from '../types.js';

type Row = Record<string, unknown>;
type PanelCell = NonNullable<DataPanel['table']>['rows'][number][number];

const MAX_ROWS = 10;
const ISO_DATE_RE = /^\d{4}-\d{2}-\d{2}$/;
const FJC_SOURCE_FEED = 'fjc_idb_nos_441';

/** The 16 core Times, Places and Manner voting rules tracked on Election Day. */
export const TRACKED_RULE_COLUMNS = [
  'tpm_mail_eligibility',
  'tpm_mail_automatic',
  'tpm_mail_receipt_deadline',
  'tpm_drop_boxes',
  'tpm_ballot_return_assistance',
  'tpm_voter_identification',
  'tpm_student_id',
  'tpm_early_voting',
  'tpm_same_day_registration',
  'tpm_automatic_registration',
  'tpm_online_registration',
  'tpm_felony_restoration',
  'tpm_no_dpoc',
  'tpm_mail_cure',
  'tpm_no_witness',
  'tpm_permanent_mail_list',
] as const;

export const LAW_PANEL_COLUMNS = ['State_Abbr', 'Year', 'election_date', 'has_tpm_election_row', ...TRACKED_RULE_COLUMNS] as const;
export const FJC_LATE_FILING_COLUMNS = ['Year', 'federal_circuit', 'State_Abbr', 'fjc_voting_cases_filed_count', 'purcell_fjc_case_count'] as const;
export const PURCELL_LITIGATION_COLUMNS = ['case_uid', 'source_feed', 'State_Abbr', 'Year', 'date_filed', 'purcell_mentioned_flag', 'emergency_relief_flag'] as const;

interface CycleChoice {
  prevYear: number;
  currYear: number;
  prevElectionDate: string | null;
  currElectionDate: string | null;
}

const n = (v: number) => Math.round(v).toLocaleString('en-US');
const statePath = (abbr: string) => `/places/${abbr.toLowerCase()}`;
const nameOf = (store: CoreStore, abbr: string) => store.statesByAbbr.get(abbr)?.name ?? abbr;
const countCell = (v: number | null): PanelCell => (v !== null ? { text: n(v), sort: v } : { text: 'Not recorded', missing: true });
const cleanRuleValue = (v: unknown): string | null => {
  const s = str(v).trim().toLowerCase();
  return !s || s === 'unknown' ? null : s;
};
const isoDate = (v: unknown): string | null => {
  const s = str(v).trim().slice(0, 10);
  return ISO_DATE_RE.test(s) ? s : null;
};
const isFederalCongressRow = (r: Row): boolean =>
  boolVal(r.is_federal_congress) === true || str(r.jurisdiction_code).trim().toUpperCase() === 'US';
const sumOptional = (rows: Row[], col: string): number | null => {
  const nums = rows.map((r) => cleanNumeric(r[col])).filter((v): v is number => v !== null);
  return nums.length > 0 ? nums.reduce((sum, v) => sum + v, 0) : null;
};

function pickCycle(store: CoreStore, lawRows: Row[], legRows: Row[], fjcRows: Row[]): CycleChoice | null {
  const tpmDates = new Map<number, string | null>();
  for (const r of lawRows) {
    const yr = cleanNumeric(r.Year);
    if (!yr || yr % 2 !== 0 || boolVal(r.has_tpm_election_row) !== true || !is50StateOrDc(store, str(r.State_Abbr))) continue;
    if (!tpmDates.get(yr)) tpmDates.set(yr, isoDate(r.election_date));
  }
  const tpmYears = [...tpmDates.keys()].sort((a, b) => a - b);
  if (tpmYears.length >= 2) {
    const currYear = tpmYears.includes(store.latestYear) && tpmYears[0]! < store.latestYear ? store.latestYear : tpmYears.at(-1)!;
    const prevYear = [...tpmYears].reverse().find((y) => y < currYear)!;
    return { prevYear, currYear, prevElectionDate: tpmDates.get(prevYear) ?? null, currElectionDate: tpmDates.get(currYear) ?? null };
  }
  const evenYears = new Set<number>();
  for (const r of [...fjcRows, ...legRows]) {
    const yr = cleanNumeric(r.Year);
    if (yr && yr % 2 === 0 && !isFederalCongressRow(r) && is50StateOrDc(store, str(r.State_Abbr))) evenYears.add(yr);
  }
  const sorted = [...evenYears].sort((a, b) => a - b);
  if (sorted.length === 0) return null;
  const currYear = sorted.includes(store.latestYear) ? store.latestYear : sorted.at(-1)!;
  return { prevYear: currYear - 2, currYear, prevElectionDate: null, currElectionDate: null };
}

function computeRuleShifts(store: CoreStore, lawRows: Row[], prevYear: number, currYear: number) {
  const prevByState = new Map<string, Row>();
  const currByState = new Map<string, Row>();
  for (const r of lawRows) {
    const abbr = str(r.State_Abbr).toUpperCase();
    if (boolVal(r.has_tpm_election_row) !== true || !is50StateOrDc(store, abbr)) continue;
    const yr = cleanNumeric(r.Year);
    if (yr === prevYear) prevByState.set(abbr, r);
    else if (yr === currYear) currByState.set(abbr, r);
  }
  const shifts = new Map<string, { changed: number; compared: number }>();
  for (const [abbr, curr] of currByState) {
    const prev = prevByState.get(abbr);
    if (!prev) continue;
    let changed = 0;
    let compared = 0;
    for (const col of TRACKED_RULE_COLUMNS) {
      const a = cleanRuleValue(prev[col]);
      const b = cleanRuleValue(curr[col]);
      if (a === null || b === null) continue;
      compared += 1;
      if (a !== b) changed += 1;
    }
    if (compared > 0) shifts.set(abbr, { changed, compared });
  }
  return shifts;
}

function computeBillTotals(store: CoreStore, legRows: Row[], years: [number, number]) {
  const byStateRows = new Map<string, Row[]>();
  const congressRows: Row[] = [];
  for (const r of legRows) {
    const yr = cleanNumeric(r.Year);
    if (yr !== years[0] && yr !== years[1]) continue;
    if (isFederalCongressRow(r)) {
      congressRows.push(r);
      continue;
    }
    const abbr = str(r.State_Abbr).toUpperCase();
    if (!is50StateOrDc(store, abbr)) continue;
    byStateRows.set(abbr, [...(byStateRows.get(abbr) ?? []), r]);
  }
  const byState = new Map(
    [...byStateRows].map(([abbr, rows]) => [
      abbr,
      { ncslIntroduced: sumOptional(rows, 'ncsl_bill_count'), ncslEnacted: sumOptional(rows, 'ncsl_enacted_count') },
    ]),
  );
  const congress = congressRows.length > 0
    ? { legiscanIntroduced: sumOptional(congressRows, 'legiscan_bill_count'), legiscanEnacted: sumOptional(congressRows, 'legiscan_enacted_count') }
    : null;
  return { byState, congress };
}

function computeFjcLateFilings(store: CoreStore, fjcRows: Row[], currYear: number) {
  const byState = new Map<string, number>();
  let hasCycleRows = false;
  let totalLate = 0;
  for (const r of fjcRows) {
    const abbr = str(r.State_Abbr).toUpperCase();
    if (cleanNumeric(r.Year) !== currYear || !is50StateOrDc(store, abbr)) continue;
    hasCycleRows = true;
    const late = cleanNumeric(r.purcell_fjc_case_count) ?? 0;
    byState.set(abbr, (byState.get(abbr) ?? 0) + late);
    totalLate += late;
  }
  return { byState, hasCycleRows, totalLate };
}

function computeLitigationCounts(store: CoreStore, purcellRows: Row[], cycle: CycleChoice, legYears: [number, number]) {
  const seen = new Set<string>();
  const purcellByState = new Map<string, number>();
  const emergencyByState = new Map<string, number>();
  const useExactDates = Boolean(cycle.prevElectionDate && cycle.currElectionDate);
  let hasData = false;
  let totalPurcell = 0;
  let totalEmergency = 0;

  for (const r of purcellRows) {
    // Strictly exclude FJC filing-only dockets so they never blend with text-based Purcell / emergency records.
    if (str(r.source_feed).trim().toLowerCase() === FJC_SOURCE_FEED) continue;
    hasData = true;
    const uid = str(r.case_uid).trim();
    if (uid) {
      if (seen.has(uid)) continue;
      seen.add(uid);
    }
    const filed = isoDate(r.date_filed);
    const yr = cleanNumeric(r.Year);
    const inWindow = useExactDates
      ? filed !== null && filed > cycle.prevElectionDate! && filed <= cycle.currElectionDate!
      : yr === legYears[0] || yr === legYears[1];
    const abbr = str(r.State_Abbr).toUpperCase();
    if (!inWindow || !is50StateOrDc(store, abbr)) continue;
    if (boolVal(r.purcell_mentioned_flag) === true) {
      purcellByState.set(abbr, (purcellByState.get(abbr) ?? 0) + 1);
      totalPurcell += 1;
    }
    if (boolVal(r.emergency_relief_flag) === true) {
      emergencyByState.set(abbr, (emergencyByState.get(abbr) ?? 0) + 1);
      totalEmergency += 1;
    }
  }
  return { purcellByState, emergencyByState, hasData, totalPurcell, totalEmergency, useExactDates };
}

/**
 * Builds the `/topics/laws` cross-cycle synthesis panel pairing Election Day voting-rule shifts,
 * enacted vs. introduced NCSL election bills, 60-day pre-election FJC filing counts, and separate
 * formal Purcell-mention / emergency-relief counts.
 */
export async function buildLawsCourtsPanel(
  store: CoreStore,
  loadOptional: OptionalTableLoader = loadOptionalParquetTable,
): Promise<DataPanel | null> {
  const readTable = (alias: string, columns: readonly string[]) =>
    loadOptional === loadOptionalParquetTable && !store.catalog?.tableMap?.has(alias)
      ? Promise.resolve<Row[]>([])
      : loadOptional(alias, [...columns]);
  const [lawRows, legRows, fjcRows, purcellRows] = await Promise.all([
    readTable('law-in-force-master-panel', LAW_PANEL_COLUMNS),
    readTable('state-election-legislation', STATE_LEGISLATION_PANEL_COLUMNS),
    readTable('federal-voting-judges-summary', FJC_LATE_FILING_COLUMNS),
    readTable('purcell-litigation-cases', PURCELL_LITIGATION_COLUMNS),
  ]);
  const cycle = pickCycle(store, lawRows, legRows, fjcRows);
  if (!cycle) return null;

  const legYears: [number, number] = [cycle.currYear - 1, cycle.currYear];
  const shifts = computeRuleShifts(store, lawRows, cycle.prevYear, cycle.currYear);
  const bills = computeBillTotals(store, legRows, legYears);
  const fjc = computeFjcLateFilings(store, fjcRows, cycle.currYear);
  const lit = computeLitigationCounts(store, purcellRows, cycle, legYears);
  const states = new Set([...shifts.keys(), ...bills.byState.keys(), ...fjc.byState.keys(), ...lit.purcellByState.keys(), ...lit.emergencyByState.keys()]);
  if (states.size === 0) return null;

  const entries = [...states]
    .map((abbr) => ({
      abbr,
      rulesChanged: shifts.get(abbr)?.changed ?? null,
      ncslEnacted: bills.byState.get(abbr)?.ncslEnacted ?? null,
      ncslIntroduced: bills.byState.get(abbr)?.ncslIntroduced ?? null,
      fjcLate: fjc.hasCycleRows ? (fjc.byState.get(abbr) ?? 0) : null,
      purcellMentions: lit.hasData ? (lit.purcellByState.get(abbr) ?? 0) : null,
      emergencyFilings: lit.hasData ? (lit.emergencyByState.get(abbr) ?? 0) : null,
    }))
    .filter((e) => (e.rulesChanged ?? 0) > 0 || (e.fjcLate ?? 0) > 0 || (e.ncslEnacted ?? 0) > 0 || (e.emergencyFilings ?? 0) > 0 || (e.purcellMentions ?? 0) > 0)
    .sort((a, b) =>
      (b.rulesChanged ?? -1) - (a.rulesChanged ?? -1) ||
      (b.fjcLate ?? -1) - (a.fjcLate ?? -1) ||
      (b.emergencyFilings ?? -1) - (a.emergencyFilings ?? -1) ||
      (b.ncslEnacted ?? -1) - (a.ncslEnacted ?? -1) ||
      a.abbr.localeCompare(b.abbr),
    );
  if (entries.length === 0) return null;

  const shown = entries.slice(0, MAX_ROWS);
  const shownAbbrs = new Set(shown.map((e) => e.abbr));
  const statesShifted = [...shifts.values()].filter((s) => s.changed > 0).length;
  const totalRuleChanges = [...shifts.values()].reduce((sum, s) => sum + s.changed, 0);
  const fjcLeaders = [...fjc.byState.entries()].filter(([, c]) => c > 0).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0])).slice(0, 2);
  const purcellStates = [...lit.purcellByState.entries()].filter(([, c]) => c > 0).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0])).map(([a]) => nameOf(store, a));
  const cycleLabel = `${legYears[0]}–${legYears[1]}`;
  const litWindow = lit.useExactDates ? `before ${cycle.currYear} vote` : cycleLabel;

  const introParts = [
    shifts.size > 0
      ? `Across ${n(shifts.size)} places (states and D.C.) in the ${cycle.prevYear}–${cycle.currYear} cycle — the last cycle with full federal survey and court-docket records — ${statesShifted} changed at least one of ${TRACKED_RULE_COLUMNS.length} tracked rules (${n(totalRuleChanges)} rule changes total).`
      : '',
    fjc.hasCycleRows
      ? `In the final 60 days before Election Day ${cycle.currYear}, ${countOf(fjc.totalLate, 'federal voting-rights case')} ${fjc.totalLate === 1 ? 'was' : 'were'} filed in trial courts${fjcLeaders.length > 0 ? ` — led by ${joinWords(fjcLeaders.map(([a, c]) => `${nameOf(store, a)} (${n(c)})`))}` : ''}.`
      : '',
    lit.hasData
      ? `Separate litigation records ${lit.useExactDates ? `before Election Day ${cycle.currYear}` : `in ${cycleLabel}`} list ${n(lit.totalEmergency)} emergency-relief filings and ${countOf(lit.totalPurcell, 'case text')} mentioning the Purcell rule${purcellStates.length > 0 ? ` (${joinWords(purcellStates)})` : ''}.`
      : '',
  ].filter(Boolean);

  const extraLeads = fjcLeaders.filter(([abbr]) => !shownAbbrs.has(abbr));
  const notes = [
    'Introduced bills are not enacted law. The two bill columns come from the National Conference of State Legislatures (NCSL), which picks the bills it tracks; a few enacted measures are resolutions that do not make law.',
    `FJC 60-day filings count federal voting-rights lawsuits filed in the 60 days before Election Day ${cycle.currYear}. They are a filing-timing count, not Purcell orders: Federal Judicial Center dockets do not record whether a judge cited the Purcell rule or granted emergency relief.`,
    lit.useExactDates
      ? `Purcell text mentions and emergency-relief filings come from a separate litigation list (excluding FJC dockets) filed after ${cycle.prevElectionDate} through ${cycle.currElectionDate}.`
      : 'Purcell text mentions and emergency-relief filings come from a separate litigation list (excluding FJC dockets).',
    `Rule changes count how many of 16 core rules differed between the two Election Days (Times, Places and Manner) in ${cycle.prevYear}–${cycle.currYear}. They omit Verified Voting audit laws and newer election changes shown above, do not label laws as easier or harder, and omit rules that started and ended in between.`,
    ...(bills.congress && (bills.congress.legiscanIntroduced !== null || bills.congress.legiscanEnacted !== null)
      ? [`Congress is kept separate from the states: in ${cycleLabel}, LegiScan (CC BY 4.0) recorded ${bills.congress.legiscanIntroduced !== null ? n(bills.congress.legiscanIntroduced) : 'no count of'} federal election bills introduced and ${bills.congress.legiscanEnacted !== null ? n(bills.congress.legiscanEnacted) : 'no count of'} enacted (NCSL tracks states only).`]
      : []),
    ...(extraLeads.length > 0 ? [`Not shown in the top ${MAX_ROWS} by rule shifts: ${joinWords(extraLeads.map(([a, c]) => `${nameOf(store, a)} had ${countOf(c, 'FJC 60-day filing')}`))}.`] : []),
    'Territories are not included in this comparison.',
  ];

  return {
    id: 'laws-shifts-and-late-cases',
    eyebrow: `Voting rules, NCSL bills, FJC dockets and litigation records, ${cycle.prevYear} to ${cycle.currYear}`,
    heading: `In ${cycle.prevYear}–${cycle.currYear}, where did voting rules shift most alongside late federal lawsuits?`,
    text: introParts.join(' '),
    table: {
      columns: [
        'State',
        `Rules changed (${cycle.prevYear}–${cycle.currYear})`,
        `Enacted bills (NCSL, ${cycleLabel})`,
        `Introduced bills (NCSL, ${cycleLabel})`,
        `FJC 60-day filings (${cycle.currYear})`,
        `Purcell text mentions (${litWindow})`,
        `Emergency filings (${litWindow})`,
      ],
      rows: shown.map((e) => [
        { text: nameOf(store, e.abbr), to: statePath(e.abbr) },
        countCell(e.rulesChanged),
        countCell(e.ncslEnacted),
        countCell(e.ncslIntroduced),
        countCell(e.fjcLate),
        countCell(e.purcellMentions),
        countCell(e.emergencyFilings),
      ]),
    },
    note: notes.join(' '),
    link: { label: 'Open voting rules by election year', to: '/data/law-in-force-master-panel' },
  };
}
