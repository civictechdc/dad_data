"""Mistakes planted in a made-up state: each check of odd survey numbers finds its own, and nothing else."""

import csv
import json

import duckdb
import pytest
from test_survey_rules import HERE, wrong_rows

# How many of each an office has for every 1,000 registered voters. Nobody rejected a ballot for a death
# or a missing ballot, and those zeros are answers too.
SHARES = {
    "regist_tot": 1000,
    "turnout_tot": 600,
    "turnout_ed": 398,
    "turnout_ev": 90,
    "turnout_mail": 110,
    "reg_tot": 200,
    "reg_valid": 80,
    "regnew_dmv": 45,
    "regnew_mail": 35,
    "reg_dup": 20,
    "mail_trans_tot": 130,
    "mail_ret": 120,
    "mail_count": 110,
    "mail_rej_tot": 6,
    "mail_rej_late": 4,
    "mail_rej_death": 0,
    "mail_rej_missballot": 0,
    "confnotc_tot": 90,
    "confnotc_unret": 50,
    "trans_tot": 3,
    "retrn_tot": 2.5,
    "count_tot": 2,
    "turnout_uocava": 2,
    "pollplace_ed_tot": 0.5,
    "remov_tot": 70,
    "remov_death": 15,
    "remov_moved": 30,
    "remov_novote": 20,
}
CHECKS = (
    "survey_odd_offices",
    "survey_odd_states",
    "survey_same_order",
    "survey_moved_lists",
    "survey_proven_totals",
    "survey_own_sums",
    "survey_filed_again",
    "survey_repeated_answers",
    "survey_repeated_large_numbers",
    "survey_traded_answers",
    "survey_broken_lists",
    "survey_low_parts",
    "survey_ruled_out_zeros",
    "survey_missing_rejections",
    "survey_confirmed_numbers",
)
IN_2016 = """"Year" = 2016 AND question"""
OFFICE = f"""place = 30 AND {IN_2016}"""


def state(change: str = "SELECT 1", mark: str = "SELECT 1") -> duckdb.DuckDBPyConnection:
    """Forty offices in eight surveys, after `change`, with the correction or answer in `mark`."""
    con = duckdb.connect()
    con.execute("CREATE MACRO regexp_like(text, pattern) AS regexp_matches(text, pattern)")
    con.execute(f"""
        CREATE TABLE filed AS
          SELECT place, survey_year AS "Year", question,
            concat_ws('|', survey_year, 'AL', lpad(CAST(place AS VARCHAR), 5, '0'), 'OFFICE ' || place, '1') AS eavs_row_id,
            round(exp(11 + place * place * 7 % 41 / 10.0) * share / 1000 * (1 + (place * 13 + survey_year) % 17 / 240.0)) AS number
          FROM range(40) AS list (place),
            (SELECT unnest([2008, 2010, 2012, 2014, 2016, 2018, 2020, 2022]) AS survey_year),
            (SELECT unnest({list(SHARES)}) AS question, unnest({list(SHARES.values())}) AS share);
        CREATE TABLE survey_numbers AS SELECT * FROM filed;
        CREATE TABLE survey_corrections (
          level VARCHAR, survey_row VARCHAR, wrong_columns VARCHAR, erratum_id VARCHAR DEFAULT 'AL_2016_TOTAL_DOES_NOT_FIT_ITS_PARTS',
          "State_Abbr" VARCHAR DEFAULT 'AL', "Year" BIGINT DEFAULT 2016);
        CREATE TABLE survey_answers (rule VARCHAR, "State_Abbr" VARCHAR, place_id VARCHAR, years VARCHAR);
        CREATE TABLE survey_place_codes AS SELECT DISTINCT eavs_row_id, '01001' AS place_id FROM filed;
        CREATE TABLE survey_lists AS SELECT * FROM read_csv('{HERE / "survey_lists.csv"}');
        CREATE TABLE survey_zero_pairs AS SELECT * FROM read_csv('{HERE / "survey_zero_pairs.csv"}');
        CREATE TABLE survey_limits AS SELECT * FROM read_csv('{HERE / "survey_limits.csv"}');
        {change};
        {mark};
        CREATE TABLE survey_changed_values AS
          SELECT eavs_row_id, question, filed.number AS filed_number, survey_numbers.number, 'other_row' AS reason
          FROM survey_numbers JOIN filed USING (eavs_row_id, question) WHERE filed.number <> survey_numbers.number""")
    for table in (
        "survey_usual_numbers",
        "survey_unmarked_numbers",
        "survey_ways_of_voting",
        *CHECKS,
    ):
        con.execute(f"CREATE TABLE {table} AS {(HERE / f'{table}.sql').read_text()}")
    return con


def found(con: duckdb.DuckDBPyConnection, check: str) -> set[tuple]:
    """What the check says is wrong: the reading or question, and for one office also the question."""
    columns = {
        "survey_odd_offices": slice(3, 5),
        "survey_odd_states": slice(2, 4),
        "survey_filed_again": slice(0, 1),
        "survey_repeated_answers": slice(2, 4),
        "survey_repeated_large_numbers": slice(2, 4),
        "survey_traded_answers": slice(0, 2),
        "survey_broken_lists": slice(2, 4),
        "survey_low_parts": slice(1, 2),
        "survey_ruled_out_zeros": slice(1, 4),
        "survey_missing_rejections": slice(1, 4),
        "survey_confirmed_numbers": slice(1, 2),
    }
    return {row[columns.get(check, slice(2, 3))] for row in wrong_rows(con, check)}


def mark_on(questions: str) -> str:
    """Marks what office 30 answered to these questions in 2016."""
    return f"INSERT INTO survey_corrections (level, survey_row, wrong_columns) VALUES ('row', '2016|AL|00030|OFFICE 30', '^({questions})$')"


def test_a_state_without_mistakes_passes():
    con = state()
    assert [wrong_rows(con, check) for check in CHECKS] == [[]] * len(CHECKS)


def other_office(where: str, other: str) -> str:
    return f"""UPDATE survey_numbers SET number = filed.number FROM filed
      WHERE filed.question = survey_numbers.question AND filed."Year" = survey_numbers."Year"
        AND survey_numbers."Year" = 2016 AND survey_numbers.{where} AND filed.place = {other}"""


