"""The comments of election offices: next to the right office, the right numbers, and none changed."""

import json
import re

import duckdb
import pytest
from test_answer_tables import add_functions, duck_sql

import answers

ASSETS = answers.ROOT / "answers" / "assets"
CONTRACT = json.loads(
    (answers.ROOT / "answers" / "contracts" / "survey_office_comments.json").read_text()
)
RULES = {rule["id"]: rule for rule in CONTRACT["schema"][0]["quality"]}


def table(*comments: tuple, moved: tuple = ()) -> duckdb.DuckDBPyConnection:
    """The answer table for these comments: year, code, questions, office name and words. `moved` has the words that our
    survey table moved: row, question, words, and the row they are on in the government's file."""
    con = duckdb.connect()
    con.execute(
        "CREATE MACRO regexp_like(text, pattern, flags := '') AS regexp_matches(text, pattern, flags)"
    )
    add_functions(con, "county_key", "survey_comment_key")
    con.execute(f"""
        CREATE TABLE survey_comments ("Year" BIGINT, survey_code VARCHAR, questions VARCHAR, office_name VARCHAR, comment VARCHAR);
        CREATE TABLE survey_comment_topics AS SELECT * FROM read_csv('{ASSETS / "survey_comment_topics.csv"}');
        CREATE TABLE dim_state AS SELECT * FROM (VALUES ('CA', '06'), ('PR', '72'), ('WI', '55')) s ("State_Abbr", state_fips);
        CREATE TABLE jurisdictions AS SELECT split_part(id, '|', 1)::BIGINT AS "Year", split_part(id, '|', 2) AS "State_Abbr",
          split_part(id, '|', 4) AS "Jurisdiction_Name", id AS eavs_row_id, split_part(id, '|', 3) AS canonical_geo_id,
          CASE WHEN split_part(id, '|', 2) = 'WI' AND split_part(id, '|', 4) LIKE '% - ADAMS COUNTY' THEN '55001'
               WHEN split_part(id, '|', 2) = 'WI' AND split_part(id, '|', 4) LIKE '% - ASHLAND COUNTY' THEN '55003'
               WHEN split_part(id, '|', 2) = 'WI' AND split_part(id, '|', 4) LIKE '% - MULTIPLE COUNTIES' THEN NULL
               END AS county_fips_2022
          FROM (SELECT unnest(['2018|CA|0608100000|SAN MATEO COUNTY|1', '2018|CA|608300000|SANTA BARBARA COUNTY|1',
            '2018|CA|NA|SAN MATEO COUNTY|1',
            '2010|WI|NA|ADAMS COUNTY|1', '2010|WI|NA|DANE COUNTY|1', '2012|WI|00100|CITY OF ABBOTSFORD|1',
            '2014|WI|00100|CITY OF ABBOTSFORD|1',
            '2018|PR|NA|PUERTO RICO|1', '2018|PR|7200100000|ADJUNTAS|1',
            '2018|PR|NA|CULEBRA|1', '2018|PR|7200300000|RINCON|1',
            '2018|PR|NA|DUPE|1', '2018|PR|NA|DUPE COUNTY|1',
            '2018|PR|NA|UNMATCHED|1',
            '2018|CA|0608100000|SAN MATEO COUNTY|2']) AS id
            UNION ALL SELECT '2018|CA|06999' || lpad(n::VARCHAR, 5, '0') || '|OFFICE|1' FROM range(150) r(n));
        CREATE TABLE survey_inconsistent_numbers AS SELECT * FROM (VALUES
          ('2018|CA|0608100000|SAN MATEO COUNTY|1', 'rej_tot'), ('2018|CA|0608100000|SAN MATEO COUNTY|1', 'rej_us'),
          ('2018|CA|0608100000|SAN MATEO COUNTY|1', 'mail_rej_tot'), (NULL, 'rej_tot')) n (eavs_row_id, question);
        CREATE TABLE survey_unanswered_numbers AS SELECT * FROM (VALUES
          ('2018|CA|608300000|SANTA BARBARA COUNTY|1', 'mail_rej_tot')) n (eavs_row_id, question);
        CREATE TABLE survey_changed_words ("Year" BIGINT, eavs_row_id VARCHAR, question VARCHAR, words VARCHAR, filed_on VARCHAR)""")
    if moved:
        con.executemany(
            "INSERT INTO survey_changed_words VALUES (split_part($1, '|', 1)::BIGINT, $1, $2, $3, $4)",
            moved,
        )
    if comments:
        con.executemany("INSERT INTO survey_comments VALUES (?, ?, ?, ?, ?)", comments)
    con.execute(f"CREATE TABLE survey_office_comments AS {duck_sql('survey_office_comments')}")
    return con


