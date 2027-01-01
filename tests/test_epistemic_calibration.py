"""Calibrate audit and survey evidence with small, explicit input records."""

import json
from pathlib import Path
import shutil

from conftest import source
import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from test_answer_guards import _empty, _run_docspec
from test_answer_tables import duck_sql

import answers

UNUSUAL = "survey_unusual_numbers"
FIELDS = ["signal_tier", "corroboration_anchor", "evidence_grade"]
CROSS_SOURCE = ("tier_2b_cross_source_divergence", "state_admin_mail", "E2")
REVIEWED = ("tier_2c_human_reviewed_unresolved", "manual_review", "E4")


@pytest.fixture(params=["duckdb", "docspec"])
def run_answer(request, tmp_path):
    def run(name, given, columns, keys):
        if request.param == "docspec":
            if shutil.which(answers.DOCSPEC) is None:
                pytest.skip("docspec binary not available")
            step, _ = answers.table_step(name)
            return _run_docspec(tmp_path, given, [step], [(name, columns, keys)])[name]

        with duckdb.connect(config={"threads": 1}) as con:
            con.execute("CREATE MACRO with_commas(n) AS format('{:,}', n)")
            for table, data in given.items():
                con.register(table, data)
            wanted = ", ".join(f'"{column}"' for column in columns)
            order = ", ".join(f'"{key}"' for key in keys)
            return (
                con.sql(f"SELECT {wanted} FROM ({duck_sql(name)}) ORDER BY {order}")
                .to_arrow_table()
                .to_pylist()
            )

    return run


def test_matching_mail_counts_do_not_escalate_but_a_planted_difference_does(run_answer):
    counties = ["53001", "53003", "53005", "53007"]
    offices = [
        {
            "eavs_row_id": f"office-{i}",
            "Year": 2024,
            "State_Abbr": "WA",
            "Jurisdiction_Name": f"Office {i}",
        }
        for i in range(4)
    ]
    surveys = source(
        "timeseries",
        [
            office
            | {
                "turnout_tot": 2000.0,
                "turnout_ed": 1050.0,
                "turnout_mail": 950.0,
                "mail_trans_tot": 1500.0,
                "mail_ret": 1000.0,
                "mail_count": 950.0,
                "mail_rej_tot": 50.0,
            }
            for office in offices
        ],
    )
    jurisdictions = surveys
    for column in ("canonical_geo_id", "county_fips_2020", "county_fips_2022"):
        jurisdictions = jurisdictions.append_column(column, pa.array(counties))
    office_signals = _empty(
        ints="Year other_surveys",
        floats="number usual_number lowest_other highest_other",
        strs="eavs_row_id question State_Abbr place_id place_name reason evidence",
    )
    plain_signals = office_signals.select(
        [
            "eavs_row_id",
            "question",
            "Year",
            "State_Abbr",
            "place_id",
            "place_name",
            "number",
            "evidence",
        ]
    )
    tables = {
        "timeseries": surveys,
        "timeseries_details": source(
            "timeseries_details", [{"eavs_row_id": o["eavs_row_id"]} for o in offices]
        ),
        "jurisdictions": jurisdictions,
        "county_deaths": _empty(ints="Year", floats="deaths", strs="county_fips"),
        "bridge_county_2020_2022": _empty(
            strs="county_fips_2020 county_fips_2022", floats="voter_share_of_2020_county"
        ),
        "survey_totals": duckdb.sql(duck_sql("survey_totals")).to_arrow_table(),
        "odd_numbers": office_signals,
        "few_active_voters": plain_signals,
        "lists_not_adding_up": plain_signals,
        "unusual_states": _empty(ints="Year", floats="number", strs="question State_Abbr evidence"),
        "state_mail_ballots": pa.table(
            {
                "Year": [2024] * 4,
                "county_fips_2022": counties,
                "state_admin_mail_source": ["wa_sos"] * 4,
                "state_admin_mail_sent": [1500.0] * 4,
                "state_admin_mail_returned": [1000.0, 1200.0, 1200.0, 1200.0],
                "state_admin_mail_accepted": [950.0] * 4,
                "state_admin_mail_rejected": [50.0] * 4,
            }
        ),
        "survey_inconsistent_numbers": pa.table(
            {
                "level": ["office"],
                "eavs_row_id": ["office-2"],
                "Year": [2024],
                "question": ["mail_ret"],
                "place_id": [counties[2]],
            }
        ),
        "doubtful_numbers": source(
            "doubtful_numbers",
            [
                {
                    "eavs_row_id": "office-3",
                    "Year": "2024",
                    "State_Abbr": "WA",
                    "question": "mail_ret",
                    "number": "1000",
                    "unusual": "The review could not settle the count.",
                }
            ],
        ),
    }
    columns = ["eavs_row_id", "question", "reason", "evidence", *FIELDS]
    rows = run_answer(UNUSUAL, tables, columns, ["eavs_row_id", "question"])
    assert [
        (r["eavs_row_id"], r["question"], r["reason"], *(r[c] for c in FIELDS)) for r in rows
    ] == [
        ("office-1", "mail_ret", "far_from_state_count", *CROSS_SOURCE),
        ("office-3", "mail_ret", "checked_one_by_one", *REVIEWED),
    ]
    assert "1,000" in rows[0]["evidence"] and "1,200" in rows[0]["evidence"]
    assert rows[1]["evidence"] == "The review could not settle the count."


