"""Offline-first Silver-to-Gold DuckDB rollup CLI with 10 fail-closed verification gates.

Reads verified public Silver Parquets (``cvr_canonical``, ``enr``, and ``pdf_reports`` summary
Parquets only) from a local cache populated via R2 REST API v4 (never DuckDB ``httpfs``), joins
pre-aggregated county/state benchmarks from the published ``eavs-clc`` catalog, emits 4 small
single-file Tier-C mirror Parquets alongside ``mirror_manifest.json``, and fails closed if any
of the 10 quality, suppression, conservation, leak, or determinism gates fail.
"""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Mapping, Sequence
import json
import os
from pathlib import Path
import re
import tempfile
import time
from typing import Any
import urllib.request

import duckdb
from loguru import logger
import pyarrow as pa
import pyarrow.parquet as pq

from r2_silver_intake.cli import (
    DEFAULT_ACCOUNT_ID,
    DEFAULT_RAW_BUCKET,
    R2Client,
    assert_no_private_leaks,
    load_r2_token,
    sha256_and_md5_file,
    verify_etag_and_size,
)
from r2_silver_intake.common import assert_disk_headroom
from r2_silver_intake.intake.gold_bridge import (
    VALID_RESIDUAL_MODES,
    VALID_SOURCE_TRUST_VALUES,
    CvrKeyCandidate,
    enforce_trust_reconciliation,
    infer_source_trust,
    resolve_silver_geo,
)
from r2_silver_intake.intake.gold_bridge import (
    select_canonical_cvr_keys as _select_canonical_cvr_keys,
)
from r2_silver_intake.io_utils import apply_default_file_mode

DEFAULT_BENCHMARK_CATALOG_URL = "https://dad.spicygov.ai/ddk-catalogs/eavs-clc/current.json"
DEFAULT_BENCHMARK_BASE_URL = "https://dad.spicygov.ai"
DEFAULT_BENCHMARK_USER_AGENT = "civictechdc/dad_data (+https://dad.spicygov.ai)"

BENCHMARK_TABLE_NAMES: tuple[str, ...] = (
    "mart-4-polling-access-voter-exp",
    "mart-1-turnout-residual-votes",
    "medsl-countypres-clean",
)

MIN_CATALOG_RELEASE_ORDINAL = 3
MAX_FULL_PARQUET_BYTES = 5_000_000
MAX_CANARY_PARQUET_BYTES = 2_000_000

MIRROR_KEY_RE = re.compile(r"\Araw/dad_data_mirrors/([0-9a-f]{64})/[A-Za-z0-9][A-Za-z0-9._-]*\Z")
VALID_SUPPRESSION_REASONS: frozenset[str] = frozenset(
    {"", "k11_small_cell", "k11_complement", "rate_total_lt_100"}
)
_ENR_DATE_RE = re.compile(r"\A(?:\d{4}-\d{2}-\d{2}|unknown)\Z")
_OVERLAPPING_FULL_SCOPES: frozenset[str] = frozenset({"recount", "ballot_review", "batch_report"})

CVR_FORENSICS_FILENAME = "silver_cvr_county_forensics_rollup.parquet"
CVR_BALLOT_METHOD_FILENAME = "silver_cvr_ballot_method_rollup.parquet"
ENR_BALLOT_MODE_FILENAME = "silver_enr_ballot_mode_rollup.parquet"
COVERAGE_FILENAME = "silver_coverage_rollup.parquet"

CVR_FORENSICS_TABLE = "silver_cvr_county_forensics_rollup"
CVR_BALLOT_METHOD_TABLE = "silver_cvr_ballot_method_rollup"
ENR_BALLOT_MODE_TABLE = "silver_enr_ballot_mode_rollup"
COVERAGE_TABLE = "silver_coverage_rollup"

CVR_FORENSICS_PK: tuple[str, ...] = (
    "Year",
    "State_Abbr",
    "geo_code",
    "election_type",
    "trust_lane",
)
CVR_BALLOT_METHOD_PK: tuple[str, ...] = (
    "Year",
    "State_Abbr",
    "geo_code",
    "election_type",
    "trust_lane",
    "voting_method_group",
)
ENR_BALLOT_MODE_PK: tuple[str, ...] = (
    "Year",
    "State_Abbr",
    "geo_code",
    "election_date",
    "election_type",
    "contest_category",
    "vote_type_canonical",
    "source_trust",
)
COVERAGE_PK: tuple[str, ...] = (
    "Year",
    "State_Abbr",
    "geo_code",
    "election_type",
)

CVR_FORENSICS_SCHEMA = pa.schema(
    [
        ("Year", pa.int64()),
        ("State_Abbr", pa.string()),
        ("geo_code", pa.string()),
        ("election_type", pa.string()),
        ("trust_lane", pa.string()),
        ("county_fips_2022", pa.string()),
        ("geo_grain", pa.string()),
        ("canonical_geo_label", pa.string()),
        ("election_label", pa.string()),
        ("source_trust", pa.string()),
        ("reconciled_vs_official", pa.bool_()),
        ("canonical_source_group", pa.string()),
        ("residual_reporting_mode", pa.string()),
        ("cvr_contest_scope", pa.string()),
        ("partial_cvr_coverage", pa.bool_()),
        ("partial_reason", pa.string()),
        ("top_contest_name", pa.string()),
        ("top_contest_ballots_evaluated", pa.float64()),
        ("top_contest_residual_votes", pa.float64()),
        ("top_contest_residual_vote_rate", pa.float64()),
        ("all_contests_ballot_evaluations", pa.float64()),
        ("all_contests_undervotes", pa.float64()),
        ("all_contests_overvotes", pa.float64()),
        ("all_contests_residual_votes", pa.float64()),
        ("all_contests_residual_vote_rate", pa.float64()),
        ("writein_votes", pa.float64()),
        ("n_contests", pa.int64()),
        ("official_benchmark_votes", pa.float64()),
        ("benchmark_eavs_turnout_tot", pa.float64()),
        ("reconciliation_grade", pa.string()),
        ("cvr_vs_official_ratio", pa.float64()),
        ("source_r2_key_count", pa.int64()),
    ]
)

CVR_BALLOT_METHOD_SCHEMA = pa.schema(
    [
        ("Year", pa.int64()),
        ("State_Abbr", pa.string()),
        ("geo_code", pa.string()),
        ("election_type", pa.string()),
        ("trust_lane", pa.string()),
        ("voting_method_group", pa.string()),
        ("county_fips_2022", pa.string()),
        ("ballots_cast", pa.int64()),
        ("county_total_ballots", pa.int64()),
        ("ballot_share", pa.float64()),
        ("is_suppressed", pa.bool_()),
        ("suppression_reason", pa.string()),
    ]
)

ENR_BALLOT_MODE_SCHEMA = pa.schema(
    [
        ("Year", pa.int64()),
        ("State_Abbr", pa.string()),
        ("geo_code", pa.string()),
        ("election_date", pa.string()),
        ("election_type", pa.string()),
        ("contest_category", pa.string()),
        ("vote_type_canonical", pa.string()),
        ("source_trust", pa.string()),
        ("county_fips_2022", pa.string()),
        ("geo_grain", pa.string()),
        ("canonical_geo_label", pa.string()),
        ("total_votes", pa.int64()),
        ("n_contests", pa.int64()),
        ("precincts_participating", pa.int64()),
        ("precincts_reported", pa.int64()),
        ("is_certified_complete", pa.bool_()),
        ("source_r2_key_count", pa.int64()),
    ]
)

COVERAGE_SCHEMA = pa.schema(
    [
        ("Year", pa.int64()),
        ("State_Abbr", pa.string()),
        ("geo_code", pa.string()),
        ("election_type", pa.string()),
        ("county_fips_2022", pa.string()),
        ("geo_grain", pa.string()),
        ("canonical_geo_label", pa.string()),
        ("has_official_cvr", pa.bool_()),
        ("has_mirror_cvr", pa.bool_()),
        ("cvr_residual_reporting_mode", pa.string()),
        ("cvr_reconciliation_grade", pa.string()),
        ("has_enr", pa.bool_()),
        ("enr_is_certified_complete", pa.bool_()),
        ("enr_has_ballot_modes", pa.bool_()),
        ("official_pdf_doc_count", pa.int64()),
        ("official_audit_pdf_count", pa.int64()),
        ("official_canvass_pdf_count", pa.int64()),
    ]
)

TABLE_SPECS: tuple[tuple[str, str, pa.Schema, tuple[str, ...]], ...] = (
    (CVR_FORENSICS_TABLE, CVR_FORENSICS_FILENAME, CVR_FORENSICS_SCHEMA, CVR_FORENSICS_PK),
    (
        CVR_BALLOT_METHOD_TABLE,
        CVR_BALLOT_METHOD_FILENAME,
        CVR_BALLOT_METHOD_SCHEMA,
        CVR_BALLOT_METHOD_PK,
    ),
    (ENR_BALLOT_MODE_TABLE, ENR_BALLOT_MODE_FILENAME, ENR_BALLOT_MODE_SCHEMA, ENR_BALLOT_MODE_PK),
    (COVERAGE_TABLE, COVERAGE_FILENAME, COVERAGE_SCHEMA, COVERAGE_PK),
)

_TRUST_TO_LANE: dict[str, str] = {
    "official_or_primary": "official",
    "civic_or_academic_reference": "civic_reference",
    "unverified_third_party_mirror": "third_party_mirror",
}
_TRUST_RANK: dict[str, int] = {
    "official_or_primary": 3,
    "civic_or_academic_reference": 2,
    "unverified_third_party_mirror": 1,
}
_RESIDUAL_RANK: dict[str, int] = {
    "separable_explicit": 3,
    "combined_residual_only": 2,
    "candidate_selections_only": 1,
}
_RECON_RANK: dict[str, int] = {
    "reconciled_strict_1pct": 5,
    "reconciled_within_5pct": 4,
    "unbenchmarked": 3,
    "partial_cvr": 2,
    "undercount_partial_masked": 1,
    "overcount_quarantined": 0,
}

# Construct literal scan tokens dynamically so this file never triggers self-leak scans.
_EXTRA_LEAK_TOKENS: tuple[str, ...] = (
    "/" + "Users" + "/",
    "/" + "home" + "/",
    "." + "gemini",
    "anti" + "gravity",
)

_RCV_RANK_RE = re.compile(r"rcv_rank_", re.IGNORECASE)
_RCV_RANK_1_RE = re.compile(r"rcv_rank_1(?:$|[^0-9])", re.IGNORECASE)
_RCV_EXHAUST_SEL_RE = re.compile(r"(?:exhaust|inactive)", re.IGNORECASE)
_COMBINED_RESIDUAL_SEL_RE = re.compile(
    r"(?:under\s*/\s*over|over\s*/\s*under|blank\s*/\s*over|over\s*/\s*blank|"
    r"residual|unvoted|no\s+selection|blank\s+ballot)",
    re.IGNORECASE,
)
_MULTI_SEAT_CONTEST_RE = re.compile(
    r"(?:vote\s+for[\s=]+(?:[2-9]|\d{2,})|choose[\s=]+(?:[2-9]|\d{2,})|"
    r"pick[\s=]+(?:[2-9]|\d{2,})|select[\s=]+(?:[2-9]|\d{2,})|"
    r"up\s+to[\s=]+(?:[2-9]|\d{2,})|multi[- ]?seat|"
    r"\(vote\s+for[\s=]+(?:[2-9]|\d{2,})\))",
    re.IGNORECASE,
)
_METADATA_CONTEST_NAMES_SQL = (
    "('blankballot', 'machineserial', 'reportinggroup', 'candidate', "
    "'contest', 'party', 'ballotstyle', 'ballot style', 'precinct', "
    "'counting', 'district', 'write-in type', 'tabulator', 'batch')"
)
_NUMERIC_VERSION_CONTEST_RE_SQL = r"^\d+(?:\.\d+)*$"
_NYC_CHOICE_NON1_RE_SQL = r"(?i)\b(?:choice|rank)\s+(?:[2-9]|[1-9]\d+)(?:\s+of\s+\d+|\b)"
_PRES_TITLE_RE = re.compile(r"\bpresident(?:ial)?\b", re.IGNORECASE)
_PRES_EXCLUDE_RE = re.compile(
    r"(?:\bborough\s+president\b|\bcounty\s+president\b|\bparty\s+president\b|"
    r"\bcommittee\b|\bschool\b|\bstudent\b)",
    re.IGNORECASE,
)
_US_SENATE_RE = re.compile(r"\bu\.?s\.?\s*senat|\bunited\s+states\s+senat", re.IGNORECASE)
_GOVERNOR_RE = re.compile(r"\bgovernor\b", re.IGNORECASE)
_LT_GOV_ONLY_RE = re.compile(r"\b(?:lieutenant|lt\.?)\s+governor\b", re.IGNORECASE)
_US_HOUSE_RE = re.compile(
    r"\bu\.?s\.?\s*(?:house|rep)|\bcongress|\brepresentative\s+(?:in|to)\s+congress",
    re.IGNORECASE,
)
_EXEC_MAYOR_SENATE_RE = re.compile(
    r"\b(?:attorney\s+general|secretary\s+of\s+state|mayor|comptroller|"
    r"treasurer|auditor\s+general|state\s+senat|senate)\b",
    re.IGNORECASE,
)


def _top_of_ticket_priority(contest_name: str) -> int:
    name = contest_name or ""
    if _PRES_TITLE_RE.search(name) and not _PRES_EXCLUDE_RE.search(name):
        return 5
    if _US_SENATE_RE.search(name):
        return 4
    if _GOVERNOR_RE.search(name):
        has_lt = bool(_LT_GOV_ONLY_RE.search(name))
        if not has_lt or re.search(r"governor\s*(?:/|and)\s*(?:lieutenant|lt\.?)", name, re.I):
            return 3
    if _US_HOUSE_RE.search(name):
        return 2
    if _EXEC_MAYOR_SENATE_RE.search(name):
        return 1
    return 0


