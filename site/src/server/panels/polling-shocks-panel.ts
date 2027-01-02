/**
 * Topic panel for `/topics/polling-places`: counties where notable Election Day polling-place
 * drops (2020 to 2024) coincided with weather or pre-election disaster records and direct survey
 * wait-time estimates. Pure transforms plus injected optional Parquet loader; zero globals.
 */
import { countyPath } from '../../places.js';
import { cleanNumeric, computeQuantiles, MIN_WAIT_ANSWERS } from '../analytics.js';
import { boolVal, is50StateOrDc, str, type CoreStore, type CountyYearRecord } from '../core-store.js';
import type { LoadParquetOptions } from '../ddk-client.js';
import { countOf, joinWords } from '../narrative.js';
import { POLLING_PLACE_YEARS } from '../offices.js';
import { mayBePrecincts, POLL_SHOCK_OPTIONAL_COLUMNS } from '../polling-places.js';
import { loadOptionalParquetTable } from '../sources.js';
import { MIN_WAIT_COMPARE_ANSWERS } from '../survey-estimates.js';
import type { DataPanel } from '../types.js';

type Row = Record<string, unknown>;

export type OptionalTableLoader = (
  tableName: string,
  columns?: string[],
  options?: LoadParquetOptions,
) => Promise<Row[]>;

const [BASELINE_YEAR, SHOCK_YEAR] = [POLLING_PLACE_YEARS[0]!, POLLING_PLACE_YEARS.at(-1)!];
const MIN_DROP_PCT = 0.05;
const MIN_DROP_FLOOR = 3;
const MIN_DROP_COUNT = 10;
const MIN_BELIEVABLE_TURNOUT = 0.1;
const MIN_SPAE_ANSWERS = 10;
const MIN_MEDIAN_COUNTIES = 5;
const MAX_ROWS = 10;
const MM_PER_INCH = 25.4;

const SHOCK_OPTIONAL_COLUMNS = [
  ...POLL_SHOCK_OPTIONAL_COLUMNS.filter((c) => c === 'eavs_pollplace_change_may_be_precincts'),
  'vote_center_indicator', 'precincts_per_ed_site_2024', 'eavs_mail_share_2024',
  'eavs_turnout_tot_2024', 'eavs_active_voters_2024',
  'noaa_ed_prcp_mean_mm', 'noaa_ed_heavy_rain_flag', 'noaa_ed_freeze_flag',
];
const SHOCK_COLUMNS = ['Year', 'State_Abbr', 'county_fips_2022', 'eavs_pollplace_ed_2020', 'eavs_pollplace_ed_2024', ...SHOCK_OPTIONAL_COLUMNS];
const WAIT_COLUMNS = [
  'Year', 'State_Abbr', 'county_fips_2022',
  'spae_direct_wait_valid_n', 'spae_direct_wait_n_band', 'spae_direct_wait_low_n_flag', 'spae_direct_wait_mean_minutes',
  'spae_state_wait_valid_n', 'spae_state_wait_low_n_flag', 'spae_state_wait_mean_minutes',
];
const MART6_COLUMNS = ['Year', 'State_Abbr', 'county_fips_2022', 'fema_has_pre_election_dr', 'noaa_election_day_event_count'];

interface WaitInfo {
  readonly countyN: number | null;
  readonly countyBand: string | null;
  readonly countyLowN: boolean;
  readonly countyMeanMin: number | null;
  readonly stateN: number | null;
  readonly stateLowN: boolean;
  readonly stateMeanMin: number | null;
}

interface ShockCounty {
  readonly fips: string;
  readonly stateAbbr: string;
  readonly name: string;
  readonly pp20: number;
  readonly pp24: number;
  readonly ppDelta: number;
  readonly ppPct: number;
  readonly isMajorDrop: boolean;
  readonly voteCenter: boolean;
  readonly precinctsPerSite: number | null;
  readonly mailShare: number | null;
  readonly prcpMm: number | null;
  readonly heavyRain: boolean;
  readonly freeze: boolean;
  readonly edStorms: number | null;
  readonly femaDisaster: boolean;
  readonly hasEdWeather: boolean;
  readonly hasShock: boolean;
  readonly wait: WaitInfo | null;
}

