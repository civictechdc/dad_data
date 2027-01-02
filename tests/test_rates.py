"""Rates that the answer tables work out from many counties: a district's, and the adjusted one of a small county."""

from conftest import source
import duckdb
import pandas as pd
import pytest
from test_answer_tables import add_functions, answer_sql, answer_tables, duck_sql

import answers

PROVISIONAL_OUTCOMES = ("prov_countfull", "prov_countpart", "prov_rej", "prov_oth")
NO_ERRORS = """
    CREATE TABLE IF NOT EXISTS office_errors ("Year" BIGINT, "State_Abbr" VARCHAR, canonical_geo_id VARCHAR, fips_10_digit VARCHAR,
      registration_error BOOLEAN, mail_swap BOOLEAN, turnout_error BOOLEAN);
    CREATE TABLE IF NOT EXISTS county_errors ("Year" BIGINT, "State_Abbr" VARCHAR, county_fips_2022 VARCHAR,
      any_error BOOLEAN, turnout_error BOOLEAN, mail_swap BOOLEAN, registration_error BOOLEAN, pollworker_swap BOOLEAN);
    CREATE TABLE IF NOT EXISTS state_errors ("Year" BIGINT, "State_Abbr" VARCHAR, any_error BOOLEAN, turnout_error BOOLEAN,
      mail_swap BOOLEAN, zero_mail_rejections BOOLEAN, zero_removals BOOLEAN, pollworker_floor BOOLEAN, pollworker_swap BOOLEAN,
      zero_pollworkers BOOLEAN);"""


def sql_of(name: str) -> str:
    """A table's own SQL, in DuckDB's spelling."""
    sql = duck_sql(name).replace("LEFT ANTI JOIN", "ANTI JOIN")
    return sql.replace("* EXCEPT", "* EXCLUDE").replace("make_array(", "list_value(")


def district_tables(order: str = "ASC") -> duckdb.DuckDBPyConnection:
    """What `district_rates` reads: 89 counties of Alabama that all cross a district line, and no towns."""
    questions = (
        "mail_trans_tot",
        "mail_ret",
        "mail_count",
        "mail_rej_tot",
        "turnout_mail",
        "remov_tot",
    )
    columns = ", ".join(
        f"{c} DOUBLE" for c in answers.SOURCES["timeseries"]["columns"] if c.endswith("_tot")
    )
    con = duckdb.connect(config={"threads": 1})
    con.execute("CREATE MACRO regexp_like(a, b) AS regexp_matches(a, b)")
    add_functions(
        con,
        "unless",
        "steady",
        "code",
        "few_answered",
        "provisional_outcomes",
        "impossible_mail",
        "counted_as_sent",
        "mail_rejections_unsure",
    )
    con.execute(f"""{NO_ERRORS}
        CREATE TABLE counties AS SELECT 2024 AS "Year", 'AL' AS "State_Abbr", lpad(c::VARCHAR, 5, '0') AS county_fips_2022, c / 97 AS share,
            1000.0 + 7 * c AS eavs_regist_tot, 500.0 + 3 * c AS eavs_turnout_tot, 0.0 AS excluded_share, NULL AS prov_outcomes, NULL AS prov_outcomes_rejected, {", ".join(f"NULL AS eavs_{q}" for q in questions)}
          FROM range(1, 90) AS list (c) ORDER BY c {order};
        CREATE TABLE county_totals AS FROM counties;
        CREATE VIEW county_rates AS SELECT "Year", "State_Abbr", county_fips_2022, 'mail' AS topic, 'rejected' AS rate,
          eavs_mail_rej_tot AS part, eavs_mail_ret AS whole FROM county_totals;
        CREATE TABLE county_districts AS SELECT 119 AS congress, '0101' AS cd_geoid, 'AL' AS "State_Abbr", county_fips_2022 AS county,
          'block_vap_2020' AS weight_basis, share, 100.0 AS weight, true AS is_split, false AS is_whole_state FROM counties;
        CREATE TABLE precinct_county_districts AS SELECT 2024 AS "Year", *, false AS is_complete FROM county_districts LIMIT 0;
        CREATE TABLE town_districts (congress BIGINT, "Year" BIGINT, cd_geoid VARCHAR, canonical_geo_id VARCHAR, share DOUBLE, adults DOUBLE,
          is_split BOOLEAN, is_small BOOLEAN);
        CREATE TABLE state_rows ("Year" BIGINT, "State_Abbr" VARCHAR, voters DOUBLE, {columns}, mail_ret DOUBLE, mail_count DOUBLE, turnout_mail DOUBLE, {", ".join(f"{c} DOUBLE" for c in PROVISIONAL_OUTCOMES)});
        CREATE VIEW state_unmarked_rows AS FROM state_rows""")
    kinds = {"number": "DOUBLE", "year": "BIGINT"}
    names = {
        c: kinds.get(k, "VARCHAR") for c, k in answers.SOURCES["timeseries"]["columns"].items()
    }
    names |= dict.fromkeys(
        ("county_fips_2022", "canonical_geo_id", "geo_resolution", "wrong_row"), "VARCHAR"
    )
    names |= {"registration_conflict": "BOOLEAN"}
    con.execute(
        f"CREATE TABLE jurisdictions ({', '.join(f'{c!r} {k}' for c, k in names.items())})".replace(
            "'", '"'
        )
    )
    con.execute('INSERT INTO jurisdictions ("Year", registration_conflict) VALUES (2024, false)')
    con.execute(f"CREATE VIEW rates AS {sql_of('district_rates')}")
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


def add_counties(con: duckdb.DuckDBPyConnection, offices: list[dict]) -> None:
    """`county_rows` with what these offices filed, and the counties they add up to, by the tables' own SQL."""
    kinds = {"number": "DOUBLE", "year": "BIGINT"}
    survey = answers.SOURCES["timeseries"]["columns"].items()
    columns = ", ".join(f'"{c}" {kinds.get(k, "VARCHAR")}' for c, k in survey)
    con.execute(f"""{NO_ERRORS}
        CREATE TABLE ct_county_shares (county_fips_2022 VARCHAR, county_fips_2020 VARCHAR, counties BIGINT);
        CREATE TABLE county_rows ({columns}, county_fips_2022 VARCHAR, county_fips_2020 VARCHAR, voters DOUBLE,
          regist_tot_filed DOUBLE, geo_resolution VARCHAR, has_town_code BOOLEAN, any_error BOOLEAN DEFAULT false,
          registration_error BOOLEAN DEFAULT false, registration_conflict BOOLEAN DEFAULT false,
          canonical_geo_id VARCHAR, wrong_row VARCHAR, wrong_answer VARCHAR, local_swap_id VARCHAR);
        CREATE TABLE split_cities (county_fips_2022 VARCHAR, total_is_off BOOLEAN)""")
    filed = pd.DataFrame(
        {"Year": 2024, "State_Abbr": "AL", "regist_tot": office["voters"]}
        | office
        | {"regist_tot_filed": office["voters"], "county_fips_2020": office["county_fips_2022"]}
        for office in offices
    )
    con.register("filed", filed)
    con.execute("INSERT INTO county_rows BY NAME FROM filed")
    con.execute("CREATE VIEW jurisdictions AS FROM county_rows")
    for name in ("county_totals", "county_unmarked_rows", "county_rate_rows", "county_rates"):
        con.execute(f"CREATE TABLE {name} AS {sql_of(name)}")


