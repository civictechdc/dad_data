// Build and serve the public R2 snapshot. Treat stored JSON as untrusted at every read.
import {
  type FeedConfig,
  type WaitTimeRecord,
  parseCoordinates,
  parsePeopleInLine,
  parseSourceEditUtc,
  parseWaitMinutes,
  projectTelemetry,
} from "../../../site/src/normalize";
import { isPublicSiteId, stripContactDetails } from "../../../site/src/tenex-text";
import type { FeedPollOutcome } from "./http";
import { type ActiveWindowRow, checkActiveElectionWindow } from "./storage";

const KEY = "latest.json";
const VERSION = 1;
// Bound the full JSON read before parsing or copying untrusted rows.
const MAX_SNAPSHOT_BYTES = 16 * 1024 * 1024;
const STANDBY = {
  schema_version: VERSION,
  status: "standby",
  active_election_id: null,
  polled_utc: null,
  feeds: {},
  records: {},
} as const;

type SnapshotObject = Pick<R2ObjectBody, "size" | "body" | "json" | "etag" | "customMetadata">;

export interface SnapshotBucket {
  get(key: string): Promise<SnapshotObject | null>;
  put(
    key: string,
    body: string | Uint8Array,
    options: R2PutOptions & { onlyIf: R2Conditional },
  ): Promise<R2Object | null>;
}

type PublicFeed = Pick<
  FeedConfig,
  "feed_id" | "county_fips_2022" | "state_abbr" | "wait_measurement_type"
> & {
  status: "ok" | "error" | "standby";
  record_count: number;
  last_success_utc: string | null;
};

interface ActiveSnapshot {
  schema_version: typeof VERSION;
  status: "active";
  active_election_id: string;
  polled_utc: string;
  feeds: Record<string, PublicFeed>;
  records: Record<string, WaitTimeRecord[]>;
}

function activeSnapshot(window: ActiveWindowRow, polledUtc: string): ActiveSnapshot {
  return {
    schema_version: VERSION,
    status: "active",
    active_election_id: window.election_id,
    polled_utc: polledUtc,
    feeds: {},
    records: {},
  };
}

function addFeed(
  snapshot: ActiveSnapshot,
  feed: FeedConfig,
  status: PublicFeed["status"],
  successUtc: string | null,
  rows: WaitTimeRecord[],
): void {
  const { feed_id, county_fips_2022, state_abbr, wait_measurement_type } = feed;
  snapshot.feeds[feed_id] = {
    feed_id,
    county_fips_2022,
    state_abbr,
    wait_measurement_type,
    status,
    record_count: rows.length,
    last_success_utc: successUtc,
  };
  snapshot.records[feed_id] = rows;
}

