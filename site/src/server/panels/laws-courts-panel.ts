/**
 * `/topics/laws`: did states that had changed a voting rule get more lawsuits in the last 60 days before the election?
 * Rules come from `law-in-force-master-panel` (compared by `rulesChangedBetween`), lawsuits from Democracy Docket's
 * list in `purcell-litigation-cases`, and bills from `state-election-legislation`. The lawsuits are counted by the day
 * they were filed. That table's flags for urgent cases and for Purcell only search its short texts for words, so they
 * say nothing about when a case was filed or what it is about.
 */
import { cleanNumeric } from '../analytics.js';
import type { OptionalTableLoader } from '../bench-context.js';
import { boolVal, is50StateOrDc, str, type CoreStore } from '../core-store.js';
import { isIsoDay } from '../law-status.js';
import { countOf, countStates, joinWords } from '../narrative.js';
import { RULE_COLUMNS, rulesChangedBetween } from '../rule-changes.js';
import { loadOptionalParquetTable } from '../sources.js';
import type { DataPanel } from '../types.js';

type Row = Record<string, unknown>;
type PanelCell = NonNullable<DataPanel['table']>['rows'][number][number];

const MAX_ROWS = 10;
const LAST_DAYS = 60;
const DAY = 86_400_000;
/** The only list in the table that goes on after 2020 and has both state and federal courts. */
const LAWSUIT_LIST = 'democracy_docket';
const AUDIT_RULE_LABEL = 'Checking results after the election';
const AUDIT_COLUMNS = new Set(['vv_audit_statute_required_flag', 'vv_rla_authorized_or_required_flag']);
const TRACKED_RULE_COLUMNS = RULE_COLUMNS.filter((c) => c !== 'State_Abbr' && c !== 'Year' && !AUDIT_COLUMNS.has(c));

export const LAW_PANEL_COLUMNS = [...RULE_COLUMNS.filter((c) => !AUDIT_COLUMNS.has(c)), 'election_date', 'has_tpm_election_row'] as const;
export const LEGISLATION_COLUMNS = ['Year', 'State_Abbr', 'ncsl_enacted_count'] as const;
export const FEDERAL_COURT_COLUMNS = ['Year', 'State_Abbr', 'purcell_fjc_case_count'] as const;
export const LAWSUIT_COLUMNS = ['case_uid', 'source_feed', 'State_Abbr', 'date_filed', 'topics'] as const;

const n = (v: number) => v.toLocaleString('en-US');
const abbrOf = (v: unknown): string => str(v).trim().toUpperCase();
const isoDate = (v: unknown): string => {
  if (v instanceof Date) return Number.isNaN(v.getTime()) ? '' : v.toISOString().slice(0, 10);
  const raw = str(v).trim();
  const day = raw.length === 10 || raw[10] === 'T' || raw[10] === ' ' ? raw.slice(0, 10) : raw;
  return isIsoDay(day) ? day : '';
};
const countCell = (v: number | null): PanelCell => (v === null ? { text: 'Not recorded', missing: true } : { text: n(v), sort: v });
const normalizeRuleValue = (v: unknown): string | number | null => {
  if (typeof v === 'number') return Number.isFinite(v) ? v : null;
  const s = str(v).trim();
  return !s || s.toLowerCase() === 'unknown' ? null : s;
};

/** How many rules each state changed between two elections, for the states with rules on both days. */
function ruleChanges(store: CoreStore, rows: readonly Row[], before: number, year: number): Map<string, number> {
  const inYear = (y: number) => new Set(rows.filter((r) => cleanNumeric(r.Year) === y).map((r) => abbrOf(r.State_Abbr)));
  const then = inYear(before);
  const changes = new Map([...inYear(year)].filter((abbr) => then.has(abbr)).map((abbr) => [abbr, 0]));
  const cleaned = rows.map((r) => ({
    State_Abbr: abbrOf(r.State_Abbr), Year: cleanNumeric(r.Year), ...Object.fromEntries(TRACKED_RULE_COLUMNS.map((c) => [c, normalizeRuleValue(r[c])])),
  }));
  for (const c of rulesChangedBetween(cleaned, store.lawEvents ?? [], before, year)) {
    if (c.rule !== AUDIT_RULE_LABEL && changes.has(c.abbr)) changes.set(c.abbr, changes.get(c.abbr)! + 1);
  }
  return changes;
}

