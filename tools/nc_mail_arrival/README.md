# North Carolina mail-ballot arrival curves (k >= 11)

`reingest_nc_mail_dates.py` builds county-level and county-by-race mail-ballot arrival curves from North Carolina State Board of Elections absentee files while keeping voter-level data strictly local and outside Git.

This standalone package is re-homed from `eavs_clc` commit `5848488` (`audit/w1-nc-k11`) with minimal self-contained helpers in `helpers.py` and zero dependency on `eavs_clc` or `companions`.

## Disclosure control

`suppress_nc_mail_race_k11()` enforces 2D `k >= 11` primary and complementary suppression on `nc_mail_arrival_county_race_k11.parquet`:

- Rows with `1 <= ballots_sent < 11` or `1 <= ballots_returned < 11` are primary-suppressed, paired with complementary suppression of the smallest remaining positive row in the stratum.
- Multi-row strata whose hidden sum stays `< 11` or `<= n_suppressed` pull in the next-smallest positive row before collapsing; tiny strata with no remaining positive rows (or `n_rows == 1` with any masked count) collapse to a single `ALL_SUPPRESSED` row.
- Published rows mask individual sub-counts in `[1, 10]`, enforce paired within-row closure (including `arrived_post_eday` paired with `share_arrived_by_t0` and rejection partitions paired with rates), and run iterative within-stratum complementary suppression avoiding zero-parent partner leaks.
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

Run unit tests (including all 19 DuckDB disclosure invariants):

```sh
uv run --directory tools/nc_mail_arrival --locked pytest -v
```
