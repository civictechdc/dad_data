"""Unit, parity, and negative-control tests for native precinct_towns and _eavs_core helpers."""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import types

import numpy as np
import pandas as pd
import pyarrow as pa
import pytest

from functions._eavs_core.fips_helpers import (
    align_by_eavs_row_id_or_4tuple,
    has_valid_eavs_row_id,
    make_normalized_4tuple_key,
    normalize_fips_scalar,
    normalize_fips_series,
)
from functions._eavs_core.io_helpers import (
    clean_opt_str,
    clean_opt_str_scalar,
    col_nonneg,
    extract_value,
    is_exact_int_array,
    nonneg_float,
    normalize_year_state_keys,
    safe_rate,
    to_arrow_string,
)
from functions.precinct_towns.rules import (
    CT_CROSSWALK_COLUMNS,
    CT_TOWN_CROSSWALK_PATH,
    load_ct_town_table,
    match_precincts_to_towns,
)

HERE = Path(__file__).resolve().parents[1]
PT_DIR = HERE / "functions" / "precinct_towns"
CORE_DIR = HERE / "functions" / "_eavs_core"
EXPECTED_CT_CSV_SHA256 = "fb9fe5fd157878b576b2f1d87d88f69c8a5f113d434c9c3dd0bd490352e07892"


def _load_run_module(monkeypatch: pytest.MonkeyPatch):
    fake_mod = types.ModuleType("docspec_function")
    fake_mod.table_function = lambda fn: fn  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "docspec_function", fake_mod)
    spec = importlib.util.spec_from_file_location("precinct_towns_run_test", PT_DIR / "run.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakeArrowTable:
    def __init__(self, frame: pd.DataFrame) -> None:
        self._frame = frame

    def to_pandas(self) -> pd.DataFrame:
        return self._frame


def test_no_eavs_imports_and_function_json_files_exist():
    checked = [
        PT_DIR / "run.py",
        PT_DIR / "rules.py",
        CORE_DIR / "io_helpers.py",
        CORE_DIR / "fips_helpers.py",
    ]
    for path in checked:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert not any(
                    alias.name == "eavs" or alias.name.startswith("eavs.") for alias in node.names
                ), f"Unexpected eavs import in {path}: {ast.dump(node)}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module != "eavs" and not node.module.startswith("eavs."), (
                    f"Unexpected eavs import in {path}: {node.module}"
                )

    spec = json.loads((PT_DIR / "function.json").read_text(encoding="utf-8"))
    listed = spec["files"]
    for rel in (
        "functions/precinct_towns/run.py",
        "functions/precinct_towns/rules.py",
        "functions/precinct_towns/assets/ct_town_planning_region_fips.csv",
        "functions/_eavs_core/io_helpers.py",
        "functions/_eavs_core/fips_helpers.py",
    ):
        assert rel in listed
    for rel in listed:
        assert (HERE / rel).is_file(), f"Missing listed file: {rel}"


