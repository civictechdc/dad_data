// "Chart and compare": one measure for every county, state or town, ranked, filtered and downloadable. Pure functions
// over the loaded store plus async loaders (`loadExploreData`, `loadExploreCsv`) called by `data-service.ts`.

import { UNUSUAL } from '../inconsistent.js';
import { comparisonGroupFor, isWithinState } from '../within-state.js';
import {
  cleanNumeric,
  computeQuantiles,
  erratumMatchesPlace,
  isDataError,
  formatMeasureValue,
  formatWilsonCI,
  isMaterialPartialCounty,
  normalizeVcuSearchBaseName,
  standing,
  toCsv,
  wilsonInterval,
} from './analytics.js';
import { isGenuineSubsetMeasure } from './site-integrity.js';
import {
  buildMeasureOptions,
  getAvailableYearsForMeasure,
  getCountyUniverseForMeasure,
  getMetricFromCounty,
  getMetricFromVcu,
  is50StateOrDc,
  LOW_REPORTING_THRESHOLD,
  MEASURE_SPECS,
  metricsByState,
  stateTotals,
  wordsFor,
  type CoreStore,
} from './core-store.js';
import { erratumAppliesTo } from './held-back.js';
import { exploreMailGapNote, isMailRate, mailGapSummary } from './mail-gap.js';
import { partialNote, showMetric } from './missing.js';
import type { Metric, Office } from './offices.js';
import { comparedNumber, compareWithSimilar, compareWithState, compareWithStates } from './peers.js';
import { loadExploreRepeats, noteRepeats, repeatsIn, statesHighByRepeats, type RepeatIndex } from './repeat-ballots.js';
import { adjustedValue, typicalCounty } from './small-counties.js';
import { partialShare } from './state-rate-math.js';
import { isRoughMeasure } from './survey-estimates.js';
import type { WithBasis } from './turnout.js';
import type { MeasureOption, MeasureUnit, PeerComparison, PeerStatus, StateTileDatum } from './types.js';
import { buildStateTileMap } from './views.js';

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

const EXPLORE_LEVELS: ExploreLevel[] = ['county', 'state', 'town'];

export function resolveExploreTarget(store: CoreStore, params: ExploreQueryParams) {
  const measureKey = params.measure && MEASURE_SPECS[params.measure] ? params.measure : 'mail_rejection_rate';
  const level: ExploreLevel = params.level === 'state' || params.level === 'town' ? params.level : 'county';
  const compareWithKey =
    params.compareWith && MEASURE_SPECS[params.compareWith] && MEASURE_SPECS[params.compareWith]!.key !== measureKey
      ? params.compareWith
      : null;
  const availableYears = getAvailableYearsForMeasure(store, measureKey, level);
  const year = params.year && availableYears.includes(params.year) ? params.year : availableYears[0] ?? store.latestYear;
  return { measureKey, level, compareWithKey, availableYears, year };
}

