/**
 * Live wait-times feed metadata, validated county portal links, Burlington NJ disambiguation,
 * and off-season Tenex hourly check-in context (`sej3dd-86te`).
 * Pure helpers + thin `buildWaitTimesPayload` carved cleanly out of `data-service.ts`.
 */
import {
  resolveElectionDateFromWindow,
  resolveFeedUrl,
  type FeedConfig,
  type PollScheduleMode,
  type WaitMeasurementType,
} from '../normalize.js';
import type { ElectionCalendarRow, InMemoryWaitTimesStore } from '../mock-storage.js';
import { cleanNumeric, MIN_WAIT_ANSWERS, type SurveyWait, waitSource } from './analytics.js';
import { getTypicalWait, normalizeFips, str, type CoreStore } from './core-store.js';
import { companionTablesFor } from './data-library.js';
import { FEED_REGISTRY, loadOptionalParquetTable } from './sources.js';
import { WAIT_TIME_COMPANION_TABLES } from './topics.js';
import type { TableSummary } from './types.js';

const RAW_ARCGIS_API_RE = /\/(?:feature|map)server(?:\/\d+)?(?:\/|$)|\/rest\/services\/|[?&]f=p?json(?:&|$)/i;
const TENEX_HOURLY_TABLE = 'tenex-hourly-checkins-2024-2026';

export interface WaitTimesFeedItem {
  readonly feedId: string;
  readonly countyName: string;
  readonly displayName: string;
  readonly stateAbbr: string;
  readonly stateName: string;
  readonly countyFips: string;
  readonly adapter: string;
  readonly pollSchedule: PollScheduleMode;
  readonly pollScheduleLabel: string;
  readonly waitMeasurementType: WaitMeasurementType;
  readonly waitMeasurementLabel: string;
  readonly portalUrl: string | null;
  readonly waitMinutes: number | null;
  readonly over30Share: number | null;
  /** The state whose average this is, when too few voters of the county answered. */
  readonly waitOfState: string | null;
  readonly waitSource: string;
  readonly lastStatus: string;
  readonly lastSuccessUtc: string | null;
}

export interface TenexHourlyBucket {
  readonly timeWindow: string;
  readonly checkins: number;
  /** Distinct counties with at least one check-in during this window. */
  readonly countyCount: number;
  readonly share: number;
}

interface ZeroReportedCounty {
  readonly fips: string;
  readonly countyName: string;
  readonly state: string;
  readonly rowCount: number;
}

export interface TenexHourlyContext {
  readonly available: boolean;
  readonly datasetAlias: typeof TENEX_HOURLY_TABLE;
  /** Kept for clients of the original wait-times API. */
  readonly countyCount: number;
  readonly activeCountyCount: number;
  readonly zeroReportedCounties: readonly ZeroReportedCounty[];
  readonly electionDates: readonly string[];
  readonly totalCheckins: number;
  readonly peakWindow: string | null;
  readonly peakShare: number | null;
  readonly hours: readonly TenexHourlyBucket[];
  readonly note: string;
}

export interface WaitTimesPayload {
  checkedUtc: string;
  activeElection: boolean;
  activeWindow: ElectionCalendarRow | null;
  feedCount: number;
  feeds: WaitTimesFeedItem[];
  historicalHourlyContext: TenexHourlyContext;
  pastWaits: {
    year: number;
    minAnswers: number;
    countiesWithOwn: number;
    typicalMinutes: number | null;
    longestCounties: Array<
      SurveyWait & {
        fips: string;
        countyName: string;
        stateAbbr: string;
        source: string;
      }
    >;
  };
  companionTables: TableSummary[];
}

/**
 * Validates that an outbound county portal URL is a clean `https://` web page
 * (never non-HTTPS, never embedded credentials, never raw ArcGIS REST JSON endpoints,
 * and never unresolved `{...}` template placeholders).
 */
export function validatePortalUrl(rawUrl: string | null | undefined): string | null {
  const trimmed = rawUrl?.trim();
  if (!trimmed || trimmed.includes('{') || trimmed.includes('}')) return null;
  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    return null;
  }
  if (parsed.protocol !== 'https:') return null;
  if (parsed.username || parsed.password) return null;
  if (RAW_ARCGIS_API_RE.test(`${parsed.pathname}${parsed.search}`)) return null;
  return parsed.toString();
}

/**
 * Resolves a human-viewable `https://` portal URL for a feed.
 * Uses explicit `portal_url` first; falls back to resolved ElectionLink HTML dashboard
 * ONLY for `tenex_mapbox_html` feeds (never raw ArcGIS FeatureServer API endpoints).
 */