# Removable once ticket seeufdd-k5bb drops the pinned `eavs` dependency.
def test_parity_with_installed_eavs():
    eavs = pytest.importorskip("eavs")
    eavs_fips = pytest.importorskip("eavs.fips")
    eavs_io = pytest.importorskip("eavs.io")

    eavs_csv = Path(eavs.__file__).parent / "assets" / "ct_town_planning_region_fips.csv"
    local_bytes = CT_TOWN_CROSSWALK_PATH.read_bytes()
    assert local_bytes == eavs_csv.read_bytes()
    assert hashlib.sha256(local_bytes).hexdigest() == EXPECTED_CT_CSV_SHA256

    str_samples = [
        None,
        pd.NA,
        float("nan"),
        "",
        "   ",
        "nan",
        "None",
        "<NA>",
        "  hello  ",
        42,
        pa.scalar(None, type=pa.string()),
        pa.scalar("  world  "),
    ]
    for sample in str_samples:
        assert clean_opt_str_scalar(sample) == eavs_io.clean_opt_str_scalar(sample)
    pd.testing.assert_series_equal(
        clean_opt_str(pd.Series(str_samples, dtype=object)),
        eavs_io.clean_opt_str(pd.Series(str_samples, dtype=object)),
        check_exact=True,
    )

    fips_samples = [
        None,
        pd.NA,
        "",
        "  ",
        "<NA>",
        "0<NA>",
        "nan",
        "null",
        "NA",
        "None",
        "09",
        "501",
        "1234",
        "1234.0",
        "09120",
        "900108070",
        "0900108070.0",
        "WI_31525",
    ]
    for sample in fips_samples:
        assert normalize_fips_scalar(sample) == eavs_fips.normalize_fips_scalar(sample)
    pd.testing.assert_series_equal(
        normalize_fips_series(pd.Series(fips_samples, dtype=object)),
        eavs_fips.normalize_fips_series(pd.Series(fips_samples, dtype=object)),
        check_exact=True,
    )

    left_df = pd.DataFrame(
        {
            "Year": [2024, 2024, 2024],
            "State_Abbr": ["ct", "wi", "me"],
            "FIPSCode": ["900108070", "55087", "2300560545.0"],
            "Jurisdiction_Name": [" Bridgeport   Town ", "Greenville", "Portland City"],
            "eavs_row_id": ["r1", "r2", "r3"],
        }
    )
    right_df = pd.DataFrame(
        {
            "Year": [2024, 2024, 2024],
            "State_Abbr": ["WI", "CT", "ME"],
            "FIPSCode": ["55087", "0900108070", "2300560545"],
            "Jurisdiction_Name": ["GREENVILLE", "BRIDGEPORT TOWN", "PORTLAND CITY"],
            "eavs_row_id": ["r2", "r1", "r3"],
            "val": [10, 20, 30],
        }
    )
    for req_u in (True, False):
        assert has_valid_eavs_row_id(left_df, require_unique=req_u) == (
            eavs_fips.has_valid_eavs_row_id(left_df, require_unique=req_u)
        )
    pd.testing.assert_series_equal(
        make_normalized_4tuple_key(left_df),
        eavs_fips.make_normalized_4tuple_key(left_df),
        check_exact=True,
    )
    pd.testing.assert_frame_equal(
        align_by_eavs_row_id_or_4tuple(left_df, right_df, value_cols=["val"]),
        eavs_fips.align_by_eavs_row_id_or_4tuple(left_df, right_df, value_cols=["val"]),
        check_exact=True,
    )
    left_no_id = left_df.drop(columns=["eavs_row_id"])
    right_no_id = right_df.drop(columns=["eavs_row_id"])
    pd.testing.assert_frame_equal(
        align_by_eavs_row_id_or_4tuple(left_no_id, right_no_id, value_cols=["val"]),
        eavs_fips.align_by_eavs_row_id_or_4tuple(left_no_id, right_no_id, value_cols=["val"]),
        check_exact=True,
    )

    native_ct = load_ct_town_table()
    eavs_pr_map = eavs_fips.load_ct_planning_region_map()
    assert {k: v[0] for k, v in native_ct.items()} == eavs_pr_map
    assert len(native_ct) == 169
    assert all(name for _, name in native_ct.values())


