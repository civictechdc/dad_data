/** Pieces of a response that several pages share. */
import { UNUSUAL } from '../inconsistent.js';
import { isWithinState } from '../within-state.js';
import { cleanNumeric, computeQuantiles, formatMeasureValue } from './analytics.js';
import { percent } from '../percent.js';
import { MEASURE_SPECS, metricsByState, wordsFor, type CoreStore } from './core-store.js';
import { showMetric } from './missing.js';
import { partialShare } from './state-rate-math.js';
import { FEW_WAIT_ANSWERS_LABEL, isRoughMeasure, isSmallWaitState, ROUGH_STATUS_LABEL } from './survey-estimates.js';
import type { FindingCardSummary, FindingDetail, StateTileDatum, StateTileMapData } from './types.js';

export function toCardSummary(f: FindingDetail): FindingCardSummary {
  return {
    id: f.id,
    kind: f.kind,
    kindLabel: f.kindLabel,
    questionSlug: f.questionSlug,
    questionTitle: f.questionTitle,
    topicSlug: f.topicSlug,
    topicName: f.topicName,
    title: f.title,
    plainSentence: f.plainSentence,
    placeName: f.placeName,
    stateAbbr: f.stateAbbr,
    countyFips: f.countyFips,
    year: f.year,
    checksAgree: f.checksAgree,
    checksTotal: f.checksTotal,
    checksNoData: f.checksNoData,
    listed: f.listed,
    outsideAgree: f.outsideAgree,
    statesNamed: f.statesNamed,
    status: f.status,
    statusLabel: f.statusLabel,
    headlineNumber: f.headlineNumber,
    technicalStat: f.technicalStat,
  };
}

/** The map's key for every state without a number, whatever the reason. */
const NO_NUMBER = 'No usable number';

export function buildStateTileMap(
  store: CoreStore,
  year: number,
  measureKey: string,
  unusualStates?: ReadonlySet<string>,
): StateTileMapData {
  const metrics = metricsByState(store, year, measureKey);
  const spec = wordsFor(MEASURE_SPECS[measureKey] ? measureKey : 'mail_rejection_rate', metrics.values());
  const nonTerritories = Array.from(store.statesByAbbr.values())
    .filter((s) => !s.isTerritory)
    .sort((a, b) => a.abbr.localeCompare(b.abbr));

  const raw = nonTerritories.map((st) => {
    const m = metrics.get(st.abbr)!;
    const sc = store.scoreStateByStateYear.get(`${year}:${st.abbr}`);
    return {
      st,
      ...m,
      reportingPct: cleanNumeric(sc?.reported_of_applicable_share, { maxRate: 1 }),
    };
  });

  const withinStateOnly = isWithinState(spec.key);
  const rough = isRoughMeasure(spec.key);
  const isSmallWait = (abbr: string, value: number | null) =>
    spec.key === 'wait_minutes' && value !== null && isSmallWaitState(store, abbr, year);

  const q =
    rough || withinStateOnly
      ? null
      : computeQuantiles(
          raw
            .filter((r) => !unusualStates?.has(r.st.abbr) && !isSmallWait(r.st.abbr, r.value))
            .map((r) => r.value),
        );
  let hasSmallWait = false;
  const states: StateTileDatum[] = raw.map((r) => {
    const isUnusual = Boolean(r.value !== null && unusualStates?.has(r.st.abbr));
    const smallWait = isSmallWait(r.st.abbr, r.value);
    if (smallWait) hasSmallWait = true;
    let level: 0 | 1 | 2 | 3 | 4 = 0;
    let statusLabel = showMetric(r, spec.key, year);
    if (isUnusual) {
      level = 0;
      statusLabel = UNUSUAL;
    } else if (rough && r.value !== null) {
      level = 0;
      statusLabel = ROUGH_STATUS_LABEL;
    } else if (withinStateOnly && r.value !== null) {
      // States count different election costs, so show neutral availability without cross-state quartile ranks.
      level = 1;
      statusLabel = 'Reported (not ranked across states)';
    } else if (smallWait) {
      level = 0;
      statusLabel = FEW_WAIT_ANSWERS_LABEL;
    } else if (r.value !== null && q) {
      if (r.value <= q.p25) {
        level = 1;
        statusLabel = 'Lowest quarter of states';
      } else if (r.value <= q.median) {
        level = 2;
        statusLabel = 'Below the middle';
      } else if (r.value <= q.p75) {
        level = 3;
        statusLabel = 'Above the middle';
      } else {
        level = 4;
        statusLabel = 'Highest quarter of states';
      }
    }
    return {
      stateAbbr: r.st.abbr,
      stateName: r.st.name,
      value: r.value,
      formattedValue: showMetric(r, spec.key, year),
      level,
      statusLabel,
      numerator: r.numerator,
      denominator: r.denominator,
      denominatorBasis: r.denominatorBasis,
      reportingPct: r.reportingPct,
      partialCoverage: partialShare(r, 'state'),
      ...(isUnusual ? { usesUnusual: true } : {}),
    };
  });

  // An edge just below 100% gets a decimal, or the legend would read "Above over 99%".
  const edge = (v: number) => (spec.unit === 'score' && v > 0.99 && v < 1 ? percent(v, 1) : formatMeasureValue(v, spec.unit));
  const hasUnusual = states.some((s) => s.usesUnusual);
  const levelZeroLabel = rough
    ? states.some((s) => s.value === null)
      ? 'Rough survey estimate (not ranked) or no usable number'
      : 'Rough survey estimate (not ranked)'
    : hasUnusual && hasSmallWait
      ? 'No usable number, unusual, or too few answers'
      : hasUnusual
        ? 'No usable number or unusual'
        : hasSmallWait
          ? 'No usable number or too few answers'
          : NO_NUMBER;
  const legend = withinStateOnly
    ? [
        { level: 1, label: 'Budget published (not ranked across states)' },
        { level: 0, label: levelZeroLabel },
      ]
    : q
      ? [
          { level: 1, label: `Up to ${edge(q.p25)}` },
          { level: 2, label: `${edge(q.p25)} – ${edge(q.median)}` },
          { level: 3, label: `${edge(q.median)} – ${edge(q.p75)}` },
          { level: 4, label: `Above ${edge(q.p75)}` },
          { level: 0, label: levelZeroLabel },
        ]
      : [{ level: 0, label: levelZeroLabel }];

  return {
    measureKey: spec.key,
    measureLabel: spec.label,
    description: spec.description,
    year,
    unit: spec.unit,
    legend,
    states,
    ...(withinStateOnly
      ? { note: 'Each state counts different costs as election spending, so states are not ranked against each other. Select a state to compare counties within it.' }
      : {}),
  };
}
