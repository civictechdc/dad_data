"""Tests for Census ACS margin-of-error transforms (Ch. 8 zero-estimate deduplication & share_margin)."""

from __future__ import annotations

import json
import math
from pathlib import Path
import shutil

import duckdb
import pyarrow as pa
import pytest
from test_answer_guards import _run_docspec
from test_answer_tables import add_functions

import publish

HERE = Path(__file__).resolve().parents[1]

LEP_CELL_CODES = (
    "028",
    "029",
    "030",
    "033",
    "034",
    "035",
    "038",
    "039",
    "040",
    "043",
    "044",
    "045",
    "050",
    "051",
    "052",
    "055",
    "056",
    "057",
    "060",
    "061",
    "062",
    "065",
    "066",
    "067",
)


def _lep_moe_expr() -> str:
    contract = json.loads(
        (HERE / "sources" / "acs_moving_internet_language_county_2024.json").read_text(
            encoding="utf-8"
        )
    )
    prop = next(
        p for p in contract["schema"][0]["properties"] if p["name"] == "adult_18plus_lep_pop_moe"
    )
    return prop["transformLogic"]


def _cell_row(
    geo_id: str,
    default_est: str | None = "0",
    default_moe: str | None = "15",
    overrides: dict[str, tuple[str | None, str | None]] | None = None,
) -> dict[str, str | None]:
    row: dict[str, str | None] = {"geo_id": geo_id}
    for code in LEP_CELL_CODES:
        est, moe = (overrides or {}).get(code, (default_est, default_moe))
        row[f"b16004_e{code}"] = est
        row[f"b16004_m{code}"] = moe
    return row


def _build_lep_test_rows() -> list[dict[str, str | None]]:
    return [
        # (a) 24 zero estimates with MOE 15 each -> 15.0 (NOT sqrt(24) * 15 = 73.48).
        _cell_row("0500000US01001", default_est="0", default_moe="15"),
        # (b) Mixed positive + zero cells: positive 30^2 + 40^2 plus ONLY max zero MOE 25^2 = 3125.
        _cell_row(
            "0500000US01002",
            default_est="0",
            default_moe="15",
            overrides={
                "028": ("100", "30"),
                "029": ("50", "40"),
                "030": ("0", "12"),
                "033": ("0", "25"),
            },
        ),
        # (c) All 24 positive cells: every MOE squared, zero-max contributes 0.
        _cell_row("0500000US01003", default_est="10", default_moe="3"),
        # (d1) Fail-closed NULL: NULL MOE on a zero cell (guards against greatest() swallowing NULL).
        _cell_row(
            "0500000US01004",
            default_est="0",
            default_moe="15",
            overrides={"033": ("0", None)},
        ),
        # (d2) Fail-closed NULL: Census missing-MOE sentinel (-222222222) on a zero cell.
        _cell_row(
            "0500000US01005",
            default_est="0",
            default_moe="15",
            overrides={"050": ("0", "-222222222")},
        ),
        # (d3) Fail-closed NULL: NULL MOE on a positive cell.
        _cell_row(
            "0500000US01006",
            default_est="10",
            default_moe="15",
            overrides={"028": ("100", None)},
        ),
        # (d4) Fail-closed NULL: NULL estimate on a cell.
        _cell_row(
            "0500000US01007",
            default_est="0",
            default_moe="15",
            overrides={"067": (None, "15")},
        ),
        # (e) Controlled zero MOE (-555555555 -> 0.0) on all zero cells yields 0.0.
        _cell_row("0500000US01008", default_est="0", default_moe="-555555555"),
    ]


def _expected_lep_moes() -> dict[str, float | None]:
    return {
        "0500000US01001": 15.0,
        "0500000US01002": math.sqrt(30**2 + 40**2 + 25**2),
        "0500000US01003": math.sqrt(24 * 3**2),
        "0500000US01004": None,
        "0500000US01005": None,
        "0500000US01006": None,
        "0500000US01007": None,
        "0500000US01008": 0.0,
    }


def _assert_close_map(actual: dict[str, float | None], expected: dict[str, float | None]) -> None:
    assert actual.keys() == expected.keys()
    for geo_id, want in expected.items():
        got = actual[geo_id]
        if want is None:
            assert got is None, f"{geo_id}: expected None, got {got!r}"
        else:
            assert got is not None and math.isclose(got, want, rel_tol=1e-12, abs_tol=1e-12), (
                f"{geo_id}: expected {want!r}, got {got!r}"
            )


def test_b16004_server_columns_include_all_24_estimate_and_moe_pairs() -> None:
    contract = json.loads(
        (HERE / "sources" / "acs_moving_internet_language_county_2024.json").read_text(
            encoding="utf-8"
        )
    )
    server = next(s for s in contract["servers"] if s["server"] == "table-b16004")
    cols = set(server["customProperties"][0]["value"]["columns"])
    missing = [
        col
        for code in LEP_CELL_CODES
        for col in (f"B16004_E{code}", f"B16004_M{code}")
        if col not in cols
    ]
    assert not missing, f"table-b16004 missing columns: {missing}"