/** The lawsuits on the list that were filed in the last days before an election, Election Day included. */
function lateLawsuits(store: CoreStore, rows: readonly Row[], electionDate: string) {
  if (!isIsoDay(electionDate)) return { total: 0, byState: new Map<string, number>(), subject: undefined };
  const first = new Date(Date.parse(`${electionDate}T00:00:00Z`) - LAST_DAYS * DAY).toISOString().slice(0, 10);
  const seen = new Map<string, { abbr: string; topics: string }>();
  let blankUidSeq = 0;
  for (const r of rows) {
    const filed = isoDate(r.date_filed);
    const abbr = abbrOf(r.State_Abbr);
    const feed = str(r.source_feed).trim().toLowerCase();
    if (feed !== LAWSUIT_LIST || !isIsoDay(filed) || filed < first || filed > electionDate || !is50StateOrDc(store, abbr)) continue;
    const uid = str(r.case_uid).trim();
    const key = uid ? `uid:${uid}` : `blank:${(blankUidSeq += 1)}`;
    seen.set(key, { abbr, topics: str(r.topics) });
  }
  const count = (keys: readonly string[]) => keys.reduce((m, k) => m.set(k, (m.get(k) ?? 0) + 1), new Map<string, number>());
  const cases = [...seen.values()];
  const subjects = count(cases.flatMap((c) => c.topics.split(';').map((t) => t.trim()).filter(Boolean)));
  return {
    total: cases.length,
    byState: count(cases.map((c) => c.abbr)),
    subject: [...subjects].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))[0],
  };
}

/** The fewest states that together have at least half of the lawsuits. */
function halfIn(byState: ReadonlyMap<string, number>, total: number): Array<[string, number]> {
  const out: Array<[string, number]> = [];
  let sum = 0;
  for (const entry of [...byState].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))) {
    if (sum * 2 >= total) break;
    out.push(entry);
    sum += entry[1];
  }
  return out;
}

