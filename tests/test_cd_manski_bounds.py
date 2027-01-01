"""Planted tests for dd-ns9e: block-VAP CD-118/119/120 ZCTA Manski bounds & 441-CD territory fix."""

from __future__ import annotations

import gzip
import json
from pathlib import Path
import re
import sys
import zipfile

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import answers
from read import MIRROR_KEY_RE, refuse_private

ROOT = Path(__file__).resolve().parents[1]
TOOLS_R2_ROOT = ROOT / "tools" / "r2_silver_intake"
if str(TOOLS_R2_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOLS_R2_ROOT))

from r2_silver_intake.cli.build_cd_manski_bounds import (
    MANSKI_CROSSWALK_SCHEMA,
    MAX_MIRROR_PARQUET_BYTES,
    build_cd_manski_bounds,
    compute_zcta_to_cd_manski_bounds,
    read_tab20_cd_zcta_top_district,
    strip_utf8_bom,
    validate_blocks_source_not_housing_units,
)


def _duck_sql(name: str) -> str:
    sql = answers.expand((ROOT / "answers" / "tables" / f"{name}.sql").read_text(encoding="utf-8"))
    sql = re.sub(r"(\w+_value\(\w+)\) IGNORE NULLS", r"\1 IGNORE NULLS)", sql)
    sql = re.sub(r"\bcolumn([1-9]\d*)\b", lambda m: f"col{int(m.group(1)) - 1}", sql)
    return (
        sql.replace("LEFT ANTI JOIN", "ANTI JOIN")
        .replace("* EXCEPT", "* EXCLUDE")
        .replace(" EXCEPT (", " EXCLUDE (")
        .replace("array_has_any(", "list_has_any(")
        .replace("array_has(", "list_contains(")
        .replace("cardinality(", "len(")
        .replace("first_value(", "first(")
        .replace("make_array(", "list_value(")
    )


def _add_functions(con: duckdb.DuckDBPyConnection, *names: str) -> None:
    for name in names:
        fn = json.loads((ROOT / "functions" / name / "function.json").read_text(encoding="utf-8"))
        args = ", ".join(a["name"] for a in fn["arguments"])
        con.execute(f"CREATE MACRO {name}({args}) AS {fn['expression']}")


def _make_pl_zip(zip_path: Path, state_abbr: str, blocks: list[tuple[str, int, int]]) -> None:
    """Build a minimal Census 2020 PL 94-171 zip with geo2020.pl (POP100) + 000022020.pl (P0030001)."""
    geo_lines: list[str] = []
    seg2_lines: list[str] = []
    for idx, (geoid, people, adults) in enumerate(blocks, start=1):
        logrecno = f"{idx:07d}"
        geo_fields = [""] * 92
        geo_fields[2] = "750"
        geo_fields[7] = logrecno
        geo_fields[9] = geoid
        geo_fields[90] = str(people)
        geo_lines.append("|".join(geo_fields))

        seg2_fields = [""] * 10
        seg2_fields[4] = logrecno
        seg2_fields[5] = str(adults)
        seg2_lines.append("|".join(seg2_fields))

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"{state_abbr}geo2020.pl", ("\n".join(geo_lines) + "\n").encode("latin1"))
        zf.writestr(f"{state_abbr}000022020.pl", ("\n".join(seg2_lines) + "\n").encode("latin1"))


def _make_cd_zip(zip_path: Path, congress: int, rows: list[tuple[str, str]]) -> None:
    member = f"National_CD{congress}.txt" if congress == 118 else f"NationalCD{congress}.txt"
    body = "GEOID,CDFP\n" + "\n".join(f"{g},{c}" for g, c in rows) + "\n"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(member, body.encode("utf-8"))