def _select_top_contest(
    contests: Sequence[dict[str, Any]],
    *,
    bench_f: float | None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Isolate multi-seat and multi-rank-summed RCV contests; rank top-of-ticket cleanly."""
    non_pat = [c for c in contests if not c["is_multi_seat_pattern"]]
    base_pool = non_pat if non_pat else list(contests)

    if bench_f is not None and bench_f > 0:
        within_bench = [c for c in base_pool if c["contest_ballots"] <= 1.10 * bench_f]
        pool = within_bench if within_bench else base_pool
    else:
        pool = base_pool
        # Detect multi-rank-summed RCV exports lacking rcv_rank_ tags (e.g., AK 2024/2026
        # dominion_json_cvr where 3-6 statewide BM/judicial contests tie at 1x ballot sheet
        # count while summed RCV contests reach 1.7x-2.36x).
        if len(pool) >= 4:
            sorted_vals = sorted((c["contest_ballots"] for c in pool), reverse=True)
            clusters: list[tuple[float, int]] = []
            for v in sorted_vals:
                if v <= 0:
                    continue
                if clusters and abs(v - clusters[-1][0]) <= 0.001 * max(v, clusters[-1][0]):
                    prev_v, prev_n = clusters[-1]
                    clusters[-1] = (max(prev_v, v), prev_n + 1)
                else:
                    clusters.append((v, 1))
            repeated = [(val, cnt) for val, cnt in clusters if cnt >= 3]
            if repeated:
                cluster_ballots = max(repeated, key=lambda t: (t[0], t[1]))[0]
                if sorted_vals[0] > 1.15 * cluster_ballots:
                    filtered = [c for c in pool if c["contest_ballots"] <= 1.15 * cluster_ballots]
                    if filtered:
                        pool = filtered

    max_ballots = max(c["contest_ballots"] for c in pool)
    close_pool = [c for c in pool if c["contest_ballots"] >= 0.98 * max_ballots]
    top_c = max(
        close_pool,
        key=lambda c: (
            _top_of_ticket_priority(c["contest_name"]),
            c["contest_ballots"],
            -len(c["contest_name"]),
        ),
    )
    return top_c, non_pat


_ISO_DATE_PREFIX_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})")
_MDY_DATE_RE = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})$")
_EXCLUDED_SURVEY_MARKERS: tuple[str, ...] = (
    "democracy_fund_voter_study_group",
    "democracy_fund",
    "nationscape",
)
_YEAR_IN_JSON_RE = re.compile(r"(20[0-3]\d)")

# Bounded 12-target canary patterns covering MI, CO, NV, GA, NYC, TN Shelby, NJ Mercer,
# Allegheny PA, Dallas TX, AK, OR, and Orange NY.
CANARY_CVR_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "mi",
        re.compile(
            r"(?:votedatabase_cvr_mirror_mi\.parquet|tier22c_cvr_il_mi_pa_tn_mi\.parquet|"
            r"mi_allegan_2022p|oakland[-_]|pre2024__wayne__cvr_export)",
            re.IGNORECASE,
        ),
    ),
    (
        "co",
        re.compile(
            r"(?:votedatabase_cvr_mirror_co\.parquet|tier29c_mirrors_cloud_cvr\.parquet|"
            r"official_county_cvr\.parquet)",
            re.IGNORECASE,
        ),
    ),
    (
        "nv",
        re.compile(
            r"(?:nv_2026_cvrs_(?:general|primary)\.parquet|tier2_nv\.parquet|"
            r"nv_clark_24g_cvr|2024__washoe__cvr_export)",
            re.IGNORECASE,
        ),
    ),
    (
        "ga",
        re.compile(
            r"(?:chunk_cvr_ga_cvr_forensics_2024_11_05_general|"
            r"chunk_cvr_ga_cvr_forensics_2026_05_19_primary|"
            r"arch_cvr_tier4_serp_ga_ga_fulton_2024_cvr)",
            re.IGNORECASE,
        ),
    ),
    (
        "nyc",
        re.compile(
            r"(?:arch_cvr_nyc_2025_primary_off|rcv_report_ny_nyc_202[135]_|"
            r"cvr_nyc_nyc_rcv_cvr_exha)",
            re.IGNORECASE,
        ),
    ),
    (
        "tn_shelby",
        re.compile(r"(?:tier22c_cvr_il_mi_pa_tn_tn\.parquet|shelby)", re.IGNORECASE),
    ),
    ("nj_mercer", re.compile(r"votedatabase_cvr_mirror_nj\.parquet", re.IGNORECASE)),
    ("allegheny_pa", re.compile(r"tier22c_cvr_il_mi_pa_tn_pa\.parquet", re.IGNORECASE)),
    (
        "dallas_tx",
        re.compile(
            r"(?:cvr_tier7_hcr_gov_cvr_tx_dallas_2024_|chunk_cvr_tx_dallas_)",
            re.IGNORECASE,
        ),
    ),
    ("ak", re.compile(r"(?:cvr_ak_|tier3_ak)", re.IGNORECASE)),
    (
        "or",
        re.compile(r"(?:votedatabase_cvr_mirror_or\.parquet|w5_expansion\.parquet)", re.IGNORECASE),
    ),
    ("orange_ny", re.compile(r"orange.*ny|ny.*orange", re.IGNORECASE)),
)


class RollupGateError(RuntimeError):
    """Raised when one or more fail-closed Silver-to-Gold gates fail."""

    def __init__(self, message: str, gates_report: Mapping[str, Any]) -> None:
        super().__init__(message)
        self.gates_report = dict(gates_report)


def _contains_forbidden_path_token(text: str) -> str | None:
    for tok in _EXTRA_LEAK_TOKENS:
        if tok in text:
            return tok
    return None


def _check_value_leaks(val: Any, label: str) -> list[str]:
    hits: list[str] = []
    try:
        assert_no_private_leaks(val, label=label)
    except ValueError as exc:
        hits.append(str(exc))
    raw = val if isinstance(val, str) else json.dumps(val, sort_keys=True)
    tok = _contains_forbidden_path_token(raw)
    if tok is not None:
        hits.append(f"{label} contains forbidden host-path token {tok!r}")
    return hits


def _sql_str(val: str) -> str:
    return "'" + val.replace("'", "''") + "'"


def _configure_duckdb(con: duckdb.DuckDBPyConnection) -> None:
    con.execute("SET threads=1; SET preserve_insertion_order=true;")


def _write_table_deterministic(table: pa.Table, out_path: Path, schema: pa.Schema) -> None:
    """Write a single-row-group ZSTD-3 Parquet atomically with pinned schema and no timestamps."""
    clean_schema = schema.remove_metadata()
    aligned = table.cast(clean_schema)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=out_path.parent,
            prefix=f".{out_path.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp_fh:
            tmp_path = Path(tmp_fh.name)
        pq.write_table(
            aligned,
            tmp_path,
            compression="zstd",
            compression_level=3,
            write_statistics=True,
            row_group_size=max(aligned.num_rows, 1),
        )
        apply_default_file_mode(tmp_path)
        os.replace(tmp_path, out_path)
        tmp_path = None
    except BaseException:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise


def _verify_local_file(
    path: Path,
    *,
    key: str,
    expected_size: int | None = None,
    expected_etag: str | None = None,
    expected_sha256: str | None = None,
) -> tuple[str, str, int] | None:
    if not path.is_file():
        return None
    sha_hex, md5_hex, size_bytes = sha256_and_md5_file(path)
    try:
        verify_etag_and_size(
            key=key,
            expected_size=expected_size,
            actual_size=size_bytes,
            expected_etag=expected_etag,
            actual_md5=md5_hex,
        )
        if expected_sha256 and sha_hex.lower() != expected_sha256.strip().lower():
            raise ValueError(
                f"SHA-256 mismatch for {key}: expected {expected_sha256}, got {sha_hex}"
            )
    except ValueError as exc:
        logger.warning(f"Cached file failed verification ({key}): {exc}")
        return None
    return sha_hex, md5_hex, size_bytes


def _ensure_r2_cached(
    key: str,
    dest_path: Path,
    *,
    client_factory: Any,
    expected_size: int | None = None,
    expected_etag: str | None = None,
    expected_sha256: str | None = None,
) -> Path:
    verified = _verify_local_file(
        dest_path,
        key=key,
        expected_size=expected_size,
        expected_etag=expected_etag,
        expected_sha256=expected_sha256,
    )
    if verified is not None:
        return dest_path
    client: R2Client = client_factory()
    res = client.download_to_file(
        key,
        dest_path,
        expected_size=expected_size,
        expected_etag=expected_etag,
    )
    if expected_sha256 and res.sha256.lower() != expected_sha256.strip().lower():
        dest_path.unlink(missing_ok=True)
        raise ValueError(
            f"Downloaded SHA-256 mismatch for {key}: expected {expected_sha256}, got {res.sha256}"
        )
    return dest_path


def _fetch_bytes_url(url: str, *, user_agent: str = DEFAULT_BENCHMARK_USER_AGENT) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": user_agent})
    with urllib.request.urlopen(req, timeout=120) as resp:
        return resp.read()


def ensure_benchmarks(
    cache_dir: Path,
    *,
    benchmark_dir: Path | None = None,
    catalog_url: str = DEFAULT_BENCHMARK_CATALOG_URL,
    base_url: str = DEFAULT_BENCHMARK_BASE_URL,
) -> dict[str, Path]:
    """Resolve and SHA-256 verify the 3 published ``eavs-clc`` benchmark Parquets."""
    if benchmark_dir is not None:
        paths: dict[str, Path] = {}
        for name in BENCHMARK_TABLE_NAMES:
            p = benchmark_dir / f"{name}.parquet"
            if not p.is_file():
                raise FileNotFoundError(f"Missing benchmark Parquet in --benchmark-dir: {p}")
            paths[name] = p
        return paths

    bench_dir = cache_dir / "benchmarks"
    bench_dir.mkdir(parents=True, exist_ok=True)
    meta_path = bench_dir / "benchmark_manifest_cache.json"

    # Reuse cached benchmark manifest & SHA-256-verified Parquets before touching the network.
    if meta_path.is_file():
        cached_meta = json.loads(meta_path.read_text(encoding="utf-8"))
        cached_paths: dict[str, Path] = {}
        all_ok = True
        for name in BENCHMARK_TABLE_NAMES:
            info = cached_meta.get(name) or {}
            p = bench_dir / f"{name}.parquet"
            exp_sha = str(info.get("sha256") or "")
            exp_size = info.get("size")
            if (
                not exp_sha
                or _verify_local_file(
                    p,
                    key=name,
                    expected_size=int(exp_size) if exp_size is not None else None,
                    expected_sha256=exp_sha,
                )
                is None
            ):
                all_ok = False
                break
            cached_paths[name] = p
        if all_ok:
            return cached_paths

    current = json.loads(_fetch_bytes_url(catalog_url).decode("utf-8"))
    rel_key = str((current.get("release_manifest") or {}).get("remote_key") or "").strip()
    if not rel_key:
        raise ValueError(f"Missing release_manifest.remote_key in {catalog_url}")
    rel_bytes = _fetch_bytes_url(f"{base_url.rstrip('/')}/{rel_key.lstrip('/')}")
    release = json.loads(rel_bytes.decode("utf-8"))
    tables = {
        str(t.get("table_name") or t.get("name")): t for t in (release.get("logical_tables") or [])
    }

    paths = {}
    new_meta: dict[str, dict[str, Any]] = {}
    for name in BENCHMARK_TABLE_NAMES:
        entry = tables.get(name)
        if not entry or not (entry.get("members") or []):
            raise ValueError(f"Benchmark table {name!r} missing from eavs-clc release manifest.")
        member = entry["members"][0]
        url = str(member["url"])
        exp_sha = str(member["sha256"]).strip().lower()
        exp_size = int(member["size"])
        dest = bench_dir / f"{name}.parquet"
        if (
            _verify_local_file(dest, key=name, expected_size=exp_size, expected_sha256=exp_sha)
            is None
        ):
            payload = _fetch_bytes_url(url)
            tmp = dest.with_suffix(".parquet.part")
            tmp.write_bytes(payload)
            if (
                _verify_local_file(tmp, key=name, expected_size=exp_size, expected_sha256=exp_sha)
                is None
            ):
                tmp.unlink(missing_ok=True)
                raise ValueError(f"Downloaded benchmark {name} failed SHA-256/size verification.")
            os.replace(tmp, dest)
        paths[name] = dest
        new_meta[name] = {"sha256": exp_sha, "size": exp_size, "remote_key": member["remote_key"]}
    meta_path.write_text(json.dumps(new_meta, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return paths


def _hydrate_raw_keys(
    artifact: Mapping[str, Any],
    lineage_entries: Mapping[str, Any],
) -> list[str]:
    silver_key = str(artifact.get("silver_r2_key") or "")
    if artifact.get("raw_r2_keys_truncated"):
        lin = lineage_entries.get(silver_key)
        if not isinstance(lin, Mapping) or "raw_r2_keys" not in lin:
            raise ValueError(
                f"Truncated raw_r2_keys for {silver_key} missing from silver_lineage.v1.json."
            )
        return [str(k) for k in (lin.get("raw_r2_keys") or [])]
    return [str(k) for k in (artifact.get("raw_r2_keys") or [])]


def _matches_canary_cvr(silver_r2_key: str, raw_r2_keys: Sequence[str]) -> bool:
    haystack = " ".join([silver_r2_key, *raw_r2_keys])
    return any(pat.search(haystack) for _, pat in CANARY_CVR_PATTERNS)


def select_catalog_artifacts(
    catalog: Mapping[str, Any],
    lineage: Mapping[str, Any],
    *,
    canary_targets: bool = False,
) -> dict[str, list[dict[str, Any]]]:
    """Select verified public artifacts from ``silver_catalog.v1.json`` and hydrate lineage."""
    ordinal = int(catalog.get("release_ordinal") or 0)
    if ordinal < MIN_CATALOG_RELEASE_ORDINAL:
        raise ValueError(
            f"silver_catalog.v1.json release_ordinal={ordinal} < {MIN_CATALOG_RELEASE_ORDINAL}"
        )
    families = catalog.get("families") or {}
    lineage_entries = lineage.get("entries") or {}
    selected: dict[str, list[dict[str, Any]]] = {"cvr_canonical": [], "enr": [], "pdf_reports": []}

    for fam in ("cvr_canonical", "enr", "pdf_reports"):
        fam_info = families.get(fam) or {}
        for art in fam_info.get("artifacts") or []:
            sk = str(art.get("silver_r2_key") or "").strip()
            if not sk:
                continue
            if sk.startswith("silver_private/") or "/silver_private/" in sk:
                raise ValueError(f"Refusing private-enclave key in public catalog: {sk}")
            if fam == "pdf_reports" and not sk.endswith("_summary.parquet"):
                continue
            raw_keys = _hydrate_raw_keys(art, lineage_entries)
            if fam == "cvr_canonical" and canary_targets and not _matches_canary_cvr(sk, raw_keys):
                continue
            item = dict(art)
            item["hydrated_raw_r2_keys"] = raw_keys
            selected[fam].append(item)
        selected[fam].sort(key=lambda a: str(a.get("silver_r2_key") or ""))
    return selected


def _canonical_source_group(r2_key: str) -> str:
    norm = (r2_key or "").replace("\\", "/").strip()
    for prefix in ("raw/fetched-tier-bc/", "raw/tier-bc-harvests/", "raw/"):
        if norm.startswith(prefix):
            rest = norm[len(prefix) :]
            return rest.split("/", 1)[0] or "unknown"
    return norm.split("/", 1)[0] or "unknown"


def _map_voting_method_group(ballot_type: str) -> str:
    low = (ballot_type or "").strip().lower()
    if not low:
        return "other_or_all"
    if re.search(r"(?:provisional|provionsal|affidavit|failsafe|conditional|challenged)", low):
        return "provisional"
    if re.search(
        r"(?:absentee|mail|vbm|abm|uocava|overseas|evbm|av\s*counting|drop\s*box|\babs\b)",
        low,
    ):
        return "mail_absentee"
    if re.search(r"(?:early|advance|evip|one[-_\s]*stop)", low):
        return "early_in_person"
    if re.search(
        r"(?:election[-_\s]*day|e[-_\s]*day|\beday\b|polling|\bpolls\b|vote\s*center|machine|"
        r"in[-_\s]*person)",
        low,
    ):
        return "in_person_ed"
    return "other_or_all"


def _normalize_enr_date(raw_date: str) -> str:
    s = (raw_date or "").strip()
    if not s:
        return ""
    m_iso = _ISO_DATE_PREFIX_RE.match(s)
    if m_iso:
        return f"{m_iso.group(1)}-{m_iso.group(2)}-{m_iso.group(3)}"
    m_mdy = _MDY_DATE_RE.match(s)
    if m_mdy:
        return f"{m_mdy.group(3)}-{int(m_mdy.group(1)):02d}-{int(m_mdy.group(2)):02d}"
    return ""


def _map_enr_vote_type(raw_vote_type: str) -> tuple[bool, str]:
    s = (raw_vote_type or "").strip()
    low = s.lower()
    if not s or low in {"total", "total votes"}:
        return True, "all_modes_unsplit"
    if re.search(r"(?:absentee|mail|vbm|overseas|evbm|pre-process|av\s*counting|^abs\b)", low):
        return False, "mail_absentee"
    if re.search(r"(?:provisional|provionsal|affidavit|failsafe|limited)", low):
        return False, "provisional"
    if re.search(r"(?:early|advance)", low):
        return False, "early_in_person"
    if re.search(
        r"(?:election\s*day|election_day|^election$|polling|polls|vote\s*center|"
        r"icp|icx|in\s*person|emergency|federal|state|maricopa)",
        low,
    ):
        return False, "in_person_ed"
    return False, "other_mode"


def _map_contest_category(raw_contest_type: str) -> str:
    low = (raw_contest_type or "").strip().lower()
    if "rank" in low:
        return "ranked_choice"
    if re.search(r"(?:measure|prop|question|referendum|amendment|bond)", low):
        return "ballot_measure"
    if not low or "candidate" in low:
        return "candidate"
    return "other"


def _is_multi_seat_contest_name(contest_name: str) -> bool:
    return bool(_MULTI_SEAT_CONTEST_RE.search(contest_name or ""))


def _apply_k11_and_complementary_suppression(
    rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Apply two-sided ``k >= 11``, 2D complementary suppression, and ``total < 100`` rate mask."""
    by_group: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    for row in rows:
        gk = tuple(row[col] for col in CVR_FORENSICS_PK)
        by_group.setdefault(gk, []).append(row)

    out: list[dict[str, Any]] = []
    for gk in sorted(by_group.keys()):
        grp = sorted(by_group[gk], key=lambda r: str(r["voting_method_group"]))
        total = sum(int(r["raw_ballots_cast"]) for r in grp)
        primary_flags: list[tuple[bool, str]] = []
        for r in grp:
            n = int(r["raw_ballots_cast"])
            comp = total - n
            if 0 < n < 11:
                primary_flags.append((True, "k11_small_cell"))
            elif 0 < comp < 11:
                primary_flags.append((True, "k11_complement"))
            else:
                primary_flags.append((False, ""))

        suppressed = [flag for flag, _ in primary_flags]
        reasons = [reason for _, reason in primary_flags]
        if len(grp) >= 2 and sum(1 for f in suppressed if f) == 1:
            candidates = [
                (int(grp[i]["raw_ballots_cast"]), str(grp[i]["voting_method_group"]), i)
                for i in range(len(grp))
                if not suppressed[i] and int(grp[i]["raw_ballots_cast"]) > 0
            ]
            if candidates:
                _, _, idx = min(candidates)
                suppressed[idx] = True
                reasons[idx] = "k11_complement"

        for r, is_sup, reason in zip(grp, suppressed, reasons, strict=True):
            n = int(r["raw_ballots_cast"])
            if is_sup:
                ballots_cast: int | None = None
                ballot_share: float | None = None
                eff_reason = reason
            else:
                ballots_cast = n
                if total < 100:
                    ballot_share = None
                    eff_reason = "rate_total_lt_100"
                else:
                    ballot_share = float(n) / float(total)
                    eff_reason = ""
            out.append(
                {
                    "Year": int(r["Year"]),
                    "State_Abbr": str(r["State_Abbr"]),
                    "geo_code": str(r["geo_code"]),
                    "election_type": str(r["election_type"]),
                    "trust_lane": str(r["trust_lane"]),
                    "voting_method_group": str(r["voting_method_group"]),
                    "county_fips_2022": r["county_fips_2022"],
                    "ballots_cast": ballots_cast,
                    "county_total_ballots": int(total),
                    "ballot_share": ballot_share,
                    "is_suppressed": bool(is_sup),
                    "suppression_reason": eff_reason,
                }
            )
    return out


def _load_benchmark_tables(
    con: duckdb.DuckDBPyConnection,
    benchmark_paths: Mapping[str, Path],
) -> dict[str, Any]:
    """Load pre-aggregated 1:1 county and state benchmark tables into DuckDB."""
    m4_path = _sql_str(str(benchmark_paths["mart-4-polling-access-voter-exp"]))
    m1_path = _sql_str(str(benchmark_paths["mart-1-turnout-residual-votes"]))
    mp_path = _sql_str(str(benchmark_paths["medsl-countypres-clean"]))

    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE _bench_eavs_county AS
        SELECT
            CAST(Year AS BIGINT) AS Year,
            upper(trim(CAST(State_Abbr AS VARCHAR))) AS State_Abbr,
            lpad(trim(CAST(county_fips_2022 AS VARCHAR)), 5, '0') AS county_fips_2022,
            CASE
                WHEN COUNT(eavs_turnout_tot) > 0 THEN SUM(CAST(eavs_turnout_tot AS DOUBLE))
                ELSE NULL
            END AS benchmark_eavs_turnout_tot
        FROM read_parquet({m4_path})
        WHERE Year IS NOT NULL
          AND State_Abbr IS NOT NULL
          AND county_fips_2022 IS NOT NULL
          AND trim(CAST(county_fips_2022 AS VARCHAR)) <> ''
        GROUP BY 1, 2, 3
        """
    )
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE _bench_medsl_county AS
        SELECT
            CAST(year AS BIGINT) AS Year,
            upper(trim(CAST(state_po AS VARCHAR))) AS State_Abbr,
            lpad(trim(CAST(medsl_join_fips AS VARCHAR)), 5, '0') AS county_fips_2022,
            CASE
                WHEN COUNT(total_pres_votes) > 0 THEN SUM(CAST(total_pres_votes AS DOUBLE))
                ELSE NULL
            END AS medsl_county_pres_votes
        FROM read_parquet({mp_path})
        WHERE year IS NOT NULL
          AND state_po IS NOT NULL
          AND medsl_join_fips IS NOT NULL
          AND trim(CAST(medsl_join_fips AS VARCHAR)) <> ''
        GROUP BY 1, 2, 3
        """
    )
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE _bench_state AS
        SELECT
            CAST(Year AS BIGINT) AS Year,
            upper(trim(CAST(State_Abbr AS VARCHAR))) AS State_Abbr,
            COALESCE(
                NULLIF(MAX(CAST(eavs_turnout_tot AS DOUBLE)), 0),
                NULLIF(MAX(CAST(uf_total_ballots_counted AS DOUBLE)), 0),
                NULLIF(MAX(CAST(medsl_pres_total_votes AS DOUBLE)), 0)
            ) AS state_benchmark_votes
        FROM read_parquet({m1_path})
        WHERE Year IS NOT NULL AND State_Abbr IS NOT NULL
        GROUP BY 1, 2
        """
    )

    eavs_dups = int(
        con.execute(
            """
            SELECT COUNT(*) FROM (
                SELECT Year, State_Abbr, county_fips_2022
                FROM _bench_eavs_county GROUP BY 1, 2, 3 HAVING COUNT(*) > 1
            )
            """
        ).fetchall()[0][0]
    )
    medsl_dups = int(
        con.execute(
            """
            SELECT COUNT(*) FROM (
                SELECT Year, State_Abbr, county_fips_2022
                FROM _bench_medsl_county GROUP BY 1, 2, 3 HAVING COUNT(*) > 1
            )
            """
        ).fetchall()[0][0]
    )
    state_dups = int(
        con.execute(
            """
            SELECT COUNT(*) FROM (
                SELECT Year, State_Abbr FROM _bench_state GROUP BY 1, 2 HAVING COUNT(*) > 1
            )
            """
        ).fetchall()[0][0]
    )
    return {
        "eavs_county_dups": eavs_dups,
        "medsl_county_dups": medsl_dups,
        "state_dups": state_dups,
        "eavs_county_rows": int(
            con.execute("SELECT COUNT(*) FROM _bench_eavs_county").fetchall()[0][0]
        ),
        "medsl_county_rows": int(
            con.execute("SELECT COUNT(*) FROM _bench_medsl_county").fetchall()[0][0]
        ),
        "state_rows": int(con.execute("SELECT COUNT(*) FROM _bench_state").fetchall()[0][0]),
    }


def _build_cvr_rollups(
    con: duckdb.DuckDBPyConnection,
    cvr_files: Sequence[tuple[str, Path]],
) -> tuple[pa.Table, pa.Table, dict[str, Any]]:
    """Build ``silver_cvr_county_forensics_rollup`` and ``silver_cvr_ballot_method_rollup``."""
    empty_forensics = pa.Table.from_pylist([], schema=CVR_FORENSICS_SCHEMA)
    empty_methods = pa.Table.from_pylist([], schema=CVR_BALLOT_METHOD_SCHEMA)
    if not cvr_files:
        return (
            empty_forensics,
            empty_methods,
            {
                "cvr_files_read": 0,
                "cvr_exclusions_by_reason": {},
                "metadata_contest_rows_excluded": 0,
                "rcv_rank_non1_rows_excluded": 0,
                "rcv_files_checked": 0,
                "rcv_rank1_raw_votes": 0,
                "rcv_rank1_retained_votes": 0,
                "multiseat_violations": 0,
                "benchmark_pre_join_rows": 0,
                "benchmark_post_join_rows": 0,
            },
        )

    # Single-pass streaming pre-aggregation dropping selection_name immediately and
    # short-circuiting regex checks with substring tests (collapses ~19M rows -> compact grain).
    file_map_tbl = pa.Table.from_pydict(
        {
            "filename": [str(lp) for _, lp in cvr_files],
            "bundle_key": [str(bk) for bk, _ in cvr_files],
        },
        schema=pa.schema([("filename", pa.string()), ("bundle_key", pa.string())]),
    )
    con.register("_cvr_file_map", file_map_tbl)
    file_list_sql = "[" + ", ".join(_sql_str(str(lp)) for _, lp in cvr_files) + "]"
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE _cvr_agg_all AS
        SELECT
            fm.bundle_key,
            CAST(r.vendor_format AS VARCHAR) AS vendor_format,
            CAST(r.source_r2_key AS VARCHAR) AS source_r2_key,
            CAST(r.source_sha256 AS VARCHAR) AS source_sha256,
            CAST(r.source_trust AS VARCHAR) AS source_trust,
            COALESCE(CAST(r.reconciled_vs_official AS BOOLEAN), FALSE) AS reconciled_vs_official,
            COALESCE(CAST(r.jurisdiction_name AS VARCHAR), '') AS jurisdiction_name,
            COALESCE(CAST(r.election_label AS VARCHAR), '') AS election_label,
            COALESCE(CAST(r.ballot_type AS VARCHAR), '') AS ballot_type,
            COALESCE(CAST(r.contest_name AS VARCHAR), '') AS contest_name,
            COALESCE(CAST(r.is_overvote AS BOOLEAN), FALSE) AS is_overvote,
            COALESCE(CAST(r.is_undervote AS BOOLEAN), FALSE) AS is_undervote,
            COALESCE(CAST(r.is_writein AS BOOLEAN), FALSE) AS is_writein,
            (
                lower(trim(COALESCE(CAST(r.contest_name AS VARCHAR), '')))
                IN {_METADATA_CONTEST_NAMES_SQL}
                OR regexp_matches(
                    trim(COALESCE(CAST(r.contest_name AS VARCHAR), '')),
                    '{_NUMERIC_VERSION_CONTEST_RE_SQL}'
                )
            ) AS is_meta_contest,
            (
                contains(lower(COALESCE(CAST(r.contest_name AS VARCHAR), '')), 'choice')
                OR contains(lower(COALESCE(CAST(r.contest_name AS VARCHAR), '')), 'rank')
            )
            AND regexp_matches(
                COALESCE(CAST(r.contest_name AS VARCHAR), ''),
                '{_NYC_CHOICE_NON1_RE_SQL}'
            ) AS is_rcv_choice_non1,
            contains(lower(COALESCE(CAST(r.ballot_type AS VARCHAR), '')), 'rcv_rank_')
                AS is_rcv_any,
            (
                contains(lower(COALESCE(CAST(r.ballot_type AS VARCHAR), '')), 'rcv_rank_')
                AND regexp_matches(
                    COALESCE(CAST(r.ballot_type AS VARCHAR), ''),
                    '(?i)rcv_rank_1(?:$|[^0-9])'
                )
            ) AS is_rcv_rank1,
            (
                contains(lower(COALESCE(CAST(r.ballot_type AS VARCHAR), '')), 'rcv_rank_')
                AND (
                    contains(lower(COALESCE(CAST(r.selection_name AS VARCHAR), '')), 'exhaust')
                    OR contains(lower(COALESCE(CAST(r.selection_name AS VARCHAR), '')), 'inactive')
                )
            ) AS is_rcv_exhaustion,
            (
                NOT COALESCE(CAST(r.is_undervote AS BOOLEAN), FALSE)
                AND NOT COALESCE(CAST(r.is_overvote AS BOOLEAN), FALSE)
                AND NOT (
                    contains(lower(COALESCE(CAST(r.ballot_type AS VARCHAR), '')), 'rcv_rank_')
                    AND (
                        contains(
                            lower(COALESCE(CAST(r.selection_name AS VARCHAR), '')), 'exhaust'
                        )
                        OR contains(
                            lower(COALESCE(CAST(r.selection_name AS VARCHAR), '')), 'inactive'
                        )
                    )
                )
                AND (
                    contains(lower(COALESCE(CAST(r.selection_name AS VARCHAR), '')), 'under')
                    OR contains(lower(COALESCE(CAST(r.selection_name AS VARCHAR), '')), 'over')
                    OR contains(lower(COALESCE(CAST(r.selection_name AS VARCHAR), '')), 'blank')
                    OR contains(
                        lower(COALESCE(CAST(r.selection_name AS VARCHAR), '')), 'residual'
                    )
                    OR contains(lower(COALESCE(CAST(r.selection_name AS VARCHAR), '')), 'unvoted')
                    OR contains(
                        lower(COALESCE(CAST(r.selection_name AS VARCHAR), '')), 'no selection'
                    )
                )
                AND regexp_matches(
                    lower(trim(COALESCE(CAST(r.selection_name AS VARCHAR), ''))),
                    '(?:under\\s*/\\s*over|over\\s*/\\s*under|blank\\s*/\\s*over|over\\s*/\\s*blank|residual|unvoted|no\\s+selection|blank\\s+ballot)'
                )
            ) AS is_combined_residual,
            CAST(COUNT(*) AS BIGINT) AS row_cnt,
            CAST(SUM(CAST(r.votes AS BIGINT)) AS BIGINT) AS votes
        FROM read_parquet({file_list_sql}, union_by_name=true, filename=true) r
        INNER JOIN _cvr_file_map fm ON r.filename = fm.filename
        WHERE r.votes IS NOT NULL AND r.votes > 0
        GROUP BY 1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19
        """
    )

    metadata_contest_rows_excluded, non1_rows, rcv_files_checked = (
        int(x)
        for x in con.execute(
            """
            SELECT
                COALESCE(SUM(CASE WHEN is_meta_contest THEN row_cnt ELSE 0 END), 0),
                COALESCE(
                    SUM(CASE WHEN NOT is_meta_contest
                              AND ((is_rcv_any AND NOT is_rcv_rank1) OR is_rcv_choice_non1)
                             THEN row_cnt ELSE 0 END),
                    0
                ),
                COUNT(DISTINCT CASE WHEN NOT is_meta_contest AND (is_rcv_any OR is_rcv_choice_non1)
                                    THEN source_r2_key ELSE NULL END)
            FROM _cvr_agg_all
            """
        ).fetchall()[0]
    )

    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE _cvr_filtered AS
        SELECT *
        FROM _cvr_agg_all
        WHERE NOT is_meta_contest
          AND NOT is_rcv_choice_non1
          AND (NOT is_rcv_any OR is_rcv_rank1)
        """
    )

    # Summarize per (bundle_key, source_r2_key, election_label, jurisdiction_name) so multi-county
    # GA zips (all 159 counties inside one source_r2_key) split accurately to county FIPS.
    key_rows = con.execute(
        """
        WITH fmt_ranks AS (
            SELECT
                bundle_key,
                source_r2_key,
                election_label,
                jurisdiction_name,
                vendor_format,
                ROW_NUMBER() OVER (
                    PARTITION BY bundle_key, source_r2_key, election_label, jurisdiction_name
                    ORDER BY SUM(votes) DESC, vendor_format ASC
                ) AS rn
            FROM _cvr_filtered
            GROUP BY 1, 2, 3, 4, 5
        ),
        agg AS (
            SELECT
                bundle_key,
                source_r2_key,
                election_label,
                jurisdiction_name,
                MIN(NULLIF(trim(source_sha256), '')) AS source_sha256,
                MIN(NULLIF(trim(source_trust), '')) AS source_trust,
                BOOL_OR(reconciled_vs_official) AS reconciled_vs_official,
                SUM(row_cnt) AS row_count,
                SUM(votes) AS total_votes,
                SUM(CASE WHEN is_undervote AND NOT is_rcv_exhaustion THEN votes ELSE 0 END)
                    AS undervotes,
                SUM(CASE WHEN is_overvote AND NOT is_rcv_exhaustion THEN votes ELSE 0 END)
                    AS overvotes,
                SUM(CASE WHEN is_combined_residual THEN votes ELSE 0 END)
                    AS combined_residual_votes
            FROM _cvr_filtered
            GROUP BY 1, 2, 3, 4
        )
        SELECT
            a.bundle_key,
            a.source_r2_key,
            COALESCE(a.source_sha256, ''),
            COALESCE(a.source_trust, ''),
            a.reconciled_vs_official,
            COALESCE(f.vendor_format, ''),
            a.election_label,
            a.jurisdiction_name,
            a.row_count,
            a.total_votes,
            a.undervotes,
            a.overvotes,
            a.combined_residual_votes
        FROM agg a
        LEFT JOIN fmt_ranks f
          ON f.bundle_key = a.bundle_key
         AND f.source_r2_key = a.source_r2_key
         AND f.election_label = a.election_label
         AND f.jurisdiction_name = a.jurisdiction_name
         AND f.rn = 1
        ORDER BY a.bundle_key ASC, a.source_r2_key ASC,
                 a.election_label ASC, a.jurisdiction_name ASC
        """
    ).fetchall()

    # Count distinct resolved geo_codes per (bundle_key, source_r2_key) so multi-county zips
    # (e.g., GA 2024G/2026P with 159 counties sharing one zip source_sha256) never collapse in
    # Stage 1 SHA-256 dedup while still participating in Stage 1/2 geo+cycle dedup.
    geos_per_source: dict[tuple[str, str], set[str]] = {}
    pre_resolved: list[tuple[Any, ...]] = []
    for row in key_rows:
        bkey, srk, _sha, _st, _rec, _vfmt, elabel, jname, *_rest = row
        geo = resolve_silver_geo(srk, election_label=elabel, jurisdiction_name=jname)
        geos_per_source.setdefault((bkey, srk), set()).add(geo.geo_code)
        pre_resolved.append((row, geo))

    candidates: list[CvrKeyCandidate] = []
    meta_by_key: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for row, geo in pre_resolved:
        (
            bkey,
            srk,
            sha,
            st_raw,
            rec_flag,
            vfmt,
            elabel,
            jname,
            rcnt,
            tvotes,
            uv,
            ov,
            comb,
        ) = row
        is_multi_geo_archive = len(geos_per_source.get((bkey, srk), ())) > 1
        scoped_sha = f"{sha}:{geo.geo_code}" if (is_multi_geo_archive and sha) else sha
        candidates.append(
            CvrKeyCandidate(
                source_r2_key=srk,
                source_sha256=scoped_sha,
                source_trust=st_raw,
                vendor_format=vfmt,
                row_count=int(rcnt),
                total_votes=int(tvotes),
                undervotes=int(uv),
                overvotes=int(ov),
                combined_residual_votes=int(comb),
                election_label=elabel,
                jurisdiction_name=jname,
                bundle_key=bkey,
            )
        )
        meta_by_key[(bkey, srk, elabel, jname)] = {
            "election_label": elabel,
            "jurisdiction_name": jname,
            "reconciled_vs_official": bool(rec_flag),
            "geo": geo,
        }

    decisions = _select_canonical_cvr_keys(candidates)
    exclusion_counts: Counter[str] = Counter()
    kept_map_rows: list[tuple[Any, ...]] = []
    for cand, dec in zip(candidates, decisions, strict=True):
        meta = meta_by_key[
            (cand.bundle_key, cand.source_r2_key, cand.election_label, cand.jurisdiction_name)
        ]
        if not dec.keep:
            exclusion_counts[dec.exclusion_reason or dec.stage] += 1
            continue
        geo = meta["geo"]
        eff_year = dec.election_year if dec.election_year is not None else geo.election_year
        eff_type = dec.election_type or geo.election_type or "unknown"
        if eff_year is None or not dec.geo_code or not geo.state_abbr:
            exclusion_counts["unresolved_year_or_geo"] += 1
            continue
        kept_map_rows.append(
            (
                cand.bundle_key,
                cand.source_r2_key,
                cand.election_label,
                cand.jurisdiction_name,
                int(eff_year),
                str(geo.state_abbr),
                str(dec.geo_code),
                str(eff_type),
                str(dec.trust_lane),
                geo.county_fips_2022,
                str(geo.geo_grain),
                str(geo.canonical_geo_label),
                str(dec.source_trust),
                enforce_trust_reconciliation(dec.source_trust, meta["reconciled_vs_official"]),
                _canonical_source_group(cand.source_r2_key),
                str(dec.residual_reporting_mode),
                str(dec.contest_scope),
                bool(dec.partial_cvr_coverage),
                str(dec.partial_reason),
            )
        )

    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE _cvr_kept_map (
            bundle_key VARCHAR,
            source_r2_key VARCHAR,
            election_label VARCHAR,
            jurisdiction_name VARCHAR,
            Year BIGINT,
            State_Abbr VARCHAR,
            geo_code VARCHAR,
            election_type VARCHAR,
            trust_lane VARCHAR,
            county_fips_2022 VARCHAR,
            geo_grain VARCHAR,
            canonical_geo_label VARCHAR,
            source_trust VARCHAR,
            raw_reconciled BOOLEAN,
            canonical_source_group VARCHAR,
            residual_reporting_mode VARCHAR,
            contest_scope VARCHAR,
            partial_cvr_coverage BOOLEAN,
            partial_reason VARCHAR
        )
        """
    )
    if kept_map_rows:
        # Drop overlapping recount/ballot_review/batch_report scopes when scope='all' exists
        # for the same PK group (e.g., Pueblo CO 2022 recount alongside official full export).
        scopes_by_pk: dict[tuple[Any, ...], set[str]] = {}
        for row in kept_map_rows:
            pk = (row[4], row[5], row[6], row[7], row[8])
            scopes_by_pk.setdefault(pk, set()).add(str(row[16]))
        filtered_kept_rows: list[tuple[Any, ...]] = []
        for row in kept_map_rows:
            pk = (row[4], row[5], row[6], row[7], row[8])
            scope_val = str(row[16])
            if "all" in scopes_by_pk[pk] and scope_val in _OVERLAPPING_FULL_SCOPES:
                exclusion_counts["overlapping_full_scope_dropped"] += 1
                continue
            filtered_kept_rows.append(row)
        kept_map_rows = filtered_kept_rows

    if kept_map_rows:
        con.executemany(
            "INSERT INTO _cvr_kept_map VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            kept_map_rows,
        )

    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE _cvr_kept AS
        SELECT
            m.Year,
            m.State_Abbr,
            m.geo_code,
            m.election_type,
            m.trust_lane,
            m.county_fips_2022,
            m.geo_grain,
            m.canonical_geo_label,
            m.election_label,
            m.source_trust,
            m.canonical_source_group,
            m.residual_reporting_mode,
            m.contest_scope,
            m.partial_cvr_coverage,
            m.partial_reason,
            f.source_r2_key,
            f.ballot_type,
            f.contest_name,
            f.is_undervote,
            f.is_overvote,
            f.is_writein,
            f.is_rcv_rank1,
            f.is_rcv_exhaustion,
            f.is_combined_residual,
            f.votes
        FROM _cvr_filtered f
        INNER JOIN _cvr_kept_map m
          ON f.bundle_key = m.bundle_key
         AND f.source_r2_key = m.source_r2_key
         AND f.election_label = m.election_label
         AND f.jurisdiction_name = m.jurisdiction_name
        """
    )

    rcv_raw_votes = int(
        con.execute(
            """
            SELECT COALESCE(SUM(f.votes), 0)
            FROM _cvr_filtered f
            INNER JOIN _cvr_kept_map m
              ON f.bundle_key = m.bundle_key
             AND f.source_r2_key = m.source_r2_key
             AND f.election_label = m.election_label
             AND f.jurisdiction_name = m.jurisdiction_name
            WHERE f.is_rcv_rank1
            """
        ).fetchall()[0][0]
    )
    rcv_retained_votes = int(
        con.execute("SELECT COALESCE(SUM(votes), 0) FROM _cvr_kept WHERE is_rcv_rank1").fetchall()[
            0
        ][0]
    )

    # Contest-level totals per PK group.
    contest_rows = con.execute(
        """
        SELECT
            Year,
            State_Abbr,
            geo_code,
            election_type,
            trust_lane,
            contest_name,
            SUM(votes) AS contest_ballots,
            SUM(CASE WHEN is_undervote AND NOT is_rcv_exhaustion THEN votes ELSE 0 END)
                AS contest_uv,
            SUM(CASE WHEN is_overvote AND NOT is_rcv_exhaustion THEN votes ELSE 0 END)
                AS contest_ov,
            SUM(CASE WHEN is_combined_residual THEN votes ELSE 0 END)
                AS contest_comb,
            SUM(CASE WHEN is_writein THEN votes ELSE 0 END) AS contest_wi
        FROM _cvr_kept
        GROUP BY 1, 2, 3, 4, 5, 6
        ORDER BY 1, 2, 3, 4, 5, 6
        """
    ).fetchall()

    contests_by_group: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    for yr, st, gcode, et, lane, cname, cball, cuv, cov, ccomb, cwi in contest_rows:
        gk = (int(yr), str(st), str(gcode), str(et), str(lane))
        contests_by_group.setdefault(gk, []).append(
            {
                "contest_name": str(cname),
                "contest_ballots": float(cball),
                "contest_uv": float(cuv),
                "contest_ov": float(cov),
                "contest_comb": float(ccomb),
                "contest_res": float(cuv) + float(cov) + float(ccomb),
                "contest_wi": float(cwi),
                "is_multi_seat_pattern": _is_multi_seat_contest_name(str(cname)),
            }
        )

    # Group metadata with 1:1 pre-aggregated benchmarks.
    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE _cvr_group_meta AS
        SELECT
            Year,
            State_Abbr,
            geo_code,
            election_type,
            trust_lane,
            MIN(county_fips_2022) AS county_fips_2022,
            MIN(geo_grain) AS geo_grain,
            MIN(canonical_geo_label) AS canonical_geo_label,
            MIN(CASE WHEN trim(election_label) <> '' THEN election_label ELSE NULL END)
                AS election_label,
            MIN(source_trust) AS source_trust,
            MIN(canonical_source_group) AS canonical_source_group,
            LIST(DISTINCT residual_reporting_mode ORDER BY residual_reporting_mode) AS res_modes,
            LIST(DISTINCT contest_scope ORDER BY contest_scope) AS scopes,
            BOOL_OR(partial_cvr_coverage) AS partial_cvr_coverage,
            LIST(DISTINCT CASE WHEN trim(partial_reason) <> '' THEN partial_reason ELSE NULL END
                 ORDER BY CASE WHEN trim(partial_reason) <> '' THEN partial_reason ELSE NULL END)
                AS partial_reasons,
            COUNT(DISTINCT source_r2_key) AS source_r2_key_count
        FROM _cvr_kept_map
        GROUP BY 1, 2, 3, 4, 5
        ORDER BY 1, 2, 3, 4, 5
        """
    )
    pre_join_rows = int(con.execute("SELECT COUNT(*) FROM _cvr_group_meta").fetchall()[0][0])

    group_meta_rows = con.execute(
        """
        SELECT
            g.Year,
            g.State_Abbr,
            g.geo_code,
            g.election_type,
            g.trust_lane,
            g.county_fips_2022,
            g.geo_grain,
            g.canonical_geo_label,
            COALESCE(g.election_label, ''),
            g.source_trust,
            g.canonical_source_group,
            g.res_modes,
            g.scopes,
            g.partial_cvr_coverage,
            g.partial_reasons,
            g.source_r2_key_count,
            CASE
                WHEN g.election_type = 'general' THEN e.benchmark_eavs_turnout_tot
                ELSE NULL
            END AS benchmark_eavs_turnout_tot,
            CASE
                WHEN g.election_type <> 'general' THEN NULL
                WHEN g.geo_code LIKE 'STATE:%' OR g.geo_code = '11001' THEN
                    COALESCE(
                        NULLIF(e.benchmark_eavs_turnout_tot, 0),
                        NULLIF(s.state_benchmark_votes, 0)
                    )
                WHEN g.county_fips_2022 IS NOT NULL THEN
                    COALESCE(
                        NULLIF(e.benchmark_eavs_turnout_tot, 0),
                        NULLIF(m.medsl_county_pres_votes, 0)
                    )
                ELSE NULL
            END AS official_benchmark_votes
        FROM _cvr_group_meta g
        LEFT JOIN _bench_eavs_county e
          ON g.Year = e.Year
         AND g.State_Abbr = e.State_Abbr
         AND g.county_fips_2022 = e.county_fips_2022
        LEFT JOIN _bench_medsl_county m
          ON g.Year = m.Year
         AND g.State_Abbr = m.State_Abbr
         AND g.county_fips_2022 = m.county_fips_2022
        LEFT JOIN _bench_state s
          ON g.Year = s.Year
         AND g.State_Abbr = s.State_Abbr
        ORDER BY g.Year ASC, g.State_Abbr ASC, g.geo_code ASC, g.election_type ASC, g.trust_lane ASC
        """
    ).fetchall()
    post_join_rows = len(group_meta_rows)

    forensics_rows: list[dict[str, Any]] = []
    top_contest_rows: list[tuple[Any, ...]] = []
    multiseat_violations = 0

    for grow in group_meta_rows:
        (
            yr,
            st,
            gcode,
            et,
            lane,
            cfips,
            ggrain,
            clabel,
            elabel,
            strust,
            cgroup,
            res_modes_list,
            scopes_list,
            is_partial,
            partial_reasons_list,
            src_key_count,
            bench_eavs,
            bench_official,
        ) = grow
        gk = (int(yr), str(st), str(gcode), str(et), str(lane))
        contests = contests_by_group.get(gk, [])
        if not contests:
            continue

        # Pick most conservative residual reporting mode across keys in the group.
        res_mode = min(
            (str(m) for m in (res_modes_list or ["separable_explicit"])),
            key=lambda m: (_RESIDUAL_RANK.get(m, 0), m),
        )
        scopes_clean = [str(s) for s in (scopes_list or []) if s]
        contest_scope = scopes_clean[0] if len(scopes_clean) == 1 else "multi_scope"
        partial_reason = ";".join(str(r) for r in (partial_reasons_list or []) if r)

        # Multi-seat / multi-rank-summed RCV isolation + top-of-ticket precedence.
        bench_f = float(bench_official) if bench_official is not None else None
        top_c, non_pat = _select_top_contest(contests, bench_f=bench_f)
        if top_c["is_multi_seat_pattern"] and non_pat:
            multiseat_violations += 1

        top_contest_rows.append((*gk, top_c["contest_name"]))

        top_name: str = top_c["contest_name"]
        top_ballots: float = top_c["contest_ballots"]
        top_res: float | None = top_c["contest_res"]

        all_eval: float = sum(c["contest_ballots"] for c in contests)
        all_uv: float | None = sum(c["contest_uv"] for c in contests)
        all_ov: float | None = sum(c["contest_ov"] for c in contests)
        all_res: float | None = sum(c["contest_res"] for c in contests)
        # Scope write-in votes to top_contest to match top_contest_ballots_evaluated denominator.
        raw_wi: float = top_c["contest_wi"]

        # Two-sided k>=11 masking for write-in votes against top contest ballots evaluated.
        wi_denom = top_ballots
        if raw_wi == 0:
            writein_votes: float | None = 0.0
        elif raw_wi < 11 or wi_denom <= 0 or (wi_denom - raw_wi) < 11 or raw_wi >= wi_denom:
            writein_votes = None
        else:
            writein_votes = raw_wi

        top_res_rate: float | None = (top_res / top_ballots) if top_ballots > 0 else None
        all_res_rate: float | None = (all_res / all_eval) if all_eval > 0 else None

        # Reconciliation grade & ratio.
        if is_partial:
            recon_grade = "partial_cvr"
            ratio: float | None = (
                (top_ballots / bench_f) if bench_f is not None and bench_f > 0 else None
            )
        elif bench_f is None or bench_f <= 0:
            recon_grade = "unbenchmarked"
            ratio = None
        else:
            ratio = top_ballots / bench_f
            if ratio < 0.95:
                recon_grade = "undercount_partial_masked"
            elif ratio > 1.05:
                recon_grade = "overcount_quarantined"
            elif 0.99 <= ratio <= 1.01:
                recon_grade = "reconciled_strict_1pct"
            else:
                recon_grade = "reconciled_within_5pct"

        # Apply residual_reporting_mode masks.
        if res_mode == "candidate_selections_only":
            top_res = None
            top_res_rate = None
            all_uv = None
            all_ov = None
            all_res = None
            all_res_rate = None
        elif res_mode == "combined_residual_only":
            all_uv = None
            all_ov = None

        # Apply reconciliation masks.
        if recon_grade in ("partial_cvr", "undercount_partial_masked", "overcount_quarantined"):
            top_res_rate = None
            all_res_rate = None
        if recon_grade == "overcount_quarantined":
            top_res = None
            all_uv = None
            all_ov = None
            all_res = None

        reconciled_flag = enforce_trust_reconciliation(
            str(strust),
            str(strust) == "official_or_primary"
            and recon_grade in ("reconciled_strict_1pct", "reconciled_within_5pct"),
        )

        forensics_rows.append(
            {
                "Year": int(yr),
                "State_Abbr": str(st),
                "geo_code": str(gcode),
                "election_type": str(et),
                "trust_lane": str(lane),
                "county_fips_2022": cfips,
                "geo_grain": str(ggrain),
                "canonical_geo_label": str(clabel),
                "election_label": str(elabel),
                "source_trust": str(strust),
                "reconciled_vs_official": bool(reconciled_flag),
                "canonical_source_group": str(cgroup),
                "residual_reporting_mode": res_mode,
                "cvr_contest_scope": contest_scope,
                "partial_cvr_coverage": bool(is_partial),
                "partial_reason": partial_reason,
                "top_contest_name": top_name,
                "top_contest_ballots_evaluated": top_ballots,
                "top_contest_residual_votes": top_res,
                "top_contest_residual_vote_rate": top_res_rate,
                "all_contests_ballot_evaluations": all_eval,
                "all_contests_undervotes": all_uv,
                "all_contests_overvotes": all_ov,
                "all_contests_residual_votes": all_res,
                "all_contests_residual_vote_rate": all_res_rate,
                "writein_votes": writein_votes,
                "n_contests": int(len(contests)),
                "official_benchmark_votes": bench_f,
                "benchmark_eavs_turnout_tot": float(bench_eavs) if bench_eavs is not None else None,
                "reconciliation_grade": recon_grade,
                "cvr_vs_official_ratio": ratio,
                "source_r2_key_count": int(src_key_count),
            }
        )

    # Ballot-method rollup strictly on top_contest_name per PK group (coherently additive).
    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE _cvr_top_contests (
            Year BIGINT,
            State_Abbr VARCHAR,
            geo_code VARCHAR,
            election_type VARCHAR,
            trust_lane VARCHAR,
            top_contest_name VARCHAR
        )
        """
    )
    if top_contest_rows:
        con.executemany(
            "INSERT INTO _cvr_top_contests VALUES (?,?,?,?,?,?)",
            top_contest_rows,
        )

    raw_method_rows = con.execute(
        """
        SELECT
            k.Year,
            k.State_Abbr,
            k.geo_code,
            k.election_type,
            k.trust_lane,
            MIN(k.county_fips_2022) AS county_fips_2022,
            k.ballot_type,
            SUM(k.votes) AS ballots
        FROM _cvr_kept k
        INNER JOIN _cvr_top_contests t
          ON k.Year = t.Year
         AND k.State_Abbr = t.State_Abbr
         AND k.geo_code = t.geo_code
         AND k.election_type = t.election_type
         AND k.trust_lane = t.trust_lane
         AND k.contest_name = t.top_contest_name
        GROUP BY 1, 2, 3, 4, 5, 7
        ORDER BY 1, 2, 3, 4, 5, 7
        """
    ).fetchall()

    grouped_methods: dict[tuple[Any, ...], dict[str, Any]] = {}
    for yr, st, gcode, et, lane, cfips, btype, ballots in raw_method_rows:
        mgrp = _map_voting_method_group(str(btype))
        mgk = (int(yr), str(st), str(gcode), str(et), str(lane), mgrp)
        if mgk not in grouped_methods:
            grouped_methods[mgk] = {
                "Year": int(yr),
                "State_Abbr": str(st),
                "geo_code": str(gcode),
                "election_type": str(et),
                "trust_lane": str(lane),
                "voting_method_group": mgrp,
                "county_fips_2022": cfips,
                "raw_ballots_cast": 0,
            }
        grouped_methods[mgk]["raw_ballots_cast"] += int(ballots)

    method_rows = _apply_k11_and_complementary_suppression(list(grouped_methods.values()))

    forensics_table = pa.Table.from_pylist(forensics_rows, schema=CVR_FORENSICS_SCHEMA)
    methods_table = pa.Table.from_pylist(method_rows, schema=CVR_BALLOT_METHOD_SCHEMA)
    metrics = {
        "cvr_files_read": len(cvr_files),
        "cvr_exclusions_by_reason": dict(sorted(exclusion_counts.items())),
        "metadata_contest_rows_excluded": metadata_contest_rows_excluded,
        "rcv_rank_non1_rows_excluded": non1_rows,
        "rcv_files_checked": rcv_files_checked,
        "rcv_rank1_raw_votes": rcv_raw_votes,
        "rcv_rank1_retained_votes": rcv_retained_votes,
        "multiseat_violations": multiseat_violations,
        "benchmark_pre_join_rows": pre_join_rows,
        "benchmark_post_join_rows": post_join_rows,
    }
    return forensics_table, methods_table, metrics


def _build_enr_rollup(
    con: duckdb.DuckDBPyConnection,
    enr_files: Sequence[Path],
) -> tuple[pa.Table, dict[str, Any]]:
    """Build ``silver_enr_ballot_mode_rollup`` with conditional TOTAL drop & party preservation."""
    empty_enr = pa.Table.from_pylist([], schema=ENR_BALLOT_MODE_SCHEMA)
    if not enr_files:
        return (
            empty_enr,
            {
                "enr_files_read": 0,
                "summary_rows_retained": 0,
                "coexisting_total_and_split_count": 0,
                "fusion_party_double_count_violations": 0,
                "enr_exclusions_by_reason": {},
            },
        )

    file_list_sql = "[" + ", ".join(_sql_str(str(p)) for p in enr_files) + "]"
    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE _enr_raw AS
        SELECT
            CAST(source_r2_key AS VARCHAR) AS source_r2_key,
            COALESCE(CAST(source_trust AS VARCHAR), '') AS source_trust,
            COALESCE(CAST(election_name AS VARCHAR), '') AS election_name,
            COALESCE(CAST(election_date AS VARCHAR), '') AS election_date,
            COALESCE(CAST(state_abbr AS VARCHAR), '') AS state_abbr,
            COALESCE(CAST(jurisdiction_name AS VARCHAR), '') AS jurisdiction_name,
            COALESCE(CAST(contest_name AS VARCHAR), '') AS contest_name,
            COALESCE(CAST(contest_type AS VARCHAR), '') AS contest_type,
            COALESCE(CAST(choice_name AS VARCHAR), '') AS choice_name,
            COALESCE(CAST(party AS VARCHAR), '') AS party,
            COALESCE(CAST(vote_type AS VARCHAR), '') AS vote_type,
            COALESCE(CAST(votes AS BIGINT), 0) AS votes,
            CAST(precincts_participating AS BIGINT) AS precincts_participating,
            CAST(precincts_reported AS BIGINT) AS precincts_reported,
            COALESCE(CAST(is_summary AS BOOLEAN), FALSE) AS is_summary
        FROM read_parquet({file_list_sql}, union_by_name=true)
        WHERE is_summary IS FALSE
        """
    )

    # Resolve geo/cycle/trust per unique (source_r2_key, election_name, election_date, state, jur).
    meta_combos = con.execute(
        """
        SELECT DISTINCT
            source_r2_key, source_trust, election_name, election_date, state_abbr, jurisdiction_name
        FROM _enr_raw
        ORDER BY 1, 2, 3, 4, 5, 6
        """
    ).fetchall()

    exclusion_counts: Counter[str] = Counter()
    resolved_rows: list[tuple[Any, ...]] = []
    for srk, strust_raw, ename, edate_raw, st_raw, jname in meta_combos:
        trust = infer_source_trust(srk, existing_trust=strust_raw or None)
        norm_date = _normalize_enr_date(edate_raw)
        geo = resolve_silver_geo(
            srk,
            election_label=f"{ename} {norm_date or edate_raw}".strip(),
            jurisdiction_name=jname,
            state_abbr=st_raw,
        )
        eff_date = (norm_date or geo.election_date or "").strip() or "unknown"
        eff_year = (
            int(eff_date[:4])
            if len(eff_date) >= 4 and eff_date[:4].isdigit()
            else geo.election_year
        )
        if eff_year is None or not geo.geo_code or not geo.state_abbr:
            exclusion_counts["unresolved_year_or_geo"] += 1
            continue
        resolved_rows.append(
            (
                srk,
                strust_raw,
                ename,
                edate_raw,
                st_raw,
                jname,
                int(eff_year),
                str(geo.state_abbr),
                str(geo.geo_code),
                str(eff_date),
                str(geo.election_type or "unknown"),
                geo.county_fips_2022,
                str(geo.geo_grain),
                str(geo.canonical_geo_label),
                str(trust),
            )
        )

    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE _enr_meta_map (
            source_r2_key VARCHAR,
            raw_source_trust VARCHAR,
            election_name VARCHAR,
            raw_election_date VARCHAR,
            raw_state_abbr VARCHAR,
            jurisdiction_name VARCHAR,
            Year BIGINT,
            State_Abbr VARCHAR,
            geo_code VARCHAR,
            election_date VARCHAR,
            election_type VARCHAR,
            county_fips_2022 VARCHAR,
            geo_grain VARCHAR,
            canonical_geo_label VARCHAR,
            source_trust VARCHAR
        )
        """
    )
    if resolved_rows:
        con.executemany(
            "INSERT INTO _enr_meta_map VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            resolved_rows,
        )

    vt_vals = [str(r[0]) for r in con.execute("SELECT DISTINCT vote_type FROM _enr_raw").fetchall()]
    vt_map_rows = [(v, *_map_enr_vote_type(v)) for v in sorted(vt_vals)]
    con.execute(
        "CREATE OR REPLACE TEMP TABLE _enr_vt_map ("
        "raw_vt VARCHAR, is_total BOOLEAN, vt_canon VARCHAR)"
    )
    if vt_map_rows:
        con.executemany("INSERT INTO _enr_vt_map VALUES (?,?,?)", vt_map_rows)

    ct_vals = [
        str(r[0]) for r in con.execute("SELECT DISTINCT contest_type FROM _enr_raw").fetchall()
    ]
    ct_map_rows = [(c, _map_contest_category(c)) for c in sorted(ct_vals)]
    con.execute(
        "CREATE OR REPLACE TEMP TABLE _enr_ct_map (raw_ct VARCHAR, contest_category VARCHAR)"
    )
    if ct_map_rows:
        con.executemany("INSERT INTO _enr_ct_map VALUES (?,?)", ct_map_rows)

    # First sum precincts within each source_r2_key, keeping party intact for fusion lines.
    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE _enr_file_choice AS
        SELECT
            m.Year,
            m.State_Abbr,
            m.geo_code,
            m.election_date,
            m.election_type,
            m.county_fips_2022,
            m.geo_grain,
            m.canonical_geo_label,
            m.source_trust,
            r.source_r2_key,
            c.contest_category,
            lower(trim(r.contest_name)) AS contest_key,
            lower(trim(r.choice_name)) AS choice_key,
            lower(trim(r.party)) AS party_key,
            v.is_total,
            v.vt_canon AS vote_type_canonical,
            SUM(r.votes) AS votes,
            MAX(r.precincts_participating) AS precincts_participating,
            MAX(r.precincts_reported) AS precincts_reported
        FROM _enr_raw r
        INNER JOIN _enr_meta_map m
          ON r.source_r2_key = m.source_r2_key
         AND r.source_trust = m.raw_source_trust
         AND r.election_name = m.election_name
         AND r.election_date = m.raw_election_date
         AND r.state_abbr = m.raw_state_abbr
         AND r.jurisdiction_name = m.jurisdiction_name
        INNER JOIN _enr_vt_map v ON r.vote_type = v.raw_vt
        INNER JOIN _enr_ct_map c ON r.contest_type = c.raw_ct
        GROUP BY 1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16
        """
    )

    # Conditional TOTAL drop within each (source_r2_key, geo, date, contest, choice, party).
    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE _enr_no_intra_total AS
        SELECT *
        FROM (
            SELECT
                *,
                BOOL_OR(NOT is_total) OVER (
                    PARTITION BY source_r2_key, geo_code, election_date,
                                 contest_key, choice_key, party_key
                ) AS file_has_split
            FROM _enr_file_choice
        )
        WHERE NOT (is_total AND file_has_split)
        """
    )

    # Cross-file dedup keeping highest-trust, split-mode, completeness winner per choice+party+mode.
    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE _enr_dedup AS
        SELECT *
        FROM (
            SELECT
                *,
                ROW_NUMBER() OVER (
                    PARTITION BY geo_code, election_date, contest_key, choice_key,
                                 party_key, vote_type_canonical
                    ORDER BY
                        (CASE source_trust
                            WHEN 'official_or_primary' THEN 3
                            WHEN 'civic_or_academic_reference' THEN 2
                            ELSE 1
                         END) DESC,
                        (CASE WHEN file_has_split THEN 1 ELSE 0 END) DESC,
                        (CASE
                            WHEN COALESCE(precincts_participating, 0) > 0
                             AND COALESCE(precincts_reported, 0)
                                 >= COALESCE(precincts_participating, 0)
                            THEN 1 ELSE 0
                         END) DESC,
                        COALESCE(precincts_reported, -1) DESC,
                        votes DESC,
                        source_r2_key ASC
                ) AS rn
            FROM _enr_no_intra_total
        )
        WHERE rn = 1
        """
    )

    # Cross-file conditional TOTAL drop if another file provided split modes for same choice+party.
    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE _enr_clean AS
        SELECT *
        FROM (
            SELECT
                *,
                BOOL_OR(vote_type_canonical <> 'all_modes_unsplit') OVER (
                    PARTITION BY geo_code, election_date, contest_key, choice_key, party_key
                ) AS any_split
            FROM _enr_dedup
        )
        WHERE NOT (vote_type_canonical = 'all_modes_unsplit' AND any_split)
        """
    )

    coexist_count = int(
        con.execute(
            """
            SELECT COUNT(*) FROM (
                SELECT geo_code, election_date, contest_key, choice_key, party_key
                FROM _enr_clean
                GROUP BY 1, 2, 3, 4, 5
                HAVING BOOL_OR(vote_type_canonical = 'all_modes_unsplit')
                   AND BOOL_OR(vote_type_canonical <> 'all_modes_unsplit')
            )
            """
        ).fetchall()[0][0]
    )
    fusion_dup_count = int(
        con.execute(
            """
            SELECT COUNT(*) FROM (
                SELECT
                    geo_code, election_date, contest_key,
                    choice_key, party_key, vote_type_canonical
                FROM _enr_clean
                GROUP BY 1, 2, 3, 4, 5, 6
                HAVING COUNT(*) > 1
            )
            """
        ).fetchall()[0][0]
    )

    enr_rows = con.execute(
        """
        SELECT
            Year,
            State_Abbr,
            geo_code,
            election_date,
            election_type,
            contest_category,
            vote_type_canonical,
            source_trust,
            MIN(county_fips_2022) AS county_fips_2022,
            MIN(geo_grain) AS geo_grain,
            MIN(canonical_geo_label) AS canonical_geo_label,
            CAST(SUM(votes) AS BIGINT) AS total_votes,
            CAST(COUNT(DISTINCT contest_key) AS BIGINT) AS n_contests,
            MAX(precincts_participating) AS precincts_participating,
            MAX(precincts_reported) AS precincts_reported,
            (
                COALESCE(MAX(precincts_participating), 0) > 0
                AND COALESCE(MAX(precincts_reported), 0)
                    >= COALESCE(MAX(precincts_participating), 0)
            ) AS is_certified_complete,
            CAST(COUNT(DISTINCT source_r2_key) AS BIGINT) AS source_r2_key_count
        FROM _enr_clean
        GROUP BY 1, 2, 3, 4, 5, 6, 7, 8
        ORDER BY 1, 2, 3, 4, 5, 6, 7, 8
        """
    ).fetchall()

    table = pa.Table.from_pylist(
        [
            {
                "Year": int(r[0]),
                "State_Abbr": str(r[1]),
                "geo_code": str(r[2]),
                "election_date": str(r[3]),
                "election_type": str(r[4]),
                "contest_category": str(r[5]),
                "vote_type_canonical": str(r[6]),
                "source_trust": str(r[7]),
                "county_fips_2022": r[8],
                "geo_grain": str(r[9]),
                "canonical_geo_label": str(r[10]),
                "total_votes": int(r[11]),
                "n_contests": int(r[12]),
                "precincts_participating": int(r[13]) if r[13] is not None else None,
                "precincts_reported": int(r[14]) if r[14] is not None else None,
                "is_certified_complete": bool(r[15]),
                "source_r2_key_count": int(r[16]),
            }
            for r in enr_rows
        ],
        schema=ENR_BALLOT_MODE_SCHEMA,
    )
    metrics = {
        "enr_files_read": len(enr_files),
        "summary_rows_retained": 0,
        "coexisting_total_and_split_count": coexist_count,
        "fusion_party_double_count_violations": fusion_dup_count,
        "enr_exclusions_by_reason": dict(sorted(exclusion_counts.items())),
    }
    return table, metrics


def _build_pdf_summary_agg(
    con: duckdb.DuckDBPyConnection,
    pdf_summary_files: Sequence[Path],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Aggregate official audit/canvass PDF counts from ``*_summary.parquet`` ONLY."""
    if not pdf_summary_files:
        return (
            [],
            {
                "pdf_summary_files_read": 0,
                "nationscape_rows_excluded": 0,
                "nationscape_rows_retained": 0,
                "non_official_pdf_rows_excluded": 0,
                "pdf_dups_removed": 0,
                "pdf_exclusions_by_reason": {},
            },
        )
    for p in pdf_summary_files:
        if not p.name.endswith("_summary.parquet"):
            raise ValueError(f"Refusing non-summary PDF Parquet: {p.name}")

    file_list_sql = "[" + ", ".join(_sql_str(str(p)) for p in pdf_summary_files) + "]"
    raw_rows = con.execute(
        f"""
        SELECT
            COALESCE(CAST(source_r2_key AS VARCHAR), '') AS source_r2_key,
            COALESCE(CAST(source_sha256 AS VARCHAR), '') AS source_sha256,
            COALESCE(CAST(source_group AS VARCHAR), '') AS source_group,
            COALESCE(CAST(source_trust AS VARCHAR), '') AS source_trust,
            COALESCE(CAST(doc_category AS VARCHAR), '') AS doc_category,
            COALESCE(CAST(pii_flagged AS BOOLEAN), FALSE) AS pii_flagged,
            COALESCE(CAST(detected_years_json AS VARCHAR), '') AS detected_years_json,
            COALESCE(CAST(title_preview AS VARCHAR), '') AS title_preview
        FROM read_parquet({file_list_sql}, union_by_name=true)
        ORDER BY source_r2_key ASC, source_sha256 ASC
        """
    ).fetchall()

    seen_sha: set[str] = set()
    nationscape_excluded = 0
    non_official_excluded = 0
    pdf_dups_removed = 0
    exclusion_counts: Counter[str] = Counter()
    agg: dict[tuple[int, str, str, str], dict[str, Any]] = {}

    for srk, sha, sgroup, strust_raw, doc_cat, pii_flagged, years_json, title in raw_rows:
        haystack = f"{srk} {sgroup}".lower()
        if any(marker in haystack for marker in _EXCLUDED_SURVEY_MARKERS):
            nationscape_excluded += 1
            continue
        if pii_flagged:
            exclusion_counts["pii_flagged"] += 1
            continue
        trust = infer_source_trust(srk, existing_trust=strust_raw or None, source_group=sgroup)
        if trust != "official_or_primary":
            non_official_excluded += 1
            continue
        if "::" in srk and sha.strip():
            member_part = srk.split("::", 1)[1].strip().lower()
            dedup_key = f"{sha.strip().lower()}::{member_part}"
        else:
            dedup_key = sha.strip().lower() if sha.strip() else srk.strip().lower()
        if dedup_key in seen_sha:
            pdf_dups_removed += 1
            continue
        seen_sha.add(dedup_key)

        geo = resolve_silver_geo(srk, election_label=title)
        if (not geo.state_abbr or not geo.geo_code) and (
            "nealmcb_auditcenter" in srk.lower() or "state of colorado" in title.lower()
        ):
            geo = resolve_silver_geo(srk, election_label=title, state_abbr="CO")
        eff_year = geo.election_year
        if eff_year is None and years_json:
            yrs = [int(y) for y in _YEAR_IN_JSON_RE.findall(years_json)]
            if yrs:
                eff_year = max(yrs)
        if eff_year is None or not geo.geo_code or not geo.state_abbr:
            exclusion_counts["unresolved_year_or_geo"] += 1
            continue

        pk = (
            int(eff_year),
            str(geo.state_abbr),
            str(geo.geo_code),
            str(geo.election_type or "unknown"),
        )
        if pk not in agg:
            agg[pk] = {
                "Year": pk[0],
                "State_Abbr": pk[1],
                "geo_code": pk[2],
                "election_type": pk[3],
                "county_fips_2022": geo.county_fips_2022,
                "geo_grain": str(geo.geo_grain),
                "canonical_geo_label": str(geo.canonical_geo_label),
                "official_pdf_doc_count": 0,
                "official_audit_pdf_count": 0,
                "official_canvass_pdf_count": 0,
            }
        agg[pk]["official_pdf_doc_count"] += 1
        cat_low = str(doc_cat).strip().lower()
        srk_low = str(srk).lower()
        if cat_low == "post_election_audit" or "audit" in srk_low:
            agg[pk]["official_audit_pdf_count"] += 1
        if cat_low == "canvass_or_reconciliation" or "canvass" in srk_low:
            agg[pk]["official_canvass_pdf_count"] += 1

    rows = [agg[k] for k in sorted(agg.keys())]
    metrics = {
        "pdf_summary_files_read": len(pdf_summary_files),
        "nationscape_rows_excluded": nationscape_excluded,
        "nationscape_rows_retained": 0,
        "non_official_pdf_rows_excluded": non_official_excluded,
        "pdf_dups_removed": pdf_dups_removed,
        "pdf_exclusions_by_reason": dict(sorted(exclusion_counts.items())),
    }
    return rows, metrics