def test_a_comment_stands_next_to_the_numbers_it_is_about():
    con = table(
        (2018, "0608100000", "B18 to B22", "San Mateo", "Should be 36, 0, 36."),
        (2018, "0608100000", "C3", "San Mateo", "All of them."),
        (2018, "0608300000", "C4", "Santa Barbara", "Not tracked."),
    )
    rows = con.sql(
        "SELECT eavs_row_id, topic, numbers_marked, numbers_unanswered FROM survey_office_comments ORDER BY questions"
    ).fetchall()
    assert rows == [
        (
            "2018|CA|0608100000|SAN MATEO COUNTY|1",
            "Rejected ballots of military and overseas voters",
            2,
            0,
        ),
        ("2018|CA|0608100000|SAN MATEO COUNTY|1", "Mail ballots counted", 0, 0),
        ("2018|CA|608300000|SANTA BARBARA COUNTY|1", "Mail ballots rejected", 0, 1),
    ]


def test_a_comment_on_the_wrong_row_goes_to_the_office_that_wrote_it():
    mateo, barbara = (
        "2018|CA|0608100000|SAN MATEO COUNTY|1",
        "2018|CA|608300000|SANTA BARBARA COUNTY|1",
    )
    rows = "SELECT questions, survey_code, eavs_row_id, place_name, numbers_unanswered FROM survey_office_comments ORDER BY 1, 2"
    # Same (topic, question) C3 / mail_count_com: moves when own is absent, stays put when own is present.
    moved_c3 = [(barbara, "mail_count_com", "Santa Barbara doesn't count these.", mateo)]
    absent = [
        (2018, "0608100000", "C3", "San Mateo", "SANTA BARBARA DOESN'T COUNT THESE."),
    ]
    assert table(*absent, moved=moved_c3).sql(rows).fetchall() == [
        ("C3", "0608300000", barbara, "SANTA BARBARA COUNTY", 0),
    ]
    present = [
        *absent,
        (2018, "0608300000", "C3", "Santa Barbara", "All of them."),
    ]
    assert table(*present, moved=moved_c3).sql(rows).fetchall() == [
        ("C3", "0608100000", mateo, "SAN MATEO COUNTY", 0),
        ("C3", "0608300000", barbara, "SANTA BARBARA COUNTY", 0),
    ]
    # Also check a comment with unanswered numbers on its owner's row moves with its counts (C4 / mail_rej_com).
    moved_c4 = [(barbara, "mail_rej_com", "Santa Barbara doesn't count these.", mateo)]
    c4_comments = [
        (2018, "0608100000", "C4", "San Mateo", "SANTA BARBARA DOESN'T COUNT THESE."),
    ]
    assert table(*c4_comments, moved=moved_c4).sql(rows).fetchall() == [
        ("C4", "0608300000", barbara, "SANTA BARBARA COUNTY", 1),
    ]


def comment_placement(annual: str, series: str) -> list[tuple]:
    mateo = "2018|CA|0608100000|SAN MATEO COUNTY|1"
    barbara = "2018|CA|608300000|SANTA BARBARA COUNTY|1"
    comment = as_published("comment", 2018, "0608100000", "C4", "San Mateo", annual)
    with duckdb.connect() as con:
        add_functions(con, "without_contacts", "survey_public_text")
        words = con.execute("SELECT survey_public_text(?)", [series]).fetchone()[0]
    with table(
        (2018, "0608100000", "C4", "San Mateo", comment),
        moved=[(barbara, "mail_rej_com", words, mateo)],
    ) as con:
        return con.sql(
            "SELECT survey_code, eavs_row_id, comment, numbers_unanswered FROM survey_office_comments"
        ).fetchall()


