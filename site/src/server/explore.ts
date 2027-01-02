// Makes the sheets behind "Chart and compare": one measure for every county, state or town in one year, with what each
// number is compared with. What a reader chooses on the page is worked out from a sheet in `explore-sheet.ts`.

import { UNUSUAL } from '../inconsistent.js';
import {
  cleanNumeric,
  erratumMatchesPlace,
  isDataError,
  formatMeasureValue,
  formatWilsonCI,
  isMaterialPartialCounty,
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
import {
  answerExplore,
  EXPLORE_LEVELS,
  exploreSheetCsv,
  exploreTarget,
  leavesNoNumber,
  type ExploreLevel,
  type ExploreQueryParams,
  type ExploreResponse,
  type ExploreRow,
  type ExploreSheet,
  type ExploreTarget,
} from './explore-sheet.js';
import { erratumAppliesTo } from './held-back.js';
import { exploreMailGapNote, isMailRate, mailGapSummary } from './mail-gap.js';
import { partialNote } from './missing.js';
import { isRateKey, type Metric, type Office } from './offices.js';
import { comparedNumber, compareWithSimilar, compareWithState, compareWithStates } from './peers.js';
import { addStateSensitiveUnusual } from './place-measures.js';
import { loadExploreRepeats, noteRepeats, repeatsIn, statesHighByRepeats, type RepeatIndex } from './repeat-ballots.js';
import { adjustedValue, typicalCounty } from './small-counties.js';
import { partialShare } from './state-rate-math.js';
import type { PeerComparison } from './types.js';
import { loadUnusual, placesWithUnusual } from './unusual-numbers.js';
import { buildStateTileMap } from './views.js';

const yearsIn = (store: CoreStore) => (level: ExploreLevel, measureKey: string) =>
  Object.hasOwn(MEASURE_SPECS, measureKey) ? getAvailableYearsForMeasure(store, measureKey, level) : undefined;

export const resolveExploreTarget = (store: CoreStore, params: ExploreQueryParams) =>
  exploreTarget(params, yearsIn(store), store.latestYear);

/** The years that have a sheet, for each level and measure. */
export const exploreYears = (store: CoreStore) =>
  Object.fromEntries(
    EXPLORE_LEVELS.map((level) => [level, Object.fromEntries(Object.keys(MEASURE_SPECS).map((key) => [key, getAvailableYearsForMeasure(store, key, level)]))]),
  ) as Record<ExploreLevel, Record<string, number[]>>;

/** One measure for every place of a level in one year. It doesn't check that the measure has numbers for that year. */
export function exploreSheet(
  store: CoreStore,
  { measureKey, level, year }: ExploreTarget,
  unusual: ReadonlySet<string> = new Set(),
  stateUnusual?: ReadonlySet<string>,
  repeats?: RepeatIndex,
): ExploreSheet {
  const inStates = metricsByState(store, year, measureKey);
  const spec = wordsFor(measureKey, inStates.values());
  const rows: ExploreRow[] = [];
  const filedNames: Record<string, string> = {};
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
      denominatorBasis: mv.denominatorBasis,
      adjusted,
      formattedAdjusted: adjusted === null ? null : formatMeasureValue(adjusted, spec.unit),
      // Filled in from the other measure's sheet.
      compareValue: null,
      formattedCompareValue: null,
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
      const mv = inStates.get(st.abbr)!;
      const sc = store.scoreStateByStateYear.get(`${year}:${st.abbr}`);
      const repPct = cleanNumeric(sc?.reported_of_applicable_share, { maxRate: 1 });
      const hasErrata = (store.errataByState.get(st.abbr) ?? []).some(
        (e) => isDataError(e) && erratumMatchesPlace(e, { stateAbbr: st.abbr, year, measureKey }),
      );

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
    for (const v of store.vcuRows) {
      if (v.year !== year || !is50StateOrDc(store, v.stateAbbr)) continue;
      if (v.surveyName && v.surveyName !== v.jurisdictionName) filedNames[v.canonicalGeoId] = v.surveyName;
      const mv = getMetricFromVcu(v, measureKey);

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
    for (const c of getCountyUniverseForMeasure(store, year, measureKey)) {
      const mv = getMetricFromCounty(c, measureKey);
      const hasErrata =
        isMaterialPartialCounty(c) ||
        (c.heldBack !== null && mv.value === null) ||
        (store.errataByState.get(c.stateAbbr) ?? []).some((e) => isDataError(e) && erratumAppliesTo(e, c, measureKey));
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


  const tileMap = buildStateTileMap(store, year, measureKey, stateUnusual ?? (level === 'state' ? unusual : undefined));
  return {
    fixed: {
      measureKey,
      measureLabel: spec.label,
      measureUnit: spec.unit,
      level,
      townLevelAvailable: store.vcuRows.length > 0,
      year,
      availableYears: yearsIn(store)(level, measureKey) ?? [],
      measureOptions: buildMeasureOptions(store),
      minCoveragePct: Math.round(LOW_REPORTING_THRESHOLD * 100),
      adjustment: typical && { rate: formatMeasureValue(typical.rate * scale, spec.unit), weight: typical.weight, cases: spec.nounPlural },
      stateMap: tileMap.states,
      stateMapLegend: tileMap.legend,
      ...(tileMap.note ? { stateMapNote: tileMap.note } : {}),
    },
    rows,
    filedNames,
    hasRepeats: repeats !== undefined,
  };
}

/** The sheet of the measure to compare with, when one is asked for. */
const secondSheet = (store: CoreStore, { compareWithKey, level, year }: ReturnType<typeof resolveExploreTarget>) =>
  compareWithKey ? exploreSheet(store, { measureKey: compareWithKey, level, year }) : null;

function answerFrom(store: CoreStore, params: ExploreQueryParams, sheet: ExploreSheet): ExploreResponse {
  const target = resolveExploreTarget(store, params);
  const { measureKey, level, year } = target;
  // A level without this year would answer with its latest one, which is not what was asked.
  const others = leavesNoNumber(sheet, params)
    ? EXPLORE_LEVELS.filter((l) => l !== level && yearsIn(store)(l, measureKey)?.includes(year))
    : [];
  return answerExplore(sheet, params, secondSheet(store, target), others.map((l) => exploreSheet(store, { measureKey, level: l, year })));
}

export const exploreData = (
  store: CoreStore,
  params: ExploreQueryParams,
  unusual?: ReadonlySet<string>,
  stateUnusual?: ReadonlySet<string>,
  repeats?: RepeatIndex,
): ExploreResponse => answerFrom(store, params, exploreSheet(store, resolveExploreTarget(store, params), unusual, stateUnusual, repeats));

export function exploreCsv(store: CoreStore, params: ExploreQueryParams, unusual?: ReadonlySet<string>, repeats?: RepeatIndex) {
  const target = resolveExploreTarget(store, params);
  return exploreSheetCsv(exploreSheet(store, target, unusual, undefined, repeats), params, secondSheet(store, target));
}

/** The places whose number for a measure rests on one that is unusual, but not proven wrong. */
export async function exploreUnusualSet(store: CoreStore, level: ExploreLevel, measureKey: string, year: number): Promise<Set<string>> {
  const unusual = await placesWithUnusual(store, level, measureKey, year);
  if (level === 'state' && isRateKey(measureKey)) addStateSensitiveUnusual(store, measureKey, year, await loadUnusual(year), unusual);
  return unusual;
}

export async function loadExploreSheet(store: CoreStore, target: ExploreTarget): Promise<ExploreSheet> {
  const { level, measureKey, year } = target;
  const [unusual, stateUnusual, repeats, repeatsNote] = await Promise.all([
    exploreUnusualSet(store, level, measureKey, year),
    exploreUnusualSet(store, 'state', measureKey, year),
    loadExploreRepeats(measureKey, year),
    statesHighByRepeats(store, year, measureKey),
  ]);
  const sheet = exploreSheet(store, target, unusual, stateUnusual, repeats);
  const stateMapNote = [sheet.fixed.stateMapNote, repeatsNote].filter(Boolean).join(' ');
  return stateMapNote ? { ...sheet, fixed: { ...sheet.fixed, stateMapNote } } : sheet;
}

export const loadExploreData = async (store: CoreStore, params: ExploreQueryParams): Promise<ExploreResponse> =>
  answerFrom(store, params, await loadExploreSheet(store, resolveExploreTarget(store, params)));

export async function loadExploreCsv(store: CoreStore, params: ExploreQueryParams): Promise<{ filename: string; csv: string }> {
  const target = resolveExploreTarget(store, params);
  return exploreSheetCsv(await loadExploreSheet(store, target), params, secondSheet(store, target));
}
