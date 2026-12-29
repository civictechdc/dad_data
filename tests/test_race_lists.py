"""Numbers by race say which list of groups they follow, and numbers from two lists never pass for one.

The federal list changed in 2024, and each survey switches in its own year. The queries put `mixed` or
`not stated` where the list is unclear. The contracts refuse both, so the build stops.
"""

import json
import re

import duckdb
import pytest
from test_answer_tables import _duck_answer_sql, add_functions, one_county_of_mart_7

import answers

NUMBERS = re.compile(
    r"(^|_)(black|white|hisp|hispanic|latino|asian|aian|race|racial|minority|svra)(_|$)"
)
LIST = re.compile(r"race_(schema|taxonomy)_vintage$")
UNCLEAR = ("mixed", "not stated")
# Tables without the name of a list, and the one file of one year that their numbers by race come from.
ONE_FILE = {
    "mart_1_turnout_residual_votes": "felony_disenfranchisement_2024",
    "mart_4_polling_access_voter_exp": "smartphone_wait_times_2016",
}
MART_7 = "mart_7_equity_disability_tribal_litigation"
SPINE = "precinct_spine_race_taxonomy_vintage"


def contracts() -> dict[str, dict[str, dict]]:
    tables = [
        json.loads(path.read_text())["schema"][0]
        for path in sorted((answers.ROOT / "answers" / "contracts").glob("*.json"))
    ]
    return {t["name"]: {column["name"]: column for column in t["properties"]} for t in tables}


def refuses(table: str, column: str, value: str) -> bool:
    return not re.search(contracts()[table][column]["logicalTypeOptions"]["pattern"], value)


def test_every_table_with_numbers_by_race_names_their_list():
    with_numbers, with_list = set(), set()
    for table, columns in contracts().items():
        kinds = {name: column.get("logicalType") for name, column in columns.items()}
        if any(NUMBERS.search(name) and kinds[name] in ("number", "integer") for name in kinds):
            with_numbers.add(table)
        for name in filter(LIST.search, kinds):
            with_list.add(table)
            assert all(refuses(table, name, value) for value in UNCLEAR), (table, name)
    assert {MART_7, "mart_3_list_maintenance_policy"} <= with_numbers & with_list
    assert with_numbers - with_list == set(ONE_FILE)
    # A second file could follow another list. Then the table has to name its list too.
    for source in ONE_FILE.values():
        [file] = answers.SOURCES[source]["files"]
        assert not re.search(r"[*?\[]", file) and re.search(r"20\d\d", file), file


def test_the_shared_meaning_explains_every_list_that_a_table_can_name():
    """One meaning covers the federal lists and those on the states' own forms, so it has to tell them apart."""
    concepts = json.loads((answers.ROOT / "catalog.json").read_text())["concepts"]
    entry = concepts["urn:ddk:eavs:concept:race-taxonomy-vintage"]
    federal, others = entry["description"].split("The others are not federal: ")
    named = set()
    for columns in contracts().values():
        for name in filter(LIST.search, columns):
            pattern = columns[name]["logicalTypeOptions"]["pattern"]
            start, ends = re.fullmatch(r"\^(\w*)\(?([\w|]+?)\)?\$", pattern).groups()
            named |= {start + end for end in ends.split("|")}
    assert len(named) > 5
    for name in named:
        is_federal = name.startswith(("omb_", "spd15_"))
        assert re.search(rf"\b{name}\b", federal if is_federal else others), name


def test_no_text_says_when_the_new_federal_list_starts():
    """The Census Bureau put it off without a new date. A list comes from a survey's own papers, not from a year."""
    promise = re.compile(r"(spd15|taxonomy|SPD ?15)[^.]*([<>]=?\s*202[67]|2027\s*\+|->\s*2027)")
    assert promise.search("spd15_1997 when end_year <= 2026, spd15_2024 when start_year >= 2027")
    texts = [
        answers.ROOT / f"{name}.json"
        for name in ("catalog", "columns", "plain_words", "questions", "wording")
    ]
    texts += (answers.ROOT / "answers" / "contracts").glob("*.json")
    assert len(texts) > 40
    for path in texts:
        assert not promise.search(path.read_text()), path.name


def test_no_query_hides_a_second_list():
    """Picking the lowest or the first name shows one list where there are two."""
    pick = re.compile(
        r"(min|max|any_value|first_value)\([^()]*(\([^()]*)?race\w*_vintage"
        r"|coalesce\([^()]*race\w*_vintage[^()]*race\w*_vintage"
    )
    assert pick.search("min(w.race_taxonomy_vintage)") and pick.search(
        "max(coalesce(race_vintage, 'x'))"
    )
    assert pick.search("coalesce(v.race_vintage, a.race_vintage)")
    for path in sorted((answers.ROOT / "answers" / "tables").glob("*.sql")):
        for line in filter(pick.search, path.read_text().splitlines()):
            assert "shared_race_list(" in line, f"{path.name}: {line.strip()}"