function isObject(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function isUtc(value: unknown): value is string {
  if (typeof value !== "string" || value.length !== 24) return false;
  const time = Date.parse(value);
  return Number.isFinite(time) && new Date(time).toISOString() === value;
}

function publicText(value: unknown): boolean {
  return value === null || (typeof value === "string" && stripContactDetails(value) === value);
}

function validRow(
  row: unknown,
  feed: FeedConfig,
  successUtc: string | null,
): row is WaitTimeRecord {
  if (!isObject(row) || successUtc === null || row.polled_utc !== successUtc) return false;
  const { lat, lon } = parseCoordinates({ x: row.lon, y: row.lat });
  return (
    typeof row.site_id === "string" &&
    row.site_id.startsWith(feed.feed_id + ":") &&
    isPublicSiteId(row.site_id) &&
    publicText(row.facility_name) &&
    row.county_fips_2022 === feed.county_fips_2022 &&
    row.state_abbr === feed.state_abbr &&
    row.wait_measurement_type === feed.wait_measurement_type &&
    row.lat === lat &&
    row.lon === lon &&
    row.wait_minutes === parseWaitMinutes(row.wait_minutes) &&
    row.people_in_line === parsePeopleInLine(row.people_in_line) &&
    publicText(row.wait_category) &&
    publicText(row.site_status) &&
    row.source_edit_utc === parseSourceEditUtc(row.source_edit_utc)
  );
}

function projectRows(
  value: unknown,
  feed: FeedConfig,
  successUtc: string | null,
): WaitTimeRecord[] | null {
  if (!Array.isArray(value)) return null;
  const rows: WaitTimeRecord[] = [];
  for (const row of value) {
    if (!validRow(row, feed, successUtc)) return null;
    rows.push(projectTelemetry(row));
  }
  return rows;
}

function parseSnapshot(
  data: unknown,
  window: ActiveWindowRow,
  feeds: readonly FeedConfig[],
): ActiveSnapshot | null {
  if (
    !isObject(data) ||
    data.schema_version !== VERSION ||
    data.status !== "active" ||
    data.active_election_id !== window.election_id ||
    !isUtc(data.polled_utc) ||
    data.polled_utc < window.window_start_utc ||
    data.polled_utc > window.window_end_utc ||
    !isObject(data.feeds) ||
    !isObject(data.records)
  ) {
    return null;
  }

  const ids = Object.keys(data.feeds);
  if (!ids.length || ids.length !== Object.keys(data.records).length) return null;
  const registry = new Map(feeds.map((feed) => [feed.feed_id, feed]));
  const snapshot = activeSnapshot(window, data.polled_utc);
  for (const id of ids) {
    const feed = registry.get(id);
    const info = data.feeds[id];
    if (
      !feed ||
      !isObject(info) ||
      info.feed_id !== id ||
      info.county_fips_2022 !== feed.county_fips_2022 ||
      info.state_abbr !== feed.state_abbr ||
      info.wait_measurement_type !== feed.wait_measurement_type
    ) {
      return null;
    }

    const { status, last_success_utc: success } = info;
    if (status !== "ok" && status !== "error" && status !== "standby") return null;
    if (
      success !== null &&
      (!isUtc(success) || success < window.window_start_utc || success > data.polled_utc)
    ) {
      return null;
    }
    if (status === "ok" && success !== data.polled_utc) return null;
    const rows = projectRows(data.records[id], feed, success);
    if (!rows || info.record_count !== rows.length) return null;
    addFeed(snapshot, feed, status, success, rows);
  }
  return snapshot;
}

async function readSnapshot(
  object: SnapshotObject | null,
  window: ActiveWindowRow | null,
  feeds: readonly FeedConfig[],
): Promise<ActiveSnapshot | null> {
  if (!object) return null;
  if (!window || object.size > MAX_SNAPSHOT_BYTES) {
    await object.body.cancel();
    return null;
  }
  try {
    return parseSnapshot(await object.json<unknown>(), window, feeds);
  } catch (error) {
    if (error instanceof SyntaxError) return null;
    throw error;
  }
}

function buildSnapshot(
  window: ActiveWindowRow,
  polledUtc: string,
  feeds: readonly FeedConfig[],
  outcomes: readonly FeedPollOutcome[],
  previous: ActiveSnapshot | null,
): ActiveSnapshot {
  const snapshot = activeSnapshot(window, polledUtc);
  const byId = new Map(outcomes.map((outcome) => [outcome.feed_id, outcome]));
  for (const feed of feeds) {
    const id = feed.feed_id;
    const outcome = byId.get(id);
    const rows = outcome?.ok ? projectRows(outcome.records, feed, polledUtc) : null;
    if (rows) {
      addFeed(snapshot, feed, "ok", polledUtc, rows);
    } else {
      // Retain verified rows through refusals and backoff, never through a valid empty result.
      addFeed(
        snapshot,
        feed,
        outcome ? "error" : "standby",
        previous?.feeds[id]?.last_success_utc ?? null,
        previous?.records[id] ?? [],
      );
    }
  }
  return snapshot;
}

export async function updateLatest(
  bucket: SnapshotBucket,
  window: ActiveWindowRow | null,
  electionId: string,
  polledUtc: string,
  feeds: readonly FeedConfig[],
  outcomes: readonly FeedPollOutcome[],
): Promise<void> {
  // A manual canary for another election must not replace the active election.
  if (window && electionId !== window.election_id) return;
  for (let attempt = 0; attempt < 3; attempt++) {
    const current = await bucket.get(KEY);
    const previous = await readSnapshot(current, window, feeds);
    const lastPoll = previous?.polled_utc ?? current?.customMetadata?.polled_utc;
    if (isUtc(lastPoll) && lastPoll >= polledUtc) return;
    const snapshot = window ? buildSnapshot(window, polledUtc, feeds, outcomes, previous) : STANDBY;
    const written = await bucket.put(KEY, JSON.stringify(snapshot), {
      onlyIf: current ? { etagMatches: current.etag } : { etagDoesNotMatch: "*" },
      httpMetadata: { contentType: "application/json" },
      customMetadata: { polled_utc: polledUtc },
    });
    if (written) return;
    // A concurrent poll won. Recheck its timestamp and last successful feeds before retrying.
  }
  throw new Error("Concurrent polls prevented the latest snapshot update.");
}

export async function latestResponse(
  env: { WAIT_TIMES_DB: D1Database; WAIT_TIMES_BUCKET: Pick<SnapshotBucket, "get"> },
  now: Date,
  feeds: readonly FeedConfig[],
): Promise<Response> {
  const nowIso = now.toISOString();
  try {
    const window = await checkActiveElectionWindow(env.WAIT_TIMES_DB, nowIso);
    if (window) {
      const snapshot = await readSnapshot(await env.WAIT_TIMES_BUCKET.get(KEY), window, feeds);
      if (snapshot && snapshot.polled_utc <= nowIso) {
        return Response.json(snapshot, { headers: { "Cache-Control": "public, max-age=60" } });
      }
    }
  } catch {
    console.error(JSON.stringify({ event: "latest_read_error" }));
  }
  return Response.json(STANDBY, { headers: { "Cache-Control": "no-cache" } });
}
