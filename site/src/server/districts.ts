/**
 * Congressional districts. Election offices report by county, and most districts split at least one
 * county, so most district numbers are estimates with a range. The page always says which.
 */
import { classifyVsPeers, cleanNumeric, computeQuantiles, formatMeasureValue, minGapFor } from './analytics.js';
import { boolVal, computeStateMetric, getMetricFromCounty, is50StateOrDc, MEASURE_SPECS, str, type CoreStore } from './core-store.js';
import { companionTablesFor } from './data-library.js';
import { listOf } from './held-back.js';
import { MISSING_LABEL, partialNote, showMetric, whyMissing } from './missing.js';
import { noMetric, RATES, type RateKey } from './offices.js';
import { loadCountyDistricts, loadOptionalParquetTable, loadParquetTable } from './sources.js';
import { capitalize } from './narrative.js';
import { MATCHED_CONGRESS } from './thresholds.js';
import { companionAliasesForDistrict } from './topics.js';
import type {
  DistrictDetailResponse,
  DistrictManskiBounds,
  DistrictMeasure,
  DistrictSummary,
  MeasureUnit,
  PeerStatus,
  QuantileSummary,
} from './types.js';

/** The Congress whose lines the ZIP code and county lists use. Another Congress's districts can't be matched to them. */
export { MATCHED_CONGRESS };

const ROLLUP_TABLE = 'mart-8-cd-rollups-cvr-forensics';
const MANSKI_BOUNDS_TABLE = 'cd-zcta-manski-bounds';

export const CD_ZCTA_MANSKI_COLUMNS = [
  'congress',
  'cd_geoid',
  'State_Abbr',
  'n_zctas_total',
  'n_unsplit_zctas',
  'n_split_zctas',
  'cd_total_vap',
  'exact_unsplit_vap_share',
  'split_vap_share',
  'unassigned_vap_share',
  'manski_lb_p50',
  'manski_ub_p50',
  'manski_width_p50',
  'manski_max_sharp_width',
  'requires_manski_bounds',
  'hud_contradicted_zcta_count',
  'hud_tract_disagree_zcta_count',
] as const;

export interface DistrictLoaderDeps {
  loadParquet?: (tableName: string, columns?: string[]) => Promise<Record<string, unknown>[]>;
  loadOptionalParquet?: (tableName: string, columns?: string[]) => Promise<Record<string, unknown>[]>;
  loadDistrictParts?: typeof loadCountyDistricts;
}

export function congressOrdinal(congress: number): string {
  const mod100 = congress % 100;
  const suffix =
    mod100 >= 11 && mod100 <= 13
      ? 'th'
      : congress % 10 === 1
        ? 'st'
        : congress % 10 === 2
          ? 'nd'
          : congress % 10 === 3
            ? 'rd'
            : 'th';
  return `${congress}${suffix} Congress`;
}

export function parseManskiBoundsRow(
  row: Record<string, unknown>,
  congress: number,
): DistrictManskiBounds | null {
  if (Number(row.congress) !== congress) return null;
  const exactUnsplitVapShare = cleanNumeric(row.exact_unsplit_vap_share, { maxRate: 1 });
  const manskiLbP50 = cleanNumeric(row.manski_lb_p50, { maxRate: 1 });
  const manskiUbP50 = cleanNumeric(row.manski_ub_p50, { maxRate: 1 });
  if (exactUnsplitVapShare === null || manskiLbP50 === null || manskiUbP50 === null) return null;
  return {
    congress,
    congressLabel: congressOrdinal(congress),
    zctasTotal: cleanNumeric(row.n_zctas_total) ?? 0,
    unsplitZctas: cleanNumeric(row.n_unsplit_zctas) ?? 0,
    splitZctas: cleanNumeric(row.n_split_zctas) ?? 0,
    totalVap: cleanNumeric(row.cd_total_vap) ?? 0,
    exactUnsplitVapShare,
    splitVapShare: cleanNumeric(row.split_vap_share, { maxRate: 1 }) ?? 0,
    unassignedVapShare: cleanNumeric(row.unassigned_vap_share, { maxRate: 1 }) ?? 0,
    manskiLbP50,
    manskiUbP50,
    manskiWidthP50: cleanNumeric(row.manski_width_p50, { maxRate: 1 }) ?? Math.max(0, manskiUbP50 - manskiLbP50),
    manskiMaxSharpWidth: cleanNumeric(row.manski_max_sharp_width, { maxRate: 1 }) ?? 0,
    requiresManskiBounds: boolVal(row.requires_manski_bounds) === true,
    hudContradictedZctaCount: cleanNumeric(row.hud_contradicted_zcta_count) ?? 0,
    hudTractDisagreeZctaCount: cleanNumeric(row.hud_tract_disagree_zcta_count) ?? 0,
  };
}