def _build_coverage_rollup(
    forensics_table: pa.Table,
    enr_table: pa.Table,
    pdf_rows: Sequence[Mapping[str, Any]],
) -> pa.Table:
    """Combine CVR, ENR, and official PDF coverage at ``(Year, State_Abbr, geo_code, type)``."""
    buckets: dict[tuple[int, str, str, str], dict[str, Any]] = {}

    def _ensure_bucket(
        pk: tuple[int, str, str, str],
        cfips: str | None,
        grain: str,
        label: str,
    ) -> dict[str, Any]:
        if pk not in buckets:
            buckets[pk] = {
                "Year": pk[0],
                "State_Abbr": pk[1],
                "geo_code": pk[2],
                "election_type": pk[3],
                "county_fips_2022": cfips,
                "geo_grain": grain,
                "canonical_geo_label": label,
                "has_official_cvr": False,
                "has_mirror_cvr": False,
                "_cvr_best_rank": (-1, ""),
                "cvr_residual_reporting_mode": None,
                "cvr_reconciliation_grade": None,
                "has_enr": False,
                "enr_is_certified_complete": False,
                "enr_has_ballot_modes": False,
                "official_pdf_doc_count": 0,
                "official_audit_pdf_count": 0,
                "official_canvass_pdf_count": 0,
            }
        else:
            b = buckets[pk]
            if b["county_fips_2022"] is None and cfips is not None:
                b["county_fips_2022"] = cfips
            if not b["geo_grain"] and grain:
                b["geo_grain"] = grain
            if not b["canonical_geo_label"] and label:
                b["canonical_geo_label"] = label
        return buckets[pk]

    for row in forensics_table.to_pylist():
        pk = (
            int(row["Year"]),
            str(row["State_Abbr"]),
            str(row["geo_code"]),
            str(row["election_type"]),
        )
        b = _ensure_bucket(
            pk, row["county_fips_2022"], str(row["geo_grain"]), str(row["canonical_geo_label"])
        )
        lane = str(row["trust_lane"])
        if lane == "official":
            b["has_official_cvr"] = True
        elif lane == "third_party_mirror":
            b["has_mirror_cvr"] = True
        rank = (
            _TRUST_RANK.get(str(row["source_trust"]), 0),
            _RECON_RANK.get(str(row["reconciliation_grade"]), 0),
        )
        if rank > b["_cvr_best_rank"]:
            b["_cvr_best_rank"] = rank
            b["cvr_residual_reporting_mode"] = str(row["residual_reporting_mode"])
            b["cvr_reconciliation_grade"] = str(row["reconciliation_grade"])

    for row in enr_table.to_pylist():
        pk = (
            int(row["Year"]),
            str(row["State_Abbr"]),
            str(row["geo_code"]),
            str(row["election_type"]),
        )
        b = _ensure_bucket(
            pk, row["county_fips_2022"], str(row["geo_grain"]), str(row["canonical_geo_label"])
        )
        b["has_enr"] = True
        if row["is_certified_complete"]:
            b["enr_is_certified_complete"] = True
        if str(row["vote_type_canonical"]) != "all_modes_unsplit":
            b["enr_has_ballot_modes"] = True

    for row in pdf_rows:
        pk = (
            int(row["Year"]),
            str(row["State_Abbr"]),
            str(row["geo_code"]),
            str(row["election_type"]),
        )
        b = _ensure_bucket(
            pk, row["county_fips_2022"], str(row["geo_grain"]), str(row["canonical_geo_label"])
        )
        b["official_pdf_doc_count"] += int(row["official_pdf_doc_count"])
        b["official_audit_pdf_count"] += int(row["official_audit_pdf_count"])
        b["official_canvass_pdf_count"] += int(row["official_canvass_pdf_count"])

    out_rows = []
    for pk in sorted(buckets.keys()):
        item = dict(buckets[pk])
        item.pop("_cvr_best_rank", None)
        out_rows.append(item)
    return pa.Table.from_pylist(out_rows, schema=COVERAGE_SCHEMA)


