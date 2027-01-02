/**
 * Two looks at the federal survey across years in which it asked different questions: how fully offices answered it, and
 * how many registrations came through motor vehicle offices. Each reads an answer table that keeps the years
 * comparable, and shows nothing until a release has that table.
 */
import { cleanNumeric, computeQuantiles } from './analytics.js';
import { is50StateOrDc, str, type CoreStore } from './core-store.js';
import { answeredShare, countOf, joinWords, yearSpan } from './narrative.js';
import { loadOptionalParquetTable } from './sources.js';
import { MIN_COVERAGE } from './state-rate-math.js';
import { LOW_REPORTING_THRESHOLD } from './thresholds.js';
import type { DataPanel } from './types.js';
import { percent } from '../percent.js';

type Row = Record<string, unknown>;

/** One line over the years. A year without a usable number breaks it. */
export interface TrendLine {
  label: string;
  points: Array<{ year: number; value: number | null; detail: string }>;
  /** Drawn as open dots that no line joins, because each year's number is about something else. */
  open?: true;
}

/** One way to count a share over the years. A chart with several lets the reader switch between them. */
export interface TrendView {
  /** On the button that picks it. */
  label: string;
  text: string;
  lines: TrendLine[];
  /** A dashed line across the chart, and what it means. */
  reference?: { value: number; label: string };
  ranked?: { heading: string; bars: NonNullable<DataPanel['bars']> };
  note?: string;
}

const REPORTING_TABLE = 'transparency-trend-state';
const SERIES_TABLE = 'continuity-series-state';
/** The table's groups of questions. It has a third for questions that ended, which no chart needs. */
const [SAME, NEWER] = ['every_survey', 'newer'];
const STATES_RANKED = 8;

export interface ReportingTrendRow {
  group: string;
  /** The surveys that asked these questions. Rows can be compared across years only within one such set. */
  askedIn: string;
  year: number;
  stateAbbr: string;
  questions: number;
  mainQuestions: number;
  /** Of the answers that the state's offices could give, the share with a number. */
  answered: number;
  /** The same on the main questions alone, which are the ones that the reporting score counts. */
  mainAnswered: number | null;
  /** Answers that say "not available" from an office that gave a number above zero in an earlier survey. */
  stopped: number;
  stoppedShare: number;
}

/** The table, and its rows about the questions of every survey by year and state. */
export interface ReportingTrend {
  rows: ReportingTrendRow[];
  same: Map<string, ReportingTrendRow>;
}

const count = (v: unknown) => cleanNumeric(v) ?? 0;
const share = (v: unknown) => cleanNumeric(v, { maxRate: 1 });

export const loadReportingTrend = (): Promise<Row[]> =>
  loadOptionalParquetTable(REPORTING_TABLE, [
    'Year', 'State_Abbr', 'question_group', 'asked_in', 'questions', 'main_questions', 'reported_of_applicable_share',
    'main_reported_of_applicable_share', 'not_available_after_number', 'not_available_after_number_share',
  ]);

export function readReportingTrend(table: Row[]): ReportingTrend {
  const rows = table.flatMap((r): ReportingTrendRow[] => {
    const [answered, stoppedShare] = [share(r.reported_of_applicable_share), share(r.not_available_after_number_share)];
    if (answered === null || stoppedShare === null) return [];
    return [{
      group: str(r.question_group),
      askedIn: str(r.asked_in),
      year: count(r.Year),
      stateAbbr: str(r.State_Abbr),
      answered, stoppedShare,
      questions: count(r.questions),
      mainQuestions: count(r.main_questions),
      mainAnswered: share(r.main_reported_of_applicable_share),
      stopped: count(r.not_available_after_number),
    }];
  });
  return { rows, same: new Map(rows.filter((r) => r.group === SAME).map((r) => [`${r.year}:${r.stateAbbr}`, r])) };
}

/** A state's reporting score on the main questions that every survey asked, so that one year can be set against another. */
export const sameQuestions = (store: CoreStore, stateAbbr: string, year: number): ReportingTrendRow | undefined =>
  store.reportingTrend.same.get(`${year}:${stateAbbr}`);

type RowsByYear = Array<[year: number, rows: ReportingTrendRow[]]>;

/** For each set of questions in a group, its rows of the 50 states and D.C. by year, oldest first. */
function questionSets(store: CoreStore, group: string): RowsByYear[] {
  const sets = new Map<string, Map<number, ReportingTrendRow[]>>();
  for (const r of store.reportingTrend.rows) {
    if (r.group !== group || !is50StateOrDc(store, r.stateAbbr)) continue;
    const years = sets.get(r.askedIn) ?? new Map<number, ReportingTrendRow[]>();
    const rows = years.get(r.year) ?? [];
    rows.push(r);
    sets.set(r.askedIn, years.set(r.year, rows));
  }
  const byYear = [...sets.values()].map((years): RowsByYear => [...years].sort(([a], [b]) => a - b));
  return byYear.sort((a, b) => a[0]![0] - b[0]![0]);
}