@pytest.mark.parametrize(
    ("mistake", "check", "wrong"),
    [
        (f"UPDATE survey_numbers SET number = 0 WHERE {OFFICE} = 'mail_ret'", 0, ("far_below_usual", "mail_ret")),
        (f"UPDATE survey_numbers SET number = 0 WHERE {OFFICE} = 'remov_tot'", 0, ("total_below_a_part", "remov_tot")),
        # Nobody removed for any reason, so no part gives the total away.
        (f"UPDATE survey_numbers SET number = 0 WHERE {OFFICE} LIKE 'remov_%'", 0, ("nobody_removed", "remov_tot")),
        # A total that is too small, but not 0.
        (f"UPDATE survey_numbers SET number = number / 9 WHERE {OFFICE} = 'confnotc_tot'", 0, ("total_below_a_part", "confnotc_tot")),
        (f"UPDATE survey_numbers SET number = number * 700 WHERE {OFFICE} = 'pollplace_ed_tot'", 0, ("voters_as_places", "pollplace_ed_tot")),
        (f"UPDATE survey_numbers SET number = number * 55 WHERE {OFFICE} = 'turnout_uocava'", 0, ("not_overseas_voters", "turnout_uocava")),
        (f"UPDATE survey_numbers SET number = (SELECT number FROM filed WHERE {OFFICE} = 'mail_ret') WHERE {OFFICE} = 'count_tot'", 0, ("mail_ballots_as_overseas", "count_tot")),
        (f"UPDATE survey_numbers SET number = number * 30 WHERE {OFFICE} = 'confnotc_tot'", 0, ("more_than_the_voters", "confnotc_tot")),
        (f"UPDATE survey_numbers SET number = number * 60 WHERE {OFFICE} = 'reg_dup'", 0, ("more_than_the_voters", "reg_dup")),
        (f"UPDATE survey_numbers SET number = number / 1000 WHERE {IN_2016} = 'mail_ret'", 1, ("in_thousands", "mail_ret")),
        (f"UPDATE survey_numbers SET number = number + 0.5 WHERE {OFFICE} = 'mail_ret'", 0, ("a_fraction", "mail_ret")),
        (f"UPDATE survey_numbers SET number = (SELECT number FROM filed WHERE {OFFICE} = 'remov_tot') WHERE {OFFICE} = 'remov_novote'", 0, ("part_is_the_total", "remov_novote")),
        (f"UPDATE survey_numbers SET number = (SELECT number FROM filed WHERE {OFFICE} = 'reg_valid') WHERE {OFFICE} = 'regnew_mail'", 0, ("part_is_the_total", "regnew_mail")),
        # The other parts are few, so together they are hardly more than the total.
        (
            f"""UPDATE survey_numbers SET number = number / 10 WHERE {OFFICE} IN ('remov_death', 'remov_moved');
              UPDATE survey_numbers SET number = (SELECT number FROM filed WHERE {OFFICE} = 'remov_tot') WHERE {OFFICE} = 'remov_novote'""",
            0,
            ("part_is_the_total", "remov_novote"),
        ),
        # Everyone voted on Election Day, although the office counted mail ballots.
        (
            f"""DELETE FROM survey_numbers WHERE {OFFICE} IN ('turnout_ev', 'turnout_mail', 'turnout_uocava');
              UPDATE survey_numbers SET number = (SELECT number FROM filed WHERE {OFFICE} = 'turnout_tot') WHERE {OFFICE} = 'turnout_ed'""",
            0,
            ("everyone_on_election_day", "turnout_ed"),
        ),
        # Hundreds of machines for a few voters each.
        (
            f"""INSERT INTO survey_numbers SELECT place, "Year", 'bmd_count1', eavs_row_id, 20 FROM filed WHERE question = 'mail_ret' AND place <= 30;
              UPDATE survey_numbers SET number = 50000 WHERE {OFFICE} = 'bmd_count1'""",
            0,
            ("too_many_machines", "bmd_count1"),
        ),
        # The code for a skipped question without its minus.
        (
            """INSERT INTO survey_numbers SELECT place, "Year", 'epb_count1', eavs_row_id, CASE WHEN "Year" = 2018 AND place <= 6 THEN 77 ELSE place END
              FROM filed WHERE question = 'mail_ret'""",
            0,
            ("code_as_number", "epb_count1"),
        ),
        # More voters with a provisional ballot than such ballots.
        (
            f"""INSERT INTO survey_numbers SELECT place, "Year", 'prov_tot', eavs_row_id, 5 FROM filed WHERE {OFFICE} = 'mail_ret';
              INSERT INTO survey_numbers SELECT place, "Year", 'turnout_prov', eavs_row_id, 604 FROM filed WHERE {OFFICE} = 'mail_ret'""",
            0,
            ("above_its_limit", "turnout_prov"),
        ),
        (f"UPDATE survey_numbers SET number = number * 4 WHERE {OFFICE} = 'regnew_dmv'", 0, ("total_below_a_part", "reg_valid")),
        # More new voters from the motor vehicle offices than forms of any kind from there.
        (
            f"""INSERT INTO survey_numbers SELECT place, "Year", 'regtot_dmv', eavs_row_id, 1 FROM filed WHERE {OFFICE} = 'mail_ret'""",
            0,
            ("total_below_a_part", "regtot_dmv"),
        ),
        # Early voters are missing from the sum of all ways, and so are the voters by mail.
        (f"UPDATE survey_numbers SET number = 0 WHERE {OFFICE} = 'turnout_ev'", 0, ("voters_left_over", "turnout_ev")),
        (f"UPDATE survey_numbers SET number = 3 WHERE {OFFICE} = 'turnout_mail'", 0, ("voters_left_over", "turnout_mail")),
        # More voters by mail than ballots that came back, in one office and in the whole state.
        (f"UPDATE survey_numbers SET number = number * 2 WHERE {OFFICE} = 'turnout_mail'", 0, ("above_its_limit", "turnout_mail")),
        (f"UPDATE survey_numbers SET number = number * 1.2 WHERE {IN_2016} = 'mail_count'", 1, ("above_its_limit", "mail_count_and_mail_ret")),
        # Each number alone fits, but the counted and the rejected ballots together are more than came back.
        (f"UPDATE survey_numbers SET number = number * 6 WHERE {OFFICE} = 'mail_rej_tot'", 0, ("above_its_limit", "mail_rej_tot")),
        (
            f"""INSERT INTO survey_numbers SELECT place, "Year", 'prov_rej', eavs_row_id, 5 FROM filed WHERE {OFFICE} = 'mail_ret';
              INSERT INTO survey_numbers SELECT place, "Year", 'prov_rej_notreginstate', eavs_row_id, 60 FROM filed WHERE {OFFICE} = 'mail_ret'""",
            0,
            ("total_below_a_part", "prov_rej"),
        ),
        # Two places without a code of their own are told apart by their names.
        (
            f"""UPDATE survey_numbers SET number = 0 WHERE {OFFICE} = 'mail_ret';
              UPDATE survey_numbers SET eavs_row_id = regexp_replace(eavs_row_id, '[|]000(30|31)[|]', '|NA|') WHERE place IN (30, 31)""",
            0,
            ("far_below_usual", "mail_ret"),
        ),
        (
            """UPDATE survey_numbers SET number = back.number FROM filed back
              WHERE survey_numbers."Year" = 2016 AND survey_numbers.question = 'mail_trans_tot' AND back.question = 'mail_ret' AND back.eavs_row_id = survey_numbers.eavs_row_id;
              INSERT INTO survey_numbers SELECT place, "Year", 'mail_unret', eavs_row_id, 1 + place FROM filed WHERE question = 'mail_ret'""",
            1,
            ("sent_without_unreturned", "mail_trans_tot"),
        ),
        # The state gives the ballots sent out as its military and overseas voters, which no other state does.
        (
            """UPDATE survey_numbers SET number = sent.number FROM filed sent
              WHERE survey_numbers."Year" = 2016 AND survey_numbers.question = 'turnout_uocava' AND sent.question = 'trans_tot' AND sent.eavs_row_id = survey_numbers.eavs_row_id;
              INSERT INTO survey_numbers SELECT place + 100, "Year", question, replace(eavs_row_id, '|AL|', '|GA|'), number FROM filed""",
            1,
            ("same_as_another_question", "trans_tot_and_turnout_uocava"),
        ),
        # The state's rejected ballots hold everything that was sent and not counted.
        (
            """UPDATE survey_numbers SET number = sent.number - counted.number FROM filed sent, filed counted
              WHERE survey_numbers."Year" = 2016 AND survey_numbers.question = 'mail_rej_tot' AND sent.question = 'mail_trans_tot' AND counted.question = 'mail_count'
                AND sent.eavs_row_id = survey_numbers.eavs_row_id AND counted.eavs_row_id = survey_numbers.eavs_row_id""",
            1,
            ("rejected_include_others", "mail_rej_tot"),
        ),
        # The voters by mail are filed a second time as voters in an election by mail alone.
        (
            f"""UPDATE survey_numbers SET number = (SELECT number FROM filed WHERE {OFFICE} = 'turnout_tot') - 2 * (SELECT number FROM filed WHERE {OFFICE} = 'turnout_mail') WHERE {OFFICE} = 'turnout_ed';
              UPDATE survey_numbers SET number = (SELECT number FROM filed WHERE {OFFICE} = 'turnout_mail') WHERE {OFFICE} = 'turnout_ev';
              INSERT INTO survey_numbers SELECT place, "Year", 'turnout_allmail', eavs_row_id, number FROM filed WHERE {OFFICE} = 'turnout_mail'""",
            0,
            ("voters_twice", "turnout_allmail"),
        ),
        ("""DELETE FROM survey_numbers WHERE "Year" = 2016 AND number = 0""", 1, ("zeros_left_out", "all")),
        (
            """UPDATE survey_numbers SET number = filed.number FROM filed
              WHERE filed.question = survey_numbers.question AND filed.place = survey_numbers.place
                AND survey_numbers."Year" = 2016 AND filed."Year" = 2014 AND filed.question LIKE 'remov_%' AND filed.place < 5""",
            1,
            ("filed_again", "remov"),
        ),
        (
            """UPDATE survey_numbers SET number = filed.number FROM filed
              WHERE filed.question = survey_numbers.question AND filed.place = survey_numbers.place
                AND survey_numbers."Year" = 2016 AND filed."Year" = 2014 AND filed.question = 'turnout_uocava'""",
            1,
            ("overseas_voters_of_another_year", "turnout_uocava"),
        ),
        # A list in reversed order. Moving it that way ourselves is a mistake too.
        (other_office("question = 'mail_ret'", "39 - survey_numbers.place"), 2, ("mail_ret",)),
        (other_office("question = 'mail_ret'", "39 - survey_numbers.place"), 3, ("mail_ret",)),
    ],
)  # fmt: skip
def test_each_planted_mistake_is_found(mistake, check, wrong):
    assert wrong in found(state(mistake), CHECKS[check])


