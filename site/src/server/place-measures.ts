// Place-page measure formatting, Decision A2 county/state unusual qualification,
// state leave-flagged-out sensitivity checks, and furthest-county selection.
// Extracted from data-service.ts to keep data-service.ts shrinking under the god-file ratchet.

import { UNUSUAL } from '../inconsistent.js';
import { withArticle } from '../place-name.js';
import { isWithinState } from '../within-state.js';
import { formatMeasureValue, officeName, wilsonInterval } from './analytics.js';
import type { HeldBackNumbers } from './compared.js';
import {
  getAvailableYearsForMeasure,
  MEASURE_SPECS,
  metricsByState,
  usableIn,
  wordsFor,
  type CoreStore,
  type MeasureSpec,
} from './core-store.js';
import { COUNT_WORDS, listOf, type OfficialCounts } from './held-back.js';
import { mailGapNote, mailGapSummary } from './mail-gap.js';
import { activeOnlyNote, partialNote, whyMissing } from './missing.js';
import { capitalize, countOf, joinWithLimit, perHundredNextTo, perHundredShort, shareOf } from './narrative.js';
import { addUp, isRateKey, RATES, whyUnusable, type Metric, type Office, type RateKey } from './offices.js';
import { comparedNumber, compareWithStates } from './peers.js';
import { perMany, tooFewToCompare } from './place-words.js';
import {
  ACTIVE_DENOMINATOR_MEASURES,
  isGenuineSubsetMeasure,
  mismatchArithmeticSentence,
  REGISTERED_DENOMINATOR_MEASURES,
} from './site-integrity.js';
import { partialShare } from './state-rate-math.js';
import type { CountyGridTile, PeerComparison, StateMeasureCompare } from './types.js';
import { ofOffice, usesUnusualMeasure, type UnusualByOffice } from './unusual-numbers.js';

export const TYPICAL = {
  state: 'The typical state',
  county: 'The typical similar county',
  town: 'The typical office in the state',
} as const;

/** Says one measure in a sentence and compares it with the typical place. */
export function describeMeasure(
  spec: MeasureSpec,
  value: number,
  cmp: PeerComparison,
  level: keyof typeof TYPICAL,
): string {
  const none = value === 0 ? spec.none : undefined;
  const say = (v: number, short = false): string => {
    if (short && v === 0 && spec.none) return 'none';
    switch (spec.unit) {
      case 'percent':
        return short ? perHundredNextTo(v, value) : `${shareOf(v, spec.nounPlural, cmp.peerMedian)} ${spec.said}`;
      case 'score':
        return short ? perHundredShort(v) : `${shareOf(v, 'questions')} answered`;
      case 'per1k':
        return short ? perMany(v) : `${perMany(v)} for every 1,000 votes`;
      case 'minutes':
        return short ? `${Math.round(v)}` : `About ${Math.round(v)} minutes`;
      case 'dollars':
        return short ? formatMeasureValue(v, 'dollars') : `${formatMeasureValue(v, 'dollars')} a year per active registered voter`;
      case 'per100k':
        return short ? perMany(v) : `${perMany(v)} for every 100,000 active voters`;
      case 'points':
        return short
          ? formatMeasureValue(v, 'points')
          : `Turnout was ${formatMeasureValue(Math.abs(v), 'points')} ${v >= 0 ? 'lower' : 'higher'} for people with disabilities`;
      default:
        return short ? Math.round(v).toLocaleString('en-US') : `${countOf(Math.round(v), 'voter')} for each ${spec.per ?? 'place'}`;
    }
  };
  const typicalLabel =
    level === 'county' && isWithinState(spec.key) ? 'The typical county in the state' : TYPICAL[level];
  const typical =
    cmp.peerMedian === null
      ? ''
      : ` ${typicalLabel}: ${say(cmp.peerMedian, !none || cmp.peerMedian === 0)}, from ${cmp.peerCount.toLocaleString('en-US')} with a number.`;
  return `${capitalize(none ?? say(value))}.${typical}`;
}

/** The inconsistent numbers that a rate would be worked out from, as "14,029 for ballots cast". */
export function filedBehind(key: string, held: HeldBackNumbers | null | undefined): string {
  if (!held?.filed || !isRateKey(key)) return '';
  return listOf(
    RATES[key].uses.flatMap((count) =>
      held.filed![count] === undefined || held.official?.[count as keyof OfficialCounts] !== undefined
        ? []
        : [`${held.filed![count]!.toLocaleString('en-US')} for ${COUNT_WORDS[count]}`],
    ),
  );
}