function exploreRows(store: CoreStore, params: ExploreQueryParams, unusual: ReadonlySet<string> = new Set(), repeats?: RepeatIndex) {
  const { measureKey, level, compareWithKey, availableYears, year } = resolveExploreTarget(store, params);
  const inStates = metricsByState(store, year, measureKey);
  const comparedInStates = compareWithKey ? metricsByState(store, year, compareWithKey) : null;
  const spec = wordsFor(measureKey, inStates.values());
  const compareSpec = compareWithKey ? wordsFor(compareWithKey, comparedInStates!.values()) : null;
  const stateFilter = params.state ? params.state.trim().toUpperCase() : '';
  const qFilter = params.q ? params.q.trim().toLowerCase() : '';
  const hideErrata = Boolean(params.hideErrata);
  const minCoverage80 = Boolean(params.minCoverage80);

  const rows: ExploreRow[] = [];
  const area = level === 'state' ? 'state' : 'county';
  // From every clean county that year, so that a filter never moves a county's adjusted rate.
  const typical = level === 'county' ? typicalCounty(store, measureKey, year, unusual) : null;
  /** What a share is multiplied by to be in the measure's unit. */
  const scale = spec.unit === 'per1k' ? 1000 : 1;
  const genuineSubset = isGenuineSubsetMeasure(measureKey);
  /** The columns that hold the measure itself, at every level. `compare` puts another rate of the place in its stead. */
  const measured = (
    id: string,
    mv: Metric,
    cv: Metric | null,
    compare: (rate?: number) => PeerComparison,
    place: string,
    offices: () => readonly Office[],
    areaId?: string,
  ) => {
    const cmp = compare();
    const wilson = genuineSubset ? wilsonInterval(mv.numerator, mv.denominator) : null;
    const adjusted = adjustedValue(mv, measureKey, typical);
    const base = comparedNumber(measureKey, year, mv, cmp);
    const usesUnusual = base.value !== null && unusual.has(id);
    const qualified =
      usesUnusual && (base.status === 'higher' || base.status === 'lower')
        ? { status: 'no_comparison' as const, statusLabel: UNUSUAL }
        : {};
    const repeatBallots = repeats && !usesUnusual ? repeatsIn(offices(), area, mv.numerator, repeats, areaId, year) : undefined;
    const gap = isMailRate(measureKey) ? mailGapSummary(measureKey, mv, offices, area) : null;
    return {
      ...base,
      ...qualified,
      ...(repeatBallots !== undefined ? { repeatBallots, repeatNote: noteRepeats(mv, repeatBallots, compare) } : {}),
      ...(isMailRate(measureKey) && { mailGap: gap?.ballots ?? null, mailGapNote: exploreMailGapNote(gap) }),
      ...(usesUnusual ? { usesUnusual: true } : {}),
      // At most one of the two columns is turnout.
      denominatorBasis: mv.denominatorBasis ?? cv?.denominatorBasis,
      adjusted,
      formattedAdjusted: adjusted === null ? null : formatMeasureValue(adjusted, spec.unit),
      compareValue: cv?.value ?? null,
      formattedCompareValue: cv && compareWithKey ? showMetric(cv, compareWithKey, year) : null,
      wilsonLow: wilson && wilson.low * scale,
      wilsonHigh: wilson && wilson.high * scale,
      formattedRange: formatWilsonCI(wilson, spec.unit),
      measureCoverage: mv.coverage,
      partialCoverage: partialShare(mv, area),
      coverageNote: partialNote(mv, place, area),
    };
  };

  if (level === 'state') {
    const states = Array.from(store.statesByAbbr.values()).filter((s) => !s.isTerritory);
    for (const st of states) {
      if (stateFilter && st.abbr !== stateFilter) continue;
      if (qFilter && !`${st.name} ${st.abbr}`.toLowerCase().includes(qFilter)) continue;
      const mv = inStates.get(st.abbr)!;
      const cv = comparedInStates?.get(st.abbr) ?? null;
      const sc = store.scoreStateByStateYear.get(`${year}:${st.abbr}`);
      const repPct = cleanNumeric(sc?.reported_of_applicable_share, { maxRate: 1 });
      const hasErrata = (store.errataByState.get(st.abbr) ?? []).some(
        (e) => isDataError(e) && erratumMatchesPlace(e, { stateAbbr: st.abbr, year, measureKey }),
      );
      if (hideErrata && hasErrata) continue;
      if (
        minCoverage80 &&
        (repPct === null ||
          repPct < LOW_REPORTING_THRESHOLD ||
          (mv.value !== null && mv.coverage < LOW_REPORTING_THRESHOLD))
      ) {
        continue;
      }

      rows.push({
        id: st.abbr,
        name: st.name,
        stateAbbr: st.abbr,
        stateName: st.name,
        countyFips: null,
        year,
        ...measured(
          st.abbr,
          mv,
          cv,
          // Compared with the other states, as on the state's own page.
          (rate) => compareWithStates(store, st.abbr, year, measureKey, rate ?? mv.value, inStates),
          st.name,
          () => store.officesByStateYear.get(`${year}:${st.abbr}`) ?? [],
          st.abbr,
        ),
        registeredVoters: stateTotals(store, st.abbr, year).registeredVoters,
        reportingPct: repPct,
        hasErrata,
      });
    }
  } else if (level === 'town') {
    const vcus = store.vcuRows.filter(
      (v) => v.year === year && is50StateOrDc(store, v.stateAbbr) && (!stateFilter || v.stateAbbr === stateFilter),
    );

    for (const v of vcus) {
      if (
        qFilter &&
        !`${v.surveyName ?? v.jurisdictionName} ${normalizeVcuSearchBaseName(v.jurisdictionName)} ${v.stateAbbr} ${v.canonicalGeoId}`
          .toLowerCase()
          .includes(qFilter)
      ) {
        continue;
      }

      const mv = getMetricFromVcu(v, measureKey);
      const cv = compareWithKey ? getMetricFromVcu(v, compareWithKey) : null;

      // Metric-specific small-N guard: do not hide large cities on mail/purge metrics just
      // because row-level smallNSuppressedFlag fired for <30 provisional ballots.
      const measureSmallNSuppressed =
        (mv.value === null && v.smallNSuppressedFlag) ||
        (mv.denominator !== null && mv.denominator < 30);
      const removalErrataSuppressed =
        (measureKey === 'purge_rate' || measureKey === 'nonvoting_removal_rate') &&
        Boolean(v.hasUpstreamErrataFlag) &&
        mv.value === null;
      const place = { ...v, fips: v.countyFips };
      const hasErrata =
        (v.heldBack !== null && mv.value === null) ||
        measureSmallNSuppressed ||
        removalErrataSuppressed ||
        (measureKey === 'voters_per_pollworker' && v.pworkerStatutoryFloorFlag) ||
        (store.errataByState.get(v.stateAbbr) ?? []).some((e) => isDataError(e) && erratumAppliesTo(e, place, measureKey));
      if (hideErrata && hasErrata) continue;

      if (
        minCoverage80 &&
        (v.reportingPct == null ||
          v.reportingPct < LOW_REPORTING_THRESHOLD ||
          (mv.value !== null && mv.coverage < LOW_REPORTING_THRESHOLD))
      ) {
        continue;
      }

      rows.push({
        id: v.canonicalGeoId,
        name: `${v.jurisdictionName}, ${v.stateAbbr}`,
        stateAbbr: v.stateAbbr,
        stateName: store.statesByAbbr.get(v.stateAbbr)?.name ?? v.stateAbbr,
        countyFips: v.countyFips,
        primaryCountyFips: v.primaryCountyFips ?? null,
        year,
        ...measured(
          v.canonicalGeoId,
          mv,
          cv,
          (rate) => compareWithState(store, v, measureKey, rate),
          v.jurisdictionName,
          () => (store.officeOfTown.has(v) ? [store.officeOfTown.get(v)!] : []),
        ),
        registeredVoters: v.registeredVoters,
        reportingPct: v.reportingPct ?? null,
        hasErrata,
        isStatisticalCountyRollup: false,
        isMultiCountyVcu: v.isMultiCountyVcu,
        vcuAdminGrain: v.vcuAdminGrain,
      });
    }
  } else {
    const counties = getCountyUniverseForMeasure(store, year, measureKey);

    const filtered = stateFilter ? counties.filter((c) => c.stateAbbr === stateFilter) : counties;

    for (const c of filtered) {
      if (qFilter && !`${c.countyName} ${c.stateAbbr} ${c.fips}`.toLowerCase().includes(qFilter)) {
        continue;
      }
      const hasErrata =
        isMaterialPartialCounty(c) ||
        (c.heldBack !== null && getMetricFromCounty(c, measureKey).value === null) ||
        (store.errataByState.get(c.stateAbbr) ?? []).some((e) => isDataError(e) && erratumAppliesTo(e, c, measureKey));
      if (hideErrata && hasErrata) continue;
      const mv = getMetricFromCounty(c, measureKey);
      if (
        minCoverage80 &&
        (c.reportingPct === null ||
          c.reportingPct < LOW_REPORTING_THRESHOLD ||
          (mv.value !== null && mv.coverage < LOW_REPORTING_THRESHOLD))
      ) {
        continue;
      }
      const cv = compareWithKey ? getMetricFromCounty(c, compareWithKey) : null;
      rows.push({
        id: c.fips,
        name: `${c.countyName}, ${c.stateAbbr}`,
        stateAbbr: c.stateAbbr,
        stateName: store.statesByAbbr.get(c.stateAbbr)?.name ?? c.stateAbbr,
        countyFips: c.fips,
        year,
        ...measured(
          c.fips,
          mv,
          cv,
          (rate) => compareWithSimilar(store, c, measureKey, unusual, rate),
          c.countyName,
          () => (store.officesByStateYear.get(`${year}:${c.stateAbbr}`) ?? []).filter((o) => o.countyFips === c.fips),
          c.fips,
        ),
        registeredVoters: c.registTot,
        reportingPct: c.reportingPct,
        hasErrata,
        countyRollupCompletenessTier: c.countyRollupCompletenessTier,
        isStatisticalCountyRollup: c.isStatisticalCountyRollup,
        vcuAdminGrain: c.geoReportingGrain,
      });
    }
  }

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

  const adjustment = typical && { rate: formatMeasureValue(typical.rate * scale, spec.unit), weight: typical.weight, cases: spec.nounPlural };
  return { measureKey, spec, compareWithKey, compareSpec, level, year, availableYears, sortBy, sortDir, adjustment, rows };
}