def test_core_helpers_standalone_and_edge_cases():
    assert to_arrow_string(pd.Series(["a", None, 3], dtype=object)).dtype == pd.ArrowDtype(
        pa.string()
    )
    assert is_exact_int_array(np.array([1.0, 2.0, 3.0])) is True
    assert is_exact_int_array(np.array([1.0, 2.5])) is False
    assert is_exact_int_array(np.array([float(1 << 53)])) is False
    assert is_exact_int_array(pd.Series([1, pd.NA], dtype="Int64")) is False

    yr_st = normalize_year_state_keys(pd.DataFrame({"Year": [2024], "State_Abbr": [" va "]}))
    assert yr_st["Year"].tolist() == [2024]
    assert yr_st["State_Abbr"].tolist() == ["VA"]
    with pytest.raises(ValueError, match="duplicate"):
        normalize_year_state_keys(pd.DataFrame({"Year": [2024, 2024], "State_Abbr": ["VA", "va"]}))
    with pytest.raises(ValueError, match="boolean"):
        normalize_year_state_keys(pd.DataFrame({"Year": [True], "State_Abbr": ["VA"]}))

    nn = nonneg_float(pd.Series([1, -2, np.inf, "bad", None], dtype=object))
    assert nn.tolist()[0] == 1.0
    assert nn.isna().tolist() == [False, True, True, True, True]

    df_num = pd.DataFrame({"a": [2, -1], "b": [3, 4]})
    assert col_nonneg(df_num, "missing").isna().all()
    assert extract_value(df_num, ("a", "b")).tolist() == [5.0, 4.0]
    rates = safe_rate(pd.Series([1, 2, 3]), pd.Series([4, 0, pd.NA]))
    assert rates.iloc[0] == 0.25
    assert pd.isna(rates.iloc[1]) and pd.isna(rates.iloc[2])

    # Unicode digits are not treated as ASCII FIPS digits for zero-padding.
    assert normalize_fips_scalar("١٢٣") == "١٢٣"
    assert normalize_fips_scalar("٠٨") == "٠٨"
    with pytest.raises(ValueError, match="Expected scalar value"):
        clean_opt_str_scalar([1, 2])
    with pytest.raises(ValueError, match="Expected scalar value"):
        clean_opt_str_scalar(pa.scalar([1, 2]))
    with pytest.raises(ValueError, match="Expected scalar FIPS value"):
        normalize_fips_scalar([1, 2])
    edge_keys = make_normalized_4tuple_key(
        pd.DataFrame(
            {
                "Year": [float("inf"), 2024.5, True, 2024.0],
                "State_Abbr": pd.Series(
                    [pa.scalar(None, type=pa.string()), "ct", "CT", "CT"], dtype=object
                ),
                "FIPSCode": ["0900108070", "0900108070", "0900108070", "0900108070"],
                "Jurisdiction_Name": pd.Series(
                    [pa.scalar(None, type=pa.string()), "a", "b", " c "], dtype=object
                ),
            }
        )
    )
    assert edge_keys.tolist() == [
        "\x1f\x1f0900108070\x1f",
        "\x1fCT\x1f0900108070\x1fA",
        "\x1fCT\x1f0900108070\x1fB",
        "2024\x1fCT\x1f0900108070\x1fC",
    ]
    for blank in ("", "<NA>", "0<NA>", "nan", "null", "NA", "None", None, pd.NA):
        assert normalize_fips_scalar(blank) is None
    assert normalize_fips_series(pd.Series(["", "0<NA>", "900108070", None])).isna().tolist() == [
        True,
        True,
        False,
        True,
    ]
    assert align_by_eavs_row_id_or_4tuple(
        pd.DataFrame({"x": [1]}), pd.DataFrame({"x": [1]}), value_cols=[]
    ).empty
    with pytest.raises(ValueError, match="duplicate normalized 4-tuple"):
        dup_r = pd.DataFrame(
            {
                "Year": [2024, 2024],
                "State_Abbr": ["VA", "VA"],
                "FIPSCode": ["51001", "51001"],
                "Jurisdiction_Name": ["A", "A"],
                "v": [1, 2],
            }
        )
        align_by_eavs_row_id_or_4tuple(dup_r.iloc[:1], dup_r, value_cols=["v"])