export function resolveFeedPortalUrl(
  feed: FeedConfig,
  activeWindow?: { election_id?: string | null; window_end_utc?: string | null } | null,
): string | null {
  if (feed.portal_url !== undefined) {
    return validatePortalUrl(feed.portal_url);
  }
  if (feed.adapter === 'tenex_mapbox_html') {
    const electionDate = activeWindow
      ? (resolveElectionDateFromWindow(
          activeWindow.election_id ?? null,
          activeWindow.window_end_utc ?? null,
        ) ?? feed.default_election_date)
      : feed.default_election_date;
    try {
      const resolved = resolveFeedUrl(feed, {
        electionDate,
        dashboardKind: feed.default_dashboard_kind ?? 'election_day',
      });
      return validatePortalUrl(resolved);
    } catch {
      return null;
    }
  }
  return null;
}

/** Plain-language label for feed polling schedule (`sej3dd-86te`). */
export function formatPollScheduleLabel(schedule: PollScheduleMode): string {
  return schedule === 'disabled_off_cycle'
    ? 'Election Day dashboard'
    : 'Election Day & early voting';
}

/** Plain-language label for wait measurement type (`sej3dd-86te`). */
export function formatMeasurementTypeLabel(kind: WaitMeasurementType): string {
  return kind === 'coded_interval_right_censored'
    ? 'Time ranges (e.g., >60 min)'
    : 'Estimated minutes';
}

/**
 * Preserves descriptive `jurisdiction_name` distinctions (such as Burlington County's
 * VMS WaitStatus vs. Tenex ElectionLink feeds) whenever multiple feeds share one county FIPS.
 */
export function resolveFeedDisplayName(
  feed: Pick<FeedConfig, 'jurisdiction_name' | 'adapter'>,
  canonicalCountyName: string | null | undefined,
  feedsForSameFips: number,
): string {
  if (feedsForSameFips > 1) {
    return feed.jurisdiction_name.trim() || canonicalCountyName || 'County wait-time feed';
  }
  return canonicalCountyName || feed.jurisdiction_name.trim() || 'County wait-time feed';
}

function openingHour24(timeWindow: string): number {
  const m = /^(\d{1,2})\s*(AM|PM)/i.exec(timeWindow.trim());
  if (!m) return 99;
  const hour = Number(m[1]) % 12;
  return m[2]!.toUpperCase() === 'PM' ? hour + 12 : hour;
}

function normalizeTimeWindow(raw: string): string {
  return raw.replace(/:00\b/g, '').replace(/\s+/g, ' ').trim();
}

// Tenex supplies dates, not election types. Match functions/election_day for even-year federal general elections.
function isNovemberGeneralElection(date: string): boolean {
  return /^\d{4}-11-0[2-8]$/.test(date) && Number(date.slice(0, 4)) % 2 === 0 && new Date(date).getUTCDay() === 2;
}

/** Select the latest general election with activity before counting its zero reports. */
export function summarizeTenexHourlyCheckins(
  rows: readonly Record<string, unknown>[],
  countiesByFips?: ReadonlyMap<string, { name: string; stateAbbr: string }>,
): TenexHourlyContext {
  const reports = [];
  let latestActive = '';
  let latestReported = '';
  for (const r of rows) {
    const phase = str(r.voting_phase).toLowerCase();
    if (phase && phase !== 'election_day') continue;
    const date = str(r.election_date);
    if (!isNovemberGeneralElection(date)) continue;
    const fips = normalizeFips(r.county_fips_2022);
    const win = normalizeTimeWindow(str(r.time_window) || str(r.time_window_label));
    const count = cleanNumeric(str(r.checkins_count));
    if (!/^\d{5}$/.test(fips) || !win || count === null || !Number.isSafeInteger(count)) continue;
    if (date > latestReported) latestReported = date;
    if (count > 0 && date > latestActive) latestActive = date;
    reports.push({ date, fips, win, count, row: r });
  }

  // A file with only zeros still has evidence, but no peak or hourly shares.
  const electionDate = latestActive || latestReported;
  const counties = new Set<string>();
  const zeros = new Map<string, ZeroReportedCounty>();
  const byWindow = new Map<string, { checkins: number; counties: Set<string> }>();
  let totalCheckins = 0;
  for (const { date, fips, win, count, row } of reports) {
    if (date !== electionDate) continue;
    if (count === 0) {
      const meta = countiesByFips?.get(fips);
      const prev = zeros.get(fips);
      const prevName = prev && prev.countyName !== fips ? prev.countyName : '';
      zeros.set(fips, {
        fips, countyName: meta?.name || str(row.jurisdiction_name) || prevName || fips,
        state: meta?.stateAbbr || str(row.state_abbr) || prev?.state || '',
        rowCount: (prev?.rowCount ?? 0) + 1,
      });
      continue;
    }
    const bucket = byWindow.get(win) ?? { checkins: 0, counties: new Set<string>() };
    bucket.checkins += count;
    bucket.counties.add(fips);
    byWindow.set(win, bucket);
    counties.add(fips);
    totalCheckins += count;
  }

  const hours: TenexHourlyBucket[] = [...byWindow.entries()]
    .sort((a, b) => openingHour24(a[0]) - openingHour24(b[0]) || a[0].localeCompare(b[0]))
    .map(([timeWindow, bucket]) => ({
      timeWindow,
      checkins: bucket.checkins,
      countyCount: bucket.counties.size,
      share: bucket.checkins / totalCheckins,
    }));

  let peak: TenexHourlyBucket | undefined;
  for (const hour of hours) {
    if (!peak || hour.checkins > peak.checkins) peak = hour;
  }

  return {
    available: !!peak,
    datasetAlias: TENEX_HOURLY_TABLE,
    countyCount: counties.size,
    activeCountyCount: counties.size,
    zeroReportedCounties: [...zeros.values()]
      .filter(c => !counties.has(c.fips))
      .sort((a, b) => a.fips.localeCompare(b.fips)),
    electionDates: electionDate ? [electionDate] : [],
    totalCheckins,
    peakWindow: peak?.timeWindow ?? null,
    peakShare: peak?.share ?? null,
    hours,
    note: 'Each hour uses local polling-place time. These unofficial Tenex counts may cover only some voting sites. Some counties stopped updating before polls closed.',
  };
}

