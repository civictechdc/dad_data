// Survey counts that sit on the wrong place's row in the federal file, or that can't be right next to the elections
// before and after. The site leaves them out, with every rate worked out from them, and says why.
// The list is answers/assets/corrections.csv. Each error has a line in
// answers/assets/upstream_errata.csv with the evidence.

import { erratumMatchesPlace } from './analytics.js';
import { loadCorrections } from './sources.js';

/** "removed", "ballots" and so on are one count each. "mail" and "polling" stand for a whole group of them. */
export type HeldCount =
  | 'registered'
  | 'active'
  | 'removed'
  | 'removed_not_voting'
  | 'ballots'
  | 'election_day'
  | 'mail'
  | 'mail_sent'
  | 'mail_returned'
  | 'mail_rejected'
  | 'polling'
  | 'polling_places'
  | 'poll_workers'
  | 'drop_boxes'
  | 'provisional';

export interface HeldBack {
  /** The lines in the known-error list that hold the evidence. */
  erratumIds: string[];
  counts: HeldCount[];
  /** Why the numbers are missing, in a sentence or two for the reader. */
  note: string;
  /** The state's own counts, which the site shows in place of the survey's. The errata line names their source. */
  official?: OfficialCounts;
}

export type OfficialCounts = Partial<Record<'ballots' | 'mail_rejected', number>>;

interface HeldBackRule {
  erratumId: string;
  stateAbbr: string;
  year: number;
  /** "rows": the row holds another place's numbers. "size": the number itself is wrong. */
  cause: 'rows' | 'size';
  counts: HeldCount[];
  /** Towns, and counties that report as one place, by id. */
  places: string[];
  /** The same places by the survey's own code, or by name where the survey gives no code. */
  offices: string[];
  /** Counties by 5-digit code whose total is wrong because of the towns above. */
  countyTotals: string[];
  /** Set when the errors move the state's totals of these counts by about 1% or more. */
  stateTotalWrong: boolean;
  /** The state's own number for this rule's one count, by place. The state's total is under its abbreviation. */
  official: Map<string, number>;
}

/** The survey columns behind each count. A count is wrong when a correction covers all of them. */
const COUNT_COLUMNS: Record<HeldCount, string[]> = {
  registered: ['regist_tot'],
  active: ['regist_actv'],
  removed: ['remov_tot'],
  removed_not_voting: ['remov_novote'],
  ballots: ['turnout_tot'],
  election_day: ['turnout_ed'],
  mail: ['mail_trans_tot', 'mail_ret', 'mail_rej_tot'],
  mail_sent: ['mail_trans_tot'],
  mail_returned: ['mail_ret'],
  mail_rejected: ['mail_rej_tot'],
  polling: ['pollplace_ed_tot', 'pworker_tot', 'dropbox_tot', 'prov_rej'],
  polling_places: ['pollplace_ed_tot'],
  poll_workers: ['pworker_tot'],
  drop_boxes: ['dropbox_tot'],
  provisional: ['prov_rej'],
};

/** The wider counts that a note names in place of each narrow one. */
const PART_OF: Partial<Record<HeldCount, HeldCount[]>> = {
  active: ['registered'],
  removed_not_voting: ['removed'],
  election_day: ['ballots'],
  mail_sent: ['mail'],
  mail_returned: ['mail'],
  mail_rejected: ['mail'],
  polling_places: ['polling'],
  poll_workers: ['polling', 'ballots'],
  drop_boxes: ['polling'],
  provisional: ['polling'],
};

/** A pattern is one column, or the start of several with a star after it. */
const covers = (pattern: string, column: string) => (pattern.endsWith('*') ? column.startsWith(pattern.slice(0, -1)) : pattern === column);

function countsIn(patterns: string[]): HeldCount[] {
  return (Object.keys(COUNT_COLUMNS) as HeldCount[]).filter((count) =>
    COUNT_COLUMNS[count].every((column) => patterns.some((pattern) => covers(pattern, column))),
  );
}

const widest = (counts: HeldCount[]) => counts.filter((count) => !PART_OF[count]?.some((wider) => counts.includes(wider)));

/** The table has one line per place. Lines for one error that hold back the same counts belong together. */
function readRules(): HeldBackRule[] {
  const rules = new Map<string, HeldBackRule>();
  for (const line of loadCorrections()) {
    const key = `${line.erratum_id}:${line.columns}:${line.action}`;
    let rule = rules.get(key);
    if (!rule) {
      rule = {
        erratumId: line.erratum_id!,
        stateAbbr: line.State_Abbr!,
        year: Number(line.Year),
        cause: line.cause as HeldBackRule['cause'],
        counts: countsIn(line.columns!.split(';')),
        places: [],
        offices: [],
        countyTotals: [],
        stateTotalWrong: false,
        official: new Map(),
      };
      rules.set(key, rule);
    }
    if (line.action === 'set') rule.official.set(line.canonical_geo_id!, Number(line.correct_value));
    if (line.level === 'row') {
      rule.places.push(line.canonical_geo_id!);
      const office = line.FIPSCode || line.Jurisdiction_Name!;
      rule.offices.push(office);
      if (line.action === 'set') rule.official.set(office, Number(line.correct_value));
    } else if (line.level === 'county_total') rule.countyTotals.push(line.canonical_geo_id!);
    else rule.stateTotalWrong = true;
  }
  return [...rules.values()];
}