def test_load_ct_town_table_integrity_di_and_negative_controls(tmp_path: Path):
    table = load_ct_town_table()
    assert len(table) == 169
    assert len({pr for pr, _ in table.values()}) == 9
    assert all(len(fips) == 10 and fips.isascii() and fips.isdigit() for fips in table)
    assert all(
        len(pr) == 5 and pr.isascii() and pr.isdigit() and bool(name) for pr, name in table.values()
    )
    assert table["0900108070"] == ("09120", "BRIDGEPORT TOWN")
    assert table["0900337070"] == ("09110", "HARTFORD TOWN")

    for blank_path in ("", "   ", Path("   ")):
        with pytest.raises(ValueError, match="must not be blank"):
            load_ct_town_table(blank_path)  # type: ignore[arg-type]
    for dir_path in (Path(""), tmp_path):
        with pytest.raises(ValueError, match="must be a file"):
            load_ct_town_table(dir_path)

    custom = tmp_path / "ct_custom.csv"
    custom.write_text(
        f"{','.join(CT_CROSSWALK_COLUMNS)}\n0900108070,09120,CUSTOM TOWN\n",
        encoding="utf-8",
    )
    assert load_ct_town_table(custom) == {"0900108070": ("09120", "CUSTOM TOWN")}

    bad_cases = [
        ("two_col.csv", "legacy_cousub_fips,planning_region_fips\n0900108070,09120\n", "header"),
        (
            "extra_col.csv",
            "legacy_cousub_fips,planning_region_fips,town_name\n0900108070,09120,BRIDGEPORT,EXTRA\n",
            "Ragged",
        ),
        (
            "short_row.csv",
            "legacy_cousub_fips,planning_region_fips,town_name\n0900108070,09120\n",
            "Ragged",
        ),
        (
            "blank_name.csv",
            "legacy_cousub_fips,planning_region_fips,town_name\n0900108070,09120,   \n",
            "Blank",
        ),
        (
            "dup_fips.csv",
            (
                "legacy_cousub_fips,planning_region_fips,town_name\n"
                "0900108070,09120,BRIDGEPORT TOWN\n"
                "0900108070,09120,BRIDGEPORT DUP\n"
            ),
            "Duplicate",
        ),
        ("header_only.csv", "legacy_cousub_fips,planning_region_fips,town_name\n", "no rows"),
        ("empty.csv", "", "header"),
        (
            "bad_fips.csv",
            "legacy_cousub_fips,planning_region_fips,town_name\nBAD_FIPS,NOT5,BRIDGEPORT TOWN\n",
            "Invalid CT FIPS format",
        ),
        (
            "truncated_fips.csv",
            "legacy_cousub_fips,planning_region_fips,town_name\n900108070,9120,BRIDGEPORT TOWN\n",
            "Invalid CT FIPS format",
        ),
        (
            "non_ct_prefix.csv",
            "legacy_cousub_fips,planning_region_fips,town_name\n2500108070,09120,BRIDGEPORT TOWN\n",
            "Invalid CT FIPS format",
        ),
        (
            "unicode_digits.csv",
            "legacy_cousub_fips,planning_region_fips,town_name\n٠٩٠٠١٠٨٠٧٠,٠٩١٢٠,BRIDGEPORT TOWN\n",
            "Invalid CT FIPS format",
        ),
    ]
    for fname, body, match in bad_cases:
        bad = tmp_path / fname
        bad.write_text(body, encoding="utf-8")
        with pytest.raises(ValueError, match=match):
            load_ct_town_table(bad)