@pytest.mark.parametrize(
    ("annual", "series", "published"),
    [
        ("County’s count", "County\ufffds count", "County’s count"),
        ("County’s count", "County\u00c2\x80\x99s count", "County’s count"),
        ("County\ufffds count", "County’s count", "County[unreadable]s count"),
        ("Mail &amp; In-Person", "Mail &amp; In-Person", "Mail & In-Person"),
    ],
)
def test_cleaned_comment_moves_with_its_office_and_counts(annual, series, published):
    assert comment_placement(annual, series) == [
        ("0608300000", "2018|CA|608300000|SANTA BARBARA COUNTY|1", published, 1)
    ]


def test_distinct_email_only_comments_do_not_move_the_annual_comment():
    annual = "first@example.invalid"
    assert keeps_comment(annual)
    assert comment_placement(annual, "second@example.invalid") == [
        ("0608100000", "2018|CA|0608100000|SAN MATEO COUNTY|1", "[e-mail address left out]", 0)
    ]


def test_an_office_without_a_code_is_found_by_its_name_and_so_are_comments_on_its_row():
    adjuntas, island = "2018|PR|7200100000|ADJUNTAS|1", "2018|PR|NA|PUERTO RICO|1"
    con = table(
        (2018, "7200000000", "C3", "Puerto Rico", "Counted by the island."),
        (2018, "7200000000", "C4", "Puerto Rico", "Adjuntas counts by hand."),
        moved=[(adjuntas, "mail_rej_com", "Adjuntas counts by hand.", island)],
    )
    rows = con.sql(
        "SELECT questions, survey_code, eavs_row_id, place_name FROM survey_office_comments ORDER BY 1"
    ).fetchall()
    assert rows == [
        ("C3", "7200000000", island, "PUERTO RICO"),
        ("C4", "7200100000", adjuntas, "ADJUNTAS"),
    ]


def test_two_na_code_moved_comment_owners_resolve_real_survey_codes():
    island, culebra = "2018|PR|NA|PUERTO RICO|1", "2018|PR|NA|CULEBRA|1"
    unmatched = "2018|PR|NA|UNMATCHED|1"
    adjuntas, rincon = "2018|PR|7200100000|ADJUNTAS|1", "2018|PR|7200300000|RINCON|1"
    third = "2018|CA|0699900001|OFFICE|1"
    con = table(
        (2018, "7200000000", "C3", "Puerto Rico", "Island C3."),
        (2018, "7204900000", "C3", "Culebra", "Culebra C3."),
        (2018, "7200100000", "F13", "Adjuntas", "Puerto Rico general note."),
        (2018, "7200300000", "F13", "Rincon", "Culebra general note."),
        (2018, "0699900001", "F13", "Office", "Unmatched owner note."),
        moved=(
            (island, "generalcomments_com", "Puerto Rico general note.", adjuntas),
            (culebra, "generalcomments_com", "Culebra general note.", rincon),
            (unmatched, "generalcomments_com", "Unmatched owner note.", third),
        ),
    )
    rows = con.sql(
        'SELECT "Year", survey_code, questions, eavs_row_id, place_name FROM survey_office_comments'
        " WHERE questions = 'F13' ORDER BY survey_code"
    ).fetchall()
    assert all(code != "00000000NA" for _, code, *_ in rows)
    assert len({(yr, code, q) for yr, code, q, *_ in rows}) == len(rows)
    assert rows == [
        (2018, "0699900001", "F13", third, "OFFICE"),
        (2018, "7200000000", "F13", island, "PUERTO RICO"),
        (2018, "7204900000", "F13", culebra, "CULEBRA"),
    ]


