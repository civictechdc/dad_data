/**
 * Bounded HTTP readers, concurrency throttling, config/tier validation, and single-feed pollers.
 * Depends only on Web/Workers standard APIs and `site/src/normalize` + `site/src/data/feeds.json`.
 */
import rawRegistry from "../../../site/src/data/feeds.json";
import {
  type ArcGisFeature,
  type FeedConfig,
  type FeedRegistry,
  type TenexUrlContext,
  type WaitTimeRecord,
  assertSafeOutFields,
  isEmptyShellRecord,
  normalizeFeature,
  parseTenexDashboardHtml,
  resolveFeedUrl,
} from "../../../site/src/normalize";

export const FEED_REGISTRY: FeedRegistry = rawRegistry as FeedRegistry;
export const USER_AGENT = "dad-data-wait-time-poller/0.1 (+https://github.com/civictechdc/dad_data)";
export const MAX_CONCURRENCY_CAP = 10;
export const DEFAULT_TIMEOUT_MS = 5000;
export const DEFAULT_MAX_RESPONSE_BYTES = 4 * 1024 * 1024;
const MAX_ARCGIS_PAGES = 5;
const PAGE_SIZE = 1000;
export const DEFAULT_FREE_TIER_MAX_SUBREQUESTS = 40;
export const DEFAULT_PAID_TIER_MAX_SUBREQUESTS = 1000;
export const PLACEHOLDER_D1_DATABASE_ID = "00000000-0000-0000-0000-000000000000";
const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export interface SubrequestBudget {
  readonly max: number;
  used: number;
}

export type TriggerMode = "cron" | "manual_canary";

export const VALID_POLL_TIER_MODES = ["free_staging_canary", "paid_election_window"] as const;
export type PollTierMode = (typeof VALID_POLL_TIER_MODES)[number];

export interface FeedPollOutcome {
  feed_id: string;
  county_fips_2022: string;
  state_abbr: string;
  ok: boolean;
  truncated: boolean;
  http_status: number | null;
  row_count: number;
  empty_shell_dropped: number;
  latency_ms: number;
  error: string | null;
  records: WaitTimeRecord[];
}

interface ArcGisQueryResponse {
  features?: ArcGisFeature[];
  exceededTransferLimit?: boolean;
  error?: { code?: number; message?: string };
}

interface BoundedJsonResult<T> {
  data: T;
  bytesRead: number;
}

interface BoundedTextResult {
  text: string;
  bytesRead: number;
}

export function resolveArcGisOrderByField(feed: FeedConfig): string {
  const oid = feed.out_fields.find((f) => /^(?:objectid|oid|fid|globalid)$/i.test(f.trim()));
  if (oid) {
    return oid.trim();
  }
  const siteId = feed.field_map.site_id.find((f) => f.trim().length > 0);
  if (siteId) {
    return siteId.trim();
  }
  return feed.out_fields[0]!.trim();
}

function stripJsoncComments(raw: string): string {
  let out = "";
  let inString = false;
  let escaped = false;
  let i = 0;
  while (i < raw.length) {
    const ch = raw[i]!;
    const next = raw[i + 1];
    if (inString) {
      out += ch;
      if (escaped) {
        escaped = false;
      } else if (ch === "\\") {
        escaped = true;
      } else if (ch === '"') {
        inString = false;
      }
      i += 1;
      continue;
    }
    if (ch === '"') {
      inString = true;
      out += ch;
      i += 1;
      continue;
    }
    if (ch === "/" && next === "/") {
      i += 2;
      while (i < raw.length && raw[i] !== "\n") {
        i += 1;
      }
      continue;
    }
    if (ch === "/" && next === "*") {
      i += 2;
      while (i < raw.length && !(raw[i] === "*" && raw[i + 1] === "/")) {
        i += 1;
      }
      i += 2;
      continue;
    }
    out += ch;
    i += 1;
  }
  return out;
}

