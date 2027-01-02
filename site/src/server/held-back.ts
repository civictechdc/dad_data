// Survey counts that sit on the wrong place's row in the federal file, or that can't be right next to the elections
// before and after. The site shows them as the file has them, marked as inconsistent, with what they conflict with. It
// keeps them out of every total, rate and ranking.
// The list is answers/assets/corrections.csv. Each error has a line in
// answers/assets/upstream_errata.csv with the evidence.

import { INCONSISTENT } from '../inconsistent.js';
import { covers, erratumMatchesPlace } from './errata-match.js';
import { plainErratum, withBasis } from './errata-text.js';
import { evidenceFor, evidenceInBrief, type ErrorPlace } from './erratum-parts.js';
import { OFFICE_COLUMNS, type Office } from './offices.js';
import { loadCorrections, loadErrata } from './sources.js';

/** "removed", "ballots" and so on are one count each. "mail" and "polling" stand for a whole group of them. */
export type HeldCount =
  | 'registered'
  | 'active'
  | 'removed'
  | 'removed_not_voting'
  | 'ballots'
  | 'election_day'
  | 'early_voting'
  | 'mail'
  | 'mail_sent'
  | 'mail_returned'
  | 'mail_rejected'
  | 'polling'
  | 'polling_places'
  | 'poll_workers'
  | 'drop_boxes'
  | 'drop_boxes_early'
  | 'provisional'
  | StateOnly;

/**
 * Ballots from military and overseas voters, and what became of provisional ballots. Only rates of a state, the country
 * or a finding use them, so no county's or town's page shows these. The last two are only for checking mail ballots.
 */
const STATE_ONLY = ['abroad_sent', 'abroad_returned', 'abroad_rejected', 'provisional_cast', 'provisional_counted', 'provisional_counted_in_part', 'provisional_other', 'mail_counted', 'mail_voters'] as const;
type StateOnly = (typeof STATE_ONLY)[number];

export interface HeldBack {
  /** The lines in the known-error list that hold the evidence. */
  erratumIds: string[];
  counts: HeldCount[];
  /** What is wrong and what the page does about it, in a sentence or two for the reader. */
  note: string;
  /** The wrong numbers as the federal file has them. A count that the file leaves blank isn't here. */
  filed?: FiledCounts;
  /** The state's own counts, which the site shows in place of the survey's. The errata line names their source. */
  official?: OfficialCounts;
}

/** The counts of a place that no number stands in for: the wrong ones without the state's own count in their place. */
export const wrongCounts = (heldBack: Pick<HeldBack, 'counts' | 'official'> | null | undefined): ReadonlySet<HeldCount> =>
  new Set(heldBack?.counts.filter((count) => heldBack.official?.[count as keyof OfficialCounts] === undefined));

/** Whether a town's held-back error leaves a number out of its county's total (intra-county row swaps still add up). */
function isTownExcludedInCounty(t: { heldBack: HeldBack | null; year?: number; stateAbbr?: string; countyFips?: string | null }): boolean {
  if (!t.heldBack) return false;
  const wrong = wrongCounts(t.heldBack);
  if (!wrong.size) return false;
  if (!t.year || !t.stateAbbr || !t.countyFips) return true;
  const countyWrong = new Set((HELD_BY_COUNTY_TOTAL.get(`${t.year}:${t.stateAbbr}:${t.countyFips}`) ?? []).flatMap(allCounts));
  const rules = rulesFor(t.year, t.stateAbbr).filter((r) => t.heldBack!.erratumIds.includes(r.erratumId));
  if (!rules.length) return true;
  return rules.some((r) => allCounts(r).some((c) => wrong.has(c) && (!staysInOneCounty(r) || countyWrong.has(c))));
}