def test_an_office_whose_row_has_the_words_of_another_gets_its_own_back():
    mateo, barbara, office = (
        "2018|CA|0608100000|SAN MATEO COUNTY|1",
        "2018|CA|608300000|SANTA BARBARA COUNTY|1",
        "2018|CA|0699900000|OFFICE|1",
    )
    con = table(
        (2018, "0608300000", "C4", "Santa Barbara", "San Mateo's words."),
        (2018, "0699900000", "C4", "Office", "Santa Barbara's words."),
        moved=[
            (mateo, "mail_rej_com", "San Mateo's words.", barbara),
            (barbara, "mail_rej_com", "Santa Barbara's words.", office),
        ],
    )
    rows = con.sql(
        "SELECT eavs_row_id, place_name, comment FROM survey_office_comments ORDER BY 1"
    ).fetchall()
    assert rows == [
        (mateo, "SAN MATEO COUNTY", "San Mateo's words."),
        (barbara, "SANTA BARBARA COUNTY", "Santa Barbara's words."),
    ]


def test_blocked_and_unblocked_shift_chains():
    a = "2018|CA|0608100000|SAN MATEO COUNTY|1"
    b = "2018|CA|608300000|SANTA BARBARA COUNTY|1"
    c = "2018|CA|0699900000|OFFICE|1"
    query = "SELECT survey_code, eavs_row_id, place_name, comment FROM survey_office_comments ORDER BY survey_code"
    chain = (
        (a, "mail_rej_com", "A words.", b),
        (b, "mail_rej_com", "B words.", c),
    )
    # Blocked chain: A already holds an unmoved comment, so neither B->A nor C->B moves (0 PK duplicates).
    blocked_rows = (
        table(
            (2018, "0608100000", "C4", "San Mateo", "Existing A."),
            (2018, "0608300000", "C4", "Santa Barbara", "A words."),
            (2018, "0699900000", "C4", "Office", "B words."),
            moved=chain,
        )
        .sql(query)
        .fetchall()
    )
    assert blocked_rows == [
        ("0608100000", a, "SAN MATEO COUNTY", "Existing A."),
        ("0608300000", b, "SANTA BARBARA COUNTY", "A words."),
        ("0699900000", c, "OFFICE", "B words."),
    ]
    # Unblocked chain: A is empty, so both C->B and B->A move cleanly with owner names.
    unblocked_rows = (
        table(
            (2018, "0608300000", "C4", "Santa Barbara", "A words."),
            (2018, "0699900000", "C4", "Office", "B words."),
            moved=chain,
        )
        .sql(query)
        .fetchall()
    )
    assert unblocked_rows == [
        ("0608100000", a, "SAN MATEO COUNTY", "A words."),
        ("0608300000", b, "SANTA BARBARA COUNTY", "B words."),
    ]
    # Clean 2-cycle swap A <-> B: both move simultaneously with 0 PK duplicates.
    swapped_rows = (
        table(
            (2018, "0608100000", "C4", "San Mateo", "B words."),
            (2018, "0608300000", "C4", "Santa Barbara", "A words."),
            moved=(
                (a, "mail_rej_com", "A words.", b),
                (b, "mail_rej_com", "B words.", a),
            ),
        )
        .sql(query)
        .fetchall()
    )
    assert swapped_rows == [
        ("0608100000", a, "SAN MATEO COUNTY", "A words."),
        ("0608300000", b, "SANTA BARBARA COUNTY", "B words."),
    ]


def test_coded_offices_never_collide_with_na_places_and_duplicate_na_keys_do_not_fan_out():
    mateo = "2018|CA|0608100000|SAN MATEO COUNTY|1"
    rows = (
        table(
            (2018, "0608100000", "C3", "San Mateo County", "Coded office note."),
            (2018, "7299000000", "C3", "Dupe", "Ambiguous NA name."),
            (2018, "7299100000", "C3", None, "No office name."),
        )
        .sql(
            "SELECT survey_code, eavs_row_id, place_name FROM survey_office_comments ORDER BY survey_code"
        )
        .fetchall()
    )
    assert rows == [
        ("0608100000", mateo, "SAN MATEO COUNTY"),
        ("7299000000", None, "Dupe"),
        ("7299100000", None, "Office 7299100000"),
    ]


