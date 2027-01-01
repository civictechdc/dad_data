// What a marked number was compared with, and where a reader can look it up: the file, its address, the office's row in
// it, and the office's other answers. File names and addresses come from the catalog and from the column
// source_reference in the list of known errors.

import { cleanNumeric } from './analytics.js';
import type { DdkCatalogState } from './catalog.js';
import { COUNT_WORDS, listOf, OWN_COUNT, type HeldBack, type HeldCount, type OfficialCounts } from './held-back.js';
import { capitalize } from './narrative.js';
import { kindOf, officeRow, surveyNumber, type Count, type Office } from './offices.js';
import { loadErrata, loadOptionalParquetTable, loadSurveyFiles } from './sources.js';
import type { ComparedFile, InconsistentNumber } from './types.js';

export type HeldBackNumbers = Pick<HeldBack, 'counts' | 'filed' | 'official'>;

/** The same place's number in the elections before and after, where that number isn't inconsistent too. */
export interface OtherYears {
  years: ReadonlyMap<number, Partial<Record<HeldCount, number | null>>>;
  year: number;
}

/** Counts that follow the voter list or the budget. The rest go up and down between presidential and other elections. */
const STEADY_COUNTS: ReadonlySet<HeldCount> = new Set(['registered', 'active', 'polling_places', 'poll_workers', 'drop_boxes', 'drop_boxes_early']);

/** The nearest elections before and after that have the number. A total that follows turnout is held against elections of the same kind first. */
function nearestYears(count: HeldCount, { years, year }: OtherYears): number[] {
  const has = [...years].filter(([y, counts]) => y !== year && counts[count]).map(([y]) => y);
  const nearest = (list: number[]) => [Math.max(...list.filter((y) => y < year)), Math.min(...list.filter((y) => y > year))].filter(Number.isFinite);
  const same = STEADY_COUNTS.has(count) ? [] : nearest(has.filter((y) => (y - year) % 4 === 0));
  return same.length ? same : nearest(has);
}

/** Each inconsistent number of a place, as the federal file has it, next to what the same place reported in other years. */
export function describeFiled(
  held: HeldBackNumbers,
  others: OtherYears,
  path: string,
  outside: Partial<Record<HeldCount, InconsistentNumber['others']>> = {},
): InconsistentNumber[] {
  return (Object.entries(held.filed ?? {}) as Array<[HeldCount, number]>).map(([count, filed]) => {
    const near = nearestYears(count, others).map((y) => ({ label: `In ${y}`, value: others.years.get(y)![count]!.toLocaleString('en-US'), path: `${path}?year=${y}` }));
    const official = held.official?.[count as keyof OfficialCounts];
    return {
      label: capitalize(COUNT_WORDS[count]),
      filed: filed.toLocaleString('en-US'),
      others: [
        ...(official !== undefined ? [{ label: OWN_COUNT, value: official.toLocaleString('en-US') }] : []),
        ...(outside[count] ?? []),
        ...near,
      ],
    };
  });
}

const SURVEY = 'timeseries';
const COUNTY_VOTES = 'medsl-countypres-clean';
const BALLOT_COUNTS = 'mart-1-turnout-residual-votes';