/** A local error can leave an answer out without spoiling the whole county total. */
export function hasExcludedLocalAnswers(
  offices: readonly Pick<Office, 'heldInCounty'>[],
  towns: readonly { heldBack: HeldBack | null; year?: number; stateAbbr?: string; countyFips?: string | null }[],
): boolean {
  return offices.some((o) => o.heldInCounty.size > 0) || towns.some(isTownExcludedInCounty);
}

export function partialAnswersNote(countyName: string, excluded: boolean): string {
  const reason = excluded
    ? 'some of their answers are missing, or left out because we found them wrong'
    : 'some left questions blank';
  return `Every local office inside ${countyName} is on the federal file, but ${reason}.`;
}

export type FiledCounts = Partial<Record<HeldCount, number>>;
export type OfficialCounts = Partial<Record<'ballots' | 'mail_rejected', number>>;

interface HeldBackRule {
  erratumId: string;
  stateAbbr: string;
  year: number;
  /**
   * "rows": places have each other's numbers, so a total that holds all of them is right. "copied": the row repeats
   * another place's numbers. "old_year": it repeats the place's own earlier survey. "size": the number itself is wrong.
   */
  cause: 'rows' | 'copied' | 'old_year' | 'size';
  counts: HeldCount[];
  /** Wrong counts that no place's page has to mark. The rates still leave them out. */
  stateOnly: HeldCount[];
  /** Towns, and counties that report as one place, by id. */
  places: string[];
  /** The same places by the survey's own code, or by name where the survey gives no code. */
  offices: string[];
  /** The survey's names for the same places, in the same order. */
  names: string[];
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
  early_voting: ['turnout_ev'],
  mail: ['mail_trans_tot', 'mail_ret', 'mail_rej_tot'],
  mail_sent: ['mail_trans_tot'],
  mail_returned: ['mail_ret'],
  mail_rejected: ['mail_rej_tot'],
  polling: ['pollplace_ed_tot', 'pworker_tot', 'dropbox_tot', 'prov_rej'],
  polling_places: ['pollplace_ed_tot'],
  poll_workers: ['pworker_tot'],
  drop_boxes: ['dropbox_tot'],
  drop_boxes_early: ['dropbox_ev_tot'],
  provisional: ['prov_rej'],
  provisional_cast: ['prov_tot'],
  abroad_sent: ['trans_tot'],
  abroad_returned: ['retrn_tot'],
  abroad_rejected: ['rej_tot'],
  provisional_counted: ['prov_countfull'],
  provisional_counted_in_part: ['prov_countpart'],
  provisional_other: ['prov_oth'],
  mail_counted: ['mail_count'],
  mail_voters: ['turnout_mail'],
};

/** The survey columns behind these counts. */
export const columnsBehind = (counts: Iterable<HeldCount>): string[] => [...new Set([...counts].flatMap((count) => COUNT_COLUMNS[count]))];

const isStateOnly = (count: HeldCount) => (STATE_ONLY as readonly HeldCount[]).includes(count);

function countsIn(patterns: string[]): HeldCount[] {
  return (Object.keys(COUNT_COLUMNS) as HeldCount[]).filter((count) =>
    COUNT_COLUMNS[count].every((column) => patterns.some((pattern) => covers(pattern, column))),
  );
}

/** Treats empty, whitespace-only, and literal 'NA' FIPS codes as missing, falling back to jurisdiction name. */
export const officeCode = (fips: unknown, name: string): string => {
  const cleaned = typeof fips === 'string' ? fips.trim() : fips == null ? '' : String(fips).trim();
  return cleaned && cleaned.toUpperCase() !== 'NA' ? cleaned : name;
};

