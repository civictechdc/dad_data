"""Regression tests for mart_9_vcu_jurisdictions error/outlier guards and pollworker_swap scoping (sesw4dd-osni)."""

from __future__ import annotations

from pathlib import Path
import shutil

import duckdb
import pyarrow as pa
import pytest
import test_answer_guards as guards
from test_answer_tables import answer_sql

import answers

OUTPUT_COLS = [
    "Year",
    "State_Abbr",
    "canonical_geo_id",
    "has_upstream_errata_flag",
    "eavs_turnout_tot",
    "eavs_mail_ret",
    "eavs_remov_tot",
    "eavs_pworker_tot",
    "eavs_turnout_rate_registered",
    "eavs_mail_return_rate",
    "eavs_mail_rejection_rate",
    "eavs_purge_rate_tot",
    "eavs_provisional_rejection_rate",
    "eavs_voters_per_pollworker",
]


@pytest.fixture(params=["duckdb", "docspec"])
def engine(request: pytest.FixtureRequest) -> str:
    if request.param == "docspec" and shutil.which(answers.DOCSPEC) is None:
        pytest.skip("docspec binary not available")
    return request.param


def _empty_table(schema: pa.Schema) -> pa.Table:
    return pa.table({f.name: pa.array([], type=f.type) for f in schema}, schema=schema)


def _base_town(
    *,
    year: int,
    state: str,
    geo_id: str,
    county: str,
    row_id: str,
    geo_res: str = "municipality_single_county",
    regist_tot: float = 1000.0,
    turnout_tot: float = 600.0,
    mail_trans: float = 200.0,
    mail_ret: float = 150.0,
    mail_count: float = 140.0,
    mail_rej: float = 10.0,
    turnout_mail: float = 140.0,
    turnout_ed: float = 360.0,
    turnout_ev: float = 100.0,
    prov_tot: float = 40.0,
    prov_full: float = 32.0,
    prov_part: float = 0.0,
    prov_rej: float = 8.0,
    prov_oth: float = 0.0,
    remov_tot: float = 50.0,
    remov_novote: float = 20.0,
    pworker_tot: float = 10.0,
) -> dict[str, object]:
    return {
        "Year": year,
        "State_Abbr": state,
        "canonical_geo_id": geo_id,
        "eavs_row_id": row_id,
        "Jurisdiction_Name": f"TOWN {geo_id}",
        "geo_resolution": geo_res,
        "fips_10_digit": geo_id if len(geo_id) == 10 and geo_id.isdigit() else None,
        "county_fips_2022": county,
        "eavs_regist_tot": regist_tot,
        "eavs_turnout_tot": turnout_tot,
        "eavs_mail_trans_tot": mail_trans,
        "eavs_mail_ret": mail_ret,
        "eavs_mail_count": mail_count,
        "eavs_mail_rej_tot": mail_rej,
        "eavs_turnout_mail": turnout_mail,
        "eavs_turnout_ed": turnout_ed,
        "eavs_turnout_ev": turnout_ev,
        "eavs_prov_tot": prov_tot,
        "eavs_prov_countfull": prov_full,
        "eavs_prov_countpart": prov_part,
        "eavs_prov_rej": prov_rej,
        "eavs_prov_oth": prov_oth,
        "eavs_remov_tot": remov_tot,
        "eavs_remov_novote": remov_novote,
        "eavs_pworker_tot": pworker_tot,
    }