def test_synthetic_two_block_split_zcta_exact_manski_inclusion_and_sharpness(
    tmp_path: Path,
) -> None:
    """Planted 2-block split ZCTA proves exact LB <= true <= UB for all feasible block allocations."""
    # Two districts in Delaware-like state '10': CD 1001 and CD 1002.
    # ZCTA 19901 is split across 2 blocks:
    #   - Block A in CD 1001: 120 people, 100 VAP adults
    #   - Block B in CD 1002: 350 people, 300 VAP adults
    # Plus unsplit ZCTA 19902 wholly in CD 1001:
    #   - Block C in CD 1001: 120 people, 100 VAP adults
    # Plus one ZZ water-sliver block that MUST be excluded from cd_total_vap and output.
    pl_dir = tmp_path / "pl"
    pl_dir.mkdir()
    _make_pl_zip(
        pl_dir / "de2020.pl.zip",
        "de",
        [
            ("100010001001001", 120, 100),  # ZCTA 19901 -> CD 1001
            ("100010001001002", 350, 300),  # ZCTA 19901 -> CD 1002
            ("100010001001003", 120, 100),  # ZCTA 19902 -> CD 1001 (unsplit)
            ("100010001001999", 50, 40),  # ZZ water sliver -> MUST be dropped
        ],
    )
    cd119_zip = tmp_path / "cd119.zip"
    _make_cd_zip(
        cd119_zip,
        119,
        [
            ("100010001001001", "01"),
            ("100010001001002", "02"),
            ("100010001001003", "01"),
            ("100010001001999", "ZZ"),
        ],
    )
    block_zcta = tmp_path / "block_zcta.psv.gz"
    with gzip.open(block_zcta, "wt", encoding="utf-8") as fh:
        fh.write("GEOID_ZCTA5_20|GEOID_TABBLOCK_20|AREALAND_PART\n")
        fh.write("19901|100010001001001|1000\n")
        fh.write("19901|100010001001002|3000\n")
        fh.write("19902|100010001001003|2000\n")
        fh.write("19901|100010001001999|500\n")

    contra_csv = tmp_path / "contradicted_zips.csv"
    contra_csv.write_text("zip5,hud_district\n19901,1002\n", encoding="utf-8")
    tract_csv = tmp_path / "hud_cd_file_vs_hud_tract_file.csv"
    tract_csv.write_text(
        "zip5,st,hud_district,district_from_hud_tract_file\n19902,DE,1001,1002\n", encoding="utf-8"
    )

    tab119 = tmp_path / "tab20_cd11920_zcta520_natl.txt"
    tab119.write_bytes(
        b"\xef\xbb\xbfOID_CD119_20|GEOID_CD119_20|GEOID_ZCTA5_20|AREALAND_PART\n"
        b"1|1001|19901|1000\n"
        b"2|1002|19901|3000\n"
        b"1|1001|19902|2000\n"
        b"9|10ZZ|19901|999999\n"
    )

    out_pq = tmp_path / "census_cd_zcta_manski.parquet"
    summary = build_cd_manski_bounds(
        output_path=out_pq,
        pl_dir=pl_dir,
        cd_zips={119: cd119_zip},
        block_zcta_path=block_zcta,
        contradicted_zips_csv=contra_csv,
        hud_tract_disagree_csv=tract_csv,
        tab20_files={119: tab119},
        states=["10"],
    )
    assert summary["rows"] == 3
    rows = pq.read_table(out_pq).to_pylist()
    assert all(not r["cd_geoid"].endswith("ZZ") for r in rows), "ZZ water sliver leaked"

    by_key = {(r["zcta5"], r["cd_geoid"]): r for r in rows}
    # Verify exact VAP weights (100/400 = 0.25 in CD 1001, 300/400 = 0.75 in CD 1002).
    r_split_01 = by_key[("19901", "1001")]
    assert r_split_01["vap_in_pair"] == 100
    assert r_split_01["zcta_total_vap"] == 400
    assert r_split_01["cd_total_vap"] == 200  # 100 (19901) + 100 (19902); ZZ's 40 excluded!
    assert r_split_01["zcta_vap_share_in_cd"] == pytest.approx(0.25)
    assert r_split_01["cd_vap_share_from_zcta"] == pytest.approx(0.50)
    assert r_split_01["is_split_zcta"] is True
    assert r_split_01["zcta_unsplit_vap_share"] == pytest.approx(0.0)
    assert r_split_01["hud_contradicted_zip"] is True
    assert r_split_01["hud_tract_file_disagrees"] is False
    assert r_split_01["census_top_district_audit"] == "1002"

    r_unsplit = by_key[("19902", "1001")]
    assert r_unsplit["is_split_zcta"] is False
    assert r_unsplit["zcta_unsplit_vap_share"] == pytest.approx(1.0)
    assert r_unsplit["hud_contradicted_zip"] is False
    assert r_unsplit["hud_tract_file_disagrees"] is True
    assert r_unsplit["census_top_district_audit"] == "1001"

    # Observed ZCTA rates: Y(19901) = 0.60 (240 events in 400 VAP), Y(19902) = 0.80 (80 events in 100 VAP).
    # For CD 1001 (200 VAP total = 100 in 19902 + 100 in split 19901):
    # - 19902 contributes exact 80 events.
    # - Split 19901 has 240 total events and 300 VAP outside CD 1001:
    #     min events in CD 1001 = max(0, 240 - 300) = 0  -> LB = (80 + 0) / 200 = 0.40
    #     max events in CD 1001 = min(240, 100)    = 100 -> UB = (80 + 100) / 200 = 0.90
    bounds = compute_zcta_to_cd_manski_bounds(rows, {"19901": 0.60, "19902": 0.80})
    b01 = bounds[(119, "1001")]
    assert b01.lower_bound == pytest.approx(0.40)
    assert b01.upper_bound == pytest.approx(0.90)
    assert b01.width == pytest.approx(0.50)
    assert b01.exact_unsplit_vap_share == pytest.approx(0.50)
    assert b01.requires_manski_bounds is True

    # Exhaustively verify every feasible integer block-level event allocation obeys LB <= true <= UB!
    for events_in_block_a in range(101):
        events_in_block_b = 240 - events_in_block_a
        if 0 <= events_in_block_b <= 300:
            true_rate_01 = (80 + events_in_block_a) / 200.0
            true_rate_02 = events_in_block_b / 300.0
            assert b01.lower_bound - 1e-12 <= true_rate_01 <= b01.upper_bound + 1e-12
            b02 = bounds[(119, "1002")]
            assert b02.lower_bound - 1e-12 <= true_rate_02 <= b02.upper_bound + 1e-12

    # Execute answers/tables/cd_zcta_manski_bounds.sql + contract SQL quality rules in DuckDB.
    con = duckdb.connect(config={"threads": 1})
    con.execute(f"CREATE TABLE dim_state AS {_duck_sql('dim_state')}")
    con.execute(f"CREATE TABLE census_cd_zcta_manski AS SELECT * FROM read_parquet('{out_pq}')")
    con.execute(f"CREATE TABLE cd_zcta_manski_bounds AS {_duck_sql('cd_zcta_manski_bounds')}")
    ans_rows = {
        r[0]: r
        for r in con.execute(
            """
            SELECT cd_geoid, n_zctas_total, n_unsplit_zctas, n_split_zctas,
                   cd_total_vap, manski_lb_p50, manski_ub_p50, manski_width_p50,
                   manski_max_sharp_width, requires_manski_bounds,
                   hud_contradicted_zcta_count, hud_tract_disagree_zcta_count
            FROM cd_zcta_manski_bounds
            """
        ).fetchall()
    }
    assert set(ans_rows) == {"1001", "1002"}
    # CD 1001 at p=0.50: 19902 exact 50; split 19901 (200 events in 400, 300 outside) -> [0, 100]
    # => LB = 50/200 = 0.25, UB = 150/200 = 0.75, width = 0.50, max_sharp_width = min(100,300)/200 = 0.50.
    r01 = ans_rows["1001"]
    assert r01[1:5] == (2, 1, 1, 200)
    assert r01[5] == pytest.approx(0.25)
    assert r01[6] == pytest.approx(0.75)
    assert r01[7] == pytest.approx(0.50)
    assert r01[8] == pytest.approx(0.50)
    assert r01[9] is True
    assert r01[10:12] == (1, 1)

    contract = json.loads(
        (ROOT / "answers" / "contracts" / "cd_zcta_manski_bounds.json").read_text(encoding="utf-8")
    )
    for rule in contract["schema"][0]["quality"]:
        if rule["type"] == "sql":
            q = rule["query"].replace("${object}", "cd_zcta_manski_bounds")
            assert con.execute(q).fetchone()[0] == rule["mustBe"], f"Rule failed: {rule['id']}"
    con.close()


