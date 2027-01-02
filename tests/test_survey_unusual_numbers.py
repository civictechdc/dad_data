"""Tests for survey_unusual_numbers comparisons against an office's other surveys."""

import re

import duckdb
from test_answer_tables import add_functions, duck_sql

import answers


def test_an_unusual_number_is_far_from_the_offices_other_surveys() -> None:
    con = duckdb.connect()
    con.execute("SET integer_division = true")  # as in DocSpec
    add_functions(con, "with_commas", "unless")

    questions = sorted(
        set(re.findall(r"'question': '(\w+)', 'number': \w\.", duck_sql("usable_numbers")))
    )
    questions += sorted(
        set(re.findall(r"'question': '(\w+)', 'number': d\.", duck_sql("state_question_sums")))
        - {*questions}
    )
    columns = ", ".join(
        f"NULL::DOUBLE AS {name}"
        for name in questions
        if name
        not in (
            "regist_tot",
            "regist_actv",
            "turnout_tot",
            "turnout_ed",
            "turnout_mail",
            "turnout_allmail",
            "mail_ret",
            "mail_count",
            "pollplace_ed_tot",
            "precinct_tot",
            "prov_tot",
            "remov_novote",
            "remov_death",
            "remov_convic",
            "reg_updt",
            "reg_dup",
            "confnotc_tot",
            "regtot_dmv",
            "regtot_automatic",
            "regtot_inpers",
        )
    )
    # Twelve offices with 1,000 ballots or a little more in each of seven surveys, except:
    # office 1 gave 50,000 in 2012, office 2 gave 3 in 2014 and is marked as inconsistent,
    # and in 2016 three offices gave ten times as many, so the whole state did something else.
    # In 2018 office 8 got 4 mail ballots back and counted 300, so one of its two answers is off.
    # Office 9 got 4 back too, but has 509 voters by mail. In 2020 it counted 9 of the 609 it got
    # back, and office 10 has voters and no polling places.
    # In 2020 offices 6 and 7 gave no mail voters, but office 6 has them under the question for
    # elections by mail.
    # Offices 1 to 3 are the only ones of their counties, where about 100 people die in a year. In
    # 2010, for which there is no count, office 1 removed 500 dead voters and office 2 removed 390.
    # In 2012 office 3 removed 5.
    # In 2012 every office gave six times as many polling places, so only the whole state stands out.
    # Five offices did the same with provisional ballots, too few to stand for the state, and seven with voters who didn't vote.
    # The state has twice the returned mail ballots of office 1 in 2014 and nearly the same in 2018.
    # In 2014 its count of office 3 is higher too, but there the voters by mail and in person make
    # up all ballots, so the state's file is off.
    # Every office removed 30 convicted voters, but office 12 gave 0 twice and office 11 in the last
    # survey. In 2016 two of the twelve offices gave 0, too many for a slip and too few for the state.
    # Office 4 had a tenth of its precincts and of its convicted voters in 2010. Only the precincts are steady enough to say so.
    # Half of the offices gave no changed forms in 2014, and none gave duplicate ones in 2010 and 2016.
    # In 2020 all gave 0 forms from the motor vehicle office, but as many automatic ones, and 0 forms in person.
    # In 2014 all gave 0 notices, which our tables read as no answer.
    # Half of the active voters vote. In 2008 office 12 gave its ballots as active voters, and office 11 its active voters as ballots. In 2018 every office did, as if voters could register at the polls.
    con.execute(f"""
        CREATE TABLE timeseries AS
        SELECT o || '-' || y AS eavs_row_id, y AS "Year", 'AL' AS "State_Abbr",
          'office ' || o AS "FIPSCode", 'Office ' || o AS "Jurisdiction_Name",
          CASE WHEN (o, y) = (1, 2012) THEN 50000
               WHEN (o, y) = (2, 2014) THEN 3
               WHEN (o, y) = (11, 2008) THEN 2022
               WHEN y = 2016 AND o IN (3, 4, 5) THEN 10000
               ELSE 1000 + o END AS turnout_tot,
          CASE WHEN o IN (6, 7) AND y = 2020 THEN 0 ELSE 500 + o END AS turnout_mail,
          CASE WHEN o = 6 AND y = 2020 THEN 800 END AS turnout_allmail,
          CASE WHEN (o, y) IN ((8, 2018), (9, 2018)) THEN 4
               WHEN (o, y) <> (7, 2020) THEN 600 + o END AS mail_ret,
          CASE (o, y) WHEN (8, 2018) THEN 300 WHEN (9, 2020) THEN 9 WHEN (3, 2014) THEN 503 END AS mail_count,
          1000000 AS regist_tot,
          CASE WHEN (o, y) IN ((1, 2012), (2, 2014)) OR y = 2016 THEN NULL WHEN (o, y) = (12, 2008) OR y = 2018 THEN 1000 + o ELSE 2 * (1000 + o) END::DOUBLE AS regist_actv, CASE WHEN (o, y) = (3, 2014) THEN 500 END AS turnout_ed,
          CASE WHEN o = 10 AND y = 2020 THEN 0 WHEN y = 2012 THEN 6 * (200 + o) ELSE 200 + o END AS pollplace_ed_tot,
          CASE (o, y) WHEN (4, 2010) THEN 4 WHEN (5, 2018) THEN 400 ELSE 40 END AS precinct_tot,
          CASE WHEN o <= 5 THEN CASE WHEN y = 2012 THEN 1200 ELSE 200 END END AS prov_tot,
          CASE WHEN o <= 7 THEN CASE WHEN y = 2012 THEN 1200 ELSE 200 END END AS remov_novote,
          CASE (o, y) WHEN (1, 2010) THEN 500 WHEN (2, 2010) THEN 390 WHEN (3, 2012) THEN 5 END AS remov_death,
          CASE WHEN (o, y) IN ((12, 2010), (12, 2014), (11, 2020), (1, 2016), (2, 2016)) THEN 0 WHEN (o, y) = (4, 2010) THEN 3 ELSE 30 END AS remov_convic,
          CASE WHEN y = 2014 AND o <= 6 THEN 0 ELSE 70 END AS reg_updt,
          CASE WHEN y IN (2010, 2016) THEN 0 ELSE 5000 END AS reg_dup,
          CASE WHEN y = 2020 THEN 0 ELSE 5000 END AS regtot_dmv, CASE WHEN y = 2020 THEN 5000 END AS regtot_automatic,
          CASE WHEN y = 2020 THEN 0 ELSE 5000 END AS regtot_inpers, CASE WHEN y = 2014 THEN 0 ELSE 5000 END AS confnotc_tot,
          {columns}
        FROM range(1, 13) a(o), range(2008, 2022, 2) b(y);
        CREATE TABLE timeseries_details AS SELECT * FROM timeseries;
        CREATE TABLE jurisdictions AS SELECT * REPLACE (nullif(confnotc_tot, 0) AS confnotc_tot), '01001' AS canonical_geo_id, regist_tot AS voters,
          CASE WHEN split_part("FIPSCode", ' ', 2) IN ('1', '2', '3') THEN "FIPSCode" ELSE 'shared' END AS county_fips_2020,
          county_fips_2020 AS county_fips_2022 FROM timeseries;
        CREATE TABLE bridge_county_2020_2022 (county_fips_2020 VARCHAR, county_fips_2022 VARCHAR, voter_share_of_2020_county DOUBLE);
        CREATE TABLE county_deaths AS SELECT 'office ' || o AS county_fips, y AS "Year", 95 + (y - 2008) / 2 * 5 AS deaths
          FROM range(1, 4) a(o), (VALUES (2008), (2009), (2011), (2012)) b(y);
        CREATE TABLE state_mail_ballots AS SELECT *, NULL::DOUBLE AS state_admin_mail_sent,
          NULL::DOUBLE AS state_admin_mail_rejected, 'wa_sos' AS state_admin_mail_source
        FROM (VALUES (2014, 'office 1', 1202, NULL), (2018, 'office 1', 610, NULL), (2014, 'office 3', NULL, 900))
          AS s("Year", county_fips_2022, state_admin_mail_returned, state_admin_mail_accepted);
        CREATE TABLE survey_inconsistent_numbers AS
          SELECT '2-2014' AS eavs_row_id, 'turnout_tot' AS question, 'office' AS level,
            2014 AS "Year", '01001' AS place_id
          UNION ALL SELECT NULL, 'mail_ret', 'state', 2012, 'AL';
        -- Read one by one: a number that the rule finds too, one that it doesn't, and two totals
        -- of the state, of which one is marked as inconsistent.
        CREATE TABLE doubtful_numbers AS SELECT * FROM (VALUES
          ('7-2020', '2020', 'AL', 'turnout_mail', '0', 'Read.'),
          ('11-2010', '2010', 'AL', 'mail_ret', '611', 'Read too.'),
          (NULL, '2010', 'AL', 'mail_ret', '7000', 'A total.'),
          (NULL, '2012', 'AL', 'mail_ret', '7000', 'A marked total.')
        ) AS list(eavs_row_id, "Year", "State_Abbr", question, number, unusual)""")
    # A question that only the details hold is in no other table.
    for column in set(answers.SOURCES["timeseries_details"]["columns"]) - {
        *answers.SOURCES["timeseries"]["columns"]
    }:
        con.execute(f"ALTER TABLE timeseries DROP COLUMN {column}")
        con.execute(f"ALTER TABLE jurisdictions DROP COLUMN {column}")
    for table in (
        "survey_totals",
        "usable_numbers",
        "lone_zeros",
        "rare_zeros",
        "far_numbers",
        "all_usable_numbers",
        "numbers_above_total",
        "odd_numbers",
        "few_active_voters",
        "lists_not_adding_up",
        "state_question_sums",
        "unusual_states",
    ):
        con.execute(f"CREATE TABLE {table} AS {duck_sql(table)}")
    listed = con.sql(f"""
        SELECT number_id, number, usual_number, other_surveys, reason, evidence
        FROM ({duck_sql("survey_unusual_numbers")}) ORDER BY 1""").fetchall()
    forms = [
        row
        for row in listed
        if row[0].endswith(("reg_updt", "reg_dup", "confnotc_tot", "_dmv", "_inpers"))
    ]
    listed = [row for row in listed if row not in forms]
    evidence = "The office's 6 other surveys with a usable number have 1,001."
    precincts = "The office's 6 other surveys with a usable number have 40."
    died = "voters off its list because they died. In the two years before, about"
    washington = "mail ballots that came back. Washington's own ballot reconciliation report has"
    bureau = "people died there, by the Census Bureau's estimates."

    def lone_zero(office: str, first: int, second: int, year: int) -> tuple:
        around = f"The office gave 0, but 30 in {first} and 30 in {second}. In its state, 1 of 12 offices gave 0 in {year}."
        reason = "zero_unlike_other_surveys"
        doubt = "The 0 can be a real count or stand for no answer."
        return (f"office|{office}|remov_convic", 0, None, None, reason, f"{around} {doubt}")

    def doesnt_fit(office: str, usual: int, other: int) -> tuple:
        said = (
            f"The office's 6 other surveys with a usable number have {usual}. "
            f"The office's number for a part of them, which can't be higher, is {other}. "
            "So one of the office's answers is wrong, incomplete or counted in another way."
        )
        return (f"office|{office}-2018|mail_ret", 4, usual, 6, "contradicted_by_own_answers", said)

    assert listed == [
        (
            "office|1-2010|remov_death",
            500,
            None,
            None,
            "far_from_deaths",
            f"The office took 500 {died} 190 {bureau}",
        ),
        ("office|1-2012|turnout_tot", 50000, 1001, 6, "far_from_other_surveys", evidence),
        (
            "office|1-2014|mail_ret",
            601,
            None,
            None,
            "far_from_state_count",
            f"The office reported 601 {washington} 1,202 for the county.",
        ),
        (
            "office|10-2020|pollplace_ed_tot",
            0,
            210,
            6,
            "far_from_other_surveys",
            "The office's 6 other surveys with a usable number have 210 to 1,260.",
        ),
        (
            "office|11-2008|turnout_tot",
            2022,
            None,
            None,
            "active_voters_near_ballots",
            (
                "The office gave the same number, 2,022, for active voters and for ballots cast. "
                "In its 2 other elections for president it was 50. "
                "Its ballots differ more from those elections than its active voters."
            ),
        ),
        ("office|11-2010|mail_ret", 611, None, None, "checked_one_by_one", "Read too."),
        lone_zero("11-2020", 2016, 2018, 2020),
        (
            "office|12-2008|regist_actv",
            1012,
            None,
            None,
            "active_voters_near_ballots",
            (
                "The office gave the same number, 1,012, for active voters and for ballots cast. "
                "In its 2 other elections for president it was 50. "
                "Its active voters differ more from those elections than its ballots."
            ),
        ),
        lone_zero("12-2010", 2008, 2012, 2010),
        lone_zero("12-2014", 2012, 2016, 2014),
        (
            "office|3-2012|remov_death",
            5,
            None,
            None,
            "far_from_deaths",
            f"The office took 5 {died} 205 {bureau}",
        ),
        ("office|4-2010|precinct_tot", 4, 40, 6, "far_from_other_surveys", precincts),
        ("office|5-2018|precinct_tot", 400, 40, 6, "far_from_other_surveys", precincts),
        ("office|7-2020|turnout_mail", 0, 507, 6, "checked_one_by_one", "Read."),
        doesnt_fit("8", 608, 300),
        doesnt_fit("9", 609, 509),
        # Its voters by mail aren't unusual by themselves. Office 8's ballots counted and voters by mail fit each
        # other, so only the ballots that it got back are here.
        (
            "office|9-2018|turnout_mail",
            509,
            None,
            None,
            "contradicted_by_own_answers",
            (
                "The office's number of all mail ballots that came back, which can't be lower, is 4. "
                "So one of the office's answers is wrong, incomplete or counted in another way."
            ),
        ),
        ("state|2010|AL|mail_ret", 7000, None, None, "checked_one_by_one", "A total."),
        (
            "state|2012|AL|pollplace_ed_tot",
            14868,
            None,
            None,
            "state_far_from_other_surveys",
            (
                "The state's offices together gave 14,868, which is 124 for every 100,000 registered voters. In its 6 other surveys "
                "with a usable number above 0 it was 19 to 21. A new law or a new way to count can explain that, and so can a mistake in the whole state."
            ),
        ),
        (
            "state|2012|AL|remov_novote",
            8400,
            None,
            None,
            "state_far_from_other_surveys",
            (
                "The offices with a usable number, which have 58 percent of the state's registered voters, together gave 8,400, "
                "which is 120 for every 100,000 of their registered voters. In its 6 other surveys "
                "with a usable number above 0 it was 20. A new law or a new way to count can explain that, and so can a mistake in the whole state."
            ),
        ),
    ]
    # Statewide 50% zero surge on reg_updt in 2014 must NOT flag 6 individual offices as lone_zeros (M2).
    offices = {row[0].split("|")[1]: row[5] for row in forms if row[0].startswith("office")}
    assert offices == {}
    states = [row for row in forms if row[0].startswith("state")]
    assert [row[0] for row in states] == [
        "state|2010|AL|reg_dup",
        "state|2016|AL|reg_dup",
        "state|2020|AL|regtot_inpers",
    ]
    assert states[1][5].startswith(
        "The state's offices together gave 0. In its 5 other surveys with a usable number above 0 it was 500 "
        "for every 100,000 registered voters, with 500 in 2014 and 500 in 2018."
    )