/** The rollup's rates. Two of them divide by something other than the site's county measures do. */
const DISTRICT_MEASURES: Array<{ metric: string; key: RateKey; topicSlug: string; label: string; said: string; unit: MeasureUnit }> = [
  { metric: 'mail_rejection_rate', key: 'mail_rejection_rate', topicSlug: 'mail-voting', label: MEASURE_SPECS.mail_rejection_rate!.label, said: 'mail ballots sent back were rejected', unit: 'percent' },
  { metric: 'purge_rate', key: 'purge_rate', topicSlug: 'voter-rolls', label: MEASURE_SPECS.purge_rate!.label, said: 'registered voters were taken off the list', unit: 'percent' },
  { metric: 'provisional_rejection_rate', key: 'provisional_share_rejected', topicSlug: 'votes', label: 'Provisional ballots rejected', said: 'provisional ballots were rejected', unit: 'percent' },
  { metric: 'turnout_rate_registered', key: 'turnout_of_registered', topicSlug: 'votes', label: 'Turnout of registered voters', said: 'registered voters cast a ballot', unit: 'percent' },
];

/** A range of 30 points or more tells a reader nothing, however much districts differ. */
const MAX_RANGE = 0.3;

/** A county with less of the district's adults than this can't move the district's numbers much. */
const SMALL_PART = 0.01;

interface RollupRow {
  year: number;
  geoid: string;
  metric: string;
  estimate: number | null;
  low: number | null;
  high: number | null;
  exact: number | null;
  rangeOnly: boolean;
  counties: number | null;
  splitCounties: number | null;
  laterLines: boolean;
}

interface DistrictDistribution {
  all: Array<number | null>;
  everyone: QuantileSummary | null;
}

interface DistrictStore {
  congress: number;
  byGeoid: Map<string, DistrictSummary>;
  rollups: RollupRow[];
  rollupsByGeoid: Map<string, RollupRow[]>;
  rollupsByYearMetric: Map<string, RollupRow[]>;
  manskiByGeoid: Map<string, DistrictManskiBounds>;
  distributionCache: Map<string, DistrictDistribution>;
  /** One entry for each county's part of each district. */
  parts: CountyPart[];
  partsByGeoid: Map<string, CountyPart[]>;
}

interface CountyPart {
  fips: string;
  geoid: string;
  shareOfDistrict: number;
  shareOfCounty: number;
}

async function loadCountyParts(loadDistrictParts: typeof loadCountyDistricts = loadCountyDistricts): Promise<CountyPart[]> {
  const rows = (await loadDistrictParts()).map((r) => ({ fips: str(r.county), geoid: str(r.district), adults: Number(r.adults) }));
  const inCounty = new Map<string, number>();
  const inDistrict = new Map<string, number>();
  for (const { fips, geoid, adults } of rows) {
    inCounty.set(fips, (inCounty.get(fips) ?? 0) + adults);
    inDistrict.set(geoid, (inDistrict.get(geoid) ?? 0) + adults);
  }
  return rows
    .sort((a, b) => b.adults - a.adults)
    .map(({ fips, geoid, adults }) => ({
      fips,
      geoid,
      shareOfDistrict: adults / inDistrict.get(geoid)!,
      shareOfCounty: adults / inCounty.get(fips)!,
    }));
}