def test_match_precincts_all_seven_states_and_fast_path():
    # ME: 10-digit, 5-digit, name fallback.
    me_vcu = pd.DataFrame(
        [
            {
                "canonical_geo_id": "2300560545",
                "cousub_geoid_10": "2300560545",
                "Jurisdiction_Name": "PORTLAND CITY",
                "county_fips_2022": "23005",
            }
        ]
    )
    me_pbw = pd.DataFrame(
        [
            {"county_fips_2022": "23005", "precinct_id_canonical": "2024:ME:23005:2300560545"},
            {"county_fips_2022": "23005", "precinct_id_canonical": "2024:ME:23005:60545"},
            {"county_fips_2022": "23005", "precinct_id_canonical": "2024:ME:23005:PORTLAND"},
        ]
    )
    assert match_precincts_to_towns("ME", me_pbw, me_vcu).tolist() == ["2300560545"] * 3

    # CT: vendored CSV town-name seeding (blank Jurisdiction_Name), legacy county, bridge, prefix.
    ct_vcu = pd.DataFrame(
        [
            {
                "canonical_geo_id": "0900108070",
                "Jurisdiction_Name": None,
                "county_fips_2022": "09120",
            },
            {
                "canonical_geo_id": "0900337070",
                "Jurisdiction_Name": None,
                "county_fips_2022": "09110",
            },
            {
                "canonical_geo_id": "0900118500",
                "Jurisdiction_Name": None,
                "county_fips_2022": "09190",
            },
        ]
    )
    ct_bridge = pd.DataFrame(
        [{"ct_town_fips": "0900118500", "town_name": "DANBURY ALT", "county_fips_2022": "09190"}]
    )
    ct_pbw = pd.DataFrame(
        [
            {"county_fips_2022": "09120", "precinct_id_canonical": "2024:CT:09120:12-BRIDGEPORT D"},
            {
                "county_fips_2022": "09120",
                "precinct_id_canonical": "2024:CT:09120:12-BRIDGEPORT DIST 1",
            },
            {"county_fips_2022": "09003", "precinct_id_canonical": "2024:CT:09003:HARTFORD PCT 2"},
            {"county_fips_2022": "09190", "precinct_id_canonical": "2024:CT:09190:DANBURY ALT"},
        ]
    )
    ct_out = match_precincts_to_towns("CT", ct_pbw, ct_vcu, ct_town_bridge=ct_bridge).tolist()
    assert pd.isna(ct_out[0])
    assert ct_out[1:] == ["0900108070", "0900337070", "0900118500"]

    # RI: numeric/alpha precinct suffix strip.
    ri_vcu = pd.DataFrame(
        [
            {
                "canonical_geo_id": "4400759000",
                "Jurisdiction_Name": "PROVIDENCE CITY",
                "county_fips_2022": "44007",
            }
        ]
    )
    ri_pbw = pd.DataFrame(
        [{"county_fips_2022": "44007", "precinct_id_canonical": "2024:RI:44007:PROVIDENCE 101A"}]
    )
    assert match_precincts_to_towns("RI", ri_pbw, ri_vcu).tolist() == ["4400759000"]

    # MA: direction expansion + MANCHESTER-BY-THE-SEA T truncation.
    ma_vcu = pd.DataFrame(
        [
            {
                "canonical_geo_id": "2500946365",
                "Jurisdiction_Name": "NORTH ANDOVER TOWN",
                "county_fips_2022": "25009",
            },
            {
                "canonical_geo_id": "2500940150",
                "Jurisdiction_Name": "MANCHESTER-BY-THE-SEA T",
                "county_fips_2022": "25009",
            },
        ]
    )
    ma_pbw = pd.DataFrame(
        [
            {
                "county_fips_2022": "25009",
                "precinct_id_canonical": "2024:MA:25009:N. ANDOVER PCT 2",
            },
            {
                "county_fips_2022": "25009",
                "precinct_id_canonical": "2024:MA:25009:MANCHESTER-BY-THE-SEA WARD 1",
            },
        ]
    )
    assert match_precincts_to_towns("MA", ma_pbw, ma_vcu).tolist() == ["2500946365", "2500940150"]

    # NH: WARD 01 + town fallback + single-VCU fallback.
    nh_vcu = pd.DataFrame(
        [
            {
                "canonical_geo_id": "3301314200",
                "Jurisdiction_Name": "CONCORD 01",
                "county_fips_2022": "33013",
            },
            {
                "canonical_geo_id": "3301306580",
                "Jurisdiction_Name": "BOW TOWN",
                "county_fips_2022": "33013",
            },
        ]
    )
    nh_pbw = pd.DataFrame(
        [
            {"county_fips_2022": "33013", "precinct_id_canonical": "2024:NH:33013:CONCORD WARD 01"},
            {"county_fips_2022": "33013", "precinct_id_canonical": "2024:NH:33013:BOW"},
        ]
    )
    assert match_precincts_to_towns("NH", nh_pbw, nh_vcu).tolist() == ["3301314200", "3301306580"]

    # VT: BURGH->BURG normalization + 15-char truncation.
    vt_vcu = pd.DataFrame(
        [
            {
                "canonical_geo_id": "5000766175",
                "Jurisdiction_Name": "SOUTH BURLINGTO",
                "county_fips_2022": "50007",
            },
            {
                "canonical_geo_id": "5000100001",
                "Jurisdiction_Name": "TESTSBURG",
                "county_fips_2022": "50001",
            },
        ]
    )
    vt_pbw = pd.DataFrame(
        [
            {"county_fips_2022": "50007", "precinct_id_canonical": "2024:VT:50007:S. BURLINGTON"},
            {"county_fips_2022": "50001", "precinct_id_canonical": "2024:VT:50001:TESTSBURGH"},
        ]
    )
    assert match_precincts_to_towns("VT", vt_pbw, vt_vcu).tolist() == ["5000766175", "5000100001"]

    # WI: 10-digit COUSUB, typed Town/City/Village, multi-county VCU, reporting_years_csv ranking,
    # unambiguous Town<->Village fallback, and ambiguous Town+Village non-conflation.
    wi_vcu = pd.DataFrame(
        [
            {
                "canonical_geo_id": "WI_31525",
                "cousub_geoid_10": "5508731525",
                "Jurisdiction_Name": "VILLAGE OF GREENVILLE",
                "county_fips_2022": "55087",
                "is_multi_county_vcu": False,
                "first_eavs_year": 2022,
                "last_eavs_year": 2024,
                "reporting_years_csv": "2022,2024",
            },
            {
                "canonical_geo_id": "WI_90010",
                "cousub_geoid_10": "5502590010",
                "Jurisdiction_Name": "CITY OF SPLITVILLE - MULTIPLE COUNTIES",
                "county_fips_2022": None,
                "is_multi_county_vcu": True,
                "first_eavs_year": 2016,
                "last_eavs_year": 2024,
                "reporting_years_csv": "2016,2020,2024",
            },
            {
                "canonical_geo_id": "WI_90020",
                "cousub_geoid_10": "5510590020",
                "Jurisdiction_Name": "TOWN OF RANKED",
                "county_fips_2022": "55105",
                "is_multi_county_vcu": False,
                "first_eavs_year": 2016,
                "last_eavs_year": 2024,
                "reporting_years_csv": "2016,2020",
            },
            {
                "canonical_geo_id": "WI_90021",
                "cousub_geoid_10": "5510590021",
                "Jurisdiction_Name": "TOWN OF RANKED",
                "county_fips_2022": "55105",
                "is_multi_county_vcu": False,
                "first_eavs_year": 2020,
                "last_eavs_year": 2022,
                "reporting_years_csv": "2020,2022,2024",
            },
            {
                "canonical_geo_id": "WI_90030",
                "cousub_geoid_10": "5510590030",
                "Jurisdiction_Name": "TOWN OF BOTH",
                "county_fips_2022": "55105",
                "is_multi_county_vcu": False,
                "first_eavs_year": 2016,
                "last_eavs_year": 2020,
                "reporting_years_csv": "2016,2020",
            },
            {
                "canonical_geo_id": "WI_90031",
                "cousub_geoid_10": "5510590031",
                "Jurisdiction_Name": "VILLAGE OF BOTH",
                "county_fips_2022": "55105",
                "is_multi_county_vcu": False,
                "first_eavs_year": 2016,
                "last_eavs_year": 2024,
                "reporting_years_csv": "2024",
            },
        ]
    )
    wi_pbw = pd.DataFrame(
        [
            {
                "Year": 2024,
                "county_fips_2022": "55087",
                "precinct_id_canonical": "2024:WI:55087:5508731525",
            },
            {
                "Year": 2024,
                "county_fips_2022": "55087",
                "precinct_id_canonical": "2024:WI:55087:TOWN OF GREENVILLE",
            },
            {
                "Year": 2024,
                "county_fips_2022": "55025",
                "precinct_id_canonical": "2024:WI:55025:CITY OF SPLITVILLE WARD 1",
            },
            {
                "Year": 2024,
                "county_fips_2022": "55105",
                "precinct_id_canonical": "2024:WI:55105:TOWN OF RANKED",
            },
            {
                "Year": 2024,
                "county_fips_2022": "55105",
                "precinct_id_canonical": "2024:WI:55105:VILLAGE OF BOTH",
            },
            {
                "Year": 2024,
                "county_fips_2022": "55105",
                "precinct_id_canonical": "2024:WI:55105:TOWN OF BOTH",
            },
            {
                "Year": 2024,
                "county_fips_2022": "55105",
                "precinct_id_canonical": "2024:WI:55105:VILLAGE OF GHOST",
            },
        ]
    )
    wi_out = match_precincts_to_towns("WI", wi_pbw, wi_vcu).tolist()
    assert wi_out[:6] == [
        "WI_31525",
        "WI_31525",
        "WI_90010",
        "WI_90021",
        "WI_90031",
        "WI_90030",
    ]
    assert pd.isna(wi_out[6])

    # Single village triggers unambiguous fallback; two active types do NOT cross-match.
    wi_both_missing_town = wi_pbw.iloc[[5]].copy()
    wi_only_village_same_body = wi_vcu[wi_vcu["canonical_geo_id"] == "WI_90031"].copy()
    assert match_precincts_to_towns(
        "WI", wi_both_missing_town, wi_only_village_same_body
    ).tolist() == ["WI_90031"]
    # Untyped name stays unmatched when both Town and Village exist in the same county.
    wi_city_only = pd.DataFrame(
        [
            {
                "canonical_geo_id": "WI_90040",
                "cousub_geoid_10": "5510590040",
                "Jurisdiction_Name": "TOWN OF DUAL",
                "county_fips_2022": "55105",
                "is_multi_county_vcu": False,
                "first_eavs_year": 2024,
                "last_eavs_year": 2024,
                "reporting_years_csv": "2024",
            },
            {
                "canonical_geo_id": "WI_90041",
                "cousub_geoid_10": "5510590041",
                "Jurisdiction_Name": "VILLAGE OF DUAL",
                "county_fips_2022": "55105",
                "is_multi_county_vcu": False,
                "first_eavs_year": 2024,
                "last_eavs_year": 2024,
                "reporting_years_csv": "2024",
            },
        ]
    )
    wi_untyped_dual = pd.DataFrame(
        [{"Year": 2024, "county_fips_2022": "55105", "precinct_id_canonical": "2024:WI:55105:DUAL"}]
    )
    assert pd.isna(match_precincts_to_towns("WI", wi_untyped_dual, wi_city_only).iloc[0])

    # Direct canonical_geo_id fast path & unknown state fallback.
    direct_pbw = pd.DataFrame({"canonical_geo_id": ["2300560545"]})
    assert match_precincts_to_towns("XX", direct_pbw, me_vcu).tolist() == ["2300560545"]
    miss_pbw = pd.DataFrame({"precinct_id_canonical": ["2024:XX:99999:NOWHERE"]})
    assert pd.isna(match_precincts_to_towns("XX", miss_pbw, me_vcu).iloc[0])


