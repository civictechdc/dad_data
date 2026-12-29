// Exercise the public snapshot through workerd with local R2, D1 and injected county responses.
import { createExecutionContext, waitOnExecutionContext } from "cloudflare:test";
import { env } from "cloudflare:workers";
import { beforeEach, describe, expect, it } from "vitest";
import { ALLOWED_TELEMETRY_KEYS } from "../../../site/src/normalize";
import schemaSql from "../schema.sql?raw";
import { FEED_REGISTRY } from "../src/http";
import { type CanaryAuthEnv, handleFetchRequest, pollSingleFeed, runPollTick } from "../src/index";
import { updateLatest } from "../src/latest";
import { checkActiveElectionWindow } from "../src/storage";

const electionId = "general_2026-11-03";
const now = new Date("2026-11-03T14:00:00.000Z");
const vms = FEED_REGISTRY.feeds.find((f) => f.feed_id === "burlington_nj_vms")!;
const tenex = FEED_REGISTRY.feeds.find((f) => f.feed_id === "tenex_burlingtonnj")!;
const broward = FEED_REGISTRY.feeds.find((f) => f.feed_id === "broward_fl")!;
const la = FEED_REGISTRY.feeds.find((f) => f.feed_id === "la_county_ca")!;
const standby = {
  schema_version: 1,
  active_election_id: null,
  status: "standby",
  polled_utc: null,
  feeds: {},
  records: {},
};

async function latest(at = now, bindings: CanaryAuthEnv = env) {
  const ctx = createExecutionContext();
  const response = await handleFetchRequest(
    new Request("https://poller.local/latest"),
    bindings,
    ctx,
    {
      now: at,
    },
  );
  await waitOnExecutionContext(ctx);
  expect(response.status).toBe(200);
  expect(response.headers.get("Content-Type")).toContain("application/json");
  return response;
}

async function expectStandby(at = now) {
  const response = await latest(at);
  expect(response.headers.get("Cache-Control")).toBe("no-cache");
  expect(await response.json()).toEqual(standby);
}

async function savedSnapshot() {
  const object = await env.WAIT_TIMES_BUCKET.get("latest.json");
  expect(object).not.toBeNull();
  return object!.json<{
    feeds: Record<string, Record<string, unknown>>;
    records: Record<string, Record<string, unknown>[]>;
  }>();
}

const goodVms: typeof fetch = async () =>
  Response.json({
    features: [
      {
        attributes: {
          FacilityID: "17-32",
          ObjectId: 10,
          NAME_: "Civic Hall",
          wait_staus: "12 min",
          Editor: "secret_editor",
          Creator: "secret_creator",
          last_edited_user: "secret_user",
          StaffName: "Secret Staff",
          POCname: "Secret Contact",
          POCEmail: "secret@example.gov",
          POCphone: "609-555-0199",
          PHONE: "609-555-0188",
          EMAIL: "office@example.gov",
        },
      },
    ],
  });

async function pollVms(at = now, fetchFn: typeof fetch = goodVms) {
  const result = await runPollTick(env, {
    triggerMode: "cron",
    now: at,
    feedsOverride: [vms],
    fetchFn,
  });
  expect(result.status).toBe("completed");
  return result;
}

