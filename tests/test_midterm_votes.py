"""Regression & survey-rule parity tests for `sources/midterm_votes.csv` (`sege0dd-2vca`).

Verifies ODCS contract conformance, primary-source AL 2014 Governor and TX/WY county-year
backfills, and end-to-end `sources/survey_places.json:63-84` SQL quality rule parity.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path
import re

from ddk.odcs_sql_runner import evaluate_catalog_quality
import duckdb

ROOT = Path(__file__).resolve().parents[1]
SOURCES = ROOT / "sources"
MIDTERM_CSV = SOURCES / "midterm_votes.csv"
MIDTERM_CONTRACT = SOURCES / "midterm_votes.json"
SURVEY_PLACES_CONTRACT = SOURCES / "survey_places.json"
SURVEY_PLACES_SQL = SOURCES / "survey_places.sql"

VALID_RACE_RE = re.compile(r"^(governor|U[.]S[.] Senate|special election for U[.]S[.] Senate)$")
VALID_PAGE_RE = re.compile(r"^(20[0-9]{2} .+ election|https://.+)")


def _load_midterm_rows() -> list[dict[str, str]]:
    with MIDTERM_CSV.open(encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def test_midterm_votes_contract_shape_sorting_and_primary_keys() -> None:
    rows = _load_midterm_rows()
    assert len(rows) == 10_437
    seen: set[tuple[str, str]] = set()
    sort_keys: list[tuple[str, str, str]] = []
    for row in rows:
        year = int(row["year"])
        assert year >= 2006 and year % 4 == 2
        assert re.fullmatch(r"[A-Z]{2}", row["state_abbr"])
        assert re.fullmatch(r"\d{5}", row["county_fips_2022"])
        votes = int(row["votes"])
        assert votes >= 1
        assert VALID_RACE_RE.fullmatch(row["race"]), row
        assert VALID_PAGE_RE.match(row["page"]), row
        pk = (row["year"], row["county_fips_2022"])
        assert pk not in seen, f"Duplicate PK: {pk}"
        seen.add(pk)
        sort_keys.append((row["year"], row["state_abbr"], row["county_fips_2022"]))
    assert sort_keys == sorted(sort_keys)


def test_sege0dd_2vca_al_2014_and_missing_county_years_repaired() -> None:
    rows = _load_midterm_rows()
    by_key = {(r["year"], r["state_abbr"], r["county_fips_2022"]): r for r in rows}

    # 1. AL 2014 Governor (certified AL SOS canvass: 427,787 + 750,231 + 2,395 = 1,180,413).
    al14 = [r for r in rows if r["state_abbr"] == "AL" and r["year"] == "2014"]
    assert len(al14) == 67
    assert {r["race"] for r in al14} == {"governor"}
    assert sum(int(r["votes"]) for r in al14) == 1_180_413
    assert {r["page"] for r in al14} == {
        "https://www.sos.alabama.gov/sites/default/files/voter-pdfs/2014/2014GeneralResults-WithoutWriteIn.pdf"
    }
    # Guard key counties against alphabetical swap (St. Clair vs Shelby) & Black Belt depression.
    assert int(by_key[("2014", "AL", "01063")]["votes"]) == 3_395  # Greene
    assert int(by_key[("2014", "AL", "01087")]["votes"]) == 5_662  # Macon
    assert int(by_key[("2014", "AL", "01025")]["votes"]) == 8_530  # Clarke (0 write-ins)
    assert int(by_key[("2014", "AL", "01115")]["votes"]) == 19_469  # St. Clair
    assert int(by_key[("2014", "AL", "01117")]["votes"]) == 50_716  # Shelby

    # 2. Three previously missing county-years backfilled from official primary canvasses.
    tx10_haskell = by_key[("2010", "TX", "48207")]
    assert int(tx10_haskell["votes"]) == 1_537
    assert tx10_haskell["race"] == "governor"
    assert tx10_haskell["page"].startswith("https://data.capitol.texas.gov/")

    tx22_gaines = by_key[("2022", "TX", "48165")]
    assert int(tx22_gaines["votes"]) == 4_116
    assert tx22_gaines["race"] == "governor"
    assert tx22_gaines["page"] == "https://ted.capitol.texas.gov/api/Offices/497/37/vtd"

    wy06_park = by_key[("2006", "WY", "56029")]
    assert int(wy06_park["votes"]) == 11_721
    assert wy06_park["race"] == "governor"
    assert wy06_park["page"].startswith("https://parkcounty-wy.gov/")

    # Full county completeness across all 4 repaired (year, state_abbr) slices.
    assert sum(1 for r in rows if r["year"] == "2010" and r["state_abbr"] == "TX") == 254
    assert sum(1 for r in rows if r["year"] == "2022" and r["state_abbr"] == "TX") == 254
    assert sum(1 for r in rows if r["year"] == "2006" and r["state_abbr"] == "WY") == 23
    assert sum(1 for r in rows if r["year"] == "2014" and r["state_abbr"] == "AL") == 67


def _run_midterm_survey_rules(
    tmp_path: Path,
    *,
    survey_rows: list[tuple[int, str, str, str, int, int]],
    correction_rows: list[tuple[int, str, str, bool]] = (),
) -> dict[str, int]:
    """Run real `sources/survey_places.json:63-84` & `midterm_votes.json` rules via DDK."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.execute("CREATE MACRO place_key(name) AS regexp_replace(upper(name), '[^A-Z]', '', 'g')")
    con.execute(
        f"""
        CREATE TABLE midterm_votes AS
        SELECT CAST(year AS BIGINT) AS "Year",
               state_abbr AS "State_Abbr",
               county_fips_2022,
               CAST(votes AS BIGINT) AS votes
        FROM read_csv('{MIDTERM_CSV}', all_varchar=true)
        """
    )
    con.execute(
        """
        CREATE TABLE counties (county_fips_2022 VARCHAR, "State_Abbr" VARCHAR, county_name VARCHAR);
        CREATE TABLE presidential_votes ("Year" BIGINT, county_fips_2022 VARCHAR, "State_Abbr" VARCHAR, votes BIGINT);
        CREATE TABLE survey_counts (eavs_row_id VARCHAR, "Year" BIGINT, "State_Abbr" VARCHAR, office_name VARCHAR, registered_voters BIGINT, ballots BIGINT);
        CREATE TABLE survey_place_codes (eavs_row_id VARCHAR, place_id VARCHAR, county_fips_2022 VARCHAR, county_fips_2020 VARCHAR);
        CREATE TABLE survey_corrections (erratum_id VARCHAR, "Year" BIGINT, place_id VARCHAR, "State_Abbr" VARCHAR, registered_voters_wrong BOOLEAN, ballots_wrong BOOLEAN, survey_row VARCHAR, official_ballots BIGINT, level VARCHAR);
        CREATE TABLE survey_answers (rule VARCHAR, "State_Abbr" VARCHAR, place_id VARCHAR, years VARCHAR, place_name VARCHAR, reason VARCHAR);
        CREATE TABLE split_cities (place_id VARCHAR, county_fips_2022 VARCHAR, is_main BOOLEAN, total_is_off BOOLEAN);
        """
    )
    seen_counties: set[tuple[str, str, str]] = set()
    for year, state, fips, name, reg, ballots in survey_rows:
        seen_counties.add((fips, state, name))
        row_id = f"{fips}_{year}"
        con.execute(
            "INSERT INTO survey_counts VALUES (?, ?, ?, ?, ?, ?)",
            [row_id, year, state, name, reg, ballots],
        )
        con.execute(
            "INSERT INTO survey_place_codes VALUES (?, ?, ?, ?)", [row_id, fips, fips, fips]
        )
    con.executemany("INSERT INTO counties VALUES (?, ?, ?)", sorted(seen_counties))
    con.execute(
        'CREATE TABLE census_places AS SELECT county_fips_2022 AS place_id, "State_Abbr", '
        "county_name AS place_name, place_key(county_name) AS place_key FROM counties"
    )
    for year, state, fips, ballots_wrong in correction_rows:
        con.execute(
            "INSERT INTO survey_corrections VALUES (?, ?, ?, ?, false, ?, 'row', NULL, 'row')",
            [f"ERR_{state}_{year}_{fips}", year, fips, state, ballots_wrong],
        )
    con.execute(f"CREATE TABLE survey_places AS {SURVEY_PLACES_SQL.read_text()}")

    survey_contract = json.loads(SURVEY_PLACES_CONTRACT.read_text())
    midterm_rule_ids = {
        "ballots_match_midterm",
        "state_ballots_match_votes",
        "marked_ballots_miss_votes",
    }
    survey_rules = [
        r for r in survey_contract["schema"][0]["quality"] if r["id"] in midterm_rule_ids
    ]
    assert {r["id"] for r in survey_rules} == midterm_rule_ids

    files: dict[str, Path] = {}
    datasets = []
    for name in (
        "survey_places",
        "midterm_votes",
        "presidential_votes",
        "counties",
        "census_places",
        "survey_counts",
        "survey_place_codes",
        "survey_corrections",
        "survey_answers",
        "split_cities",
    ):
        pq_path = tmp_path / f"{name}.parquet"
        con.execute(f"COPY {name} TO '{pq_path}' (FORMAT parquet)")
        files[name] = pq_path
        rules = survey_rules if name == "survey_places" else []
        datasets.append({"name": name, "alias": name, "properties": [], "quality": rules})

    report = evaluate_catalog_quality(
        {"datasets": datasets}, parquet_map=files, include_join_metrics=False
    )
    assert report["rules_checked"] == 3 and not report["unmapped_count"]
    return {f"{v['alias']}.{v['rule_id']}": int(v["observed"]) for v in report["violations"]}