def test_empty_letters_and_ambiguous_moves_do_not_move_or_fan_out():
    mateo = "2018|CA|0608100000|SAN MATEO COUNTY|1"
    barbara = "2018|CA|608300000|SANTA BARBARA COUNTY|1"
    third = "2018|CA|0699900001|OFFICE|1"
    fourth = "2018|CA|0699900002|OFFICE|1"
    rows = "SELECT questions, survey_code, eavs_row_id FROM survey_office_comments ORDER BY 1, 2"

    # Punctuation-only comments must not match empty-letters rows.
    assert table(
        (2018, "0608100000", "C3", "San Mateo", "..."),
        moved=((barbara, "mail_count_com", "---", mateo),),
    ).sql(rows).fetchall() == [
        ("C3", "0608100000", mateo),
    ]

    # The display marker alone cannot establish which office wrote the comment.
    assert table(
        (2018, "0608100000", "C3", "San Mateo", "[unreadable]"),
        moved=((barbara, "mail_count_com", "[unreadable]", mateo),),
    ).sql(rows).fetchall() == [("C3", "0608100000", mateo)]

    # 1-to-many: one source comment claimed by two owners must neither fan out nor move.
    assert table(
        (2018, "0608100000", "C3", "San Mateo", "Same note."),
        moved=(
            (barbara, "mail_count_com", "Same note.", mateo),
            (third, "mail_count_com", "Same note.", mateo),
        ),
    ).sql(rows).fetchall() == [
        ("C3", "0608100000", mateo),
    ]

    # Many-to-1: two source comments targeting the same (Year, own_code, questions) must not collide.
    assert table(
        (2018, "0608100000", "C3", "San Mateo", "Note A."),
        (2018, "0699900002", "C3", "Other", "Note B."),
        moved=(
            (barbara, "mail_count_com", "Note A.", mateo),
            (barbara, "mail_count_com", "Note B.", fourth),
        ),
    ).sql(rows).fetchall() == [
        ("C3", "0608100000", mateo),
        ("C3", "0699900002", fourth),
    ]


def test_wisconsin_offices_are_found_by_name_or_by_the_end_of_their_code():
    con = table(
        (2010, "5500100000", "A1", "ADAMS", "Counted by the towns."),
        (2010, "5502500000", "A1", "DANE", "Counted by the towns."),
        (2014, "5500100100", "A1", "CITY OF ABBOTSFORD - 10201", "In two counties."),
        (2012, "5500171370", "A1", "TOWN OF QUINCY - Ward 1", "A ward has no row."),
        (2012, "5500300100", "A1", "CITY OF ASHLAND - Ward 7", "Nor does one with a town's end."),
    )
    rows = con.sql(
        "SELECT place_name, eavs_row_id IS NULL, offices_with_same_comment, numbers_marked FROM survey_office_comments ORDER BY 1"
    ).fetchall()
    assert rows == [
        ("ADAMS COUNTY", False, 2, 0),
        ("CITY OF ABBOTSFORD", False, 1, 0),
        ("CITY OF ASHLAND - Ward 7", True, 1, None),
        ("DANE COUNTY", False, 2, 0),
        ("TOWN OF QUINCY - Ward 1", True, 1, None),
    ]


def test_an_office_without_a_row_keeps_a_name_that_is_sure():
    con = table(
        (2012, "0600000001", "A1", None, "The file's name belongs to another row."),
        (2012, "0600000001", "F1", "Farmington", "Here it is right."),
        (2012, "0600000002", "A1", None, "No other name."),
    )
    rows = con.sql(
        "SELECT survey_code, place_name FROM survey_office_comments ORDER BY 1, 2"
    ).fetchall()
    assert rows == [
        ("0600000001", "Farmington"),
        ("0600000001", "Farmington"),
        ("0600000002", "Office 0600000002"),
    ]


def as_published(column: str, year: int, code: str, field: str, name: str, words: str) -> str:
    """What the survey's file becomes in one column of our table."""
    source = json.loads((answers.ROOT / "sources" / "survey_comments.json").read_text())
    columns = {c["name"]: c.get("transformLogic") for c in source["schema"][0]["properties"]}
    query = f"""SELECT {columns[column]} FROM (SELECT $1::BIGINT AS year, $2 AS fipscode, $3 AS field,
        $4 AS jurisdiction, NULL AS jurisdictionname, NULL AS jurisdiction_name, $5 AS value) raw"""
    with duckdb.connect() as con:
        add_functions(con, "without_contacts", "survey_public_text")
        return con.execute(query, [year, code, field, name, words]).fetchone()[0]