@pytest.mark.parametrize(("field", "invalid"), list(zip(FIELDS, REVIEWED, strict=True)))
def test_known_words_rejects_a_mismatched_or_missing_evidence_value(field, invalid):
    rules = json.loads(answers.contract_path(UNUSUAL).read_text())["schema"][0]["quality"]
    [rule] = [rule for rule in rules if rule["id"] == "known_words"]
    good = {
        "level": "office",
        "eavs_row_id": "office-1",
        "reason": "far_from_state_count",
        "usual_number": 1000.0,
    }
    good.update(zip(FIELDS, CROSS_SOURCE, strict=True))
    candidates = pa.Table.from_pylist([good, good | {field: invalid}, good | {field: None}])
    with duckdb.connect(config={"threads": 1}) as con:
        query = rule["query"].replace("${object}", "calibration")
        for index, count in enumerate((0, 1, 1)):
            con.register("calibration", candidates.slice(index, 1))
            assert con.execute(query).fetchall() == [(count,)]


def test_audit_variances_keep_their_units_and_legacy_total(run_answer):
    tables = {
        "co_rla_contests": source(
            "co_rla_contests",
            [
                {"Year": 2022, "contest_name": "Governor"},
                {"Year": 2024, "contest_name": "President"},
            ],
        ),
        "co_rla_batches": source(
            "co_rla_batches", [{"Year": 2024, "variance": -3.0}, {"Year": 2024, "variance": 2.0}]
        ),
        "rhode_island_audits": pa.table(
            {
                "Year": [2024, 2024],
                "contest_name": ["President", "President"],
                "is_sum": [False, True],
                "variance": [0.0, -2.0],
            }
        ),
        "ga_rla_audits": source(
            "ga_rla_audits",
            [
                {
                    "Year": 2024,
                    "election": "general",
                    "county_fips_2022": "13001",
                    "contest": "President",
                    "votes_apart": -4.0,
                },
                {
                    "Year": 2024,
                    "election": "general",
                    "county_fips_2022": "13001",
                    "contest": "Senate",
                    "votes_apart": 6.0,
                },
            ],
        ),
        "nc_hand_counts_2024": source(
            "nc_hand_counts_2024",
            [
                {
                    "Year": 2024,
                    "county_fips_2022": "37001",
                    "sample": "1",
                    "contest": "President",
                    "difference": -1.0,
                },
            ],
        ),
        "nm_vr_audits": source(
            "nm_vr_audits",
            [
                {
                    "Year": 2024,
                    "election": "general",
                    "county_name": "Bernalillo",
                    "precinct": "1",
                    "contest": "President",
                    "votes_apart": 0.0,
                },
            ],
        ),
    }
    keys = ["Year", "State_Abbr"]
    columns = keys + [
        "batches",
        "variance",
        "manifest_abs_variance",
        "tally_abs_variance",
        "margin_abs_variance",
    ]
    result = run_answer("state_recount_audits", tables, columns, keys)
    assert [tuple(row[c] for c in columns) for row in result] == [
        (2022, "CO", 0, 0.0, None, None, None),
        (2024, "CO", 2, 5.0, 5.0, None, None),
        (2024, "GA", 1, 10.0, None, 10.0, None),
        (2024, "NC", 1, 1.0, None, 1.0, None),
        (2024, "NM", 1, 0.0, None, 0.0, None),
        (2024, "RI", 1, 2.0, None, None, 2.0),
    ]


def test_annual_marking_is_selected_without_replacing_the_historical_panel(tmp_path: Path):
    external = tmp_path / "external"
    external.mkdir()
    panel = external / "verified_voting_panel.parquet"
    annual = external / "verified_voting_2024.parquet"
    pq.write_table(pa.table({"Year": [2022, 2024], "State_Abbr": ["WA", "WA"]}), panel)
    pq.write_table(
        pa.table(
            {
                "Year": [2024],
                "State_Abbr": ["WA"],
                "verifier_ed_marking_method": ["Hand marked paper ballots and BMDs"],
                "verifier_has_barcode": [False],
                "verifier_has_day_standard": [True],
            }
        ),
        annual,
    )

    equipment = "verified_voting_equipment"
    marking = "verified_voting_marking"
    assert answers.source_files(equipment, tmp_path) == [panel]
    assert answers.source_files(marking, tmp_path) == [annual]
    assert answers.newest(answers.SOURCES[marking], [panel]) == [panel]

    def normalize(con, name, path):
        con.register("raw_equipment", pq.read_table(path))
        sql = answers.source_sql(name, [("raw_equipment", pq.read_schema(path), path)])
        return con.sql(sql).to_arrow_table().to_pylist()

    with duckdb.connect(config={"threads": 1}) as con:
        con.execute("CREATE MACRO regexp_like(s, p) AS regexp_matches(s, p)")
        old = normalize(con, equipment, panel)
        [new] = normalize(con, equipment, annual)
        [selected_marking] = normalize(con, marking, annual)
    measurements = (
        "verifier_ed_marking_method",
        "verifier_ed_tabulation",
        "verifier_has_barcode",
        "verifier_has_day_standard",
        "verifier_has_early_standard",
    )
    assert {row["Year"] for row in old} == {2022, 2024}
    assert all(row[column] is None for row in old for column in measurements)
    assert selected_marking["verifier_ed_marking_method"] == "Hand marked paper ballots and BMDs"
    assert [new[column] for column in measurements[2:]] == [False, True, None]
