"""Preserve the two vote totals through the CD-120 block join and district publication."""

from __future__ import annotations

from pathlib import Path
import shutil

import duckdb
import pytest
from test_answer_guards import _run_docspec
from test_answer_tables import _duck_answer_sql, add_functions

import answers

MART = "mart_8_cd_rollups_cvr_forensics"
STEPS = ["precinct_districts", "precinct_county_districts", "district_precincts", MART]
GEO, COUNTY, ADMIN, SHARE, LOW, HIGH = MEASURES = [
    "precinct_spine_geographic_votes",
    "precinct_spine_county_allocated_votes",
    "precinct_spine_nongeo_votes",
    "precinct_spine_nongeo_vote_share",
    "precinct_spine_nongeo_share_lower",
    "precinct_spine_nongeo_share_upper",
]


def _inputs() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(config={"threads": 1})
    add_functions(con, "shared_race_list", "share")
    con.execute("""
        CREATE TABLE dim_state AS SELECT * FROM (VALUES ('NC','37'), ('CA','06')) t("State_Abbr",state_fips);
        CREATE TABLE precinct_quality AS SELECT "State_Abbr", 'PASS' AS status FROM dim_state;
        CREATE TABLE precinct_results AS
        SELECT 2024 AS "Year", *, false AS das_small_area_risk_flag, 'omb_1997' AS race_taxonomy_vintage
        FROM (VALUES
          ('NC','37001','1',true,3921526,0),
          ('NC','37001',NULL,true,941,0),
          ('NC','37001','NONGEO:EV',false,0,1700000),
          ('NC','37001',NULL,false,0,75434),
          ('CA','06001','1',true,15831607,0),
          ('CA','06001','zero',true,4904,0),
          ('CA','06001','missing',true,8367,0),
          ('CA','06001','NONGEO:ABS',false,0,438)
        ) t("State_Abbr",county_fips_2022,precinct,is_geographic_precinct,votes_geographic_only,votes_non_geo_quarantined);
        CREATE TABLE precinct_areas AS
        SELECT 2024 AS "Year", *, false AS is_small, 'omb_1997' AS race_vintage
        FROM (VALUES
          ('NC','37001','1','3701',100.0), ('NC','37001','2','3702',300.0),
          ('CA','06001','1','0601',400.0), ('CA','06001','zero','0602',0.0)
        ) t("State_Abbr",county_fips_2022,precinct,cd_geoid,adults);
        CREATE TABLE county_districts AS
        SELECT 120 AS congress, cd_geoid, "State_Abbr", county_fips_2022 AS county,
               'block_vap_2020' AS weight_basis, "State_Abbr"='NC' AS is_split
        FROM precinct_areas WHERE adults > 0;
        CREATE TABLE district_rates AS
        SELECT 2024 AS "Year", congress, cd_geoid, weight_basis, is_split AS has_split_counties,
               'turnout_rate_registered' AS metric_name, 'rate_from_counts' AS aggregation_mode,
               1 AS n_counties_total, 0 AS n_unsplit_counties, 1 AS n_split_counties,
               0.0 AS exact_share, true AS requires_manski_bounds, 1.0 AS answered_people_share,
               0.2 AS cd_metric_lower, 0.5 AS cd_metric_weighted_est, 0.8 AS cd_metric_upper,
               0.6 AS manski_bound_width, 100.0 AS cd_denom_weighted_est, NULL::DOUBLE AS cd_metric_point_safe,
               'county' AS cd_aggregation_grain, NULL::INT AS vcu_unit_count, false AS das_small_area_risk_flag
        FROM county_districts
    """)
    fields = [
        f'"{p["name"]}" {answers.PHYSICAL_TO_SQL[p["physicalType"]]}'
        for p in answers.contract_columns(MART)
        if p["name"].startswith("cvr_")
    ]
    con.execute("""CREATE TABLE district_ballot_records AS
        SELECT *, false AS has_hidden_overvotes FROM district_rates LIMIT 0""")
    for field in fields:
        con.execute(f"ALTER TABLE district_ballot_records ADD COLUMN {field}")
    return con


def _build(con: duckdb.DuckDBPyConnection) -> None:
    for table in STEPS:
        con.execute(f"CREATE TABLE {table} AS {_duck_answer_sql(table)}")


def test_cd120_recovers_each_pool_once_and_keeps_geographic_votes_separate() -> None:
    con = _inputs()
    _build(con)
    assert con.sql("""
        SELECT left(cd_geoid,2), sum(votes), sum(other_votes)
        FROM district_precincts GROUP BY 1 ORDER BY 1
    """).fetchall() == [("06", 15844878, 438), ("37", 3922467, 1775434)]
    assert con.sql(f"""
        SELECT cd_geoid, precinct_spine_geographic_votes, precinct_spine_nongeo_vote_share
        FROM {MART} WHERE is_retrojected_boundary ORDER BY 1
    """).fetchall() == [
        ("0601", 15844878, pytest.approx(438 / (15844878 + 438))),
        ("3701", 3921526 + 941 / 4, pytest.approx(1775434 / (4 * 3921526 + 941 + 1775434))),
        ("3702", 941 * 0.75, pytest.approx(1775434 / (1775434 + 941))),
    ]