@pytest.mark.parametrize(
    ("words", "published"),
    [
        *(
            (f"Call {number} with questions.", "Call [phone number left out] with questions.")
            for number in (
                "555-123-4567",
                "555.123.4567",
                "555 123 4567",
                "555\t123\t4567",
                "555/123-4567",
                "(555)123-4567",
                "(555) 123 4567",
                "(555) 123-4567",
                "1-800-555-1234",
                "+1 555 123 4567",
                "1 (555) 123-4567",
            )
        ),
        ("Counts:\n101\n202\n2024", "Counts: 101 202 2024"),
        ("ZIP 12345-6789, FIPS 0608100000", "ZIP 12345-6789, FIPS 0608100000"),
        ("555-123-4567", "[phone number left out]"),
        (
            "555-123-4567/555-987-6543",
            "[phone number left out]/[phone number left out]",
        ),
        (
            "555-123-4567,555-987-6543",
            "[phone number left out],[phone number left out]",
        ),
        (
            "555-123-4567/555-987-6543/555-222-3333",
            "[phone number left out]/[phone number left out]/[phone number left out]",
        ),
        ("Write to jo.doe@co.adams.wi.us.", "Write to [e-mail address left out]."),
        ("1295+1190+144 = 2629", "1295+1190+144 = 2629"),
        ("Status is 225292  4606 pending", "Status is 225292 4606 pending"),
        ("S/N-0065200510260557", "S/N-0065200510260557"),
        ("1,102,456 voters, 11/08/2016", "1,102,456 voters, 11/08/2016"),
        ("F.S. 101.6952(4)", "F.S. 101.6952(4)"),
    ],
)
def test_phone_numbers_and_addresses_are_left_out_and_counts_are_kept(words, published):
    assert as_published("comment", 2018, "0608100000", "C3", "Office", words) == published


def keeps_comment(words: str | None) -> bool:
    """Whether the source's `where` filter keeps this comment text."""
    source = json.loads((answers.ROOT / "sources" / "survey_comments.json").read_text())
    where = source["schema"][0]["customProperties"][0]["value"]["where"]
    con = duckdb.connect()
    con.execute(
        "CREATE MACRO regexp_like(text, pattern, flags := '') AS regexp_matches(text, pattern, flags)"
    )
    return con.execute(
        f"SELECT {where} FROM (SELECT 'QA1_Comment' AS field, $1::VARCHAR AS value) raw", [words]
    ).fetchall()[0][0]


@pytest.mark.parametrize(
    ("words", "kept"),
    [
        (None, False),
        ("N/A", False),
        ("NULL", False),
        ("  nUlL\t", False),
        ("Null votes were reviewed.", True),
        ("DNA", False),
        ("none", False),
        ("No comments needed.", False),
        ("Does not apply", False),
        ("valid skip", False),
        ("22Other: ; B18_22Comments:", False),
        ("Counted by hand.", True),
        ("All zeros are true zeros.", True),
    ],
)
def test_noise_comments_are_dropped_and_real_ones_are_kept(words, kept):
    assert keeps_comment(words) is kept


@pytest.mark.parametrize(
    ("field", "questions"),
    [
        ("B4567", "B4 to B7"),
        ("QB9101112_Comment", "B9 to B12"),
        ("B15161718", "B15 to B18"),
        ("A4_A7Comments", "A4 to A7"),
        ("C1", "C1"),
        ("QF1Comments", "F1"),
        ("QF8", "F8"),
        ("F13", "F13"),
    ],
)
def test_question_field_names_normalize_to_plain_ranges(field, questions):
    assert as_published("questions", 2018, "0608100000", field, "Office", "Words") == questions