def _build_fixture_tables() -> dict[str, pa.Table]:
    err_schema = pa.schema(
        [
            ("erratum_id", pa.string()),
            ("state_abbr", pa.string()),
            ("years", pa.string()),
            ("scope", pa.string()),
            ("places", pa.string()),
            ("marks", pa.string()),
        ]
    )
    corr_schema = pa.schema(
        [
            ("erratum_id", pa.string()),
            ("Year", pa.int64()),
            ("State_Abbr", pa.string()),
            ("level", pa.string()),
            ("FIPSCode", pa.string()),
            ("canonical_geo_id", pa.string()),
            ("action", pa.string()),
            ("columns", pa.string()),
        ]
    )
    hist_schema = pa.schema(
        [
            ("canonical_geo_id", pa.string()),
            ("geo_resolution", pa.string()),
            ("county_fips_2022", pa.string()),
        ]
    )
    ct_schema = pa.schema(
        [
            ("legacy_cousub_fips", pa.string()),
            ("planning_region_fips", pa.string()),
            ("town_name", pa.string()),
        ]
    )
    bridge_schema = pa.schema(
        [
            ("canonical_geo_id", pa.string()),
            ("county_fips_2022", pa.string()),
        ]
    )
    split_schema = pa.schema(
        [
            ("place_id", pa.string()),
            ("county_fips_2022", pa.string()),
            ("is_main", pa.bool_()),
        ]
    )
    crows_schema = pa.schema(
        [
            ("Year", pa.int64()),
            ("State_Abbr", pa.string()),
            ("workers_are_minimum", pa.bool_()),
            ("pollplace_ed_tot", pa.float64()),
            ("turnout_ed", pa.float64()),
            ("turnout_tot", pa.float64()),
            ("mail_rej_tot", pa.float64()),
            ("mail_ret", pa.float64()),
            ("remov_tot", pa.float64()),
            ("regist_tot", pa.float64()),
            ("confnotc_tot", pa.float64()),
            ("pworker_tot", pa.float64()),
        ]
    )

    errata_rows = [
        # Statewide errata: turnout (MA 2006), mail (ME 2006), pollworker_swap (TX 2012)
        ("MA_2006_TURNOUT_ERR", "MA", "2006", "statewide", None, "error;turnout"),
        ("ME_2006_MAIL_ERR", "ME", "2006", "statewide", None, "error;mail"),
        ("TX_2012_PWORKER_ERR", "TX", "2012", "statewide", None, "error;pollworkers"),
        # Town-level local errata in WI county 55087 (must NOT contaminate sibling WI_CLEAN!)
        ("WI_TOWN_MAIL", "WI", "2024", "jurisdiction", None, "error;mail"),
        ("WI_TOWN_TURNOUT", "WI", "2024", "jurisdiction", None, "error;turnout"),
        ("WI_TOWN_REPAIRED", "WI", "2024", "jurisdiction", None, "error;turnout"),
        ("WI_TOWN_PWORKER", "WI", "2024", "jurisdiction", None, "error;pollworkers"),
        # Whole-county pollworker erratum in IL county 17143 (must mask municipal board inside 17143)
        ("IL_COUNTY_PWORKER", "IL", "2024", "jurisdiction", "1714300000", "error;pollworkers"),
    ]
    corr_rows = [
        ("WI_TOWN_MAIL", 2024, "WI", "row", None, "WI_MAIL_BAD", "blank", "prov_tot"),
        ("WI_TOWN_TURNOUT", 2024, "WI", "row", None, "WI_TURN_BAD", "blank", "prov_tot"),
        ("WI_TOWN_REPAIRED", 2024, "WI", "row", None, "WI_TURN_SET", "set", "turnout_tot"),
        ("WI_TOWN_PWORKER", 2024, "WI", "row", None, "WI_PW_BAD", "blank", "prov_tot"),
    ]
    bridge_rows = [
        ("WI_MAIL_BAD", "55087"),
        ("WI_TURN_BAD", "55087"),
        ("WI_TURN_SET", "55087"),
        ("WI_PW_BAD", "55087"),
        ("WI_CLEAN", "55087"),
    ]
    # Synthetic county_rows triggering detected zero_mail_rejections, zero_removals, zero_pollworkers in VT 2006
    crows_rows = [
        {
            "Year": 2006,
            "State_Abbr": "VT",
            "workers_are_minimum": False,
            "pollplace_ed_tot": 2.0,
            "turnout_ed": 400.0,
            "turnout_tot": 600.0,
            "mail_rej_tot": 0.0,
            "mail_ret": 100.0,
            "remov_tot": 0.0,
            "regist_tot": 1000.0,
            "confnotc_tot": 50.0,
            "pworker_tot": 0.0,
        }
        for _ in range(12)
    ]

    town_rows = [
        _base_town(year=2006, state="MA", geo_id="2500100001", county="25001", row_id="r_ma"),
        _base_town(year=2006, state="ME", geo_id="2300100001", county="23001", row_id="r_me"),
        _base_town(year=2012, state="TX", geo_id="4800100001", county="48001", row_id="r_tx"),
        _base_town(year=2006, state="VT", geo_id="5000100001", county="50001", row_id="r_vt"),
        _base_town(year=2024, state="WI", geo_id="WI_MAIL_BAD", county="55087", row_id="r_wi_mail"),
        _base_town(year=2024, state="WI", geo_id="WI_TURN_BAD", county="55087", row_id="r_wi_turn"),
        _base_town(year=2024, state="WI", geo_id="WI_TURN_SET", county="55087", row_id="r_wi_set"),
        _base_town(year=2024, state="WI", geo_id="WI_PW_BAD", county="55087", row_id="r_wi_pw"),
        _base_town(year=2024, state="WI", geo_id="WI_CLEAN", county="55087", row_id="r_wi_clean"),
        _base_town(
            year=2024,
            state="IL",
            geo_id="IL_BOARD_PEORIA",
            county="17143",
            row_id="r_il_board",
            geo_res="municipal_board",
        ),
        # All-mail / < 2% in-person regime: 50 in-person out of 5,000 total turnout (1% < 2%)
        _base_town(
            year=2024,
            state="VT",
            geo_id="VT_LOW_INPERSON",
            county="50007",
            row_id="r_vt_low_ip",
            regist_tot=8000.0,
            turnout_tot=5000.0,
            turnout_mail=4950.0,
            turnout_ed=50.0,
            turnout_ev=0.0,
            pworker_tot=10.0,
        ),
        # Outlier > 5,000 voters per pollworker when pworker_tot <= 5: 20,000 in-person / 2 workers = 10,000
        _base_town(
            year=2024,
            state="VT",
            geo_id="VT_PW_OUTLIER",
            county="50007",
            row_id="r_vt_pw_out",
            regist_tot=30000.0,
            turnout_tot=22000.0,
            turnout_ed=20000.0,
            turnout_ev=0.0,
            pworker_tot=2.0,
        ),
        # Boundary positive control: pworker_tot = 6 (> 5) with 6,000 voters/worker stays published
        _base_town(
            year=2024,
            state="VT",
            geo_id="VT_PW_OK",
            county="50007",
            row_id="r_vt_pw_ok",
            regist_tot=50000.0,
            turnout_tot=40000.0,
            turnout_ed=36000.0,
            turnout_ev=0.0,
            pworker_tot=6.0,
        ),
    ]

    return {
        "upstream_errata": pa.Table.from_pylist(
            [dict(zip(err_schema.names, r, strict=True)) for r in errata_rows], schema=err_schema
        ),
        "corrections": pa.Table.from_pylist(
            [dict(zip(corr_schema.names, r, strict=True)) for r in corr_rows], schema=corr_schema
        ),
        "historical_places": _empty_table(hist_schema),
        "ct_towns": _empty_table(ct_schema),
        "eavs_geo_bridge": pa.Table.from_pylist(
            [dict(zip(bridge_schema.names, r, strict=True)) for r in bridge_rows],
            schema=bridge_schema,
        ),
        "split_cities": _empty_table(split_schema),
        "county_rows": pa.Table.from_pylist(crows_rows, schema=crows_schema),
        "town_offices": pa.Table.from_pylist(town_rows),
        "town_reports": _empty_table(
            pa.schema(
                [
                    ("Year", pa.int64()),
                    ("State_Abbr", pa.string()),
                    ("county_fips_2022", pa.string()),
                    ("code", pa.string()),
                    ("town", pa.string()),
                    ("kind", pa.string()),
                    ("county", pa.string()),
                    ("measure", pa.string()),
                    ("value", pa.float64()),
                ]
            )
        ),
        "towns": _empty_table(
            pa.schema(
                [
                    ("Year", pa.int64()),
                    ("State_Abbr", pa.string()),
                    ("county_fips_2022", pa.string()),
                    ("code", pa.string()),
                    ("town", pa.string()),
                    ("kind", pa.string()),
                    ("county", pa.string()),
                    ("canonical_geo_id", pa.string()),
                ]
            )
        ),
        "language_coverage": _empty_table(
            pa.schema(
                [("eavs_row_id", pa.string()), ("level", pa.string()), ("language", pa.string())]
            )
        ),
        "dim_vcu_jurisdiction": _empty_table(
            pa.schema([("canonical_geo_id", pa.string()), ("vcu_admin_grain", pa.string())])
        ),
        "timeseries_codes": _empty_table(
            pa.schema(
                [
                    ("eavs_row_id", pa.string()),
                    ("turnout_ed", pa.float64()),
                    ("turnout_ev", pa.float64()),
                ]
            )
        ),
        "verified_voting_dre_audit_2024_jurisdiction": _empty_table(
            pa.schema(
                [
                    ("eavs_row_id", pa.string()),
                    ("Year", pa.int64()),
                    ("State_Abbr", pa.string()),
                    ("fips_10_digit", pa.string()),
                    ("verifier_has_paperless_dre", pa.bool_()),
                    ("dre_agreement_status", pa.string()),
                ]
            )
        ),
    }