def fixed_shares(con: duckdb.DuckDBPyConnection) -> set[tuple]:
    """The pairs of answers that are the same share of each other in nearly every office."""
    con.execute(
        f"CREATE TABLE survey_fixed_shares AS {(HERE / 'survey_fixed_shares.sql').read_text()}"
    )
    return {row[:2] for row in wrong_rows(con, "survey_fixed_shares")}


@pytest.mark.parametrize(
    ("offices", "reason", "wrong"),
    [
        ("place >= 0", None, {("reg_valid", "reg_tot")}),
        # A few offices counted.
        ("place > 2", None, {("reg_valid", "reg_tot")}),
        ("place > 20", None, set()),
        ("place >= 0", "fixed_share.reg_valid.reg_tot", set()),
    ],
)
def test_an_answer_that_is_a_fixed_share_of_another_was_not_counted(offices, reason, wrong):
    # The made-up state has the same shares everywhere, so each number first gets its own chance.
    con = state(f"""UPDATE survey_numbers SET number = round(number * (1 + hash(eavs_row_id || question) % 1000 / 2000));
        UPDATE survey_numbers SET number = round(0.34 * forms.number) FROM (SELECT * FROM survey_numbers WHERE question = 'reg_tot') AS forms
          WHERE forms.eavs_row_id = survey_numbers.eavs_row_id AND survey_numbers.question = 'reg_valid' AND survey_numbers.{IN_2016.split(" AND")[0]} AND survey_numbers.{offices}""")
    if reason:
        con.execute(f"INSERT INTO survey_answers VALUES ('{reason}', 'AL', 'all', '2016')")
    assert fixed_shares(con) == wrong


def test_two_parts_of_a_list_may_not_be_the_same_everywhere():
    # In 2016 each emailed ballot is filed a second time as sent in another way.
    con = state("""UPDATE survey_numbers SET number = round(number * (1 + hash(eavs_row_id || question) % 1000 / 2000));
        INSERT INTO survey_numbers SELECT place, "Year", unnest(['trans_email_tot', 'trans_oth_tot']), eavs_row_id,
          unnest([number, CASE "Year" WHEN 2016 THEN number ELSE number + 1 + place % 3 END]) FROM filed WHERE question = 'reg_dup'""")
    assert fixed_shares(con) == {("trans_email_tot", "trans_oth_tot")}


def test_a_number_marked_as_wrong_is_not_found_again():
    mistake = f"UPDATE survey_numbers SET number = 0 WHERE {OFFICE} = 'remov_tot'"
    mark = "INSERT INTO survey_corrections (level, survey_row, wrong_columns) VALUES ('row', '2016|AL|00030|OFFICE 30', '^(remov_tot)$')"
    assert found(state(mistake, mark), "survey_odd_offices") == set()


@pytest.mark.parametrize(
    ("marked", "reason", "wrong"),
    [
        ("mail_count", None, {("mail_count",)}),
        ("mail_count", "confirmed_number.mail_count", set()),
        ("mail_count|turnout_mail", None, set()),
    ],
)
def test_a_correction_may_not_mark_a_number_that_another_section_confirms(marked, reason, wrong):
    agree = f"UPDATE survey_numbers SET number = (SELECT number FROM filed WHERE {OFFICE} = 'mail_count') WHERE {OFFICE} = 'turnout_mail'"
    mark = f"INSERT INTO survey_corrections (level, survey_row, wrong_columns) VALUES ('row', '2016|AL|00030|OFFICE 30', '^({marked})$')"
    if reason:
        mark += f"; INSERT INTO survey_answers VALUES ('{reason}', 'AL', '01001', '2016')"
    assert found(state(agree, mark), "survey_confirmed_numbers") == wrong


@pytest.mark.parametrize(("year", "still_wrong"), [("2014", True), ("2016", False)])
def test_a_written_reason_counts_only_for_its_own_year(year, still_wrong):
    mistake = f"UPDATE survey_numbers SET number = 0 WHERE {OFFICE} = 'remov_tot'"
    mark = f"INSERT INTO survey_answers VALUES ('number_can_be_right.remov_tot', 'AL', '01001', '{year}')"
    assert bool(found(state(mistake, mark), "survey_odd_offices")) == still_wrong


