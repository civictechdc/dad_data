// How a place compares with others like it: a county with similar counties anywhere, a town with the other offices in
// its state. Every page, chart, ranking and download asks here, so none labels the same number differently.

import { classifyVsPeers, cleanNumeric, computeQuantiles, minGapFor } from './analytics.js';
import { getMetricFromCounty, getMetricFromVcu, is50StateOrDc, MEASURE_SPECS, MIN_TOWN_BASE, peerGroupOf, type CoreStore, type CountyYearRecord } from './core-store.js';
import { isWithinState, WITHIN_STATE_STATE_PEERS } from '../within-state.js';
import { missingTag, showMetric } from './missing.js';
import type { Metric } from './offices.js';
import { isSmallWaitState, withoutRoughLabel } from './survey-estimates.js';
import type { PeerComparison, QuantileSummary, VcuJurisdictionRow } from './types.js';

/** Counties in the same year, in any state, in the same group by voters and by how rural they are. */
export function similarCounties(store: CoreStore, rec: CountyYearRecord): CountyYearRecord[] {
  const group = peerGroupOf(rec);
  return (group && similarGroups(store, rec.year).get(group.bucketKey)?.filter((p) => p.fips !== rec.fips)) || [];
}

/** Label and numeric range of a county's peer group, computed once for `CountyDetailResponse`. */
export function peerGroupFields(rec: CountyYearRecord): { peerGroupLabel: string | null; peerGroupRange?: string } {
  const group = peerGroupOf(rec);
  return { peerGroupLabel: group?.label ?? null, peerGroupRange: group?.range };
}

const groupCache = new WeakMap<CoreStore, Map<number, Map<string, CountyYearRecord[]>>>();

function similarGroups(store: CoreStore, year: number): Map<string, CountyYearRecord[]> {
  const byYear = groupCache.get(store) ?? new Map<number, Map<string, CountyYearRecord[]>>();
  groupCache.set(store, byYear);
  const cached = byYear.get(year);
  if (cached) return cached;
  const groups = new Map<string, CountyYearRecord[]>();
  for (const c of store.countiesByYear.get(year) ?? []) {
    if (!is50StateOrDc(store, c.stateAbbr)) continue;
    const key = peerGroupOf(c)?.bucketKey;
    if (key) groups.set(key, [...(groups.get(key) ?? []), c]);
  }
  byYear.set(year, groups);
  return groups;
}

/** Mirrors `answers/tables/law_in_force.sql` (`lif_all_mail_voting_flag`) for statewide-only rows like AK. */
function lawAllMail(row: Record<string, unknown> | undefined): boolean | null {
  if (!row) return null;
  const auto = typeof row.tpm_mail_automatic === 'string' ? row.tpm_mail_automatic.trim().toLowerCase() : '';
  if (auto === 'ballots_mailed') return true;
  if (auto === 'none' || auto === 'applications_mailed') return false;
  const covi = cleanNumeric(row.covi_no_all_mail_voting);
  return covi === 0 ? true : covi === 1 ? false : null;
}

/**
 * Tri-state all-mail status per state-year: `true` if every county mails everyone a ballot,
 * `false` if none does, `null` if the law is unknown or counties disagree.
 * Statewide-only states with zero county rows (e.g. AK) fall back to `lawPanelByStateYear`.
 */
export function allMailByState(store: CoreStore, year: number): ReadonlyMap<string, boolean | null> {
  const result = new Map<string, boolean | null>();
  for (const c of store.countiesByYear.get(year) ?? []) {
    const val = c.lifAllMail === true ? true : c.lifAllMail === false ? false : null;
    if (!result.has(c.stateAbbr)) result.set(c.stateAbbr, val);
    else if (result.get(c.stateAbbr) !== val) result.set(c.stateAbbr, null);
  }
  for (const st of store.statesByAbbr.values()) {
    if (st.isTerritory || result.has(st.abbr)) continue;
    result.set(st.abbr, lawAllMail(store.lawPanelByStateYear?.get(`${year}:${st.abbr}`)));
  }
  return result;
}

/** The states and areas where the law has every voter mailed a ballot that year. */
export function mailingEveryone(store: CoreStore, year: number): ReadonlySet<string> {
  return new Set([...allMailByState(store, year)].flatMap(([abbr, mailed]) => (mailed === true ? [abbr] : [])));
}

/** A county's number in the group it is compared with. */
interface PeerNumber {
  fips: string;
  value: number;
  mailed: boolean | null | undefined;
}

const groupNumbersCache = new WeakMap<CoreStore, Map<string, PeerNumber[]>>();

/**
 * The numbers of the counties that a county is compared with on a measure, lowest first, with its own. Each state's
 * budgets count different costs as election spending, so that is compared with all other counties of the same state.
 * Few states have enough similar ones. Kept, because each county of a group is compared with the same numbers.
 */