def test_lep_zero_estimate_moe_deduplication_in_duckdb_and_docspec(tmp_path: Path) -> None:
    expr = _lep_moe_expr()
    rows = _build_lep_test_rows()
    cols = list(rows[0].keys())
    arrow_table = pa.table(
        {c: pa.array([r[c] for r in rows], type=pa.string()) for c in cols},
    )

    # 1. DuckDB evaluation.
    con = duckdb.connect()
    add_functions(con, "number", "whole", "measure", "margin")
    con.register("raw", arrow_table)
    duck_rows = con.execute(
        f"SELECT raw.geo_id, {expr} AS adult_18plus_lep_pop_moe "
        "FROM raw GROUP BY raw.geo_id ORDER BY raw.geo_id"
    ).fetchall()
    duck_actual = {geo: val for geo, val in duck_rows}
    _assert_close_map(duck_actual, _expected_lep_moes())

    # 2. DocSpec DataFusion evaluation.
    docspec_bin = shutil.which("docspec") or str(Path.home() / ".cargo" / "bin" / "docspec")
    if not Path(docspec_bin).is_file():
        pytest.skip("docspec binary not available")
    out = _run_docspec(
        tmp_path,
        {"raw": arrow_table},
        [
            {
                "name": "lep",
                "sql": (
                    f"SELECT raw.geo_id, {expr} AS adult_18plus_lep_pop_moe "
                    "FROM raw GROUP BY raw.geo_id"
                ),
            }
        ],
        [("lep", ["geo_id", "adult_18plus_lep_pop_moe"], ["geo_id"])],
    )["lep"]
    df_actual = {r["geo_id"]: r["adult_18plus_lep_pop_moe"] for r in out}
    _assert_close_map(df_actual, _expected_lep_moes())


def test_share_margin_domain_guards_in_duckdb() -> None:
    con = duckdb.connect()
    add_functions(con, "share_margin")
    cases = [
        ((203119.0, 5070.0, 630498.0, 831.0), 0.008030044578210323),
        ((50.0, 3.0, 100.0, 8.0), 0.05),
        ((0.0, 3.0, 100.0, 5.0), 0.03),
        ((100.0, 5.0, 100.0, 3.0), 0.04),
        ((100.0, 5.0, 100.0, 5.0), 0.0),
        ((0.0, 3.0, 0.0, 5.0), None),
        ((50.0, 3.0, 100.0, -8.0), None),
        ((-1.0, 3.0, 100.0, 5.0), None),
        ((50.0, -3.0, 100.0, 5.0), None),
        ((101.0, 3.0, 100.0, 5.0), None),
        ((50.0, 3.0, -100.0, 5.0), None),
    ]
    for args, expected in cases:
        got = con.execute("SELECT share_margin(?, ?, ?, ?)", list(args)).fetchone()[0]
        if expected is None:
            assert got is None, f"args={args}: expected None, got {got!r}"
        else:
            assert got is not None and math.isclose(got, expected, rel_tol=1e-15, abs_tol=1e-15), (
                f"args={args}: expected {expected!r}, got {got!r}"
            )


def test_mart7_moe_plain_words_and_wording_caps() -> None:
    contract = json.loads(
        (
            HERE / "answers" / "contracts" / "mart_7_equity_disability_tribal_litigation.json"
        ).read_text(encoding="utf-8")
    )
    plain = json.loads((HERE / "plain_words.json").read_text(encoding="utf-8"))
    words = json.loads((HERE / "wording.json").read_text(encoding="utf-8"))

    moe_cols = {
        "acs_b18101_adult_disability_rate_moe",
        "acs_no_internet_share_moe",
        "acs_adult_18plus_lep_share_moe",
    }
    props = {p["name"]: p.get("description", "") for p in contract["schema"][0]["properties"]}
    for col in moe_cols:
        raw_desc = props[col]
        assert raw_desc in plain["texts"], f"Missing plain_words key for {col}: {raw_desc}"
        friendly = plain["texts"][raw_desc]
        assert "0 to 1 scale" in friendly
        assert "as a share from 0 to 1" not in friendly
        assert len(friendly) <= 256, f"{col} plain_words too long ({len(friendly)}): {friendly}"

    table = {"contract_object": "mart_7_equity_disability_tribal_litigation", "contract": contract}
    publish.use_plain_words([table], plain)
    for col in moe_cols:
        updated = next(
            p["description"] for p in contract["schema"][0]["properties"] if p["name"] == col
        )
        assert "0 to 1 scale" in updated

    limitation = next(
        line
        for line in words["mart_7_equity_disability_tribal_litigation"]["limitations"]
        if "_moe" in line
    )
    assert len(limitation) <= 256
