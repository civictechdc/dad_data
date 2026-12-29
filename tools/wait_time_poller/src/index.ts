import {
  type FeedConfig,
  type TenexDashboardKind,
  type TenexUrlContext,
  type WaitTimeRecord,
  buildTickR2Key,
  gzipUtf8,
  inferTenexDashboardKind,
  resolveElectionDateFromWindow,
  serializeAllowlistedNdjson,
} from "../../../site/src/normalize";
import {
  DEFAULT_FREE_TIER_MAX_SUBREQUESTS,
  DEFAULT_MAX_RESPONSE_BYTES,
  DEFAULT_PAID_TIER_MAX_SUBREQUESTS,
  DEFAULT_TIMEOUT_MS,
  FEED_REGISTRY,
  type FeedPollOutcome,
  MAX_CONCURRENCY_CAP,
  type SubrequestBudget,
  type TriggerMode,
  parsePositiveInt,
  pollSingleFeed,
  resolvePollTierMode,
  runWithConcurrencyLimit,
  timingSafeEqualStrings,
} from "./http";
import { type SnapshotBucket, latestResponse, updateLatest } from "./latest";
import {
  checkActiveElectionWindow,
  loadFeedHealthMap,
  persistFeedHealth,
  reconcilePollTickFromR2Object,
  recordPollTick,
} from "./storage";

export {
  DEFAULT_FREE_TIER_MAX_SUBREQUESTS,
  DEFAULT_PAID_TIER_MAX_SUBREQUESTS,
  PLACEHOLDER_D1_DATABASE_ID,
  USER_AGENT,
  VALID_POLL_TIER_MODES,
  assertDeployableWranglerConfig,
  pollSingleFeed,
  readJsonBounded,
  readTextBounded,
  resolveArcGisOrderByField,
  resolvePollTierMode,
  runWithConcurrencyLimit,
  timingSafeEqualStrings,
  type FeedPollOutcome,
  type PollTierMode,
  type SubrequestBudget,
  type TriggerMode,
} from "./http";

export interface PollTickResult {
  status: "completed" | "skipped_off_cycle" | "skipped_existing";
  trigger_mode: TriggerMode;
  election_id: string | null;
  polled_utc: string;
  r2_key: string | null;
  feeds_attempted: number;
  feeds_succeeded: number;
  feeds_failed: number;
  total_records: number;
  gzip_bytes: number;
  subrequests_used?: number;
  outcomes: Array<Omit<FeedPollOutcome, "records">>;
}

export interface PollTickOptions {
  triggerMode: TriggerMode;
  now?: Date;
  electionIdOverride?: string;
  feedsOverride?: readonly FeedConfig[];
  fetchFn?: typeof fetch;
  logger?: Pick<Console, "error">;
  timeoutMsOverride?: number;
  concurrencyOverride?: number;
  maxResponseBytesOverride?: number;
  maxSubrequestsOverride?: number;
  ignoreBackoff?: boolean;
  includeDisabledOffCycle?: boolean;
  tenexElectionDateOverride?: string;
  tenexDashboardKindOverride?: TenexDashboardKind;
}

interface PollEnv extends Omit<Env, "WAIT_TIMES_BUCKET"> {
  WAIT_TIMES_BUCKET: SnapshotBucket & Pick<R2Bucket, "head">;
}

export interface CanaryAuthEnv extends PollEnv {
  readonly MANUAL_CANARY_TOKEN?: string;
}

function safePathname(rawUrl: string): string {
  try {
    return new URL(rawUrl).pathname;
  } catch {
    return "<invalid-url>";
  }
}

function getConfiguredCanarySecret(env: CanaryAuthEnv): string | null {
  const secret = env.MANUAL_CANARY_TOKEN;
  return typeof secret === "string" && secret.trim().length > 0 ? secret.trim() : null;
}