/** Lawsuits filed shortly before the election, next to the rules each state had changed. */
export async function buildLawsCourtsPanel(
  store: CoreStore,
  loadOptional: OptionalTableLoader = loadOptionalParquetTable,
): Promise<DataPanel | null> {
  const readTable = (alias: string, columns: readonly string[]) =>
    loadOptional === loadOptionalParquetTable && !store.catalog?.tableMap?.has(alias)
      ? Promise.resolve<Row[]>([])
      : loadOptional(alias, [...columns]);
  const [lawRows, billRows, courtRows, caseRows] = await Promise.all([
    readTable('law-in-force-master-panel', LAW_PANEL_COLUMNS),
    readTable('state-election-legislation', LEGISLATION_COLUMNS),
    readTable('federal-voting-judges-summary', FEDERAL_COURT_COLUMNS),
    readTable('purcell-litigation-cases', LAWSUIT_COLUMNS),
  ]);

  const year = store.latestYear;
  const before = year - 2;
  const laws = lawRows.filter((r) => boolVal(r.has_tpm_election_row) === true && is50StateOrDc(store, abbrOf(r.State_Abbr)) && [before, year].includes(cleanNumeric(r.Year) ?? 0));
  const electionDate = laws.filter((r) => cleanNumeric(r.Year) === year).map((r) => isoDate(r.election_date)).find(isIsoDay);
  if (!electionDate) return null;
  const changes = ruleChanges(store, laws, before, year);
  const late = lateLawsuits(store, caseRows, electionDate);
  if (!changes.size || !late.total) return null;

  const states = [...changes.keys()];
  const lawsuits = (abbr: string) => late.byState.get(abbr) ?? 0;
  const sum = (abbrs: readonly string[]) => abbrs.reduce((total, abbr) => total + lawsuits(abbr), 0);
  const changed = states.filter((abbr) => changes.get(abbr)! > 0), same = states.filter((abbr) => !changes.get(abbr));
  const each = (abbrs: readonly string[]) => (sum(abbrs) / abbrs.length).toFixed(1);
  const name = (abbr: string) => store.statesByAbbr.get(abbr)?.name ?? abbr;
  const rules = (abbr: string): string => {
    const ruleCount = changes.get(abbr);
    if (ruleCount === undefined) return 'rules not recorded';
    return `after changing ${ruleCount ? countOf(ruleCount, 'rule') : 'no rule'}`;
  };
  const half = halfIn(late.byState, late.total);
  const halfStates = countStates(half.map(([abbr]) => abbr));
  const halfLabel = halfStates === '1 state' ? 'one state' : halfStates;

  const passed = (abbr: string): number | null => {
    const counts = billRows
      .filter((r) => abbrOf(r.State_Abbr) === abbr && [year - 1, year].includes(cleanNumeric(r.Year) ?? 0))
      .map((r) => cleanNumeric(r.ncsl_enacted_count))
      .filter((v): v is number => v !== null);
    return counts.length ? counts.reduce((a, b) => a + b, 0) : null;
  };
  const federal = courtRows.filter((r) => cleanNumeric(r.Year) === year && is50StateOrDc(store, abbrOf(r.State_Abbr)));
  const federalCases = federal.reduce((total, r) => total + (cleanNumeric(r.purcell_fjc_case_count) ?? 0), 0);
  const shown = [...states].sort((a, b) => lawsuits(b) - lawsuits(a) || changes.get(b)! - changes.get(a)! || name(a).localeCompare(name(b))).slice(0, MAX_ROWS);

  return {
    id: 'laws-shifts-and-late-cases',
    eyebrow: `Lawsuits on Democracy Docket's list and voting rules, ${before} to ${year}`,
    heading: `Did states with new voting rules get more lawsuits just before the ${year} election?`,
    text:
      `Democracy Docket lists ${countOf(late.total, 'lawsuit')} about voting from the last ${LAST_DAYS} days before the ${year} election. ` +
      (changed.length && same.length
        ? `${countStates(changed)} had changed a voting rule since ${before}, and got ${n(sum(changed))} of them, about ${each(changed)} each. ${countStates(same)} had changed none, and got ${n(sum(same))}, about ${each(same)} each. `
        : '') +
      `At least half were in ${halfLabel}: ${joinWords(half.map(([abbr, count]) => `${name(abbr)} (${n(count)}, ${rules(abbr)})`))}.` +
      (late.subject ? ` The most common subject was ${late.subject[0].toLowerCase()} (${n(late.subject[1])}).` : ''),
    table: {
      columns: ['State', `Lawsuits in the last ${LAST_DAYS} days`, `Rules changed, ${before} to ${year}`, `Bills passed, ${year - 1} and ${year}`],
      rows: shown.map((abbr) => [{ text: name(abbr), to: `/places/${abbr.toLowerCase()}` }, countCell(lawsuits(abbr)), countCell(changes.get(abbr)!), countCell(passed(abbr))]),
    },
    note: [
      "Democracy Docket is a website that follows lawsuits about elections, in state and federal courts. It chooses which ones it lists, so some are missing. One dispute can lead to several lawsuits.",
      federalCases ? `The records of the federal courts have ${countOf(federalCases, 'voting-rights lawsuit')} filed with federal trial courts in the same ${LAST_DAYS} days. The two lists overlap.` : '',
      'A lawsuit can be about something else than a changed rule, such as a decision by an election office. The rules are the ones this page follows, without those on checking results.',
      'The National Conference of State Legislatures counts the bills, and some bills change none of these rules.',
    ].filter(Boolean).join(' '),
    link: { label: 'Open the list of lawsuits', to: '/data/purcell-litigation-cases' },
  };
}