def test_run_py_non_empty_and_empty(monkeypatch: pytest.MonkeyPatch):
    run_mod = _load_run_module(monkeypatch)
    fn = run_mod.precinct_towns

    towns_df = pd.DataFrame(
        [
            {
                "State_Abbr": "CT",
                "canonical_geo_id": "0900108070",
                "cousub_geoid_10": "0900108070",
                "Jurisdiction_Name": None,
                "county_fips_2022": "09120",
                "is_multi_county_vcu": False,
                "first_eavs_year": 2024,
                "last_eavs_year": 2024,
                "reporting_years_csv": "2024",
            }
        ]
    )
    precincts_df = pd.DataFrame(
        [
            {
                "Year": 2024,
                "State_Abbr": "CT",
                "county_fips_2022": "09120",
                "precinct": "2024:CT:09120:12-BRIDGEPORT DIST 1",
            }
        ]
    )
    out = fn(
        {"precincts": _FakeArrowTable(precincts_df), "towns": _FakeArrowTable(towns_df)},
        {},
    )
    assert out["canonical_geo_id"].tolist() == ["0900108070"]

    empty_precincts = precincts_df.iloc[:0].copy()
    empty_out = fn(
        {"precincts": _FakeArrowTable(empty_precincts), "towns": _FakeArrowTable(towns_df)},
        {},
    )
    assert empty_out.empty
    assert empty_out["canonical_geo_id"].dtype == "string"

    # NA Year, NA State_Abbr, duplicate caller indices [0, 0] across ME/CT, and mixed direct path.
    edge_towns = pd.concat(
        [
            towns_df,
            pd.DataFrame(
                [
                    {
                        "State_Abbr": "ME",
                        "canonical_geo_id": "2300560545",
                        "cousub_geoid_10": "2300560545",
                        "Jurisdiction_Name": "PORTLAND",
                        "county_fips_2022": "23005",
                        "is_multi_county_vcu": False,
                        "first_eavs_year": 2024,
                        "last_eavs_year": 2024,
                        "reporting_years_csv": "2024",
                    },
                    {
                        "State_Abbr": "XX",
                        "canonical_geo_id": "9999900001",
                        "cousub_geoid_10": "9999900001",
                        "Jurisdiction_Name": "DIRECT TOWN",
                        "county_fips_2022": "99999",
                        "is_multi_county_vcu": False,
                        "first_eavs_year": 2024,
                        "last_eavs_year": 2024,
                        "reporting_years_csv": "2024",
                    },
                ]
            ),
        ],
        ignore_index=True,
    )
    edge_precincts = pd.DataFrame(
        [
            {
                "Year": 2024,
                "State_Abbr": "ME",
                "county_fips_2022": "23005",
                "precinct": "2024:ME:23005:60545",
                "canonical_geo_id": pd.NA,
            },
            {
                "Year": pd.NA,
                "State_Abbr": "CT",
                "county_fips_2022": "09120",
                "precinct": "2024:CT:09120:12-BRIDGEPORT DIST 1",
                "canonical_geo_id": pd.NA,
            },
            {
                "Year": 2024,
                "State_Abbr": pd.NA,
                "county_fips_2022": "09120",
                "precinct": "2024:CT:09120:UNMATCHED",
                "canonical_geo_id": pd.NA,
            },
            {
                "Year": 2024,
                "State_Abbr": "XX",
                "county_fips_2022": "99999",
                "precinct": "2024:XX:99999:DIRECT",
                "canonical_geo_id": "9999900001",
            },
        ],
        index=[0, 0, 5, 5],
    )
    edge_out = fn(
        {"precincts": _FakeArrowTable(edge_precincts), "towns": _FakeArrowTable(edge_towns)},
        {},
    )
    assert edge_out.index.tolist() == [0, 0, 5, 5]
    assert edge_out["canonical_geo_id"].dtype == "string"
    assert edge_out["canonical_geo_id"].iloc[0] == "2300560545"
    assert edge_out["canonical_geo_id"].iloc[1] == "0900108070"
    assert pd.isna(edge_out["canonical_geo_id"].iloc[2])
    assert edge_out["canonical_geo_id"].iloc[3] == "9999900001"