def _run_pipeline(
    engine: str, tmp_path: Path
) -> tuple[dict[str, dict], dict[tuple, dict], dict[tuple, dict]]:
    tables = _build_fixture_tables()
    pipeline = [
        "known_errors",
        "state_errors",
        "county_errors",
        "office_errors",
        "mart_9_vcu_jurisdictions",
    ]
    outputs = [
        (
            "county_errors",
            [
                "Year",
                "State_Abbr",
                "county_fips_2022",
                "any_error",
                "registration_error",
                "voter_roll_error",
                "mail_swap",
                "pollworker_swap",
                "turnout_error",
            ],
            ["Year", "State_Abbr", "county_fips_2022"],
        ),
        (
            "office_errors",
            [
                "Year",
                "State_Abbr",
                "canonical_geo_id",
                "fips_10_digit",
                "any_error",
                "registration_error",
                "mail_swap",
                "pollworker_swap",
                "turnout_error",
            ],
            ["Year", "State_Abbr", "canonical_geo_id"],
        ),
        (
            "mart_9_vcu_jurisdictions",
            OUTPUT_COLS,
            ["Year", "State_Abbr", "canonical_geo_id"],
        ),
    ]
    if engine == "docspec":
        res = guards._run_docspec(
            tmp_path, tables, [answers.table_step(name)[0] for name in pipeline], outputs
        )
    else:
        with duckdb.connect(config={"threads": 1}) as con:
            guards._add_macros(
                con,
                "code",
                "unless",
                "share",
                "proportion",
                "too_few",
                "mostly_zero",
                "provisional_outcomes",
                "impossible_mail",
                "counted_as_sent",
                "mail_rejections_unsure",
            )
            guards._load_duck(con, tables)
            for name in pipeline:
                con.execute(f"CREATE TABLE {name} AS {answer_sql(name)}")
            res = {
                name: con.table(name).to_arrow_table().select(cols).to_pylist()
                for name, cols, _ in outputs
            }
    m9 = {r["canonical_geo_id"]: r for r in res["mart_9_vcu_jurisdictions"]}
    ce = {(r["Year"], r["State_Abbr"], r["county_fips_2022"]): r for r in res["county_errors"]}
    oe = {(r["Year"], r["State_Abbr"], r["canonical_geo_id"]): r for r in res["office_errors"]}
    return m9, ce, oe