def test_survey_places_midterm_rules_parity_across_all_four_repaired_slices(tmp_path: Path) -> None:
    """Verify `ballots_match_midterm`, `state_ballots_match_votes`, and `marked_ballots_miss_votes`
    pass for realistic ballots and catch planted bad ballots in all 4 repaired county-years."""
    rows = _load_midterm_rows()
    by_ys: dict[tuple[int, str], list[tuple[str, int]]] = {}
    for r in rows:
        key = (int(r["year"]), r["state_abbr"])
        if key in {(2014, "AL"), (2010, "TX"), (2022, "TX"), (2006, "WY")}:
            by_ys.setdefault(key, []).append((r["county_fips_2022"], int(r["votes"])))

    # Baseline: every county casts ballots = round(1.015 * certified votes) -> 0 rule failures.
    healthy_survey: list[tuple[int, str, str, str, int, int]] = []
    for (year, state), entries in sorted(by_ys.items()):
        for fips, votes in entries:
            ballots = round(votes * 1.015)
            healthy_survey.append((year, state, fips, f"COUNTY_{fips}", ballots * 2, ballots))

    assert _run_midterm_survey_rules(tmp_path / "healthy", survey_rows=healthy_survey) == {}

    # Planted negative control 1: bad low ballots in ALL 4 repaired county-years are caught!
    targets = {
        (2014, "AL", "01063"): 800,  # Greene AL (would have passed under old 663 Senate votes!)
        (2010, "TX", "48207"): 400,  # Haskell TX (was silently dropped by INNER JOIN!)
        (2022, "TX", "48165"): 2_000,  # Gaines TX (was silently dropped by INNER JOIN!)
        (2006, "WY", "56029"): 5_000,  # Park WY (was silently dropped by INNER JOIN!)
    }
    planted_low = [
        (y, st, fips, nm, reg, targets.get((y, st, fips), ballots))
        for y, st, fips, nm, reg, ballots in healthy_survey
    ]
    failed_low = _run_midterm_survey_rules(tmp_path / "planted_low", survey_rows=planted_low)
    assert failed_low == {"survey_places.ballots_match_midterm": 4}

    # Planted negative control 2: wrongly marking valid ballots in repaired counties trips
    # `marked_ballots_miss_votes`.
    marked_valid = [
        (2014, "AL", "01087", True),
        (2010, "TX", "48207", True),
        (2022, "TX", "48165", True),
        (2006, "WY", "56029", True),
    ]
    failed_marked = _run_midterm_survey_rules(
        tmp_path / "planted_marked",
        survey_rows=healthy_survey,
        correction_rows=marked_valid,
    )
    assert failed_marked == {"survey_places.marked_ballots_miss_votes": 4}

    # Planted negative control 3: statewide AL 2014 ballots shifted +15% trips state rule.
    shifted_al = [
        (y, st, fips, nm, reg, round(ballots * 1.15) if (y, st) == (2014, "AL") else ballots)
        for y, st, fips, nm, reg, ballots in healthy_survey
    ]
    failed_state = _run_midterm_survey_rules(tmp_path / "planted_state", survey_rows=shifted_al)
    assert failed_state == {"survey_places.state_ballots_match_votes": 1}