def validate_rollups_and_gates(
    stage_dir: Path,
    manifest: Mapping[str, Any],
    *,
    build_metrics: Mapping[str, Any],
    canary_targets: bool = False,
) -> dict[str, dict[str, Any]]:
    """Run all 10 fail-closed gates on staged Parquets and manifest; raise ``RollupGateError``."""
    gates: dict[str, dict[str, Any]] = {}
    max_bytes = MAX_CANARY_PARQUET_BYTES if canary_targets else MAX_FULL_PARQUET_BYTES
    tables_by_name: dict[str, pa.Table] = {}
    entries_by_name = {str(e.get("table_name")): e for e in (manifest.get("artifacts") or [])}

    # Gate 1: Schema & non-null unique PKs.
    g1_errors: list[str] = []
    for tname, fname, expected_schema, pk_cols in TABLE_SPECS:
        pq_path = stage_dir / fname
        if not pq_path.is_file():
            g1_errors.append(f"missing parquet {fname}")
            continue
        try:
            tbl = pq.read_table(pq_path)
        except (pa.ArrowInvalid, OSError) as exc:
            g1_errors.append(f"unreadable parquet {fname}: {type(exc).__name__}")
            continue
        tables_by_name[tname] = tbl
        if tbl.column_names != expected_schema.names:
            g1_errors.append(
                f"{fname} columns mismatch: got {tbl.column_names}, "
                f"expected {expected_schema.names}"
            )
            continue
        for col in tbl.column_names:
            if col.startswith("eavs_"):
                g1_errors.append(f"{fname} contains forbidden eavs_ column {col}")
            if col in ("precinct_name", "ballot_type"):
                g1_errors.append(f"{fname} contains forbidden raw grain column {col}")
        rows = tbl.to_pylist()
        seen_pks: set[tuple[Any, ...]] = set()
        for idx, r in enumerate(rows):
            pk_vals = tuple(r[c] for c in pk_cols)
            if any(
                v is None or (isinstance(v, str) and not v.strip())
                for c, v in zip(pk_cols, pk_vals, strict=True)
            ):
                pk_map = dict(zip(pk_cols, pk_vals, strict=True))
                g1_errors.append(f"{fname} row {idx} has null/blank PK {pk_map}")
                break
            if tname == ENR_BALLOT_MODE_TABLE and not _ENR_DATE_RE.fullmatch(
                str(r["election_date"])
            ):
                g1_errors.append(f"{fname} row {idx} invalid election_date={r['election_date']!r}")
                break
            if pk_vals in seen_pks:
                g1_errors.append(f"{fname} duplicate PK {pk_vals}")
                break
            seen_pks.add(pk_vals)
    gates["gate_01_schema_and_pks"] = {"passed": not g1_errors, "errors": g1_errors}

    # Gate 2: Single-file size & host-path leak guard.
    g2_errors: list[str] = []
    for tname, fname, _, _ in TABLE_SPECS:
        pq_path = stage_dir / fname
        if not pq_path.is_file():
            continue
        sz = pq_path.stat().st_size
        if sz > max_bytes:
            g2_errors.append(f"{fname} size {sz} exceeds limit {max_bytes}")
        tbl = tables_by_name.get(tname)
        if tbl is not None:
            for field in tbl.schema:
                if pa.types.is_string(field.type) or pa.types.is_large_string(field.type):
                    for val in tbl[field.name].to_pylist():
                        if val is not None:
                            hits = _check_value_leaks(str(val), f"{fname}.{field.name}")
                            if hits:
                                g2_errors.extend(hits[:2])
                                break
    manifest_leaks = _check_value_leaks(manifest, "mirror_manifest.json")
    g2_errors.extend(manifest_leaks[:5])
    gates["gate_02_size_and_leak_guard"] = {"passed": not g2_errors, "errors": g2_errors}

    # Gate 3: ODCS source_trust & non-pooling.
    g3_errors: list[str] = []
    for tname in (CVR_FORENSICS_TABLE, ENR_BALLOT_MODE_TABLE):
        tbl = tables_by_name.get(tname)
        if tbl is None:
            continue
        for idx, r in enumerate(tbl.to_pylist()):
            st = r["source_trust"]
            if st not in VALID_SOURCE_TRUST_VALUES:
                g3_errors.append(f"{tname} row {idx} invalid source_trust={st!r}")
                break
            if tname == CVR_FORENSICS_TABLE:
                expected_lane = _TRUST_TO_LANE.get(st)
                if r["trust_lane"] != expected_lane:
                    g3_errors.append(
                        f"{tname} row {idx} pooled trust_lane={r['trust_lane']!r} vs {st!r}"
                    )
                    break
                if st == "unverified_third_party_mirror" and r["reconciled_vs_official"]:
                    g3_errors.append(
                        f"{tname} row {idx} unverified mirror has reconciled_vs_official=True"
                    )
                    break
    gates["gate_03_trust_and_non_pooling"] = {"passed": not g3_errors, "errors": g3_errors}

    # Gate 4: Zero fake 0.0% residual fabrication.
    g4_errors: list[str] = []
    ftbl = tables_by_name.get(CVR_FORENSICS_TABLE)
    if ftbl is not None:
        for idx, r in enumerate(ftbl.to_pylist()):
            mode = r["residual_reporting_mode"]
            if mode not in VALID_RESIDUAL_MODES:
                g4_errors.append(f"row {idx} invalid residual_reporting_mode={mode!r}")
                break
            if mode == "candidate_selections_only":
                for col in (
                    "top_contest_residual_votes",
                    "top_contest_residual_vote_rate",
                    "all_contests_undervotes",
                    "all_contests_overvotes",
                    "all_contests_residual_votes",
                    "all_contests_residual_vote_rate",
                ):
                    if r[col] is not None:
                        g4_errors.append(f"row {idx} candidate_selections_only has non-null {col}")
                        break
            elif mode == "combined_residual_only":
                for col in ("all_contests_undervotes", "all_contests_overvotes"):
                    if r[col] is not None:
                        g4_errors.append(f"row {idx} combined_residual_only has non-null {col}")
                        break
    gates["gate_04_no_fake_zero_residual"] = {"passed": not g4_errors, "errors": g4_errors}

    # Gate 5: RCV rank-1 conservation & multi-seat isolation.
    g5_errors: list[str] = []
    if int(build_metrics.get("rcv_rank1_raw_votes", 0)) != int(
        build_metrics.get("rcv_rank1_retained_votes", 0)
    ):
        g5_errors.append(
            "RCV rank-1 conservation mismatch: "
            f"raw={build_metrics.get('rcv_rank1_raw_votes')} vs "
            f"retained={build_metrics.get('rcv_rank1_retained_votes')}"
        )
    if int(build_metrics.get("multiseat_violations", 0)) > 0:
        g5_errors.append(f"multiseat_violations={build_metrics.get('multiseat_violations')}")
    gates["gate_05_rcv_conservation_and_multiseat"] = {"passed": not g5_errors, "errors": g5_errors}

    # Gate 6: Two-sided k>=11 + 2D complementary suppression.
    g6_errors: list[str] = []
    mtbl = tables_by_name.get(CVR_BALLOT_METHOD_TABLE)
    if mtbl is not None:
        by_gk: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
        for r in mtbl.to_pylist():
            gk = tuple(r[c] for c in CVR_FORENSICS_PK)
            by_gk.setdefault(gk, []).append(r)
        for gk, grp in by_gk.items():
            sup_cnt = sum(1 for r in grp if r["is_suppressed"])
            if len(grp) >= 2 and sup_cnt == 1:
                g6_errors.append(f"ballot_method single-suppressed cell in multi-method group {gk}")
                break
            for r in grp:
                tot = int(r["county_total_ballots"])
                bc = r["ballots_cast"]
                bs = r["ballot_share"]
                sr = str(r["suppression_reason"])
                if sr not in VALID_SUPPRESSION_REASONS:
                    g6_errors.append(f"invalid suppression_reason={sr!r} in {gk}")
                    break
                if r["is_suppressed"]:
                    if bc is not None or bs is not None:
                        g6_errors.append(f"suppressed row in {gk} leaks count/share")
                        break
                else:
                    if bc is None:
                        g6_errors.append(f"unsuppressed row in {gk} has null ballots_cast")
                        break
                    if 0 < int(bc) < 11 or 0 < (tot - int(bc)) < 11:
                        g6_errors.append(f"unmasked k<11 cell in {gk}: ballots={bc}, total={tot}")
                        break
                    if tot < 100 and bs is not None:
                        g6_errors.append(f"ballot_share emitted when total={tot} < 100 in {gk}")
                        break
    if ftbl is not None:
        for idx, r in enumerate(ftbl.to_pylist()):
            wi = r["writein_votes"]
            if wi is None or float(wi) == 0.0:
                continue
            denom = (
                r["top_contest_ballots_evaluated"] or r["all_contests_ballot_evaluations"] or 0.0
            )
            if 0 < float(wi) < 11 or float(denom) <= 0 or (float(denom) - float(wi)) < 11:
                g6_errors.append(
                    f"forensics row {idx} unmasked writein_votes={wi} vs denom={denom}"
                )
                break
    gates["gate_06_k11_and_complementary_suppression"] = {
        "passed": not g6_errors,
        "errors": g6_errors,
    }

    # Gate 7: Reconciliation bounds & zero EAVS fanout.
    g7_errors: list[str] = []
    bench_metrics = build_metrics.get("benchmarks") or {}
    for dup_key in ("eavs_county_dups", "medsl_county_dups", "state_dups"):
        if int(bench_metrics.get(dup_key, 0)) > 0:
            g7_errors.append(
                f"benchmark duplicate key detected: {dup_key}={bench_metrics[dup_key]}"
            )
    if int(build_metrics.get("benchmark_pre_join_rows", 0)) != int(
        build_metrics.get("benchmark_post_join_rows", 0)
    ):
        g7_errors.append(
            "benchmark join fanout: "
            f"pre={build_metrics.get('benchmark_pre_join_rows')} "
            f"vs post={build_metrics.get('benchmark_post_join_rows')}"
        )
    if ftbl is not None:
        for idx, r in enumerate(ftbl.to_pylist()):
            grade = r["reconciliation_grade"]
            if grade in ("partial_cvr", "undercount_partial_masked", "overcount_quarantined"):
                if r["top_contest_residual_vote_rate"] is not None:
                    g7_errors.append(
                        f"row {idx} grade={grade} leaks top_contest_residual_vote_rate"
                    )
                    break
                if r["all_contests_residual_vote_rate"] is not None:
                    g7_errors.append(
                        f"row {idx} grade={grade} leaks all_contests_residual_vote_rate"
                    )
                    break
            if grade == "overcount_quarantined":
                for col in (
                    "top_contest_residual_votes",
                    "all_contests_undervotes",
                    "all_contests_overvotes",
                    "all_contests_residual_votes",
                ):
                    if r[col] is not None:
                        g7_errors.append(f"row {idx} overcount_quarantined leaks {col}")
                        break
                if r["reconciled_vs_official"]:
                    g7_errors.append(f"row {idx} overcount_quarantined marked reconciled")
                    break
    gates["gate_07_reconciliation_and_no_eavs_fanout"] = {
        "passed": not g7_errors,
        "errors": g7_errors,
    }

    # Gate 8: ENR no-double-count & certification.
    g8_errors: list[str] = []
    if int(build_metrics.get("summary_rows_retained", 0)) > 0:
        g8_errors.append(f"ENR retained is_summary rows: {build_metrics['summary_rows_retained']}")
    if int(build_metrics.get("coexisting_total_and_split_count", 0)) > 0:
        g8_errors.append(
            "ENR TOTAL coexists with split modes: "
            f"{build_metrics['coexisting_total_and_split_count']}"
        )
    if int(build_metrics.get("fusion_party_double_count_violations", 0)) > 0:
        g8_errors.append(
            "ENR fusion party double-count violations: "
            f"{build_metrics['fusion_party_double_count_violations']}"
        )
    etbl = tables_by_name.get(ENR_BALLOT_MODE_TABLE)
    if etbl is not None:
        for idx, r in enumerate(etbl.to_pylist()):
            pp = r["precincts_participating"]
            pr = r["precincts_reported"]
            cert = bool(r["is_certified_complete"])
            expected_cert = pp is not None and int(pp) > 0 and pr is not None and int(pr) >= int(pp)
            if cert != expected_cert:
                g8_errors.append(
                    f"ENR row {idx} bad is_certified_complete={cert} for pp={pp}, pr={pr}"
                )
                break
    gates["gate_08_enr_no_double_count_and_cert"] = {
        "passed": not g8_errors,
        "errors": g8_errors,
    }

    # Gate 9: Private-enclave & Nationscape/layout-tables zero leakage.
    g9_errors: list[str] = []
    input_keys = [str(k) for k in (build_metrics.get("input_silver_r2_keys") or [])]
    for k in input_keys:
        if "silver_private/" in k:
            g9_errors.append(f"private enclave key read: {k}")
        if k.endswith("_tables.parquet"):
            g9_errors.append(f"pdf tables parquet read: {k}")
    if int(build_metrics.get("nationscape_rows_retained", 0)) > 0:
        g9_errors.append(f"nationscape rows retained: {build_metrics['nationscape_rows_retained']}")
    gates["gate_09_private_enclave_and_nationscape_exclusion"] = {
        "passed": not g9_errors,
        "errors": g9_errors,
    }

    # Gate 10: Determinism contract & MIRROR_KEY_RE compliance.
    g10_errors: list[str] = []
    if len(entries_by_name) != len(TABLE_SPECS):
        g10_errors.append(f"manifest artifact count {len(entries_by_name)} != {len(TABLE_SPECS)}")
    for tname, fname, _, _ in TABLE_SPECS:
        ent = entries_by_name.get(tname)
        if not ent:
            g10_errors.append(f"manifest missing entry for {tname}")
            continue
        mkey = str(ent.get("mirror_key") or "")
        if not MIRROR_KEY_RE.fullmatch(mkey):
            g10_errors.append(f"invalid mirror_key {mkey!r}")
        pq_path = stage_dir / fname
        if pq_path.is_file():
            sha_hex, md5_hex, size_bytes = sha256_and_md5_file(pq_path)
            if (
                ent.get("sha256") != sha_hex
                or ent.get("md5") != md5_hex
                or ent.get("size_bytes") != size_bytes
            ):
                g10_errors.append(f"manifest hash/size mismatch for {fname}")
            if mkey != f"raw/dad_data_mirrors/{sha_hex}/{fname}":
                g10_errors.append(f"mirror_key mismatch for {fname}: {mkey!r}")
    if build_metrics.get("determinism_mismatches"):
        g10_errors.append(f"determinism mismatches: {build_metrics['determinism_mismatches']}")
    gates["gate_10_determinism_and_mirror_key_re"] = {
        "passed": not g10_errors,
        "errors": g10_errors,
    }

    failed = [name for name, res in gates.items() if not res["passed"]]
    if failed:
        raise RollupGateError(f"Fail-closed gates failed: {', '.join(failed)}", gates)
    return gates


