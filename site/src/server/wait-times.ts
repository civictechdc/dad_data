/**
 * Live wait-times feed metadata, validated county portal links, Burlington NJ disambiguation,
 * and off-season Tenex hourly check-in context (`sej3dd-86te`).
 * Pure helpers + thin `buildWaitTimesPayload` carved cleanly out of `data-service.ts`.
 */
import {
  parseCoordinates,
  parsePeopleInLine,
  parseSourceEditUtc,
  parseWaitMinutes,
  projectTelemetry,
  resolveElectionDateFromWindow,
  resolveFeedUrl,
  WAIT_TIME_POLLER_USER_AGENT,
  type FeedConfig,
  type PollScheduleMode,
  type WaitMeasurementType,
  type WaitTimeRecord,
} from '../normalize.js';
import { isPublicSiteId, stripContactDetails } from '../tenex-text.js';
import type { ElectionCalendarRow, InMemoryWaitTimesStore } from '../mock-storage.js';
import { cleanNumeric, MIN_WAIT_ANSWERS, type SurveyWait, waitSource } from './analytics.js';
import { getTypicalWait, normalizeFips, str, type CoreStore } from './core-store.js';
import { companionTablesFor } from './data-library.js';
import { FEED_REGISTRY, getWaitTimePollerLatestUrl, loadOptionalParquetTable } from './sources.js';
import { WAIT_TIME_COMPANION_TABLES } from './topics.js';
import type { TableSummary } from './types.js';

const RAW_ARCGIS_API_RE = /\/(?:feature|map)server(?:\/\d+)?(?:\/|$)|\/rest\/services\/|[?&]f=p?json(?:&|$)/i;
const TENEX_HOURLY_TABLE = 'tenex-hourly-checkins-2024-2026';
const SNAPSHOT_SCHEMA_VERSION = 1 as const;
const IPV4_RE = /^(?:\d{1,3}\.){3}\d{1,3}$/;
const NUMERIC_HOST_RE = /^(?:\d+|0x[0-9a-f]+)$/i;
const DNS_LABEL_RE = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/;
const PUBLIC_TLD_RE = /^[a-z]{2,63}$/;
const RESERVED_NON_PUBLIC_TLDS: ReadonlySet<string> = new Set([
  'internal',
  'local',
  'localdomain',
  'arpa',
  'lan',
  'home',
  'intranet',
  'corp',
  'private',
]);
const MAX_CLOCK_SKEW_MS = 60_000;

export const DEFAULT_WAIT_TIMES_TIMEOUT_MS = 3_000;
export const MAX_WAIT_TIMES_SNAPSHOT_BYTES = 16 * 1024 * 1024;

export type WaitTimesFeedStatus = 'ok' | 'error' | 'standby';

export interface WaitTimesLatestFeed {
  readonly feed_id: string;
  readonly county_fips_2022: string;
  readonly state_abbr: string;
  readonly wait_measurement_type: WaitMeasurementType;
  readonly status: WaitTimesFeedStatus;
  readonly record_count: number;
  readonly last_success_utc: string | null;
}

export interface WaitTimesStandbySnapshot {
  readonly schema_version: typeof SNAPSHOT_SCHEMA_VERSION;
  readonly status: 'standby';
  readonly active_election_id: null;
  readonly polled_utc: null;
  readonly feeds: Readonly<Record<string, never>>;
  readonly records: Readonly<Record<string, never>>;
}

export interface WaitTimesActiveSnapshot {
  readonly schema_version: typeof SNAPSHOT_SCHEMA_VERSION;
  readonly status: 'active';
  readonly active_election_id: string;
  readonly polled_utc: string;
  readonly feeds: Readonly<Record<string, WaitTimesLatestFeed>>;
  readonly records: Readonly<Record<string, readonly WaitTimeRecord[]>>;
}

export type WaitTimesLatestSnapshot = WaitTimesStandbySnapshot | WaitTimesActiveSnapshot;

export const STANDBY_WAIT_TIMES_SNAPSHOT: WaitTimesStandbySnapshot = Object.freeze({
  schema_version: SNAPSHOT_SCHEMA_VERSION,
  status: 'standby',
  active_election_id: null,
  polled_utc: null,
  feeds: Object.freeze({}),
  records: Object.freeze({}),
});

export interface WaitTimesPollerUrlOptions {
  /** Explicit test/dev DI switch permitting `http(s)://localhost` or `127.0.0.1` endpoints. */
  readonly allowLocalhost?: boolean;
  /** Optional strict origin allowlist (exact `protocol//host[:port]`). */
  readonly allowedOrigins?: ReadonlySet<string>;
}