def test_mart9_error_and_pollworker_guards(engine: str, tmp_path: Path) -> None:
    m9, ce, oe = _run_pipeline(engine, tmp_path)

    # 1. Pollworker swap scoping: town-only WI_PW_BAD sets office_errors.pollworker_swap, NOT county_errors.pollworker_swap
    assert oe[(2024, "WI", "WI_PW_BAD")]["pollworker_swap"] is True
    assert ce[(2024, "WI", "55087")]["pollworker_swap"] is False
    assert ce[(2024, "IL", "17143")]["pollworker_swap"] is True

    # 2. Statewide guards mask ONLY their target derived rates (preserving raw filed EAVS counts under Rule 1)
    assert m9["2500100001"]["eavs_turnout_rate_registered"] is None
    assert m9["2500100001"]["eavs_turnout_tot"] == pytest.approx(600.0)
    assert m9["2500100001"]["eavs_mail_return_rate"] == pytest.approx(0.75)

    assert m9["2300100001"]["eavs_mail_return_rate"] is None
    assert m9["2300100001"]["eavs_mail_rejection_rate"] is None
    assert m9["2300100001"]["eavs_mail_ret"] == pytest.approx(150.0)
    assert m9["2300100001"]["eavs_turnout_rate_registered"] == pytest.approx(0.6)

    assert m9["4800100001"]["eavs_voters_per_pollworker"] is None
    assert m9["4800100001"]["eavs_pworker_tot"] == pytest.approx(10.0)

    # Detected statewide zero_mail_rejections, zero_removals, zero_pollworkers (VT 2006)
    assert m9["5000100001"]["eavs_mail_rejection_rate"] is None
    assert m9["5000100001"]["eavs_mail_return_rate"] == pytest.approx(0.75)
    assert m9["5000100001"]["eavs_purge_rate_tot"] is None
    assert m9["5000100001"]["eavs_remov_tot"] == pytest.approx(50.0)
    assert m9["5000100001"]["eavs_voters_per_pollworker"] is None

    # 3. Town-level office_errors mask ONLY the affected town; sibling WI_CLEAN and repaired WI_TURN_SET stay published
    assert m9["WI_MAIL_BAD"]["eavs_mail_return_rate"] is None
    assert m9["WI_MAIL_BAD"]["eavs_mail_rejection_rate"] is None
    assert m9["WI_MAIL_BAD"]["eavs_turnout_rate_registered"] == pytest.approx(0.6)

    assert m9["WI_TURN_BAD"]["eavs_turnout_rate_registered"] is None
    assert m9["WI_TURN_SET"]["eavs_turnout_rate_registered"] == pytest.approx(0.6)

    assert m9["WI_PW_BAD"]["eavs_voters_per_pollworker"] is None
    assert m9["WI_PW_BAD"]["eavs_turnout_rate_registered"] == pytest.approx(0.6)

    # Whole-county pollworker_swap masks municipal board inside that county
    assert m9["IL_BOARD_PEORIA"]["eavs_voters_per_pollworker"] is None
    assert m9["IL_BOARD_PEORIA"]["has_upstream_errata_flag"] is True

    # 4. Contract parity on eavs_voters_per_pollworker (< 2% in-person regime & <= 5 workers / > 5,000 outlier)
    assert m9["VT_LOW_INPERSON"]["eavs_voters_per_pollworker"] is None
    assert m9["VT_PW_OUTLIER"]["eavs_voters_per_pollworker"] is None
    assert m9["VT_PW_OK"]["eavs_voters_per_pollworker"] == pytest.approx(6000.0)

    # 5. Clean VCU positive control keeps all 6 exact rates and has_upstream_errata_flag = False
    clean = m9["WI_CLEAN"]
    assert clean["has_upstream_errata_flag"] is False
    assert clean["eavs_turnout_rate_registered"] == pytest.approx(0.6)
    assert clean["eavs_mail_return_rate"] == pytest.approx(0.75)
    assert clean["eavs_mail_rejection_rate"] == pytest.approx(10.0 / 150.0)
    assert clean["eavs_purge_rate_tot"] == pytest.approx(0.05)
    assert clean["eavs_provisional_rejection_rate"] == pytest.approx(0.2)
    assert clean["eavs_voters_per_pollworker"] == pytest.approx(46.0)