def build_rollups_from_local_files(
    *,
    cvr_files: Sequence[tuple[str, Path]],
    enr_files: Sequence[Path],
    pdf_summary_files: Sequence[Path],
    benchmark_paths: Mapping[str, Path],
    mirror_stage_dir: Path,
    canary_targets: bool = False,
    input_silver_r2_keys: Sequence[str] = (),
    catalog_release_ordinal: int = MIN_CATALOG_RELEASE_ORDINAL,
) -> dict[str, Any]:
    """Build all 4 Tier-C mirror Parquets locally, run all 10 gates, and write manifest."""
    t0 = time.monotonic()
    mirror_stage_dir.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(database=":memory:")
    try:
        _configure_duckdb(con)
        bench_metrics = _load_benchmark_tables(con, benchmark_paths)
        forensics_tbl, methods_tbl, cvr_metrics = _build_cvr_rollups(con, cvr_files)
        enr_tbl, enr_metrics = _build_enr_rollup(con, enr_files)
        pdf_rows, pdf_metrics = _build_pdf_summary_agg(con, pdf_summary_files)
        coverage_tbl = _build_coverage_rollup(forensics_tbl, enr_tbl, pdf_rows)
    finally:
        con.close()

    tables = {
        CVR_FORENSICS_TABLE: forensics_tbl,
        CVR_BALLOT_METHOD_TABLE: methods_tbl,
        ENR_BALLOT_MODE_TABLE: enr_tbl,
        COVERAGE_TABLE: coverage_tbl,
    }
    artifacts: list[dict[str, Any]] = []
    for tname, fname, schema, _ in TABLE_SPECS:
        out_path = mirror_stage_dir / fname
        _write_table_deterministic(tables[tname], out_path, schema)
        sha_hex, md5_hex, size_bytes = sha256_and_md5_file(out_path)
        artifacts.append(
            {
                "table_name": tname,
                "filename": fname,
                "sha256": sha_hex,
                "md5": md5_hex,
                "size_bytes": size_bytes,
                "row_count": int(tables[tname].num_rows),
                "mirror_key": f"raw/dad_data_mirrors/{sha_hex}/{fname}",
            }
        )

    build_metrics: dict[str, Any] = {
        "benchmarks": bench_metrics,
        **cvr_metrics,
        **enr_metrics,
        **pdf_metrics,
        "input_silver_r2_keys": sorted(str(k) for k in input_silver_r2_keys),
        "determinism_mismatches": [],
    }
    manifest: dict[str, Any] = {
        "schema_version": "silver_gold_mirror_manifest.v1",
        "catalog_release_ordinal": int(catalog_release_ordinal),
        "canary_targets": bool(canary_targets),
        "artifacts": artifacts,
        "metrics": build_metrics,
    }
    gates_report = validate_rollups_and_gates(
        mirror_stage_dir,
        manifest,
        build_metrics=build_metrics,
        canary_targets=canary_targets,
    )
    manifest["gates_report"] = gates_report
    manifest["elapsed_seconds"] = round(time.monotonic() - t0, 3)

    assert_no_private_leaks(manifest, label="mirror_manifest.json")
    manifest_path = mirror_stage_dir / "mirror_manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    apply_default_file_mode(manifest_path)
    return manifest