def test_bom_stripping_on_tab20_cd_zcta_relationship_files(tmp_path: Path) -> None:
    """UTF-8 BOM (\\ufeff) in tab20_cd11820/11920 headers must be stripped cleanly."""
    assert strip_utf8_bom("\ufeffOID_CD118_20") == "OID_CD118_20"
    tab118 = tmp_path / "tab20_cd11820_zcta520_natl.txt"
    # Raw UTF-8 BOM bytes EF BB BF followed by pipe-delimited rows including a ZZ sliver.
    tab118.write_bytes(
        b"\xef\xbb\xbfOID_CD118_20|GEOID_CD118_20|GEOID_ZCTA5_20|AREALAND_PART\n"
        b"101|0101|36033|11028586\n"
        b"102|0102|36033|25000000\n"
        b"103|01ZZ|36033|999999999\n"
        b"104|0101||500000\n"
    )
    top = read_tab20_cd_zcta_top_district(tab118, 118)
    assert top == {"36033": "0102"}


def test_housing_unit_trap_negative_controls(tmp_path: Path) -> None:
    """Negative controls: blockpop.psv.gz / housing-unit inputs MUST fail closed; VAP adults used."""
    with pytest.raises(ValueError, match="housing units"):
        validate_blocks_source_not_housing_units(Path("raw/census/blockpop.psv.gz"))
    with pytest.raises(ValueError, match="housing units"):
        validate_blocks_source_not_housing_units(Path("raw/pl/ak2020.blk.gz"))

    fake_blockpop = tmp_path / "blockpop.psv.gz"
    with gzip.open(fake_blockpop, "wt", encoding="utf-8") as fh:
        fh.write("100010001001001|100|42\n")
    fake_zcta = tmp_path / "block_zcta.psv.gz"
    with gzip.open(fake_zcta, "wt", encoding="utf-8") as fh:
        fh.write("GEOID_ZCTA5_20|GEOID_TABBLOCK_20\n19901|100010001001001\n")

    with pytest.raises(ValueError, match="housing units"):
        build_cd_manski_bounds(
            output_path=tmp_path / "out.parquet",
            blocks_parquet=fake_blockpop,
            block_districts_parquet=tmp_path / "missing.parquet",
            block_zcta_path=fake_zcta,
            states=["10"],
        )

    # Parquet with `hu` column instead of `adults` must also be refused.
    bad_pq = tmp_path / "blocks_with_hu.parquet"
    pq.write_table(
        pa.table(
            {
                "block_geoid_2020": ["100010001001001"],
                "people": [100],
                "adults": [80],
                "hu": [42],
            }
        ),
        bad_pq,
    )
    cd_pq = tmp_path / "cds.parquet"
    pq.write_table(
        pa.table(
            {
                "congress": [119],
                "block_geoid_2020": ["100010001001001"],
                "cd_geoid": ["1000"],
            }
        ),
        cd_pq,
    )
    with pytest.raises(ValueError, match="housing-unit"):
        build_cd_manski_bounds(
            output_path=tmp_path / "out.parquet",
            blocks_parquet=bad_pq,
            block_districts_parquet=cd_pq,
            block_zcta_path=fake_zcta,
            states=["10"],
        )

    # Positive control with clean census_blocks_2020 Parquet proves `adults` (80) != `people` (100).
    good_pq = tmp_path / "census_blocks_2020.parquet"
    pq.write_table(
        pa.table(
            {
                "block_geoid_2020": ["100010001001001", "100010001001002"],
                "town_fips_2020": ["1000100001", "1000100001"],
                "people": [100, 300],
                "adults": [80, 120],  # 40% vs 60% VAP (distinct from 25% vs 75% people!)
            }
        ),
        good_pq,
    )
    cd2_pq = tmp_path / "cds2.parquet"
    pq.write_table(
        pa.table(
            {
                "congress": [119, 119],
                "block_geoid_2020": ["100010001001001", "100010001001002"],
                "cd_geoid": ["1001", "1002"],
            }
        ),
        cd2_pq,
    )
    z2_pq = tmp_path / "zcta2.parquet"
    pq.write_table(
        pa.table(
            {
                "block_geoid_2020": ["100010001001001", "100010001001002"],
                "zip5": ["19901", "19901"],
            }
        ),
        z2_pq,
    )
    out2 = tmp_path / "out_good.parquet"
    build_cd_manski_bounds(
        output_path=out2,
        blocks_parquet=good_pq,
        block_districts_parquet=cd2_pq,
        block_zcta_path=z2_pq,
        states=["10"],
    )
    rows2 = {r["cd_geoid"]: r for r in pq.read_table(out2).to_pylist()}
    assert rows2["1001"]["vap_in_pair"] == 80
    assert rows2["1001"]["zcta_vap_share_in_cd"] == pytest.approx(80 / 200)  # 0.40, NOT 0.25!
    assert rows2["1002"]["zcta_vap_share_in_cd"] == pytest.approx(120 / 200)  # 0.60, NOT 0.75!