@pytest.mark.parametrize("engine", ["duckdb", "docspec"])
def test_nongeographic_bounds_and_county_fallback(engine: str, tmp_path: Path) -> None:
    con = _inputs()
    columns = ["cd_geoid", *MEASURES, "cd_metric_lower", "cd_metric_upper"]
    if engine == "docspec":
        if shutil.which(answers.DOCSPEC) is None:
            pytest.skip("docspec binary not available")
        tables = {
            name: con.sql(f"FROM {name}").to_arrow_table()
            for (name,) in con.sql("SHOW TABLES").fetchall()
        }
        rows = _run_docspec(
            tmp_path,
            tables,
            [answers.table_step(name)[0] for name in STEPS],
            [(MART, columns, ["cd_geoid"])],
        )[MART]
    else:
        _build(con)
        rows = (
            con.sql(f"SELECT {', '.join(columns)} FROM {MART} ORDER BY 1")
            .to_arrow_table()
            .to_pylist()
        )
    ca, nc1, nc2 = rows
    assert ca[COUNTY] == 13271
    assert ca[ADMIN] == 438
    assert ca[LOW] == ca[SHARE] == ca[HIGH]
    assert nc1[ADMIN] == 1775434 / 4
    assert nc1[LOW] == 0
    assert nc1[HIGH] == pytest.approx(1775434 / (3921526 + 1775434))
    assert nc2[HIGH] == 1
    for row in rows:
        assert 0 <= row[LOW] <= row[SHARE] <= row[HIGH] <= 1
        assert (float(row["cd_metric_lower"]), float(row["cd_metric_upper"])) == (0.2, 0.8)


def test_unlocated_votes_mask_only_the_affected_state_and_zero_is_not_a_share() -> None:
    con = _inputs()
    con.execute("""
        UPDATE precinct_results SET county_fips_2022 = NULL WHERE precinct = 'NONGEO:EV';
        UPDATE precinct_results SET votes_non_geo_quarantined=0, votes_geographic_only=0
        WHERE "State_Abbr" = 'CA'
    """)
    _build(con)
    assert con.sql(f"""
        SELECT cd_geoid, precinct_spine_join_level, precinct_spine_geographic_votes,
               precinct_spine_nongeo_votes, precinct_spine_nongeo_vote_share,
               precinct_spine_nongeo_share_lower, precinct_spine_nongeo_share_upper
        FROM {MART} ORDER BY cd_geoid
    """).fetchall() == [
        ("0601", "block_to_cd_direct", 0, 0, None, None, None),
        ("3701", "incomplete_votes_masked", None, None, None, None, None),
        ("3702", "incomplete_votes_masked", None, None, None, None, None),
    ]


def test_split_precinct_weights_and_county_pools_are_each_used_once() -> None:
    con = _inputs()
    con.execute("""
        UPDATE precinct_areas SET precinct='1' WHERE cd_geoid='3702';
        UPDATE precinct_results SET votes_non_geo_quarantined=0 WHERE "State_Abbr"='NC';
        UPDATE precinct_results SET votes_non_geo_quarantined=100 WHERE "State_Abbr"='NC' AND precinct='1';
    """)
    _build(con)
    assert con.sql(f"""
        SELECT cd_geoid, precinct_spine_geographic_votes, precinct_spine_nongeo_votes,
               precinct_spine_county_allocated_votes
        FROM {MART} WHERE "State_Abbr"='NC' ORDER BY cd_geoid
    """).fetchall() == [
        ("3701", 3922467 / 4, 25, 941 / 4),
        ("3702", 3922467 * 0.75, 75, 941 * 0.75),
    ]


def test_fixed_county_pools_give_exact_bounds_even_with_fractional_block_weights() -> None:
    """NC-07 has split precincts, but all its administrative votes are in whole counties."""
    con = _inputs()
    con.execute("""
        DELETE FROM precinct_results;
        DELETE FROM precinct_areas;
        DELETE FROM county_districts;
        INSERT INTO precinct_results VALUES
          (2024,'NC','37001','1',true,137,0,false,'omb_1997'),
          (2024,'NC','37003','2',true,254,0,false,'omb_1997'),
          (2024,'NC','37005',NULL,false,0,1,false,'omb_1997');
        INSERT INTO precinct_areas VALUES
          (2024,'NC','37001','1','3701',100,false,'omb_1997'),
          (2024,'NC','37001','1','3702',200,false,'omb_1997'),
          (2024,'NC','37003','2','3701',100,false,'omb_1997'),
          (2024,'NC','37003','2','3702',600,false,'omb_1997'),
          (2024,'NC','37005','3','3701',100,false,'omb_1997');
        INSERT INTO county_districts
        SELECT 120, cd_geoid, 'NC', county_fips_2022, 'block_vap_2020', county_fips_2022 <> '37005'
        FROM precinct_areas
    """)
    _build(con)
    (row,) = con.sql(f"SELECT * FROM {MART} WHERE cd_geoid='3701'").to_arrow_table().to_pylist()
    assert row[LOW] == row[SHARE] == row[HIGH]
    assert row[SHARE] == pytest.approx(1 / (137 / 3 + 254 / 7 + 1))