@pytest.mark.parametrize(
    ("marked", "wrong"), [("mail_rej_tot", {("mail_rej_tot",)}), ("mail_rej_late", set())]
)
def test_the_part_is_marked_and_not_a_total_that_other_answers_prove(marked, wrong):
    # What came back less what was counted is the total, so the larger number of late ballots is the mistake.
    mistake = f"""UPDATE survey_numbers SET number = number * 40 WHERE {OFFICE} = 'mail_rej_late';
        UPDATE survey_numbers SET number = (
          SELECT sum(CASE question WHEN 'mail_ret' THEN number ELSE -number END) FROM filed
          WHERE {OFFICE} IN ('mail_ret', 'mail_count')
        ) WHERE {OFFICE} = 'mail_rej_tot'"""
    mark = f"INSERT INTO survey_corrections (level, survey_row, wrong_columns) VALUES ('row', '2016|AL|00030|OFFICE 30', '^({marked})$')"
    assert found(state(mistake, mark), "survey_proven_totals") == wrong


def test_a_fitting_sum_proves_nothing_against_all_other_years():
    # The total of 1 fits what was counted, but the late ballots alone are as many as in any other year.
    mistake = f"""UPDATE survey_numbers SET number = 1 WHERE {OFFICE} = 'mail_rej_tot';
        UPDATE survey_numbers SET number = (SELECT number - 1 FROM filed WHERE {OFFICE} = 'mail_ret') WHERE {OFFICE} = 'mail_count'"""
    mark = "INSERT INTO survey_corrections (level, survey_row, wrong_columns) VALUES ('row', '2016|AL|00030|OFFICE 30', '^(mail_rej_tot)$')"
    con = state(mistake, mark)
    assert found(con, "survey_proven_totals") == set()
    seen = con.sql("SELECT is_marked, other_years_disagree FROM survey_proven_totals").fetchall()
    assert (True, True) in seen


ADD_REMOVALS = """INSERT INTO survey_numbers SELECT place, "Year", 'remov_oth1', eavs_row_id, sum(CASE question WHEN 'remov_tot' THEN number ELSE -number END)
  FROM filed WHERE question IN ('remov_tot', 'remov_death', 'remov_moved', 'remov_novote') GROUP BY place, "Year", eavs_row_id"""
ADD_ACTIVE = """INSERT INTO survey_numbers SELECT place, "Year", 'regist_actv', eavs_row_id, round(number * 0.8) FROM filed WHERE question = 'regist_tot';
  INSERT INTO survey_numbers SELECT place, "Year", 'regist_inctv', eavs_row_id, number - round(number * 0.8) FROM filed WHERE question = 'regist_tot'"""


@pytest.mark.parametrize(
    ("mistake", "right", "mistaken", "question"),
    [
        # One reason too many: the others give exactly the total.
        (f"""{ADD_REMOVALS}; INSERT INTO survey_numbers SELECT place, "Year", 'remov_oth2', eavs_row_id, number FROM filed WHERE {OFFICE} = 'remov_death'""", "remov_tot", "remov_oth2", "remov_tot"),
        # Every voter counted twice in the total.
        (f"{ADD_REMOVALS}; UPDATE survey_numbers SET number = 2 * number WHERE {OFFICE} = 'remov_tot'", "remov_death", "remov_tot", "remov_tot"),
        # The active voters hold the inactive ones too.
        (f"{ADD_ACTIVE}; UPDATE survey_numbers SET number = (SELECT number FROM filed WHERE {OFFICE} = 'regist_tot') WHERE {OFFICE} = 'regist_actv'", "regist_tot", "regist_actv", "regist_tot"),
    ],
)  # fmt: skip
def test_a_mark_may_not_name_the_number_that_is_proven_right(mistake, right, mistaken, question):
    marks = "INSERT INTO survey_corrections (level, survey_row, wrong_columns) VALUES ('row', '2016|AL|00030|OFFICE 30', '^({})$')"
    assert found(state(mistake, marks.format(right)), "survey_proven_totals") == {(question,)}
    assert found(state(mistake, marks.format(mistaken)), "survey_proven_totals") == set()


def test_a_mark_may_not_name_a_total_that_one_full_list_proves():
    # The forms by kind give exactly the total, and the forms by source are too many.
    mistake = f"""DELETE FROM survey_numbers WHERE question LIKE 'reg\\_%' ESCAPE '\\' OR question LIKE 'regtot%';
      INSERT INTO survey_numbers SELECT place, "Year", unnest(['reg_tot', 'reg_valid', 'reg_dup', 'reg_injurischng', 'regtot_mail', 'regtot_dmv']), eavs_row_id,
        unnest([600, 300, 100, 200, 500, 450]) FROM filed WHERE {OFFICE} = 'regist_tot'"""
    marks = """INSERT INTO survey_corrections (level, survey_row, wrong_columns, erratum_id)
      VALUES ('row', '2016|AL|00030|OFFICE 30', '^({})$', 'AL_2016_SOURCES_DO_NOT_FIT_ALL_FORMS')"""
    marked = marks.format("reg_tot|regtot_mail")
    assert found(state(mistake, marked), "survey_proven_totals") == {("reg_tot",)}
    assert found(state(mistake, marks.format("regtot_mail")), "survey_proven_totals") == set()
    # Without changes of address, the total can leave those out. A list that is marked as a whole proves nothing.
    no_changes = mistake.replace("reg_injurischng", "reg_rej")
    assert found(state(no_changes, marked), "survey_proven_totals") == set()
    all_kinds = marks.format("reg_tot|reg_valid|reg_dup|reg_injurischng")
    assert found(state(mistake, all_kinds), "survey_proven_totals") == set()


def test_a_mark_on_a_zero_may_not_name_a_number_with_its_own_list():
    # No ballot was rejected, but two came late, and both are given by kind of voter too.
    mistake = f"""INSERT INTO survey_numbers SELECT place, "Year", unnest(['rej_tot', 'rej_late_tot', 'rej_late_us', 'rej_late_oc']), eavs_row_id,
        unnest([0, 2, 1, 1]) FROM filed WHERE {OFFICE} = 'regist_tot'"""
    marks = """INSERT INTO survey_corrections (level, survey_row, wrong_columns, erratum_id)
      VALUES ('row', '2016|AL|00030|OFFICE 30', '^({})$', 'AL_2016_ZEROS_IN_A_LIST')"""
    both = marks.format("rej_tot|rej_late_tot")
    assert found(state(mistake, both), "survey_proven_totals") == {("rej_late_tot",)}
    assert found(state(mistake, marks.format("rej_tot")), "survey_proven_totals") == set()
    no_split = mistake.replace("[0, 2, 1, 1]", "[0, 2, 0, 1]")
    assert found(state(no_split, both), "survey_proven_totals") == set()


@pytest.mark.parametrize(("year", "states_like_it"), [("2016", 0), ("all", 3)])
def test_one_question_under_another_counts_only_where_it_is_rare(year, states_like_it):
    # Duplicate forms are the voters who died. In a question pair that is often equal, that is how states count.
    years = "2016" if year == "2016" else 'filed."Year"'
    mistake = f"""UPDATE survey_numbers SET number = filed.number FROM filed
      WHERE survey_numbers.question = 'reg_dup' AND filed.question = 'remov_death' AND filed.eavs_row_id = survey_numbers.eavs_row_id AND survey_numbers."Year" = {years};
      INSERT INTO survey_numbers SELECT place + 100, "Year", question, replace(eavs_row_id, '|AL|', '|GA|'), CASE question WHEN 'reg_dup' THEN number + 1 ELSE number END FROM filed"""
    wrong = ("same_as_another_question", "reg_dup_and_remov_death") in found(
        state(mistake), "survey_odd_states"
    )
    assert wrong == (states_like_it == 0)


