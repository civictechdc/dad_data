// "Chart and compare", without the data. A sheet holds every place's row for one measure, level and year. Everything a
// reader can choose on the page (a state, a place, an order, a second measure) is worked out from sheets here. The
// server makes them from its tables; the static site saves them as files and reads them with this same code, so a
// filter doesn't need the tables. Nothing here may import the store or its data.

import { isRoughMeasure } from '../rough-measures.js';
import { comparisonGroupFor, isWithinState } from '../within-state.js';
import { computeQuantiles, normalizeVcuSearchBaseName, standing, toCsv } from './analytics.js';
import { isMailRate } from './mail-gap.js';
import { flag, int, text } from './query.js';
import { isGenuineSubsetMeasure } from './site-integrity.js';
import { LOW_REPORTING_THRESHOLD } from './thresholds.js';
import type { WithBasis } from './turnout.js';
import type { MeasureOption, MeasureUnit, PeerStatus, StateTileDatum } from './types.js';

export interface ExploreRow extends WithBasis {
  id: string;
  name: string;
  stateAbbr: string;
  stateName: string;
  countyFips: string | null;
  primaryCountyFips?: string | null;
  year: number;
  value: number | null;
  formattedValue: string;
  compareValue: number | null;
  formattedCompareValue: string | null;
  peerMedian: number | null;
  zScore: number | null;
  /** A county's rate adjusted for its size, and null where rates aren't adjusted. `value` stays the raw rate. */
  adjusted: number | null;
  formattedAdjusted: string | null;
  /** The likely range (95% Wilson interval) of the raw rate, in the measure's own unit. */
  wilsonLow: number | null;
  wilsonHigh: number | null;
  formattedRange: string | null;
  numerator: number | null;
  denominator: number | null;
  registeredVoters: number | null;
  reportingPct: number | null;
  measureCoverage: number;
  status: PeerStatus;
  statusLabel: string;
  hasErrata: boolean;
  /** Whether the number rests on one that is unusual, but not proven wrong. */
  usesUnusual?: boolean;
  /** Rejected mail ballots from voters who already had another ballot accepted. Only under the rate of rejected ones. */
  repeatBallots?: number | null;
  /** That rate without them, where they are many. */
  repeatNote?: string | null;
  /** Sum of counted+rejected overages across offices with <1% mail mismatch behind a mail rate. */
  mailGap?: number | null;
  /** Plain-English disclosure for `mailGap` (distinguishes single-office vs multi-office areas). */
  mailGapNote?: string | null;
  /** Share of the place's voters covered when some offices are missing (< 95%). */
  partialCoverage?: number | null;
  coverageNote?: string | null;
  countyRollupCompletenessTier?: string | null;
  isStatisticalCountyRollup?: boolean;
  isMultiCountyVcu?: boolean;
  vcuAdminGrain?: string | null;
}

export type ExploreLevel = 'county' | 'state' | 'town';

export interface ExploreResponse {
  measureKey: string;
  measureLabel: string;
  measureUnit: MeasureUnit;
  compareWithKey: string | null;
  compareWithLabel: string | null;
  compareWithUnit: MeasureUnit | null;
  level: ExploreLevel;
  /** When no place at this level has a number: the levels where the same year and filters do find some. */
  otherLevels: Array<{ level: ExploreLevel; reportedCount: number }>;
  townLevelAvailable?: boolean;
  year: number;
  availableYears: number[];
  measureOptions: MeasureOption[];
  minCoveragePct: number;
  totalMatched: number;
  reportedCount: number;
  notReportedCount: number;
  page: number;
  pageSize: number;
  sortBy: string;
  sortDir: 'asc' | 'desc';
  /** Where county rates are adjusted for size: each is worked out as if the county had `weight` more `cases` at `rate`. */
  adjustment: { rate: string; weight: number; cases: string } | null;
  summary: {
    median: number | null;
    p25: number | null;
    p75: number | null;
    coveragePct: number;
  };
  rows: ExploreRow[];
  scatterPoints: Array<{
    id: string;
    name: string;
    stateAbbr: string;
    countyFips: string | null;
    x: number;
    y: number;
    status: PeerStatus;
    size: number;
    partialCoverage?: number | null;
  }>;
  stateMap: StateTileDatum[];
  stateMapLegend?: Array<{ level: number; label: string }>;
  stateMapNote?: string;
}

