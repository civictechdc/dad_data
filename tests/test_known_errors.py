"""Regression tests for error placement in known_errors, state_errors, county_errors, and office_errors."""

import csv
from importlib import resources
import json
from pathlib import Path
import shutil
import subprocess

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import answers

TABLES = answers.HERE / "tables"
ASSETS = answers.HERE / "assets"
COUNTY_DISTRICTS = answers.ROOT / "site" / "src" / "data" / "county_districts.csv"

BOARD_AND_ME_COUNTIES = {
    "1706613000": "17113",  # Bloomington -> McLean
    "1714000000": "17031",  # Chicago -> Cook
    "1718563000": "17183",  # Danville -> Vermilion (not Wabash 17185)
    "1722255000": "17163",  # East St. Louis -> St. Clair
    "1728326000": "17095",  # Galesburg -> Knox
    "1765000000": "17201",  # Rockford -> Winnebago
    "2938000000": "29095",  # Kansas City -> Jackson
    "2309999902": "23005",  # Chebeague Island -> Cumberland
    "2309999903": "23029",  # Edmunds Twp -> Washington
}

FALSELY_ESCALATED_CYCLES = {
    *((year, "WI") for year in (2004, 2010, 2012, 2014, 2016, 2018, 2024)),
    *((year, "ME") for year in (2010, 2014, 2016)),
}

PRESERVED_STATEWIDE_FLAGS = {
    (2006, "MD"): {"any_error": True, "turnout_error": True},
    (2006, "NY"): {"any_error": True, "turnout_error": True},
    (2006, "WI"): {"any_error": True, "turnout_error": True},
    (2022, "MA"): {"any_error": False, "pollworker_swap": True, "pollworker_floor": True},
    (2024, "MA"): {"any_error": False, "pollworker_swap": True, "pollworker_floor": True},
    (2020, "MA"): {"any_error": False, "blanks_in_other": True},
    (2020, "ME"): {"any_error": False, "blanks_in_other": True},
    (2006, "CT"): {"any_error": True},
    (2006, "ME"): {"any_error": True},
    (2006, "NH"): {"any_error": True},
    (2008, "NY"): {"any_error": True},
    (2008, "PR"): {"any_error": True},
    (2016, "PR"): {"any_error": True},
    (2020, "PR"): {"any_error": True},
}


def _sql(name: str) -> str:
    return (TABLES / f"{name}.sql").read_text(encoding="utf-8")


def _new_duckdb_conn() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute("CREATE MACRO code(v) AS lower(trim(CAST(v AS VARCHAR)))")
    con.execute("CREATE MACRO regexp_like(s, pat) AS regexp_matches(s, pat)")
    con.execute(
        "CREATE MACRO mostly_zero(answers, zero_share, largest_whole) AS "
        "coalesce(answers >= 2 AND zero_share >= 0.95 AND largest_whole > 0, false)"
    )
    con.execute("""
        CREATE TABLE upstream_errata (
            erratum_id VARCHAR, state_abbr VARCHAR, years VARCHAR,
            scope VARCHAR, places VARCHAR, marks VARCHAR
        );
        CREATE TABLE corrections (
            erratum_id VARCHAR, "Year" BIGINT, "State_Abbr" VARCHAR,
            level VARCHAR, "FIPSCode" VARCHAR, canonical_geo_id VARCHAR,
            action VARCHAR, columns VARCHAR
        );
        CREATE TABLE historical_places (
            canonical_geo_id VARCHAR, geo_resolution VARCHAR, county_fips_2022 VARCHAR
        );
        CREATE TABLE ct_towns (
            legacy_cousub_fips VARCHAR, planning_region_fips VARCHAR
        );
        CREATE TABLE eavs_geo_bridge (
            canonical_geo_id VARCHAR, county_fips_2022 VARCHAR
        );
        CREATE TABLE split_cities (
            place_id VARCHAR, county_fips_2022 VARCHAR, is_main BOOLEAN
        );
        CREATE TABLE county_rows (
            "Year" BIGINT, "State_Abbr" VARCHAR, workers_are_minimum BOOLEAN,
            pollplace_ed_tot DOUBLE, turnout_ed DOUBLE, turnout_tot DOUBLE,
            mail_rej_tot DOUBLE, mail_ret DOUBLE, remov_tot DOUBLE,
            regist_tot DOUBLE, confnotc_tot DOUBLE, pworker_tot DOUBLE
        );
    """)
    return con