def test_a_lone_office_is_not_compared_with_its_state() -> None:
    con = duckdb.connect()
    add_functions(con, "with_commas")
    con.execute("""
        CREATE TABLE usable_numbers AS
        SELECT state || o || y AS eavs_row_id, 'reg_dup' AS question, y AS "Year", state AS "State_Abbr", o AS office_code,
          'place' AS place_id, 'office' AS place_name, CASE WHEN o = 1 AND y = 2014 THEN 0.0 ELSE 70.0 END AS number,
          NULL::DOUBLE AS turnout_allmail
        FROM (VALUES ('DC', 1), ('RI', 4)) s(state, offices), range(1, 5) a(o), range(2012, 2018, 2) b(y)
        WHERE o <= offices""")
    found = dict(
        con.sql(f'SELECT "State_Abbr", evidence FROM ({duck_sql("lone_zeros")})').fetchall()
    )
    numbers = "The office gave 0, but 70 in 2012 and 70 in 2016. "
    unsure = "The 0 can be a real count or stand for no answer."
    assert found == {
        "DC": numbers + unsure,
        "RI": f"{numbers}In its state, 1 of 4 offices gave 0 in 2014, 0 of 4 in 2012 and 0 of 4 in 2016. {unsure}",
    }


def test_2010_deaths_fallback_and_2012_catchup_caveat_without_2010_row() -> None:
    """When county_deaths omits Year=2010 (as sources/county_deaths.json does), 2010 synthesizes
    2008+2009 (zero 2011/2012 look-ahead) so both 2010 far_from_deaths and 2012 catch-up caveats work."""
    con = duckdb.connect()
    add_functions(con, "with_commas")
    ts_cols = [
        c
        for c, spec in answers.SOURCES["timeseries"]["columns"].items()
        if (spec if isinstance(spec, str) else spec["rule"]) == "number"
        and c not in ("remov_death", "remov_tot")
    ]
    det_cols = [
        c
        for c, spec in answers.SOURCES["timeseries_details"]["columns"].items()
        if (spec if isinstance(spec, str) else spec["rule"]) == "number"
    ]
    extra_j = ", ".join(f"NULL::DOUBLE AS {c}" for c in ts_cols)
    extra_d = ", ".join(f"NULL::DOUBLE AS {c}" for c in det_cols)
    con.execute(f"""
        CREATE TABLE bridge_county_2020_2022 (
            county_fips_2020 VARCHAR, county_fips_2022 VARCHAR, voter_share_of_2020_county DOUBLE
        );
        CREATE TABLE county_deaths AS
        SELECT * FROM (VALUES
            ('01001', 2008, 100.0), ('01001', 2009, 110.0),
            ('01001', 2011, 900.0), ('01001', 2012, 120.0),
            ('01003', 2008, 100.0), ('01003', 2009, 100.0),
            ('01003', 2011, 100.0), ('01003', 2012, 100.0)
        ) d(county_fips, "Year", deaths);
        CREATE TABLE timeseries AS
        SELECT * FROM (VALUES
            ('a-2010', 2010, 'AL', '0100100000', 'Alpha County'),
            ('b-2010', 2010, 'AL', '0100300000', 'Beta County'),
            ('b-2012', 2012, 'AL', '0100300000', 'Beta County')
        ) t(eavs_row_id, "Year", "State_Abbr", "FIPSCode", "Jurisdiction_Name");
        CREATE TABLE jurisdictions AS
        SELECT j.*, {extra_j}
        FROM (VALUES
            ('a-2010', 2010, 'AL', '01001', '01001', 500.0, 500.0, 5000.0),
            ('b-2010', 2010, 'AL', '01003', '01003', 50.0, 50.0, 5000.0),
            ('b-2012', 2012, 'AL', '01003', '01003', 500.0, 500.0, 5000.0)
        ) j(eavs_row_id, "Year", "State_Abbr", canonical_geo_id, county_fips_2022,
            remov_death, remov_tot, voters);
        CREATE TABLE timeseries_details AS
        SELECT eavs_row_id, {extra_d} FROM timeseries;
        CREATE TABLE state_mail_ballots (
            "Year" BIGINT, county_fips_2022 VARCHAR, state_admin_mail_sent DOUBLE,
            state_admin_mail_returned DOUBLE, state_admin_mail_accepted DOUBLE,
            state_admin_mail_rejected DOUBLE, state_admin_mail_source VARCHAR
        );
        CREATE TABLE survey_inconsistent_numbers (
            eavs_row_id VARCHAR, question VARCHAR, level VARCHAR, "Year" BIGINT, place_id VARCHAR
        );
        CREATE TABLE doubtful_numbers (
            eavs_row_id VARCHAR, "Year" BIGINT, "State_Abbr" VARCHAR, question VARCHAR,
            number DOUBLE, unusual VARCHAR
        );
        CREATE TABLE odd_numbers (
            eavs_row_id VARCHAR, question VARCHAR, "Year" BIGINT, "State_Abbr" VARCHAR,
            place_id VARCHAR, place_name VARCHAR, number DOUBLE, usual_number DOUBLE,
            lowest_other DOUBLE, highest_other DOUBLE, other_surveys BIGINT,
            reason VARCHAR, evidence VARCHAR
        );
        CREATE TABLE few_active_voters (
            eavs_row_id VARCHAR, question VARCHAR, "Year" BIGINT, "State_Abbr" VARCHAR,
            place_id VARCHAR, place_name VARCHAR, number DOUBLE, evidence VARCHAR
        );
        CREATE TABLE lists_not_adding_up (
            eavs_row_id VARCHAR, question VARCHAR, "Year" BIGINT, "State_Abbr" VARCHAR,
            place_id VARCHAR, place_name VARCHAR, number DOUBLE, evidence VARCHAR
        );
        CREATE TABLE unusual_states (
            question VARCHAR, "Year" BIGINT, "State_Abbr" VARCHAR, number DOUBLE,
            evidence VARCHAR
        );
        CREATE TABLE survey_totals AS {duck_sql("survey_totals")};
    """)
    rows = dict(
        con.sql(
            f"SELECT number_id, evidence FROM ({duck_sql('survey_unusual_numbers')}) ORDER BY 1"
        ).fetchall()
    )
    # 01001 in 2010 MUST sum 2008 (100) + 2009 (110) = 210, ignoring 2011 (900) completely!
    assert "office|a-2010|remov_death" in rows
    assert "about 210 people died there" in rows["office|a-2010|remov_death"]
    # 01003 in 2012 had 50 removals in 2010 (< 40% of 200 deaths), so catch-up purge caveat MUST fire!
    assert "office|b-2012|remov_death" in rows
    assert "catch-up purge" in rows["office|b-2012|remov_death"]