export function assertDeployableWranglerConfig(wranglerJsoncText: string): void {
  const parsed = JSON.parse(stripJsoncComments(wranglerJsoncText)) as {
    d1_databases?: Array<{ binding?: string; database_id?: string }>;
  };
  const dbs = parsed.d1_databases ?? [];
  if (dbs.length === 0) {
    throw new Error("wrangler.jsonc missing d1_databases configuration.");
  }
  for (const db of dbs) {
    const id = typeof db.database_id === "string" ? db.database_id.trim() : "";
    if (!id || id === PLACEHOLDER_D1_DATABASE_ID || !UUID_RE.test(id)) {
      throw new Error(
        `wrangler.jsonc D1 binding ${db.binding ?? "<unknown>"} uses placeholder or invalid ` +
          `database_id (${JSON.stringify(id)}); provision a real Cloudflare D1 UUID before deploy.`,
      );
    }
  }
}

export function resolvePollTierMode(rawTierMode: string | undefined): PollTierMode {
  const effective =
    rawTierMode === undefined || rawTierMode === ""
      ? FEED_REGISTRY.tier_mode_default
      : rawTierMode;
  if (effective === "free_staging_canary" || effective === "paid_election_window") {
    return effective;
  }
  throw new Error(
    `Invalid POLL_TIER_MODE: ${JSON.stringify(effective)}. ` +
      `Expected one of: ${VALID_POLL_TIER_MODES.join(", ")}.`,
  );
}

export function parsePositiveInt(
  raw: string | undefined,
  fallback: number,
  minVal: number,
  maxVal: number,
): number {
  if (!raw) {
    return fallback;
  }
  const parsed = Number.parseInt(raw, 10);
  if (!Number.isFinite(parsed) || parsed < minVal) {
    return fallback;
  }
  return Math.min(parsed, maxVal);
}

export async function timingSafeEqualStrings(provided: string, expected: string): Promise<boolean> {
  const encoder = new TextEncoder();
  const [providedHash, expectedHash] = await Promise.all([
    crypto.subtle.digest("SHA-256", encoder.encode(provided)),
    crypto.subtle.digest("SHA-256", encoder.encode(expected)),
  ]);
  return crypto.subtle.timingSafeEqual(providedHash, expectedHash);
}

