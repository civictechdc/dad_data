/**
 * How people who vote in person vote, by state and election since 2006, and whether that leaves paper to check.
 * From Verified Voting's list of election offices. Empty until a release has the table.
 */
import { boolVal, cleanNumeric, str } from './analytics.js';
import { countOf } from './narrative.js';
import { loadOptionalParquetTable } from './sources.js';

export const VOTING_METHODS_TABLE = 'voting-methods-state';

/** One way of voting in one state and election. Each office is in one of them, by what most of its voters use. */
export interface VotingMethod {
  year: number;
  state: string;
  method: string;
  /** Null where Verified Voting has no way of voting for the office. */
  leavesPaper: boolean | null;
  offices: number;
  /** Of those, the offices where some other voters, mostly those with a disability, had a machine without paper. */
  someWithout: number;
  voters: number;
}

export const loadVotingMethods = (): Promise<Array<Record<string, unknown>>> =>
  loadOptionalParquetTable(VOTING_METHODS_TABLE, [
    'Year', 'State_Abbr', 'voting_method', 'leaves_paper', 'offices', 'offices_some_without_paper', 'registered_voters',
  ]);

/** The table's rows by `${year}:${state}`, with the most common way of voting first. */
export function readVotingMethods(rows: Array<Record<string, unknown>> = []): Map<string, VotingMethod[]> {
  const count = (v: unknown) => cleanNumeric(v) ?? 0;
  const methods = rows
    .map((r): VotingMethod => ({
      year: count(r.Year), state: str(r.State_Abbr).toUpperCase(), method: str(r.voting_method), leavesPaper: boolVal(r.leaves_paper),
      offices: count(r.offices), someWithout: Math.max(0, count(r.offices_some_without_paper)), voters: Math.max(0, count(r.registered_voters)),
    }))
    .filter((m) => m.year > 0 && Boolean(m.state) && m.offices > 0)
    .sort((a, b) => b.offices - a.offices);
  const index = new Map<string, VotingMethod[]>();
  for (const m of methods) index.set(`${m.year}:${m.state}`, [...(index.get(`${m.year}:${m.state}`) ?? []), m]);
  return index;
}

export const officesIn = (methods: VotingMethod[]) => methods.reduce((sum, m) => sum + m.offices, 0);
export const votersIn = (methods: VotingMethod[]) => methods.reduce((sum, m) => sum + m.voters, 0);
export const withoutPaper = (methods: VotingMethod[]) => methods.filter((m) => m.leavesPaper === false);

export const ALL_ON_PAPER = 'Yes. Verified Voting, a nonprofit, lists no voting machines without a paper record here.';

/** Whether a state's votes left paper in one election, and how its offices voted. */
export function paperInState(methods: VotingMethod[]): { paper: string; marking: string[] } {
  const offices = officesIn(methods);
  if (offices <= 0) return { paper: 'Not in our tables.', marking: [] };
  const n = (v: number) => v.toLocaleString('en-US');
  const where = (count: number) => (offices === 1 ? 'Here' : count === offices ? `In all ${n(offices)} election offices` : `In ${n(count)} of ${n(offices)} election offices`);
  const none = officesIn(withoutPaper(methods));
  const paperRows = methods.filter((m) => m.leavesPaper === true);
  const paperOffices = officesIn(paperRows);
  const some = paperRows.reduce((sum, m) => sum + m.someWithout, 0);
  const unknown = officesIn(methods.filter((m) => m.leavesPaper === null));
  const paper = none
    ? `Not for every vote. ${where(none)}, voting in person left no paper record.${some ? ` In ${n(some)} more, some voters could use a machine without one.` : ''}`
    : some && paperOffices > 0 && !unknown
      ? `For most votes. ${where(some)}, some voters could use a machine that kept no paper record.`
      : unknown
        ? `Not recorded for ${offices === 1 ? 'this office' : `${n(unknown)} of ${n(offices)} election offices`}.${some && paperOffices > 0 ? ` ${where(some)}, some voters could use a machine that kept no paper record.` : ''}`
        : ALL_ON_PAPER;
  return { paper, marking: methods.map((m) => (offices === 1 ? m.method : `${m.method}: ${n(m.offices)} of ${countOf(offices, 'office')}`)) };
}