def test_441_cd_delegate_preservation_in_district_rates_and_mart8(tmp_path: Path) -> None:
    """All 441 CDs (435 voting + DC 1198 + 5 territories 6098/6698/6998/7298/7898) resolve cleanly."""
    con = duckdb.connect(config={"threads": 1})
    con.execute("CREATE MACRO regexp_like(a, b) AS regexp_matches(a, b)")
    _add_functions(
        con,
        "unless",
        "steady",
        "code",
        "share",
        "few_answered",
        "provisional_outcomes",
        "impossible_mail",
        "counted_as_sent",
        "mail_rejections_unsure",
    )
    con.execute(f"CREATE TABLE dim_state AS {_duck_sql('dim_state')}")
    con.execute(f"CREATE TABLE districts AS {_duck_sql('districts')}")
    con.execute(f"CREATE TABLE dim_cd_119 AS {_duck_sql('dim_cd_119')}")

    kinds = {"number": "DOUBLE", "year": "BIGINT"}
    j_cols = {
        c: kinds.get(k, "VARCHAR") for c, k in answers.SOURCES["timeseries"]["columns"].items()
    }
    j_cols |= {
        "county_fips_2022": "VARCHAR",
        "canonical_geo_id": "VARCHAR",
        "geo_resolution": "VARCHAR",
        "wrong_row": "VARCHAR",
        "registration_conflict": "BOOLEAN",
    }
    j_defs = ", ".join(f'"{c}" {k}' for c, k in j_cols.items())
    con.execute(f"""
        CREATE TABLE jurisdictions ({j_defs});
        INSERT INTO jurisdictions ("Year") VALUES (2024);
        CREATE TABLE county_totals (
            "Year" BIGINT, "State_Abbr" VARCHAR, county_fips_2022 VARCHAR,
            eavs_turnout_tot DOUBLE, eavs_regist_tot DOUBLE,
            eavs_mail_ret DOUBLE, eavs_mail_rej_tot DOUBLE,
            prov_outcomes DOUBLE, prov_outcomes_rejected DOUBLE, eavs_remov_tot DOUBLE,
            eavs_mail_trans_tot DOUBLE, eavs_mail_count DOUBLE, eavs_turnout_mail DOUBLE,
            excluded_share DOUBLE DEFAULT 0.0
        );
        CREATE VIEW county_rates AS SELECT "Year", "State_Abbr", county_fips_2022,
            'mail' AS topic, 'rejected' AS rate, eavs_mail_rej_tot AS part, eavs_mail_ret AS whole
            FROM county_totals;
        CREATE TABLE office_errors (
            "Year" BIGINT, "State_Abbr" VARCHAR, canonical_geo_id VARCHAR, fips_10_digit VARCHAR,
            registration_error BOOLEAN, mail_swap BOOLEAN, turnout_error BOOLEAN
        );
        CREATE TABLE county_errors (
            "Year" BIGINT, "State_Abbr" VARCHAR, county_fips_2022 VARCHAR,
            registration_error BOOLEAN, mail_swap BOOLEAN, turnout_error BOOLEAN
        );
        CREATE TABLE state_errors (
            "Year" BIGINT, "State_Abbr" VARCHAR,
            turnout_error BOOLEAN, mail_swap BOOLEAN,
            zero_mail_rejections BOOLEAN, zero_removals BOOLEAN
        );
        CREATE TABLE precinct_county_districts (
            "Year" BIGINT, congress BIGINT, cd_geoid VARCHAR,
            county VARCHAR, weight DOUBLE, share DOUBLE,
            is_split BOOLEAN, is_complete BOOLEAN
        );
        CREATE TABLE town_districts (
            "Year" BIGINT, congress BIGINT, canonical_geo_id VARCHAR,
            cd_geoid VARCHAR, adults DOUBLE, share DOUBLE,
            is_split BOOLEAN, is_small BOOLEAN
        );
        -- Populate county_districts with the 436 state + DC districts (mirroring Census PL).
        CREATE TABLE county_districts AS
        SELECT c.congress, d.cd_geoid, d."State_Abbr",
               d.state_fips || lpad(CAST(row_number() OVER (PARTITION BY c.congress, d.state_fips ORDER BY d.cd_geoid) AS VARCHAR), 3, '0') AS county,
               'block_vap_2020' AS weight_basis, 1.0 AS share, 1000.0 AS weight, false AS is_split,
               (count(*) OVER (PARTITION BY c.congress, d."State_Abbr") = 1) AS is_whole_state
        FROM districts d
        JOIN dim_state s ON s."State_Abbr" = d."State_Abbr"
        CROSS JOIN (VALUES (118), (119), (120)) c (congress)
        WHERE NOT s.is_territory;

        -- Give every state + DC county a turnout count in county_totals.
        INSERT INTO county_totals (
            "Year", "State_Abbr", county_fips_2022, eavs_turnout_tot, eavs_regist_tot
        )
        SELECT DISTINCT 2024, "State_Abbr", county, 650.0, 1000.0
        FROM county_districts WHERE congress = 119;

        -- Give all 5 territories valid statewide EAVS answers in state_rows (mirroring live EAVS).
        CREATE TABLE state_rows (
            "Year" BIGINT, "State_Abbr" VARCHAR, voters DOUBLE,
            turnout_tot DOUBLE, regist_tot DOUBLE,
            mail_trans_tot DOUBLE, mail_ret DOUBLE, mail_count DOUBLE, mail_rej_tot DOUBLE, turnout_mail DOUBLE,
            prov_tot DOUBLE, prov_countfull DOUBLE, prov_countpart DOUBLE,
            prov_rej DOUBLE, prov_oth DOUBLE, remov_tot DOUBLE
        );
        INSERT INTO state_rows ("Year", "State_Abbr", voters, turnout_tot, regist_tot)
        VALUES
            (2024, 'AS', 15000.0, 10000.0, 15000.0),
            (2024, 'GU', 60000.0, 35000.0, 60000.0),
            (2024, 'MP', 18000.0, 12000.0, 18000.0),
            (2024, 'PR', 2000000.0, 1200000.0, 2000000.0),
            (2024, 'VI', 40000.0, 22000.0, 40000.0);
        CREATE VIEW state_unmarked_rows AS FROM state_rows;

        CREATE TABLE district_precincts (
            "Year" BIGINT, congress BIGINT, cd_geoid VARCHAR, weight_basis VARCHAR,
            join_level VARCHAR, is_covered BOOLEAN, precincts INTEGER, votes DOUBLE,
            other_votes DOUBLE, adults DOUBLE, small_precincts INTEGER, race_vintage VARCHAR,
            county_allocated DOUBLE, geo_min DOUBLE, geo_max DOUBLE, other_min DOUBLE, other_max DOUBLE
        );
        CREATE TABLE precinct_quality ("State_Abbr" VARCHAR, status VARCHAR);
        CREATE TABLE district_ballot_records (
            "Year" BIGINT, congress BIGINT, cd_geoid VARCHAR, metric_name VARCHAR,
            aggregation_mode VARCHAR, weight_basis VARCHAR, n_counties_total BIGINT,
            n_unsplit_counties BIGINT, n_split_counties BIGINT, exact_share DOUBLE,
            has_split_counties BOOLEAN, requires_manski_bounds BOOLEAN,
            cd_aggregation_grain VARCHAR, cvr_observed_vap_share DOUBLE,
            cvr_ballot_contest_evaluations DOUBLE, cvr_undervotes DOUBLE, cvr_overvotes DOUBLE,
            cvr_residual_votes DOUBLE, cvr_residual_vote_rate DOUBLE,
            cvr_rcv_ballots_cast DOUBLE, cvr_rcv_exhausted_ballots DOUBLE,
            cvr_rcv_exhaustion_rate DOUBLE, cvr_sources VARCHAR, cvr_contest_scope VARCHAR,
            has_hidden_overvotes BOOLEAN
        );
    """)
    con.execute(f"CREATE TABLE district_rates AS {_duck_sql('district_rates')}")
    con.execute(f"CREATE TABLE mart_8 AS {_duck_sql('mart_8_cd_rollups_cvr_forensics')}")

    for cong in (118, 119, 120):
        matched = con.execute(
            f"""
            SELECT count(DISTINCT m.cd_geoid)
            FROM mart_8 m
            JOIN dim_cd_119 d ON d.cd_geoid_119 = m.cd_geoid AND d."State_Abbr" = m."State_Abbr"
            WHERE m.congress = {cong} AND m.metric_name = 'turnout_rate_registered'
            """
        ).fetchone()[0]
        assert matched == 441, f"Congress {cong}: expected 441/441 matched CDs, got {matched}"

    delegates = {
        r[0]: r[1:]
        for r in con.execute(
            """
            SELECT cd_geoid, "State_Abbr", aggregation_mode, cd_aggregation_grain,
                   cd_metric_lower, cd_metric_weighted_est, cd_metric_upper, cd_metric_point_safe
            FROM mart_8
            WHERE congress = 119 AND metric_name = 'turnout_rate_registered'
              AND "State_Abbr" IN ('AS', 'DC', 'GU', 'MP', 'PR', 'VI')
            """
        ).fetchall()
    }
    assert set(delegates) == {"1198", "6098", "6698", "6998", "7298", "7898"}
    # Ensure ZERO delegates collapsed to SS00!
    collapsed = con.execute(
        "SELECT cd_geoid FROM mart_8 WHERE cd_geoid IN ('1100', '6000', '6600', '6900', '7200', '7800')"
    ).fetchall()
    assert collapsed == []
    for geoid, abbr in (
        ("6098", "AS"),
        ("6698", "GU"),
        ("6998", "MP"),
        ("7298", "PR"),
        ("7898", "VI"),
    ):
        st, mode, grain, lo, est, hi, safe = delegates[geoid]
        assert (st, mode, grain) == (abbr, "statewide_at_large", "statewide_at_large")
        assert 0.0 < lo < 1.0
        assert lo == pytest.approx(est)
        assert est == pytest.approx(hi)
        assert hi == pytest.approx(safe)

    # Also verify district_ballot_records state_fallback preserves SS98 for territories.
    con.execute("DELETE FROM county_districts; DELETE FROM district_rates;")
    con.execute("""
        CREATE TABLE ballot_records (
            kind VARCHAR, "Year" BIGINT, "State_Abbr" VARCHAR, place VARCHAR,
            ballots DOUBLE, under DOUBLE, over DOUBLE, residual DOUBLE,
            ranked_ballots DOUBLE, exhausted DOUBLE, sources VARCHAR[], scopes VARCHAR[], has_hidden_overvotes BOOLEAN
        );
        INSERT INTO ballot_records VALUES
            ('state', 2024, 'PR', 'PR', 10000.0, 50.0, 10.0, 60.0, NULL, NULL, ['pr_cvr'], ['all_contests'], false),
            ('state', 2024, 'AK', 'AK', 10000.0, 50.0, 10.0, 60.0, NULL, NULL, ['ak_cvr'], ['all_contests'], false);
    """)
    fb = {
        r[0]: r[1]
        for r in con.execute(
            f"SELECT cvr_sources, cd_geoid FROM ({_duck_sql('district_ballot_records')})"
        ).fetchall()
    }
    assert fb == {"pr_cvr": "7298", "ak_cvr": "0200"}
    con.close()