export interface FetchLatestWaitTimesOptions extends WaitTimesPollerUrlOptions {
  readonly fetchFn?: typeof fetch;
  readonly timeoutMs?: number;
  readonly maxBytes?: number;
  readonly feeds?: readonly FeedConfig[];
  readonly nowIso?: string;
}

export type WaitTimesSnapshotLoader = (nowIso: string) => Promise<WaitTimesLatestSnapshot>;

export interface LiveFeedMeasurementSummary {
  readonly measurementType: WaitMeasurementType;
  readonly recordCount: number;
  /** Populated only for `continuous` feeds; always `null` for `coded_interval_right_censored` feeds. */
  readonly medianWaitMinutes: number | null;
  /** Populated only for `continuous` feeds; always `null` for `coded_interval_right_censored` feeds. */
  readonly maxWaitMinutes: number | null;
  readonly sitesWithWaitMinutes: number;
  /** Populated only for `coded_interval_right_censored` feeds; always `null` for `continuous` feeds. */
  readonly categoryCounts: Readonly<Record<string, number>> | null;
}

export interface WaitTimesLiveSnapshotView {
  readonly schemaVersion: typeof SNAPSHOT_SCHEMA_VERSION;
  readonly status: 'active' | 'standby';
  readonly activeElectionId: string | null;
  readonly polledUtc: string | null;
  readonly feedsById: Readonly<Record<string, WaitTimesLatestFeed>>;
  readonly recordsByFeedId: Readonly<Record<string, readonly WaitTimeRecord[]>>;
}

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
  readonly liveRecordCount: number;
  readonly liveSummary: LiveFeedMeasurementSummary | null;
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
  liveSnapshot: WaitTimesLiveSnapshotView;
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

/**
 * Validates the optional `WAIT_TIME_POLLER_LATEST_URL` endpoint.
 * Production mode requires `https://`, a public DNS hostname, zero credentials/query/hash,
 * and path `/latest`. Localhost is accepted only when `allowLocalhost: true` is passed via DI.
 */
export function validateWaitTimePollerUrl(
  rawUrl: string | null | undefined,
  options: WaitTimesPollerUrlOptions = {},
): string | null {
  const trimmed = rawUrl?.trim();
  if (!trimmed) return null;
  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    return null;
  }
  if (parsed.username || parsed.password || parsed.search || parsed.hash) return null;
  if (parsed.pathname !== '/latest') return null;

  const host = parsed.hostname.toLowerCase();
  const isLocalhost = host === 'localhost' || host === '127.0.0.1' || host === '[::1]';
  if (isLocalhost) {
    if (!options.allowLocalhost) return null;
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return null;
  } else {
    if (parsed.protocol !== 'https:') return null;
    if (
      host.endsWith('.localhost') ||
      host.startsWith('[') ||
      IPV4_RE.test(host) ||
      NUMERIC_HOST_RE.test(host)
    ) {
      return null;
    }
    const labels = host.split('.');
    const tld = labels[labels.length - 1]!;
    if (
      labels.length < 2 ||
      !labels.every((label) => DNS_LABEL_RE.test(label)) ||
      !PUBLIC_TLD_RE.test(tld) ||
      RESERVED_NON_PUBLIC_TLDS.has(tld)
    ) {
      return null;
    }
  }
  if (options.allowedOrigins && !options.allowedOrigins.has(parsed.origin)) return null;
  return parsed.toString();
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function isStrictUtcIso(value: unknown): value is string {
  if (typeof value !== 'string' || value.length !== 24) return false;
  const parsedMs = Date.parse(value);
  return Number.isFinite(parsedMs) && new Date(parsedMs).toISOString() === value;
}

function isCleanPublicText(value: unknown): boolean {
  return value === null || (typeof value === 'string' && stripContactDetails(value) === value);
}

function isValidSnapshotRow(
  row: unknown,
  feed: FeedConfig,
  successUtc: string | null,
): row is WaitTimeRecord {
  if (!isPlainObject(row) || successUtc === null || row.polled_utc !== successUtc) return false;
  const { lat, lon } = parseCoordinates({ x: row.lon, y: row.lat });
  return (
    typeof row.site_id === 'string' &&
    row.site_id.startsWith(`${feed.feed_id}:`) &&
    isPublicSiteId(row.site_id) &&
    isCleanPublicText(row.facility_name) &&
    row.county_fips_2022 === feed.county_fips_2022 &&
    row.state_abbr === feed.state_abbr &&
    row.wait_measurement_type === feed.wait_measurement_type &&
    row.lat === lat &&
    row.lon === lon &&
    row.wait_minutes === parseWaitMinutes(row.wait_minutes) &&
    row.people_in_line === parsePeopleInLine(row.people_in_line) &&
    isCleanPublicText(row.wait_category) &&
    isCleanPublicText(row.site_status) &&
    row.source_edit_utc === parseSourceEditUtc(row.source_edit_utc)
  );
}

