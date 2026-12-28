"""Rates that the answer tables work out from many counties: a district's, and the adjusted one of a small county."""

import re

import duckdb
import pytest
from test_answer_tables import add_functions, answer_sql, duck_sql

import answers

PROVISIONAL_OUTCOMES = ("prov_countfull", "prov_countpart", "prov_rej", "prov_oth")


def district_tables(order: str = "ASC") -> duckdb.DuckDBPyConnection:
    """What `district_rates` reads: 89 counties of Alabama that all cross a district line, and no towns."""
    questions = ("mail_ret", "mail_rej_tot", "prov_tot", *PROVISIONAL_OUTCOMES, "remov_tot")
    columns = ", ".join(
        f"{c} DOUBLE" for c in answers.SOURCES["timeseries"]["columns"] if c.endswith("_tot")
    )
    con = duckdb.connect(config={"threads": 1})
    con.execute("CREATE MACRO regexp_like(a, b) AS regexp_matches(a, b)")
    add_functions(con, "unless", "steady", "code", "few_answered", "provisional_outcomes")
    con.execute(f"""
        CREATE TABLE counties AS SELECT 2024 AS "Year", 'AL' AS "State_Abbr", lpad(c::VARCHAR, 5, '0') AS county_fips_2022, c / 97 AS share,
            1000.0 + 7 * c AS eavs_regist_tot, 500.0 + 3 * c AS eavs_turnout_tot, 0.0 AS excluded_share, {", ".join(f"NULL AS eavs_{q}" for q in questions)}
          FROM range(1, 90) AS list (c) ORDER BY c {order};
        CREATE TABLE county_totals AS FROM counties;
        CREATE TABLE county_districts AS SELECT 119 AS congress, '0101' AS cd_geoid, 'AL' AS "State_Abbr", county_fips_2022 AS county,
          'block_vap_2020' AS weight_basis, share, 100.0 AS weight, true AS is_split, false AS is_whole_state FROM counties;
        CREATE TABLE precinct_county_districts AS SELECT 2024 AS "Year", *, false AS is_complete FROM county_districts LIMIT 0;
        CREATE TABLE town_districts (congress BIGINT, "Year" BIGINT, cd_geoid VARCHAR, canonical_geo_id VARCHAR, share DOUBLE, adults DOUBLE,
          is_split BOOLEAN, is_small BOOLEAN);
        CREATE TABLE office_errors ("Year" BIGINT, "State_Abbr" VARCHAR, fips_10_digit VARCHAR, registration_error BOOLEAN, mail_swap BOOLEAN, turnout_error BOOLEAN);
        CREATE TABLE county_errors ("Year" BIGINT, "State_Abbr" VARCHAR, county_fips_2022 VARCHAR, turnout_error BOOLEAN, mail_swap BOOLEAN, registration_error BOOLEAN);
        CREATE TABLE state_errors ("Year" BIGINT, "State_Abbr" VARCHAR, turnout_error BOOLEAN, mail_swap BOOLEAN, zero_mail_rejections BOOLEAN, zero_removals BOOLEAN);
        CREATE TABLE state_rows ("Year" BIGINT, "State_Abbr" VARCHAR, voters DOUBLE, {columns}, mail_ret DOUBLE, {", ".join(f"{c} DOUBLE" for c in PROVISIONAL_OUTCOMES)})""")
    kinds = {"number": "DOUBLE", "year": "BIGINT"}
    names = {
        c: kinds.get(k, "VARCHAR") for c, k in answers.SOURCES["timeseries"]["columns"].items()
    }
    names |= dict.fromkeys(
        ("county_fips_2022", "canonical_geo_id", "geo_resolution", "wrong_row"), "VARCHAR"
    )
    con.execute(
        f"CREATE TABLE jurisdictions ({', '.join(f'{c!r} {k}' for c, k in names.items())})".replace(
            "'", '"'
        )
    )
    con.execute('INSERT INTO jurisdictions ("Year") VALUES (2024)')
    con.execute(
        f"CREATE VIEW rates AS {duck_sql('district_rates').replace('LEFT ANTI JOIN', 'ANTI JOIN').replace('* EXCEPT', '* EXCLUDE')}"
    )
    return con


def test_a_district_rate_is_the_same_in_every_order_of_its_counties():
    """A sum of doubles changes its last digits with the order they are added in, and with them the file's checksum."""
    found = set()
    for order in ("ASC", "DESC"):
        [turnout] = (
            district_tables(order)
            .sql("""
            SELECT cd_metric_weighted_est, cd_denom_weighted_est, cd_metric_lower, cd_metric_upper, answered_people_share
            FROM rates WHERE metric_name = 'turnout_rate_registered'""")
            .fetchall()
        )
        found.add(turnout)
    assert len(found) == 1
    assert turnout[0] == pytest.approx(
        sum((500 + 3 * c) * c for c in range(1, 90)) / sum((1000 + 7 * c) * c for c in range(1, 90))
    )