def test_zero_vap_sliver_blocks_do_not_mark_zcta_as_split(tmp_path: Path) -> None:
    """P1-1: 0-VAP sliver blocks in an adjacent CD must NOT mark a 100%-contained ZCTA as split."""
    blocks_pq = tmp_path / "census_blocks_2020.parquet"
    pq.write_table(
        pa.table(
            {
                "block_geoid_2020": [
                    "100010002001001",  # ZCTA 19910 -> CD 1001: 250 VAP
                    "100010002001002",  # ZCTA 19910 -> CD 1002: 0 VAP uninhabited sliver
                    "100010002001003",  # ZCTA 19910 -> CD 1002: 5 children, 0 VAP sliver
                    "100010002001004",  # ZCTA 19911 -> CD 1002: wholly 0-VAP ZCTA
                    "100010002001005",  # ZCTA 19912 -> CD 1002: 300 VAP (so CD 1002 has VAP > 0)
                ],
                "town_fips_2020": ["1000100001"] * 5,
                "people": [300, 0, 5, 0, 350],
                "adults": [250, 0, 0, 0, 300],
            }
        ),
        blocks_pq,
    )
    cds_pq = tmp_path / "cds.parquet"
    pq.write_table(
        pa.table(
            {
                "congress": [120] * 5,
                "block_geoid_2020": [
                    "100010002001001",
                    "100010002001002",
                    "100010002001003",
                    "100010002001004",
                    "100010002001005",
                ],
                "cd_geoid": ["1001", "1002", "1002", "1002", "1002"],
            }
        ),
        cds_pq,
    )
    zcta_pq = tmp_path / "zctas.parquet"
    pq.write_table(
        pa.table(
            {
                "block_geoid_2020": [
                    "100010002001001",
                    "100010002001002",
                    "100010002001003",
                    "100010002001004",
                    "100010002001005",
                ],
                "zip5": ["19910", "19910", "19910", "19911", "19912"],
            }
        ),
        zcta_pq,
    )
    out_pq = tmp_path / "out_sliver.parquet"
    build_cd_manski_bounds(
        output_path=out_pq,
        blocks_parquet=blocks_pq,
        block_districts_parquet=cds_pq,
        block_zcta_path=zcta_pq,
        states=["10"],
    )
    rows = pq.read_table(out_pq).to_pylist()
    assert {(r["zcta5"], r["cd_geoid"]) for r in rows} == {("19910", "1001"), ("19912", "1002")}
    z19910 = next(r for r in rows if r["zcta5"] == "19910")
    assert z19910["vap_in_pair"] == 250
    assert z19910["zcta_cd_count"] == 1
    assert z19910["is_split_zcta"] is False
    assert z19910["zcta_vap_share_in_cd"] == pytest.approx(1.0)
    assert z19910["zcta_unsplit_vap_share"] == pytest.approx(1.0)