export function exploreData(
  store: CoreStore,
  params: ExploreQueryParams,
  unusual: ReadonlySet<string> = new Set(),
  stateUnusual?: ReadonlySet<string>,
  repeats?: RepeatIndex,
): ExploreResponse {
  const { measureKey, spec, compareWithKey, compareSpec, level, year, availableYears, sortBy, sortDir, adjustment, rows } =
    exploreRows(store, params, unusual, repeats);

  const reportedRows = rows.filter((r) => r.value !== null);
  const stateFilter = params.state ? params.state.trim().toUpperCase() : '';
  // States count different election costs, so withhold pooled cross-state medians unless filtered to one state.
  const summaryQ = isWithinState(measureKey) && !stateFilter ? null : computeQuantiles(reportedRows.map((r) => r.value));
  const otherLevels =
    reportedRows.length > 0
      ? []
      : EXPLORE_LEVELS.filter((l) => l !== level)
          .map((l) => {
            const other = exploreRows(store, { ...params, level: l, year });
            // A level without this year answers with its latest one, which is not what was asked.
            return { level: l, reportedCount: other.year === year ? other.rows.filter((r) => r.value !== null).length : 0 };
          })
          .filter((l) => l.reportedCount > 0);

  // Build balanced scatter points across higher, typical, and lower bands
  const scatterCandidates = reportedRows.filter((r) =>
    compareWithKey ? r.compareValue !== null : r.registeredVoters !== null && r.registeredVoters > 0,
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
    x: compareWithKey ? (r.compareValue as number) : Math.log10(Math.max(100, r.registeredVoters ?? 100)),
    y: r.value as number,
    status: r.status,
    size: r.registeredVoters ?? 10_000,
    partialCoverage: r.partialCoverage ?? null,
  }));

  const pageSize = Math.min(200, Math.max(10, params.pageSize ?? 50));
  const page = Math.max(1, params.page ?? 1);
  const start = (page - 1) * pageSize;

  const tileMap = buildStateTileMap(store, year, measureKey, stateUnusual ?? (level === 'state' ? unusual : undefined));
  return {
    measureKey,
    measureLabel: spec.label,
    measureUnit: spec.unit,
    compareWithKey,
    compareWithLabel: compareSpec?.label ?? null,
    compareWithUnit: compareSpec?.unit ?? null,
    level,
    otherLevels,
    townLevelAvailable: store.vcuRows.length > 0,
    year,
    availableYears,
    measureOptions: buildMeasureOptions(store),
    minCoveragePct: Math.round(LOW_REPORTING_THRESHOLD * 100),
    totalMatched: rows.length,
    reportedCount: reportedRows.length,
    notReportedCount: rows.length - reportedRows.length,
    page,
    pageSize,
    sortBy,
    sortDir,
    adjustment,
    summary: {
      median: summaryQ?.median ?? null,
      p25: summaryQ?.p25 ?? null,
      p75: summaryQ?.p75 ?? null,
      coveragePct: rows.length > 0 ? Math.round((reportedRows.length / rows.length) * 100) : 0,
    },
    rows: rows.slice(start, start + pageSize),
    scatterPoints,
    stateMap: tileMap.states,
    stateMapLegend: tileMap.legend,
    ...(tileMap.note ? { stateMapNote: tileMap.note } : {}),
  };
}