const fmtInt = (v: number) => Math.round(v).toLocaleString('en-US');
const believable = (c: CountyYearRecord): boolean => !c.registTot || c.turnoutTot === null || c.turnoutTot / c.registTot >= MIN_BELIEVABLE_TURNOUT;
const hasComparableState = (c: ShockCounty): boolean =>
  c.wait?.stateMeanMin != null && c.wait.stateN != null && c.wait.stateN >= MIN_WAIT_COMPARE_ANSWERS;

function parseWaitRow(r: Row): WaitInfo {
  const rawN = cleanNumeric(r.spae_direct_wait_valid_n);
  const rawBand = str(r.spae_direct_wait_n_band) || null;
  const band = rawBand ?? (rawN !== null && rawN > 0 && rawN < MIN_SPAE_ANSWERS ? '1_to_9' : null);
  // Fail closed on small-cell suppression even if a malformed row carried a mean with n < 10.
  const canShowCounty = band !== '1_to_9' && band !== '0' && rawN !== null && rawN >= MIN_SPAE_ANSWERS;
  const rawStateN = cleanNumeric(r.spae_state_wait_valid_n);
  const canShowState = rawStateN !== null && rawStateN >= MIN_SPAE_ANSWERS;
  return {
    countyN: canShowCounty ? Math.round(rawN) : null,
    countyBand: band,
    countyLowN: boolVal(r.spae_direct_wait_low_n_flag) === true || (canShowCounty && rawN < MIN_WAIT_ANSWERS),
    countyMeanMin: canShowCounty ? cleanNumeric(r.spae_direct_wait_mean_minutes) : null,
    stateN: rawStateN !== null ? Math.round(rawStateN) : null,
    stateLowN: boolVal(r.spae_state_wait_low_n_flag) === true || (canShowState && rawStateN < MIN_WAIT_COMPARE_ANSWERS),
    stateMeanMin: canShowState ? cleanNumeric(r.spae_state_wait_mean_minutes) : null,
  };
}

function isPrecinctArtifact(store: CoreStore, r: Row, fips: string): boolean {
  const published = boolVal(r.eavs_pollplace_change_may_be_precincts);
  if (published !== null) return published;
  const thenRec = store.countyYearMap.get(`${BASELINE_YEAR}:${fips}`);
  const nowRec = store.countyYearMap.get(`${SHOCK_YEAR}:${fips}`);
  return Boolean(thenRec && nowRec && mayBePrecincts(store, thenRec, nowRec));
}

function passesStoreParity(store: CoreStore, r: Row, fips: string): boolean {
  const thenRec = store.countyYearMap.get(`${BASELINE_YEAR}:${fips}`);
  const nowRec = store.countyYearMap.get(`${SHOCK_YEAR}:${fips}`);
  if (thenRec && (!thenRec.pollingPlaces || !believable(thenRec))) return false;
  if (nowRec && (!nowRec.pollingPlaces || !believable(nowRec))) return false;
  if (!nowRec) {
    const active = cleanNumeric(r.eavs_active_voters_2024);
    const turnout = cleanNumeric(r.eavs_turnout_tot_2024);
    if (active !== null && active > 0 && turnout !== null && turnout / active < MIN_BELIEVABLE_TURNOUT) return false;
  }
  return true;
}

function formatShock(c: ShockCounty): string {
  const parts: string[] = [];
  if (c.heavyRain) {
    parts.push(c.prcpMm !== null && c.prcpMm > 0 ? `Heavy rain (${(c.prcpMm / MM_PER_INCH).toFixed(1)} in / ${c.prcpMm.toFixed(1)} mm)` : 'Heavy rain');
  }
  if (c.freeze) parts.push('Freezing (≤ 32 °F / 0 °C)');
  if (c.edStorms !== null && c.edStorms > 0) parts.push(countOf(Math.round(c.edStorms), 'storm'));
  if (c.femaDisaster) parts.push('Pre-election disaster');
  return parts.join('; ') || 'None recorded';
}

function formatSiteContext(c: ShockCounty): { text: string; missing?: true } {
  const parts: string[] = [];
  if (c.precinctsPerSite !== null && c.precinctsPerSite > 0) {
    const base = `${c.precinctsPerSite.toFixed(1)} ${Math.abs(c.precinctsPerSite - 1) < 0.05 ? 'precinct' : 'precincts'}/site`;
    parts.push(c.voteCenter ? `${base} (possible vote centers or shared sites)` : base);
  } else if (c.voteCenter) {
    parts.push('Possible vote centers or shared sites');
  }
  if (c.mailShare !== null && c.mailShare >= 0 && c.mailShare <= 1) parts.push(`${Math.round(c.mailShare * 100)}% by mail`);
  return parts.length > 0 ? { text: parts.join('; ') } : { text: 'Not given', missing: true };
}