def test_sources_must_fit_their_total():
    # The sources of new voters hold everyone who sent a form.
    mistake = """DELETE FROM survey_numbers WHERE question LIKE 'regnew_%';
      INSERT INTO survey_numbers SELECT place, "Year", 'regnew_mail', eavs_row_id, CASE "Year" WHEN 2016 THEN number * 3 ELSE number END
      FROM filed WHERE question = 'reg_valid'"""
    assert found(state(mistake), "survey_odd_states") == {("sources_far_from_total", "reg_valid")}


def test_a_question_may_not_jump_in_the_whole_country():
    # One state alone can do so, because it is a small part of the country.
    others = """INSERT INTO survey_numbers SELECT place + 100, "Year", question, replace(eavs_row_id, '|AL|', '|GA|'), number * 50 FROM filed"""
    mistake = f"UPDATE survey_numbers SET number = number * 40 WHERE {IN_2016} = 'mail_rej_late'"
    wrong = ("country_far_from_other_years", "mail_rej_late")
    assert wrong in found(state(mistake), "survey_odd_states")
    assert wrong not in found(state(mistake, others), "survey_odd_states")


def test_poll_workers_worked_out_from_the_precincts():
    mistake = """INSERT INTO survey_numbers SELECT place, "Year", 'precinct_tot', eavs_row_id, 3 + place FROM filed WHERE question = 'regist_tot';
      INSERT INTO survey_numbers SELECT place, "Year", 'pworker_tot', eavs_row_id, CASE "Year" WHEN 2016 THEN 5 * (3 + place) ELSE 4 * (3 + place) + place % 7 END
      FROM filed WHERE question = 'regist_tot'"""
    assert found(state(mistake), "survey_odd_states") == {
        ("poll_workers_worked_out", "pworker_tot")
    }


@pytest.mark.parametrize(
    ("mistake", "mark", "wrong"),
    [
        ("SELECT 1", "SELECT 1", set()),
        (f"UPDATE survey_numbers SET number = floor(number / 10) WHERE {OFFICE} = 'turnout_ed'", "SELECT 1", {("turnout_tot",)}),
        # A part that is marked as wrong is settled.
        (
            f"UPDATE survey_numbers SET number = floor(number / 10) WHERE {OFFICE} = 'turnout_ed'",
            "INSERT INTO survey_corrections (level, survey_row, wrong_columns) VALUES ('row', '2016|AL|00030|OFFICE 30', '^(turnout_ed)$')",
            set(),
        ),
        # Voters by mail are missing, and the office said nothing about them.
        (f"DELETE FROM survey_numbers WHERE {OFFICE} = 'turnout_mail'", "SELECT 1", set()),
        # A blank explains a total above the parts, but never one below them.
        (
            f"DELETE FROM survey_numbers WHERE {OFFICE} = 'turnout_mail'; UPDATE survey_numbers SET number = number * 2 WHERE {OFFICE} = 'turnout_ed'",
            "SELECT 1",
            {("turnout_tot",)},
        ),
        # All voters voted by mail, so they are in two of the parts.
        (
            f"""UPDATE survey_numbers SET number = (SELECT number FROM filed WHERE {OFFICE} = 'turnout_tot') WHERE {OFFICE} IN ('turnout_mail', 'turnout_allmail');
              UPDATE survey_numbers SET number = 0 WHERE {OFFICE} IN ('turnout_ed', 'turnout_uocava')""",
            "SELECT 1",
            set(),
        ),
    ],
)  # fmt: skip
def test_a_total_fits_the_parts_of_its_own_office(mistake, mark, wrong):
    # Everywhere else, the ways of voting add up to all voters.
    adds_up = """DELETE FROM survey_numbers WHERE question IN ('turnout_ed', 'turnout_ev', 'turnout_mail');
      INSERT INTO survey_numbers SELECT place, "Year", 'turnout_mail', eavs_row_id, floor(number / 4) FROM filed WHERE question = 'turnout_tot';
      INSERT INTO survey_numbers SELECT place, "Year", 'turnout_allmail', eavs_row_id, 0 FROM filed WHERE question = 'turnout_tot';
      INSERT INTO survey_numbers SELECT place, "Year", 'turnout_ed', eavs_row_id, sum(CASE question WHEN 'turnout_tot' THEN number - floor(number / 4) ELSE -number END)
        FROM filed WHERE question IN ('turnout_tot', 'turnout_uocava') GROUP BY place, "Year", eavs_row_id"""
    assert found(state(f"{adds_up}; {mistake}", mark), "survey_own_sums") == wrong


def last_time(where: str) -> str:
    """The numbers of 2012, filed again in 2016."""
    return f"""UPDATE survey_numbers SET number = filed.number FROM filed
      WHERE filed.question = survey_numbers.question AND filed.place = survey_numbers.place
        AND filed."Year" = 2012 AND survey_numbers."Year" = 2016 AND survey_numbers.question = 'reg_dup' AND {where}"""


@pytest.mark.parametrize(
    ("offices", "wrong"),
    [
        ("true", {("reg_dup",)}),
        # Most offices changed the old number a little.
        ("filed.place % 3 > 0", {("reg_dup",)}),
        ("filed.place = 30", set()),
    ],
)
def test_a_state_may_not_file_an_old_answer_again(offices, wrong):
    changed = "UPDATE survey_numbers SET number = round(number * 1.01) WHERE \"Year\" = 2016 AND question = 'reg_dup' AND place % 2 = 0"
    assert found(state(f"{last_time(offices)}; {changed}"), "survey_filed_again") == wrong


def traded(where: str, one: str, other: str) -> str:
    return f"""UPDATE survey_numbers SET number = filed.number FROM filed
      WHERE filed.eavs_row_id = survey_numbers.eavs_row_id AND survey_numbers."Year" = 2016 AND survey_numbers.{where}
        AND filed.question = CASE survey_numbers.question WHEN '{one}' THEN '{other}' WHEN '{other}' THEN '{one}' END"""


@pytest.mark.parametrize(
    ("offices", "pair", "wrong"),
    [
        # Far from each other, so one office is enough.
        ("place = 30", ("mail_ret", "mail_rej_late"), {30}),
        # Closer to each other: chance in one office, but not in three.
        ("place = 30", ("reg_valid", "reg_dup"), set()),
        ("place IN (10, 20, 30)", ("reg_valid", "reg_dup"), {10, 20, 30}),
    ],
)
def test_two_answers_of_an_office_may_not_trade(offices, pair, wrong):
    lines = {(f"2016|AL|{place:05d}|OFFICE {place}|1", min(pair)) for place in wrong}
    assert {
        line
        for line in found(state(traded(offices, *pair)), "survey_traded_answers")
        if line[1] == min(pair)
    } == lines


def test_a_marked_answer_has_not_traded():
    mark = "INSERT INTO survey_corrections (level, survey_row, wrong_columns) SELECT DISTINCT 'row', '2016|AL|00030|OFFICE 30', '^(mail_ret|mail_rej_late)$'"
    assert (
        found(
            state(traded("place = 30", "mail_ret", "mail_rej_late"), mark), "survey_traded_answers"
        )
        == set()
    )