function groupNumbers(store: CoreStore, rec: CountyYearRecord, measureKey: string): PeerNumber[] {
  const withinState = isWithinState(measureKey);
  const group = withinState ? rec.stateAbbr : peerGroupOf(rec)?.bucketKey;
  if (!group) return [];
  const cache = groupNumbersCache.get(store) ?? new Map<string, PeerNumber[]>();
  groupNumbersCache.set(store, cache);
  const key = `${rec.year}:${measureKey}:${group}`;
  const kept = cache.get(key);
  if (kept) return kept;
  const members = withinState
    ? (store.countiesByYear.get(rec.year) ?? []).filter((p) => p.stateAbbr === group)
    : similarGroups(store, rec.year).get(group) ?? [];
  const numbers = members
    .flatMap((p) => {
      const { value } = getMetricFromCounty(p, measureKey);
      return value === null ? [] : [{ fips: p.fips, value, mailed: p.lifAllMail }];
    })
    .sort((x, y) => x.value - y.value);
  cache.set(key, numbers);
  return numbers;
}

/** The same in words, for a page that lists many counties. */
export function peerWords(measureKey: string): string {
  if (isWithinState(measureKey)) return `the ${WITHIN_STATE_STATE_PEERS}`;
  return measureKey === 'mail_return_rate' ? 'similar counties that send mail ballots the same way' : 'similar counties in every state';
}

/**
 * Whether two places can be compared on a measure. Where every voter is mailed a ballot, many go unused, so the share
 * sent back says how many voted by mail. Elsewhere it says how many used the ballot that they asked for.
 * Unknown law (`null` or `undefined`) is never lumped with opt-in mail.
 */
const isAlike = (measureKey: string, mailed: boolean | null | undefined, otherMailed: boolean | null | undefined): boolean =>
  measureKey !== 'mail_return_rate' || (mailed != null && mailed === otherMailed);

/** One comparison for every page that shows a county, so no two pages label the same number differently. Or for another value that it could have had. */
export function compareWithSimilar(
  store: CoreStore,
  rec: CountyYearRecord,
  measureKey: string,
  excludeFips?: ReadonlySet<string>,
  value?: number,
): PeerComparison {
  const unit = MEASURE_SPECS[measureKey]!.unit;
  const own = getMetricFromCounty(rec, measureKey);
  const metric = { ...own, value: value ?? own.value };
  const tooFew = unit === 'percent' && metric.value !== null && metric.denominator !== null && metric.denominator < MIN_TOWN_BASE;
  // Most counties show their state's average wait, so comparing counties would compare states.
  const peers =
    tooFew || measureKey === 'wait_minutes'
      ? []
      : groupNumbers(store, rec, measureKey).filter(
          (p) => p.fips !== rec.fips && !excludeFips?.has(p.fips) && (isWithinState(measureKey) || isAlike(measureKey, rec.lifAllMail, p.mailed)),
        );
  return classifyVsPeers(
    metric.value,
    peers.map((p) => p.value),
    { minAbsoluteDiff: minGapFor(unit) },
  );
}

/** One comparison for every page that shows a state: the other states' numbers for the same measure and year. */
export function compareWithStates(store: CoreStore, abbr: string, year: number, measureKey: string, value: number | null, states: ReadonlyMap<string, Metric>): PeerComparison {
  if (isWithinState(measureKey)) {
    const cmp = classifyVsPeers(value, [], { minAbsoluteDiff: minGapFor(MEASURE_SPECS[measureKey]!.unit) });
    return value !== null && Number.isFinite(value) ? { ...cmp, label: 'Not compared across states' } : cmp;
  }
  const mailed = allMailByState(store, year);
  const selfMailed = mailed.get(abbr) ?? null;
  const peers = [...states].filter(
    ([other]) =>
      other !== abbr &&
      isAlike(measureKey, selfMailed, mailed.get(other) ?? null) &&
      !(measureKey === 'wait_minutes' && isSmallWaitState(store, other, year)),
  );
  return withoutRoughLabel(store, abbr, year, measureKey, classifyVsPeers(value, peers.map(([, m]) => m.value), { minAbsoluteDiff: minGapFor(MEASURE_SPECS[measureKey]!.unit) }));
}

/** What the offices of a state filed, summed up once for all of them. */
const townSummaries = new WeakMap<CoreStore, Map<string, QuantileSummary | null>>();

/** One comparison for every page that shows a city or town: the other offices in its state that year. */
export function compareWithState(
  store: CoreStore,
  town: VcuJurisdictionRow,
  measureKey: string,
  value = getMetricFromVcu(town, measureKey).value,
): PeerComparison {
  const cache = townSummaries.get(store) ?? new Map<string, QuantileSummary | null>();
  townSummaries.set(store, cache);
  const place = `${town.year}:${town.stateAbbr}`;
  const key = `${place}:${measureKey}`;
  if (!cache.has(key)) cache.set(key, computeQuantiles((store.vcuByStateYear.get(place) ?? []).map((o) => getMetricFromVcu(o, measureKey).value)));
  return classifyVsPeers(value, cache.get(key)!, { minAbsoluteDiff: minGapFor(MEASURE_SPECS[measureKey]!.unit) });
}

/** The parts of a compared number that a page, the charts and a download share. */
export function comparedNumber(key: string, year: number, metric: Metric, cmp: PeerComparison) {
  return {
    value: metric.value,
    formattedValue: showMetric(metric, key, year),
    peerMedian: cmp.peerMedian,
    status: cmp.status,
    statusLabel: metric.value === null ? missingTag(metric.missing) : cmp.label,
    numerator: metric.numerator,
    denominator: metric.denominator,
    denominatorBasis: metric.denominatorBasis,
    zScore: cmp.zScore,
  };
}