@pytest.mark.parametrize(
    ("year", "code", "field", "name"),
    [
        (2012, "2300310565", "QA1_Comment", None),
        (2012, "2300310565", "QF1_Comment", "BRIDGEWATER"),
        (2010, "2300310565", "QA1_Comment", "BRIDGEWATER"),
        (2012, "0900310565", "QA1_Comment", "BRIDGEWATER"),
    ],
)
def test_names_on_other_rows_of_the_file_are_left_out(year, code, field, name):
    assert as_published("office_name", year, code, field, "BRIDGEWATER", "Words") == name


def test_a_build_without_the_comments_passes_and_one_that_lost_some_does_not():
    assert broken(table(), "comments_are_not_lost") == 0
    lost = table((2018, "0608100000", "C3", "San Mateo", "The only one left."))
    assert broken(lost, "comments_are_not_lost") == 1


def broken(con: duckdb.DuckDBPyConnection, rule: str) -> int:
    query = RULES[rule]["query"].replace("${object}", "survey_office_comments")
    con.execute("DROP MACRO regexp_like")  # answers.py runs the rules in plain DuckDB
    return con.sql(query).fetchall()[0][0]


@pytest.mark.parametrize(
    ("words", "found"), [("All zeros are true zeros.", 1), ("We don't keep this.", 0)]
)
def test_a_zero_that_the_office_confirms_may_not_be_read_as_no_answer(words, found):
    con = table((2018, "0608300000", "C4", "Santa Barbara", words))
    assert broken(con, "true_zeros_are_kept") == found


def test_a_state_whose_offices_are_not_found_breaks_the_rule():
    known = [(2018, f"06999{n:05}", "C3", "Office", "Words") for n in range(150)]
    unknown = [(2018, f"06888{n:05}", "C3", "Nowhere", "Words") for n in range(151)]
    assert broken(table(*known, *unknown), "offices_are_found") == 1
    assert broken(table(*known, *unknown[:140]), "offices_are_found") == 0


@pytest.mark.parametrize(("moved_down", "found"), [(6, 1), (5, 0)])
def test_a_list_of_comments_on_the_wrong_rows_breaks_the_rule(moved_down, found):
    """Each office names its own township, and in one year some of them stand one row too low."""
    comments = [
        (
            year,
            f"06999{n + (year == 2020 and n < 2 * moved_down):05}",
            "F1",
            "Office",
            f"Includes township {n}",
        )
        for year in (2018, 2020, 2022)
        for n in range(0, 40, 2)
    ]
    assert broken(table(*comments), "comments_stand_at_their_office") == found


def boxes(year: int) -> set[str]:
    """The questions of every comment column that we read from the survey's files of a year."""
    source = json.loads((answers.ROOT / "sources" / "survey_comments.json").read_text())
    read = [server["customProperties"][0]["value"] for server in source["servers"]]
    return {
        as_published("questions", year, "0608100000", field, "Office", "Words")
        for file in read
        if file["add"]["year"] == year
        for field in file["stack"]["field"]
    }