function formatCountyWait(wait: WaitInfo | null): { text: string; sort?: number; missing?: true } {
  if (!wait) return { text: 'No survey answers', missing: true };
  if (wait.countyMeanMin !== null && wait.countyN !== null) {
    return { text: `${wait.countyMeanMin.toFixed(1)} min (${fmtInt(wait.countyN)} answers${wait.countyLowN ? ', small sample' : ''})`, sort: wait.countyMeanMin };
  }
  return { text: wait.countyBand === '1_to_9' ? 'Not shown (1–9 answers)' : 'No survey answers', missing: true };
}

function formatStateWait(wait: WaitInfo | null): { text: string; sort?: number; missing?: true } {
  if (!wait || wait.stateMeanMin === null || wait.stateN === null) return { text: 'No survey answers', missing: true };
  const suffix = wait.stateLowN ? ` (${fmtInt(wait.stateN)} answers, small sample)` : '';
  return { text: `${wait.stateMeanMin.toFixed(1)} min${suffix}`, sort: wait.stateMeanMin };
}

function medianOf(rows: readonly ShockCounty[]): { median: number; n: number } | null {
  const vals = rows.flatMap((r) => (r.wait?.countyMeanMin != null ? [r.wait.countyMeanMin] : []));
  const q = vals.length >= MIN_MEDIAN_COUNTIES ? computeQuantiles(vals) : null;
  return q ? { median: q.median, n: vals.length } : null;
}

function rankTier(c: ShockCounty): number {
  if (c.wait?.countyMeanMin == null || c.wait.countyN == null) return 4;
  const standard = c.wait.countyN >= MIN_WAIT_ANSWERS;
  const comparable = hasComparableState(c);
  if (standard && comparable) return 0;
  if (standard) return 1;
  return comparable ? 2 : 3;
}

function compareCounties(a: ShockCounty, b: ShockCounty): number {
  const tierDiff = rankTier(a) - rankTier(b);
  if (tierDiff !== 0) return tierDiff;
  const tier = rankTier(a);
  if (tier === 0 || tier === 2) {
    const gapA = a.wait!.countyMeanMin! - a.wait!.stateMeanMin!;
    const gapB = b.wait!.countyMeanMin! - b.wait!.stateMeanMin!;
    return gapB - gapA || b.wait!.countyMeanMin! - a.wait!.countyMeanMin! || a.ppDelta - b.ppDelta || a.fips.localeCompare(b.fips);
  }
  if (tier === 1 || tier === 3) {
    return b.wait!.countyMeanMin! - a.wait!.countyMeanMin! || a.ppDelta - b.ppDelta || a.fips.localeCompare(b.fips);
  }
  return a.ppPct - b.ppPct || a.ppDelta - b.ppDelta || a.fips.localeCompare(b.fips);
}