export async function readTextBounded(
  response: Response,
  maxRemainingBytes: number,
  deadlineMs?: number,
): Promise<BoundedTextResult> {
  if (!response.body) {
    throw new Error("Upstream response had an empty body stream.");
  }
  const reader = response.body.getReader();
  const chunks: Uint8Array[] = [];
  let totalBytes = 0;

  try {
    while (true) {
      let readResult: ReadableStreamReadResult<Uint8Array>;
      if (deadlineMs !== undefined) {
        const remainingMs = deadlineMs - Date.now();
        if (remainingMs <= 0) {
          await reader.cancel("Feed deadline exceeded").catch(() => {});
          throw new DOMException(
            "Feed-level timeout deadline exceeded during body read",
            "TimeoutError",
          );
        }
        let timerId: ReturnType<typeof setTimeout> | undefined;
        let timedOut = false;
        const readPromise = reader.read();
        const timeoutPromise = new Promise<never>((_resolve, reject) => {
          timerId = setTimeout(() => {
            timedOut = true;
            reject(
              new DOMException(
                "Feed-level timeout deadline exceeded during body read",
                "TimeoutError",
              ),
            );
          }, remainingMs);
        });
        try {
          readResult = await Promise.race([readPromise, timeoutPromise]);
        } catch (err) {
          if (timedOut) {
            readPromise.catch(() => {});
            await reader.cancel("Feed deadline exceeded").catch(() => {});
          }
          throw err;
        } finally {
          if (timerId !== undefined) {
            clearTimeout(timerId);
          }
        }
      } else {
        readResult = await reader.read();
      }

      const { done, value } = readResult;
      if (done) {
        break;
      }
      if (!value) {
        continue;
      }
      totalBytes += value.byteLength;
      if (totalBytes > maxRemainingBytes) {
        await reader.cancel("Response exceeded bounded byte limit").catch(() => {});
        throw new Error(
          `Upstream payload exceeded maxResponseBytes (${maxRemainingBytes} bytes remaining).`,
        );
      }
      chunks.push(value);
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
  const text = new TextDecoder("utf-8").decode(combined);
  return {
    text,
    bytesRead: totalBytes,
  };
}

export async function readJsonBounded<T>(
  response: Response,
  maxRemainingBytes: number,
  deadlineMs?: number,
): Promise<BoundedJsonResult<T>> {
  const { text, bytesRead } = await readTextBounded(response, maxRemainingBytes, deadlineMs);
  return {
    data: JSON.parse(text) as T,
    bytesRead,
  };
}

export async function runWithConcurrencyLimit<TItem, TResult>(
  items: readonly TItem[],
  concurrency: number,
  worker: (item: TItem) => Promise<TResult>,
): Promise<TResult[]> {
  const limit = Math.max(1, Math.min(concurrency, items.length || 1));
  const results: TResult[] = new Array(items.length);
  let nextIndex = 0;

  async function consume(): Promise<void> {
    while (true) {
      const current = nextIndex;
      if (current >= items.length) {
        return;
      }
      nextIndex += 1;
      results[current] = await worker(items[current]!);
    }
  }

  const workers: Promise<void>[] = [];
  for (let i = 0; i < limit; i++) {
    workers.push(consume());
  }
  await Promise.all(workers);
  return results;
}

export async function pollSingleFeed(
  feed: FeedConfig,
  polledUtc: string,
  timeoutMs: number,
  maxResponseBytes: number,
  fetchFn: typeof fetch,
  tenexUrlContext?: TenexUrlContext,
  subrequestBudget?: SubrequestBudget,
): Promise<FeedPollOutcome> {
  const startedAt = Date.now();
  const deadlineMs = startedAt + timeoutMs;
  let lastStatus: number | null = null;
  let cumulativeBytes = 0;
  let truncated = false;

  function consumeSubrequest(): void {
    if (!subrequestBudget) {
      return;
    }
    if (subrequestBudget.used >= subrequestBudget.max) {
      truncated = true;
      throw new Error(
        `Tick subrequest budget exhausted (${subrequestBudget.max} max outbound subrequests).`,
      );
    }
    subrequestBudget.used += 1;
  }

  try {
    assertSafeOutFields(feed.feed_id, feed.out_fields);
    if (feed.adapter === "tenex_mapbox_html") {
      const remainingMs = deadlineMs - Date.now();
      if (remainingMs <= 0) {
        throw new DOMException("Feed-level timeout deadline exceeded", "TimeoutError");
      }
      consumeSubrequest();
      const targetUrl = resolveFeedUrl(feed, tenexUrlContext);
      const response = await fetchFn(targetUrl, {
        method: "GET",
        headers: {
          "User-Agent": USER_AGENT,
          Accept: "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
        },
        signal: AbortSignal.timeout(remainingMs),
      });
      lastStatus = response.status;
      if (!response.ok) {
        await response.body?.cancel().catch(() => {});
        throw new Error(`HTTP ${response.status} from ${feed.feed_id}`);
      }
      const { text: htmlText } = await readTextBounded(response, maxResponseBytes, deadlineMs);
      const parsed = parseTenexDashboardHtml(htmlText, feed, polledUtc);
      const records: WaitTimeRecord[] = [];
      let emptyShellDropped = 0;
      for (const rec of parsed) {
        if (isEmptyShellRecord(rec)) {
          emptyShellDropped += 1;
          continue;
        }
        records.push(rec);
      }
      return {
        feed_id: feed.feed_id,
        county_fips_2022: feed.county_fips_2022,
        state_abbr: feed.state_abbr,
        ok: true,
        truncated: false,
        http_status: lastStatus,
        row_count: records.length,
        empty_shell_dropped: emptyShellDropped,
        latency_ms: Date.now() - startedAt,
        error: null,
        records,
      };
    }

    const baseQueryUrl = feed.layer_url.replace(/\/+$/, "").endsWith("/query")
      ? feed.layer_url.replace(/\/+$/, "")
      : `${feed.layer_url.replace(/\/+$/, "")}/query`;
    const orderByField = resolveArcGisOrderByField(feed);

    const allFeatures: ArcGisFeature[] = [];
    let resultOffset = 0;

    for (let page = 0; page < MAX_ARCGIS_PAGES; page++) {
      const remainingMs = deadlineMs - Date.now();
      if (remainingMs <= 0) {
        throw new DOMException("Feed-level timeout deadline exceeded across pages", "TimeoutError");
      }
      const remainingBytes = maxResponseBytes - cumulativeBytes;
      if (remainingBytes <= 0) {
        throw new Error(
          `Cumulative feed payload exceeded maxResponseBytes (${maxResponseBytes} bytes).`,
        );
      }

      consumeSubrequest();
      const url = new URL(baseQueryUrl);
      url.searchParams.set("where", feed.where || "1=1");
      url.searchParams.set("outFields", feed.out_fields.join(","));
      url.searchParams.set("orderByFields", `${orderByField} ASC`);
      url.searchParams.set("outSR", "4326");
      url.searchParams.set("f", "json");
      url.searchParams.set("resultRecordCount", String(PAGE_SIZE));
      url.searchParams.set("resultOffset", String(resultOffset));

      const response = await fetchFn(url.toString(), {
        method: "GET",
        headers: {
          "User-Agent": USER_AGENT,
          Accept: "application/json",
        },
        signal: AbortSignal.timeout(remainingMs),
      });
      lastStatus = response.status;

      if (!response.ok) {
        await response.body?.cancel().catch(() => {});
        throw new Error(`HTTP ${response.status} from ${feed.feed_id}`);
      }

      const { data: payload, bytesRead } = await readJsonBounded<ArcGisQueryResponse>(
        response,
        remainingBytes,
        deadlineMs,
      );
      cumulativeBytes += bytesRead;

      if (payload.error) {
        throw new Error(
          `ArcGIS error (${payload.error.code ?? "unknown"}): ${payload.error.message ?? "unknown"}`,
        );
      }

      const batch = Array.isArray(payload.features) ? payload.features : [];
      allFeatures.push(...batch);
      if (!batch.length || payload.exceededTransferLimit !== true) {
        break;
      }
      if (page === MAX_ARCGIS_PAGES - 1) {
        truncated = true;
        throw new Error(
          `ArcGIS feed ${feed.feed_id} truncated: exceededTransferLimit remained true after ${MAX_ARCGIS_PAGES} pages (${allFeatures.length} features fetched).`,
        );
      }
      resultOffset += batch.length;
    }

    const normalized = allFeatures.map((feat, idx) => normalizeFeature(feat, feed, polledUtc, idx));
    const records: WaitTimeRecord[] = [];
    let emptyShellDropped = 0;
    for (const rec of normalized) {
      if (isEmptyShellRecord(rec)) {
        emptyShellDropped += 1;
        continue;
      }
      records.push(rec);
    }

    return {
      feed_id: feed.feed_id,
      county_fips_2022: feed.county_fips_2022,
      state_abbr: feed.state_abbr,
      ok: true,
      truncated: false,
      http_status: lastStatus,
      row_count: records.length,
      empty_shell_dropped: emptyShellDropped,
      latency_ms: Date.now() - startedAt,
      error: null,
      records,
    };
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err);
    console.error(
      JSON.stringify({
        event: "feed_poll_error",
        feed_id: feed.feed_id,
        county_fips_2022: feed.county_fips_2022,
        http_status: lastStatus,
        truncated,
        error: message,
      }),
    );
    return {
      feed_id: feed.feed_id,
      county_fips_2022: feed.county_fips_2022,
      state_abbr: feed.state_abbr,
      ok: false,
      truncated,
      http_status: lastStatus,
      row_count: 0,
      empty_shell_dropped: 0,
      latency_ms: Date.now() - startedAt,
      error: message.slice(0, 300),
      records: [],
    };
  }
}