def test_dim_vcu_and_mart9_admin_grain_inheritance(engine: str, tmp_path: Path) -> None:
    """Build dim_vcu_jurisdiction -> mart_9_vcu_jurisdictions on DuckDB and DocSpec."""
    tables = _build_fixture_tables()
    del tables["dim_vcu_jurisdiction"]

    tables["dim_state"] = pa.Table.from_pylist(
        [
            {"State_Abbr": "MA", "state_fips": "25"},
            {"State_Abbr": "ME", "state_fips": "23"},
            {"State_Abbr": "NH", "state_fips": "33"},
            {"State_Abbr": "WI", "state_fips": "55"},
        ]
    )
    tables["dim_county_2022"] = pa.Table.from_pylist(
        [
            {"county_fips_2022": c}
            for c in ("25015", "33017", "33011", "33007", "23009", "23029", "55115")
        ]
    )
    tables["mi_spending"] = _empty_table(
        pa.schema(
            [
                ("place_id", pa.string()),
                ("place_name", pa.string()),
                ("county_fips_2022", pa.string()),
                ("place_type", pa.string()),
            ]
        )
    )
    tables["census_places"] = pa.Table.from_pylist(
        [
            {"place_id": "2501501360", "place_name": "Amherst Town city", "place_key": "AMHERST"},
            {"place_id": "3301726020", "place_name": "Farmington town", "place_key": "FARMINGTON"},
            {"place_id": "3300704000", "place_name": "Beans purchase", "place_key": "BEANS"},
            {
                "place_id": "2300911930",
                "place_name": "Central Hancock UT",
                "place_key": "CENTRALHANCOCKUT",
            },
            {
                "place_id": "2302956700",
                "place_name": "Passamaquoddy Indian Township Reservation",
                "place_key": "PASSAMAQUODDYINDIANRESERVATION",
            },
            {
                "place_id": "2302959650",
                "place_name": "Passamaquoddy Pleasant Point Reservation",
                "place_key": "PASSAMAQUODDYPLEASANTPOINTRESERVATION",
            },
            {"place_id": "5511572925", "place_name": "Shawano city", "place_key": "SHAWANO"},
        ]
    )

    juris_rows = [
        # MA AMHERST TOWN multi-year: old 2501501325 resolves to 'city' via Census name fallback
        (2020, "MA", "2020|MA|2501501325", "2501501325", "2501501325", "AMHERST TOWN", "25015"),
        (2024, "MA", "2024|MA|2501501325", "2501501325", "2501501325", "AMHERST TOWN", "25015"),
        # NH Farmington multi-year: exact COUSUB 'Farmington town' keeps 'town' across 2012 & 2024
        (2012, "NH", "2012|NH|3301726020", "3301726020", "3301726020", "FARMINGTON 00", "33017"),
        (2024, "NH", "2024|NH|3301726020", "3301726020", "3301726020", "FARMINGTON 01", "33017"),
        # Real NH city ward with no exact COUSUB match stays 'ward'
        (2024, "NH", "2024|NH|3301145141", "3301145141", "3301145141", "MANCHESTER 01", "33011"),
        # NH unincorporated place + ME UT / Reservation / Voting District
        (
            2024,
            "NH",
            "2024|NH|3300704000",
            "3300704000",
            "3300704000",
            "BEAN'S PURCHASE 00",
            "33007",
        ),
        (
            2024,
            "ME",
            "2024|ME|2300911930",
            "2300911930",
            "2300911930",
            "CENTRAL HANCOCK UT",
            "23009",
        ),
        (
            2024,
            "ME",
            "2024|ME|2302956700",
            "2302956700",
            "2302956700",
            "PASSAMAQUODDY INDIANSHIP RESERVATI",
            "23029",
        ),
        (
            2024,
            "ME",
            "2024|ME|2302959650",
            "2302959650",
            "2302959650",
            "PLEASANT POINT VOTING D",
            "23029",
        ),
        # WI Shawano County negative control: stripped " - SHAWANO COUNTY" must not mis-join Shawano city
        (
            2024,
            "WI",
            "2024|WI|WI_GRANT_SHAWANO",
            "WI_GRANT_SHAWANO",
            None,
            "GRANT - SHAWANO COUNTY",
            "55115",
        ),
    ]
    tables["jurisdictions"] = pa.Table.from_pylist(
        [
            {
                "Year": yr,
                "State_Abbr": st,
                "eavs_row_id": rid,
                "canonical_geo_id": gid,
                "FIPSCode": fips,
                "Jurisdiction_Name": name,
                "county_fips_2022": cty,
                "county_fips_2020": cty,
                "geo_resolution": "municipality_single_county",
            }
            for yr, st, rid, gid, fips, name, cty in juris_rows
        ]
    )
    tables["town_offices"] = pa.Table.from_pylist(
        [
            _base_town(year=yr, state=st, geo_id=gid, county=cty, row_id=rid)
            | {"Jurisdiction_Name": name}
            for yr, st, rid, gid, _, name, cty in juris_rows
        ]
    )

    pipeline = [
        "dim_vcu_jurisdiction",
        "known_errors",
        "state_errors",
        "county_errors",
        "office_errors",
        "mart_9_vcu_jurisdictions",
    ]
    outputs = [
        ("dim_vcu_jurisdiction", ["canonical_geo_id", "vcu_admin_grain"], ["canonical_geo_id"]),
        (
            "mart_9_vcu_jurisdictions",
            ["Year", "State_Abbr", "canonical_geo_id", "vcu_admin_grain"],
            ["Year", "State_Abbr", "canonical_geo_id"],
        ),
    ]
    if engine == "docspec":
        res = guards._run_docspec(
            tmp_path, tables, [answers.table_step(name)[0] for name in pipeline], outputs
        )
    else:
        with duckdb.connect(config={"threads": 1}) as con:
            con.execute(
                "CREATE MACRO regexp_match(text, pattern, flags := '') AS "
                "CASE WHEN flags = '' THEN list_value(regexp_extract(text, pattern, 1)) "
                "ELSE list_value(regexp_extract(text, pattern, 1, flags)) END"
            )
            guards._add_macros(
                con,
                "code",
                "place_key",
                "place_name",
                "office_fips",
                "vcu_admin_grain",
                "unless",
                "share",
                "proportion",
                "too_few",
                "mostly_zero",
                "provisional_outcomes",
                "impossible_mail",
                "counted_as_sent",
                "mail_rejections_unsure",
            )
            guards._load_duck(con, tables)
            for name in pipeline:
                sql = answer_sql(name)
                if name == "dim_vcu_jurisdiction":
                    sql = sql.replace("first_value(", "first(")
                con.execute(f"CREATE TABLE {name} AS {sql}")
            res = {
                name: con.table(name).to_arrow_table().select(cols).to_pylist()
                for name, cols, _ in outputs
            }

    expected_dim = {
        "2501501325": "city",
        "3301726020": "town",
        "3301145141": "ward",
        "3300704000": "unincorporated_place",
        "2300911930": "unincorporated_place",
        "2302956700": "reservation",
        "2302959650": "voting_district",
        "WI_GRANT_SHAWANO": "town",
    }
    dim_got = {r["canonical_geo_id"]: r["vcu_admin_grain"] for r in res["dim_vcu_jurisdiction"]}
    assert dim_got == expected_dim

    mart9_got = {
        (r["Year"], r["canonical_geo_id"]): r["vcu_admin_grain"]
        for r in res["mart_9_vcu_jurisdictions"]
    }
    assert mart9_got == {
        (2020, "2501501325"): "city",
        (2024, "2501501325"): "city",
        (2012, "3301726020"): "town",
        (2024, "3301726020"): "town",
        (2024, "3301145141"): "ward",
        (2024, "3300704000"): "unincorporated_place",
        (2024, "2300911930"): "unincorporated_place",
        (2024, "2302956700"): "reservation",
        (2024, "2302959650"): "voting_district",
        (2024, "WI_GRANT_SHAWANO"): "town",
    }