/** The table has one line per place. Lines for one error that hold back the same counts belong together. */
function readRules(lines: readonly Record<string, string | undefined>[]): HeldBackRule[] {
  const rules = new Map<string, HeldBackRule>();
  for (const line of lines) {
    const key = `${line.erratum_id}:${line.columns}:${line.action}`;
    let rule = rules.get(key);
    if (!rule) {
      const counts = countsIn(line.columns!.split(';'));
      rule = {
        erratumId: line.erratum_id!,
        stateAbbr: line.State_Abbr!,
        year: Number(line.Year),
        cause: line.cause as HeldBackRule['cause'],
        counts: counts.filter((count) => !isStateOnly(count)),
        stateOnly: counts.filter(isStateOnly),
        places: [],
        offices: [],
        names: [],
        countyTotals: [],
        stateTotalWrong: false,
        official: new Map(),
      };
      rules.set(key, rule);
    }
    if (line.action === 'set') rule.official.set(line.canonical_geo_id!, Number(line.correct_value));
    if (line.level === 'row') {
      rule.places.push(line.canonical_geo_id!);
      const office = officeCode(line.FIPSCode, line.Jurisdiction_Name!);
      rule.offices.push(office);
      rule.names.push(line.Jurisdiction_Name!);
      if (line.action === 'set') rule.official.set(office, Number(line.correct_value));
    } else if (line.level === 'county_total') rule.countyTotals.push(line.canonical_geo_id!);
    else rule.stateTotalWrong = true;
  }
  return [...rules.values()];
}

const TEN_DIGIT_FIPS = /^\d{10}$/;

const localSwapKey = (year: number, stateAbbr: string, erratumId: string): string =>
  `${year}:${stateAbbr}:${erratumId}`;

/**
 * Errata whose blanked rows all belong to two or more 10-digit towns in one county (mirroring
 * `answers/tables/jurisdictions.sql` `local_swaps`), so the swapped numbers still add up for that county.
 */
export function localSwapsFromCorrections(lines: readonly Record<string, string | undefined>[]): ReadonlySet<string> {
  const groups = new Map<string, { valid: boolean; places: Set<string>; counties: Set<string> }>();
  for (const line of lines) {
    if (line.action !== 'blank') continue;
    const erratumId = (line.erratum_id ?? '').trim();
    const stateAbbr = (line.State_Abbr ?? '').trim();
    const rawYear = (line.Year ?? '').trim();
    const year = Number(rawYear);
    if (!erratumId || !stateAbbr || !rawYear || !Number.isFinite(year)) continue;
    const key = localSwapKey(year, stateAbbr, erratumId);
    let group = groups.get(key);
    if (!group) {
      group = { valid: true, places: new Set(), counties: new Set() };
      groups.set(key, group);
    }
    const geoId = line.canonical_geo_id ?? '';
    if (line.cause !== 'rows' || line.level !== 'row' || !TEN_DIGIT_FIPS.test(geoId)) {
      group.valid = false;
      continue;
    }
    group.places.add(geoId);
    group.counties.add(geoId.slice(0, 5));
  }
  const swaps = new Set<string>();
  for (const [key, group] of groups) {
    if (group.valid && group.places.size >= 2 && group.counties.size === 1) swaps.add(key);
  }
  return swaps;
}

/**
 * Office keys (`year:stateAbbr:code`) whose `regist_inctv` count is blanked in `corrections.csv`.
 * Kept apart from `HeldCount` / `heldInCounty` so inactive-only corrections never flip county exclusion flags.
 */
export function inactiveHeldFromCorrections(lines: readonly Record<string, string | undefined>[]): ReadonlySet<string> {
  const held = new Set<string>();
  for (const line of lines) {
    if (line.level !== 'row' || line.action !== 'blank') continue;
    const patterns = (line.columns ?? '').split(';');
    if (!patterns.some((pattern) => covers(pattern.trim(), 'regist_inctv'))) continue;
    const year = Number(line.Year);
    const stateAbbr = (line.State_Abbr ?? '').trim().toUpperCase();
    if (!Number.isFinite(year) || !stateAbbr) continue;
    const office = officeCode(line.FIPSCode, line.Jurisdiction_Name ?? '');
    if (office) held.add(`${year}:${stateAbbr}:${office}`);
  }
  return held;
}

