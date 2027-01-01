"""Offline streaming DuckDB builder for Census 2020 block-VAP CD-118/119/120 ZCTA Manski bounds.

Dependency tier 3: DuckDB + PyArrow + stdlib, strictly read-only R2 fallback, zero R2 writes.
Entrypoints: ``build_cd_manski_bounds``, ``compute_zcta_to_cd_manski_bounds``, ``main``.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping, Sequence
import csv
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import re
import resource
import shutil
import tempfile
import time
from typing import Any
import zipfile

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from r2_silver_intake.cli import (
    DEFAULT_ACCOUNT_ID,
    DEFAULT_RAW_BUCKET,
    R2Client,
    assert_no_private_leaks,
    load_r2_token,
    sha256_and_md5_file,
)
from r2_silver_intake.io_utils import apply_default_file_mode

DEFAULT_MEMORY_LIMIT = "1536MB"
DEFAULT_MAX_TEMP_SIZE = "8GiB"
MAX_MIRROR_PARQUET_BYTES = 5_000_000
OUTPUT_FILENAME = "census_cd_zcta_manski.parquet"
R2_CENSUS_PREFIX = "raw/census-cd-zcta-crosswalks-2026"

# Statutory ANSI INCITS 38 FIPS codes for Census 2020 PL 94-171 (50 states + DC + PR).
PL_STATE_FIPS_TO_ABBR: dict[str, str] = {
    "01": "al",
    "02": "ak",
    "04": "az",
    "05": "ar",
    "06": "ca",
    "08": "co",
    "09": "ct",
    "10": "de",
    "11": "dc",
    "12": "fl",
    "13": "ga",
    "15": "hi",
    "16": "id",
    "17": "il",
    "18": "in",
    "19": "ia",
    "20": "ks",
    "21": "ky",
    "22": "la",
    "23": "me",
    "24": "md",
    "25": "ma",
    "26": "mi",
    "27": "mn",
    "28": "ms",
    "29": "mo",
    "30": "mt",
    "31": "ne",
    "32": "nv",
    "33": "nh",
    "34": "nj",
    "35": "nm",
    "36": "ny",
    "37": "nc",
    "38": "nd",
    "39": "oh",
    "40": "ok",
    "41": "or",
    "42": "pa",
    "44": "ri",
    "45": "sc",
    "46": "sd",
    "47": "tn",
    "48": "tx",
    "49": "ut",
    "50": "vt",
    "51": "va",
    "53": "wa",
    "54": "wv",
    "55": "wi",
    "56": "wy",
    "72": "pr",
}

_HOUSING_UNIT_TRAP_RE = re.compile(
    r"(?:^|/)(?:blockpop\.psv(?:\.gz)?|[a-z]{2}2020\.blk\.gz)$", re.I
)
_CD_GEOID_RE = re.compile(r"^[0-9]{4}$")
_ZCTA5_RE = re.compile(r"^[0-9]{5}$")

MANSKI_CROSSWALK_SCHEMA = pa.schema(
    [
        ("congress", pa.int64()),
        ("zcta5", pa.string()),
        ("cd_geoid", pa.string()),
        ("block_count", pa.int64()),
        ("people_in_pair", pa.int64()),
        ("vap_in_pair", pa.int64()),
        ("zcta_total_vap", pa.int64()),
        ("cd_total_vap", pa.int64()),
        ("zcta_vap_share_in_cd", pa.float64()),
        ("cd_vap_share_from_zcta", pa.float64()),
        ("zcta_cd_count", pa.int64()),
        ("is_split_zcta", pa.bool_()),
        ("zcta_unsplit_vap_share", pa.float64()),
        ("hud_contradicted_zip", pa.bool_()),
        ("hud_tract_file_disagrees", pa.bool_()),
        ("census_top_district_audit", pa.string()),
    ]
)


@dataclass(frozen=True)
class ManskiBoundResult:
    """Sharp no-assumption Manski [LB, UB] identification interval for one (congress, cd_geoid)."""

    congress: int
    cd_geoid: str
    cd_total_vap: int
    observed_vap: int
    unsplit_observed_vap: int
    lower_bound: float
    upper_bound: float
    weighted_estimate: float | None
    width: float
    exact_unsplit_vap_share: float
    requires_manski_bounds: bool


def _sql_str(val: str) -> str:
    return "'" + val.replace("'", "''") + "'"


def _configure_duckdb(
    con: duckdb.DuckDBPyConnection,
    *,
    temp_directory: Path,
    memory_limit: str = DEFAULT_MEMORY_LIMIT,
) -> None:
    con.execute(
        f"SET memory_limit={_sql_str(memory_limit)}; SET threads=1; "
        f"SET preserve_insertion_order=false; SET temp_directory={_sql_str(str(temp_directory))}; "
        f"SET max_temp_directory_size={_sql_str(DEFAULT_MAX_TEMP_SIZE)};"
    )


def _fetch_arrow(con: duckdb.DuckDBPyConnection, query: str) -> pa.Table:
    rel = con.sql(query)
    return rel.to_arrow_table() if hasattr(rel, "to_arrow_table") else rel.fetch_arrow_table()


def validate_blocks_source_not_housing_units(path: Path) -> None:
    """Fail closed if a caller passes ``blockpop.psv.gz`` or ``*.blk.gz`` (housing units)."""
    if _HOUSING_UNIT_TRAP_RE.search(path.as_posix()):
        raise ValueError(
            f"Refusing housing-unit file {path.name!r}: column 3 is housing units (hu), "
            "NOT Census 2020 voting-age population (adults). Supply census_blocks_2020 Parquet "
            "or Census 2020 PL 94-171 *2020.pl.zip files (*000022020.pl P0030001 adults)."
        )


def strip_utf8_bom(text: str) -> str:
    """Strip any leading UTF-8 BOM (\\ufeff) from Census relationship file headers."""
    return text.lstrip("\ufeff")


def read_tab20_cd_zcta_top_district(path: Path, congress: int) -> dict[str, str]:
    """Read BOM-bearing ``tab20_cd{118,119}20_zcta520_natl.txt`` -> top land-area CD per ZCTA5."""
    expected_cd_col = f"GEOID_CD{congress}_20"
    best: dict[str, tuple[int, str]] = {}
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        header_line = fh.readline()
        if not header_line:
            return {}
        header = [strip_utf8_bom(col.strip()) for col in header_line.rstrip("\r\n").split("|")]
        if expected_cd_col not in header or "GEOID_ZCTA5_20" not in header:
            raise ValueError(
                f"{path.name}: missing {expected_cd_col!r} / 'GEOID_ZCTA5_20' (col0={header[0]!r})"
            )
        cd_idx, z_idx, land_idx = (
            header.index(expected_cd_col),
            header.index("GEOID_ZCTA5_20"),
            header.index("AREALAND_PART"),
        )
        for raw_line in fh:
            parts = raw_line.rstrip("\r\n").split("|")
            if len(parts) <= max(cd_idx, z_idx, land_idx):
                continue
            zcta, cd = parts[z_idx].strip(), parts[cd_idx].strip()
            if not _ZCTA5_RE.fullmatch(zcta) or not _CD_GEOID_RE.fullmatch(cd):
                continue
            land = int(parts[land_idx]) if parts[land_idx].strip() else 0
            cur = best.get(zcta)
            if cur is None or land > cur[0] or (land == cur[0] and cd < cur[1]):
                best[zcta] = (land, cd)
    return {zcta: cd for zcta, (_, cd) in best.items()}


def read_hud_audit_zips(path: Path) -> set[str]:
    """Load 5-digit ZIP/ZCTA codes from a HUD audit CSV (e.g., contradicted_zips.csv)."""
    zips: set[str] = set()
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        if not reader.fieldnames:
            return zips
        key_col = "zip5" if "zip5" in reader.fieldnames else strip_utf8_bom(reader.fieldnames[0])
        for row in reader:
            val = (row.get(key_col) or "").strip()
            if _ZCTA5_RE.fullmatch(val):
                zips.add(val)
    return zips


def _partition_inputs_duckdb(
    *,
    block_zcta_path: Path,
    cd_zips: Mapping[int, Path] | None,
    work: Path,
    spill: Path,
    memory_limit: str,
) -> tuple[Path | None, Path | None]:
    """Use single-threaded bounded DuckDB to partition block_zcta and CD zips by 2-digit state."""
    zcta_dir: Path | None = None
    cd_dir: Path | None = None
    con = duckdb.connect(":memory:")
    try:
        _configure_duckdb(con, temp_directory=spill, memory_limit=memory_limit)
        if block_zcta_path.suffix.lower() != ".parquet":
            zcta_dir = work / "zcta_by_state"
            zcta_dir.mkdir(parents=True, exist_ok=True)
            con.execute(
                f"""
                COPY (
                    SELECT left(trim(GEOID_TABBLOCK_20), 2) AS st,
                           trim(GEOID_TABBLOCK_20) AS block_geoid_2020,
                           trim(GEOID_ZCTA5_20) AS zcta5
                    FROM read_csv(
                        {_sql_str(str(block_zcta_path))},
                        delim='|', header=true, all_varchar=true
                    )
                    WHERE length(trim(GEOID_TABBLOCK_20)) = 15
                      AND regexp_matches(trim(GEOID_ZCTA5_20), '^[0-9]{{5}}$')
                ) TO {_sql_str(str(zcta_dir))} (FORMAT PARQUET, PARTITION_BY (st), COMPRESSION ZSTD)
                """
            )
        if cd_zips:
            cd_dir = work / "cd_by_state"
            cd_dir.mkdir(parents=True, exist_ok=True)
            for cong, zpath in sorted(cd_zips.items()):
                tmp_txt = work / f"national_cd{cong}.txt"
                with zipfile.ZipFile(zpath, "r") as zf:
                    nat = [
                        n
                        for n in zf.namelist()
                        if "national" in n.lower() and n.lower().endswith(".txt")
                    ]
                    if not nat:
                        raise ValueError(f"{zpath.name}: missing National*CD{cong}.txt member")
                    with zf.open(nat[0]) as src, tmp_txt.open("wb") as dst:
                        shutil.copyfileobj(src, dst, length=1 << 20)
                cong_out = cd_dir / f"c{cong}"
                cong_out.mkdir(parents=True, exist_ok=True)
                try:
                    con.execute(
                        f"""
                        COPY (
                            SELECT left(trim(GEOID), 2) AS st,
                                   CAST({int(cong)} AS BIGINT) AS congress,
                                   trim(GEOID) AS block_geoid_2020,
                                   left(trim(GEOID), 2) || trim(CDFP) AS cd_geoid
                            FROM read_csv(
                                {_sql_str(str(tmp_txt))},
                                delim=',', header=true, all_varchar=true
                            )
                            WHERE length(trim(GEOID)) = 15
                              AND upper(trim(CDFP)) <> 'ZZ'
                              AND regexp_matches(left(trim(GEOID), 2) || trim(CDFP), '^[0-9]{{4}}$')
                        ) TO {_sql_str(str(cong_out))}
                        (FORMAT PARQUET, PARTITION_BY (st), COMPRESSION ZSTD)
                        """
                    )
                finally:
                    tmp_txt.unlink(missing_ok=True)
    finally:
        con.close()
    return zcta_dir, cd_dir


def _load_state_blocks_from_pl(
    con: duckdb.DuckDBPyConnection, pl_zip: Path, work: Path
) -> tuple[int, int, int]:
    """Extract Census 2020 PL 94-171 level-750 blocks (POP100 + P0030001 adults) into temp table."""
    validate_blocks_source_not_housing_units(pl_zip)
    geo_tmp, seg2_tmp = work / "geo2020.pl", work / "seg2_2020.pl"
    try:
        with zipfile.ZipFile(pl_zip, "r") as zf:
            names = zf.namelist()
            geo_m = [n for n in names if n.lower().endswith("geo2020.pl")]
            seg2_m = [n for n in names if n.lower().endswith("000022020.pl")]
            if not geo_m or not seg2_m:
                raise ValueError(f"{pl_zip.name}: missing *geo2020.pl or *000022020.pl")
            with zf.open(geo_m[0]) as src, geo_tmp.open("wb") as dst:
                shutil.copyfileobj(src, dst, length=1 << 20)
            with zf.open(seg2_m[0]) as src, seg2_tmp.open("wb") as dst:
                shutil.copyfileobj(src, dst, length=1 << 20)
        con.execute(
            f"""
            CREATE TEMP TABLE st_blocks AS
            WITH g AS (
                SELECT #8 AS logrecno, trim(#10) AS block_geoid_2020, CAST(#91 AS BIGINT) AS people
                FROM read_csv({_sql_str(str(geo_tmp))}, delim='|', header=false, all_varchar=true,
                              encoding='latin-1', quote='', escape='', strict_mode=true)
                WHERE #3 = '750'
            ), s AS (
                SELECT #5 AS logrecno, CAST(#6 AS BIGINT) AS adults
                FROM read_csv({_sql_str(str(seg2_tmp))}, delim='|', header=false, all_varchar=true,
                              encoding='latin-1', quote='', escape='', strict_mode=true)
            )
            SELECT g.block_geoid_2020, g.people, s.adults
            FROM g JOIN s ON s.logrecno = g.logrecno
            """
        )
        chk = con.execute(
            "SELECT count(*), coalesce(sum(people), 0), coalesce(sum(adults), 0), "
            "count(*) FILTER (WHERE adults < 0 OR people < 0 OR adults > people) FROM st_blocks"
        ).fetchone()
        if chk[3] > 0:
            raise ValueError(f"{pl_zip.name}: {chk[3]} blocks violate 0 <= adults <= people")
        return int(chk[0]), int(chk[1]), int(chk[2])
    finally:
        geo_tmp.unlink(missing_ok=True)
        seg2_tmp.unlink(missing_ok=True)


def _write_deterministic_parquet(table: pa.Table, out_path: Path, schema: pa.Schema) -> None:
    aligned = table.cast(schema.remove_metadata())
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=out_path.parent, prefix=f".{out_path.name}.", suffix=".tmp", delete=False
        ) as fh:
            tmp_path = Path(fh.name)
        pq.write_table(
            aligned,
            tmp_path,
            compression="zstd",
            compression_level=9,
            use_dictionary=True,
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


def _validate_crosswalk_table(
    out_path: Path, *, temp_directory: Path, memory_limit: str
) -> dict[str, Any]:
    size_bytes = out_path.stat().st_size
    if size_bytes > MAX_MIRROR_PARQUET_BYTES:
        raise ValueError(
            f"{out_path.name} exceeds 5 MB limit: {size_bytes:,} > {MAX_MIRROR_PARQUET_BYTES:,}"
        )
    con = duckdb.connect(":memory:")
    try:
        _configure_duckdb(con, temp_directory=temp_directory, memory_limit=memory_limit)
        row = con.execute(
            f"""
            SELECT count(*), count(DISTINCT (congress, zcta5, cd_geoid)),
                   count(*) FILTER (
                       WHERE ends_with(upper(cd_geoid), 'ZZ')
                          OR NOT regexp_matches(cd_geoid, '^[0-9]{{4}}$')
                   ),
                   count(*) FILTER (WHERE NOT regexp_matches(zcta5, '^[0-9]{{5}}$')),
                   count(*) FILTER (
                       WHERE vap_in_pair <= 0 OR vap_in_pair > people_in_pair OR people_in_pair < 0
                   ),
                   count(*) FILTER (
                       WHERE zcta_vap_share_in_cd IS NULL
                          OR isnan(zcta_vap_share_in_cd) OR isinf(zcta_vap_share_in_cd)
                          OR zcta_vap_share_in_cd <= 0.0 OR zcta_vap_share_in_cd > 1.0 + 1e-12
                          OR cd_vap_share_from_zcta IS NULL
                          OR isnan(cd_vap_share_from_zcta) OR isinf(cd_vap_share_from_zcta)
                          OR cd_vap_share_from_zcta <= 0.0 OR cd_vap_share_from_zcta > 1.0 + 1e-12
                          OR zcta_unsplit_vap_share IS NULL
                          OR isnan(zcta_unsplit_vap_share) OR isinf(zcta_unsplit_vap_share)
                          OR zcta_unsplit_vap_share < 0.0 OR zcta_unsplit_vap_share > 1.0 + 1e-12
                          OR (is_split_zcta AND abs(zcta_vap_share_in_cd - 1.0) <= 1e-12)
                   ),
                   count(DISTINCT cd_geoid), count(DISTINCT zcta5),
                   count(DISTINCT zcta5) FILTER (WHERE hud_contradicted_zip),
                   count(DISTINCT zcta5) FILTER (WHERE hud_tract_file_disagrees)
            FROM read_parquet({_sql_str(str(out_path))})
            """
        ).fetchone()
    finally:
        con.close()
    total, uniq, bad_cd, bad_z, bad_vap, bad_sh, n_cds, n_zctas, n_contra, n_tract = row
    if total == 0 or total != uniq or bad_cd or bad_z or bad_vap or bad_sh:
        raise ValueError(
            f"{out_path.name} gate failed: total={total}, uniq={uniq}, bad_cd={bad_cd}, "
            f"bad_zcta={bad_z}, bad_vap={bad_vap}, bad_shares={bad_sh}"
        )
    sha_hex, md5_hex, _ = sha256_and_md5_file(out_path)
    return {
        "filename": out_path.name,
        "rows": int(total),
        "bytes": int(size_bytes),
        "sha256": sha_hex,
        "md5": md5_hex,
        "mirror_key": f"raw/dad_data_mirrors/{sha_hex}/{out_path.name}",
        "distinct_cds": int(n_cds),
        "distinct_zctas": int(n_zctas),
        "hud_contradicted_zctas": int(n_contra),
        "hud_tract_disagree_zctas": int(n_tract),
    }


def compute_zcta_to_cd_manski_bounds(
    crosswalk_rows: Sequence[Mapping[str, Any]], zcta_rates: Mapping[str, float]
) -> dict[tuple[int, str], ManskiBoundResult]:
    """Compute exact sharp Fréchet-Hoeffding / Manski [LB, UB] bounds per (congress, cd_geoid)."""
    grouped: dict[tuple[int, str], list[Mapping[str, Any]]] = {}
    for row in crosswalk_rows:
        grouped.setdefault((int(row["congress"]), str(row["cd_geoid"])), []).append(row)
    results: dict[tuple[int, str], ManskiBoundResult] = {}
    for (congress, cd_geoid), rows in sorted(grouped.items()):
        cd_total_vap = max(int(r["cd_total_vap"]) for r in rows)
        if cd_total_vap <= 0:
            continue
        obs_vap = unsplit_obs_vap = 0
        lb_mass = ub_mass = est_mass = 0.0
        has_split = False
        for r in rows:
            zcta, vap_pair, zcta_vap = (
                str(r["zcta5"]),
                int(r["vap_in_pair"]),
                int(r["zcta_total_vap"]),
            )
            is_split = bool(r["is_split_zcta"])
            has_split = has_split or is_split
            rate = zcta_rates.get(zcta)
            if rate is None:
                continue
            if (
                isinstance(rate, bool)
                or not isinstance(rate, (int, float))
                or not math.isfinite(rate)
                or not (0.0 <= rate <= 1.0)
            ):
                raise ValueError(f"Rate for ZCTA {zcta} must be finite in [0, 1], got {rate!r}")
            if zcta_vap <= 0 or vap_pair <= 0:
                continue
            obs_vap += vap_pair
            est_mass += rate * vap_pair
            if not is_split:
                unsplit_obs_vap += vap_pair
                lb_mass += rate * vap_pair
                ub_mass += rate * vap_pair
            else:
                zcta_events = rate * zcta_vap
                lb_mass += max(0.0, zcta_events - (zcta_vap - vap_pair))
                ub_mass += min(zcta_events, float(vap_pair))
        unobs_vap = max(cd_total_vap - obs_vap, 0)
        lb = max(0.0, min(1.0, lb_mass / cd_total_vap))
        ub = max(0.0, min(1.0, (ub_mass + unobs_vap) / cd_total_vap))
        exact_unsplit = max(0.0, min(1.0, unsplit_obs_vap / cd_total_vap))
        est = (est_mass / obs_vap) if (obs_vap > 0 and obs_vap / cd_total_vap >= 0.5) else None
        results[(congress, cd_geoid)] = ManskiBoundResult(
            congress=congress,
            cd_geoid=cd_geoid,
            cd_total_vap=cd_total_vap,
            observed_vap=obs_vap,
            unsplit_observed_vap=unsplit_obs_vap,
            lower_bound=lb,
            upper_bound=ub,
            weighted_estimate=est,
            width=max(0.0, ub - lb),
            exact_unsplit_vap_share=exact_unsplit,
            requires_manski_bounds=bool(has_split or unobs_vap > 0 or exact_unsplit < 0.5),
        )
    return results


def build_cd_manski_bounds(
    *,
    output_path: Path,
    blocks_parquet: Path | None = None,
    pl_dir: Path | None = None,
    block_districts_parquet: Path | None = None,
    cd_zips: Mapping[int, Path] | None = None,
    block_zcta_path: Path,
    contradicted_zips_csv: Path | None = None,
    hud_tract_disagree_csv: Path | None = None,
    tab20_files: Mapping[int, Path] | None = None,
    states: Sequence[str] | None = None,
    memory_limit: str = DEFAULT_MEMORY_LIMIT,
) -> dict[str, Any]:
    """Build deterministic block-VAP CD-118/119/120 ZCTA Manski crosswalk via DuckDB."""
    t0 = time.monotonic()
    if blocks_parquet is not None:
        validate_blocks_source_not_housing_units(blocks_parquet)
        blk_cols = set(pq.read_schema(blocks_parquet).names)
        if "adults" not in blk_cols or "people" not in blk_cols:
            raise ValueError(
                f"{blocks_parquet.name} missing 'people'/'adults', got {sorted(blk_cols)}"
            )
        if "hu" in blk_cols or "housing_units" in blk_cols:
            raise ValueError(f"{blocks_parquet.name} contains housing-unit column; refusing.")
    elif pl_dir is None:
        raise ValueError(
            "Provide either blocks_parquet (census_blocks_2020) or pl_dir (*2020.pl.zip)"
        )
    if block_districts_parquet is None and not cd_zips:
        raise ValueError("Provide either block_districts_parquet or cd_zips ({118,119,120})")

    active_states = sorted(set(states) if states is not None else set(PL_STATE_FIPS_TO_ABBR))
    contradicted_zips = (
        read_hud_audit_zips(contradicted_zips_csv) if contradicted_zips_csv else set()
    )
    tract_disagree_zips = (
        read_hud_audit_zips(hud_tract_disagree_csv) if hud_tract_disagree_csv else set()
    )
    tab20_top = {
        (cong, zcta): top_cd
        for cong, tpath in sorted((tab20_files or {}).items())
        for zcta, top_cd in read_tab20_cd_zcta_top_district(tpath, cong).items()
    }

    with tempfile.TemporaryDirectory(prefix="cd_manski_work_") as td_str:
        work = Path(td_str)
        spill, pairs_dir, cds_dir = work / "spill", work / "state_pairs", work / "state_cds"
        for d in (spill, pairs_dir, cds_dir):
            d.mkdir()
        zcta_dir, cd_dir = _partition_inputs_duckdb(
            block_zcta_path=block_zcta_path,
            cd_zips=None if block_districts_parquet is not None else cd_zips,
            work=work,
            spill=spill,
            memory_limit=memory_limit,
        )
        total_blocks = total_people = total_adults = 0
        for st in active_states:
            con = duckdb.connect(":memory:")
            try:
                _configure_duckdb(con, temp_directory=spill, memory_limit=memory_limit)
                if blocks_parquet is not None:
                    con.execute(
                        f"""
                        CREATE TEMP TABLE st_blocks AS
                        SELECT CAST(block_geoid_2020 AS VARCHAR) AS block_geoid_2020,
                               CAST(people AS BIGINT) AS people, CAST(adults AS BIGINT) AS adults
                        FROM read_parquet({_sql_str(str(blocks_parquet))})
                        WHERE left(CAST(block_geoid_2020 AS VARCHAR), 2) = {_sql_str(st)}
                        """
                    )
                    chk = con.execute(
                        "SELECT count(*), coalesce(sum(people), 0), coalesce(sum(adults), 0), "
                        "count(*) FILTER (WHERE adults < 0 OR people < 0 OR adults > people) "
                        "FROM st_blocks"
                    ).fetchone()
                    if chk[3] > 0:
                        raise ValueError(
                            f"State {st}: {chk[3]} blocks violate 0 <= adults <= people"
                        )
                    b_cnt, p_sum, a_sum = int(chk[0]), int(chk[1]), int(chk[2])
                else:
                    assert pl_dir is not None
                    pl_zip = pl_dir / f"{PL_STATE_FIPS_TO_ABBR[st]}2020.pl.zip"
                    if not pl_zip.is_file():
                        raise FileNotFoundError(
                            f"Missing Census 2020 PL zip for state {st}: {pl_zip}"
                        )
                    b_cnt, p_sum, a_sum = _load_state_blocks_from_pl(con, pl_zip, work)
                if b_cnt == 0:
                    continue
                total_blocks += b_cnt
                total_people += p_sum
                total_adults += a_sum

                if block_districts_parquet is not None:
                    con.execute(
                        f"""
                        CREATE TEMP TABLE st_cds AS
                        SELECT CAST(congress AS BIGINT) AS congress,
                               CAST(block_geoid_2020 AS VARCHAR) AS block_geoid_2020,
                               CAST(cd_geoid AS VARCHAR) AS cd_geoid
                        FROM read_parquet({_sql_str(str(block_districts_parquet))})
                        WHERE left(CAST(block_geoid_2020 AS VARCHAR), 2) = {_sql_str(st)}
                          AND NOT ends_with(upper(CAST(cd_geoid AS VARCHAR)), 'ZZ')
                          AND regexp_matches(CAST(cd_geoid AS VARCHAR), '^[0-9]{{4}}$')
                        """
                    )
                else:
                    assert cd_dir is not None
                    cd_parts = sorted(cd_dir.glob(f"c*/st={st}/*.parquet"))
                    if not cd_parts:
                        continue
                    flist = ", ".join(_sql_str(str(p)) for p in cd_parts)
                    con.execute(
                        "CREATE TEMP TABLE st_cds AS "
                        f"SELECT congress, block_geoid_2020, cd_geoid FROM read_parquet([{flist}])"
                    )

                if block_zcta_path.suffix.lower() == ".parquet":
                    z_col = "zcta5" if "zcta5" in pq.read_schema(block_zcta_path).names else "zip5"
                    con.execute(
                        f"""
                        CREATE TEMP TABLE st_zcta AS
                        SELECT CAST(block_geoid_2020 AS VARCHAR) AS block_geoid_2020,
                               CAST({z_col} AS VARCHAR) AS zcta5
                        FROM read_parquet({_sql_str(str(block_zcta_path))})
                        WHERE left(CAST(block_geoid_2020 AS VARCHAR), 2) = {_sql_str(st)}
                          AND regexp_matches(CAST({z_col} AS VARCHAR), '^[0-9]{{5}}$')
                        """
                    )
                else:
                    assert zcta_dir is not None
                    z_parts = sorted((zcta_dir / f"st={st}").glob("*.parquet"))
                    if not z_parts:
                        continue
                    flist = ", ".join(_sql_str(str(p)) for p in z_parts)
                    con.execute(
                        "CREATE TEMP TABLE st_zcta AS "
                        f"SELECT block_geoid_2020, zcta5 FROM read_parquet([{flist}])"
                    )

                con.execute(
                    f"""
                    COPY (
                        SELECT d.congress, d.cd_geoid,
                               CAST(sum(b.adults) AS BIGINT) AS cd_total_vap
                        FROM st_blocks b JOIN st_cds d ON d.block_geoid_2020 = b.block_geoid_2020
                        GROUP BY d.congress, d.cd_geoid
                    ) TO {_sql_str(str(cds_dir / f"{st}.parquet"))}
                    (FORMAT PARQUET, COMPRESSION ZSTD);
                    COPY (
                        SELECT d.congress, z.zcta5, d.cd_geoid,
                               CAST(count(*) AS BIGINT) AS block_count,
                               CAST(sum(b.people) AS BIGINT) AS people_in_pair,
                               CAST(sum(b.adults) AS BIGINT) AS vap_in_pair
                        FROM st_blocks b
                        JOIN st_cds d ON d.block_geoid_2020 = b.block_geoid_2020
                        JOIN st_zcta z ON z.block_geoid_2020 = b.block_geoid_2020
                        GROUP BY d.congress, z.zcta5, d.cd_geoid
                        HAVING sum(b.adults) > 0
                    ) TO {_sql_str(str(pairs_dir / f"{st}.parquet"))}
                    (FORMAT PARQUET, COMPRESSION ZSTD);
                    """
                )
            finally:
                con.close()

        con = duckdb.connect(":memory:")
        try:
            _configure_duckdb(con, temp_directory=spill, memory_limit=memory_limit)
            con.register(
                "hud_contra",
                pa.table({"zcta5": pa.array(sorted(contradicted_zips), type=pa.string())}),
            )
            con.register(
                "hud_tract",
                pa.table({"zcta5": pa.array(sorted(tract_disagree_zips), type=pa.string())}),
            )
            con.register(
                "tab20_top",
                pa.table(
                    {
                        "congress": pa.array([k[0] for k in sorted(tab20_top)], type=pa.int64()),
                        "zcta5": pa.array([k[1] for k in sorted(tab20_top)], type=pa.string()),
                        "census_top_district_audit": pa.array(
                            [tab20_top[k] for k in sorted(tab20_top)], type=pa.string()
                        ),
                    }
                ),
            )
            result_arrow = _fetch_arrow(
                con,
                f"""
                WITH pairs AS (
                    SELECT congress, zcta5, cd_geoid,
                           CAST(sum(block_count) AS BIGINT) AS block_count,
                           CAST(sum(people_in_pair) AS BIGINT) AS people_in_pair,
                           CAST(sum(vap_in_pair) AS BIGINT) AS vap_in_pair
                    FROM read_parquet({_sql_str(str(pairs_dir / "*.parquet"))})
                    GROUP BY congress, zcta5, cd_geoid
                    HAVING sum(vap_in_pair) > 0
                ), cds AS (
                    SELECT congress, cd_geoid, CAST(sum(cd_total_vap) AS BIGINT) AS cd_total_vap
                    FROM read_parquet({_sql_str(str(cds_dir / "*.parquet"))})
                    GROUP BY congress, cd_geoid
                ), enriched AS (
                    SELECT p.congress, p.zcta5, p.cd_geoid,
                           p.block_count, p.people_in_pair, p.vap_in_pair,
                           CAST(
                               sum(p.vap_in_pair) OVER (PARTITION BY p.congress, p.zcta5)
                               AS BIGINT
                           ) AS zcta_total_vap,
                           c.cd_total_vap,
                           CAST(
                               count(*) OVER (PARTITION BY p.congress, p.zcta5)
                               AS BIGINT
                           ) AS zcta_cd_count
                    FROM pairs p JOIN cds c ON c.congress = p.congress AND c.cd_geoid = p.cd_geoid
                )
                SELECT e.congress, e.zcta5, e.cd_geoid,
                       e.block_count, e.people_in_pair, e.vap_in_pair,
                       e.zcta_total_vap, e.cd_total_vap,
                       CASE WHEN e.zcta_total_vap > 0
                            THEN CAST(e.vap_in_pair AS DOUBLE) / e.zcta_total_vap
                       END AS zcta_vap_share_in_cd,
                       CASE WHEN e.cd_total_vap > 0
                            THEN CAST(e.vap_in_pair AS DOUBLE) / e.cd_total_vap
                       END AS cd_vap_share_from_zcta,
                       e.zcta_cd_count, (e.zcta_cd_count > 1) AS is_split_zcta,
                       CASE WHEN e.zcta_total_vap > 0
                            THEN CASE WHEN e.zcta_cd_count = 1 THEN 1.0 ELSE 0.0 END
                       END AS zcta_unsplit_vap_share,
                       (hc.zcta5 IS NOT NULL) AS hud_contradicted_zip,
                       (ht.zcta5 IS NOT NULL) AS hud_tract_file_disagrees,
                       t20.census_top_district_audit
                FROM enriched e
                LEFT JOIN hud_contra hc ON hc.zcta5 = e.zcta5
                LEFT JOIN hud_tract ht ON ht.zcta5 = e.zcta5
                LEFT JOIN tab20_top t20 ON t20.congress = e.congress AND t20.zcta5 = e.zcta5
                ORDER BY e.congress, e.zcta5, e.cd_geoid
                """,
            )
        finally:
            con.close()
        _write_deterministic_parquet(result_arrow, output_path, MANSKI_CROSSWALK_SCHEMA)
        summary = _validate_crosswalk_table(
            output_path, temp_directory=spill, memory_limit=memory_limit
        )

    max_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    peak_rss_mib = max_rss / (1024 * 1024) if os.uname().sysname == "Darwin" else max_rss / 1024
    summary.update(
        {
            "states_processed": len(active_states),
            "blocks_checked": total_blocks,
            "people_checked": total_people,
            "adults_vap_checked": total_adults,
            "peak_rss_mib": round(peak_rss_mib, 1),
            "elapsed_seconds": round(time.monotonic() - t0, 2),
        }
    )
    assert_no_private_leaks(summary, label="cd_manski_summary")
    return summary


def _resolve_or_download(
    local_path: Path, r2_key: str, cache_dir: Path, downloader: Callable[[str, Path], Path]
) -> Path:
    if local_path.is_file():
        return local_path
    cached = cache_dir / Path(r2_key).name
    return cached if cached.is_file() else downloader(r2_key, cached)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    geo_root = Path.home() / "Work" / "scratch-geo-zip-cd119-20261226"
    parser = argparse.ArgumentParser(
        description="Build block-VAP CD-118/119/120 ZCTA Manski crosswalk."
    )
    parser.add_argument(
        "--output", type=Path, default=Path.home() / ".cache" / "dad-data-wave2c" / OUTPUT_FILENAME
    )
    parser.add_argument("--blocks-parquet", type=Path, default=None)
    parser.add_argument("--pl-dir", type=Path, default=geo_root / "raw" / "pl")
    parser.add_argument("--geo-raw-dir", type=Path, default=geo_root / "raw")
    parser.add_argument("--audit-dir", type=Path, default=geo_root / "out")
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=Path.home() / ".cache" / "dad-data-wave2c" / "inputs" / "census",
    )
    parser.add_argument("--env-file", type=Path, default=None)
    parser.add_argument("--account-id", default=DEFAULT_ACCOUNT_ID)
    parser.add_argument("--bucket", default=DEFAULT_RAW_BUCKET)
    parser.add_argument("--memory-limit", default=DEFAULT_MEMORY_LIMIT)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    args.cache_dir.mkdir(parents=True, exist_ok=True)
    holder: list[R2Client] = []

    def _download_r2(r2_key: str, dest: Path) -> Path:
        if not holder:
            token = load_r2_token(env_var="R2_ADMIN_TOKEN", env_file=args.env_file)
            holder.append(R2Client(account_id=args.account_id, bucket=args.bucket, token=token))
        holder[0].download_to_file(r2_key, dest)
        return dest

    cd_zips = {
        118: _resolve_or_download(
            args.geo_raw_dir / "cd118.zip",
            f"{R2_CENSUS_PREFIX}/cd118.zip",
            args.cache_dir,
            _download_r2,
        ),
        119: _resolve_or_download(
            args.geo_raw_dir / "cd119.zip",
            f"{R2_CENSUS_PREFIX}/cd119.zip",
            args.cache_dir,
            _download_r2,
        ),
        120: _resolve_or_download(
            args.geo_raw_dir / "cd120.zip",
            f"{R2_CENSUS_PREFIX}/unique_raw/cd120.zip",
            args.cache_dir,
            _download_r2,
        ),
    }
    summary = build_cd_manski_bounds(
        output_path=args.output,
        blocks_parquet=args.blocks_parquet,
        pl_dir=None if args.blocks_parquet is not None else args.pl_dir,
        cd_zips=cd_zips,
        block_zcta_path=_resolve_or_download(
            args.geo_raw_dir / "block_zcta.psv.gz",
            f"{R2_CENSUS_PREFIX}/unique_raw/block_zcta.psv.gz",
            args.cache_dir,
            _download_r2,
        ),
        contradicted_zips_csv=_resolve_or_download(
            args.audit_dir / "contradicted_zips.csv",
            f"{R2_CENSUS_PREFIX}/audit/contradicted_zips.csv",
            args.cache_dir,
            _download_r2,
        ),
        hud_tract_disagree_csv=_resolve_or_download(
            args.audit_dir / "hud_cd_file_vs_hud_tract_file.csv",
            f"{R2_CENSUS_PREFIX}/audit/hud_cd_file_vs_hud_tract_file.csv",
            args.cache_dir,
            _download_r2,
        ),
        tab20_files={
            118: _resolve_or_download(
                args.geo_raw_dir / "tab20_cd11820_zcta520_natl.txt",
                f"{R2_CENSUS_PREFIX}/tab20_cd11820_zcta520_natl.txt",
                args.cache_dir,
                _download_r2,
            ),
            119: _resolve_or_download(
                args.geo_raw_dir / "tab20_cd11920_zcta520_natl.txt",
                f"{R2_CENSUS_PREFIX}/tab20_cd11920_zcta520_natl.txt",
                args.cache_dir,
                _download_r2,
            ),
        },
        memory_limit=args.memory_limit,
    )
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