export async function runPollTick(env: PollEnv, options: PollTickOptions): Promise<PollTickResult> {
  const now = options.now ?? new Date();
  const polledUtc = now.toISOString();
  const fetchFn = options.fetchFn ?? fetch;
  const tierMode = resolvePollTierMode(env.POLL_TIER_MODE);

  const activeWindow = await checkActiveElectionWindow(env.WAIT_TIMES_DB, polledUtc);
  let electionId: string | null = options.electionIdOverride ?? null;
  if (options.triggerMode === "cron") {
    if (!activeWindow) {
      console.log(
        JSON.stringify({
          event: "poll_tick_skipped_off_cycle",
          polled_utc: polledUtc,
          trigger_mode: options.triggerMode,
        }),
      );
      return {
        status: "skipped_off_cycle",
        trigger_mode: options.triggerMode,
        election_id: null,
        polled_utc: polledUtc,
        r2_key: null,
        feeds_attempted: 0,
        feeds_succeeded: 0,
        feeds_failed: 0,
        total_records: 0,
        gzip_bytes: 0,
        outcomes: [],
      };
    }
    electionId = activeWindow.election_id;
  } else {
    electionId =
      electionId || activeWindow?.election_id || env.DEFAULT_ELECTION_ID || "staging_canary";
  }

  const resolvedElectionDate =
    options.tenexElectionDateOverride ??
    resolveElectionDateFromWindow(
      activeWindow?.election_id ?? electionId,
      activeWindow?.window_end_utc ?? null,
    );
  const resolvedDashboardKind: TenexDashboardKind =
    options.tenexDashboardKindOverride ?? inferTenexDashboardKind(polledUtc, resolvedElectionDate);
  const tenexUrlContext: TenexUrlContext = {
    electionDate: resolvedElectionDate,
    dashboardKind: resolvedDashboardKind,
  };

  const r2Key = buildTickR2Key(electionId, now);
  const bucket = env.WAIT_TIMES_BUCKET;
  const existingObj = await bucket.head(r2Key);
  if (existingObj !== null) {
    const reconciled = await reconcilePollTickFromR2Object(env.WAIT_TIMES_DB, r2Key, existingObj, {
      electionId,
      polledUtc,
      triggerMode: options.triggerMode,
    });
    console.log(
      JSON.stringify({
        event: "poll_tick_skipped_existing_r2_key",
        election_id: electionId,
        r2_key: r2Key,
        polled_utc: polledUtc,
        poll_tick_reconciled: reconciled,
      }),
    );
    return {
      status: "skipped_existing",
      trigger_mode: options.triggerMode,
      election_id: electionId,
      polled_utc: polledUtc,
      r2_key: r2Key,
      feeds_attempted: 0,
      feeds_succeeded: 0,
      feeds_failed: 0,
      total_records: 0,
      gzip_bytes: existingObj.size,
      outcomes: [],
    };
  }

  const candidateFeeds = options.feedsOverride ?? FEED_REGISTRY.feeds;
  const scopedFeeds =
    tierMode === "free_staging_canary"
      ? candidateFeeds.slice(0, FEED_REGISTRY.max_free_tier_feeds)
      : candidateFeeds;

  // Enforce poll_schedule === "disabled_off_cycle": skip off-cycle feeds unless an active D1
  // election_calendar window is open or an explicit manual override is requested.
  const isActiveElectionWindow = activeWindow !== null;
  const scheduleEligibleFeeds =
    isActiveElectionWindow || options.includeDisabledOffCycle === true
      ? scopedFeeds
      : scopedFeeds.filter((feed) => feed.poll_schedule !== "disabled_off_cycle");

  const priorHealth = await loadFeedHealthMap(env.WAIT_TIMES_DB);
  const activeFeeds = options.ignoreBackoff
    ? scheduleEligibleFeeds
    : scheduleEligibleFeeds.filter((feed) => {
        const health = priorHealth.get(feed.feed_id);
        if (!health?.backoff_until_utc) {
          return true;
        }
        return health.backoff_until_utc <= polledUtc;
      });

  const concurrency =
    options.concurrencyOverride ??
    parsePositiveInt(env.POLL_CONCURRENCY, MAX_CONCURRENCY_CAP, 1, MAX_CONCURRENCY_CAP);
  const timeoutMs =
    options.timeoutMsOverride ??
    parsePositiveInt(env.FEED_TIMEOUT_MS, DEFAULT_TIMEOUT_MS, 50, 30000);
  const maxResponseBytes =
    options.maxResponseBytesOverride ??
    parsePositiveInt(
      env.MAX_FEED_RESPONSE_BYTES,
      DEFAULT_MAX_RESPONSE_BYTES,
      1024,
      16 * 1024 * 1024,
    );

  const maxSubrequests =
    options.maxSubrequestsOverride ??
    (tierMode === "free_staging_canary"
      ? DEFAULT_FREE_TIER_MAX_SUBREQUESTS
      : DEFAULT_PAID_TIER_MAX_SUBREQUESTS);
  const subrequestBudget: SubrequestBudget = {
    max: Math.max(1, maxSubrequests),
    used: 0,
  };

  const outcomes = await runWithConcurrencyLimit(
    activeFeeds,
    Math.min(concurrency, MAX_CONCURRENCY_CAP),
    (feed) =>
      pollSingleFeed(
        feed,
        polledUtc,
        timeoutMs,
        maxResponseBytes,
        fetchFn,
        tenexUrlContext,
        subrequestBudget,
      ),
  );

  const allRecords: WaitTimeRecord[] = [];
  let feedsSucceeded = 0;
  let feedsFailed = 0;
  for (const out of outcomes) {
    if (out.ok) {
      feedsSucceeded += 1;
      allRecords.push(...out.records);
    } else {
      feedsFailed += 1;
    }
  }

  const ndjson = serializeAllowlistedNdjson(allRecords);
  const gzipped = await gzipUtf8(ndjson);

  // Immutable per-tick write: guard against race overwrite via conditional etagDoesNotMatch.
  const putResult = await bucket.put(r2Key, gzipped, {
    onlyIf: { etagDoesNotMatch: "*" },
    httpMetadata: {
      contentType: "application/x-ndjson",
      contentEncoding: "gzip",
    },
    customMetadata: {
      election_id: electionId,
      polled_utc: polledUtc,
      record_count: String(allRecords.length),
      feeds_attempted: String(outcomes.length),
      feeds_succeeded: String(feedsSucceeded),
      feeds_failed: String(feedsFailed),
      trigger_mode: options.triggerMode,
      pii_allowlist_version: "2",
    },
  });

  if (putResult === null) {
    const winningObj = await bucket.head(r2Key);
    const reconciled =
      winningObj !== null
        ? await reconcilePollTickFromR2Object(env.WAIT_TIMES_DB, r2Key, winningObj, {
            electionId,
            polledUtc,
            triggerMode: options.triggerMode,
          })
        : false;
    console.log(
      JSON.stringify({
        event: "poll_tick_r2_conditional_skip",
        election_id: electionId,
        r2_key: r2Key,
        polled_utc: polledUtc,
        poll_tick_reconciled: reconciled,
      }),
    );
    return {
      status: "skipped_existing",
      trigger_mode: options.triggerMode,
      election_id: electionId,
      polled_utc: polledUtc,
      r2_key: r2Key,
      feeds_attempted: outcomes.length,
      feeds_succeeded: feedsSucceeded,
      feeds_failed: feedsFailed,
      total_records: allRecords.length,
      gzip_bytes: winningObj?.size ?? gzipped.byteLength,
      outcomes: outcomes.map(({ records: _drop, ...summary }) => summary),
    };
  }

  function logFailure(event: string, error: unknown): void {
    const message = error instanceof Error ? error.message : String(error);
    (options.logger ?? console).error(
      JSON.stringify({ event, election_id: electionId, r2_key: r2Key, error: message }),
    );
  }
  try {
    await persistFeedHealth(env.WAIT_TIMES_DB, outcomes, now);
  } catch (error) {
    logFailure("persist_feed_health_error", error);
  }
  await recordPollTick(env.WAIT_TIMES_DB, {
    r2Key,
    electionId,
    polledUtc,
    feedsAttempted: outcomes.length,
    feedsSucceeded,
    feedsFailed,
    totalRecords: allRecords.length,
    gzipBytes: gzipped.byteLength,
    triggerMode: options.triggerMode,
  });

  try {
    await updateLatest(bucket, activeWindow, electionId, polledUtc, candidateFeeds, outcomes);
  } catch (error) {
    logFailure("update_latest_error", error);
  }

  const tickSummary = {
    election_id: electionId,
    polled_utc: polledUtc,
    r2_key: r2Key,
    feeds_attempted: outcomes.length,
    feeds_succeeded: feedsSucceeded,
    feeds_failed: feedsFailed,
    total_records: allRecords.length,
    gzip_bytes: gzipped.byteLength,
    subrequests_used: subrequestBudget.used,
  };
  console.log(JSON.stringify({ event: "poll_tick_completed", ...tickSummary }));
  return {
    status: "completed",
    trigger_mode: options.triggerMode,
    ...tickSummary,
    outcomes: outcomes.map(({ records: _drop, ...summary }) => summary),
  };
}