const CORRECTION_LINES = loadCorrections();
export const HELD_BACK: HeldBackRule[] = readRules(CORRECTION_LINES);
export const LOCAL_SWAPS: ReadonlySet<string> = localSwapsFromCorrections(CORRECTION_LINES);
const INACTIVE_HELD: ReadonlySet<string> = inactiveHeldFromCorrections(CORRECTION_LINES);

const LISTED_BY_PLACE = new Set(HELD_BACK.map((rule) => rule.erratumId));

export const isListedByPlace = (erratumId: string): boolean => LISTED_BY_PLACE.has(erratumId);

/**
 * The places of the errors whose wrong numbers no page shows, for errors that also touch a number that pages use.
 * There is nothing to mark on those pages, but they still tell the error.
 */
const TOLD_AT = new Map<string, Set<string>>();
const PAGE_COLUMNS = Object.values(OFFICE_COLUMNS);
for (const erratum of loadErrata()) {
  const rules = HELD_BACK.filter((rule) => rule.erratumId === erratum.erratum_id);
  const patterns = (erratum.affected_columns ?? '').split(';');
  if (rules.some((rule) => rule.counts.length) || !PAGE_COLUMNS.some((column) => patterns.some((p) => covers(p, column)))) continue;
  if (rules.length) TOLD_AT.set(erratum.erratum_id!, new Set(rules.flatMap((rule) => [...rule.places, ...rule.countyTotals])));
}

/**
 * Whether a known error is about this county or town, and about the measure if one is given. The corrections table names
 * the places of the errors it covers. Rankings ask this for every place and error, so it copies nothing of the place.
 */
export function erratumAppliesTo(
  erratum: Readonly<Record<string, string>>,
  { stateAbbr, fips, year, heldBack, canonicalGeoId = fips ?? '' }: { stateAbbr: string; fips: string | null; year: number; heldBack: HeldBack | null; canonicalGeoId?: string },
  measureKey?: string,
): boolean {
  const id = erratum.erratum_id ?? '';
  return LISTED_BY_PLACE.has(id)
    ? Boolean(heldBack?.erratumIds.includes(id) || TOLD_AT.get(id)?.has(canonicalGeoId)) && erratumMatchesPlace(erratum, { stateAbbr, year, measureKey })
    : erratumMatchesPlace(erratum, { stateAbbr, fips, year, measureKey });
}

export const COUNT_WORDS: Record<HeldCount, string> = {
  registered: 'registered voters',
  removed: 'people taken off the voter list',
  ballots: 'ballots cast',
  mail: 'mail ballots',
  polling: 'polling places',
  active: 'active registered voters',
  removed_not_voting: 'people taken off the voter list after no reply and no vote',
  mail_sent: 'mail ballots sent out',
  drop_boxes: 'drop boxes',
  drop_boxes_early: 'drop boxes before Election Day',
  provisional: 'rejected provisional ballots',
  provisional_cast: 'provisional ballots cast',
  election_day: 'people who voted in person on Election Day',
  early_voting: 'people who voted early in person',
  mail_returned: 'mail ballots sent back',
  mail_rejected: 'rejected mail ballots',
  polling_places: 'polling places',
  poll_workers: 'poll workers',
  abroad_sent: 'ballots sent out to military and overseas voters',
  abroad_returned: 'ballots sent back by military and overseas voters',
  abroad_rejected: 'rejected ballots from military and overseas voters',
  provisional_counted: 'provisional ballots counted in full',
  provisional_counted_in_part: 'provisional ballots counted in part',
  provisional_other: 'provisional ballots with another outcome',
  mail_counted: 'mail ballots counted',
  mail_voters: 'voters by mail',
};

export function listOf(words: string[]): string {
  return words.length < 2 ? (words[0] ?? '') : `${words.slice(0, -1).join(', ')} and ${words[words.length - 1]!}`;
}

