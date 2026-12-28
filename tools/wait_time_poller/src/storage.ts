/**
 * D1 and R2 persistence helpers for election-window checks, feed backoff health, and tick logging.
 * Pure Cloudflare D1/R2 adapter layer with type-only dependency on `./http`.
 */
import type { FeedPollOutcome, TriggerMode } from "./http";

export interface ActiveWindowRow {
  election_id: string;
  window_start_utc: string;
  window_end_utc: string;
}

export interface FeedHealthRow {
  feed_id: string;
  consecutive_failures: number;
  backoff_until_utc: string | null;
}

export async function checkActiveElectionWindow(
  db: D1Database,
  nowIso: string,
): Promise<ActiveWindowRow | null> {
  const row = await db
    .prepare(
      "SELECT election_id, window_start_utc, window_end_utc FROM election_calendar " +
        "WHERE is_active = 1 AND window_start_utc <= ?1 AND window_end_utc >= ?1 " +
        "ORDER BY window_start_utc DESC LIMIT 1",
    )
    .bind(nowIso)
    .first<ActiveWindowRow>();
  return row ?? null;
}

export async function loadFeedHealthMap(db: D1Database): Promise<Map<string, FeedHealthRow>> {
  const res = await db
    .prepare("SELECT feed_id, consecutive_failures, backoff_until_utc FROM feed_health")
    .all<FeedHealthRow>();
  const map = new Map<string, FeedHealthRow>();
  for (const row of res.results) {
    map.set(row.feed_id, row);
  }
  return map;
}

export function computeBackoffUntilUtc(now: Date, consecutiveFailures: number): string {
  // Exponential backoff: 5m, 10m, 20m, 40m, capped at 60m.
  const exponent = Math.max(0, Math.min(consecutiveFailures - 1, 4));
  const backoffMinutes = Math.min(60, 5 * 2 ** exponent);
  return new Date(now.getTime() + backoffMinutes * 60 * 1000).toISOString();
}

export async function persistFeedHealth(
  db: D1Database,
  outcomes: readonly FeedPollOutcome[],
  now: Date,
): Promise<void> {
  if (outcomes.length === 0) {
    return;
  }
  const nowIso = now.toISOString();
  const b5m = computeBackoffUntilUtc(now, 1);
  const b10m = computeBackoffUntilUtc(now, 2);
  const b20m = computeBackoffUntilUtc(now, 3);
  const b40m = computeBackoffUntilUtc(now, 4);
  const b60m = computeBackoffUntilUtc(now, 5);
  const statements = outcomes.map((out) => {
    if (out.ok) {
      return db
        .prepare(
          "INSERT INTO feed_health (" +
            "feed_id, county_fips_2022, state_abbr, last_attempt_utc, last_success_utc, " +
            "last_http_status, last_row_count, consecutive_failures, backoff_until_utc, last_error" +
            ") VALUES (?1, ?2, ?3, ?4, ?4, ?5, ?6, 0, NULL, NULL) " +
            "ON CONFLICT(feed_id) DO UPDATE SET " +
            "last_attempt_utc = excluded.last_attempt_utc, " +
            "last_success_utc = excluded.last_success_utc, " +
            "last_http_status = excluded.last_http_status, " +
            "last_row_count = excluded.last_row_count, " +
            "consecutive_failures = 0, " +
            "backoff_until_utc = NULL, " +
            "last_error = NULL",
        )
        .bind(
          out.feed_id,
          out.county_fips_2022,
          out.state_abbr,
          nowIso,
          out.http_status,
          out.row_count,
        );
    }
    return db
      .prepare(
        "INSERT INTO feed_health (" +
          "feed_id, county_fips_2022, state_abbr, last_attempt_utc, last_success_utc, " +
          "last_http_status, last_row_count, consecutive_failures, backoff_until_utc, last_error" +
          ") VALUES (?1, ?2, ?3, ?4, NULL, ?5, ?6, 1, ?8, ?7) " +
          "ON CONFLICT(feed_id) DO UPDATE SET " +
          "last_attempt_utc = excluded.last_attempt_utc, " +
          "last_http_status = excluded.last_http_status, " +
          "last_row_count = excluded.last_row_count, " +
          "consecutive_failures = feed_health.consecutive_failures + 1, " +
          "backoff_until_utc = CASE " +
          "WHEN feed_health.consecutive_failures + 1 <= 1 THEN ?8 " +
          "WHEN feed_health.consecutive_failures + 1 = 2 THEN ?9 " +
          "WHEN feed_health.consecutive_failures + 1 = 3 THEN ?10 " +
          "WHEN feed_health.consecutive_failures + 1 = 4 THEN ?11 " +
          "ELSE ?12 END, " +
          "last_error = excluded.last_error",
      )
      .bind(
        out.feed_id,
        out.county_fips_2022,
        out.state_abbr,
        nowIso,
        out.http_status,
        out.row_count,
        out.error,
        b5m,
        b10m,
        b20m,
        b40m,
        b60m,
      );
  });
  await db.batch(statements);
}

function parseNonNegativeIntMeta(raw: string | undefined, fallback: number): number {
  if (raw === undefined || !/^\d+$/.test(raw)) {
    return fallback;
  }
  const parsed = Number.parseInt(raw, 10);
  return Number.isSafeInteger(parsed) && parsed >= 0 ? parsed : fallback;
}

export async function reconcilePollTickFromR2Object(
  db: D1Database,
  r2Key: string,
  obj: R2Object,
  fallback: {
    electionId: string;
    polledUtc: string;
    triggerMode: TriggerMode;
  },
): Promise<boolean> {
  const meta = obj.customMetadata ?? {};
  const triggerMode: TriggerMode =
    meta.trigger_mode === "cron" || meta.trigger_mode === "manual_canary"
      ? meta.trigger_mode
      : fallback.triggerMode;
  const result = await db
    .prepare(
      "INSERT OR IGNORE INTO poll_ticks (" +
        "r2_key, election_id, polled_utc, feeds_attempted, feeds_succeeded, " +
        "feeds_failed, total_records, gzip_bytes, trigger_mode" +
        ") VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9)",
    )
    .bind(
      r2Key,
      meta.election_id || fallback.electionId,
      meta.polled_utc || fallback.polledUtc,
      parseNonNegativeIntMeta(meta.feeds_attempted, 0),
      parseNonNegativeIntMeta(meta.feeds_succeeded, 0),
      parseNonNegativeIntMeta(meta.feeds_failed, 0),
      parseNonNegativeIntMeta(meta.record_count, 0),
      obj.size,
      triggerMode,
    )
    .run();
  return (result.meta?.changes ?? 0) > 0;
}

export async function recordPollTick(
  db: D1Database,
  row: {
    r2Key: string;
    electionId: string;
    polledUtc: string;
    feedsAttempted: number;
    feedsSucceeded: number;
    feedsFailed: number;
    totalRecords: number;
    gzipBytes: number;
    triggerMode: TriggerMode;
  },
): Promise<void> {
  await db
    .prepare(
      "INSERT OR IGNORE INTO poll_ticks (" +
        "r2_key, election_id, polled_utc, feeds_attempted, feeds_succeeded, " +
        "feeds_failed, total_records, gzip_bytes, trigger_mode" +
        ") VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9)",
    )
    .bind(
      row.r2Key,
      row.electionId,
      row.polledUtc,
      row.feedsAttempted,
      row.feedsSucceeded,
      row.feedsFailed,
      row.totalRecords,
      row.gzipBytes,
      row.triggerMode,
    )
    .run();
}