export interface ExploreQueryParams {
  measure?: string;
  compareWith?: string;
  level?: ExploreLevel;
  year?: number;
  state?: string;
  q?: string;
  hideErrata?: boolean;
  minCoverage80?: boolean;
  /** `value`, the default, is the number that a row leads with: a county's adjusted rate, if it has one. `raw` never is. */
  sortBy?: string;
  sortDir?: 'asc' | 'desc';
  page?: number;
  pageSize?: number;
}

/** What an address asks for. */
export function exploreParams(q: URLSearchParams): ExploreQueryParams {
  const [level, sortDir] = [q.get('level'), q.get('sortDir')];
  return {
    measure: text(q, 'measure'),
    compareWith: text(q, 'compareWith'),
    level: level === 'state' || level === 'town' ? level : 'county',
    year: int(q, 'year'),
    state: text(q, 'state'),
    q: text(q, 'q'),
    hideErrata: flag(q, 'hideErrata'),
    minCoverage80: flag(q, 'minCoverage80'),
    sortBy: text(q, 'sortBy'),
    // Not every measure starts with the highest number, so an address that doesn't say leaves it open.
    sortDir: sortDir === 'asc' || sortDir === 'desc' ? sortDir : undefined,
    page: int(q, 'page'),
    pageSize: int(q, 'pageSize'),
  };
}

/** Which sheet: one measure, at one level, in one year. */
export interface ExploreTarget {
  measureKey: string;
  level: ExploreLevel;
  year: number;
}

/** What no filter changes, however few places are left. */
type Fixed = Pick<
  ExploreResponse,
  | 'measureKey' | 'measureLabel' | 'measureUnit' | 'level' | 'townLevelAvailable' | 'year' | 'availableYears'
  | 'measureOptions' | 'minCoveragePct' | 'adjustment' | 'stateMap' | 'stateMapLegend' | 'stateMapNote'
>;

/** Every place's row for one measure, level and year, in the order of the tables. */
export interface ExploreSheet {
  fixed: Fixed;
  rows: ExploreRow[];
  /** Names as offices filed them, where a row shows another. A search for a place looks through these. */
  filedNames: Record<string, string>;
  /** Whether the rows say how many rejected ballots came from voters with another one. */
  hasRepeats: boolean;
}

export const EXPLORE_LEVELS: readonly ExploreLevel[] = ['county', 'state', 'town'];

/** The years with a number, for each level and measure. */
export type ExploreYears = (level: ExploreLevel, measureKey: string) => readonly number[] | undefined;

/** Which sheet answers a request. Anything that doesn't exist falls back to what the page opens with. */
export function exploreTarget(params: ExploreQueryParams, years: ExploreYears, latestYear: number) {
  const level: ExploreLevel = params.level === 'state' || params.level === 'town' ? params.level : 'county';
  const measureKey = params.measure && years(level, params.measure) ? params.measure : 'mail_rejection_rate';
  const compareWithKey =
    params.compareWith && params.compareWith !== measureKey && years(level, params.compareWith) ? params.compareWith : null;
  const availableYears = [...(years(level, measureKey) ?? [])];
  const year = params.year && availableYears.includes(params.year) ? params.year : availableYears[0] ?? latestYear;
  return { measureKey, level, compareWithKey, availableYears, year };
}