def _build_error_views(con: duckdb.DuckDBPyConnection) -> None:
    for table in ("known_errors", "state_errors", "county_errors", "office_errors"):
        con.execute(f"CREATE OR REPLACE VIEW {table} AS {_sql(table)}")


def _load_asset_rows(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def _load_eavs_asset_rows(name: str) -> list[dict[str, str]]:
    asset = resources.files("eavs") / "assets" / name
    with asset.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def test_empty_places_local_errors_do_not_escalate_to_statewide() -> None:
    con = _new_duckdb_conn()
    con.executemany(
        "INSERT INTO upstream_errata VALUES (?, ?, ?, ?, ?, ?)",
        [
            ("WI_TOWN_ERR", "WI", "2012", "multi_jurisdiction", None, "error"),
            ("WI_COUNTY_TOT", "WI", "2014", "multi_jurisdiction", None, "error;registration"),
            ("WI_SPLIT_CITY", "WI", "2016", "multi_jurisdiction", None, "error"),
            ("WI_STATE_TOT_MIX", "WI", "2018", "multi_jurisdiction", None, "error"),
            ("WI_ORPHAN_EMPTY", "WI", "2024", "multi_jurisdiction", None, "error"),
            ("TX_TRUE_SW", "TX", "2020", " Statewide ", None, "error;turnout"),
            ("FL_SW_WITH_PLACE", "FL", "2020", "statewide", "1200100000", "error;mail"),
            (
                "MA_2024_PWORKER_STATUTORY_FLOOR",
                "MA",
                "2024",
                "multi_jurisdiction",
                None,
                "pollworkers;pollworker_minimum",
            ),
            (
                "MA_2020_MEDSL_BLANKS_IN_OTHER",
                "MA",
                "2020",
                "multi_jurisdiction",
                None,
                "blanks_in_other",
            ),
            (
                "MD_2006_PRE2020_REPORTING_GAPS",
                "MD",
                "2006",
                "multi_jurisdiction",
                None,
                "error;turnout",
            ),
            (
                "ME_2006_MAIL_BALLOTS_TWICE",
                "ME",
                "2006",
                "multi_jurisdiction",
                None,
                "error",
            ),
            ("NY_2008_ROW", "NY", "2008", "multi_jurisdiction", None, "error"),
            ("PR_2020_ROW", "PR", "2020", "multi_jurisdiction", None, "error"),
            ("WI_LOST", "WI", "2020", "statewide", None, "answers_lost"),
            ("WI_NULL_MARK", "WI", "2022", "statewide", None, None),
        ],
    )
    con.executemany(
        'INSERT INTO corrections (erratum_id, "Year", "State_Abbr", level, canonical_geo_id) '
        "VALUES (?, ?, ?, ?, ?)",
        [
            ("WI_TOWN_ERR", 2012, "WI", "row", "WI_43875"),
            ("WI_COUNTY_TOT", 2014, "WI", "county_total", "55043"),
            ("WI_SPLIT_CITY", 2016, "WI", "row", "WI_53000"),
            ("WI_STATE_TOT_MIX", 2018, "WI", "state_total", "WI"),
            ("WI_STATE_TOT_MIX", 2018, "WI", "row", "WI_48000"),
            ("ME_2006_MAIL_BALLOTS_TWICE", 2006, "ME", "row", "23001"),
            ("NY_2008_ROW", 2008, "NY", "row", "36000"),
            ("PR_2020_ROW", 2020, "PR", "row", "72000"),
        ],
    )
    con.executemany(
        "INSERT INTO historical_places VALUES (?, ?, ?)",
        [
            ("36000", "statewide", None),
            ("72000", "territory_statewide", None),
        ],
    )
    con.executemany(
        "INSERT INTO eavs_geo_bridge VALUES (?, ?)",
        [
            ("WI_43875", "55087"),
            ("WI_48000", "55025"),
        ],
    )
    con.executemany(
        "INSERT INTO split_cities VALUES (?, ?, ?)",
        [
            ("WI_53000", "55079", True),
            ("WI_53000", "55133", False),
        ],
    )
    _build_error_views(con)

    state_rows = {
        (yr, st): (any_err, turnout, blanks, mail, pwork, floor)
        for yr, st, any_err, turnout, blanks, mail, pwork, floor in con.execute(
            'SELECT "Year", "State_Abbr", any_error, turnout_error, blanks_in_other, '
            "mail_swap, pollworker_swap, pollworker_floor FROM state_errors"
        ).fetchall()
    }
    assert state_rows == {
        (2020, "TX"): (True, True, False, False, False, False),
        (2020, "FL"): (True, False, False, True, False, False),
        (2024, "MA"): (False, False, False, False, True, True),
        (2020, "MA"): (False, False, True, False, False, False),
        (2006, "MD"): (True, True, False, False, False, False),
        (2006, "ME"): (True, False, False, False, False, False),
        (2008, "NY"): (True, False, False, False, False, False),
        (2020, "PR"): (True, False, False, False, False, False),
    }

    county_rows = {
        (yr, st, cty): (any_err, reg_err, vr_err, mail)
        for yr, st, cty, any_err, reg_err, vr_err, mail in con.execute(
            'SELECT "Year", "State_Abbr", county_fips_2022, any_error, '
            "registration_error, voter_roll_error, mail_swap FROM county_errors"
        ).fetchall()
    }
    assert county_rows == {
        (2012, "WI", "55087"): (True, False, False, False),
        # county_total may represent a single-town rollup (e.g. CT Stratford -> 09120),
        # so is_whole_county stays false: voter_roll_error=True, registration_error=False.
        (2014, "WI", "55043"): (True, False, True, False),
        (2016, "WI", "55079"): (True, False, False, False),
        (2018, "WI", "55025"): (True, False, False, False),
        (2020, "FL", "12001"): (True, False, False, True),
    }

    office_rows = con.execute(
        'SELECT "Year", "State_Abbr", fips_10_digit, any_error, registration_error '
        "FROM office_errors ORDER BY 1, 2, 3"
    ).fetchall()
    assert office_rows == [(2020, "FL", "1200100000", True, False)]


def test_place_coded_boards_and_geo_overrides() -> None:
    con = _new_duckdb_conn()
    board_rows = _load_eavs_asset_rows("historical_geo_overrides.csv")
    ct_rows = _load_eavs_asset_rows("ct_town_planning_region_fips.csv")
    con.executemany(
        "INSERT INTO historical_places VALUES (?, ?, ?)",
        [
            (
                r["canonical_geo_id"],
                r["geo_resolution"],
                r["county_fips_2022"].strip() or None,
            )
            for r in board_rows
        ],
    )
    con.executemany(
        "INSERT INTO ct_towns VALUES (?, ?)",
        [(r["legacy_cousub_fips"], r["planning_region_fips"]) for r in ct_rows],
    )
    con.executemany(
        "INSERT INTO eavs_geo_bridge VALUES (?, ?)",
        [
            ("WI_AMBIG", "55025"),
            ("WI_AMBIG", "55079"),
        ],
    )
    con.executemany(
        "INSERT INTO upstream_errata VALUES (?, ?, ?, ?, ?, ?)",
        [
            (
                "IL_BOARDS",
                "IL",
                "2020",
                "multi_jurisdiction",
                "1706613000;1714000000;1718563000;1722255000;1728326000;1765000000",
                "error",
            ),
            ("MO_KC", "MO", "2020", "jurisdiction", "2938000000", "error"),
            ("ME_SYNTH", "ME", "2014", "multi_jurisdiction", "2309999902;2309999903", "error"),
            ("CT_STRATFORD", "CT", "2020", "jurisdiction", "0900174190", "registration"),
            ("IL_CHI_REG", "IL", "2024", "jurisdiction", "1714000000", "error;registration"),
            ("IL_KENDALL_REG", "IL", "2024", "jurisdiction", "1709300000", "error;registration"),
            ("IL_MIXED_BOARDS", "IL", "2006", "multi_jurisdiction", "1708300000", "error"),
            ("VA_BEDFORD", "VA", "2010", "multi_jurisdiction", None, "error;registration"),
            ("CT_LEGACY_CNTY", "CT", "2006", "jurisdiction", "0900500000", "error"),
            ("GU_TERR", "GU", "2020", "jurisdiction", "6600000000", "error;registration"),
            ("WI_AMBIG_ERR", "WI", "2020", "multi_jurisdiction", None, "error"),
        ],
    )
    con.executemany(
        'INSERT INTO corrections (erratum_id, "Year", "State_Abbr", level, canonical_geo_id) '
        "VALUES (?, ?, ?, ?, ?)",
        [
            ("IL_MIXED_BOARDS", 2006, "IL", "row", "17083"),
            ("IL_MIXED_BOARDS", 2006, "IL", "row", "IL_BOARD_PEORIA"),
            ("IL_MIXED_BOARDS", 2006, "IL", "row", "IL_BOARD_AURORA"),
            ("IL_MIXED_BOARDS", 2006, "IL", "county_total", "17089"),
            ("VA_BEDFORD", 2010, "VA", "row", "51515"),
            ("WI_AMBIG_ERR", 2020, "WI", "row", "WI_AMBIG"),
        ],
    )
    _build_error_views(con)

    county_rows = {
        (yr, st, cty): (any_err, reg_err, vr_err)
        for yr, st, cty, any_err, reg_err, vr_err in con.execute(
            'SELECT "Year", "State_Abbr", county_fips_2022, any_error, '
            "registration_error, voter_roll_error FROM county_errors"
        ).fetchall()
    }
    assert county_rows == {
        (2006, "IL", "17083"): (True, False, False),
        (2006, "IL", "17143"): (True, False, False),
        (2006, "IL", "17089"): (True, False, False),
        (2020, "IL", "17113"): (True, False, False),
        (2020, "IL", "17031"): (True, False, False),
        (2020, "IL", "17183"): (True, False, False),
        (2020, "IL", "17163"): (True, False, False),
        (2020, "IL", "17095"): (True, False, False),
        (2020, "IL", "17201"): (True, False, False),
        (2020, "MO", "29095"): (True, False, False),
        (2014, "ME", "23005"): (True, False, False),
        (2014, "ME", "23029"): (True, False, False),
        (2020, "CT", "09120"): (True, False, True),
        (2024, "IL", "17031"): (True, False, True),
        (2024, "IL", "17093"): (True, True, True),
        # Former Bedford City (51515) merged into Bedford County (51019) is not whole-county.
        (2010, "VA", "51019"): (True, False, True),
    }
    counties_only = {cty for _, _, cty in county_rows}
    assert "17185" not in counties_only
    assert "23099" not in counties_only
    assert "09005" not in counties_only
    assert "66000" not in counties_only

    office_rows = {
        (yr, st, fips): (any_err, reg_err)
        for yr, st, fips, any_err, reg_err in con.execute(
            'SELECT "Year", "State_Abbr", fips_10_digit, any_error, registration_error '
            "FROM office_errors"
        ).fetchall()
    }
    assert office_rows[(2020, "CT", "0900174190")] == (True, True)
    assert office_rows[(2024, "IL", "1714000000")] == (True, True)
    assert office_rows[(2024, "IL", "1709300000")] == (True, False)
    assert con.execute(
        "SELECT is_whole_county FROM known_errors WHERE fips_10_digit = '6600000000'"
    ).fetchall() == [(False,)]


def test_live_assets_no_bogus_counties_or_false_statewide_escalations() -> None:
    con = _new_duckdb_conn()
    errata = _load_asset_rows(ASSETS / "upstream_errata.csv")
    corrections = _load_asset_rows(ASSETS / "corrections.csv")
    hist_rows = _load_eavs_asset_rows("historical_geo_overrides.csv")
    ct_rows = _load_eavs_asset_rows("ct_town_planning_region_fips.csv")
    valid_counties = {r["county"] for r in _load_asset_rows(COUNTY_DISTRICTS)}

    def _load_table(name: str, rows: list[dict[str, object]], schema: pa.Schema) -> None:
        con.execute(f"DROP TABLE IF EXISTS {name}")
        con.register(f"_{name}_src", pa.Table.from_pylist(rows, schema=schema))
        con.execute(f"CREATE TABLE {name} AS SELECT * FROM _{name}_src")

    _load_table(
        "upstream_errata",
        [
            {
                "erratum_id": r["erratum_id"],
                "state_abbr": r["state_abbr"],
                "years": r["years"],
                "scope": r["scope"],
                "places": r["places"].strip() or None,
                "marks": r["marks"].strip() or None,
            }
            for r in errata
        ],
        pa.schema(
            [
                (c, pa.string())
                for c in ("erratum_id", "state_abbr", "years", "scope", "places", "marks")
            ]
        ),
    )
    _load_table(
        "corrections",
        [
            {
                "erratum_id": r["erratum_id"],
                "Year": int(r["Year"]),
                "State_Abbr": r["State_Abbr"],
                "level": r["level"],
                "FIPSCode": r["FIPSCode"].strip() or None,
                "canonical_geo_id": r["canonical_geo_id"].strip() or None,
                "action": r["action"].strip() or None,
                "columns": r["columns"].strip() or None,
            }
            for r in corrections
        ],
        pa.schema(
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
        ),
    )
    _load_table(
        "historical_places",
        [
            {
                "canonical_geo_id": r["canonical_geo_id"],
                "geo_resolution": r["geo_resolution"],
                "county_fips_2022": r["county_fips_2022"].strip() or None,
            }
            for r in hist_rows
        ],
        pa.schema(
            [(c, pa.string()) for c in ("canonical_geo_id", "geo_resolution", "county_fips_2022")]
        ),
    )
    _load_table(
        "ct_towns",
        [
            {
                "legacy_cousub_fips": r["legacy_cousub_fips"],
                "planning_region_fips": r["planning_region_fips"],
            }
            for r in ct_rows
        ],
        pa.schema([("legacy_cousub_fips", pa.string()), ("planning_region_fips", pa.string())]),
    )
    _build_error_views(con)

    emitted_counties = {
        cty
        for (cty,) in con.execute("SELECT DISTINCT county_fips_2022 FROM county_errors").fetchall()
    }
    bogus = sorted(emitted_counties - valid_counties)
    assert not bogus, f"Bogus county_fips_2022 emitted: {bogus[:20]}"

    board_checks = con.execute(
        """
        SELECT DISTINCT fips_10_digit, county_fips_2022
        FROM known_errors
        WHERE fips_10_digit IN (
            '1706613000', '1714000000', '1718563000', '1722255000',
            '1728326000', '1765000000', '2938000000', '2309999902', '2309999903'
        )
        """
    ).fetchall()
    assert len(board_checks) == len(BOARD_AND_ME_COUNTIES)
    assert set(board_checks) == set(BOARD_AND_ME_COUNTIES.items())
    for expected_cty in BOARD_AND_ME_COUNTIES.values():
        assert (
            con.execute(
                "SELECT count(*) FROM county_errors WHERE county_fips_2022 = ?",
                [expected_cty],
            ).fetchone()[0]
            > 0
        )
    # Mixed-place errata (IL_2006_PROVISIONAL_REASONS_INCOMPLETE -> IL_BOARD_PEORIA -> 17143;
    # IL_2014_ZEROS_IN_A_LIST -> IL_BOARD_AURORA / 17089) must not drop their non-10-digit boards.
    assert (
        con.execute(
            "SELECT count(*) FROM county_errors "
            "WHERE \"Year\" = 2006 AND \"State_Abbr\" = 'IL' AND county_fips_2022 = '17143'"
        ).fetchone()[0]
        == 1
    )
    assert (
        con.execute(
            "SELECT count(*) FROM county_errors "
            "WHERE \"Year\" = 2014 AND \"State_Abbr\" = 'IL' AND county_fips_2022 = '17089'"
        ).fetchone()[0]
        == 1
    )
    # Legacy statewide 2006 errata must not dual-emit into county_errors.
    assert (
        con.execute(
            "SELECT count(*) FROM county_errors "
            "WHERE \"Year\" = 2006 AND \"State_Abbr\" IN ('ME', 'NH')"
        ).fetchone()[0]
        == 0
    )

    state_rows = {
        (yr, st): {
            "any_error": any_err,
            "turnout_error": turnout,
            "blanks_in_other": blanks,
            "pollworker_swap": pwork,
            "pollworker_floor": floor,
        }
        for yr, st, any_err, turnout, blanks, pwork, floor in con.execute(
            'SELECT "Year", "State_Abbr", any_error, turnout_error, blanks_in_other, '
            "pollworker_swap, pollworker_floor FROM state_errors"
        ).fetchall()
    }
    for cycle in sorted(FALSELY_ESCALATED_CYCLES):
        assert cycle not in state_rows, f"False escalation: {cycle} -> {state_rows[cycle]}"
    for cycle, expected in PRESERVED_STATEWIDE_FLAGS.items():
        actual = state_rows.get(cycle)
        assert actual is not None, f"Missing statewide cycle: {cycle}"
        for col, val in expected.items():
            assert actual[col] is val, (cycle, col, actual[col], val)

    # Single-town CT_2024_TURNOUT_ANOMALY (0901588190, repaired via action='set') must NOT mark
    # all of Planning Region 09150 as county_errors.turnout_error or blank Woodstock's set turnout.
    ct_county = con.execute(
        "SELECT any_error, turnout_error FROM county_errors "
        "WHERE \"Year\" = 2024 AND \"State_Abbr\" = 'CT' AND county_fips_2022 = '09150'"
    ).fetchone()
    assert ct_county == (True, False)
    ct_office = con.execute(
        "SELECT any_error, turnout_error, mail_swap FROM office_errors "
        "WHERE \"Year\" = 2024 AND \"State_Abbr\" = 'CT' AND fips_10_digit = '0901588190'"
    ).fetchone()
    assert ct_office == (True, False, False)


def test_docspec_known_errors_end_to_end(tmp_path: Path) -> None:
    if shutil.which(answers.DOCSPEC) is None:
        pytest.skip("docspec binary not available")
    work = tmp_path / "work"
    work.mkdir()

    def write_parquet(name: str, table: pa.Table) -> dict[str, str]:
        path = work / f"{name}.parquet"
        pq.write_table(table, path)
        return {"kind": "parquet", "name": name, "path": str(path.resolve())}

    inputs = [
        write_parquet(
            "upstream_errata",
            pa.table(
                {
                    "erratum_id": [
                        "WI_TOWN_ERR",
                        "WI_SPLIT_ERR",
                        "IL_BOARDS",
                        "IL_MIXED_PEORIA",
                        "MO_KC",
                        "CT_TOWN_REG",
                        "VA_BEDFORD_REG",
                        "NY_2008_ROW",
                        "ME_2006_MAIL_BALLOTS_TWICE",
                        "MA_2024_PWORKER_STATUTORY_FLOOR",
                        "TX_SW",
                        "WI_LOST",
                        "WI_NULL_MARK",
                        "WI_BLANK_PLACE",
                    ],
                    "state_abbr": [
                        "WI",
                        "WI",
                        "IL",
                        "IL",
                        "MO",
                        "CT",
                        "VA",
                        "NY",
                        "ME",
                        "MA",
                        "TX",
                        "WI",
                        "WI",
                        "WI",
                    ],
                    "years": [
                        "2012",
                        "2016",
                        "2020",
                        "2006",
                        "2020",
                        "2024",
                        "2010",
                        "2008",
                        "2006",
                        "2024",
                        "2020",
                        "2020",
                        "2022",
                        "2018",
                    ],
                    "scope": [
                        "multi_jurisdiction",
                        None,
                        "multi_jurisdiction",
                        "multi_jurisdiction",
                        "jurisdiction",
                        "jurisdiction",
                        "multi_jurisdiction",
                        "multi_jurisdiction",
                        "multi_jurisdiction",
                        "multi_jurisdiction",
                        " Statewide ",
                        "statewide",
                        "statewide",
                        "multi_jurisdiction",
                    ],
                    "places": [
                        None,
                        None,
                        "1714000000;1718563000",
                        "1708300000",
                        "2938000000",
                        "0900174190",
                        None,
                        None,
                        None,
                        None,
                        None,
                        None,
                        None,
                        " ; ",
                    ],
                    "marks": [
                        "error",
                        "error",
                        "error;registration",
                        "error",
                        "error",
                        "error;registration",
                        "error;registration",
                        "error",
                        "error",
                        "pollworkers;pollworker_minimum",
                        "error;turnout",
                        "answers_lost",
                        None,
                        "error",
                    ],
                },
                schema=pa.schema(
                    [
                        (c, pa.string())
                        for c in ("erratum_id", "state_abbr", "years", "scope", "places", "marks")
                    ]
                ),
            ),
        ),
        write_parquet(
            "corrections",
            pa.table(
                {
                    "erratum_id": [
                        "WI_TOWN_ERR",
                        "WI_SPLIT_ERR",
                        "IL_MIXED_PEORIA",
                        "VA_BEDFORD_REG",
                        "NY_2008_ROW",
                        "ME_2006_MAIL_BALLOTS_TWICE",
                    ],
                    "Year": pa.array([2012, 2016, 2006, 2010, 2008, 2006], type=pa.int64()),
                    "State_Abbr": ["WI", "WI", "IL", "VA", "NY", "ME"],
                    "level": ["row", "row", "row", "row", "row", "row"],
                    "FIPSCode": pa.array([None] * 6, type=pa.string()),
                    "canonical_geo_id": [
                        "WI_43875",
                        "WI_53000",
                        "IL_BOARD_PEORIA",
                        "51515",
                        "36000",
                        "23001",
                    ],
                    "action": ["blank"] * 6,
                    "columns": ["regist_tot"] * 6,
                }
            ),
        ),
        write_parquet(
            "historical_places",
            pa.table(
                {
                    "canonical_geo_id": [
                        "1714000000",
                        "1718563000",
                        "2938000000",
                        "IL_BOARD_PEORIA",
                        "51515",
                        "36000",
                    ],
                    "geo_resolution": [
                        "municipal_board",
                        "municipal_board",
                        "municipal_board",
                        "municipal_board",
                        "county",
                        "statewide",
                    ],
                    "county_fips_2022": ["17031", "17183", "29095", "17143", "51019", None],
                },
                schema=pa.schema(
                    [
                        (c, pa.string())
                        for c in ("canonical_geo_id", "geo_resolution", "county_fips_2022")
                    ]
                ),
            ),
        ),
        write_parquet(
            "ct_towns",
            pa.table(
                {"legacy_cousub_fips": ["0900174190"], "planning_region_fips": ["09120"]},
                schema=pa.schema(
                    [("legacy_cousub_fips", pa.string()), ("planning_region_fips", pa.string())]
                ),
            ),
        ),
        write_parquet(
            "eavs_geo_bridge",
            pa.table({"canonical_geo_id": ["WI_43875"], "county_fips_2022": ["55087"]}),
        ),
        write_parquet(
            "split_cities",
            pa.table(
                {
                    "place_id": ["WI_53000", "WI_53000"],
                    "county_fips_2022": ["55079", "55133"],
                    "is_main": [True, False],
                },
                schema=pa.schema(
                    [
                        ("place_id", pa.string()),
                        ("county_fips_2022", pa.string()),
                        ("is_main", pa.bool_()),
                    ]
                ),
            ),
        ),
        write_parquet(
            "county_rows",
            pa.table(
                {
                    "Year": pa.array([], type=pa.int64()),
                    "State_Abbr": pa.array([], type=pa.string()),
                    "workers_are_minimum": pa.array([], type=pa.bool_()),
                    "pollplace_ed_tot": pa.array([], type=pa.float64()),
                    "turnout_ed": pa.array([], type=pa.float64()),
                    "turnout_tot": pa.array([], type=pa.float64()),
                    "mail_rej_tot": pa.array([], type=pa.float64()),
                    "mail_ret": pa.array([], type=pa.float64()),
                    "remov_tot": pa.array([], type=pa.float64()),
                    "regist_tot": pa.array([], type=pa.float64()),
                    "confnotc_tot": pa.array([], type=pa.float64()),
                    "pworker_tot": pa.array([], type=pa.float64()),
                }
            ),
        ),
    ]

    def col(name: str, kind: str, pk: int | None = None) -> dict:
        entry: dict = {"name": name, "physicalType": kind}
        if pk is not None:
            entry["primaryKey"] = True
            entry["primaryKeyPosition"] = pk
        return entry

    steps = []
    for name in ("known_errors", "state_errors", "county_errors", "office_errors"):
        step, _ = answers.table_step(name)
        steps.append(step)

    spec = {
        "id": "known_errors_e2e_test",
        "scratch": str(work.resolve()),
        "functions": [{"path": str(answers.ROOT / "functions")}],
        "inputs": inputs,
        "steps": steps,
        "outputs": [
            answers.output(
                "state_errors",
                work,
                [
                    col("Year", "Int64", 1),
                    col("State_Abbr", "Utf8", 2),
                    col("any_error", "Boolean"),
                    col("turnout_error", "Boolean"),
                    col("blanks_in_other", "Boolean"),
                    col("mail_swap", "Boolean"),
                    col("pollworker_floor", "Boolean"),
                    col("pollworker_swap", "Boolean"),
                    col("zero_mail_rejections", "Boolean"),
                    col("zero_removals", "Boolean"),
                    col("zero_notices", "Boolean"),
                    col("zero_pollworkers", "Boolean"),
                ],
            ),
            answers.output(
                "county_errors",
                work,
                [
                    col("Year", "Int64", 1),
                    col("State_Abbr", "Utf8", 2),
                    col("county_fips_2022", "Utf8", 3),
                    col("any_error", "Boolean"),
                    col("registration_error", "Boolean"),
                    col("voter_roll_error", "Boolean"),
                    col("mail_swap", "Boolean"),
                    col("pollworker_swap", "Boolean"),
                    col("turnout_error", "Boolean"),
                ],
            ),
            answers.output(
                "office_errors",
                work,
                [
                    col("Year", "Int64", 1),
                    col("State_Abbr", "Utf8", 2),
                    col("fips_10_digit", "Utf8", 3),
                    col("any_error", "Boolean"),
                    col("registration_error", "Boolean"),
                ],
            ),
        ],
    }
    spec_path = work / "job.json"
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    done = subprocess.run(
        [
            answers.DOCSPEC,
            "--limits",
            str(answers.HERE / "limits.json"),
            "job",
            "--spec",
            str(spec_path),
        ],
        check=False,
        cwd=answers.ROOT,
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr + done.stdout

    state_rows = {
        (r["Year"], r["State_Abbr"]): r
        for r in pq.read_table(work / "state_errors.parquet").to_pylist()
    }
    assert set(state_rows) == {(2006, "ME"), (2008, "NY"), (2020, "TX"), (2024, "MA")}
    assert state_rows[(2006, "ME")]["any_error"] is True
    assert state_rows[(2008, "NY")]["any_error"] is True
    assert state_rows[(2020, "TX")]["any_error"] is True
    assert state_rows[(2020, "TX")]["turnout_error"] is True
    assert state_rows[(2024, "MA")]["any_error"] is False
    assert state_rows[(2024, "MA")]["pollworker_swap"] is True
    assert state_rows[(2024, "MA")]["pollworker_floor"] is True

    county_rows = {
        (r["Year"], r["State_Abbr"], r["county_fips_2022"]): r
        for r in pq.read_table(work / "county_errors.parquet").to_pylist()
    }
    assert set(county_rows) == {
        (2006, "IL", "17083"),
        (2006, "IL", "17143"),
        (2010, "VA", "51019"),
        (2012, "WI", "55087"),
        (2016, "WI", "55079"),
        (2020, "IL", "17031"),
        (2020, "IL", "17183"),
        (2020, "MO", "29095"),
        (2024, "CT", "09120"),
    }
    assert county_rows[(2020, "IL", "17031")]["registration_error"] is False
    assert county_rows[(2020, "IL", "17031")]["voter_roll_error"] is True
    assert county_rows[(2010, "VA", "51019")]["registration_error"] is False
    assert county_rows[(2010, "VA", "51019")]["voter_roll_error"] is True
    assert county_rows[(2024, "CT", "09120")]["registration_error"] is False
    assert county_rows[(2024, "CT", "09120")]["voter_roll_error"] is True

    office_rows = {
        (r["Year"], r["State_Abbr"], r["fips_10_digit"]): r
        for r in pq.read_table(work / "office_errors.parquet").to_pylist()
    }
    assert office_rows == {
        (2006, "IL", "1708300000"): {
            "Year": 2006,
            "State_Abbr": "IL",
            "fips_10_digit": "1708300000",
            "any_error": True,
            "registration_error": False,
        },
        (2020, "IL", "1714000000"): {
            "Year": 2020,
            "State_Abbr": "IL",
            "fips_10_digit": "1714000000",
            "any_error": True,
            "registration_error": True,
        },
        (2020, "IL", "1718563000"): {
            "Year": 2020,
            "State_Abbr": "IL",
            "fips_10_digit": "1718563000",
            "any_error": True,
            "registration_error": True,
        },
        (2020, "MO", "2938000000"): {
            "Year": 2020,
            "State_Abbr": "MO",
            "fips_10_digit": "2938000000",
            "any_error": True,
            "registration_error": False,
        },
        (2024, "CT", "0900174190"): {
            "Year": 2024,
            "State_Abbr": "CT",
            "fips_10_digit": "0900174190",
            "any_error": True,
            "registration_error": True,
        },
    }
