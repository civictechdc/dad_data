# North Carolina mail-ballot arrival curves (k >= 11)

`reingest_nc_mail_dates.py` builds county-level and county-by-race mail-ballot arrival curves from North Carolina State Board of Elections absentee files while keeping voter-level data strictly local and outside Git. Disclosure-control logic lives in `suppression.py` and ZIP member filtering lives in `zip_filters.py` (both re-exported by `reingest_nc_mail_dates.py`).

This standalone package is re-homed from `eavs_clc` commit `5848488` (`audit/w1-nc-k11`) with minimal self-contained helpers in `helpers.py` and zero dependency on `eavs_clc` or `companions`.

The panel keeps each filed ballot status. Only final rejections enter rejection totals.
The state reports some final rejections by defect alone, such as `WITNESS INFO INCOMPLETE`.
Bare `INCOMPLETE`, pending, curable and unfamiliar statuses stay unresolved. A return date
still counts as evidence of return. The race table masks small unresolved counts that
subtraction could reveal.

Give each source a unique dataset ID, including files supplied locally.
Downloads stay in a private `nc_reingest_secure_*` directory under the panel directory until
the verified panel replaces the old one and both public files pass receipt and schema checks.
After a failure, review retained ZIPs there and remove them under your retention policy.
The tool never deletes caller-supplied local files.

## Disclosure control

`suppress_nc_mail_race_k11()` enforces 2D `k >= 11` primary and complementary suppression on `nc_mail_arrival_county_race_k11.parquet`:

- `validate_k_threshold()` fails closed with `ValueError` unless `threshold` is an `int >= 11` (rejecting booleans, floats, strings, `None`, and smaller integers even on empty DataFrames), and schema/value guards reject missing required columns or negative counts before masking. The build also stops at a share that is missing, impossible or at odds with its counts, and at a part bigger than its whole. An arrival share needs the count it is a share of, `returned_with_dates`. That count and `arrived_post_eday` are only for the engine: anyone who calls `suppress_nc_mail_race_k11()` directly must drop them before publishing, as the pipeline does.
- Rows where 1 to 10 ballots were sent, returned, or never returned are primary-suppressed, paired with unconditional complementary row suppression on all three totals (preferring the smallest sibling that adds to the total that fails).
- Multi-row strata whose residual slack fails the `k >= 11` bound pull in additional rows before collapsing; tiny strata with no remaining positive rows (or `n_rows == 1` with any masked count) collapse to a single `ALL_SUPPRESSED` row, with a post-closure rollover safety net.
- Published rows mask a sub-count that is in `[1, 10]` or leaves `[1, 10]` of the count it is part of, such as 3 uncured of 96 accepted. That covers counts a reader can work out: rejections for other reasons, the ballots behind each arrival share, and the ballots between two neighboring shares.
- Masking a sub-count also masks its partners in the row (rejection partitions with their rates, a later arrival share with an earlier one). Iterative within-stratum residual-slack closure then avoids zero-parent partner leaks and promotes rows when a row-level column or zero parent is hidden.
- ZIP ingestion refuses an archive that holds an absolute path, a drive letter, a NUL byte or a `..` segment, and skips directory entries, `__MACOSX/` paths, `._*` AppleDouble resource forks, and OS metadata files (`.DS_Store`, `Thumbs.db`, `desktop.ini`) via `zip_filters.py`.
- Outputs are checked against the column allowlist, entity-grain PII blocklist, SHA-256 receipt, and ODCS v3.2.0 (`urn:ddk:odcs:arrow-declaration:3`) Arrow schema parity.

## Usage

Rebuild zero-PII public aggregates from an existing private `nc_absentee_panel.parquet`:

```sh
uv run --directory tools/nc_mail_arrival --locked python reingest_nc_mail_dates.py \
  --from-panel-only \
  --panel-dir "$EAVS_PRIVATE_PANEL_DIR" \
  --out-dir "$OUT_DIR"
```

Run a full streaming re-ingest of NC S3 absentee ZIP archives into a private `chmod 700` panel directory (containing `panel_hmac.py` and `.pepper.env`):

```sh
uv run --directory tools/nc_mail_arrival --locked python reingest_nc_mail_dates.py \
  --panel-dir "$EAVS_PRIVATE_PANEL_DIR" \
  --out-dir "$OUT_DIR"
```

Run unit tests, including the DuckDB disclosure invariants and a simulated reader who subtracts published numbers from county totals (`tests/test_nc_k11_attacker.py`):

```sh
uv run --directory tools/nc_mail_arrival --locked pytest -v
```