def with_counties(offices: list[dict]) -> duckdb.DuckDBPyConnection:
    """What the mail and the polling table share: the counties of these offices and the functions."""
    con = duckdb.connect(config={"threads": 1})
    con.execute("CREATE MACRO array_has_any(a, b) AS list_has_any(a, b)")
    functions = """unless steady share proportion reported weight partly_reported few_answered material_blank too_few county_completeness code
        provisional_outcomes impossible_mail counted_as_sent mail_rejections_unsure prior_weight adjusted_rate wilson_bound"""
    add_functions(con, *functions.split())
    add_counties(con, offices)
    return con


MAIL_RATES = [
    "eavs_mail_rejection_rate",
    "eavs_mail_rejection_rate_low",
    "eavs_mail_rejection_rate_high",
    "eavs_mail_rejection_rate_adjusted",
    "eavs_mail_return_rate",
    "eavs_unreturned_mail_count",
    "eavs_unreturned_mail_rate",
    "eavs_cured_share_of_returned_mail",
    "estimated_unreturned_plus_rejected_mail",
]


def mail_rates(offices: list[tuple]) -> dict[str, dict]:
    """Each county's mail rates, by the whole of the mail table's own SQL.

    An office is its county's name, the year, how many ballots it sent, got back, counted and rejected, and its voters if not
    1,000. Two voters in each fixed theirs.
    """
    questions = ("mail_trans_tot", "mail_ret", "mail_count", "mail_rej_tot", "mail_cure_count")
    con = with_counties(
        [
            {
                "county_fips_2022": name,
                "Year": year,
                "voters": sum(voters) or 1000,
                **dict(zip(questions, [*counts, 2], strict=True)),
            }
            for name, year, *counts, voters in ((*office[:6], office[6:]) for office in offices)
        ]
    )
    key = '"Year" BIGINT, county_fips_2022 VARCHAR'
    con.execute(f"""
        CREATE TABLE state_survey_ratios ("Year" BIGINT, "State_Abbr" VARCHAR, mail_cure_success_rate DOUBLE, mail_cure_rejection_rate DOUBLE,
          cured_share_of_returned_mail DOUBLE, mail_cure_share_sum_exceeds_one_flag BOOLEAN);
        CREATE TABLE state_mail_ballots ({key}, state_admin_mail_source VARCHAR, state_admin_mail_channel VARCHAR,
          {", ".join(f"state_admin_mail_{count} DOUBLE" for count in ("sent", "returned", "accepted", "rejected", "cured"))});
        CREATE TABLE postal_service ({key});
        CREATE TABLE mail_ballot_tracking ({key});
        CREATE TABLE usps_rto_county_exposure_2026 (county_fips_2022 VARCHAR, rto_gt50mi_res_share DOUBLE, res_weighted_dist_to_hub_miles DOUBLE,
          is_rto_gt50mi_majority_county BOOLEAN, imb_probe_sampling_stratum VARCHAR);
        CREATE TABLE law_in_force ("Year" BIGINT, "State_Abbr" VARCHAR)""")
    rows = con.sql(sql_of("mart_2_mail_rejection_lost_votes"))
    rows = rows.select("county_fips_2022", *MAIL_RATES).fetchall()
    return {place: dict(zip(MAIL_RATES, rates, strict=True)) for place, *rates in rows}


# Forty counties that rejected 5% or 15% of 100 ballots, so 10% is typical.
ORDINARY = [
    (f"county {n}", 2024, 120, 100, 95 if n % 2 else 85, 5 if n % 2 else 15) for n in range(40)
]


def test_a_small_countys_rate_moves_toward_the_typical_one():
    """Only counties with 30 ballots or more say what is typical, and only for their own year."""
    rates = mail_rates([*ORDINARY, ("other year", 2022, 120, 100, 95, 5)])
    # The typical rate counts as 52.6 ballots (functions/prior_weight has the same case).
    weight = 52.601156069364166
    one = rates["county 1"]
    assert one["eavs_mail_rejection_rate_adjusted"] == pytest.approx(
        (5 + 0.1 * weight) / (100 + weight)
    )
    assert one["eavs_mail_rejection_rate"] == 0.05, "the rate as filed stays as it is"
    assert one["eavs_mail_rejection_rate_low"] < 0.05 < one["eavs_mail_rejection_rate_high"]
    alone = rates["other year"]
    assert alone["eavs_mail_rejection_rate_adjusted"] is None, (
        "one county says nothing about what is typical that year"
    )
    assert alone["eavs_mail_rejection_rate_low"] is not None

    # Planted: a pile of tiny counties that rejected everything.
    with_tiny = mail_rates([*ORDINARY, *((f"tiny {n}", 2024, 29, 29, 0, 29) for n in range(400))])
    assert with_tiny["county 1"] == one
    tiny = with_tiny["tiny 0"]
    adjusted = tiny["eavs_mail_rejection_rate_adjusted"]
    assert tiny["eavs_mail_rejection_rate"] == 1
    assert (
        adjusted == pytest.approx((29 + 0.1 * weight) / (29 + weight))
        and adjusted < tiny["eavs_mail_rejection_rate_low"]
    )


def test_mail_counts_that_contradict_each_other_give_no_rate_and_move_no_other_county():
    """If all 100 ballots that came back were counted, 20 of them can't also have been rejected."""
    alone = mail_rates(ORDINARY)
    planted = mail_rates(
        [
            *ORDINARY,
            ("all counted, 20 rejected", 2024, 120, 100, 100, 20),
            ("all counted, 1% rejected", 2024, 1200, 1000, 1000, 10),
            ("1% too many", 2024, 1200, 1000, 990, 20),
        ]
    )
    for place in ("all counted, 20 rejected", "all counted, 1% rejected", "1% too many"):
        assert set(planted.pop(place).values()) == {None}, place
    assert planted == alone, "a wrong county must not move what is typical"


@pytest.mark.parametrize(
    ("place", "counted", "rejected"),
    [
        ("a few ballots counted twice, as in Oregon in 2022", 990, 19),
        ("rejected ballots left out of the returned ones, as in Vermont in 2024", 1000, 9),
        ("one ballot too many, as in Los Angeles County in 2018", 950, 51),
    ],
)
def test_counts_that_are_under_1_percent_too_many_keep_their_rates(place, counted, rejected):
    """Whichever count is wrong, the rate is within a percentage point. The lost ballots can't be added up."""
    rates = mail_rates([*ORDINARY, (place, 2024, 1200, 1000, counted, rejected)])[place]
    assert rates["eavs_mail_rejection_rate"] == rejected / 1000
    assert rates["eavs_mail_return_rate"] == pytest.approx(1000 / 1200)
    assert rates["eavs_unreturned_mail_rate"] == pytest.approx(200 / 1200)
    assert rates["eavs_mail_rejection_rate_adjusted"] is not None
    assert rates["eavs_unreturned_mail_count"] is None
    assert rates["estimated_unreturned_plus_rejected_mail"] is None