function buildBaselineSentence(comparable: readonly ShockCounty[], majorDrops: readonly ShockCounty[], shockDrops: readonly ShockCounty[]): string {
  const edWeatherN = shockDrops.filter((c) => c.hasEdWeather).length;
  const femaN = shockDrops.filter((c) => c.femaDisaster).length;
  const bothN = shockDrops.filter((c) => c.hasEdWeather && c.femaDisaster).length;
  const edOnly = edWeatherN - bothN;
  const femaOnly = femaN - bothN;
  const voteCenterN = shockDrops.filter((c) => c.voteCenter).length;
  const bits = [
    edOnly > 0 ? `${fmtInt(edOnly)} with Election Day heavy rain, freezing weather, or a recorded storm only` : '',
    femaOnly > 0 ? `${fmtInt(femaOnly)} with a pre-election federal disaster declaration only` : '',
    bothN > 0 ? `${fmtInt(bothN)} with both` : '',
  ].filter(Boolean);
  const opener =
    `Of ${countOf(comparable.length, 'county', 'counties')} with comparable Election Day counts in ${BASELINE_YEAR} and ${SHOCK_YEAR}, ` +
    `${fmtInt(majorDrops.length)} reported at least 5% and ${MIN_DROP_FLOOR} fewer polling places, or ${MIN_DROP_COUNT} or more fewer. ` +
    `In ${fmtInt(shockDrops.length)} of those counties, fewer polling places coincided with a weather or disaster record` +
    (bits.length > 0 ? ` (${bits.join('; ')})` : '') + '.' +
    (voteCenterN > 0 ? ` Of those ${fmtInt(shockDrops.length)} counties, ${fmtInt(voteCenterN)} also had more than 2 precincts per site.` : '');

  const mShock = medianOf(shockDrops);
  if (!mShock) return opener;
  const peers = [
    { m: medianOf(majorDrops.filter((c) => !c.hasShock)), label: 'with fewer polling places and no weather or disaster record' },
    { m: medianOf(comparable.filter((c) => c.ppDelta >= 0 && c.hasShock)), label: 'with no drop and a weather or disaster record' },
    { m: medianOf(comparable.filter((c) => c.ppDelta >= 0 && !c.hasShock)), label: 'with no drop and no weather or disaster record' },
  ].flatMap(({ m, label }) => (m ? [`${m.median.toFixed(1)} minutes across ${countOf(m.n, 'county', 'counties')} ${label}`] : []));
  return (
    `${opener} Among ${fmtInt(mShock.n)} of those counties with at least ${MIN_SPAE_ANSWERS} voter-survey answers, ` +
    `the median wait was ${mShock.median.toFixed(1)} minutes${peers.length > 0 ? `, compared with ${joinWords(peers)}` : ''}. ` +
    'Those survey samples are small and do not prove a national link.'
  );
}