WITH_INACTIVE = """INSERT INTO survey_numbers (eavs_row_id, question, number) SELECT eavs_row_id, question, round(number * share)
  FROM (SELECT eavs_row_id, number FROM filed WHERE question = 'regist_tot'), (VALUES ('regist_actv', 0.9), ('regist_inctv', 0.1)) AS list (question, share);
  UPDATE survey_numbers SET number = parts.number FROM (SELECT eavs_row_id, sum(number) AS number FROM survey_numbers WHERE question IN ('regist_actv', 'regist_inctv') GROUP BY eavs_row_id) AS parts
  WHERE survey_numbers.question = 'regist_tot' AND parts.eavs_row_id = survey_numbers.eavs_row_id"""


@pytest.mark.parametrize(
    ("offices", "in_offices", "in_states"),
    [
        ("FALSE", set(), set()),
        ("filed.place < 3", {("counts_other_voters", "regist_tot")}, set()),
        # Neither way is the state's usual one.
        ("filed.place % 2 = 0", set(), {("total_without_inactive", "regist_tot")}),
        ("TRUE", set(), {("total_without_inactive", "regist_tot")}),
    ],
)
def test_a_state_counts_its_voters_one_way(offices, in_offices, in_states):
    active = f"""UPDATE survey_numbers SET number = active.number FROM survey_numbers active, filed
      WHERE survey_numbers.question = 'regist_tot' AND active.question = 'regist_actv' AND active.eavs_row_id = survey_numbers.eavs_row_id
        AND filed.question = 'regist_tot' AND filed.eavs_row_id = active.eavs_row_id AND filed."Year" = 2016 AND {offices}"""
    con = state(f"{WITH_INACTIVE}; {active}")
    assert {
        line for line in found(con, "survey_odd_offices") if line[0] == "counts_other_voters"
    } == in_offices
    assert {
        line for line in found(con, "survey_odd_states") if line[0] == "total_without_inactive"
    } == in_states


def test_nd_and_sdr_turnout_above_registered_are_allowed():
    # Double turnout_tot relative to regist_tot so 10 * turnout >= 11 * regist + 200.
    non_sdr = state(
        f"UPDATE survey_numbers SET number = (SELECT 2 * number FROM filed WHERE {OFFICE} = 'regist_tot') WHERE {OFFICE} = 'turnout_tot'"
    )
    assert ("above_its_limit", "turnout_tot") in found(non_sdr, "survey_odd_offices")

    # Same-day registrants explaining the excess clear the limit.
    sdr = state(
        f"UPDATE survey_numbers SET number = (SELECT 2 * number FROM filed WHERE {OFFICE} = 'regist_tot') WHERE {OFFICE} = 'turnout_tot'; "
        f"INSERT INTO survey_numbers SELECT place, \"Year\", 'sdr_tot', eavs_row_id, number FROM filed WHERE {OFFICE} = 'regist_tot'"
    )
    assert ("above_its_limit", "turnout_tot") not in found(sdr, "survey_odd_offices")

    # North Dakota has no voter registration, so turnout_tot > regist_tot is valid.
    nd = state(
        f"UPDATE survey_numbers SET number = (SELECT 2 * number FROM filed WHERE {OFFICE} = 'regist_tot') WHERE {OFFICE} = 'turnout_tot'; "
        "UPDATE survey_numbers SET eavs_row_id = replace(eavs_row_id, '|AL|', '|ND|')"
    )
    assert ("above_its_limit", "turnout_tot") not in found(nd, "survey_odd_offices")


# Military and overseas ballots by voter and by way of sending, which add up to the totals.
OVERSEAS = """INSERT INTO survey_numbers SELECT place, "Year", replace(question, 'tot', part), eavs_row_id,
    CASE part WHEN 'us' THEN floor(number / 4) WHEN 'email_tot' THEN floor(number / 4) ELSE number - floor(number / 4) END
  FROM filed, unnest(['us', 'oc', 'mail_tot', 'email_tot']) AS list (part) WHERE question IN ('trans_tot', 'retrn_tot', 'count_tot')"""


@pytest.mark.parametrize(
    ("mistake", "check", "wrong"),
    [
        ("SELECT 1", "survey_odd_offices", set()),
        ("SELECT 1", "survey_broken_lists", set()),
        # Neither kind of voter and no way of sending can have more ballots than there were before.
        (f"UPDATE survey_numbers SET number = number * 1.6 WHERE {OFFICE} = 'count_oc'", "survey_odd_offices", {("above_its_limit", "count_oc")}),
        (f"UPDATE survey_numbers SET number = number * 2 WHERE {OFFICE} = 'trans_mail_tot'", "survey_odd_offices", {("above_its_limit", "trans_mail_tot")}),
        # Each way alone fits, but together they are too many.
        (f"UPDATE survey_numbers SET number = number * 3 WHERE {OFFICE} = 'trans_email_tot'", "survey_broken_lists", {("parts_above_total", "trans_tot")}),
        (f"UPDATE survey_numbers SET number = 0 WHERE {OFFICE} IN ('trans_mail_tot', 'trans_email_tot')", "survey_broken_lists", {("zeros_for_parts", "trans_tot")}),
        # The part left blank can hold them all.
        (f"UPDATE survey_numbers SET number = 0 WHERE {OFFICE} = 'trans_mail_tot'; DELETE FROM survey_numbers WHERE {OFFICE} = 'trans_email_tot'", "survey_broken_lists", set()),
        (f"UPDATE survey_numbers SET number = 0 WHERE {OFFICE} IN ('count_tot', 'count_us', 'count_oc', 'count_mail_tot', 'count_email_tot')", "survey_broken_lists", {("zero_counted", "count_tot")}),
        (f"UPDATE survey_numbers SET number = 0 WHERE {OFFICE} IN ('mail_ret', 'mail_count', 'turnout_mail')", "survey_broken_lists", {("zero_counted", "mail_count")}),
    ],
)  # fmt: skip
def test_military_and_overseas_ballots_fit_by_voter_and_by_way(mistake, check, wrong):
    # Large enough offices for the parts to be compared.
    con = state(f"{OVERSEAS}; {mistake}")
    kinds = {"above_its_limit", "parts_above_total", "zeros_for_parts", "zero_counted"}
    assert {line for line in found(con, check) if line[0] in kinds} == wrong


@pytest.mark.parametrize(
    ("marked", "wrong"),
    [
        ("trans_tot", {("parts_of_a_wrong_total", "trans_tot")}),
        ("trans_tot|trans_us|trans_oc|trans_mail_tot|trans_email_tot", set()),
    ],
)
def test_parts_that_make_a_wrong_total_are_wrong_too(marked, wrong):
    assert found(state(OVERSEAS, mark_on(marked)), "survey_broken_lists") == wrong