describe("GET /latest", () => {
  beforeEach(async () => {
    for (const statement of schemaSql.replace(/^--.*$/gm, "").split(";")) {
      if (statement.trim()) await env.WAIT_TIMES_DB.prepare(statement).run();
    }
    await env.WAIT_TIMES_DB.prepare("DELETE FROM election_calendar").run();
    await env.WAIT_TIMES_DB.prepare("DELETE FROM feed_health").run();
    await env.WAIT_TIMES_DB.prepare("DELETE FROM poll_ticks").run();
    const ticks = await env.WAIT_TIMES_BUCKET.list({ prefix: `raw/${electionId}/` });
    await env.WAIT_TIMES_BUCKET.delete(["latest.json", ...ticks.objects.map((o) => o.key)]);
    await env.WAIT_TIMES_DB.prepare(
      "INSERT INTO election_calendar (election_id, is_active, window_start_utc, window_end_utc, updated_utc) " +
        "VALUES (?1, 1, '2026-11-03T12:00:00.000Z', '2026-11-04T03:00:00.000Z', ?2)",
    )
      .bind(electionId, now.toISOString())
      .run();
  });

  it("publishes separate Burlington scales and excludes staff, contacts and upstream diagnostics", async () => {
    const result = await runPollTick(env, {
      triggerMode: "cron",
      now,
      feedsOverride: [vms, tenex, broward],
      fetchFn: async (input, init) => {
        if (String(input).includes("electionlink.net")) {
          return new Response(`
            var popup1 = new mapboxgl.Popup().setHTML('<td>Civic Hall clerk@example.gov 609-555-0177</td><td>< 15 min</td>');
            new mapboxgl.Marker(el1).setLngLat([-74.76, 40.05]);`);
        }
        if (String(input).startsWith(broward.layer_url)) {
          return Response.json({
            error: {
              code: 500,
              message: "PRIVATE BODY https://upstream.invalid/?token=secret_token",
            },
          });
        }
        return goodVms(input, init);
      },
    });
    expect(result).toMatchObject({ status: "completed", feeds_succeeded: 2, feeds_failed: 1 });
    expect(result.outcomes.find((o) => o.feed_id === broward.feed_id)?.error).toContain(
      "PRIVATE BODY",
    );

    const saved = await savedSnapshot();
    const response = await latest();
    expect(response.headers.get("Cache-Control")).toBe("public, max-age=60");
    const body = await response.json();
    expect(body).toEqual(saved);
    expect(saved).toMatchObject({
      schema_version: 1,
      status: "active",
      active_election_id: electionId,
      polled_utc: now.toISOString(),
    });
    expect(Object.keys(saved.feeds).sort()).toEqual(
      [broward.feed_id, vms.feed_id, tenex.feed_id].sort(),
    );
    expect(Object.keys(saved.records).sort()).toEqual(Object.keys(saved.feeds).sort());
    for (const feed of [vms, tenex, broward]) {
      const failed = feed === broward;
      expect(saved.feeds[feed.feed_id]).toEqual({
        feed_id: feed.feed_id,
        county_fips_2022: feed.county_fips_2022,
        state_abbr: feed.state_abbr,
        wait_measurement_type: feed.wait_measurement_type,
        status: failed ? "error" : "ok",
        record_count: failed ? 0 : 1,
        last_success_utc: failed ? null : now.toISOString(),
      });
      const rows = saved.records[feed.feed_id]!;
      expect(rows).toHaveLength(failed ? 0 : 1);
      for (const row of rows)
        expect(Object.keys(row).sort()).toEqual([...ALLOWED_TELEMETRY_KEYS].sort());
    }
    expect(saved.records[vms.feed_id]![0]).toMatchObject({
      site_id: "burlington_nj_vms:17-32:10",
      county_fips_2022: "34005",
      wait_measurement_type: "continuous",
      wait_minutes: 12,
      wait_category: null,
    });
    expect(saved.records[tenex.feed_id]![0]).toMatchObject({
      site_id: "tenex_burlingtonnj:civic_hall",
      county_fips_2022: "34005",
      wait_measurement_type: "coded_interval_right_censored",
      wait_minutes: null,
      wait_category: "< 15 min",
    });
    for (const value of [body, saved]) {
      expect(JSON.stringify(value)).not.toMatch(
        /secret|staff|editor|creator|poc|email|phone|@|555-|PRIVATE BODY|https?:|token=|stack/i,
      );
    }
  });

  it("keeps ArcGIS site codes and healthy siblings when labels contain contact details", async () => {
    const laRows = [
      { VCID: "2026110301", PC_BuildingName: "Library @ Oak St", WaitTime: 8 },
      {
        VCID: "446655440000",
        PC_BuildingName: "Hall clerk@county.gov (703) 555-0199 555-0199",
        WaitTime: "Short mailto:a@b.org 703-555-0199",
        GIS_Publication_Status: "Open https://example.gov/?token=private 703   555  0199",
      },
    ];
    const vmsRows = [{ FacilityID: "100-2000", NAME_: "Community Center @ Oak Park" }];
    const result = await runPollTick(env, {
      triggerMode: "cron",
      now,
      feedsOverride: [la, vms],
      fetchFn: async (input) => {
        const rows = String(input).startsWith(la.layer_url) ? laRows : vmsRows;
        return Response.json({ features: rows.map((attributes) => ({ attributes })) });
      },
    });
    expect(result).toMatchObject({ status: "completed", feeds_succeeded: 2, total_records: 3 });
    const saved = await savedSnapshot();
    expect(saved.feeds).toMatchObject({
      [la.feed_id]: { status: "ok", record_count: 2 },
      [vms.feed_id]: { status: "ok", record_count: 1 },
    });
    expect(saved.records[la.feed_id]).toMatchObject([
      { site_id: "la_county_ca:2026110301", facility_name: "Library @ Oak St" },
      {
        site_id: "la_county_ca:446655440000",
        facility_name: "Hall",
        wait_category: "Short",
        site_status: "Open",
      },
    ]);
    expect(saved.records[vms.feed_id]).toMatchObject([
      { site_id: "burlington_nj_vms:100-2000", facility_name: "Community Center @ Oak Park" },
    ]);
    expect(JSON.stringify(saved)).not.toMatch(/clerk|mailto|555-0199|https:|private/);
    expect(await (await latest()).json()).toEqual(saved);
  });

  it("re-projects normalized rows before storage even if a new adapter supplies extra fields", async () => {
    const window = await checkActiveElectionWindow(env.WAIT_TIMES_DB, now.toISOString());
    const outcome = await pollSingleFeed(vms, now.toISOString(), 2000, 4096, goodVms);
    expect(outcome.records).toHaveLength(1);
    Object.assign(outcome.records[0]!, {
      staff: "private",
      POCphone: "609-555-0199",
      Editor: "private",
    });
    await updateLatest(
      env.WAIT_TIMES_BUCKET,
      window,
      electionId,
      now.toISOString(),
      [vms],
      [outcome],
    );
    const stored = await savedSnapshot();
    expect(Object.keys(stored.records[vms.feed_id]![0]!).sort()).toEqual(
      [...ALLOWED_TELEMETRY_KEYS].sort(),
    );
    expect(JSON.stringify(stored)).not.toMatch(/private|staff|editor|poc|555-0199/i);
    expect(await (await latest()).json()).toEqual(stored);
  });

  it("rebuilds both feed metadata and rows on read and refuses invalid values inside allowed keys", async () => {
    await pollVms();
    const clean = await savedSnapshot();
    const dirty = structuredClone(clean);
    Object.assign(dirty, { error: "https://example.gov/?token=secret" });
    Object.assign(dirty.feeds[vms.feed_id]!, { stack: "private trace", last_error: "raw body" });
    Object.assign(dirty.records[vms.feed_id]![0]!, {
      Editor: "private",
      POCEmail: "private@example.gov",
    });
    await env.WAIT_TIMES_BUCKET.put("latest.json", JSON.stringify(dirty));
    expect(await (await latest()).json()).toEqual(clean);
    for (const badRow of [
      { facility_name: { email: "private@example.gov" } },
      { site_status: "https://example.gov/?token=secret" },
      { wait_category: "clerk@example.gov" },
      { facility_name: "Hall 609-555-0199" },
      { facility_name: "Hall 555-0199" },
      { site_id: "burlington_nj_vms:703-555-0199" },
      { site_id: "burlington_nj_vms:(703) 555-0199" },
      { site_id: "burlington_nj_vms:clerk@county.gov" },
      { site_id: "burlington_nj_vms:mailto:a@b.org" },
      { site_id: "burlington_nj_vms:https://example.gov/?token=private" },
      { wait_minutes: "raw body" },
      { wait_minutes: -99 },
      { lat: 91 },
      { wait_measurement_type: "coded_interval_right_censored" },
      { site_id: "tenex_burlingtonnj:wrong_feed" },
      { polled_utc: "not a time" },
    ]) {
      const corrupt = structuredClone(clean);
      Object.assign(corrupt.records[vms.feed_id]![0]!, badRow);
      await env.WAIT_TIMES_BUCKET.put("latest.json", JSON.stringify(corrupt));
      await expectStandby();
    }
  });

  it("cancels oversized R2 bodies without parsing them and serves standby", async () => {
    let cancelled = 0;
    let decoded = false;
    const response = await latest(now, {
      ...env,
      WAIT_TIMES_BUCKET: {
        async get() {
          return {
            size: 16 * 1024 * 1024 + 1,
            etag: "oversized",
            body: new ReadableStream({
              cancel() {
                cancelled++;
              },
            }),
            async json() {
              decoded = true;
              throw new Error("Oversized body read");
            },
          };
        },
        async head() {
          throw new Error("Unexpected head");
        },
        async put() {
          throw new Error("Unexpected put");
        },
      },
    });
    expect(cancelled).toBe(1);
    expect(decoded).toBe(false);
    expect(response.headers.get("Cache-Control")).toBe("no-cache");
    expect(await response.json()).toEqual(standby);
  });

  it("rejects unregistered prototype keys in feed maps and discards them from rows", async () => {
    await pollVms();
    const clean = await savedSnapshot();
    const raw = JSON.stringify(clean);
    // Raw JSON keeps __proto__ as an own property, unlike a JavaScript object literal.
    const traps =
      '"__proto__":{"pollerMarker":true},"constructor":{"prototype":{"pollerMarker":true}},';
    const maps = raw
      .replace('"feeds":{', '"feeds":{' + traps)
      .replace('"records":{', '"records":{' + traps);
    const rows = raw.replace('"site_id":', traps + '"site_id":');
    const { feeds, records } = JSON.parse(maps);
    for (const target of [feeds, records, JSON.parse(rows).records[vms.feed_id][0]]) {
      expect(Object.hasOwn(target, "__proto__")).toBe(true);
      expect(Object.hasOwn(target, "constructor")).toBe(true);
    }
    await env.WAIT_TIMES_BUCKET.put("latest.json", maps);
    await expectStandby();
    await env.WAIT_TIMES_BUCKET.put("latest.json", rows);
    expect(await (await latest()).json()).toEqual(clean);
    expect(Object.hasOwn(Object.prototype, "pollerMarker")).toBe(false);
    expect({}).not.toHaveProperty("pollerMarker");
  });

  it("returns explicit standby for missing, malformed, mismatched or out-of-window snapshots", async () => {
    await expectStandby();
    for (const invalid of ["{", "null", "[]", '{"status":"active","records":{}}']) {
      await env.WAIT_TIMES_BUCKET.put("latest.json", invalid);
      await expectStandby();
    }
    await pollVms();
    const valid = await savedSnapshot();
    await expectStandby(new Date("2026-11-04T03:00:01.000Z"));
    await expectStandby(new Date("2026-11-03T13:59:00.000Z"));
    for (const change of [
      { active_election_id: "other" },
      { schema_version: 999 },
      { records: {} },
      { feeds: { [vms.feed_id]: { ...valid.feeds[vms.feed_id], status: "private" } } },
      { feeds: { [vms.feed_id]: { ...valid.feeds[vms.feed_id], last_success_utc: "private" } } },
    ]) {
      await env.WAIT_TIMES_BUCKET.put("latest.json", JSON.stringify({ ...valid, ...change }));
      await expectStandby();
    }
    const post = await handleFetchRequest(
      new Request("https://poller.local/latest", { method: "POST" }),
      env,
      createExecutionContext(),
    );
    expect(post.status).toBe(404);
  });

  it("labels a refusal and backoff with the original observation time, then honors a valid empty feed", async () => {
    await pollVms();
    const refused = new Date("2026-11-03T14:05:00.000Z");
    const backedOff = new Date("2026-11-03T14:06:00.000Z");
    await pollVms(refused, async () => new Response("private refusal", { status: 403 }));
    for (const [at, status] of [
      [refused, "error"],
      [backedOff, "standby"],
    ] as const) {
      if (at === backedOff) expect((await pollVms(at)).feeds_attempted).toBe(0);
      const body = await (await latest(at)).json();
      expect(body).toMatchObject({
        status: "active",
        polled_utc: at.toISOString(),
        feeds: { [vms.feed_id]: { status, last_success_utc: now.toISOString(), record_count: 1 } },
        records: { [vms.feed_id]: [{ polled_utc: now.toISOString(), wait_minutes: 12 }] },
      });
      expect(JSON.stringify(body)).not.toContain("private refusal");
    }
    const recovery = new Date("2026-11-03T14:10:00.000Z");
    await pollVms(recovery, async () => Response.json({ features: [] }));
    expect(await (await latest(recovery)).json()).toMatchObject({
      feeds: {
        [vms.feed_id]: { status: "ok", last_success_utc: recovery.toISOString(), record_count: 0 },
      },
      records: { [vms.feed_id]: [] },
    });
  });

  it("keeps the newest completed tick when an older run finishes late or a duplicate is skipped", async () => {
    const later = new Date("2026-11-03T14:05:00.000Z");
    const winner = await pollVms(later);
    const existing = await savedSnapshot();
    await pollVms(now, async () => Response.json({ features: [] }));
    const duplicate = await runPollTick(env, {
      triggerMode: "cron",
      now: later,
      feedsOverride: [vms],
      fetchFn: goodVms,
    });
    expect(duplicate).toMatchObject({ status: "skipped_existing", r2_key: winner.r2_key });
    expect(await savedSnapshot()).toEqual(existing);
    expect(await (await latest(later)).json()).toEqual(existing);
  });

  it.each(["outage", "conflict"])(
    "completes an archived poll and logs a snapshot %s",
    async (failure) => {
      await pollVms(new Date("2026-11-03T13:55:00.000Z"));
      const previous = await savedSnapshot();
      const bucket = env.WAIT_TIMES_BUCKET;
      const errors: string[] = [];
      let attempts = 0;
      const result = await runPollTick(
        {
          ...env,
          WAIT_TIMES_BUCKET: {
            head: (key) => bucket.head(key),
            get: (key) => bucket.get(key),
            async put(key, body, options) {
              if (key !== "latest.json") return bucket.put(key, body, options);
              attempts++;
              if (failure === "outage") throw new Error("R2 unavailable");
              return null;
            },
          },
        },
        {
          triggerMode: "cron",
          now,
          feedsOverride: [vms],
          fetchFn: goodVms,
          logger: { error: (line) => errors.push(line) },
        },
      );
      expect(result).toMatchObject({ status: "completed", total_records: 1 });
      expect(attempts).toBe(failure === "outage" ? 1 : 3);
      expect(errors.map((line) => JSON.parse(line))).toEqual([
        {
          event: "update_latest_error",
          election_id: electionId,
          r2_key: result.r2_key,
          error:
            failure === "outage"
              ? "R2 unavailable"
              : "Concurrent polls prevented the latest snapshot update.",
        },
      ]);
      expect(await bucket.head(result.r2_key!)).not.toBeNull();
      const tick = await env.WAIT_TIMES_DB.prepare(
        "SELECT total_records FROM poll_ticks WHERE r2_key = ?1",
      )
        .bind(result.r2_key)
        .first();
      expect(tick).toEqual({ total_records: 1 });
      expect(await (await latest()).json()).toEqual(previous);
    },
  );

  it("rechecks a concurrent winner when the snapshot changes between read and write", async () => {
    await pollVms();
    const window = await checkActiveElectionWindow(env.WAIT_TIMES_DB, now.toISOString());
    const middle = "2026-11-03T14:05:00.000Z";
    const newer = new Date("2026-11-03T14:10:00.000Z");
    const outcome = await pollSingleFeed(vms, middle, 2000, 4096, goodVms);
    const bucket = env.WAIT_TIMES_BUCKET;
    let conflicts = 0;
    const racingBucket = {
      get: (key: string) => bucket.get(key),
      async put(key: string, body: string, options: R2PutOptions & { onlyIf: R2Conditional }) {
        await pollVms(newer, async () => Response.json({ features: [] }));
        const written = await bucket.put(key, body, options);
        if (written === null) conflicts++;
        return written;
      },
    };
    await updateLatest(racingBucket, window, electionId, middle, [vms], [outcome]);
    expect(conflicts).toBe(1);
    expect(await (await latest(newer)).json()).toMatchObject({
      status: "active",
      polled_utc: newer.toISOString(),
      records: { [vms.feed_id]: [] },
    });
  });

  it("keeps a canary for another election from replacing live observations", async () => {
    await pollVms();
    const before = await savedSnapshot();
    const result = await runPollTick(env, {
      triggerMode: "manual_canary",
      electionIdOverride: "separate_canary",
      now: new Date("2026-11-03T14:01:00.000Z"),
      feedsOverride: [vms],
      fetchFn: async () => Response.json({ features: [] }),
    });
    expect(result.status).toBe("completed");
    expect(await savedSnapshot()).toEqual(before);
  });

  it("keeps off-cycle canary observations out of the public snapshot", async () => {
    const at = new Date("2026-11-05T14:00:00.000Z");
    const result = await runPollTick(env, {
      triggerMode: "manual_canary",
      now: at,
      feedsOverride: [vms],
      fetchFn: goodVms,
    });
    expect(result).toMatchObject({ status: "completed", total_records: 1 });
    expect(await savedSnapshot()).toEqual(standby);
    await expectStandby(at);
  });
});