/** District addresses use the number, or "at-large" where a state has one seat. */
function districtCode(cd: string): string {
  return Number(cd) > 0 && Number(cd) < 98 ? String(Number(cd)) : 'at-large';
}

async function loadDistricts(store: CoreStore, deps?: DistrictLoaderDeps): Promise<DistrictStore> {
  const loadParquet = deps?.loadParquet ?? loadParquetTable;
  const loadOptionalParquet = deps?.loadOptionalParquet ?? loadOptionalParquetTable;
  // Use the newest district lines in the catalog.
  const congressNums = store.catalog.datasets.flatMap((d) => {
    const m = /^dim-cd-(\d+)$/.exec(d.alias);
    return m ? [Number(m[1])] : [];
  });
  if (congressNums.length === 0) {
    return { congress: 0, byGeoid: new Map(), rollups: [], rollupsByGeoid: new Map(), rollupsByYearMetric: new Map(), manskiByGeoid: new Map(), distributionCache: new Map(), parts: [], partsByGeoid: new Map() };
  }
  const congress = Math.max(...congressNums);
  const [names, rollup, manskiRows] = await Promise.all([
    loadParquet(`dim-cd-${congress}`),
    loadParquet(ROLLUP_TABLE, [
      'Year', 'congress', 'cd_geoid', 'metric_name', 'n_counties_total', 'n_split_counties',
      'requires_manski_bounds', 'cd_metric_lower', 'cd_metric_weighted_est', 'cd_metric_upper',
      'cd_metric_point_safe', 'is_retrojected_boundary',
    ]),
    loadOptionalParquet(MANSKI_BOUNDS_TABLE, [...CD_ZCTA_MANSKI_COLUMNS]),
  ]);
  const byGeoid = new Map<string, DistrictSummary>();
  for (const r of names) {
    const abbr = str(r.State_Abbr).toUpperCase();
    if (!is50StateOrDc(store, abbr)) continue;
    const geoid = str(r[`cd_geoid_${congress}`]).padStart(4, '0');
    const stateName = store.statesByAbbr.get(abbr)?.name ?? abbr;
    // The Census uses letters for water and other areas that belong to no district.
    if (!/^\d+$/.test(str(r.cd_code))) continue;
    const code = districtCode(str(r.cd_code));
    byGeoid.set(geoid, {
      geoid,
      stateAbbr: abbr,
      stateName,
      code,
      name: code === 'at-large' ? `${stateName}, at large` : `${stateName} District ${code}`,
    });
  }
  const rate = (v: unknown) => cleanNumeric(v, { maxRate: 1 });
  const rollups = rollup
    .filter((r) => Number(r.congress) === congress && byGeoid.has(str(r.cd_geoid).padStart(4, '0')))
    .map((r) => ({
      year: Number(r.Year),
      geoid: str(r.cd_geoid).padStart(4, '0'),
      metric: str(r.metric_name),
      estimate: rate(r.cd_metric_weighted_est),
      low: rate(r.cd_metric_lower),
      high: rate(r.cd_metric_upper),
      exact: rate(r.cd_metric_point_safe),
      rangeOnly: boolVal(r.requires_manski_bounds) === true,
      counties: cleanNumeric(r.n_counties_total),
      splitCounties: cleanNumeric(r.n_split_counties),
      laterLines: boolVal(r.is_retrojected_boundary) === true,
    }));
  const parts = congress === MATCHED_CONGRESS ? await loadCountyParts(deps?.loadDistrictParts) : [];
  const partsByGeoid = new Map<string, CountyPart[]>();
  for (const part of parts) {
    let list = partsByGeoid.get(part.geoid);
    if (!list) {
      list = [];
      partsByGeoid.set(part.geoid, list);
    }
    list.push(part);
  }
  const manskiByGeoid = new Map<string, DistrictManskiBounds>();
  for (const row of manskiRows) {
    const geoid = str(row.cd_geoid).padStart(4, '0');
    if (!byGeoid.has(geoid)) continue;
    const parsed = parseManskiBoundsRow(row, congress);
    if (parsed) manskiByGeoid.set(geoid, parsed);
  }
  const rollupsByGeoid = new Map<string, RollupRow[]>();
  const rollupsByYearMetric = new Map<string, RollupRow[]>();
  for (const r of rollups) {
    let gList = rollupsByGeoid.get(r.geoid);
    if (!gList) {
      gList = [];
      rollupsByGeoid.set(r.geoid, gList);
    }
    gList.push(r);
    const ymKey = `${r.year}:${r.metric}`;
    let ymList = rollupsByYearMetric.get(ymKey);
    if (!ymList) {
      ymList = [];
      rollupsByYearMetric.set(ymKey, ymList);
    }
    ymList.push(r);
  }
  return { congress, byGeoid, rollups, rollupsByGeoid, rollupsByYearMetric, manskiByGeoid, distributionCache: new Map(), parts, partsByGeoid };
}