@pytest.mark.parametrize(
    ("share", "wrong"),
    [
        # The only part is as far off as its total.
        (40, {("parts_of_a_wrong_total", "trans_tot")}),
        (0.2, {("parts_of_a_wrong_total", "trans_tot")}),
        # The part has its usual size, so the total can have left out the others.
        (1, set()),
    ],
)
def test_the_only_part_of_a_wrong_total_can_be_right(share, wrong):
    con = state(
        f"""{OVERSEAS};
        UPDATE survey_numbers SET number = round(number * {share}) WHERE {OFFICE} = 'trans_us';
        UPDATE survey_numbers SET number = 0 WHERE {OFFICE} IN ('trans_oc', 'trans_mail_tot', 'trans_email_tot');
        UPDATE survey_numbers SET number = (SELECT number FROM survey_numbers WHERE {OFFICE} = 'trans_us') WHERE {OFFICE} = 'trans_tot'""",
        mark_on("trans_tot"),
    )
    assert {
        line for line in found(con, "survey_broken_lists") if line[0] == "parts_of_a_wrong_total"
    } == wrong


@pytest.mark.parametrize(
    ("mistake", "wrong"),
    [
        (f"UPDATE survey_numbers SET number = round(number / 30) WHERE {OFFICE} LIKE 'remov_%'", {("remov_death",), ("remov_moved",), ("remov_novote",)}),
        (f"UPDATE survey_numbers SET number = 0 WHERE {OFFICE} = 'remov_death'; UPDATE survey_numbers SET number = round(number / 30) WHERE {OFFICE} = 'remov_tot'", set()),
        # The office gave as little in another year.
        (f"UPDATE survey_numbers SET number = round(number / 30) WHERE {OFFICE} LIKE 'remov_%' OR (place = 30 AND \"Year\" = 2010 AND question = 'remov_death')", {("remov_moved",), ("remov_novote",)}),
    ],
)  # fmt: skip
def test_low_parts_of_a_total_that_is_marked_as_too_low_are_marked(mistake, wrong):
    assert found(state(mistake, mark_on("remov_tot")), "survey_low_parts") == wrong
    assert found(state(mistake), "survey_low_parts") == set()


@pytest.mark.parametrize(
    ("voters", "wrong"), [(29, set()), (30, {("precinct_tot", "other_answer", "turnout_ed")})]
)
def test_a_zero_next_to_an_answer_that_rules_it_out_is_marked(voters, wrong):
    mistake = f"""INSERT INTO survey_numbers VALUES (30, 2016, 'precinct_tot', '2016|AL|00030|OFFICE 30|1', 0);
        UPDATE survey_numbers SET number = {voters} WHERE {OFFICE} = 'turnout_ed'"""
    assert found(state(mistake), "survey_ruled_out_zeros") == wrong
    assert found(state(mistake, mark_on("precinct_tot")), "survey_ruled_out_zeros") == set()


@pytest.mark.parametrize(
    ("change", "wrong"),
    [
        ("number = 0", {("trans_us", "total_leaves_room", "trans_tot")}),
        # Without an answer there is no 0 to doubt.
        ("number = NULL", set()),
        # Two zeros can both stand for what the list misses.
        ("number = 0 WHERE FALSE; UPDATE survey_numbers SET number = 0", set()),
        # The list misses as much right before and after, where the office did give this number.
        ("number = 1.3 * number WHERE place = 30 AND \"Year\" IN (2014, 2018) AND question = 'trans_tot'; UPDATE survey_numbers SET number = 0", set()),
        # Only the survey before misses as much, but the office gave this number there.
        ("number = 1.3 * number WHERE place = 30 AND \"Year\" = 2014 AND question = 'trans_tot'; UPDATE survey_numbers SET number = 0", set()),
        # What the list misses can also belong to a part that is blank now, and that the office answered in the next survey.
        ("place = 30 WHERE FALSE; INSERT INTO survey_numbers SELECT place, \"Year\", 'trans_oth', eavs_row_id, 90000 FROM filed WHERE place = 30 AND \"Year\" = 2018 AND question = 'trans_tot'; UPDATE survey_numbers SET number = 0", set()),
    ],
)  # fmt: skip
def test_a_zero_is_marked_where_its_total_leaves_room_for_the_usual_number(change, wrong):
    both = "('trans_us', 'trans_oc')" if "FALSE" in change else "('trans_us')"
    mistake = f"{OVERSEAS}; UPDATE survey_numbers SET {change} WHERE {OFFICE} IN {both}"
    assert found(state(mistake), "survey_ruled_out_zeros") == wrong
    # An office says itself what "other" stands for, so its other surveys say nothing about this one.
    renamed = "UPDATE survey_numbers SET question = 'trans_oth' WHERE question = 'trans_us'"
    assert found(state(mistake, renamed), "survey_ruled_out_zeros") == set()


@pytest.mark.parametrize(
    ("ballots", "fewer", "wrong"),
    [
        (
            200,
            "",
            {
                ("mail_ret", "usual_share", "turnout_tot"),
                ("mail_count", "usual_share", "turnout_tot"),
            },
        ),
        # At the office's usual share, fewer than 20 of 90 ballots would come by mail.
        (90, "", set()),
        # A survey with few voters counts too: here the office had 2 mail ballots among 50.
        (
            200,
            """; UPDATE survey_numbers SET number = CASE question WHEN 'turnout_tot' THEN 50 ELSE 2 END
            WHERE place = 30 AND "Year" = 2010 AND question IN ('turnout_tot', 'turnout_mail', 'mail_ret', 'mail_count')""",
            set(),
        ),
    ],
)
def test_no_mail_ballots_where_the_office_always_has_many_is_no_answer(ballots, fewer, wrong):
    mistake = f"""UPDATE survey_numbers SET number = {ballots} WHERE {OFFICE} = 'turnout_tot';
        DELETE FROM survey_numbers WHERE {OFFICE} IN ('turnout_mail', 'mail_trans_tot');
        UPDATE survey_numbers SET number = 0 WHERE {OFFICE} IN ('mail_ret', 'mail_count'){fewer}"""
    assert found(state(mistake), "survey_ruled_out_zeros") == wrong


@pytest.mark.parametrize(
    ("mistake", "total"),
    [
        # Each part alone still fits its total.
        ("number * 0.7", "remov_tot"),
        ("number * 1.01", None),
        ("number * 0.45", "reg_tot"),
    ],
)
def test_parts_may_not_add_up_to_more_than_their_total(mistake, total):
    con = state(
        f"UPDATE survey_numbers SET number = round({mistake}) WHERE {OFFICE} = '{total or 'remov_tot'}'"
    )
    lines = {line for line in found(con, "survey_broken_lists") if line[0] == "parts_above_total"}
    assert lines == ({("parts_above_total", total)} if total else set())


def test_sources_of_new_registrations_may_hold_pre_registrations():
    more = f"UPDATE survey_numbers SET number = number * 2 WHERE {OFFICE} LIKE 'regnew_%'"
    young = """INSERT INTO survey_numbers SELECT place, "Year", 'reg_prereg', eavs_row_id, number FROM filed WHERE question = 'reg_valid'"""
    wrong = ("parts_above_total", "reg_valid")
    assert wrong in found(state(more), "survey_broken_lists")
    assert wrong not in found(state(more, young), "survey_broken_lists")


# Questions about something else than the parts of the total that they are named after.
# Answers named like a part that belong to no total.
NOT_PARTS = {
    "regist_oth",
    "trans_spoiled",
    "trans_unknown",
    "trans_other",
    "fpca_rej_late",
    "pworker_new",
}
# Totals that are no sum. One place can be open both early and on Election Day, and the survey asks for no parts of the others.
NO_LIST = {
    *("pollplace_tot", "mail_trans_tot", "mail_ret_dropbox_tot", "precinct_tot", "regmerged_tot"),
}