/** One line of a place's list of measures: the number, how it compares, and why it is missing or partial. */
export function measureLine(
  store: CoreStore,
  key: string,
  year: number,
  metric: Metric,
  cmp: PeerComparison,
  level: keyof typeof TYPICAL,
  place: string,
  held?: HeldBackNumbers | null,
  more = '',
  extra: Partial<StateMeasureCompare> = {},
  offices: readonly Office[] = [],
): StateMeasureCompare {
  const spec = wordsFor(key, [metric]);
  const area = level === 'state' ? 'state' : 'county';
  const here = withArticle(place);
  const coverageNote = partialNote(metric, here, area);
  const mismatchDetail =
    metric.value === null && metric.missing === 'mismatch'
      ? mismatchArithmeticSentence(key, year, here, offices)
      : null;
  const activeOnly =
    metric.value !== null &&
    (ACTIVE_DENOMINATOR_MEASURES.has(key) ||
      (REGISTERED_DENOMINATOR_MEASURES.has(key) && activeOnlyNote(offices) !== null));
  const voterCoverage =
    level === 'state' && key === 'mail_rejection_rate' && metric.value !== null && metric.coverage > 0 && metric.coverage < 0.995
      ? metric.coverage
      : null;

  const gap = mailGapSummary(key, metric, () => offices, area);
  const gapNote = gap && gap.ballots > 0 ? mailGapNote(key, metric, offices, area) : '';
  return {
    key,
    topicSlug: spec.topicSlug,
    label: MEASURE_SPECS[key]!.label,
    source: spec.source,
    unit: spec.unit,
    ...comparedNumber(key, year, metric, cmp),
    peerP25: cmp.peerP25,
    peerP75: cmp.peerP75,
    formattedPeerMedian:
      cmp.peerMedian === null
        ? level === 'state' && isWithinState(key)
          ? 'Not compared across states'
          : 'Too few to compare'
        : formatMeasureValue(cmp.peerMedian, spec.unit),
    plainSentence:
      metric.value === null
        ? metric.missing === 'not_reported' && !getAvailableYearsForMeasure(store, key).includes(year)
          ? `We have no number from any state for ${year}.`
          : capitalize(
              whyMissing(
                metric.missing ?? 'not_reported',
                key,
                year,
                here,
                mismatchDetail ?? (metric.missing === 'incomplete' ? metric.filed?.toLocaleString('en-US') : filedBehind(key, held)),
              ).sentence,
            )
        : [describeMeasure(spec, metric.value, cmp, level), coverageNote, gapNote, more].filter(Boolean).join(' '),
    wilsonCI: isGenuineSubsetMeasure(key) ? wilsonInterval(metric.numerator, metric.denominator) : null,
    partialCoverage: partialShare(metric, area),
    coverageNote,
    ...(gap && gap.ballots > 0 ? { mailGap: gap.ballots, mailGapNote: gapNote } : {}),
    ...(activeOnly ? { activeOnly: true } : {}),
    ...(voterCoverage !== null ? { voterCoverage } : {}),
    ...(metric.value === null && metric.missing ? { missing: metric.missing } : {}),
    ...(level === 'county' && tooFewToCompare(key, spec.unit, metric)),
    ...extra,
  };
}

/**
 * Selects the top extreme counties for a state's "Furthest from typical" list (Decision A2).
 * Excludes any county whose displayed measure rests on an unusual reported count (e.g., TX Henderson).
 */
export function selectFurthestCounties(
  gridRows: ReadonlyArray<{ cmp: PeerComparison }>,
  countyGrid: readonly CountyGridTile[],
  limit = 8,
): CountyGridTile[] {
  return gridRows
    .map((row, idx) => ({ tile: countyGrid[idx]!, distance: Math.abs(row.cmp.zScore ?? 0) }))
    .filter((x) => !x.tile.usesUnusual && (x.tile.status === 'higher' || x.tile.status === 'lower'))
    .sort((a, b) => b.distance - a.distance)
    .slice(0, limit)
    .map((x) => x.tile);
}

export interface StateSensitivityResult {
  readonly flips: boolean;
  readonly flaggedNames: readonly string[];
  readonly withoutFormatted: string | null;
  readonly withoutStatusLabel: string | null;
  readonly note: string;
}