def test_an_office_whose_mail_counts_contradict_each_other_is_left_out_of_its_countys_rate():
    """Two offices of one county gave 1,000 returned ballots with 50 rejected, and 100 that were all counted with 20 rejected."""
    sound = ("two offices", 2024, 1200, 1000, 900, 50, 9000)
    alone = mail_rates([*ORDINARY, sound])
    both = mail_rates([*ORDINARY, sound, ("two offices", 2024, 120, 100, 100, 20, 900)])
    # The county's totals look fine: 1,000 counted and 70 rejected of 1,100. A rate from them would be 6.4%.
    assert both["two offices"]["eavs_mail_rejection_rate"] == 0.05
    # The ballots that were lost are the county's totals, which hold the wrong ones.
    assert both["two offices"].pop("estimated_unreturned_plus_rejected_mail") is None
    assert alone["two offices"].pop("estimated_unreturned_plus_rejected_mail") == 250
    assert both == alone, "the wrong office moves no rate, and not what is typical"

    # With a fifth of the county's voters in that office there is no rate.
    big = mail_rates([*ORDINARY, sound, ("two offices", 2024, 120, 100, 100, 20, 2250)])
    assert set(big["two offices"].values()) == {None}


@pytest.mark.parametrize(
    ("left_out", "sent", "returned", "counted", "rejected"),
    [
        ("counted all 100 that came back, and rejected 20 of them", 520, 100, 100, 20),
        ("counted more than came back", 520, 100, 110, 0),
        ("never said how many came back", 420, None, None, None),
        ("never said how many it sent", None, 100, 90, 10),
        ("gave only the 30 that it rejected", None, None, None, 30),
    ],
)
def test_ballots_that_never_came_back_are_the_ones_of_the_offices_in_the_rate(
    left_out, sent, returned, counted, rejected
):
    """One office got 1,000 of 1,200 ballots back. With the other office's numbers the county would have 620 that didn't come back."""
    sound = ("two offices", 2024, 1200, 1000, 900, 50, 9000)
    other = ("two offices", 2024, sent, returned, counted, rejected, 900)
    county = mail_rates([sound, other])["two offices"]
    assert county["eavs_mail_return_rate"] == pytest.approx(1000 / 1200), left_out
    assert county["eavs_unreturned_mail_count"] == 200, left_out
    assert county["eavs_unreturned_mail_rate"] == pytest.approx(200 / 1200), left_out
    assert county["estimated_unreturned_plus_rejected_mail"] is None, left_out


def test_lost_ballots_need_every_office_of_the_county_in_both_numbers():
    """An office that gave only its rejected ballots made 280 of the 250 that the other one lost. One that gave none of its
    own, or no number at all, would leave too few."""

    def lost(*other: int | None) -> dict:
        two = [("two offices", 2024, 1200, 1000, 900, 50, 9000), ("two offices", 2024, *other, 900)]
        return mail_rates(two)["two offices"]

    only_rejected = lost(None, None, None, 30)
    assert only_rejected["eavs_unreturned_mail_count"] == 200
    assert only_rejected["estimated_unreturned_plus_rejected_mail"] is None
    assert lost(120, 100, 90, None)["estimated_unreturned_plus_rejected_mail"] is None
    assert lost(None, None, None, None)["estimated_unreturned_plus_rejected_mail"] is None
    assert lost(120, 100, 90, 5)["estimated_unreturned_plus_rejected_mail"] == 200 + 50 + 20 + 5


def test_nobody_sent_a_mail_ballot_so_none_failed_to_come_back():
    """A true zero, though there is no rate of nothing. An office that says 400 people voted by mail contradicts its own 0 and 0."""
    none = ("none", 2024, 0, 0, 0, 0)
    assert mail_rates([none])["none"]["eavs_unreturned_mail_count"] == 0
    with_doubt = mail_rates([("doubt", 2024, 0, 0, 0, 5), ("doubt", 2024, 0, 0, 0, 0)])["doubt"]
    assert with_doubt["eavs_unreturned_mail_count"] is None


def dropbox_shares(offices: list[dict]) -> dict[str, float | None]:
    """Each county's share of the mail ballots that came back by drop box, by the whole of the polling table's own SQL."""
    con = with_counties(offices)
    for name in [
        "census_commuting",
        "ces_state",
        "election_weather",
        "nc_polling_places",
        "smartphone_wait_times_2016",
        "spae_county",
        "spae_state",
        "tenex_checkins",
    ]:
        con.register(name, source(name, []))
    key = '"Year" BIGINT, county_fips_2022 VARCHAR'
    con.execute(f"""
        CREATE TABLE listed_polling_places ("Year" BIGINT, "State_Abbr" VARCHAR, distinct_site_count BIGINT, distinct_precinct_count BIGINT);
        CREATE TABLE state_survey_ratios ("Year" BIGINT, "State_Abbr" VARCHAR, dropbox_mail_return_share DOUBLE,
          dropboxes_per_100k_registered DOUBLE);
        CREATE TABLE in_person_voters ({key}, "State_Abbr" VARCHAR, voters DOUBLE, matched_voters DOUBLE, workers DOUBLE,
          has_wrong_answer BOOLEAN);
        CREATE TABLE ces_county_rates ({key}, ces_county_vv_turnout_rate DOUBLE, ces_is_split BOOLEAN);
        CREATE TABLE polling_shocks ({key}, shock_is_split BOOLEAN);
        CREATE TABLE registry_sites (county_fips_2022 VARCHAR);
        CREATE TABLE polling_place_lists ({key});
        CREATE TABLE live_wait_times ({key});
        CREATE TABLE county_rurality ({key})""")
    rows = con.sql(sql_of("mart_4_polling_access_voter_exp"))
    return dict(rows.select("county_fips_2022", "eavs_dropbox_mail_return_share").fetchall())


def test_a_county_whose_totals_contradict_each_other_has_no_share_of_the_returned_ballots():
    """One office gave the 300 ballots it counted and not how many came back, so its county counted 1,200 of 1,000."""
    no_returns = (None, None, 300, None)
    sound, partial = ("sound", 2024, 1200, 1000, 900, 50, 9000), ("off", 2024, *no_returns, 900)
    rates = mail_rates([sound, ("off", *sound[1:]), partial])
    assert rates["sound"]["eavs_cured_share_of_returned_mail"] == 0.002
    assert rates["off"]["eavs_cured_share_of_returned_mail"] is None

    whole = {"voters": 9000, "mail_trans_tot": 1200, "mail_ret": 1000, "mail_count": 900}
    whole |= {"mail_rej_tot": 50, "mail_ret_dropbox_tot": 400}
    offices = [
        {"county_fips_2022": "sound"} | whole,
        {"county_fips_2022": "off"} | whole,
        {"county_fips_2022": "off", "voters": 900, "mail_count": 300},
    ]
    assert dropbox_shares(offices) == {"sound": 0.4, "off": None}


def one_district(offices: list[dict]) -> duckdb.DuckDBPyConnection:
    """`rates` for a district made of the counties, or else the towns, that these offices run. Each has 100 people."""
    con = district_tables()
    con.execute("""DROP VIEW county_rates; DROP TABLE county_totals; DROP TABLE jurisdictions;
        DELETE FROM county_districts""")
    add_functions(con, "weight", "partly_reported", "material_blank")
    add_counties(con, offices)
    con.execute("""
        INSERT INTO county_districts SELECT 119, '0101', "State_Abbr", county_fips_2022, 'block_vap_2020', 1.0, 100.0, false, false
          FROM county_totals;
        INSERT INTO town_districts SELECT 119, 2024, '0101', canonical_geo_id, 1.0, 100.0, false, false
          FROM county_rows WHERE canonical_geo_id IS NOT NULL""")
    return con