def test_every_part_is_on_the_list_of_its_total():
    contract = json.loads((HERE / "survey_numbers.json").read_text())
    asked = set(contract["servers"][0]["customProperties"][0]["value"]["columns"])
    with (HERE / "survey_lists.csv").open(newline="") as file:
        lines = list(csv.DictReader(file))
    totals, parts = {line["total"] for line in lines}, {line["question"] for line in lines}
    assert totals | parts <= asked
    names = tuple(total.removesuffix("_tot") + "_" for total in totals)
    assert {q for q in asked if q.startswith(names)} - totals - parts == NOT_PARTS | {
        q for q in NO_LIST if q.startswith(names)
    }
    assert {q for q in asked if q.endswith("_tot")} - totals == NO_LIST


@pytest.mark.parametrize(
    ("total", "part"), [("mail_rej_tot", "mail_rej_postmark"), ("sdr_tot", "sdr_noed")]
)
def test_the_newest_questions_are_on_their_lists(total, part):
    con = state(
        f"""DELETE FROM survey_numbers WHERE question LIKE 'mail_rej_%';
        INSERT INTO survey_numbers SELECT place, "Year", list.question, eavs_row_id, number
          FROM filed, (VALUES ('{total}'), ('{part}')) AS list (question) WHERE filed.question = 'mail_ret';
        UPDATE survey_numbers SET number = number * 2 WHERE {OFFICE} = '{part}'"""
    )
    lines = {line for line in found(con, "survey_broken_lists") if line[0] == "parts_above_total"}
    assert lines == {("parts_above_total", total)}


# The survey asks for the rejected provisional ballots twice.
PROVISIONAL = """INSERT INTO survey_numbers SELECT place, "Year", asked, eavs_row_id, number
  FROM filed, unnest(['prov_rej', 'prov_rej_tot']) AS list (asked) WHERE question = 'mail_rej_tot'"""


@pytest.mark.parametrize("asked", ["prov_rej", "prov_rej_tot"])
def test_two_answers_to_one_question_agree(asked):
    assert found(state(PROVISIONAL), "survey_odd_offices") == set()
    con = state(f"{PROVISIONAL}; UPDATE survey_numbers SET number = 0 WHERE {OFFICE} = '{asked}'")
    [other] = {"prov_rej", "prov_rej_tot"} - {asked}
    assert found(con, "survey_odd_offices") == {("above_its_limit", other)}


def test_a_reason_covers_only_the_list_it_names():
    mistake = f"{OVERSEAS}; UPDATE survey_numbers SET number = 0 WHERE {OFFICE} IN ('trans_mail_tot', 'trans_email_tot')"
    for rule, wrong in (("trans_tot", False), ("retrn_tot", True)):
        mark = f"INSERT INTO survey_answers VALUES ('parts_can_be_right.{rule}', 'AL', '01001', '2016')"
        assert bool(found(state(mistake, mark), "survey_broken_lists")) == wrong


# Few rejected ballots, so that the smaller offices expect only one to nine of them.
FEW_REJECTED = """UPDATE survey_numbers SET number = round(filed.number / 250) FROM filed
  WHERE filed.eavs_row_id = survey_numbers.eavs_row_id AND filed.question = survey_numbers.question AND filed.question = 'mail_rej_tot'"""
NONE_REJECTED = (
    f"UPDATE survey_numbers SET number = 0 WHERE {IN_2016} = 'mail_rej_tot' AND place IN"
)


@pytest.mark.parametrize(
    ("offices", "wrong"),
    [
        ("(30)", {("office", "OFFICE 30", 1)}),
        # A small office can really reject none, but not many of them in one year.
        ("(0)", set()),
        (
            "(0, 1, 5, 6, 7, 10, 14, 15, 17, 18, 20, 21, 23, 24, 26, 31, 34, 35, 36)",
            {("state", "all", 19)},
        ),
    ],
)
def test_rejected_ballots_may_not_be_missing(offices, wrong):
    change = f"{FEW_REJECTED}; {NONE_REJECTED} {offices}"
    assert found(state(change), "survey_missing_rejections") == wrong
    # A state's total that is marked is settled, but an office's 0 is not.
    mark = "INSERT INTO survey_corrections (level, wrong_columns) VALUES ('state_total', '^(mail_rej_tot)$')"
    assert found(state(change, mark), "survey_missing_rejections") == {
        line for line in wrong if line[0] == "office"
    }


@pytest.mark.parametrize(
    ("larger", "wrong"),
    [
        # All mail ballots are too many, so they may be the mistake.
        ("('mail_ret', 'mail_count')", set()),
        # Far more came back than were counted, so many must have been rejected.
        ("('mail_ret')", {("office", "OFFICE 0", 1)}),
    ],
)
def test_too_many_ballots_dont_make_a_zero_wrong(larger, wrong):
    none = f"{FEW_REJECTED}; {NONE_REJECTED} (0)"
    many = (
        f"UPDATE survey_numbers SET number = 20 * number WHERE {IN_2016} IN {larger} AND place = 0"
    )
    assert found(state(f"{none}; {many}"), "survey_missing_rejections") == wrong


AGAIN = """UPDATE survey_numbers SET number = filed.number FROM filed
  WHERE filed.place = survey_numbers.place AND filed.question = survey_numbers.question AND filed."Year" = 2014
    AND survey_numbers."Year" = 2016 AND survey_numbers.question LIKE 'mail_%' AND survey_numbers.place"""


@pytest.mark.parametrize(
    ("offices", "less", "wrong"),
    [
        ("= 30", 1, {"OFFICE 30"}),
        # In one small office the same numbers can come back by chance, but not in two that repeat the same year.
        ("= 0", 50, set()),
        ("IN (0, 6)", 50, {"OFFICE 0", "OFFICE 6"}),
    ],
)
def test_a_section_is_not_from_an_earlier_survey(offices, less, wrong):
    smaller = "; ".join(
        f"UPDATE {table} SET number = round(number / {less})"
        for table in ("filed", "survey_numbers")
    )
    con = state(f"{smaller}; {AGAIN} {offices}")
    rows = wrong_rows(con, "survey_repeated_answers")
    assert {row[3] for row in rows if row[2] == "mail"} == wrong


@pytest.mark.parametrize(
    ("offices", "questions", "wrong"),
    [
        ("IN (3, 6)", "'confnotc_tot', 'confnotc_unret'", {"OFFICE 3", "OFFICE 6"}),
        # Among 40 offices, one can come back to its number by chance.
        ("= 3", "'confnotc_tot', 'confnotc_unret'", set()),
        # The rest of the section is from this year.
        ("IN (3, 6)", "'confnotc_tot'", set()),
    ],
)
def test_two_large_numbers_are_not_from_an_earlier_survey(offices, questions, wrong):
    con = state(f"{AGAIN} {offices}".replace("LIKE 'mail_%'", f"IN ({questions})"))
    assert wrong_rows(con, "survey_repeated_answers") == []
    rows = wrong_rows(con, "survey_repeated_large_numbers")
    assert {row[3] for row in rows if row[2] == "confnotc"} == wrong