/** Builds the `/api/wait-times` payload with enriched feed metadata, portal links, and off-season Tenex hourly context. */
export async function buildWaitTimesPayload(
  store: CoreStore,
  mockStore: InMemoryWaitTimesStore,
  nowIso = new Date().toISOString(),
  loadOptional: typeof loadOptionalParquetTable<Record<string, unknown>> = loadOptionalParquetTable,
): Promise<WaitTimesPayload> {
  const activeWindow = mockStore.getActiveWindow(nowIso);

  const feedCountByFips = new Map<string, number>();
  for (const f of FEED_REGISTRY.feeds) {
    const fips = normalizeFips(f.county_fips_2022);
    if (fips) feedCountByFips.set(fips, (feedCountByFips.get(fips) ?? 0) + 1);
  }

  const feeds: WaitTimesFeedItem[] = FEED_REGISTRY.feeds.map((f) => {
    const fips = normalizeFips(f.county_fips_2022);
    const wait = store.waitsByFips.get(fips);
    const meta = store.countiesByFips.get(fips);
    const countyName = meta?.name ?? f.jurisdiction_name;
    const displayName = resolveFeedDisplayName(f, meta?.name, feedCountByFips.get(fips) ?? 1);
    const pollSchedule: PollScheduleMode = f.poll_schedule ?? 'active_window';
    const waitMeasurementType: WaitMeasurementType = f.wait_measurement_type;
    const health = mockStore.feedHealth.get(f.feed_id);
    const lastStatus = health?.last_error ? 'error' : health?.last_success_utc ? 'ok' : 'standby';

    return {
      feedId: f.feed_id,
      countyName,
      displayName,
      stateAbbr: f.state_abbr,
      stateName: store.statesByAbbr.get(f.state_abbr)?.name ?? f.state_abbr,
      countyFips: fips,
      adapter: f.adapter ?? 'arcgis_feature_layer',
      pollSchedule,
      pollScheduleLabel: formatPollScheduleLabel(pollSchedule),
      waitMeasurementType,
      waitMeasurementLabel: formatMeasurementTypeLabel(waitMeasurementType),
      portalUrl: resolveFeedPortalUrl(f, activeWindow),
      waitMinutes: wait?.minutes ?? null,
      over30Share: wait?.over30Share ?? null,
      waitOfState: wait?.of === 'state' ? (store.statesByAbbr.get(f.state_abbr)?.name ?? f.state_abbr) : null,
      waitSource: waitSource(wait),
      lastStatus,
      lastSuccessUtc: health?.last_success_utc ?? null,
    };
  });

  const optionalColumns = ['voting_phase', 'time_window', 'time_window_label', 'jurisdiction_name', 'state_abbr'];
  const hourlyRows = await loadOptional(
    TENEX_HOURLY_TABLE,
    ['county_fips_2022', 'election_date', 'checkins_count', ...optionalColumns],
    { optionalColumns },
  );
  const historicalHourlyContext = summarizeTenexHourlyCheckins(hourlyRows, store.countiesByFips);

  const ownWaits = [...store.waitsByFips]
    .flatMap(([fips, wait]) => (wait?.of === 'county' ? [{ fips, wait }] : []))
    .sort((a, b) => b.wait.minutes - a.wait.minutes);

  return {
    checkedUtc: nowIso,
    activeElection: activeWindow !== null,
    activeWindow,
    feedCount: feeds.length,
    feeds,
    historicalHourlyContext,
    pastWaits: {
      year: store.waitYear,
      minAnswers: MIN_WAIT_ANSWERS,
      countiesWithOwn: ownWaits.length,
      typicalMinutes: getTypicalWait(store),
      longestCounties: ownWaits.slice(0, 12).map(({ fips, wait }) => {
        const meta = store.countiesByFips.get(fips);
        return {
          fips,
          countyName: meta?.name ?? fips,
          stateAbbr: meta?.stateAbbr ?? '',
          source: waitSource(wait),
          ...wait,
        };
      }),
    },
    companionTables: companionTablesFor(store.catalog, WAIT_TIME_COMPANION_TABLES),
  };
}