def _upload_and_verify_mirrors(
    client: R2Client,
    stage_dir: Path,
    manifest: Mapping[str, Any],
) -> None:
    for art in manifest["artifacts"]:
        fname = str(art["filename"])
        mkey = str(art["mirror_key"])
        if not MIRROR_KEY_RE.fullmatch(mkey):
            raise ValueError(f"Refusing invalid mirror_key upload: {mkey!r}")
        src = stage_dir / fname
        sha_hex, md5_hex, size_bytes = client.put_file(
            mkey,
            src,
            content_type="application/octet-stream",
        )
        verify = client.stream_verify_object(
            mkey,
            expected_size=size_bytes,
            expected_etag=md5_hex,
        )
        if verify.sha256.lower() != sha_hex.lower():
            raise ValueError(
                f"R2 readback SHA-256 mismatch for {mkey}: expected {sha_hex}, got {verify.sha256}"
            )
        logger.info(f"Uploaded and verified {mkey} ({size_bytes} bytes)")


def _make_r2_client_factory(
    *,
    account_id: str,
    bucket: str,
    env_file: Path | None,
) -> Any:
    holder: list[R2Client] = []

    def _get() -> R2Client:
        if not holder:
            resolved_env = env_file
            if resolved_env is None and os.environ.get("SPICYGOV_ENV_FILE"):
                resolved_env = Path(os.environ["SPICYGOV_ENV_FILE"])
            token = load_r2_token(env_var="R2_ADMIN_TOKEN", env_file=resolved_env)
            holder.append(R2Client(account_id=account_id, bucket=bucket, token=token))
        return holder[0]

    return _get


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build offline-first Silver-to-Gold DuckDB rollups with 10 fail-closed gates."
    )
    parser.add_argument("--cache-dir", type=Path, required=True)
    parser.add_argument("--mirror-stage-dir", type=Path, required=True)
    parser.add_argument("--benchmark-dir", type=Path, default=None)
    parser.add_argument("--canary-targets", action="store_true")
    parser.add_argument("--upload-mirrors", action="store_true")
    parser.add_argument("--env-file", type=Path, default=None)
    parser.add_argument("--account-id", default=DEFAULT_ACCOUNT_ID)
    parser.add_argument("--bucket", default=DEFAULT_RAW_BUCKET)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    cache_dir: Path = args.cache_dir
    mirror_stage_dir: Path = args.mirror_stage_dir
    cache_dir.mkdir(parents=True, exist_ok=True)
    assert_disk_headroom(cache_dir)

    client_factory = _make_r2_client_factory(
        account_id=args.account_id,
        bucket=args.bucket,
        env_file=args.env_file,
    )

    cat_path = _ensure_r2_cached(
        "manifests/silver_catalog.v1.json",
        cache_dir / "silver_catalog.v1.json",
        client_factory=client_factory,
    )
    lin_path = _ensure_r2_cached(
        "manifests/silver_lineage.v1.json",
        cache_dir / "silver_lineage.v1.json",
        client_factory=client_factory,
    )
    catalog = json.loads(cat_path.read_text(encoding="utf-8"))
    lineage = json.loads(lin_path.read_text(encoding="utf-8"))

    selected = select_catalog_artifacts(catalog, lineage, canary_targets=args.canary_targets)
    input_keys: list[str] = []
    cvr_files: list[tuple[str, Path]] = []
    enr_files: list[Path] = []
    pdf_files: list[Path] = []

    for fam, target_list in (
        ("cvr_canonical", cvr_files),
        ("enr", enr_files),
        ("pdf_reports", pdf_files),
    ):
        for art in selected[fam]:
            sk = str(art["silver_r2_key"])
            input_keys.append(sk)
            local = _ensure_r2_cached(
                sk,
                cache_dir / sk,
                client_factory=client_factory,
                expected_size=int(art["parquet_bytes"])
                if art.get("parquet_bytes") is not None
                else None,
                expected_etag=str(art.get("parquet_md5") or "") or None,
                expected_sha256=str(art.get("parquet_sha256") or "") or None,
            )
            if fam == "cvr_canonical":
                cvr_files.append((sk, local))
            else:
                target_list.append(local)

    benchmark_paths = ensure_benchmarks(cache_dir, benchmark_dir=args.benchmark_dir)
    manifest = build_rollups_from_local_files(
        cvr_files=cvr_files,
        enr_files=enr_files,
        pdf_summary_files=pdf_files,
        benchmark_paths=benchmark_paths,
        mirror_stage_dir=mirror_stage_dir,
        canary_targets=args.canary_targets,
        input_silver_r2_keys=input_keys,
        catalog_release_ordinal=int(catalog.get("release_ordinal") or 0),
    )

    if args.upload_mirrors:
        _upload_and_verify_mirrors(client_factory(), mirror_stage_dir, manifest)

    print(
        json.dumps(
            {
                "status": "ok",
                "canary_targets": args.canary_targets,
                "elapsed_seconds": manifest["elapsed_seconds"],
                "artifacts": manifest["artifacts"],
                "gates_passed": sum(
                    1 for g in manifest["gates_report"].values() if g.get("passed")
                ),
                "gates_total": len(manifest["gates_report"]),
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