const sumOf = (rows: ReportingTrendRow[], of: (r: ReportingTrendRow) => number) => rows.reduce((sum, r) => sum + of(r), 0);
const typical = (rows: ReportingTrendRow[], of: (r: ReportingTrendRow) => number) => computeQuantiles(rows.map(of))!.median;
const low = (rows: ReportingTrendRow[]) => rows.filter((r) => r.answered < LOW_REPORTING_THRESHOLD).length;

/** How fully offices answered, with the questions that every survey asked apart from newer ones. */
export function reportingTrendPanels(store: CoreStore): DataPanel[] {
  const [same = []] = questionSets(store, SAME);
  if (same.length < 2) return [];
  // Each survey added questions of its own. A line through all newer ones would join one set to another.
  const added = questionSets(store, NEWER);
  const [[first, then], [latest, now]] = [same[0]!, same.at(-1)!];
  const [newYear, newRows] = added.at(-1)?.[0] ?? [];
  const lowPct = percent(LOW_REPORTING_THRESHOLD);
  const reference = { value: LOW_REPORTING_THRESHOLD, label: `${lowPct}: a state below this counts as low` };
  const answered = (rows: ReportingTrendRow[]) => typical(rows, (r) => r.answered);
  const inHundred = (rows: ReportingTrendRow[]) => Math.round(answered(rows) * 100);
  const answers = (years: RowsByYear, name = 'question'): TrendLine['points'] =>
    years.map(([year, rows]) => ({ year, value: answered(rows), detail: `${countOf(rows[0]!.questions, name)}, ${countOf(low(rows), 'state')} below ${lowPct}` }));
  const lowByYear = (years: RowsByYear) => joinWords(years.map(([year, rows]) => `${low(rows)} in ${year}`));
  // One row of each set, which says how many newer questions the latest survey asked.
  const asked = added.flatMap((set) => set.find(([year]) => year === latest)?.[1][0] ?? []);
  const later = added
    .filter((set) => set.length > 1)
    .map((set) => ` Of the ${set[0]![1][0]!.questions} questions added in ${set[0]![0]}, the typical state answered ${joinWords(set.map(([year, rows]) => `${answeredShare(answered(rows))} in ${year}`))}.`);

  return [
    {
      id: 'reporting-trend',
      eyebrow: `Federal election survey, ${yearSpan([first, latest])}`,
      heading: 'Do offices answer less than they used to?',
      text:
        `Of the questions asked in every survey, the typical state answered ${inHundred(then)} in every 100 in ${first} and ${inHundred(now)} in ${latest}.` +
        (newRows ? ` Of the ones added in ${newYear}, it answered ${inHundred(newRows)}.` : '') +
        ' We keep the two apart, because a longer survey can look like offices that stopped answering.',
      trend: [
        {
          label: 'Count every missing answer',
          text: 'The share of questions answered with a number. A blank and “not available” (code −99) both count as missing.',
          lines: [
            { label: 'Questions in every survey', points: answers(same) },
            ...(newRows ? [{ label: 'New questions, in their first survey', open: true as const, points: answers(added.map((set) => set[0]!), 'new question') }] : []),
          ],
          reference,
          note: `States below ${lowPct} on the questions in every survey: ${lowByYear(same)}.${later.join('')}`,
        },
        {
          label: 'Count only numbers that stopped',
          text: `Here an answer is missing only if the office gave a number above zero in an earlier survey since ${first} and now says “not available”. Zero to “not available” doesn't count, because the office may only have changed how it says that it has none.`,
          lines: [
            {
              label: 'Questions in every survey',
              points: same.slice(1).map(([year, rows]) => ({
                year,
                value: typical(rows, (r) => 1 - r.stoppedShare),
                detail: `${countOf(sumOf(rows, (r) => r.stopped), 'number')} stopped`,
              })),
            },
          ],
          reference,
          ranked: {
            heading: `Where did the most numbers stop, as of ${latest}?`,
            bars: now
              .filter((r) => r.stopped > 0)
              .sort((a, b) => b.stoppedShare - a.stoppedShare)
              .slice(0, STATES_RANKED)
              .map((r) => ({
                label: store.statesByAbbr.get(r.stateAbbr)?.name ?? r.stateAbbr,
                value: r.stoppedShare,
                formatted: `${percent(r.stoppedShare)} of answers (${r.stopped.toLocaleString('en-US')})`,
                to: `/places/${r.stateAbbr.toLowerCase()}`,
              })),
          },
          note: `${first} has no earlier survey here to compare with, so the line starts in ${same[1]![0]}.`,
        },
      ],
      note:
        `This counts all ${now[0]!.questions} questions that every survey since ${first} asked${newRows ? `, and ${sumOf(asked, (r) => r.questions)} newer ones in ${latest}` : ''}. ` +
        `The reporting score counts only the ${now[0]!.mainQuestions + sumOf(asked, (r) => r.mainQuestions)} main ones. ` +
        "An empty row for “other” kinds isn't missing, here or in the score, because most offices have nothing to put in it.",
      link: { label: 'See the numbers for every state', to: `/data/${REPORTING_TABLE}` },
    },
  ];
}