/**
 * Validates untrusted `GET /latest` JSON against the `tools/wait_time_poller/src/latest.ts` contract,
 * projects every row through `projectTelemetry` (strict 13-key PII allowlist), preserves `feed_id`
 * separation, and fails closed to `STANDBY_WAIT_TIMES_SNAPSHOT` on any violation.
 */
export function parseLatestWaitTimesSnapshot(
  data: unknown,
  feeds: readonly FeedConfig[] = FEED_REGISTRY.feeds,
  nowIso?: string,
): WaitTimesLatestSnapshot {
  if (!isPlainObject(data) || data.schema_version !== SNAPSHOT_SCHEMA_VERSION) {
    return STANDBY_WAIT_TIMES_SNAPSHOT;
  }
  if (data.status === 'standby') return STANDBY_WAIT_TIMES_SNAPSHOT;
  if (
    data.status !== 'active' ||
    typeof data.active_election_id !== 'string' ||
    data.active_election_id.trim().length === 0 ||
    data.active_election_id.length > 128 ||
    stripContactDetails(data.active_election_id) !== data.active_election_id ||
    !isStrictUtcIso(data.polled_utc) ||
    !isPlainObject(data.feeds) ||
    !isPlainObject(data.records)
  ) {
    return STANDBY_WAIT_TIMES_SNAPSHOT;
  }
  if (nowIso) {
    const nowMs = Date.parse(nowIso);
    if (Number.isFinite(nowMs) && Date.parse(data.polled_utc) > nowMs + MAX_CLOCK_SKEW_MS) {
      return STANDBY_WAIT_TIMES_SNAPSHOT;
    }
  }

  const feedIds = Object.keys(data.feeds);
  const recordIds = Object.keys(data.records);
  if (feedIds.length === 0 || feedIds.length !== recordIds.length) {
    return STANDBY_WAIT_TIMES_SNAPSHOT;
  }

  const registry = new Map(feeds.map((feed) => [feed.feed_id, feed]));
  const parsedFeeds: Record<string, WaitTimesLatestFeed> = Object.create(null);
  const parsedRecords: Record<string, readonly WaitTimeRecord[]> = Object.create(null);

  for (const id of feedIds) {
    const feed = registry.get(id);
    if (!feed || !Object.prototype.hasOwnProperty.call(data.records, id)) {
      return STANDBY_WAIT_TIMES_SNAPSHOT;
    }
    const info = data.feeds[id];
    if (
      !isPlainObject(info) ||
      info.feed_id !== id ||
      info.county_fips_2022 !== feed.county_fips_2022 ||
      info.state_abbr !== feed.state_abbr ||
      info.wait_measurement_type !== feed.wait_measurement_type
    ) {
      return STANDBY_WAIT_TIMES_SNAPSHOT;
    }
    const status = info.status;
    if (status !== 'ok' && status !== 'error' && status !== 'standby') {
      return STANDBY_WAIT_TIMES_SNAPSHOT;
    }
    const successUtc = info.last_success_utc;
    if (successUtc !== null && (!isStrictUtcIso(successUtc) || successUtc > data.polled_utc)) {
      return STANDBY_WAIT_TIMES_SNAPSHOT;
    }
    if (status === 'ok' && successUtc !== data.polled_utc) {
      return STANDBY_WAIT_TIMES_SNAPSHOT;
    }
    const rawRows = data.records[id];
    if (!Array.isArray(rawRows)) return STANDBY_WAIT_TIMES_SNAPSHOT;

    const cleanRows: WaitTimeRecord[] = [];
    for (const row of rawRows) {
      if (!isValidSnapshotRow(row, feed, successUtc)) return STANDBY_WAIT_TIMES_SNAPSHOT;
      cleanRows.push(projectTelemetry(row));
    }
    if (info.record_count !== cleanRows.length) return STANDBY_WAIT_TIMES_SNAPSHOT;

    parsedFeeds[id] = {
      feed_id: feed.feed_id,
      county_fips_2022: feed.county_fips_2022,
      state_abbr: feed.state_abbr,
      wait_measurement_type: feed.wait_measurement_type,
      status,
      record_count: cleanRows.length,
      last_success_utc: successUtc,
    };
    parsedRecords[id] = cleanRows;
  }

  return {
    schema_version: SNAPSHOT_SCHEMA_VERSION,
    status: 'active',
    active_election_id: data.active_election_id,
    polled_utc: data.polled_utc,
    feeds: parsedFeeds,
    records: parsedRecords,
  };
}