/** Outside files that the evidence mentions, and the catalog table that has each one's name and address. */
const OUTSIDE = [
  { mention: /votes for president|MIT Election|MIT MEDSL|MIT's file/, table: COUNTY_VOTES, publisher: null, years: [2020, 2024] },
  { mention: /\bUF\b|University of Florida/, table: BALLOT_COUNTS, publisher: 'ufl.edu', years: null },
] as const;

/** The rest of `source_reference`: the survey itself, our own lists and code, and the place's own rows. */
const OURS = /^(EAVS[_ ]|answers\/|companions\/|eavs\/|eavs_clc |medsl\/|the (place's|same) |federal survey file|the federal file|MIT |UF )/;
const ADDRESS = /https?:\/\/\S+/;

/** The outside files that an error's own line names, such as a state's official results. */
export function filesNamed(reference: string): ComparedFile[] {
  return reference
    .split(/;\s+/)
    .map((part) => part.trim())
    .filter((part) => part && !OURS.test(part))
    .map((part) => {
      const url = ADDRESS.exec(part)?.[0] ?? null;
      // Official results can come from someone else's page. The link says whose.
      const name = part.replace(ADDRESS, '').replace(/ as listed at\s*$/, () => `, as listed on ${new URL(url!).hostname}`).replace(/,?\s*$/, '');
      const host = url && new URL(url).hostname;
      const whose = host?.endsWith('wikipedia.org') && !/wikipedia/i.test(name) ? `${name}, as listed on ${host}` : name;
      return { name: whose || new URL(url!).hostname, url, copy: null, rows: [] };
    });
}

function inCatalog(catalog: DdkCatalogState, alias: string, publisher: string | null): ComparedFile | null {
  const table = catalog.datasets.find((d) => d.alias === alias);
  const made = table?.publishers?.find((p) => !publisher || p.url?.includes(publisher)) ?? null;
  return table && made ? { name: made.name, url: made.url ?? null, copy: { name: table.name, path: `/data/${alias}` }, rows: [] } : null;
}

/** An office's row in the survey, as the file names it: year, state, code and name. */
const rowName = (o: Office) => o.surveyRow.split('|').slice(0, -1).filter((part) => part !== 'NA').join(', ');
const ROWS_SHOWN = 3;

let references: Map<string, string> | null = null;

/** The files behind a box: the survey, and each outside file that its evidence names. */
export function comparedFiles(catalog: DdkCatalogState, year: number, erratumIds: readonly string[], text: string, offices: readonly Office[]): ComparedFile[] {
  references ??= new Map(loadErrata().map((e) => [e.erratum_id!, e.source_reference ?? '']));
  const named = erratumIds.map((id) => references!.get(id) ?? '');
  const all = [text, ...named].join(' ');
  const survey = inCatalog(catalog, SURVEY, null);
  const outside = OUTSIDE.flatMap(({ mention, table, publisher, years }) => {
    const file = mention.test(all) && inCatalog(catalog, table, publisher);
    // Our copy of the votes doesn't have every election that the publisher's file has.
    return file ? [years && !(years as readonly number[]).includes(year) ? { ...file, copy: null } : file] : [];
  });
  const own = new Map(named.flatMap(filesNamed).map((f) => [f.url ?? f.name, f]));
  for (const file of own.values()) if (/\bEAVS\b/.test(file.name)) file.url ??= survey?.url ?? null;
  const federal = loadSurveyFiles()[0];
  return [...(survey ? [{ ...survey, ...(federal && { name: `${survey.name}, ${federal.file}`, url: federal.url! }), rows: offices.length <= ROWS_SHOWN ? offices.map(rowName) : [] }] : []), ...outside, ...own.values()];
}

/** Answers that no page counts with, but that a marked number is often compared with. */
const MORE_ANSWERS = {
  mailCounted: ['mail_count', 'mail ballots counted'],
  mailVoters: ['turnout_mail', 'voters by mail'],
  allMailVoters: ['turnout_allmail', 'voters in an all-mail election'],
  inactive: ['regist_inctv', 'inactive registered voters'],
} as const;
type More = keyof typeof MORE_ANSWERS;
type MoreAnswers = Partial<Record<More, number | null>>;

const MORE_COLUMNS = ['eavs_row_id', ...Object.values(MORE_ANSWERS).map(([column]) => column)];

const loaded = new Map<number, { rows: unknown[]; answers: Map<string, MoreAnswers> }>();

/** One election's further answers, by survey row. */
export async function loadMoreAnswers(year: number): Promise<Map<string, MoreAnswers>> {
  const rows = await loadOptionalParquetTable(SURVEY, MORE_COLUMNS, { year });
  const last = loaded.get(year);
  if (last?.rows === rows) return last.answers;
  const answers = new Map(
    rows.map((r) => [
      officeRow(r),
      Object.fromEntries(Object.entries(MORE_ANSWERS).map(([key, [column]]) => [key, cleanNumeric(r[column])])) as MoreAnswers,
    ]),
  );
  loaded.set(year, { rows, answers });
  return answers;
}

/** Answers that belong together, so that one can be checked against the others. */
const TOGETHER: Array<{ about: HeldCount[]; answers: Array<Count | More> }> = [
  { about: ['ballots', 'election_day', 'early_voting'], answers: ['registered', 'ballots', 'electionDay', 'earlyVoting', 'mailVoters', 'allMailVoters'] },
  { about: ['registered', 'active'], answers: ['registered', 'active', 'inactive', 'ballots'] },
  { about: ['mail_sent', 'mail_returned', 'mail_rejected'], answers: ['mailSent', 'mailReturned', 'mailCounted', 'mailRejected', 'mailVoters'] },
  { about: ['removed', 'removed_not_voting'], answers: ['registered', 'removed', 'removedNotVoting'] },
  { about: ['polling_places', 'poll_workers'], answers: ['ballots', 'electionDay', 'pollingPlaces', 'pollWorkers'] },
  { about: ['drop_boxes', 'drop_boxes_early'], answers: ['pollingPlaces', 'dropBoxes', 'dropBoxesEarly'] },
  { about: ['provisional'], answers: ['ballots', 'provisionalCast', 'provisionalRejected'] },
];

const WORDS: Partial<Record<Count, string>> = { provisionalCast: 'provisional ballots cast' };
const KIND_OF: Partial<Record<Count, HeldCount>> = {
  registered: 'registered',
  active: 'active',
  removed: 'removed',
  removedNotVoting: 'removed_not_voting',
  ballots: 'ballots',
  electionDay: 'election_day',
  earlyVoting: 'early_voting',
  mailSent: 'mail_sent',
  mailReturned: 'mail_returned',
  mailRejected: 'mail_rejected',
  pollingPlaces: 'polling_places',
  pollWorkers: 'poll_workers',
  dropBoxes: 'drop_boxes',
  dropBoxesEarly: 'drop_boxes_early',
  provisionalRejected: 'provisional',
};
const isMore = (answer: Count | More): answer is More => answer in MORE_ANSWERS;

/** The answers of the same offices that belong with these numbers and aren't in the box yet, in a sentence. */
export function otherAnswers(offices: readonly Office[], more: Map<string, MoreAnswers>, shown: readonly HeldCount[]): string | null {
  const answers = [...new Set(TOGETHER.filter((t) => t.about.some((kind) => shown.includes(kind))).flatMap((t) => t.answers))];
  const parts = answers.flatMap((answer) => {
    if (!isMore(answer) && KIND_OF[answer] && shown.includes(KIND_OF[answer]!)) return [];
    const numbers = offices.flatMap((o) => (isMore(answer) ? more.get(o.surveyRow)?.[answer] : surveyNumber(o, answer)) ?? []);
    const words = isMore(answer) ? MORE_ANSWERS[answer][1] : (WORDS[answer] ?? COUNT_WORDS[KIND_OF[answer]!]);
    const total = (list: number[]) => list.reduce((sum, n) => sum + n, 0).toLocaleString('en-US');
    // The page's own total has the state's counts in it.
    const ours = !isMore(answer) && offices.some((o) => o.official.has(kindOf(answer))) ? offices.flatMap((o) => o[answer] ?? []) : [];
    return numbers.length ? [`${words} ${total(numbers)}${ours.length ? ` (${total(ours)} with the state's own counts)` : ''}`] : [];
  });
  if (!parts.length) return null;
  return `Other answers ${offices.length === 1 ? 'of the office' : 'of the same offices together'} in the same survey: ${listOf(parts)}.`;
}

/** The county's votes for president, for the elections that our table has. */
export async function votesForPresident(fips: string, year: number): Promise<InconsistentNumber['others']> {
  const rows = await loadOptionalParquetTable(COUNTY_VOTES);
  const votes = rows.filter((r) => Number(r.year) === year && String(r.medsl_join_fips) === fips).reduce((sum, r) => sum + (cleanNumeric(r.total_pres_votes) ?? 0), 0);
  return votes ? [{ label: 'Votes for president', value: votes.toLocaleString('en-US'), path: `/data/${COUNTY_VOTES}` }] : [];
}