const MARKED = `marked “${INCONSISTENT.toLowerCase()}”`;

/** Looks up the numbers of these kinds in the federal file. */
export type FiledLookup = (kinds: readonly HeldCount[]) => FiledCounts;

const isGroup = (count: HeldCount) => COUNT_COLUMNS[count].length > 1;

/** What the page does with the wrong counts: it shows the ones that the file has, with a mark. It names each one that the box lists. */
function shownAsFiled(all: HeldCount[], filed: FiledCounts | undefined): string {
  const single = (Object.keys(COUNT_COLUMNS) as HeldCount[]).filter((count) => all.includes(count) && !isGroup(count));
  const has = (count: HeldCount) => !filed || filed[count] !== undefined;
  const [shown, blank] = [single.filter(has), single.filter((count) => !has(count))];
  const names = (counts: HeldCount[]) => listOf(counts.map((c) => COUNT_WORDS[c]));
  const many = shown.length > 1;
  return [
    shown.length ? `We show its count${many ? 's' : ''} of ${names(shown)}, ${MARKED}, and don't work out any rate from ${many ? 'them' : 'it'}.` : '',
    blank.length ? `The file has no usable number of ${names(blank)}.` : '',
  ].filter(Boolean).join(' ');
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
const allCounts = (rule: HeldBackRule) => [...rule.counts, ...rule.stateOnly];

/**
 * Towns of one county that have each other's numbers still add up to its right total. A town that has the number of a
 * town in another county doesn't, however small the difference is in a large county.
 */
export const staysInOneCounty = (
  rule: Pick<HeldBackRule, 'year' | 'stateAbbr' | 'erratumId' | 'cause'>,
  localSwaps: ReadonlySet<string> = LOCAL_SWAPS,
): boolean => rule.cause === 'rows' && localSwaps.has(localSwapKey(rule.year, rule.stateAbbr, rule.erratumId));

const officialFor = (id: string, rules: HeldBackRule[]): OfficialCounts =>
  Object.fromEntries(rules.filter((r) => r.official.has(id)).map((r) => [r.counts[0], r.official.get(id)]));

/**
 * One office's wrong numbers, and those of them that are wrong for its county and its state too. Numbers that only
 * traded rows inside an area still add up to its right total. A number with the state's own count in its place isn't
 * wrong. `townCounty` is the county of an office that runs elections for a part of one.
 */
export function heldBackForOffice(
  year: number,
  stateAbbr: string,
  code: string,
  townCounty?: string,
): {
  held: ReadonlySet<HeldCount>;
  heldInCounty: ReadonlySet<HeldCount>;
  heldInState: ReadonlySet<HeldCount>;
  official: OfficialCounts;
  inactiveHeld?: boolean;
} {
  const key = `${year}:${stateAbbr}:${code}`;
  const inactiveHeld = INACTIVE_HELD.has(key);
  const rules = HELD_BY_OFFICE.get(key);
  if (!rules) {
    return {
      held: NONE,
      heldInCounty: NONE,
      heldInState: NONE,
      official: {},
      ...(inactiveHeld && { inactiveHeld: true }),
    };
  }
  const official = officialFor(code, rules);
  const countyWrong = townCounty
    ? new Set((HELD_BY_COUNTY_TOTAL.get(`${year}:${stateAbbr}:${townCounty}`) ?? []).flatMap(allCounts))
    : null;
  const stateWrong = new Set(rulesFor(year, stateAbbr).filter((r) => r.stateTotalWrong).flatMap(allCounts));
  const countsWhere = (keep: (r: HeldBackRule, count: HeldCount) => boolean) =>
    new Set(rules.flatMap((r) => allCounts(r).filter((count) => !(count in official) && keep(r, count))));
  return {
    held: countsWhere(() => true),
    heldInCounty: countsWhere((r, count) => !staysInOneCounty(r) || !countyWrong || countyWrong.has(count)),
    heldInState: countsWhere((r, count) => r.cause !== 'rows' || stateWrong.has(count)),
    official,
    ...(inactiveHeld && { inactiveHeld: true }),
  };
}

/** The state totals that a known error throws off. */
export const wrongInState = (year: number, stateAbbr: string): ReadonlySet<HeldCount> =>
  new Set(rulesFor(year, stateAbbr).filter((r) => r.stateTotalWrong).flatMap((r) => r.counts));

/** Totals known to be wrong for a state, where the list of errors doesn't say which offices are to blame. */
export function unexplainedInState(year: number, stateAbbr: string): ReadonlySet<HeldCount> {
  const rules = rulesFor(year, stateAbbr);
  // One error's line for the state can name fewer counts than its lines for the offices.
  const traced = (id: string, count: HeldCount) =>
    rules.some((r) => r.erratumId === id && r.offices.length + r.countyTotals.length > 0 && allCounts(r).includes(count));
  return new Set(rules.filter((r) => r.stateTotalWrong).flatMap((r) => allCounts(r).filter((count) => !traced(r.erratumId, count))));
}

/** The label of the state's own count, next to a wrong number. */
export const OWN_COUNT = "The state's own count";

const officialCount = (counts: HeldCount[]) => `We use the state's own count of ${listOf(counts.map((c) => COUNT_WORDS[c]))} instead.`;

/** One place can have several errors in a year, such as wrong registered voters and wrong ballots. */
function combine(id: string, all: Array<{ rule: HeldBackRule; problem: string }>, lookUp?: FiledLookup): HeldBack | null {
  // An error in a count that no page shows leaves nothing out.
  const errors = all.filter((e) => e.rule.counts.length > 0);
  if (!errors.length) return null;
  const official = officialFor(id, errors.map((e) => e.rule));
  const kinds = [...new Set(errors.flatMap((e) => e.rule.counts))];
  const filed = lookUp?.(kinds);
  return {
    erratumIds: [...new Set(errors.map((e) => e.rule.erratumId))],
    counts: kinds,
    note: [...new Set(errors.map((e) => e.problem))]
      .flatMap((problem) => {
        const counts = (isOfficial: boolean) => [
          ...new Set(errors.filter((e) => e.problem === problem && e.rule.official.has(id) === isOfficial).flatMap((e) => e.rule.counts)),
        ];
        const [replaced, left] = [counts(true), counts(false)];
        return [problem, replaced.length ? officialCount(replaced) : '', left.length ? shownAsFiled(left, filed) : ''];
      })
      .filter(Boolean)
      .join(' '),
    ...(Object.keys(official).length && { official }),
    ...(filed && { filed }),
  };
}

function rowProblem(rule: HeldBackRule, kind: 'town' | 'county', name: string): string {
  return {
    rows: `The federal survey file for ${rule.year} puts another ${kind}'s numbers on ${name}'s row.`,
    copied: `The federal survey file for ${rule.year} gives ${name} the same numbers as another ${kind}.`,
    old_year: `The federal survey file for ${rule.year} repeats numbers that ${name} gave in an earlier survey.`,
    size: `The federal survey file has numbers for ${name} in ${rule.year} that conflict with other records.`,
  }[rule.cause];
}

/** The inconsistent numbers of one town, or null when there are none. */
export function heldBackForTown(year: number, stateAbbr: string, id: string, name: string, lookUp?: FiledLookup): HeldBack | null {
  const rules = HELD_BY_PLACE.get(`${year}:${stateAbbr}:${id}`) ?? [];
  return combine(id, rules.map((rule) => ({ rule, problem: rowProblem(rule, 'town', name) })), lookUp);
}

/** The one place whose only county is the whole of it, so an error in one total is an error in the other. */
const ONE_COUNTY = 'DC';

/** The inconsistent numbers of one county, or null when there are none. */
export function heldBackForCounty(year: number, stateAbbr: string, fips: string, name: string, lookUp?: FiledLookup): HeldBack | null {
  const key = `${year}:${stateAbbr}:${fips}`;
  const fromTowns = (HELD_BY_COUNTY_TOTAL.get(key) ?? []).map((rule) => ({
    rule,
    problem: `The federal survey file has numbers for ${year} that conflict with other records for at least one town in ${name}, and its totals include them.`,
  }));
  const own = (HELD_BY_PLACE.get(key) ?? []).map((rule) => ({ rule, problem: rowProblem(rule, 'county', name) }));
  const whole = (stateAbbr === ONE_COUNTY ? rulesFor(year, stateAbbr).filter((r) => r.stateTotalWrong && !own.some((o) => o.rule === r)) : []).map(
    (rule) => ({ rule, problem: rowProblem(rule, 'county', name) }),
  );
  return combine(fips, [...fromTowns, ...own, ...whole], lookUp);
}

/** The state totals that local errors throw off, with the reason, or null when they all stand. */
export function heldBackForState(
  year: number,
  stateAbbr: string,
  stateName: string,
  /** Totals where nothing shows which offices sent the wrong numbers. */
  unknown: ReadonlySet<HeldCount>,
  /** Totals where every office sent a wrong number. */
  everywhere: ReadonlySet<HeldCount>,
  lookUp: FiledLookup,
): HeldBack | null {
  const rules = rulesFor(year, stateAbbr).filter((r) => r.stateTotalWrong);
  const wrong = new Set(rules.flatMap((r) => r.counts));
  const all = (['registered', 'removed', 'ballots'] as const).filter((count) => wrong.has(count));
  if (!all.length) return null;
  const official = officialFor(stateAbbr, rules);
  const replaced = all.filter((c) => c in official);
  const problem = (list: HeldCount[]) =>
    `Some local numbers in the federal survey file for ${year} are missing or so far off that they change ${stateName}'s total${list.length > 1 ? 's' : ''} of ${listOf(list.map((c) => COUNT_WORDS[c]))}.`;
  const counts = all.filter((c) => !replaced.includes(c));
  const lost = counts.filter((c) => unknown.has(c));
  const none = counts.filter((c) => everywhere.has(c) && !unknown.has(c));
  const kept = counts.filter((c) => !unknown.has(c) && !everywhere.has(c));
  const names = (list: HeldCount[]) => listOf(list.map((c) => COUNT_WORDS[c]));
  const filed = lookUp(all);
  return {
    erratumIds: [...new Set(rules.filter((r) => r.counts.some((c) => (all as readonly HeldCount[]).includes(c))).map((r) => r.erratumId))],
    counts: all,
    filed,
    ...(replaced.length && { official }),
    note: [
      replaced.length ? `${problem(replaced)} ${officialCount(replaced)}` : '',
      counts.length ? `${problem(counts)} ${counts.some((c) => filed[c] !== undefined) ? `We show what the file adds up to, ${MARKED}.` : 'The file has no usable total.'}` : '',
      kept.length ? `Rates that use ${names(kept)} leave out the offices with missing or wrong numbers.` : '',
      none.length ? `Every office's number of ${names(none)} is wrong, so we don't work out any rate from them.` : '',
      lost.length ? `Nothing shows which offices sent wrong numbers of ${names(lost)}, so we don't work out any rate from them.` : '',
    ]
      .filter(Boolean)
      .join(' '),
  };
}

/** An error is behind a state's missing rate when its offices have at least this share of the voters. */
const WORTH_TELLING = 0.1;

/**
 * What a state's page says about the numbers behind its rates that can't be worked out, next to its wrong totals.
 * `kinds` are the wrong counts that those rates use. `share` tells how much of the state's voters these offices have.
 */
export function withRatesOfState(totals: HeldBack | null, year: number, stateAbbr: string, stateName: string, kinds: ReadonlySet<HeldCount>, lookUp: FiledLookup, share: (codes: readonly string[]) => number): HeldBack | null {
  const more = (Object.keys(COUNT_COLUMNS) as HeldCount[]).filter((count) => kinds.has(count) && !totals?.counts.includes(count));
  if (!more.length) return totals;
  const all = rulesFor(year, stateAbbr).filter((r) => (r.cause !== 'rows' || r.stateTotalWrong) && more.some((count) => r.counts.includes(count) || r.stateOnly.includes(count)));
  // An error in a few small offices isn't why the state has no rate. Their own pages tell it.
  const large = all.filter((r) => r.stateTotalWrong || share(r.offices) >= WORTH_TELLING);
  const rules = large.length ? large : all;
  const filed = lookUp(more);
  // Whether the state's own count stands in for every wrong number of ballots. The page then shows that one, without a mark.
  const ownBallots =
    kinds.has('ballots') &&
    (totals?.counts.includes('ballots') ? totals.official?.ballots !== undefined : all.every((r) => !r.counts.includes('ballots') || r.offices.every((code) => r.official.has(code))));
  const asFiled = more.filter((c) => c !== 'ballots' || !ownBallots);
  const [shown, blank] = [asFiled.filter((c) => filed[c] !== undefined), asFiled.filter((c) => filed[c] === undefined)];
  const names = (list: HeldCount[]) => listOf(list.map((c) => COUNT_WORDS[c]));
  return {
    ...totals,
    erratumIds: [...new Set([...(totals?.erratumIds ?? []), ...rules.map((r) => r.erratumId)])],
    counts: [...(totals?.counts ?? []), ...more],
    filed: { ...totals?.filed, ...filed },
    note: [
      totals?.note ?? '',
      `Local numbers of ${names(more)} from ${stateName} in ${year} conflict with other records, and the numbers that we can use cover too few of its voters. So we don't work out a rate from them.`,
      shown.length ? `We show what the file adds up to, ${MARKED}.` : '',
      blank.length ? `The file has no usable number of ${names(blank)}.` : '',
      ownBallots ? "We have the state's own count of ballots cast, but not of the people who voted in person, so we don't work out voters per poll worker." : '',
    ].filter(Boolean).join(' '),
  };
}

/** Whether counties and towns mark this count on their own pages. */
export const isOnPlacePages = (count: HeldCount): boolean => !(STATE_ONLY as readonly HeldCount[]).includes(count);

let errataById: Map<string, Readonly<Record<string, string>>> | null = null;

/** The evidence for these errors, from the list of known errors, with only the parts about this town or county. */
export function reasonsFor(year: number, stateAbbr: string, id: string, { erratumIds }: Pick<HeldBack, 'erratumIds'>): string[] {
  errataById ??= new Map(loadErrata().map((e) => [e.erratum_id!, e]));
  const rules = rulesFor(year, stateAbbr);
  return erratumIds.flatMap((erratumId) => {
    const places: ErrorPlace[] = rules
      .filter((r) => r.erratumId === erratumId)
      .flatMap((r) =>
        r.places.flatMap((place, i) =>
          // A town's id starts with its county's code. A county's total is wrong because of its towns.
          place === id || (r.countyTotals.includes(id) && place.startsWith(id)) ? [{ office: r.offices[i]!, name: r.names[i]! }] : [],
        ),
      );
    const erratum = errataById!.get(erratumId);
    // No county's or town's page tells an error in counts that only states have, so the state's page says where it is.
    const onlyHere = id === stateAbbr && rules.every((r) => r.erratumId !== erratumId || !r.counts.length);
    const text = erratum?.evidence_summary;
    if (text && onlyHere) return [withBasis(plainErratum(evidenceInBrief(text)), erratum)];
    return text ? [withBasis(plainErratum(evidenceFor(text, year, stateAbbr, places)), erratum)] : [];
  });
}