PROVISIONAL = """SELECT cd_metric_weighted_est, cd_denom_weighted_est, answered_people_share
    FROM rates WHERE metric_name = 'provisional_rejection_rate'"""


@pytest.mark.parametrize("counted", [0, None])
def test_an_office_that_gave_only_its_rejected_ballots_is_left_out_before_its_county_is_added_up(
    counted,
):
    """90 counted and 10 rejected in one office, and 40 rejected in another, is 10 in 100 and not 50 in 140."""

    def county(name: str, *offices: tuple) -> list[dict]:
        return [
            {
                "county_fips_2022": name,
                "voters": voters,
                "prov_tot": cast,
                "prov_countfull": full,
                "prov_rej": rejected,
            }
            for voters, cast, full, rejected in offices
        ]

    whole = (9500, 100, 90, 10)
    con = one_district(county("01001", whole, (500, None, counted, 40)))
    assert con.sql(PROVISIONAL).fetchall() == [(pytest.approx(0.1), 100, 1)]
    filed = "SELECT eavs_prov_rej, eavs_prov_countfull FROM county_totals"
    assert con.sql(filed).fetchall() == [(50, 90)], "the county's totals stay as they were filed"

    # With more than a tenth of the voters in that office the county has no rate, and the district says who is missing.
    counties = county("01001", (5000, 100, 90, 10), (5000, None, counted, 40)) + county(
        "01003", (9000, 50, 45, 5)
    )
    assert one_district(counties).sql(PROVISIONAL).fetchall() == [(pytest.approx(0.1), 50, 0.5)]


MAIL = """SELECT cd_aggregation_grain, cd_metric_weighted_est, cd_denom_weighted_est, answered_people_share
    FROM rates WHERE metric_name = 'mail_rejection_rate'"""


def mail_office(county: str, voters: int, *counts: int) -> dict:
    """What a Wisconsin office gave: mail ballots sent, returned, counted and rejected."""
    names = ("mail_trans_tot", "mail_ret", "mail_count", "mail_rej_tot")
    place = {"State_Abbr": "WI", "county_fips_2022": county, "voters": voters}
    return place | dict(zip(names, counts, strict=True))


@pytest.mark.parametrize("are_towns", [False, True])
def test_a_district_leaves_out_a_place_whose_mail_counts_contradict_each_other(are_towns):
    """A rate over 200 returned ballots would hold 100 that were all counted, and 20 of them rejected."""
    offices = [
        mail_office("55001", 1000, 120, 100, 90, 10),
        mail_office("55003", 1000, 120, 100, 100, 20),
    ]
    if are_towns:
        for office in offices:
            office["geo_resolution"] = "municipality_single_county"
            office["canonical_geo_id"] = f"{office['county_fips_2022']}00001"
    grain = "vcu_town" if are_towns else "county"
    assert one_district(offices).sql(MAIL).fetchall() == [(grain, 0.1, 100, 0.5)]


def test_a_district_takes_a_countys_mail_rate_without_the_office_that_contradicts_itself():
    """The county's totals look fine, and would give 70 in 1,100."""
    offices = [
        mail_office("55001", 9000, 1200, 1000, 900, 50),
        mail_office("55001", 900, 120, 100, 100, 20),
    ]
    assert one_district(offices).sql(MAIL).fetchall() == [("county", 0.05, 1000, 1)]


def test_a_countys_share_leaves_out_a_towns_marked_answer():
    """One town sent 200 ballots and wrote 0 returned. With it the county would get 80 of 300 back."""
    offices = [mail_office("55001", 9000, 100, 80, 72, 8), mail_office("55001", 900, 200, 0, 0, 0)]
    returned = "SELECT part, whole FROM county_rates WHERE rate = 'returned'"
    totals = "SELECT eavs_mail_trans_tot, eavs_mail_ret FROM county_totals"
    as_filed = one_district(offices)
    offices[1] |= {"wrong_row": "^(mail_ret)$"}
    traded = one_district(offices)  # Only stands on another town's row of the same county.
    offices[1] |= {"wrong_answer": "^(mail_ret)$"}
    marked = one_district(offices)
    assert as_filed.sql(returned).fetchall() == traded.sql(returned).fetchall() == [(80, 300)]
    assert marked.sql(returned).fetchall() == [(80, 100)]
    assert as_filed.sql(totals).fetchall() == [(300, 80)]
    # Town 2 has 900/9900 (9.1% > 1%) of voters, so marking its mail_ret withholds county mail_ret.
    assert marked.sql(totals).fetchall() == [(300, None)]
    offices[1] |= {"wrong_answer": "^(mail_ret|mail_trans_tot)$"}
    both_marked = one_district(offices)
    assert both_marked.sql(returned).fetchall() == [(80, 100)]
    partial = "SELECT is_partial FROM county_rates WHERE rate = 'returned'"
    assert [con.sql(partial).fetchall() for con in (as_filed, marked, both_marked)] == [
        [(False,)],
        [(True,)],
        [(True,)],
    ]


def test_voters_per_poll_worker_leave_out_a_towns_marked_answer():
    """One town wrote the year, 2,024, as its poll workers. The other had 1,000 voters and 10 workers."""
    offices = [
        {"county_fips_2022": "55001", "eavs_row_id": f"2024-{row}", "voters": 2000}
        | {"turnout_ed": 800, "turnout_ev": 200, "pworker_tot": workers}
        for row, workers in enumerate([10, 2024])
    ]
    counted = "SELECT voters, matched_voters, workers, has_wrong_answer FROM in_person_voters"
    results = []
    for mark in (None, "^(pworker_tot)$"):
        con = with_counties([offices[0], offices[1] | {"wrong_answer": mark}])
        con.execute(
            "CREATE TABLE timeseries_codes AS SELECT eavs_row_id, turnout_ed, turnout_ev FROM county_rows"
        )
        con.execute(f"CREATE TABLE in_person_voters AS {sql_of('in_person_voters')}")
        results += con.sql(counted).fetchall()
    assert results == [(2000, 2000, 2034, False), (2000, 1000, 10, True)]


def test_a_states_turnout_withholds_material_marked_ballots_and_keeps_immaterial_clean_sum():
    """Material (>1%) marked ballots withhold state turnout total and rate; immaterial (<1%) exclude the bad office."""
    con = answer_tables(
        [
            {"place": "01001", "turnout_tot": 500, "regist_tot": 1000},
            {"place": "01003", "turnout_tot": 95, "regist_tot": 100},
        ]
    )
    state = "SELECT turnout_tot, regist_tot, round(turnout_rate, 4) FROM state_totals"
    con.execute("INSERT INTO state_rates VALUES (2022, 'AL', 2000, 0.5, 0.5, 1, 0.5, 1, 0.5)")
    marked = "2022, 'AL', NULL, '01003', '01003', 'row', 'size', 'blank', 'turnout_tot', NULL, 'X'"
    assert con.execute(state).fetchone() == (595, 1100, round(595 / 1100, 4))
    con.execute(f"INSERT INTO corrections VALUES ({marked})")
    for name in ("jurisdictions", "state_rows", "state_unmarked_rows", "state_totals"):
        con.execute(f"CREATE OR REPLACE TABLE {name} AS {answer_sql(name)}")
    # 95 / 595 = 16% > 1% -> withhold analytical total and derived turnout rate (never leak or publish partial sum).
    assert con.execute(state).fetchone() == (None, 1100, None)