export const HELD_BACK: HeldBackRule[] = readRules();

const LISTED_BY_PLACE = new Set(HELD_BACK.map((rule) => rule.erratumId));

/** Whether a known error is about this county or town. The corrections table names the places of the errors it covers. */
export function erratumAppliesTo(
  erratum: Record<string, string>,
  place: { stateAbbr: string; fips: string | null; year: number; measureKey?: string; heldBack: HeldBack | null },
): boolean {
  const { heldBack, fips, ...where } = place;
  return LISTED_BY_PLACE.has(erratum.erratum_id ?? '')
    ? Boolean(heldBack?.erratumIds.includes(erratum.erratum_id!)) && erratumMatchesPlace(erratum, where)
    : erratumMatchesPlace(erratum, { ...where, fips });
}

const COUNT_WORDS: Record<HeldCount, string> = {
  registered: 'registered voters',
  removed: 'people taken off the voter list',
  ballots: 'ballots cast',
  mail: 'mail ballots',
  polling: 'polling places',
  active: 'active registered voters',
  removed_not_voting: 'people taken off the voter list for not voting',
  mail_sent: 'mail ballots sent out',
  drop_boxes: 'drop boxes',
  provisional: 'rejected provisional ballots',
  election_day: 'people who voted in person on Election Day',
  mail_returned: 'mail ballots sent back',
  mail_rejected: 'rejected mail ballots',
  polling_places: 'polling places',
  poll_workers: 'poll workers',
};

export function listOf(words: string[]): string {
  return words.length < 2 ? (words[0] ?? '') : `${words.slice(0, -1).join(', ')} and ${words[words.length - 1]!}`;
}

function leftOut(all: HeldCount[]): string {
  const counts = widest(all);
  const what = listOf(counts.map((c) => COUNT_WORDS[c]));
  return counts.length === 1
    ? `We left out its count of ${what}, and every rate that uses it.`
    : `We left out its counts of ${what}, and every rate that uses them.`;
}

const HELD_BY_YEAR = new Map<string, HeldBackRule[]>();
const HELD_BY_PLACE = new Map<string, HeldBackRule[]>();
const HELD_BY_OFFICE = new Map<string, HeldBackRule[]>();
const HELD_BY_COUNTY_TOTAL = new Map<string, HeldBackRule[]>();
const add = (map: Map<string, HeldBackRule[]>, key: string, rule: HeldBackRule) => map.set(key, [...(map.get(key) ?? []), rule]);
for (const rule of HELD_BACK) {
  const key = `${rule.year}:${rule.stateAbbr}`;
  add(HELD_BY_YEAR, key, rule);
  for (const id of new Set(rule.places)) add(HELD_BY_PLACE, `${key}:${id}`, rule);
  for (const code of new Set(rule.offices)) add(HELD_BY_OFFICE, `${key}:${code}`, rule);
  for (const fips of rule.countyTotals) add(HELD_BY_COUNTY_TOTAL, `${key}:${fips}`, rule);
}

function rulesFor(year: number, stateAbbr: string): HeldBackRule[] {
  return HELD_BY_YEAR.get(`${year}:${stateAbbr}`) ?? [];
}

const NONE: ReadonlySet<HeldCount> = new Set();

const officialFor = (id: string, rules: HeldBackRule[]): OfficialCounts =>
  Object.fromEntries(rules.filter((r) => r.official.has(id)).map((r) => [r.counts[0], r.official.get(id)]));

/**
 * One office's wrong numbers, and those of them that are wrong for the state too. Numbers that only traded rows
 * inside the state still add up to its right total. A number with the state's own count in its place isn't wrong.
 */
export function heldBackForOffice(
  year: number,
  stateAbbr: string,
  code: string,
): { held: ReadonlySet<HeldCount>; heldInState: ReadonlySet<HeldCount>; official: OfficialCounts } {
  const rules = HELD_BY_OFFICE.get(`${year}:${stateAbbr}:${code}`);
  if (!rules) return { held: NONE, heldInState: NONE, official: {} };
  const official = officialFor(code, rules);
  const countsOf = (list: HeldBackRule[]) => new Set(list.flatMap((r) => r.counts).filter((count) => !(count in official)));
  return { held: countsOf(rules), heldInState: countsOf(rules.filter((r) => r.cause === 'size' || r.stateTotalWrong)), official };
}

/** Totals known to be wrong for a state, where the list of errors doesn't say which offices are to blame. */
export function unexplainedInState(year: number, stateAbbr: string): ReadonlySet<HeldCount> {
  const rules = rulesFor(year, stateAbbr);
  // One error's line for the state can name fewer counts than its lines for the offices.
  const traced = (id: string, count: HeldCount) =>
    rules.some((r) => r.erratumId === id && r.offices.length + r.countyTotals.length > 0 && r.counts.includes(count));
  return new Set(rules.filter((r) => r.stateTotalWrong).flatMap((r) => r.counts.filter((count) => !traced(r.erratumId, count))));
}