/** What a search for a place looks through: its name, its state and its code. */
function searchText({ fixed: { level }, filedNames }: ExploreSheet, r: ExploreRow): string {
  if (level === 'state') return `${r.name} ${r.stateAbbr}`.toLowerCase();
  const name = r.name.slice(0, -`, ${r.stateAbbr}`.length);
  // "Boston MA" should find the City of Boston.
  const names = level === 'town' ? `${filedNames[r.id] ?? name} ${normalizeVcuSearchBaseName(name)}` : name;
  return `${names} ${r.stateAbbr} ${r.id}`.toLowerCase();
}

/** The rows that fit the filters, in the order of the tables. */
function matching(sheet: ExploreSheet, params: ExploreQueryParams): ExploreRow[] {
  const state = params.state?.trim().toUpperCase();
  const place = params.q?.trim().toLowerCase();
  return sheet.rows.filter(
    (r) =>
      (!state || r.stateAbbr === state) &&
      (!place || searchText(sheet, r).includes(place)) &&
      !(params.hideErrata && r.hasErrata) &&
      !(
        params.minCoverage80 &&
        (r.reportingPct === null ||
          r.reportingPct < LOW_REPORTING_THRESHOLD ||
          (r.value !== null && r.measureCoverage < LOW_REPORTING_THRESHOLD))
      ),
  );
}

const reported = (rows: readonly ExploreRow[]) => rows.filter((r) => r.value !== null);

/** Whether the filters leave no number, so that the other levels' sheets are needed to say where there are some. */
export const leavesNoNumber = (sheet: ExploreSheet, params: ExploreQueryParams): boolean => reported(matching(sheet, params)).length === 0;

/** Puts the second measure's numbers beside the first's. Both sheets have the same places. */
function withSecond(rows: ExploreRow[], second: ExploreSheet): ExploreRow[] {
  const byId = new Map(second.rows.map((r) => [r.id, r]));
  return rows.map((r) => {
    const other = byId.get(r.id);
    return {
      ...r,
      // At most one of the two columns is turnout.
      denominatorBasis: r.denominatorBasis ?? other?.denominatorBasis,
      compareValue: other?.value ?? null,
      formattedCompareValue: other?.formattedValue ?? null,
    };
  });
}

function rowsInOrder(sheet: ExploreSheet, params: ExploreQueryParams, second: ExploreSheet | null) {
  const { measureKey } = sheet.fixed;
  const found = matching(sheet, params);
  const rows = second ? withSecond(found, second) : found;
  const genuineSubset = isGenuineSubsetMeasure(measureKey);
  const rough = isRoughMeasure(measureKey);
  const sortBy = params.sortBy || (rough ? 'name' : 'value');
  const sortDir: 'asc' | 'desc' = params.sortDir
    ? params.sortDir === 'asc'
      ? 'asc'
      : 'desc'
    : rough && !params.sortBy
      ? 'asc'
      : 'desc';
  const dirMul = sortDir === 'asc' ? 1 : -1;

  const sortValue = (r: ExploreRow): number | null => {
    switch (sortBy) {
      case 'reportingPct':
        return r.reportingPct;
      case 'registeredVoters':
        return r.registeredVoters;
      case 'compareValue':
        return r.compareValue;
      case 'zScore':
        return r.zScore;
      case 'status':
        return standing(r);
      case 'margin':
        if (r.wilsonLow !== null && r.wilsonHigh !== null) return r.wilsonHigh - r.wilsonLow;
        return genuineSubset ? null : r.zScore;
      case 'raw':
        return r.value;
      default:
        return r.adjusted ?? r.value;
    }
  };
  const demoteUnusual = sortBy === 'value' || sortBy === 'status' || sortBy === 'zScore';
  rows.sort((a, b) => {
    if (sortBy === 'name') return a.name.localeCompare(b.name) * dirMul;
    const av = sortValue(a);
    const bv = sortValue(b);
    if (av === null && bv === null) return a.name.localeCompare(b.name);
    if (av === null) return 1;
    if (bv === null) return -1;
    if (demoteUnusual && Boolean(a.usesUnusual) !== Boolean(b.usesUnusual)) {
      return a.usesUnusual ? 1 : -1;
    }
    return (av - bv) * dirMul;
  });
  return { rows, sortBy, sortDir };
}