def test_a_share_of_the_returned_ballots_needs_mail_counts_that_agree():
    """Both counties got 40 of 100 ballots back from drop boxes. The second one counted all 100 and rejected 20 of them."""
    from_boxes = {"mail_ret_dropbox_tot": 40, "mail_cure_count": 10}
    offices = [
        mail_office("55001", 1000, 120, 100, 90, 10) | from_boxes,
        mail_office("55003", 1000, 120, 100, 100, 20) | from_boxes,
    ]
    shares = one_district(offices).sql("""SELECT rate, county_fips_2022, value FROM county_rates
        WHERE rate IN ('cured', 'dropbox_returned') ORDER BY ALL""")
    assert shares.fetchall() == [
        ("cured", "55001", 0.1),
        ("cured", "55003", None),
        ("dropbox_returned", "55001", 0.4),
        ("dropbox_returned", "55003", None),
    ]


def town_provisional(*towns: tuple) -> list[tuple]:
    """Whether each town's rate is left out for too few ballots, the ballots it is out of, and the rate.

    A town has 1,000 voters and gave these ballots: cast, counted in full, rejected.
    """
    con = duckdb.connect(config={"threads": 1})
    con.execute("CREATE MACRO regexp_like(a, b) AS regexp_matches(a, b)")
    add_functions(
        con,
        "too_few",
        "unless",
        "proportion",
        "share",
        "impossible_mail",
        "counted_as_sent",
        "mail_rejections_unsure",
        "provisional_outcomes",
    )
    columns = "eavs_regist_tot eavs_turnout_tot eavs_mail_trans_tot eavs_mail_ret eavs_mail_count eavs_mail_rej_tot eavs_turnout_mail"
    columns += " eavs_turnout_ed eavs_turnout_ev eavs_prov_tot eavs_prov_countfull eavs_prov_countpart eavs_prov_rej eavs_prov_oth"
    columns += " eavs_remov_tot eavs_remov_novote eavs_pworker_tot"
    place = '"Year" BIGINT, "State_Abbr" VARCHAR, county_fips_2022 VARCHAR'
    con.execute(f"""
        CREATE TABLE town_offices ({place}, canonical_geo_id VARCHAR, eavs_row_id VARCHAR, "Jurisdiction_Name" VARCHAR,
          geo_resolution VARCHAR, fips_10_digit VARCHAR, {", ".join(f"{c} DOUBLE" for c in columns.split())});
        CREATE TABLE town_reports ({place}, code VARCHAR, town VARCHAR, kind VARCHAR, county VARCHAR, measure VARCHAR, value DOUBLE);
        CREATE TABLE towns ({place}, code VARCHAR, town VARCHAR, kind VARCHAR, county VARCHAR, canonical_geo_id VARCHAR);
        CREATE TABLE language_coverage (eavs_row_id VARCHAR, level VARCHAR, language VARCHAR);
        CREATE TABLE dim_vcu_jurisdiction (canonical_geo_id VARCHAR, vcu_admin_grain VARCHAR);
        CREATE TABLE timeseries_codes (eavs_row_id VARCHAR, turnout_ed DOUBLE, turnout_ev DOUBLE);
        CREATE TABLE state_errors ("Year" BIGINT, "State_Abbr" VARCHAR, any_error BOOLEAN, turnout_error BOOLEAN,
          mail_swap BOOLEAN, zero_mail_rejections BOOLEAN, zero_removals BOOLEAN, pollworker_floor BOOLEAN,
          pollworker_swap BOOLEAN, zero_pollworkers BOOLEAN);
        CREATE TABLE office_errors ("Year" BIGINT, "State_Abbr" VARCHAR, canonical_geo_id VARCHAR, any_error BOOLEAN,
          registration_error BOOLEAN, mail_swap BOOLEAN, pollworker_swap BOOLEAN, turnout_error BOOLEAN);
        CREATE TABLE county_errors ({place}, turnout_error BOOLEAN, mail_swap BOOLEAN, registration_error BOOLEAN,
          pollworker_swap BOOLEAN);
        CREATE TABLE verified_voting_dre_audit_2024_jurisdiction (eavs_row_id VARCHAR, "Year" BIGINT, "State_Abbr" VARCHAR,
          fips_10_digit VARCHAR, verifier_has_paperless_dre BOOLEAN, dre_agreement_status VARCHAR)""")
    con.executemany(
        """INSERT INTO town_offices ("Year", "State_Abbr", canonical_geo_id, geo_resolution, eavs_regist_tot,
             eavs_prov_tot, eavs_prov_countfull, eavs_prov_rej)
           VALUES (2024, 'WI', ?, 'municipality_single_county', 1000, ?, ?, ?)""",
        [(f"WI_{n}", *town) for n, town in enumerate(towns)],
    )
    return con.sql(f"""
        SELECT small_n_suppressed_flag, eavs_prov_outcomes, eavs_provisional_rejection_rate
        FROM ({sql_of("mart_9_vcu_jurisdictions")}) ORDER BY canonical_geo_id""").fetchall()


def test_a_town_says_that_its_rate_is_left_out_for_too_few_ballots():
    """Of 100 ballots cast, 20 with an outcome are too few for a rate, though 100 would be enough."""
    assert town_provisional((100, 15, 5), (100, 90, 10), (25, 20, 5), (0, 0, 0)) == [
        (True, 20, None),
        (False, 100, 0.1),
        (True, 25, None),
        (False, 0, None),
    ]
    # Nobody reported how many were counted: no rate, and not for a small number.
    assert town_provisional((None, None, 40)) == [(False, None, None)]


def test_unrelated_wrong_answer_leaves_other_county_rates_complete():
    """A blank on `turnout_ed` does not mark mail rates partial when mail columns were already empty."""
    offices = [
        mail_office("55001", 9000, 100, 80, 72, 8) | {"turnout_ed": 4000.0},
        {
            "State_Abbr": "WI",
            "county_fips_2022": "55001",
            "eavs_row_id": "2024-blank",
            "voters": 500,
            "turnout_ed": 500.0,
            "wrong_answer": "^(turnout_ed)$",
        },
    ]
    con = one_district(offices)
    mail_rows = con.sql("""
        SELECT rate, has_wrong_answer FROM county_rate_rows
        WHERE topic = 'mail' AND part IS NULL AND whole IS NULL
    """).fetchall()
    assert mail_rows and all(flag is False for _, flag in mail_rows)
    assert con.sql(
        "SELECT is_partial FROM county_rates WHERE rate IN ('returned', 'rejected') ORDER BY rate"
    ).fetchall() == [(False,), (False,)]
    # In `in_person_voters`, a mark on an already-NULL column does not set `has_wrong_answer`.
    ip_offices = [
        {"county_fips_2022": "55001", "eavs_row_id": "2024-ok", "voters": 2000}
        | {"turnout_ed": 800.0, "turnout_ev": 200.0, "pworker_tot": 10.0},
        {"county_fips_2022": "55001", "eavs_row_id": "2024-null", "voters": 500}
        | {
            "turnout_ed": None,
            "turnout_ev": 100.0,
            "pworker_tot": 5.0,
            "wrong_answer": "^(turnout_ed)$",
        },
    ]
    con_ip = with_counties(ip_offices)
    con_ip.execute(
        "CREATE TABLE timeseries_codes AS SELECT eavs_row_id, turnout_ed, turnout_ev FROM county_rows"
    )
    con_ip.execute(f"CREATE TABLE in_person_voters AS {sql_of('in_person_voters')}")
    assert con_ip.sql("SELECT has_wrong_answer FROM in_person_voters").fetchall() == [(False,)]


