/**
 * Two looks at the federal survey across years in which it asked different questions: how fully offices answered it, and
 * how many registrations came through motor vehicle offices. Each reads an answer table that keeps the years
 * comparable, and shows nothing until a release has that table.
 */
import { cleanNumeric, computeQuantiles } from './analytics.js';
import { is50StateOrDc, str, type CoreStore } from './core-store.js';
import { countOf, joinWords, yearSpan } from './narrative.js';
import { loadOptionalParquetTable } from './sources.js';
import { MIN_COVERAGE } from './state-rate-math.js';
import { LOW_REPORTING_THRESHOLD } from './thresholds.js';
import type { DataPanel } from './types.js';

type Row = Record<string, unknown>;

/** One line over the years. A year without a usable number breaks it. */
export interface TrendLine {
  label: string;
  points: Array<{ year: number; value: number | null; detail: string }>;
  /** Drawn as open dots: a part of the number, which can't be compared across years. */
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

/** Rows by group of questions, year and state. */
export type ReportingTrend = Map<string, ReportingTrendRow>;
const keyOf = (group: string, year: number, stateAbbr: string) => `${group}:${year}:${stateAbbr}`;

const count = (v: unknown) => cleanNumeric(v) ?? 0;
const share = (v: unknown) => cleanNumeric(v, { maxRate: 1 });
const pct = (v: number) => `${Math.round(v * 100)}%`;

export const loadReportingTrend = (): Promise<Row[]> =>
  loadOptionalParquetTable(REPORTING_TABLE, [
    'Year', 'State_Abbr', 'question_group', 'questions', 'main_questions', 'reported_of_applicable_share',
    'main_reported_of_applicable_share', 'not_available_after_number', 'not_available_after_number_share',
  ]);

export function readReportingTrend(rows: Row[]): ReportingTrend {
  return new Map(
    rows.flatMap((r): Array<[string, ReportingTrendRow]> => {
      const [group, year, stateAbbr] = [str(r.question_group), count(r.Year), str(r.State_Abbr)];
      const [answered, stoppedShare] = [share(r.reported_of_applicable_share), share(r.not_available_after_number_share)];
      if (answered === null || stoppedShare === null) return [];
      return [[keyOf(group, year, stateAbbr), {
        group, year, stateAbbr, answered, stoppedShare,
        questions: count(r.questions),
        mainQuestions: count(r.main_questions),
        mainAnswered: share(r.main_reported_of_applicable_share),
        stopped: count(r.not_available_after_number),
      }]];
    }),
  );
}

/** A state's reporting score on the main questions that every survey asked, so that one year can be set against another. */
export const sameQuestions = (store: CoreStore, stateAbbr: string, year: number): ReportingTrendRow | undefined =>
  store.reportingTrend.get(keyOf(SAME, year, stateAbbr));

type RowsByYear = Array<[year: number, rows: ReportingTrendRow[]]>;

/** One group's rows of the 50 states and D.C., oldest year first. */
function rowsByYear(store: CoreStore, group: string): RowsByYear {
  const years = new Map<number, ReportingTrendRow[]>();
  for (const r of store.reportingTrend.values()) {
    if (r.group !== group || !is50StateOrDc(store, r.stateAbbr)) continue;
    const rows = years.get(r.year);
    if (rows) rows.push(r);
    else years.set(r.year, [r]);
  }
  return [...years].sort(([a], [b]) => a - b);
}

const typical = (rows: ReportingTrendRow[], of: (r: ReportingTrendRow) => number) => computeQuantiles(rows.map(of))!.median;
const low = (rows: ReportingTrendRow[]) => rows.filter((r) => r.answered < LOW_REPORTING_THRESHOLD).length;

/** How fully offices answered, with the questions that every survey asked apart from newer ones. */
export function reportingTrendPanels(store: CoreStore): DataPanel[] {
  const [same, newer] = [rowsByYear(store, SAME), rowsByYear(store, NEWER)];
  if (same.length < 2) return [];
  const [[first, then], [latest, now]] = [same[0]!, same.at(-1)!];
  const [newest] = newer.at(-1)?.[1] ?? [];
  const lowPct = pct(LOW_REPORTING_THRESHOLD);
  const reference = { value: LOW_REPORTING_THRESHOLD, label: `${lowPct}: a state below this counts as low` };
  const inHundred = (rows: ReportingTrendRow[]) => Math.round(typical(rows, (r) => r.answered) * 100);
  const answers = (label: string, years: RowsByYear): TrendLine => ({
    label,
    points: years.map(([year, rows]) => ({
      year,
      value: typical(rows, (r) => r.answered),
      detail: `${countOf(rows[0]!.questions, 'question')}, ${countOf(low(rows), 'state')} below ${lowPct}`,
    })),
  });
  const lowByYear = (years: RowsByYear) => joinWords(years.map(([year, rows]) => `${low(rows)} in ${year}`));

  return [
    {
      id: 'reporting-trend',
      eyebrow: `Federal election survey, ${yearSpan([first, latest])}`,
      heading: 'Do offices answer less than they used to?',
      text:
        `Of the questions asked in every survey, the typical state answered ${inHundred(then)} in every 100 in ${first} and ${inHundred(now)} in ${latest}.` +
        (newest ? ` Of the newly added ones, it answered ${inHundred(newer.at(-1)![1])}.` : '') +
        ' We keep the two apart, because a longer survey can look like offices that stopped answering.',
      trend: [
        {
          label: 'All missing (−99)',
          text: 'The share of questions answered with a number. A blank and “not available” (code −99) both count as missing.',
          lines: [answers('Questions asked every cycle', same), ...(newest ? [answers('Newly added questions', newer)] : [])],
          reference,
          note: `States below ${lowPct} on questions asked every cycle: ${lowByYear(same)}.${newest ? ` On newly added ones: ${lowByYear(newer)}.` : ''}`,
        },
        {
          label: 'True tracking loss only',
          text: `Here an answer is missing only if the office gave a number above zero in an earlier survey since ${first} and now says “not available”. Zero to “not available” doesn't count, because the office may only have changed how it says that it has none.`,
          lines: [
            {
              label: 'Questions asked every cycle',
              points: same.slice(1).map(([year, rows]) => ({
                year,
                value: typical(rows, (r) => 1 - r.stoppedShare),
                detail: `${countOf(rows.reduce((sum, r) => sum + r.stopped, 0), 'number')} stopped`,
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
                formatted: `${pct(r.stoppedShare)} of answers (${r.stopped.toLocaleString('en-US')})`,
                to: `/places/${r.stateAbbr.toLowerCase()}`,
              })),
          },
          note: `${first} has no earlier survey here to compare with, so the line starts in ${same[1]![0]}.`,
        },
      ],
      note:
        `This counts all ${now[0]!.questions} questions that every survey since ${first} asked${newest ? `, and ${newest.questions} newer ones in ${latest}` : ''}. ` +
        `The reporting score counts only the ${now[0]!.mainQuestions + (newest?.mainQuestions ?? 0)} main ones. ` +
        "An empty row for “other” kinds isn't missing here, because most offices have nothing to put in it.",
      link: { label: 'See the numbers for every state', to: `/data/${REPORTING_TABLE}` },
    },
  ];
}

const loadSeries = (): Promise<Row[]> =>
  loadOptionalParquetTable(SERIES_TABLE, [
    'Year', 'State_Abbr', 'series', 'offices_with_one_number', 'voters', 'voters_counted', 'total_counted', 'combined', 'asked_apart',
  ]);

/** Registrations through motor vehicle offices. One survey asked for automatic ones apart, so this adds the two up. */
export async function motorVehiclePanels(store: CoreStore, load = loadSeries): Promise<DataPanel[]> {
  const byYear = new Map<number, Record<'voters' | 'counted' | 'total' | 'combined' | 'apart' | 'oneNumber', number>>();
  for (const r of await load()) {
    if (str(r.series) !== 'motor_vehicle_registrations' || !is50StateOrDc(store, str(r.State_Abbr))) continue;
    const sum = byYear.get(count(r.Year)) ?? { voters: 0, counted: 0, total: 0, combined: 0, apart: 0, oneNumber: 0 };
    sum.voters += count(r.voters);
    sum.counted += count(r.voters_counted);
    sum.total += count(r.total_counted);
    sum.combined += count(r.combined);
    sum.apart += count(r.asked_apart);
    sum.oneNumber += count(r.offices_with_one_number);
    byYear.set(count(r.Year), sum);
  }
  const years = [...byYear].sort(([a], [b]) => a - b);
  const covered = (s: { voters: number; counted: number }) => (s.voters > 0 ? s.counted / s.voters : 0);
  const usable = years.filter(([, s]) => covered(s) >= MIN_COVERAGE && s.total > 0);
  if (usable.length < 2) return [];
  const shown = years.filter(([year]) => year >= usable[0]![0]);
  const isUsable = (year: number) => usable.some(([y]) => y === year);
  const split = usable.filter(([, s]) => s.apart > 0);
  const coverages = usable.map(([, s]) => covered(s));

  const splitNote = split.map(([year, s]) => {
    const before = usable.filter(([y]) => y < year).at(-1);
    const alone = (s.combined - s.apart) / s.total;
    const looksLike = before && alone < before[1].combined / before[1].total ? `, which looks like a fall from ${before[0]}` : '';
    return `The ${year} survey asked for automatic registrations on their own. Without them the number is ${pct(alone)}${looksLike}. But ${countOf(s.oneNumber, 'office')} couldn't tell the two apart and gave one number for both, so only the sum can be compared across years.`;
  });
  return [
    {
      id: 'motor-vehicle-trend',
      eyebrow: `Federal election survey, ${yearSpan(usable.map(([year]) => year))}`,
      heading: 'How many registrations come through motor vehicle offices?',
      text: 'Of the voter registrations and updates that election offices received in the two years before each election, the share that came through a motor vehicle office or an automatic program.',
      trend: [
        {
          label: 'Share of registrations and updates',
          text: `Only offices that gave usable numbers count. They serve ${pct(Math.min(...coverages))} to ${pct(Math.max(...coverages))} of registered voters, depending on the year.`,
          lines: [
            {
              label: 'Motor vehicle offices and automatic programs',
              points: shown.map(([year, s]) => ({
                year,
                value: isUsable(year) ? s.combined / s.total : null,
                detail: `from offices with ${pct(covered(s))} of registered voters`,
              })),
            },
            ...(split.length > 0
              ? [{ label: 'Without automatic registrations', open: true as const, points: split.map(([year, s]) => ({ year, value: (s.combined - s.apart) / s.total, detail: 'motor vehicle offices only' })) }]
              : []),
          ],
          note: splitNote.join(' ') || undefined,
        },
      ],
      link: { label: 'See the numbers for every state', to: `/data/${SERIES_TABLE}` },
    },
  ];
}