@pytest.mark.parametrize("bad_rate", [True, False, float("nan"), float("inf"), -0.01, 1.01])
def test_compute_manski_bounds_rejects_invalid_rates_before_zero_vap_skip(
    bad_rate: object,
) -> None:
    """P2-2: Invalid or bool ZCTA rates must fail closed even on 0-VAP crosswalk rows."""
    rows = [
        {
            "congress": 119,
            "zcta5": "19901",
            "cd_geoid": "1001",
            "vap_in_pair": 0,
            "zcta_total_vap": 0,
            "cd_total_vap": 100,
            "is_split_zcta": False,
        }
    ]
    with pytest.raises(ValueError, match="finite in \\[0, 1\\]"):
        compute_zcta_to_cd_manski_bounds(rows, {"19901": bad_rate})  # type: ignore[dict-item]


def test_cd_manski_contracts_and_built_mirror_integrity() -> None:
    """Validate ODCS contracts, MIRROR_KEY_RE pinning, zero PII, and built cache mirror if present."""
    src_path = ROOT / "sources" / "census_cd_zcta_manski.json"
    ans_path = ROOT / "answers" / "contracts" / "cd_zcta_manski_bounds.json"
    src = json.loads(src_path.read_text(encoding="utf-8"))
    ans = json.loads(ans_path.read_text(encoding="utf-8"))

    assert src["apiVersion"] == "v3.2.0"
    assert ans["apiVersion"] == "v3.2.0"
    read_cfg = next(
        p["value"]
        for p in src["servers"][0]["customProperties"]
        if p["vendor"] == "ddk" and p["property"] == "read"
    )
    assert read_cfg["by_hand"] is True
    assert read_cfg["format"] == "parquet"
    m = MIRROR_KEY_RE.fullmatch(read_cfg["mirror_key"])
    assert m is not None and m.group(1) == read_cfg["sha256"]

    src_props = src["schema"][0]["properties"]
    assert [p["name"] for p in src_props] == MANSKI_CROSSWALK_SCHEMA.names
    refuse_private([p["name"] for p in src_props], str(src_path))
    pks = [
        p["name"]
        for p in sorted(
            (p for p in src_props if p.get("primaryKey")),
            key=lambda p: p["primaryKeyPosition"],
        )
    ]
    assert pks == ["congress", "zcta5", "cd_geoid"]

    # If the Wave 2C cache mirror exists on disk, verify size, zero NaN/ZZ/0-VAP splits, and SHA pin.
    mirror = Path.home() / ".cache" / "dad-data-wave2c" / "census_cd_zcta_manski.parquet"
    if mirror.is_file():
        import hashlib

        assert mirror.stat().st_size <= MAX_MIRROR_PARQUET_BYTES
        assert hashlib.sha256(mirror.read_bytes()).hexdigest() == read_cfg["sha256"]
        con = duckdb.connect(config={"threads": 1})
        chk = con.execute(
            f"""
            SELECT count(*),
                   count(DISTINCT (congress, zcta5, cd_geoid)),
                   count(*) FILTER (WHERE ends_with(upper(cd_geoid), 'ZZ')),
                   count(*) FILTER (
                       WHERE vap_in_pair <= 0
                          OR zcta_vap_share_in_cd IS NULL
                          OR isnan(zcta_vap_share_in_cd) OR zcta_vap_share_in_cd <= 0 OR zcta_vap_share_in_cd > 1 + 1e-12
                          OR cd_vap_share_from_zcta IS NULL
                          OR isnan(cd_vap_share_from_zcta) OR cd_vap_share_from_zcta <= 0 OR cd_vap_share_from_zcta > 1 + 1e-12
                          OR (is_split_zcta AND abs(zcta_vap_share_in_cd - 1.0) <= 1e-12)
                   ),
                   count(DISTINCT congress)
            FROM read_parquet('{mirror}')
            """
        ).fetchone()
        con.close()
        assert chk[0] > 100_000 and chk[0] == chk[1]
        assert chk[2] == 0 and chk[3] == 0 and chk[4] == 3
