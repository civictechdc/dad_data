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
  readonly share: number;
}

export interface TenexHourlyContext {
  readonly available: boolean;
  readonly datasetAlias: 'tenex-hourly-checkins-2024-2026';
  readonly countyCount: number;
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

const TENEX_HOURLY_NOTE =
  'Unofficial Election Day check-ins from counties that publish Tenex ElectionLink hourly tables. Excludes voters who checked in at early-voting sites on Election Day, and some counties stopped updating before polls closed.';

/** Summarizes historical Election Day hourly check-in patterns from `tenex-hourly-checkins-2024-2026`. */
export function summarizeTenexHourlyCheckins(
  rows: readonly Record<string, unknown>[],
): TenexHourlyContext {
  const counties = new Set<string>();
  const dates = new Set<string>();
  const byWindow = new Map<string, number>();
  let totalCheckins = 0;

  for (const r of rows) {
    const phase = str(r.voting_phase).toLowerCase();
    if (phase && phase !== 'election_day') continue;
    const fips = str(r.county_fips_2022);
    const date = str(r.election_date);
    const rawWin = str(r.time_window) || str(r.time_window_label);
    const win = rawWin ? normalizeTimeWindow(rawWin) : '';
    const count = cleanNumeric(r.checkins_count);
    if (!win || count === null || count <= 0) continue;
    if (fips) counties.add(fips);
    if (date) dates.add(date);
    byWindow.set(win, (byWindow.get(win) ?? 0) + count);
    totalCheckins += count;
  }

  if (totalCheckins <= 0 || byWindow.size === 0) {
    return {
      available: false,
      datasetAlias: 'tenex-hourly-checkins-2024-2026',
      countyCount: 0,
      electionDates: [],
      totalCheckins: 0,
      peakWindow: null,
      peakShare: null,
      hours: [],
      note: TENEX_HOURLY_NOTE,
    };
  }

  const hours: TenexHourlyBucket[] = [...byWindow.entries()]
    .sort((a, b) => openingHour24(a[0]) - openingHour24(b[0]) || a[0].localeCompare(b[0]))
    .map(([timeWindow, checkins]) => ({
      timeWindow,
      checkins,
      share: checkins / totalCheckins,
    }));

  const peak = [...hours].sort((a, b) => b.checkins - a.checkins)[0]!;

  return {
    available: true,
    datasetAlias: 'tenex-hourly-checkins-2024-2026',
    countyCount: counties.size,
    electionDates: [...dates].sort(),
    totalCheckins,
    peakWindow: peak.timeWindow,
    peakShare: peak.share,
    hours,
    note: TENEX_HOURLY_NOTE,
  };
}

/** Builds the `/api/wait-times` payload with enriched feed metadata, portal links, and off-season Tenex hourly context. */
export async function buildWaitTimesPayload(
  store: CoreStore,
  mockStore: InMemoryWaitTimesStore,
  nowIso = new Date().toISOString(),
  loadOptional: typeof loadOptionalParquetTable = loadOptionalParquetTable,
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

  const hourlyRows = await loadOptional<Record<string, unknown>>(
    'tenex-hourly-checkins-2024-2026',
    ['county_fips_2022', 'election_date', 'voting_phase', 'time_window', 'time_window_label', 'checkins_count'],
    { optionalColumns: ['voting_phase', 'time_window', 'time_window_label'] },
  );
  const historicalHourlyContext = summarizeTenexHourlyCheckins(hourlyRows);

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