async function readResponseUtf8Bounded(
  response: Response,
  maxBytes: number,
  deadlineMs: number,
): Promise<string | null> {
  const contentLength = response.headers.get('content-length');
  if (contentLength !== null) {
    const declared = Number.parseInt(contentLength, 10);
    if (Number.isFinite(declared) && declared > maxBytes) {
      await response.body?.cancel().catch(() => {});
      return null;
    }
  }
  if (!response.body) return null;

  const reader = response.body.getReader();
  const chunks: Uint8Array[] = [];
  let totalBytes = 0;

  try {
    while (true) {
      const remainingMs = deadlineMs - Date.now();
      if (remainingMs <= 0) {
        await reader.cancel('Wait-times snapshot timeout exceeded').catch(() => {});
        return null;
      }
      let timerId: ReturnType<typeof setTimeout> | undefined;
      let timedOut = false;
      const readPromise = reader.read();
      const timeoutPromise = new Promise<never>((_resolve, reject) => {
        timerId = setTimeout(() => {
          timedOut = true;
          reject(new Error('Wait-times snapshot read timeout'));
        }, remainingMs);
      });
      let step: Awaited<ReturnType<typeof reader.read>>;
      try {
        step = await Promise.race([readPromise, timeoutPromise]);
      } catch {
        if (timedOut) {
          readPromise.catch(() => {});
          await reader.cancel('Wait-times snapshot timeout exceeded').catch(() => {});
        }
        return null;
      } finally {
        if (timerId !== undefined) clearTimeout(timerId);
      }
      if (step.done) break;
      if (!step.value) continue;
      totalBytes += step.value.byteLength;
      if (totalBytes > maxBytes) {
        await reader.cancel('Wait-times snapshot exceeded byte limit').catch(() => {});
        return null;
      }
      chunks.push(step.value);
    }
  } finally {
    reader.releaseLock();
  }

  const combined = new Uint8Array(totalBytes);
  let offset = 0;
  for (const chunk of chunks) {
    combined.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return new TextDecoder('utf-8').decode(combined);
}

/**
 * Fetches and validates the live `GET /latest` wait-times snapshot with strict origin validation,
 * disabled redirects, bounded timeout & byte cap, and fail-closed standby fallback.
 */
export async function fetchLatestWaitTimesSnapshot(
  rawUrl: string | null | undefined,
  options: FetchLatestWaitTimesOptions = {},
): Promise<WaitTimesLatestSnapshot> {
  const validUrl = validateWaitTimePollerUrl(rawUrl, options);
  if (!validUrl) return STANDBY_WAIT_TIMES_SNAPSHOT;

  const fetchFn = options.fetchFn ?? fetch;
  const rawTimeoutMs = options.timeoutMs;
  const timeoutMs =
    typeof rawTimeoutMs === 'number' && Number.isFinite(rawTimeoutMs)
      ? Math.max(50, Math.min(15_000, Math.trunc(rawTimeoutMs)))
      : DEFAULT_WAIT_TIMES_TIMEOUT_MS;
  const rawMaxBytes = options.maxBytes;
  const maxBytes =
    typeof rawMaxBytes === 'number' && Number.isFinite(rawMaxBytes)
      ? Math.max(128, Math.min(MAX_WAIT_TIMES_SNAPSHOT_BYTES, Math.trunc(rawMaxBytes)))
      : MAX_WAIT_TIMES_SNAPSHOT_BYTES;
  const deadlineMs = Date.now() + timeoutMs;

  try {
    const response = await fetchFn(validUrl, {
      method: 'GET',
      redirect: 'error',
      headers: {
        Accept: 'application/json',
        'User-Agent': WAIT_TIME_POLLER_USER_AGENT,
      },
      signal: AbortSignal.timeout(timeoutMs),
    });
    if (response.status !== 200) {
      await response.body?.cancel().catch(() => {});
      return STANDBY_WAIT_TIMES_SNAPSHOT;
    }
    const contentType = response.headers.get('content-type') ?? '';
    if (!/\bapplication\/json\b/i.test(contentType)) {
      await response.body?.cancel().catch(() => {});
      return STANDBY_WAIT_TIMES_SNAPSHOT;
    }
    const text = await readResponseUtf8Bounded(response, maxBytes, deadlineMs);
    if (text === null) return STANDBY_WAIT_TIMES_SNAPSHOT;
    return parseLatestWaitTimesSnapshot(
      JSON.parse(text) as unknown,
      options.feeds ?? FEED_REGISTRY.feeds,
      options.nowIso,
    );
  } catch {
    return STANDBY_WAIT_TIMES_SNAPSHOT;
  }
}

function summarizeLiveFeedRecords(
  measurementType: WaitMeasurementType,
  records: readonly WaitTimeRecord[],
): LiveFeedMeasurementSummary | null {
  if (records.length === 0) return null;
  if (measurementType === 'continuous') {
    const minutes = records
      .map((r) => r.wait_minutes)
      .filter((v): v is number => v !== null && Number.isFinite(v))
      .sort((a, b) => a - b);
    const mid = Math.floor(minutes.length / 2);
    const medianWaitMinutes =
      minutes.length === 0
        ? null
        : minutes.length % 2 === 1
          ? minutes[mid]!
          : Math.round(((minutes[mid - 1]! + minutes[mid]!) / 2) * 100) / 100;
    return {
      measurementType,
      recordCount: records.length,
      medianWaitMinutes,
      maxWaitMinutes: minutes.length > 0 ? minutes[minutes.length - 1]! : null,
      sitesWithWaitMinutes: minutes.length,
      categoryCounts: null,
    };
  }
  const counts: Record<string, number> = Object.create(null);
  for (const r of records) {
    const bucket = r.wait_category ?? r.site_status ?? 'Unknown';
    counts[bucket] = (counts[bucket] ?? 0) + 1;
  }
  return {
    measurementType,
    recordCount: records.length,
    medianWaitMinutes: null,
    maxWaitMinutes: null,
    sitesWithWaitMinutes: 0,
    categoryCounts: counts,
  };
}

/** Builds the `/api/wait-times` payload with enriched feed metadata, live poller snapshot, portal links, and off-season Tenex hourly context. */
export async function buildWaitTimesPayload(
  store: CoreStore,
  mockStore: InMemoryWaitTimesStore,
  nowIso = new Date().toISOString(),
  loadOptional: typeof loadOptionalParquetTable<Record<string, unknown>> = loadOptionalParquetTable,
  loadLatestSnapshot: WaitTimesSnapshotLoader = async (now) => {
    const url = getWaitTimePollerLatestUrl();
    return url
      ? fetchLatestWaitTimesSnapshot(url, { nowIso: now, feeds: FEED_REGISTRY.feeds })
      : STANDBY_WAIT_TIMES_SNAPSHOT;
  },
): Promise<WaitTimesPayload> {
  const rawSnapshot = await loadLatestSnapshot(nowIso).catch(() => STANDBY_WAIT_TIMES_SNAPSHOT);
  const snapshot = parseLatestWaitTimesSnapshot(rawSnapshot, FEED_REGISTRY.feeds, nowIso);
  const liveActiveWindow: ElectionCalendarRow | null =
    snapshot.status === 'active'
      ? {
          election_id: snapshot.active_election_id,
          is_active: 1,
          window_start_utc: snapshot.polled_utc,
          window_end_utc: snapshot.polled_utc,
          notes: null,
          updated_utc: snapshot.polled_utc,
        }
      : null;
  const activeWindow = mockStore.getActiveWindow(nowIso) ?? liveActiveWindow;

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
    const liveFeed = snapshot.status === 'active' ? snapshot.feeds[f.feed_id] : undefined;
    const liveRows = snapshot.status === 'active' ? (snapshot.records[f.feed_id] ?? []) : [];
    const health = mockStore.feedHealth.get(f.feed_id);
    const lastStatus = liveFeed
      ? liveFeed.status
      : health?.last_error
        ? 'error'
        : health?.last_success_utc
          ? 'ok'
          : 'standby';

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
      lastSuccessUtc: liveFeed ? liveFeed.last_success_utc : (health?.last_success_utc ?? null),
      liveRecordCount: liveRows.length,
      liveSummary: summarizeLiveFeedRecords(waitMeasurementType, liveRows),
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
    liveSnapshot: {
      schemaVersion: snapshot.schema_version,
      status: snapshot.status,
      activeElectionId: snapshot.active_election_id,
      polledUtc: snapshot.polled_utc,
      feedsById: snapshot.feeds,
      recordsByFeedId: snapshot.records,
    },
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