def test_every_topic_names_numbers_that_the_survey_table_has_and_no_question_has_two():
    con = duckdb.connect()
    topics = con.sql(f"FROM read_csv('{ASSETS / 'survey_comment_topics.csv'}')").fetchall()
    survey = json.loads((answers.ROOT / "sources" / "timeseries.json").read_text())
    names = {column["name"] for column in survey["schema"][0]["properties"]}
    filed_words = json.loads((answers.ROOT / "sources" / "survey_filed_words.json").read_text())
    all_comments = {
        col
        for col in filed_words["servers"][0]["customProperties"][0]["value"]["stack"]["question"]
        if col.endswith("_com")
    }
    survey_comments = json.loads((answers.ROOT / "sources" / "survey_comments.json").read_text())
    comments_by_year: dict[int, set[str]] = {}
    for server in survey_comments["servers"]:
        val = server["customProperties"][0]["value"]
        yr = val["add"]["year"]
        for field in val["stack"]["field"]:
            norm = re.sub(r"^Q", "", field)
            norm = re.sub(r"_?Comments?$", "", norm).rstrip("_")
            norm = re.sub(r"^([A-F])(\d+)_(?:[A-F])?(\d+)$", r"\1\2 to \1\3", norm)
            norm = {
                "B4567": "B4 to B7",
                "B9101112": "B9 to B12",
                "B15161718": "B15 to B18",
            }.get(norm, norm)
            comments_by_year.setdefault(yr, set()).add(norm)
    mapped_comments = set()
    for first, last, questions, topic, numbers, comment_col in topics:
        assert first <= last and topic, questions
        for pattern in (numbers or "").split(";"):
            found = [name for name in names if re.fullmatch(pattern.replace("*", ".*"), name)]
            assert found or not pattern, f"{questions} {first}: {pattern}"
        if comment_col:
            assert comment_col in all_comments, f"{questions} {first}: {comment_col}"
            mapped_comments.add(comment_col)
            for yr in range(first, last + 1, 2):
                assert questions in comments_by_year[yr], f"{yr} {questions}: {comment_col}"
    assert mapped_comments == all_comments
    for year in range(2010, 2026, 2):
        named = [questions for first, last, questions, *_ in topics if first <= year <= last]
        assert len(named) == len(set(named)), year
        # A comment box without a topic would drop out of the table. Each year also has one for the election as a whole.
        assert boxes(year) <= set(named), year
        whole = {
            (q, numbers, comment_col)
            for first, last, q, topic, numbers, comment_col in topics
            if first <= year <= last and "whole" in topic
        }
        assert len(whole) == 1
        [(whole_q, whole_numbers, whole_col)] = whole
        assert whole_q in boxes(year) and not whole_numbers and whole_col == "generalcomments_com"
        cols = [
            comment_col
            for first, last, _, _, _, comment_col in topics
            if first <= year <= last and comment_col
        ]
        assert len(cols) == len(set(cols)), year
    # Every *_com column in survey_moved_rows.csv must map in its row's year.
    moved_rows = con.sql(
        f"FROM read_csv('{answers.ROOT / 'sources' / 'survey_moved_rows.csv'}')"
    ).fetchall()
    for eavs_row_id, numbers_are_on, columns in moved_rows:
        yr = int((eavs_row_id or numbers_are_on).split("|")[0])
        for col in (columns or "").split(";"):
            col = col.lstrip("!")
            if col.endswith("_com"):
                hits = [
                    questions
                    for first, last, questions, _, _, comment_col in topics
                    if first <= yr <= last and comment_col == col
                ]
                assert len(hits) == 1, f"{yr} {col}: {hits}"


def test_old_comment_extract_skips_only_bare_null():
    con = table(
        (2018, "0608100000", "C3", "Office", " NuLl\t"),
        (2018, "0608100000", "C4", "Office", "The report says NULL."),
    )
    assert con.sql("SELECT comment FROM survey_office_comments").fetchall() == [
        ("The report says NULL.",)
    ]


def test_which_voters_an_office_counts_is_read_next_to_its_comment():
    """Question A2 of 2010 to 2016 had options to pick from. They belong to the same question as the comment on it."""
    source = json.loads((answers.ROOT / "sources" / "survey_comments.json").read_text())
    read = [server["customProperties"][0]["value"] for server in source["servers"]]
    options = {"QA2", "QA2c_Other", "A2", "A2c_Other"}
    found = [options & set(file["stack"]["field"]) & set(file["columns"]) for file in read]
    assert sum(len(fields) == 2 for fields in found) == 4
    for field in options:
        assert as_published("questions", 2016, "0608100000", field, "Office", "Words") == "A2"

    # "Other" says nothing by itself, and the words next to it are there too.
    where = source["schema"][0]["customProperties"][0]["value"]["where"]
    kept = f"SELECT {where} FROM (SELECT $1 AS field, $2 AS value) raw"
    con = duckdb.connect()
    con.execute(
        "CREATE MACRO regexp_like(text, pattern, flags := '') AS regexp_matches(text, pattern, flags)"
    )
    for field, words, expected in [
        ("QA2", "Active voters only", True),
        ("A2c_Other", "Canvass book", True),
        ("A2", "Other", False),
        ("QA11_Comment", "Other", True),
    ]:
        assert con.execute(kept, [field, words]).fetchone() == (expected,)