def test_jurisdictions_keeps_only_same_county_swaps_out_of_wrong_answer():
    """Only multi-town swaps inside one county leave `wrong_answer`; copies, old years, and shifts stay marked."""
    con = duckdb.connect(config={"threads": 1})
    con.execute("CREATE MACRO regexp_like(a, b) AS regexp_matches(a, b)")
    con.execute("CREATE MACRO array_has_any(a, b) AS list_has_any(a, b)")
    con.execute("CREATE MACRO code(x) AS lower(trim(x))")
    add_functions(
        con,
        "unless",
        "total_of",
        "weight",
        "partly_reported",
        "few_answered",
        "impossible_mail",
        "counted_as_sent",
        "mail_rejections_unsure",
    )
    kinds = {"number": "DOUBLE", "year": "BIGINT"}
    cols = answers.SOURCES["timeseries"]["columns"].items()
    con.execute(f"""{NO_ERRORS}
        ALTER TABLE office_errors ADD COLUMN any_error BOOLEAN;
        CREATE TABLE timeseries ({", ".join(f'"{c}" {kinds.get(k, "VARCHAR")}' for c, k in cols)});
        CREATE TABLE eavs_geo_bridge (eavs_row_id VARCHAR, canonical_geo_id VARCHAR, geo_resolution VARCHAR,
          regist_tot_jump_flag BOOLEAN, county_fips_2020 VARCHAR, county_fips_2022 VARCHAR);
        CREATE TABLE split_cities (place_id VARCHAR, county_fips_2022 VARCHAR, is_main BOOLEAN);
        CREATE TABLE corrections ("Year" INTEGER, "State_Abbr" VARCHAR, "FIPSCode" VARCHAR,
          "Jurisdiction_Name" VARCHAR, canonical_geo_id VARCHAR, level VARCHAR, cause VARCHAR,
          action VARCHAR, columns VARCHAR, correct_value DOUBLE, erratum_id VARCHAR);
        INSERT INTO timeseries (eavs_row_id, "Year", "State_Abbr", "FIPSCode", "Jurisdiction_Name",
          regist_tot, turnout_tot, mail_trans_tot, mail_ret, mail_count, mail_rej_tot, pworker_tot) VALUES
          ('2024|VT|5000724175', 2024, 'VT', '5000724175', 'ESSEX TOWN', 5000, 3000, NULL, NULL, NULL, NULL, NULL),
          ('2024|VT|5000724400', 2024, 'VT', '5000724400', 'ESSEX JUNCTION', 4000, 2500, NULL, NULL, NULL, NULL, NULL),
          ('2016|UT|49009', 2016, 'UT', '4900900000', 'DAGGETT COUNTY', 1000, 900, NULL, NULL, NULL, NULL, NULL),
          ('2016|MA|2502753120', 2016, 'MA', '2502753120', 'PETERSHAM TOWN', 800, 500, 200, 50, 50, 0, NULL),
          ('2016|MA|2502799999', 2016, 'MA', '2502799999', 'WORCESTER CITY', 10000, 6000, 1000, 800, 750, 50, NULL),
          ('2020|WV|54029', 2020, 'WV', '5402900000', 'HANCOCK COUNTY', 12000, 8000, NULL, NULL, NULL, NULL, 90),
          ('2020|CO|08001', 2020, 'CO', '0800100000', 'ADAMS COUNTY', 300000, 200000, NULL, NULL, NULL, NULL, 400),
          ('2020|CO|08003', 2020, 'CO', '0800300000', 'ALAMOSA COUNTY', 10000, 7000, NULL, NULL, NULL, NULL, 50);
        INSERT INTO eavs_geo_bridge VALUES
          ('2024|VT|5000724175', '5000724175', 'municipality_single_county', false, '50007', '50007'),
          ('2024|VT|5000724400', '5000724400', 'municipality_single_county', false, '50007', '50007'),
          ('2016|UT|49009', '49009', 'county', false, '49009', '49009'),
          ('2016|MA|2502753120', '2502753120', 'municipality_single_county', false, '25027', '25027'),
          ('2016|MA|2502799999', '2502799999', 'municipality_single_county', false, '25027', '25027'),
          ('2020|WV|54029', '54029', 'county', false, '54029', '54029'),
          ('2020|CO|08001', '08001', 'county', false, '08001', '08001'),
          ('2020|CO|08003', '08003', 'county', false, '08003', '08003');
        INSERT INTO corrections VALUES
          (2024, 'VT', '5000724175', 'ESSEX TOWN', '5000724175', 'row', 'rows', 'blank', 'turnout_tot', NULL, 'VT_2024_ESSEX_NUMBERS_ON_OTHER_ROW'),
          (2024, 'VT', '5000724400', 'ESSEX JUNCTION', '5000724400', 'row', 'rows', 'blank', 'turnout_tot', NULL, 'VT_2024_ESSEX_NUMBERS_ON_OTHER_ROW'),
          (2016, 'UT', '4900900000', 'DAGGETT COUNTY', '49009', 'row', 'size', 'blank', 'turnout_tot', NULL, 'UT_2016_DAGGETT'),
          (2016, 'MA', '2502753120', 'PETERSHAM TOWN', '2502753120', 'row', 'rows', 'blank', 'mail_ret', NULL, 'MA_2016_PETERSHAM_OLD_YEAR'),
          (2020, 'WV', '5402900000', 'HANCOCK COUNTY', '54029', 'row', 'rows', 'blank', 'pworker_tot', NULL, 'WV_2020_HANCOCK_COPIED'),
          (2020, 'CO', '0800100000', 'ADAMS COUNTY', '08001', 'row', 'rows', 'blank', 'pworker_tot', NULL, 'CO_2020_POLL_WORKERS_ONE_ROW_OFF'),
          (2020, 'CO', '0800300000', 'ALAMOSA COUNTY', '08003', 'row', 'rows', 'blank', 'pworker_tot', NULL, 'CO_2020_POLL_WORKERS_ONE_ROW_OFF');
    """)
    for name in (
        "jurisdictions",
        "county_rows",
        "county_unmarked_rows",
        "county_rate_rows",
        "county_rates",
    ):
        con.execute(f"CREATE TABLE {name} AS {sql_of(name)}")
    rows = {
        r[0]: (r[1], r[2])
        for r in con.sql(
            "SELECT eavs_row_id, wrong_row IS NOT NULL, wrong_answer FROM jurisdictions"
        ).fetchall()
    }
    assert rows["2024|VT|5000724175"] == (True, None)
    assert rows["2024|VT|5000724400"] == (True, None)
    assert rows["2016|UT|49009"] == (True, "^(turnout_tot)$")
    assert rows["2016|MA|2502753120"] == (True, "^(mail_ret)$")
    assert rows["2020|WV|54029"] == (True, "^(pworker_tot)$")
    assert rows["2020|CO|08001"] == (True, "^(pworker_tot)$")
    assert rows["2020|CO|08003"] == (True, "^(pworker_tot)$")
    # Petersham's old-year mail_ret is excluded from Worcester County's returned rate.
    assert con.sql("""
        SELECT part, whole, is_partial FROM county_rates
        WHERE county_fips_2022 = '25027' AND rate = 'returned'
    """).fetchall() == [(800.0, 1000.0, True)]