const cache = new WeakMap<CoreStore, Promise<DistrictStore>>();

function districtStore(store: CoreStore, deps?: DistrictLoaderDeps): Promise<DistrictStore> {
  if (deps) return loadDistricts(store, deps);
  let pending = cache.get(store);
  if (!pending) {
    pending = loadDistricts(store);
    pending.catch(() => cache.delete(store));
    cache.set(store, pending);
  }
  return pending;
}

const byNumber = (a: DistrictSummary, b: DistrictSummary) => a.geoid.localeCompare(b.geoid);

/** The Congress whose lines the site's districts use. */
export async function newestCongress(store: CoreStore): Promise<number> {
  return (await districtStore(store)).congress;
}

export async function districtsInState(store: CoreStore, stateAbbr: string): Promise<DistrictSummary[]> {
  const { byGeoid } = await districtStore(store);
  return [...byGeoid.values()].filter((d) => d.stateAbbr === stateAbbr.toUpperCase()).sort(byNumber);
}

export async function allDistricts(store: CoreStore): Promise<DistrictSummary[]> {
  const { byGeoid } = await districtStore(store);
  return [...byGeoid.values()].sort((a, b) => a.stateName.localeCompare(b.stateName) || byNumber(a, b));
}

/** The districts a county is in, the one with most of its adults first. */
export async function districtsInCounty(store: CoreStore, fips: string): Promise<Array<{ name: string; code: string; share: number }>> {
  const { parts, byGeoid } = await districtStore(store);
  return parts
    .filter((p) => p.fips === fips)
    .flatMap((p) => {
      const d = byGeoid.get(p.geoid);
      return d ? [{ name: d.name, code: d.code, share: p.shareOfCounty }] : [];
    });
}

/**
 * The rollups add up every county's numbers, including inconsistent ones. Returns the names of the counties
 * whose wrong counts are in this measure.
 */
function wrongCountsIn(store: CoreStore, ds: DistrictStore, geoid: string, year: number, key: RateKey): string[] {
  return (ds.partsByGeoid.get(geoid) ?? [])
    .filter((p) => p.shareOfDistrict >= SMALL_PART)
    .filter((p) => {
      const county = store.countyYearMap.get(`${year}:${p.fips}`);
      return county?.heldBack?.counts.some((c) => RATES[key].uses.includes(c)) || county?.rates[key]?.missing === 'mismatch';
    })
    .map((p) => store.countiesByFips.get(p.fips)?.name ?? p.fips);
}

/**
 * An office that wrote 0 for its ballots left the question blank, but the rollups count it as nobody voting.
 * True when a real part of the district did that and the rollup still gives one figure for it.
 */
function blankBallotsIn(store: CoreStore, ds: DistrictStore, row: RollupRow): boolean {
  if (row.metric !== 'turnout_rate_registered' || row.rangeOnly) return false;
  return (ds.partsByGeoid.get(row.geoid) ?? []).some((p) => {
    const county = store.countyYearMap.get(`${row.year}:${p.fips}`);
    return p.shareOfDistrict >= SMALL_PART && Boolean(county?.registTot) && !county!.turnoutTot;
  });
}

