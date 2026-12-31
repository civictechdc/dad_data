# Voter panel partner kit

Offline-first DuckDB export kit enabling partner organizations holding licensed or in-state
restricted voter files (e.g., L2, Catalist, TargetSmart, Oklahoma EDW, Delaware voter lists) to
produce standardized, zero-PII county voter-roll churn aggregates inside their own firewall.

## Architectural & Privacy Guarantees

- **Zero `dad_data` Imports & Zero Network Calls:** `export_partner_churn.py` depends strictly on
  the Python standard library, `duckdb`, `pyarrow`, and the Python modules in this directory.
  Keep the modules together when copying the kit. Remote URIs (`http://`,
  `https://`, `s3://`, etc.) are explicitly rejected.
- **Checks Before Any Work:** `validation.py` stops the export with a `ValueError` if the threshold
  is not a whole number of 11 or more, if a count is not a whole number (`NaN` and `True` are not),
  or if the state code, a date or the memory limit has anything extra, such as a line break.
- **Vendored Hardened PII Guard:** Normalizes camelCase, acronyms, and dotted column names before
  enforcing global and `voter_aggregate` PII blocklists prior to every Parquet write.
- **Utah MN2 & Protected-Voter Guardrail:** Automatically filters out confidential, Safe at Home,
  and `voters_removed_at_risk` records before aggregation without emitting exact small counts of
  protected voters. `cross_snapshot_suppression.py` also shields `protected = 12 (11 + 1)` status
  and net-flow splits (`ACTIVE`/`INACTIVE`/`REMOVED`/`OTHER`, `t0` -> `t1` registered exits and
  active/inactive net flows). Note the cohort-local blackout boundary: `t1_entrants` blackouts do
  not retroactively black out `t0_panel` when `t0` holds zero protected voters (matching existing
  single-cohort test contracts), and `t0_other` skips blackout only when `other_transition` is
  absent and `t0_total < min_k`.
- For a single pair, the exporter checks both snapshot files and any mapping or Reggie
  configuration file before and after the DuckDB read. If a file changes, the run stops
  before writing tables or receipts. Rerun with stable inputs.
- **Multi-Snapshot Series Suppression (`--series-manifest`):** When exporting multiple `(t0, t_i)`
  cumulative snapshot pairs sharing one baseline `t0_date`, pass `--series-manifest manifest.json`
  to `export_partner_churn.py` so `cross_snapshot_suppression.py` jointly enforces Wave 1C
  (`87c77b3`) pairwise cell deltas, `county_t0_total` deltas, Table 1 hidden-delta residuals, and
  2D-slice hidden-delta residuals across every snapshot pair before writing Parquets.
  The exporter checks the manifest, configuration and all snapshot files again before writing.
  If an input changes, rerun with stable files. Once writing starts, each file and its receipt
  use the aggregates and hashes collected during planning. The exporter holds those aggregates
  for the whole series in memory and closes each private DuckDB session before writing.
- **Leak-Proof `k >= 11` Primary + Complementary Suppression:** Outputs independent 1D/2D aggregate
  tables (`county_status_transitions.parquet`, `county_age_transitions.parquet`,
  `county_party_transitions.parquet`, and optional `county_race_transitions.parquet` strictly for
  certified self-reported race) using a fixed-point complementary suppression engine guaranteeing:
  1. Every non-zero cell with `1 <= count < 11` is suppressed (`voter_count = NULL`,
     `voter_churn_rate = NULL`, `is_suppressed = true`).
  2. Exact `0` counts remain cleanly distinct (`voter_count = 0`, `is_suppressed = false`).
  3. Within every published marginal (`county_t0_total` and Table 1 `(county, status_transition)`),
     every non-empty suppressed set has `>= 2` cells and slack `sum(S) - (|S| - 1) >= 11`, so
     neither marginal subtraction nor cross-table differencing can recover or tightly bound `< 11`
     suppressed counts.
- **ODCS v3.2.0 & Receipts:** Embeds ODCS v3.2.0 (`urn:ddk:odcs:arrow-declaration:3`) metadata in
  Parquet Arrow footers, emits sibling `.odcs.json` contracts and `.parquet.sha256.json` receipts,
  and tags `data_license` (`CC-BY-NC-4.0` default vs. `CC0-1.0`) separately from the MIT code
  license.

## Quickstart (Inside Partner Firewall)

```bash
cd tools/voter_panel_partner_kit
uv run python export_partner_churn.py \
  --snapshot-t0 /secure/rolls/state_2024_11.parquet \
  --snapshot-t1 /secure/rolls/state_2026_11.parquet \
  --output-dir /secure/out/partner_churn \
  --state-abbr OK \
  --t0-date 2024-11-05 \
  --t1-date 2026-11-03 \
  --preset l2 \
  --data-license CC-BY-NC-4.0
```

### Custom Column-Mapping YAML Example

```yaml
# custom_mapping.yaml (parsed with pure Python stdlib; no pyyaml needed)
columns:
  voter_id: STATE_VOTER_ID
  county_fips: COUNTY_CODE
  status: REG_STATUS
  status_reason: REMOVAL_REASON
  dob: BIRTH_DATE
  party: PARTY_AFFILIATION
  race: null
  confidential_ind: PROTECTED_FLAG
county_fips_prefix: "40"
self_reported_race_certified: false
status_map:
  ACT: ACTIVE
  INA: INACTIVE
  CAN: REMOVED
```

## Voteshield/reggie State Schema Presets & Optional Splink Probabilistic Linkage

- **Built-in State Presets (`state_schema_presets.py`, pure stdlib):** Includes 16 state
  presets aligned with `Voteshield/reggie` (`reggie_fl`, `reggie_nc`, `reggie_oh`, `reggie_pa`,
  `reggie_mi`, `reggie_wi`, `reggie_ga`, `reggie_tx`, `reggie_co`, `reggie_nv`, `reggie_az`,
  `reggie_wa`, `reggie_ny`, `reggie_ok`, `reggie_de`, `reggie_ca`) plus `--reggie-config` to
  load any local `reggie/configs/data/<state>.yaml` file directly without hand-mapping headers.
  - **NC SBE status `"S"` (Temporary):** Both `reggie_nc` and `nc_sbe` map North Carolina
    status code `"S"` (Temporary registrants, e.g. overseas/military or temporary registration)
    to `"OTHER"` by default so strict `ACTIVE` denominators are not inflated. Pass
    `--include-nc-temporary-as-active` (or a `--mapping-file` override `status_map: {S: ACTIVE}`)
    to opt in to counting `"S"` as `"ACTIVE"`.
- **Optional Probabilistic Linkage (`--linkage-engine splink` / `fellegi_sunter_duckdb`):**
  Default `--linkage-engine exact` performs deterministic voter-ID matching. When voter IDs
  rotate across snapshots, `--linkage-engine splink` runs optional `splink>=4.0` DuckDB
  Fellegi-Sunter linkage inside the partner VPC (or `--linkage-engine fellegi_sunter_duckdb` /
  `--splink-allow-duckdb-fallback` for zero-dependency DuckDB SQL Fellegi-Sunter matching),
  immediately dropping all name/DOB/ZIP staging tables before `k >= 11` aggregation.

## Isolated Test Suite

Run strictly inside this kit's own `uv` environment (never from the root of dad_data):

```bash
cd tools/voter_panel_partner_kit
uv run pytest -v
```