export async function handleFetchRequest(
  request: Request,
  env: CanaryAuthEnv,
  _ctx: ExecutionContext,
  options?: Pick<PollTickOptions, "fetchFn" | "feedsOverride" | "now">,
): Promise<Response> {
  try {
    const url = new URL(request.url);
    if (request.method === "GET" && url.pathname === "/latest") {
      const feeds = options?.feedsOverride ?? FEED_REGISTRY.feeds;
      return latestResponse(env, options?.now ?? new Date(), feeds);
    }
    if (request.method === "GET" && url.pathname === "/health") {
      const nowIso = (options?.now ?? new Date()).toISOString();
      const effectiveTierMode = resolvePollTierMode(env.POLL_TIER_MODE);
      const activeWindow = await checkActiveElectionWindow(env.WAIT_TIMES_DB, nowIso);
      const tenexFeedCount = FEED_REGISTRY.feeds.filter(
        (f) => f.adapter === "tenex_mapbox_html",
      ).length;
      return Response.json({
        status: "ok",
        tier_mode: effectiveTierMode,
        feed_count: FEED_REGISTRY.feeds.length,
        arcgis_feed_count: FEED_REGISTRY.feeds.length - tenexFeedCount,
        tenex_feed_count: tenexFeedCount,
        active_election_id: activeWindow?.election_id ?? null,
        checked_utc: nowIso,
      });
    }

    if (request.method === "POST" && url.pathname === "/canary") {
      // Fail closed whenever MANUAL_CANARY_TOKEN secret is not provisioned.
      const configuredSecret = getConfiguredCanarySecret(env);
      if (configuredSecret === null) {
        return Response.json(
          { error: "Manual canary endpoint disabled: MANUAL_CANARY_TOKEN secret not configured" },
          { status: 503 },
        );
      }
      const authHeader = request.headers.get("Authorization") ?? "";
      const token = authHeader.startsWith("Bearer ") ? authHeader.slice(7).trim() : "";
      const authorized = token.length > 0 && (await timingSafeEqualStrings(token, configuredSecret));
      if (!authorized) {
        return Response.json({ error: "Unauthorized" }, { status: 401 });
      }
      const electionIdParam = url.searchParams.get("election_id") ?? undefined;
      const result = await runPollTick(env, {
        triggerMode: "manual_canary",
        electionIdOverride: electionIdParam,
        ignoreBackoff: true,
        now: options?.now,
        fetchFn: options?.fetchFn,
        feedsOverride: options?.feedsOverride,
      });
      return Response.json(result, { status: result.status === "skipped_existing" ? 409 : 200 });
    }

    return Response.json({ error: "Not found" }, { status: 404 });
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error);
    console.error(
      JSON.stringify({
        event: "http_handler_error",
        path: safePathname(request.url),
        error: message,
      }),
    );
    return Response.json({ error: "Internal server error" }, { status: 500 });
  }
}

export default {
  async fetch(request: Request, env: Env, ctx: ExecutionContext): Promise<Response> {
    return handleFetchRequest(request, env, ctx);
  },

  async scheduled(controller: ScheduledController, env: Env, _ctx: ExecutionContext): Promise<void> {
    try {
      await runPollTick(env, {
        triggerMode: "cron",
        now: new Date(controller.scheduledTime),
      });
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      console.error(
        JSON.stringify({
          event: "scheduled_handler_error",
          cron: controller.cron,
          error: message,
        }),
      );
      throw error;
    }
  },
} satisfies ExportedHandler<Env>;