const officialCount = (counts: HeldCount[]) => `We use the state's own count of ${listOf(counts.map((c) => COUNT_WORDS[c]))} instead.`;

/** One place can have several errors in a year, such as wrong registered voters and wrong ballots. */
function combine(id: string, all: Array<{ rule: HeldBackRule; problem: string }>): HeldBack | null {
  // An error in a count that no page shows leaves nothing out.
  const errors = all.filter((e) => e.rule.counts.length > 0);
  if (!errors.length) return null;
  const official = officialFor(id, errors.map((e) => e.rule));
  return {
    erratumIds: [...new Set(errors.map((e) => e.rule.erratumId))],
    counts: [...new Set(errors.flatMap((e) => e.rule.counts))],
    note: [...new Set(errors.map((e) => e.problem))]
      .flatMap((problem) => {
        const counts = (isOfficial: boolean) => [
          ...new Set(errors.filter((e) => e.problem === problem && e.rule.official.has(id) === isOfficial).flatMap((e) => e.rule.counts)),
        ];
        const [replaced, left] = [counts(true), counts(false)];
        return [problem, replaced.length ? officialCount(replaced) : '', left.length ? leftOut(left) : ''];
      })
      .filter(Boolean)
      .join(' '),
    ...(Object.keys(official).length && { official }),
  };
}

function rowProblem(rule: HeldBackRule, kind: 'town' | 'county', name: string): string {
  return rule.cause === 'rows'
    ? `The federal survey file for ${rule.year} puts another ${kind}'s numbers on ${name}'s row.`
    : `The federal survey file has numbers for ${name} in ${rule.year} that can't be right.`;
}

/** The numbers to leave out for one town, or null when there are none. */
export function heldBackForTown(year: number, stateAbbr: string, id: string, name: string): HeldBack | null {
  const rules = HELD_BY_PLACE.get(`${year}:${stateAbbr}:${id}`) ?? [];
  return combine(id, rules.map((rule) => ({ rule, problem: rowProblem(rule, 'town', name) })));
}

/** The one place whose only county is the whole of it, so an error in one total is an error in the other. */
const ONE_COUNTY = 'DC';

/** The numbers to leave out for one county, or null when there are none. */
export function heldBackForCounty(year: number, stateAbbr: string, fips: string, name: string): HeldBack | null {
  const key = `${year}:${stateAbbr}:${fips}`;
  const fromTowns = (HELD_BY_COUNTY_TOTAL.get(key) ?? []).map((rule) => ({
    rule,
    problem: `The federal survey file has numbers for ${year} that can't be right for at least one town in ${name}, so its totals are wrong.`,
  }));
  const own = (HELD_BY_PLACE.get(key) ?? []).map((rule) => ({ rule, problem: rowProblem(rule, 'county', name) }));
  const whole = (stateAbbr === ONE_COUNTY ? rulesFor(year, stateAbbr).filter((r) => r.stateTotalWrong && !own.some((o) => o.rule === r)) : []).map(
    (rule) => ({ rule, problem: rowProblem(rule, 'county', name) }),
  );
  return combine(fips, [...fromTowns, ...own, ...whole]);
}

/** The state totals that local errors throw off, with the reason, or null when they all stand. */
export function heldBackForState(
  year: number,
  stateAbbr: string,
  stateName: string,
  /** Totals where nothing shows which offices sent the wrong numbers. */
  unknown: ReadonlySet<HeldCount>,
): Omit<HeldBack, 'erratumIds'> | null {
  const rules = rulesFor(year, stateAbbr).filter((r) => r.stateTotalWrong);
  const wrong = new Set(rules.flatMap((r) => r.counts));
  const all = (['registered', 'removed', 'ballots'] as const).filter((count) => wrong.has(count));
  if (!all.length) return null;
  const official = officialFor(stateAbbr, rules);
  const replaced = all.filter((c) => c in official);
  const problem = (list: HeldCount[]) =>
    `Some local numbers in the federal survey file for ${year} are missing or so far off that they change ${stateName}'s total${list.length > 1 ? 's' : ''} of ${listOf(list.map((c) => COUNT_WORDS[c]))}.`;
  const counts = all.filter((c) => !replaced.includes(c));
  const [lost, kept] = [counts.filter((c) => unknown.has(c)), counts.filter((c) => !unknown.has(c))];
  const names = (list: HeldCount[]) => listOf(list.map((c) => COUNT_WORDS[c]));
  return {
    counts: all,
    ...(replaced.length && { official }),
    note: [
      replaced.length ? `${problem(replaced)} ${officialCount(replaced)}` : '',
      counts.length ? `${problem(counts)} We left the total${counts.length > 1 ? 's' : ''} out.` : '',
      kept.length ? `Rates that use ${names(kept)} leave out the offices with missing or wrong numbers.` : '',
      lost.length ? `Nothing shows which offices sent wrong numbers of ${names(lost)}, so we also left out every rate that uses them.` : '',
    ]
      .filter(Boolean)
      .join(' '),
  };
}