/** Builds the polling-place changes, weather/disaster, and direct survey wait panel for `/topics/polling-places`. */
export async function pollingShocksPanels(
  store: CoreStore,
  loadOptional: OptionalTableLoader = loadOptionalParquetTable,
): Promise<DataPanel[]> {
  const isDefaultLoader = loadOptional === loadOptionalParquetTable;
  const hasTable = (alias: string) => !isDefaultLoader || Boolean(store.catalog?.tableMap.has(alias));
  // Short-circuit default loader when an offline synthetic CoreStore lacks the catalog table.
  if (!hasTable('county-polling-shock-features')) return [];
  const [shockRows, waitRows, mart6Rows] = await Promise.all([
    loadOptional('county-polling-shock-features', SHOCK_COLUMNS, { year: SHOCK_YEAR, optionalColumns: SHOCK_OPTIONAL_COLUMNS }),
    hasTable('polling-wait-times-mrp-county') ? loadOptional('polling-wait-times-mrp-county', WAIT_COLUMNS, { year: SHOCK_YEAR }) : Promise.resolve([]),
    hasTable('mart-6-governance-finance-shocks') ? loadOptional('mart-6-governance-finance-shocks', MART6_COLUMNS, { year: SHOCK_YEAR }) : Promise.resolve([]),
  ]);
  if (shockRows.length === 0) return [];

  const waitByFips = new Map<string, WaitInfo>();
  for (const r of waitRows) {
    const fips = str(r.county_fips_2022);
    if (cleanNumeric(r.Year) === SHOCK_YEAR && /^\d{5}$/.test(fips)) waitByFips.set(fips, parseWaitRow(r));
  }
  const mart6ByFips = new Map<string, { fema: boolean; storms: number | null }>();
  for (const r of mart6Rows) {
    const fips = str(r.county_fips_2022);
    if (cleanNumeric(r.Year) === SHOCK_YEAR && /^\d{5}$/.test(fips)) {
      mart6ByFips.set(fips, { fema: boolVal(r.fema_has_pre_election_dr) === true, storms: cleanNumeric(r.noaa_election_day_event_count) });
    }
  }

  const comparable: ShockCounty[] = [];
  for (const r of shockRows) {
    const stateAbbr = str(r.State_Abbr).toUpperCase();
    const fips = str(r.county_fips_2022);
    if (cleanNumeric(r.Year) !== SHOCK_YEAR || !is50StateOrDc(store, stateAbbr) || !/^\d{5}$/.test(fips)) continue;
    const pp20 = cleanNumeric(r.eavs_pollplace_ed_2020);
    const pp24 = cleanNumeric(r.eavs_pollplace_ed_2024);
    if (pp20 === null || pp20 <= 0 || pp24 === null || pp24 <= 0) continue;
    if (!passesStoreParity(store, r, fips) || isPrecinctArtifact(store, r, fips)) continue;

    const m6 = mart6ByFips.get(fips);
    const heavyRain = boolVal(r.noaa_ed_heavy_rain_flag) === true;
    const freeze = boolVal(r.noaa_ed_freeze_flag) === true;
    const edStorms = m6?.storms ?? null;
    const femaDisaster = m6?.fema === true;
    const hasEdWeather = heavyRain || freeze || (edStorms !== null && edStorms > 0);
    const ppDelta = pp24 - pp20;
    const ppPct = ppDelta / pp20;
    comparable.push({
      fips, stateAbbr, name: `${store.countiesByFips.get(fips)?.name ?? fips}, ${stateAbbr}`,
      pp20, pp24, ppDelta, ppPct,
      isMajorDrop: ppDelta <= -MIN_DROP_COUNT || (ppPct <= -MIN_DROP_PCT && ppDelta <= -MIN_DROP_FLOOR),
      voteCenter: boolVal(r.vote_center_indicator) === true,
      precinctsPerSite: cleanNumeric(r.precincts_per_ed_site_2024),
      mailShare: cleanNumeric(r.eavs_mail_share_2024),
      prcpMm: cleanNumeric(r.noaa_ed_prcp_mean_mm),
      heavyRain, freeze, edStorms, femaDisaster, hasEdWeather, hasShock: hasEdWeather || femaDisaster,
      wait: waitByFips.get(fips) ?? null,
    });
  }

  const majorDrops = comparable.filter((c) => c.isMajorDrop);
  const shockDrops = majorDrops.filter((c) => c.hasShock);
  if (shockDrops.length === 0) return [];

  const shown = [...shockDrops].sort(compareCounties).slice(0, MAX_ROWS);
  const hasAnyWait = shown.some((c) => c.wait?.countyMeanMin != null);
  const sortNote = hasAnyWait
    ? `Counties with ${MIN_WAIT_ANSWERS} or more survey answers appear first, followed by 10 to 29; ` +
      `gaps above the state average are used for sorting only when the state had at least ${MIN_WAIT_COMPARE_ANSWERS} answers.`
    : 'No counties here had 10 or more direct survey wait answers, so rows are sorted by the largest percentage drop.';

  return [{
    id: 'polling-shocks',
    eyebrow: `Federal election survey, weather, disaster and voter-survey records, ${BASELINE_YEAR}–${SHOCK_YEAR}`,
    heading: 'Where did fewer polling places coincide with storms or longer waits?',
    text: buildBaselineSentence(comparable, majorDrops, shockDrops),
    table: {
      columns: [
        'County', `Polling places (${BASELINE_YEAR}–${String(SHOCK_YEAR).slice(-2)})`, 'Weather or disaster',
        'Precincts/site & mail', `County wait (${SHOCK_YEAR})`, `State wait (${SHOCK_YEAR})`,
      ],
      rows: shown.map((c) => [
        { text: c.name, to: countyPath(c.stateAbbr, c.fips) },
        { text: `${fmtInt(c.pp20)} to ${fmtInt(c.pp24)} (−${(Math.abs(c.ppPct) * 100).toFixed(1)}%)`, sort: c.ppPct * 100 },
        { text: formatShock(c) },
        formatSiteContext(c),
        formatCountyWait(c.wait),
        formatStateWait(c.wait),
      ]),
    },
    note:
      `${sortNote} Wait times are direct weighted averages from MIT’s ${SHOCK_YEAR} voter survey ` +
      '(about 200 voters per state, scoring five time brackets as 0, 5, 20, 45, or 75 minutes) — not modeled estimates, ' +
      'even though the wait-time table keeps “mrp” in its code name for older links. ' +
      `County averages with fewer than 10 answers are left out, and those with 10 to 29 are marked as small samples. ` +
      `County pages show a county’s own average only at ${MIN_WAIT_ANSWERS} or more answers. ` +
      'Fewer polling places coincided with weather or longer waits; these records do not show cause. ' +
      `Many counties changed sites after ${BASELINE_YEAR}’s COVID-19 adjustments, expanded mail voting, ` +
      'or consolidated precincts into shared buildings or vote centers. ' +
      'Counties where the change may only reflect counting precincts instead of buildings are left out, and missing storm counts are not treated as zero.',
    link: { label: 'Open polling-place changes and weather data', to: '/data/county-polling-shock-features' },
  }];
}
