# Polling place wait times

The `dad_data` Worker captures county wait times before jurisdictions clear their dashboards.
Use `GET /latest` for live site reads and the immutable R2 archive for historical analysis.
The Worker is undeployed. [wrangler.jsonc](wrangler.jsonc) still has a placeholder D1 database ID.

## Live reads

[The Worker](src/index.ts) checks the D1 election calendar on every `GET /latest`.
The endpoint returns HTTP 200 with JSON. It never polls counties or requires a canary token.

- During an active window, [the snapshot reader](src/latest.ts) checks `latest.json` in
  `WAIT_TIMES_BUCKET` against the current election, feed registry and telemetry schema.
  A valid response has `schema_version: 1`, `status: "active"`, `active_election_id`, the tick's
  `polled_utc` and two maps keyed by `feed_id`. Its cache policy is `public, max-age=60`.
- `feeds[feed_id]` reports `feed_id`, `county_fips_2022`, `state_abbr`, `wait_measurement_type`,
  `status`, `record_count` and `last_success_utc`. `records[feed_id]` holds the corresponding rows.
  An `ok` feed succeeded at the tick's `polled_utc`. A successful empty feed clears previous rows.
  An `error` (failed poll) or `standby` (skipped feed) can retain the last verified rows from
  this window. Show their original `polled_utc` and the feed status. The count covers returned rows.
- Outside the window, or when the snapshot is missing, unreadable, corrupt or from another
  election, the response has `status: "standby"`, null `active_election_id` and `polled_utc`,
  empty `feeds` and `records` maps, and `Cache-Control: no-cache`. The reader also returns
  standby for objects larger than 16 MiB to bound memory use during validation.

Keep Burlington County, NJ (`34005`) separate by feed. `burlington_nj_vms` reports
`continuous` minutes. `tenex_burlingtonnj` reports `coded_interval_right_censored` ranges,
where the highest range has no upper bound. A county code alone cannot identify the scale.

## Capture and archive

Every five minutes, Cron checks the D1 `election_calendar` and exits off-cycle before contacting
counties. D1 `feed_health` tracks failures and exponential backoff. The Worker and site share
[the feed registry](../../site/src/data/feeds.json) and [normalization](../../site/src/normalize.ts).
ArcGIS JSON and Tenex HTML requests share a deadline and a default 4 MiB limit per feed.
Free staging polls at most `max_free_tier_feeds` (10). Paid election mode can poll the full registry.

The Worker writes one gzip-compressed, newline-delimited JSON file per tick to
`raw/{election_id}/{YYYY}/{MM}/{DD}/{HH}_{MM}.ndjson.gz`. The R2 condition
`etagDoesNotMatch: "*"` prevents overwrites. Only the winning tick updates the separate
`latest.json` object. A conditional update keeps a late poll from replacing a newer snapshot.
After a storage error or three write conflicts, the Worker logs `update_latest_error`.
The archived tick and its D1 entry remain complete. Check `polled_utc` for snapshot freshness.

Each archive and snapshot row contains exactly the 13 fields in `ALLOWED_TELEMETRY_KEYS`.
The Worker selects them again when building and reading the snapshot. It omits staff, editor
and contact fields, feed URLs and upstream errors. The archive preserves the feed ID as the
prefix of `site_id` and keeps `wait_measurement_type` on each row.

The shared normalizer removes email addresses, HTTP links and formatted phone numbers from
public labels. It keeps standalone `@` signs, numeric IDs and site codes such as `100-2000`.
When an ArcGIS ID contains an email, HTTP link or formatted full phone number, the normalizer
uses the same `row_{index}` fallback as a missing ID.

[The answer source](../../answers/sources.json) named `polling_wait_times_telemetry` reads
Parquet files matching `polling_wait_times_telemetry*.parquet` or
`live_10_feeds_canary_snapshot*.parquet`. Archive rows need a separate conversion to Parquet.
This Worker does not run that conversion. The six required columns are `county_fips_2022`,
`polled_utc`, `site_id`, `wait_category`, `wait_measurement_type` and `wait_minutes`.
[The answer query](../../answers/tables/live_wait_times.sql) computes mean and 90th percentile
minutes from continuous feeds and the share over 60 minutes from coded feeds.

## Local verification

`POST /canary` returns 503 without `MANUAL_CANARY_TOKEN` and 401 for a missing or incorrect
Bearer token when configured. Off-cycle canary data stays out of the public snapshot.

```bash
cd tools/wait_time_poller
npm ci
npm run types  # Regenerate binding types if the Worker configuration changes.
npm run typecheck
npm test
node scripts/check-deploy-config.mjs  # Exits 1 while the D1 ID is a placeholder.
```