/**
 * Leave-flagged-out sensitivity check on state measures (Decision A2 / B11).
 * When a state is badged `higher` or `lower` and one or more contributing offices carry an unusual flag
 * on that measure, recomputes the state's rate without those flagged offices. If removing them flips the
 * state's outlier band (e.g., CA 2024 overseas rejections dropping from 6.22% Higher than most to 4.41%
 * Typical without Santa Clara County), returns `flips: true` so the page keeps the filed aggregate visible
 * while qualifying/withholding the unqualified outlier badge.
 */
export function stateUnusualSensitivity(
  store: CoreStore,
  stateAbbr: string,
  year: number,
  key: string,
  line: StateMeasureCompare,
  allUnusual: UnusualByOffice,
): StateSensitivityResult | null {
  if (!isRateKey(key) || line.value === null) return null;
  if (line.status !== 'higher' && line.status !== 'lower') return null;
  const offices = usableIn(store, stateAbbr, year, key as RateKey);
  if (!offices || offices.length < 2) return null;

  const flagged = offices.filter(
    (o) =>
      whyUnusable(o, key as RateKey, o.heldInState, o.rejected, o) === null &&
      usesUnusualMeasure(ofOffice(allUnusual, o), key),
  );
  if (flagged.length === 0) return null;

  const flaggedSet = new Set(flagged);
  // Evaluate remaining coverage and single-county-hole gates against ALL state offices by marking
  // flagged offices unusable for this rate (never slicing them out of the denominator voter base).
  const officesWithoutFlagged = offices.map((o) =>
    flaggedSet.has(o) ? { ...o, rejected: new Set([...o.rejected, key as RateKey]) } : o,
  );
  const cleanMetric = addUp(officesWithoutFlagged, key as RateKey, 'state');
  const inStates = metricsByState(store, year, key, line.denominatorBasis);
  const cleanCmp = compareWithStates(store, stateAbbr, year, key, cleanMetric.value, inStates);

  if (cleanCmp.status === line.status) return null;

  const flaggedNames = [...new Set(flagged.map(officeName))].sort((a, b) => a.localeCompare(b));
  const spec = MEASURE_SPECS[key]!;
  const withoutFormatted = cleanMetric.value !== null ? formatMeasureValue(cleanMetric.value, spec.unit) : null;
  // "5 offices" comes first, because a list of names alone can mislead: Georgia is a town in Vermont too.
  const named = joinWithLimit(flaggedNames, 3);
  const one = withArticle(named);
  const [from, without] = flaggedNames.length === 1 ? [one, one] : [`${flaggedNames.length} offices: ${named}`, 'them'];
  const detail =
    withoutFormatted !== null
      ? `Without ${without}, the rest of the state is ${withoutFormatted} (${cleanCmp.label.toLowerCase()}).`
      : `Without ${without}, too few voters remain to keep a statewide comparison.`;
  const note = `This statewide rate depends on ${flaggedNames.length === 1 ? 'an unusual number' : 'unusual numbers'} from ${from}. ${detail} So we show the state's rate as filed, but don't call it ${line.statusLabel.toLowerCase()}. See why.`;
  return {
    flips: true,
    flaggedNames,
    withoutFormatted,
    withoutStatusLabel: cleanCmp.label,
    note,
  };
}

/** Applies state leave-flagged-out sensitivity qualification to a state measure line. */
export function applyStateSensitivity(
  line: StateMeasureCompare,
  sensitivity: StateSensitivityResult | null,
): StateMeasureCompare {
  if (!sensitivity?.flips) return line;
  return {
    ...line,
    status: 'no_comparison',
    statusLabel: UNUSUAL,
    usesUnusual: true,
    stateSensitivityNote: sensitivity.note,
    plainSentence: `${line.plainSentence} ${sensitivity.note}`,
  };
}

/** Adds any state whose outlier band flips under leave-flagged-out sensitivity to a state unusual set. */
export function addStateSensitiveUnusual(
  store: CoreStore,
  measureKey: string,
  year: number,
  allUnusual: UnusualByOffice,
  target: Set<string>,
): Set<string> {
  if (!isRateKey(measureKey)) return target;
  const inStates = metricsByState(store, year, measureKey);
  for (const st of store.statesByAbbr.values()) {
    if (st.isTerritory || target.has(st.abbr)) continue;
    const metric = inStates.get(st.abbr);
    if (!metric || metric.value === null) continue;
    const cmp = compareWithStates(store, st.abbr, year, measureKey, metric.value, inStates);
    const line = measureLine(store, measureKey, year, metric, cmp, 'state', st.name);
    if (stateUnusualSensitivity(store, st.abbr, year, measureKey, line, allUnusual)?.flips) {
      target.add(st.abbr);
    }
  }
  return target;
}