/**
 * The answer to one request. `second` is the sheet of the measure to compare with, and `others` those of the other
 * levels in the same year, needed only when `leavesNoNumber`.
 */
export function answerExplore(
  sheet: ExploreSheet,
  params: ExploreQueryParams,
  second: ExploreSheet | null = null,
  others: readonly ExploreSheet[] = [],
): ExploreResponse {
  const { measureKey } = sheet.fixed;
  const { rows, sortBy, sortDir } = rowsInOrder(sheet, params, second);
  const reportedRows = reported(rows);
  // States count different election costs, so withhold pooled cross-state medians unless filtered to one state.
  const summaryQ = isWithinState(measureKey) && !params.state?.trim() ? null : computeQuantiles(reportedRows.map((r) => r.value));
  const otherLevels = reportedRows.length
    ? []
    : others
        .map((other) => ({ level: other.fixed.level, reportedCount: reported(matching(other, params)).length }))
        .filter((l) => l.reportedCount > 0);

  // Build balanced scatter points across higher, typical, and lower bands
  const scatterCandidates = reportedRows.filter((r) =>
    second ? r.compareValue !== null : r.registeredVoters !== null && r.registeredVoters > 0,
  );
  const sampleEvenly = <T,>(arr: T[], maxCount: number): T[] => {
    if (arr.length <= maxCount) return arr;
    const stride = arr.length / maxCount;
    const out: T[] = [];
    for (let i = 0; i < maxCount; i++) {
      out.push(arr[Math.floor(i * stride)]!);
    }
    return out;
  };
  const typicalPts = sampleEvenly(
    scatterCandidates.filter((r) => r.status === 'typical' || r.status === 'no_comparison'),
    210,
  );
  const lowerPts = sampleEvenly(
    scatterCandidates.filter((r) => r.status === 'lower'),
    70,
  );
  const higherPts = sampleEvenly(
    scatterCandidates.filter((r) => r.status === 'higher'),
    100,
  );
  const scatterPoints = [...typicalPts, ...lowerPts, ...higherPts].map((r) => ({
    id: r.id,
    name: r.name,
    stateAbbr: r.stateAbbr,
    countyFips: r.countyFips ?? r.primaryCountyFips ?? null,
    x: second ? (r.compareValue as number) : Math.log10(Math.max(100, r.registeredVoters ?? 100)),
    y: r.value as number,
    status: r.status,
    size: r.registeredVoters ?? 10_000,
    partialCoverage: r.partialCoverage ?? null,
  }));

  const pageSize = Math.min(200, Math.max(10, params.pageSize ?? 50));
  const page = Math.max(1, params.page ?? 1);
  const start = (page - 1) * pageSize;

  return {
    ...sheet.fixed,
    compareWithKey: second?.fixed.measureKey ?? null,
    compareWithLabel: second?.fixed.measureLabel ?? null,
    compareWithUnit: second?.fixed.measureUnit ?? null,
    otherLevels,
    totalMatched: rows.length,
    reportedCount: reportedRows.length,
    notReportedCount: rows.length - reportedRows.length,
    page,
    pageSize,
    sortBy,
    sortDir,
    summary: {
      median: summaryQ?.median ?? null,
      p25: summaryQ?.p25 ?? null,
      p75: summaryQ?.p75 ?? null,
      coveragePct: rows.length > 0 ? Math.round((reportedRows.length / rows.length) * 100) : 0,
    },
    rows: rows.slice(start, start + pageSize),
    scatterPoints,
  };
}