def add_list_maintenance_tables(con: duckdb.DuckDBPyConnection) -> None:
    key = '"Year" BIGINT, county_fips_2022 VARCHAR'
    st = '"Year" BIGINT, "State_Abbr" VARCHAR'
    con.execute(f"""
        ALTER TABLE state_errors ADD COLUMN zero_notices BOOLEAN;
        ALTER TABLE county_errors ADD COLUMN voter_roll_error BOOLEAN;
        CREATE TABLE state_survey_ratios ({st}, confnotc_rate_of_registered DOUBLE,
          confnotc_unreturned_share DOUBLE, confnotc_undeliverable_share DOUBLE,
          confnotc_update_share DOUBLE, confnotc_nochange_share DOUBLE,
          confnotc_share_sum_exceeds_one_flag BOOLEAN);
        CREATE TABLE notice_reasons ({st});
        CREATE TABLE policy_survey ({st}, eric_member_election_day BOOLEAN, eric_member_intercycle BOOLEAN);
        CREATE TABLE eric_membership ({st}, eric_member_election_day BOOLEAN, eric_member_intercycle BOOLEAN);
        CREATE TABLE covi ({st});
        CREATE TABLE sdi_2_0 ({st});
        CREATE TABLE map_policy_scores ("State_Abbr" VARCHAR, overall DOUBLE, most_possible DOUBLE, year_read BIGINT);
        CREATE TABLE jloffredo ({st});
        CREATE TABLE state_removals ({key}, county_source VARCHAR);
        CREATE TABLE ky_removals_monthly ({st}, total_removals DOUBLE);
        CREATE TABLE expected_churn ({key}, churn_components_complete BOOLEAN, expected_natural_churn_rate DOUBLE);
        CREATE TABLE voter_roll_churn ({key}, sentinel_data_source_tier VARCHAR, voter_churn_rate DOUBLE,
          sentinel_expected_churn_rate DOUBLE, sentinel_eb_posterior_churn_rate DOUBLE,
          sentinel_churn_anomaly_z DOUBLE, sentinel_nmf_residual DOUBLE, sentinel_churn_anomaly_flag BOOLEAN);
        CREATE TABLE law_in_force ({st});
        CREATE TABLE difficulty_of_registration_index ({st}, score DOUBLE);
        CREATE TABLE eric_panel_county ({key}, county_status VARCHAR);
        CREATE TABLE eric_exit_registration ({key}, "State_Abbr" VARCHAR, eric_status VARCHAR);
    """)


def test_state_notices_withhold_excess_and_map_uses_signed_fraction():
    con = with_counties(
        [
            {"State_Abbr": "MT", "county_fips_2022": "30001", "voters": 100, "confnotc_tot": 104},
            {"State_Abbr": "OK", "county_fips_2022": "40001", "voters": 100},
            {"State_Abbr": "MS", "county_fips_2022": "28001", "voters": 100},
        ]
    )
    add_list_maintenance_tables(con)
    con.execute("""
        INSERT INTO state_survey_ratios ("Year", "State_Abbr", confnotc_rate_of_registered)
        VALUES (2024, 'MT', 1.03424796989), (2024, 'OK', 1.0);
        INSERT INTO map_policy_scores VALUES ('MT', 8, 0, 2026), ('OK', 20, 40, 2026), ('MS', -1, 40, 2026);
    """)
    rows = con.sql(f"""
        SELECT "State_Abbr", eavs_confnotc_tot, state_confnotc_rate_of_registered,
               state_confnotc_rate_exceeds_one_flag, map_overall_score, map_overall_score_pct
        FROM ({sql_of("mart_3_list_maintenance_policy")}) ORDER BY 1
    """).fetchall()
    assert rows == [
        ("MS", None, None, None, -1, -0.025),
        ("MT", 104, None, True, 8, None),
        ("OK", None, 1.0, False, 20, 0.5),
    ]


def test_mart3_drops_nonvoting_rate_above_removed_rate():
    """Blanking `remov_tot` on one town must not let `eavs_a12e_nonvoting_removal_rate` exceed `eavs_purge_rate_tot`."""
    import json

    offices = [
        {
            "county_fips_2022": "55001",
            "eavs_row_id": "2024-a",
            "voters": 9500,
            "regist_tot": 9500,
            "remov_tot": 95,
            "remov_novote": 10,
        },
        {
            "county_fips_2022": "55001",
            "eavs_row_id": "2024-b",
            "voters": 500,
            "regist_tot": 500,
            "remov_tot": 300,
            "remov_novote": 300,
            "wrong_answer": "^(remov_tot)$",
        },
    ]
    con = with_counties(offices)
    add_list_maintenance_tables(con)
    con.execute(f"CREATE TABLE mart AS {sql_of('mart_3_list_maintenance_policy')}")
    assert con.sql(
        "SELECT eavs_remov_tot, eavs_remov_novote, eavs_purge_rate_tot, eavs_a12e_nonvoting_removal_rate FROM mart"
    ).fetchall() == [(None, 310.0, pytest.approx(0.01), None)]
    contract = json.loads(
        (answers.HERE / "contracts" / "mart_3_list_maintenance_policy.json").read_text()
    )
    check = next(
        c
        for item in contract["schema"]
        for c in item.get("quality", [])
        if c["id"] == "mart3-a12e-rate-le-purge-rate"
    )
    query = check["query"].replace("${object}", "mart")
    assert con.sql(query).fetchall() == [(0,)]