export function exploreCsv(
  store: CoreStore,
  params: ExploreQueryParams,
  unusual: ReadonlySet<string> = new Set(),
  repeats?: RepeatIndex,
): { filename: string; csv: string } {
  // Query full unpaginated rows directly so bulk CSV exports are never truncated by UI page limits
  const { measureKey, compareWithKey, level, year, adjustment, rows: allRows } = exploreRows(store, params, unusual, repeats);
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
    ...(repeats ? ['rejected_because_another_ballot_was_accepted'] : []),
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
    r.value !== null && unusual.has(r.id),
    ...(isMailRate(measureKey) ? [r.mailGap ?? null, r.mailGapNote ?? ''] : []),
    ...(repeats ? [r.repeatBallots ?? null] : []),
  ]);
  const filename = `data-and-democracy_${measureKey}_${level}_${year}.csv`;
  return { filename, csv: toCsv(headers, rows) };
}

type UnusualLoader = (level: ExploreLevel, measureKey: string, year: number) => Promise<ReadonlySet<string>>;

export async function loadExploreData(
  store: CoreStore,
  params: ExploreQueryParams,
  unusualFor: UnusualLoader,
): Promise<ExploreResponse> {
  const { level, measureKey, year } = resolveExploreTarget(store, params);
  const [unusual, stateUnusual, repeats, repeatsNote] = await Promise.all([
    unusualFor(level, measureKey, year),
    level === 'state' ? Promise.resolve<ReadonlySet<string> | undefined>(undefined) : unusualFor('state', measureKey, year),
    loadExploreRepeats(measureKey, year),
    statesHighByRepeats(store, year, measureKey),
  ]);
  const answer = exploreData(store, params, unusual, stateUnusual ?? unusual, repeats);
  const stateMapNote = [answer.stateMapNote, repeatsNote].filter(Boolean).join(' ');
  return stateMapNote ? { ...answer, stateMapNote } : answer;
}

export async function loadExploreCsv(
  store: CoreStore,
  params: ExploreQueryParams,
  unusualFor: UnusualLoader,
): Promise<{ filename: string; csv: string }> {
  const { level, measureKey, year } = resolveExploreTarget(store, params);
  const [unusual, repeats] = await Promise.all([unusualFor(level, measureKey, year), loadExploreRepeats(measureKey, year)]);
  return exploreCsv(store, params, unusual, repeats);
}