function districtDistribution(store: CoreStore, ds: DistrictStore, year: number, metric: string, key: RateKey): DistrictDistribution {
  const cacheKey = `${year}:${metric}:${key}`;
  const cached = ds.distributionCache.get(cacheKey);
  if (cached) return cached;
  const all = (ds.rollupsByYearMetric.get(`${year}:${metric}`) ?? [])
    .filter((r) => !wrongCountsIn(store, ds, r.geoid, year, key).length && !blankBallotsIn(store, ds, r))
    .map((r) => r.exact ?? r.estimate);
  const dist: DistrictDistribution = { all, everyone: computeQuantiles(all) };
  ds.distributionCache.set(cacheKey, dist);
  return dist;
}

export async function buildDistrictDetail(
  store: CoreStore,
  stateAbbr: string,
  code: string,
  yearParam?: number,
  deps?: DistrictLoaderDeps,
): Promise<DistrictDetailResponse | null> {
  const ds = await districtStore(store, deps);
  const neighbors = [...ds.byGeoid.values()]
    .filter((d) => d.stateAbbr === stateAbbr.toUpperCase())
    .sort(byNumber);
  const district = neighbors.find((d) => d.code === code.toLowerCase());
  if (!district) return null;

  const own = (ds.rollupsByGeoid.get(district.geoid) ?? []).filter((r) => (r.exact ?? r.estimate) !== null);
  const availableYears = [...new Set(own.map((r) => r.year))].sort((a, b) => b - a);
  const year = yearParam && availableYears.includes(yearParam) ? yearParam : (availableYears[0] ?? store.latestYear);
  const now = own.filter((r) => r.year === year);
  const pct = (v: number | null) => formatMeasureValue(v, 'percent');

  const counties = (ds.partsByGeoid.get(district.geoid) ?? [])
    .map(({ fips, shareOfDistrict, shareOfCounty }) => {
      const rec = store.countyYearMap.get(`${year}:${fips}`);
      const metric = (key: RateKey) => (rec ? getMetricFromCounty(rec, key) : noMetric('not_reported'));
      const rates = { mail_rejection_rate: metric('mail_rejection_rate'), purge_rate: metric('purge_rate') };
      return {
        fips,
        name: store.countiesByFips.get(fips)?.name ?? fips,
        shareOfDistrict,
        shareOfCounty,
        mailRejectionRate: rates.mail_rejection_rate.value,
        purgeRate: rates.purge_rate.value,
        shown: {
          mail_rejection_rate: showMetric(rates.mail_rejection_rate, 'mail_rejection_rate', year),
          purge_rate: showMetric(rates.purge_rate, 'purge_rate', year),
        },
      };
    });
  // In some states the offices are cities and towns, and the counties here are groups of them.
  const byTown = counties.some((c) => store.countyYearMap.get(`${year}:${c.fips}`)?.isStatisticalCountyRollup);
  const kind = district.code === 'at-large' ? 'whole' : byTown ? 'town' : 'county';
  const [place, places] = byTown ? ['city or town', 'cities and towns'] : ['county', 'counties'];

  const wholeState = district.code === 'at-large';
  const measures: DistrictMeasure[] = DISTRICT_MEASURES.map((m) => {
    // A district that is a whole state gets the state's own number, so the two pages always agree.
    const state = wholeState ? computeStateMetric(store, district.stateAbbr, year, m.key) : null;
    const wrong = wholeState ? [] : wrongCountsIn(store, ds, district.geoid, year, m.key);
    const row = wholeState || wrong.length ? undefined : now.find((r) => r.metric === m.metric && !blankBallotsIn(store, ds, r));
    const { all, everyone } = districtDistribution(store, ds, year, m.metric, m.key);
    const exact = state ? state.value : (row?.exact ?? null);
    const isExact = exact !== null;
    const width = !isExact && row && row.low !== null && row.high !== null ? row.high - row.low : 0;
    // A range wider than the spread between most districts says nothing about this one.
    const tooWide = width > MAX_RANGE || (row?.rangeOnly === true && everyone !== null && width > 2 * everyone.iqr);
    const noSplits = row?.splitCounties === 0;
    const low = isExact ? exact : tooWide ? null : (row?.low ?? null);
    const high = isExact ? exact : tooWide ? null : (row?.high ?? null);
    const value = isExact ? exact : tooWide || row?.rangeOnly ? null : (row?.estimate ?? null);
    const known = value !== null || (low !== null && high !== null);

    // Only call a district high or low when its whole range is. "Most" means the same here as on every other page.
    const standingOf = (v: number | null) => classifyVsPeers(v, all, { minAbsoluteDiff: minGapFor('percent') }).status;
    const [atLow, atHigh] = [standingOf(low ?? value), standingOf(high ?? value)];
    const status: PeerStatus = !known ? 'not_reported' : atLow === 'higher' ? 'higher' : atHigh === 'lower' ? 'lower' : 'typical';
    const unclear = status === 'typical' && (atLow !== 'typical' || atHigh !== 'typical');

    const hasRange = !isExact && low !== null && high !== null;
    const same = pct(low) === pct(high);
    const range = !hasRange || (same && value !== null) ? null : same ? pct(low) : `${pct(low)} to ${pct(high)}`;
    const between = same ? `about ${pct(low)}` : `between ${pct(low)} and ${pct(high)}`;
    const why = state?.missing ? whyMissing(state.missing, m.key, year, district.stateName) : null;
    const partial = (state && partialNote(state, district.stateName, 'state')) ?? '';
    return {
      key: m.key,
      topicSlug: m.topicSlug,
      label: m.label,
      formattedValue: value !== null ? pct(value) : null,
      formattedRange: range,
      isExact,
      status,
      statusLabel:
        status === 'higher'
          ? 'Higher than most'
          : status === 'lower'
            ? 'Lower than most'
            : status === 'not_reported'
              ? (why?.label ?? (wrong.length ? MISSING_LABEL.inconsistent : tooWide ? "Can't tell" : MISSING_LABEL.not_reported))
              : unclear
                ? 'Too wide to tell'
                : 'Typical',
      formattedMedian: pct(everyone?.median ?? null),
      value,
      low,
      high,
      median: everyone?.median ?? null,
      p25: everyone?.p25 ?? null,
      p75: everyone?.p75 ?? null,
      plainSentence: why
        ? why.sentence
        : wrong.length
        ? `The federal survey file has numbers for ${wrong.length > 3 ? `${wrong.length} counties here` : listOf(wrong)} in ${year} that conflict with other records, so we don't work out a rate from them.`
        : tooWide
        ? noSplits
          ? `Too many ${places} here left this out of their reports for us to say.`
          : `This district shares its ${places} with others, and offices report by ${place}. The records can't say what happened in just this part.`
        : !known
        ? `We have no usable number for ${year}. Some or all of the ${places} here left it blank, or their numbers don't add up.`
        : isExact
          ? `${pct(value)} of ${m.said}. ${kind === 'whole' ? 'The district is the whole state' : `No ${place} here is split`}, so this is a count, not an estimate. ${partial}`.trim()
          : value !== null
            ? `About ${pct(value)} of ${m.said}.${same ? '' : ` It could be ${between}.`}`
            : `${capitalize(between)} of ${m.said}. ${noSplits ? `We have no full count from some ${places} here` : (!byTown && row?.counties === 1 ? `The ${place} here is split between districts` : `Some ${places} here are split between districts`)}, so we can't say it more closely.`,
    };
  });

  return {
    ...district,
    congress: ds.congress,
    year,
    availableYears,
    usesLaterLines: now.some((r) => r.laterLines),
    offices: { kind, count: now[0]?.counties ?? null, splitCount: now[0]?.splitCounties ?? null },
    counties,
    measures,
    neighbors: neighbors.filter((d) => d.geoid !== district.geoid),
    manskiBounds: ds.manskiByGeoid.get(district.geoid) ?? null,
    companionTables: companionTablesFor(store.catalog, companionAliasesForDistrict(district.stateAbbr, district.code)),
  };
}