def test_state_totals_turnout_rate_requires_80pct_paired_voters():
    """Row-marked ballots covering >20% of voters drop turnout_rate while keeping turnout_tot."""
    con = duckdb.connect(config={"threads": 1})
    con.execute("CREATE MACRO regexp_like(a, b) AS regexp_matches(a, b)")
    add_functions(con, "unless", "share", "few_answered", "material_blank")
    con.execute("""
        CREATE TABLE state_rows (
          "Year" BIGINT, "State_Abbr" VARCHAR, county_fips_2022 VARCHAR, voters DOUBLE,
          regist_tot DOUBLE, turnout_tot DOUBLE, regist_actv DOUBLE,
          filed_no_ballots BOOLEAN, filed_no_voters BOOLEAN, wrong_state VARCHAR,
          wrong_state_answer VARCHAR, drenovvpat_use DOUBLE, epb_use DOUBLE);
        INSERT INTO state_rows VALUES
          (2024, 'TX', '48001', 790, 790, 474, 790, false, false, '^other$', NULL, 1, 1),
          (2024, 'TX', '48003', 210, 210, 105, 210, false, false, '^other$', NULL, 1, 1),
          (2022, 'TX', '48001', 800, 800, 480, 800, false, false, '^other$', NULL, 1, 1),
          (2022, 'TX', '48003', 200, 200, 100, 200, false, false, '^other$', NULL, 1, 1);
        CREATE TABLE jurisdictions AS SELECT * FROM state_rows;
        CREATE TABLE state_unmarked_rows AS SELECT * FROM state_rows;
        UPDATE state_unmarked_rows SET turnout_tot = NULL
          WHERE ("Year" = 2024 AND county_fips_2022 = '48003') OR ("Year" = 2022 AND county_fips_2022 = '48003');
        CREATE TABLE state_rates ("Year" BIGINT, "State_Abbr" VARCHAR, cvap_est DOUBLE,
          registration_rate DOUBLE, turnout_rate DOUBLE, turnout_rate_coverage_share DOUBLE,
          turnout_rate_cvap DOUBLE, turnout_rate_cvap_coverage_share DOUBLE, active_registration_rate DOUBLE);
        CREATE TABLE corrections ("Year" BIGINT, "State_Abbr" VARCHAR, level VARCHAR, action VARCHAR, columns VARCHAR, correct_value DOUBLE);
    """)
    con.execute(f"CREATE TABLE state_totals AS {sql_of('state_totals')}")
    rows = {
        r[0]: r[1:]
        for r in con.sql('SELECT "Year", turnout_tot, turnout_rate FROM state_totals').fetchall()
    }
    assert rows[2024] == (579.0, None)
    assert rows[2022] == (580.0, pytest.approx(0.6))


def test_state_swaps_allow_county_total_companions_and_equipment_swaps_stay_uncollapsed() -> None:
    """B2: state_swaps keeps cause='rows' swaps with companion county_total blanks (rejects state_total); M1: equipment-only swaps do not collapse rate rows."""
    from test_wave1b_truthfulness import _base_survey_con

    con = _base_survey_con()
    con.execute("""
        INSERT INTO timeseries (eavs_row_id, "Year", "State_Abbr", "FIPSCode", "Jurisdiction_Name",
          regist_tot, turnout_tot, mail_trans_tot, mail_ret, mail_count, mail_rej_tot) VALUES
          ('2020|RI|4400378400', 2020, 'RI', '4400378400', 'WEST WARWICK', 20000, 15000, 5000, 4000, 3900, 100),
          ('2020|RI|4400977000', 2020, 'RI', '4400977000', 'WESTERLY', 18000, 14000, 4500, 3600, 3500, 100),
          ('2010|IL|17001', 2010, 'IL', '1700100000', 'ADAMS COUNTY', 40000, 25000, NULL, NULL, NULL, NULL),
          ('2010|IL|17003', 2010, 'IL', '1700300000', 'ALEXANDER COUNTY', 6000, 3000, NULL, NULL, NULL, NULL),
          ('2024|CT|0900387000', 2024, 'CT', '0900387000', 'WINDSOR TOWN', 20000, 14000, 3000, 2000, 2000, 50),
          ('2024|CT|0900387070', 2024, 'CT', '0900387070', 'WINDSOR LOCKS', 10000, 7000, 1500, 1200, 1180, 20);
        INSERT INTO eavs_geo_bridge VALUES
          ('2020|RI|4400378400', '4400378400', 'municipality_single_county', false, '44003', '44003'),
          ('2020|RI|4400977000', '4400977000', 'municipality_single_county', false, '44009', '44009'),
          ('2010|IL|17001', '17001', 'county', false, '17001', '17001'),
          ('2010|IL|17003', '17003', 'county', false, '17003', '17003'),
          ('2024|CT|0900387000', '0900387000', 'municipality_single_county', false, '09003', '09110'),
          ('2024|CT|0900387070', '0900387070', 'municipality_single_county', false, '09003', '09110');
        INSERT INTO corrections VALUES
          (2020, 'RI', '4400378400', 'WEST WARWICK', '4400378400', 'row', 'rows', 'blank', 'turnout_tot', NULL, 'RI_2020_BALLOTS_TRADED'),
          (2020, 'RI', '4400977000', 'WESTERLY', '4400977000', 'row', 'rows', 'blank', 'turnout_tot', NULL, 'RI_2020_BALLOTS_TRADED'),
          (2020, 'RI', NULL, NULL, '44003', 'county_total', 'rows', 'blank', 'turnout_tot', NULL, 'RI_2020_BALLOTS_TRADED'),
          (2020, 'RI', NULL, NULL, '44009', 'county_total', 'rows', 'blank', 'turnout_tot', NULL, 'RI_2020_BALLOTS_TRADED'),
          (2010, 'IL', '1700100000', 'ADAMS COUNTY', '17001', 'row', 'rows', 'blank', 'turnout_tot', NULL, 'IL_2010_TRADED_STATE'),
          (2010, 'IL', '1700300000', 'ALEXANDER COUNTY', '17003', 'row', 'rows', 'blank', 'turnout_tot', NULL, 'IL_2010_TRADED_STATE'),
          (2010, 'IL', NULL, NULL, 'IL', 'state_total', 'rows', 'blank', 'turnout_tot', NULL, 'IL_2010_TRADED_STATE'),
          (2024, 'CT', '0900387000', 'WINDSOR TOWN', '0900387000', 'row', 'rows', 'blank', 'scanner_count1;bmd_count1', NULL, 'CT_2024_WINDSOR_MACHINES_TRADED'),
          (2024, 'CT', '0900387070', 'WINDSOR LOCKS', '0900387070', 'row', 'rows', 'blank', 'scanner_count1;bmd_count1', NULL, 'CT_2024_WINDSOR_MACHINES_TRADED');
    """)
    for name in (
        "jurisdictions",
        "state_rows",
        "state_unmarked_rows",
        "state_totals",
        "county_rows",
        "county_unmarked_rows",
        "county_rate_rows",
    ):
        con.execute(f"CREATE TABLE {name} AS {sql_of(name)}")
    j = {
        r[0]: (r[1], r[2])
        for r in con.sql(
            "SELECT eavs_row_id, wrong_state_answer, local_swap_id FROM jurisdictions"
        ).fetchall()
    }
    assert j["2020|RI|4400378400"][0] is None and j["2020|RI|4400977000"][0] is None
    assert j["2010|IL|17001"][0] == "^(turnout_tot)$"
    st = {
        (r[0], r[1]): r[2]
        for r in con.sql('SELECT "State_Abbr", "Year", turnout_tot FROM state_totals').fetchall()
    }
    assert st["RI", 2020] == 29000.0
    assert st["IL", 2010] is None
    assert j["2024|CT|0900387000"][1] is None and j["2024|CT|0900387070"][1] is None
    assert con.sql(
        "SELECT unit_offices, is_unsure FROM county_rate_rows WHERE county_fips_2022 = '09110' AND rate = 'rejected' ORDER BY is_unsure"
    ).fetchall() == [(1, False), (1, True)]