/** What is added up over the states, and its column in the table. The last four are only for offices that gave both parts. */
const SUMMED = {
  oneNumber: 'offices_with_one_number', voters: 'voters', counted: 'voters_counted', total: 'total_counted', combined: 'combined',
  splitVoters: 'voters_split', splitTotal: 'total_split', splitCombined: 'combined_split', apart: 'asked_apart',
} as const;
type Sums = Record<keyof typeof SUMMED, number>;

const loadSeries = (): Promise<Row[]> =>
  loadOptionalParquetTable(SERIES_TABLE, [
    'Year', 'State_Abbr', 'series', ...Object.values(SUMMED),
  ]);

/** Registrations through motor vehicle offices. One survey asked for automatic ones apart, so this adds the two up. */
export async function motorVehiclePanels(store: CoreStore, load = loadSeries): Promise<DataPanel[]> {
  const byYear = new Map<number, Sums>();
  for (const r of await load()) {
    if (str(r.series) !== 'motor_vehicle_registrations' || !is50StateOrDc(store, str(r.State_Abbr))) continue;
    const before = byYear.get(count(r.Year));
    const added = Object.entries(SUMMED).map(([name, column]) => [name, (before?.[name as keyof Sums] ?? 0) + count(r[column])]);
    byYear.set(count(r.Year), Object.fromEntries(added) as Sums);
  }
  const years = [...byYear].sort(([a], [b]) => a - b);
  const covered = (s: { voters: number; counted: number }) => (s.voters > 0 ? s.counted / s.voters : 0);
  const usable = years.filter(([, s]) => covered(s) >= MIN_COVERAGE && s.total > 0);
  if (usable.length < 2) return [];
  const shown = years.filter(([year]) => year >= usable[0]![0]);
  const isUsable = (year: number) => usable.some(([y]) => y === year);
  const coverages = usable.map(([, s]) => covered(s));
  // Offices that gave one number for both parts can't say what either part is, so they stay out of this comparison.
  const splitNote = usable
    .filter(([, s]) => s.splitTotal > 0)
    .map(([year, s]) =>
      `The ${year} survey asked for automatic registrations on their own. At the offices that gave both numbers, which serve ${percent(s.splitVoters / s.voters)} of registered voters, the share is ${percent(s.splitCombined / s.splitTotal)} with them and ${percent((s.splitCombined - s.apart) / s.splitTotal)} without them.` +
      (s.oneNumber > 0 ? ` Another ${countOf(s.oneNumber, 'office')} gave one number for both.` : '') +
      " Compare only the sum with other years. The share never includes Alaska's automatic registrations, because they come from people who apply for the state's yearly dividend.");
  return [
    {
      id: 'motor-vehicle-trend',
      eyebrow: `Federal election survey, ${yearSpan(usable.map(([year]) => year))}`,
      heading: 'How many registrations come through motor vehicle offices?',
      text: 'Of the voter registrations and updates that election offices received in the two years before each election, the share that came through a motor vehicle office or an automatic program.',
      trend: [
        {
          label: 'Share of registrations and updates',
          text: `Only offices that gave usable numbers count. They serve ${percent(Math.min(...coverages))} to ${percent(Math.max(...coverages))} of registered voters, depending on the year.`,
          lines: [
            {
              label: 'Motor vehicle offices and automatic programs',
              points: shown.map(([year, s]) => ({
                year,
                value: isUsable(year) ? s.combined / s.total : null,
                detail: `from offices with ${percent(covered(s))} of registered voters`,
              })),
            },
          ],
          note: splitNote.join(' ') || undefined,
        },
      ],
      link: { label: 'See the numbers for every state', to: `/data/${SERIES_TABLE}` },
    },
  ];
}