def test_a_provisional_rate_leaves_out_an_office_that_gave_only_its_rejected_ballots():
    """As in EAC Appendix D: rejected ballots over the ones decided on, from the offices that gave both."""
    con = district_tables()
    con.execute("UPDATE county_districts SET \"State_Abbr\" = 'VT', is_whole_state = true")
    con.executemany(
        f'INSERT INTO state_rows ("Year", "State_Abbr", voters, prov_tot, {", ".join(PROVISIONAL_OUTCOMES)}) '
        "VALUES (2024, 'VT', ?, ?, ?, ?, ?, ?)",
        [
            (5000, 100, 60, 5, 30, 5),
            (4000, None, 0, 0, 0, 2),  # Two ballots with another outcome, next to an unanswered 0.
            (400, 40, None, None, 40, None),  # Would add a false 100%.
            (400, 50, 45, None, None, 5),  # Never said how many it rejected.
        ],
    )
    rate = "SELECT cd_metric_weighted_est, cd_denom_weighted_est FROM rates WHERE metric_name = 'provisional_rejection_rate'"
    assert con.sql(rate).fetchall() == [(pytest.approx(30 / 102), 102)]


def adjusted_rates(counties: list[tuple]) -> dict[str, tuple]:
    """Each county's rate, likely range and adjusted rate, by the mail table's own SQL.

    A county is its name, year, rejected and returned ballots, and whether its mail counts contradict each other.
    """
    sql = answer_sql("mart_2_mail_rejection_lost_votes")
    typical = re.search(r"\), typical AS \((.*?)\n\)\n", sql, re.DOTALL)[1]
    columns = re.findall(r"unless\(.*\) AS eavs_mail_rejection_rate_(?:low|high|adjusted)", sql)
    assert len(columns) == 3
    con = duckdb.connect()
    add_functions(
        con, "unless", "steady", "too_few", "prior_weight", "adjusted_rate", "wilson_bound"
    )
    con.execute(
        "CREATE TABLE filed (place VARCHAR, y INTEGER, rejected_part DOUBLE, rejected_whole DOUBLE, is_wrong BOOLEAN)"
    )
    con.executemany("INSERT INTO filed VALUES (?, ?, ?, ?, ?)", counties)
    rows = con.execute(f"""
        WITH lost AS (
          SELECT * EXCLUDE (y), y AS "Year", CASE WHEN NOT is_wrong THEN rejected_part / rejected_whole END AS eavs_mail_rejection_rate
          FROM filed
        ), typical AS ({typical})
        SELECT place, eavs_mail_rejection_rate, {", ".join(columns)}
        FROM lost LEFT JOIN typical ON typical_year = "Year" """).fetchall()
    return {place: tuple(rates) for place, *rates in rows}


def test_a_small_countys_rate_moves_toward_the_typical_one():
    """Only counties with a rate that holds, and with 30 ballots or more, say what is typical."""
    ordinary = [(f"county {n}", 2024, 5 if n % 2 else 15, 100, False) for n in range(40)]
    rates = adjusted_rates([*ordinary, ("other year", 2022, 5, 100, False)])
    # The typical rate is 10%, and it counts as 52.6 ballots (functions/prior_weight has the same case).
    weight = 52.601156069364166
    assert rates["county 1"][3] == pytest.approx((5 + 0.1 * weight) / (100 + weight))
    assert rates["county 1"][0] == 0.05, "the rate as filed stays as it is"
    assert rates["county 1"][1] < 0.05 < rates["county 1"][2]
    assert rates["other year"][3] is None, "one county says nothing about what is typical that year"
    assert rates["other year"][1] is not None

    # Planted: counts that contradict each other, and a pile of tiny counties that rejected everything.
    planted = [(f"wrong {n}", 2024, 90, 100, True) for n in range(40)]
    planted += [(f"tiny {n}", 2024, 29, 29, False) for n in range(400)]
    with_planted = adjusted_rates([*ordinary, *planted])
    assert with_planted["county 1"] == rates["county 1"]
    assert with_planted["wrong 0"] == (None, None, None, None)
    raw, low, _, adjusted = with_planted["tiny 0"]
    assert (
        raw == 1
        and adjusted == pytest.approx((29 + 0.1 * weight) / (29 + weight))
        and adjusted < low
    )