@pytest.mark.parametrize("is_direct", [True, False], ids=["from precincts", "from counties"])
@pytest.mark.parametrize(
    "blocks, votes, expected",
    [
        (["omb_1997", "omb_1997"], "omb_1997", "omb_1997"),
        (["omb_2024_spd15", "omb_2024_spd15"], "omb_2024_spd15", "omb_2024_spd15"),
        (["omb_1997", "omb_2024_spd15"], "omb_1997", "mixed"),
        (["omb_1997", None], "omb_1997", "mixed"),
        (["omb_1997", "omb_1997"], "omb_2024_spd15", "mixed"),
        (["omb_1997", "omb_1997"], None, "mixed"),
        ([None, None], None, "not stated"),
    ],
)
def test_a_district_never_adds_up_precincts_from_two_lists(blocks, votes, expected, is_direct):
    """The people come from the precincts' blocks and the votes from its results. Each says which list it follows."""
    con = duckdb.connect()
    add_functions(con, "shared_race_list", "district_code")
    con.execute("""
        CREATE TABLE precinct_quality AS SELECT 'DE' AS "State_Abbr", 'PASS' AS status;
        CREATE TABLE census_block_districts AS
          SELECT unnest(['100010000000001', '100030000000001']) AS block_geoid_2020, '1000' AS cd_geoid, 120 AS congress;
        CREATE TABLE county_districts AS
          SELECT unnest(['10001', '10003']) AS county, '1000' AS cd_geoid, 120 AS congress, 'whole_county' AS weight_basis;
        CREATE TABLE precinct_blocks ("Year" INT, "State_Abbr" VARCHAR, county_fips_2022 VARCHAR, precinct VARCHAR,
          block_geoid_2020 VARCHAR, block_vap_2020 DOUBLE, block_to_precinct_weight DOUBLE, das_small_area_risk_flag BOOLEAN,
          race_taxonomy_vintage VARCHAR);
        CREATE TABLE precinct_results ("Year" INT, "State_Abbr" VARCHAR, county_fips_2022 VARCHAR, precinct VARCHAR,
          is_geographic_precinct BOOLEAN, votes_geographic_only DOUBLE, votes_non_geo_quarantined DOUBLE,
          das_small_area_risk_flag BOOLEAN, race_taxonomy_vintage VARCHAR)""")
    for county, name in zip(("10001", "10003"), blocks, strict=True):
        place = [2024, "DE", county, f"{county}-1"]
        con.execute(
            "INSERT INTO precinct_blocks VALUES (?, ?, ?, ?, ?, 500, 1, false, ?)",
            [*place, f"{county}0000000001", name],
        )
        con.execute(
            "INSERT INTO precinct_results VALUES (?, ?, ?, ?, true, 300, 0, false, ?)",
            [*place, votes],
        )
    con.execute(
        """CREATE TABLE precinct_county_districts AS
           SELECT 2024 AS "Year", 120 AS congress, '1000' AS cd_geoid, ? AS is_complete""",
        [is_direct],
    )
    for table in ("precinct_areas", "precinct_districts"):
        con.execute(f"CREATE TABLE {table} AS {_duck_answer_sql(table)}")
    found = con.execute(
        f"SELECT join_level, adults, race_vintage FROM ({_duck_answer_sql('district_precincts')})"
    ).fetchall()
    level = "block_to_cd_direct" if is_direct else "county_exact_cd_only"
    assert found == [(level, 1000, expected)]
    assert refuses("mart_8_cd_rollups_cvr_forensics", SPINE, expected) is (expected in UNCLEAR)


@pytest.mark.parametrize(
    "change, expected",
    [
        ("SELECT 1", "spd15_1997"),
        # The total of voting-age citizens has no groups, so its years say nothing about them.
        ("UPDATE county_eligible_voters SET county_cvap_5yr_vintage = '2023-2027'", "spd15_1997"),
        ("DELETE FROM tribal_aiannh", "spd15_1997"),
        ("UPDATE tribal_aiannh SET race_schema_vintage = 'spd15_2024'", "mixed"),
        ("UPDATE tribal_aiannh SET race_schema_vintage = NULL", "mixed"),
        ("UPDATE cdc_svi SET svi_year = 2028", "mixed"),
        ("UPDATE cdc_svi SET svi_year = NULL", "mixed"),
        # The Census Bureau put off the updated groups that it had planned for its 2027 survey, so a
        # later year is no proof of either list.
        ("""DELETE FROM tribal_aiannh; UPDATE county_totals SET "Year" = 2028""", "not stated"),
    ],
)
def test_a_county_names_the_one_list_that_its_federal_numbers_follow(change, expected):
    con = one_county_of_mart_7()
    con.execute(change)
    found = con.execute(f"SELECT race_schema_vintage FROM ({_duck_answer_sql(MART_7)})").fetchall()
    assert found == [(expected,)]
    assert refuses(MART_7, "race_schema_vintage", expected) is (expected in UNCLEAR)