/** The same table as a file, with every row and not only the page on screen. */
export function exploreSheetCsv(
  sheet: ExploreSheet,
  params: ExploreQueryParams,
  second: ExploreSheet | null = null,
): { filename: string; csv: string } {
  const { measureKey, level, year, adjustment } = sheet.fixed;
  const compareWithKey = second?.fixed.measureKey ?? null;
  const { rows: allRows } = rowsInOrder(sheet, params, second);
  const hasTurnout = [measureKey, compareWithKey].includes('turnout_rate');
  const headers = [
    'place_name',
    'state_abbr',
    'county_fips',
    'year',
    measureKey,
    'formatted_value',
    ...(adjustment ? ['adjusted_for_county_size'] : []),
    ...(compareWithKey ? [compareWithKey, 'formatted_compare_value'] : []),
    ...(hasTurnout ? ['denominator_basis'] : []),
    'status',
    'peer_median',
    'comparison_group',
    'z_score',
    'wilson_95_low',
    'wilson_95_high',
    'numerator',
    'denominator',
    'registered_voters',
    'reporting_completeness',
    'measure_coverage',
    'has_known_errata',
    'uses_unusual_number',
    ...(isMailRate(measureKey) ? ['mail_overage_ballots_in_affected_offices', 'mail_overage_note'] : []),
    ...(sheet.hasRepeats ? ['rejected_because_another_ballot_was_accepted'] : []),
  ];
  const comparisonGroup = comparisonGroupFor(measureKey, level);
  const rows = allRows.map((r) => [
    r.name,
    r.stateAbbr,
    r.countyFips ?? '',
    r.year,
    r.value,
    r.formattedValue,
    ...(adjustment ? [r.adjusted] : []),
    ...(compareWithKey ? [r.compareValue, r.formattedCompareValue ?? ''] : []),
    ...(hasTurnout ? [r.denominatorBasis ?? ''] : []),
    r.statusLabel,
    r.peerMedian,
    comparisonGroup,
    r.zScore !== null ? Number(r.zScore.toFixed(3)) : null,
    r.wilsonLow !== null ? Number(r.wilsonLow.toFixed(4)) : null,
    r.wilsonHigh !== null ? Number(r.wilsonHigh.toFixed(4)) : null,
    r.numerator,
    r.denominator,
    r.registeredVoters,
    r.reportingPct !== null ? Number(r.reportingPct.toFixed(4)) : null,
    r.measureCoverage !== null ? Number(r.measureCoverage.toFixed(4)) : null,
    r.hasErrata,
    Boolean(r.usesUnusual),
    ...(isMailRate(measureKey) ? [r.mailGap ?? null, r.mailGapNote ?? ''] : []),
    ...(sheet.hasRepeats ? [r.repeatBallots ?? null] : []),
  ]);
  const filename = `data-and-democracy_${measureKey}_${level}_${year}.csv`;
  return { filename, csv: toCsv(headers, rows) };
}

/** A sheet as it is saved: column by column, which is much smaller than row by row. */
export interface PackedSheet extends Omit<ExploreSheet, 'rows'> {
  rowCount: number;
  columns: Record<string, unknown[]>;
}

/** Stands for a column that a row doesn't have, which isn't the same as an empty one. No cell is a list otherwise. */
const ABSENT: readonly unknown[] = [];
const isAbsent = (cell: unknown) => Array.isArray(cell);

export function packSheet({ rows, ...sheet }: ExploreSheet): PackedSheet {
  const names = [...new Set(rows.flatMap((r) => Object.keys(r)))] as Array<keyof ExploreRow>;
  return { ...sheet, rowCount: rows.length, columns: Object.fromEntries(names.map((name) => [name, rows.map((r) => r[name] === undefined ? ABSENT : r[name])])) };
}

export function unpackSheet({ rowCount, columns, ...sheet }: PackedSheet): ExploreSheet {
  const cells = Object.entries(columns);
  const row = (at: number) => Object.fromEntries(cells.flatMap(([name, column]) => (isAbsent(column[at]) ? [] : [[name, column[at]]])));
  return { ...sheet, rows: Array.from({ length: rowCount }, (_, at) => row(at) as unknown as ExploreRow) };
}
