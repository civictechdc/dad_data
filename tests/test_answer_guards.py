"""Negative-control tests for Wave 3 answer-table integrity and coverage guards."""

import csv
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import answers

I64, F64, STR, BOOL, D32 = pa.int64(), pa.float64(), pa.string(), pa.bool_(), pa.date32()


def _names(spec: str) -> list[str]:
    return spec.split()


MAIL_REJ_COLS = _names(
    "mail_rej_late mail_rej_postmark mail_rej_nomatchsign mail_rej_novotersign "
    "mail_rej_nowitnsign mail_rej_unofenvel mail_rej_missballot mail_rej_nosecrenvel "
    "mail_rej_multballot mail_rej_unsealenvel mail_rej_noaddress mail_rej_noreqdoc "
    "mail_rej_noeosign"
)
MAIL_COLS = (
    _names(
        "mail_trans_tot mail_ret mail_cure_tot mail_cure_count mail_inperprov "
        "mail_count mail_rej_tot mail_undel mail_spoil mail_unret"
    )
    + MAIL_REJ_COLS
)
BUDGET_OPCAP_NUMS = [
    col
    for col, spec in answers.SOURCES["mohr_mit_opcap"]["columns"].items()
    if (spec if isinstance(spec, str) else spec["rule"]) == "number"
]
REJ_OUTPUT_COLS = _names(
    "rej_postal_late rej_signature_mismatch rej_signature_missing "
    "rej_envelope_objective rej_other_admin"
)


def _empty(ints="", floats="", strs="", bools="", dates="", extra_floats=()) -> pa.Table:
    return pa.table(
        {
            **{c: pa.array([], I64) for c in _names(ints)},
            **{c: pa.array([], F64) for c in [*_names(floats), *extra_floats]},
            **{c: pa.array([], STR) for c in _names(strs)},
            **{c: pa.array([], BOOL) for c in _names(bools)},
            **{c: pa.array([], D32) for c in _names(dates)},
        }
    )


def _duck_sql(name: str) -> str:
    sql = answers.expand((answers.ROOT / "answers" / "tables" / f"{name}.sql").read_text())
    return (
        sql.replace("LEFT ANTI JOIN", "ANTI JOIN")
        .replace("* EXCEPT", "* EXCLUDE")
        .replace(" EXCEPT (", " EXCLUDE (")
        .replace("array_has_any(", "list_has_any(")
        .replace("make_array(", "list_value(")
    )


def _add_macros(con: duckdb.DuckDBPyConnection, *names: str) -> None:
    con.execute("CREATE MACRO regexp_like(text, pattern) AS regexp_matches(text, pattern)")
    con.execute("CREATE MACRO election_day(y) AS CAST(y || '-11-05' AS DATE)")
    for name in names:
        fn = json.loads((answers.ROOT / "functions" / name / "function.json").read_text())
        args = ", ".join(arg["name"] for arg in fn["arguments"])
        con.execute(f"CREATE MACRO {name}({args}) AS {fn['expression']}")


def _monroe_fl_2024_wrong_row_regex() -> str:
    with (answers.ROOT / "answers" / "assets" / "corrections.csv").open() as f:
        matches = [
            row
            for row in csv.DictReader(f)
            if row["erratum_id"] == "FL_2024_ZEROS_WHERE_THE_TOTAL_HAS_MORE"
            and row["Year"] == "2024"
            and row["State_Abbr"] == "FL"
            and row["FIPSCode"] == "1208700000"
            and row["action"] == "blank"
        ]
    assert len(matches) == 1
    assert matches[0]["columns"] == "mail_rej_nomatchsign"
    return "^(" + matches[0]["columns"].replace("*", ".*").replace(";", "|") + ")$"


def _fl_mail_rows() -> list[dict]:
    base = {c: 0.0 for c in MAIL_COLS} | {
        "Year": 2024,
        "State_Abbr": "FL",
        "mail_trans_tot": 1000.0,
        "mail_ret": 800.0,
        "mail_cure_tot": 10.0,
        "mail_cure_count": 2.0,
        "mail_inperprov": 0.0,
        "mail_count": 693.0,
        "mail_undel": 5.0,
        "mail_spoil": 2.0,
        "mail_unret": 193.0,
        "mail_rej_postmark": None,
        "wrong_row": None,
        "wrong_county": None,
    }

    def row(fips: str, name: str, **ov) -> dict:
        return base | {
            "eavs_row_id": f"2024|FL|{fips}",
            "FIPSCode": f"{fips}00000",
            "Jurisdiction_Name": f"{name} COUNTY",
            "county_fips_2022": fips,
            **ov,
        }

    unfiled_nulls = {
        c: None
        for c in MAIL_REJ_COLS
        if c not in ("mail_rej_late", "mail_rej_nomatchsign", "mail_rej_novotersign")
    }
    return [
        row(
            "12087",
            "MONROE",
            mail_rej_tot=107.0,
            mail_rej_late=53.0,
            mail_rej_nomatchsign=0.0,
            mail_rej_novotersign=9.0,
            wrong_row=_monroe_fl_2024_wrong_row_regex(),
        ),
        row(
            "12001",
            "ALACHUA",
            mail_rej_tot=50.0,
            mail_rej_late=20.0,
            mail_rej_nomatchsign=10.0,
            mail_rej_novotersign=5.0,
            **unfiled_nulls,
        ),
        row(
            "12003",
            "BAKER",
            mail_rej_tot=40.0,
            mail_rej_late=10.0,
            mail_rej_nomatchsign=5.0,
            mail_rej_novotersign=5.0,
            wrong_county="^(mail_rej_late|mail_rej_tot)$",
        ),
        row(
            "12005",
            "BAY",
            mail_rej_tot=60.0,
            mail_rej_late=10.0,
            mail_rej_nomatchsign=5.0,
            mail_rej_novotersign=4.0,
            mail_rej_unofenvel=2.0,
            wrong_row="^(mail_rej_unofenvel)$",
        ),
        row(
            "12007",
            "BRADFORD",
            mail_rej_tot=100.0,
            mail_rej_late=70.0,
            mail_rej_nomatchsign=50.0,
            mail_rej_novotersign=0.0,
            wrong_row="^(mail_rej_novotersign)$",
        ),
        row(
            "12009",
            "BREVARD",
            mail_rej_tot=80.0,
            mail_rej_late=20.0,
            mail_rej_nomatchsign=None,
            mail_rej_novotersign=10.0,
        ),
    ]


def _mail_inputs() -> dict[str, pa.Table]:
    mail_schema = pa.schema(
        [
            ("eavs_row_id", STR),
            ("Year", I64),
            ("State_Abbr", STR),
            ("FIPSCode", STR),
            ("Jurisdiction_Name", STR),
            ("county_fips_2022", STR),
            *[(c, F64) for c in MAIL_COLS],
            ("wrong_row", STR),
            ("wrong_county", STR),
        ]
    )
    return {
        "mail_ballots_by_status": _empty(
            ints="Year days",
            floats="ballots days_out",
            strs=(
                "election_id election_date State_Abbr county_fips_2022 county_name "
                "mail_channel issuance_regime source_granularity source_dataset_id defect"
            ),
            bools=(
                "is_requested is_issued is_mailed is_returned is_flagged is_cured "
                "is_substituted is_counted is_rejected is_undeliverable is_spoiled "
                "is_outstanding is_excluded_dropbox is_excluded_uocava is_all_suppressed"
            ),
        ),
        "north_carolina_mail_ballots": _empty(
            ints="Year returned_with_dates",
            strs="election_date county_fips_2022 county_name mail_channel",
            floats=(
                "ballots_requested ballots_sent ballots_returned ballots_flagged_defect "
                "ballots_cured ballots_substituted_in_person ballots_accepted "
                "ballots_rejected_total ballots_undeliverable ballots_spoiled_or_cancelled "
                "rej_postal_late rej_signature_mismatch rej_signature_missing "
                "rej_envelope_objective rej_other_admin share_arrived_by_t7 "
                "share_arrived_by_t3 share_arrived_by_t1 share_arrived_by_t0 "
                "share_arrived_post_eday median_send_to_return_days"
            ),
        ),
        "pennsylvania_mail_totals": _empty(
            ints="Year",
            strs="county_fips_2022 county_name election_type",
            floats="total_ballots returned_ballots recorded_ballots cancelled_ballots",
        ),
        "florida_mail_ballots": _empty(
            ints="Year",
            strs="election_number election_date county_fips_2022 county_name stat_type",
            floats="grand_total",
        ),
        "california_mail_ballots": _empty(
            ints="Year",
            strs="election county_fips_2022 county_name",
            floats=(
                "vbm_issued vbm_returned vbm_accepted vbm_rejected "
                "rej_not_received_on_time rej_non_matching_signature rej_no_voter_signature "
                "rej_ballot_missing_from_envelope rej_multiple_ballots_in_envelope "
                "rej_missing_or_incorrect_address rej_no_id_provided "
                "rej_voter_already_voted rej_contact_county_other"
            ),
        ),
        "mail_elections": _empty(strs="State_Abbr election_id label", dates="election_date"),
        "eavs_geo_bridge": _empty(strs="eavs_row_id county_fips_2022"),
        "jurisdictions": pa.Table.from_pylist(_fl_mail_rows(), schema=mail_schema),
    }


def _budget_inputs() -> dict[str, pa.Table]:
    county_meta = (("01001", "AUTAUGA"), ("01003", "BALDWIN"), ("01005", "BARBOUR"))
    gen_rows = [
        {
            "Year": year,
            "State_Abbr": "AL",
            "county_fips_2022": fips,
            "county_fips_2020": fips,
            "jurisdiction_name": name,
            "jurisdiction_type": "county",
            "total_expenditure": 2500.0,
        }
        for fips, name in county_meta
        for year in (2021, 2022, 2023, 2024)
    ]

    def cr(year: int, fips: str, voters: float, active: float | None, turnout: float | None):
        return {
            "Year": year,
            "State_Abbr": "AL",
            "county_fips_2022": fips,
            "regist_tot_jump_flag": False,
            "voters": voters,
            "regist_actv": active,
            "turnout_tot": turnout,
            "wrong_answer": None,
        }

    cr_rows = [
        # 01001: 89% coverage (<90% threshold) -> both active and turnout suppressed.
        *[cr(y, "01001", 890.0, 890.0, 600.0) for y in (2022, 2024)],
        *[cr(y, "01001", 110.0, None, None) for y in (2022, 2024)],
        # 01003: exact 90% boundary -> kept.
        *[cr(y, "01003", 900.0, 900.0, 700.0) for y in (2022, 2024)],
        *[cr(y, "01003", 100.0, None, None) for y in (2022, 2024)],
        # 01005: 100% active, 85% turnout in 2024 -> active kept, 4yr ballots NULL.
        cr(2022, "01005", 1000.0, 1000.0, 650.0),
        cr(2024, "01005", 850.0, 850.0, 600.0),
        cr(2024, "01005", 150.0, 150.0, None),
    ]
    return {
        "dim_county_2022": pa.table(
            {
                "county_fips_2022": [f for f, _ in county_meta],
                "county_name": [f"{n.title()} County" for _, n in county_meta],
            }
        ),
        "mohr_general_finance": pa.Table.from_pylist(gen_rows),
        "mohr_mit_opcap": _empty(
            ints="Year",
            strs="State_Abbr county_fips_2022 county_fips_2020 county",
            extra_floats=BUDGET_OPCAP_NUMS,
        ),
        "ca_sco": _empty(
            ints="Year fiscal_year",
            strs="county_fips_2022 county_fips_2020 county_name",
            floats=(
                "total_election_expenditure general_fund_expenditure special_revenue_expenditure "
                "capital_projects_expenditure debt_service_expenditure permanent_fund_expenditure"
            ),
        ),
        "general_government_spending": _empty(
            ints="Year", strs="State_Abbr county_fips_2022 place_type", floats="spending"
        ),
        "state_audit_budgets": _empty(
            ints="Year fiscal_year",
            strs=(
                "State_Abbr county_fips_2022 county_fips_2020 source_system "
                "coa_scope_grade tier revenue_source flag"
            ),
            floats="total operating capital",
            bools="adds_up",
        ),
        "ct_county_shares": _empty(ints="counties", strs="county_fips_2022 county_fips_2020"),
        "county_finances": _empty(
            ints="Year",
            strs="county_fips_2022 alfin_survey_kind alfin_unit_scope",
            floats="alfin_code89_general_gov_usd alfin_total_direct_exp_usd",
            bools="alfin_has_county_gov",
        ),
        "county_rows": pa.Table.from_pylist(
            cr_rows,
            schema=pa.schema(
                [
                    ("Year", I64),
                    ("State_Abbr", STR),
                    ("county_fips_2022", STR),
                    ("regist_tot_jump_flag", pa.bool_()),
                    ("voters", F64),
                    ("regist_actv", F64),
                    ("turnout_tot", F64),
                    ("wrong_answer", STR),
                ]
            ),
        ),
        "state_errors": _empty(ints="Year", strs="State_Abbr", bools="turnout_error"),
        "county_errors": _empty(
            ints="Year",
            strs="State_Abbr county_fips_2022",
            bools="turnout_error registration_error",
        ),
    }


def _polling_inputs() -> dict[str, pa.Table]:
    """County rows, and the county totals that `county_totals` makes from them."""
    fields = _names(
        "regist_actv turnout_tot turnout_ed turnout_ev turnout_mail turnout_allmail "
        "precinct_tot pollplace_ed_tot pollplace_ev_tot pworker_tot"
    )
    specs = [
        # (fips, voters, regist_actv, turnout_tot, ed, ev, mail, allmail, prec, sites, ev_sites, workers)
        ("01001", 850.0, 850.0, 500.0, 250.0, 150.0, 100.0, None, 10.0, 5.0, 2.0, 25.0),
        ("01001", 150.0, *([None] * 10)),
        ("01003", 920.0, 920.0, 600.0, 300.0, 200.0, 100.0, None, 12.0, 6.0, 2.0, 30.0),
        ("01003", 80.0, *([None] * 10)),
        ("01005", 950.0, 950.0, 400.0, 0.0, 0.0, 0.0, 400.0, 10.0, 0.0, 0.0, 10.0),
        ("01005", 50.0, 50.0, 40.0, 40.0, 0.0, 0.0, 0.0, 2.0, 2.0, 0.0, 4.0),
        # 01007: 100% sites & active, only 15% election_day -> voters_per_site NULL.
        ("01007", 850.0, 850.0, 500.0, None, None, None, None, 10.0, 8.0, None, None),
        ("01007", 150.0, 150.0, 100.0, 60.0, None, None, None, 2.0, 2.0, None, None),
        # 01009: 850v office has impossible_sites (850/100 < 20) -> sites/ratios NULL.
        ("01009", 850.0, 850.0, 500.0, 300.0, None, None, None, 10.0, 100.0, None, None),
        ("01009", 150.0, 150.0, 100.0, 60.0, None, None, None, 2.0, 2.0, None, None),
        # 01011: the second office's sites and mail voters are marked as wrong, 5% of the county -> no totals of them.
        ("01011", 950.0, 950.0, 500.0, 300.0, 100.0, 100.0, None, 10.0, 6.0, 1.0, 30.0),
        ("01011", 50.0, 50.0, 30.0, 20.0, 5.0, 0.0, None, 1.0, 1.0, 1.0, 2.0),
        # 01013: only the 0 mail voters are marked; the all-mail voters stand.
        ("01013", 1000.0, 1000.0, 700.0, 100.0, 0.0, 0.0, 600.0, 10.0, 5.0, 1.0, 30.0),
    ]
    marks = {
        ("01011", 50.0): "^(pollplace_ed_tot|turnout_mail)$",
        ("01013", 1000.0): "^turnout_mail$",
    }
    rows = [
        {
            "Year": 2024,
            "State_Abbr": "AL",
            "county_fips_2022": fips,
            "voters": voters,
            "wrong_answer": marks.get((fips, voters)),
        }
        | dict(zip(fields, vals, strict=True))
        for fips, voters, *vals in specs
    ]

    def total(offices: list[dict], field: str) -> float | None:
        answered = [o for o in offices if o[field] is not None]
        if sum(o["voters"] for o in answered) < 0.9 * sum(o["voters"] for o in offices):
            return None
        return sum(o[field] for o in answered)

    totals = []
    for fips in dict.fromkeys(row["county_fips_2022"] for row in rows):
        offices = [row for row in rows if row["county_fips_2022"] == fips]
        totals.append(
            {"Year": 2024, "State_Abbr": "AL", "county_fips_2022": fips}
            | {f"eavs_{field}": total(offices, field) for field in fields}
        )
    return {
        "county_rows": pa.Table.from_pylist(rows),
        "county_totals": pa.Table.from_pylist(totals),
    }


def _district_inputs() -> dict[str, pa.Table]:
    def ct_row(state: str, fips: str, excl: float = 0.0) -> dict:
        return {
            "Year": 2024,
            "State_Abbr": state,
            "county_fips_2022": fips,
            "excluded_share": excl,
            "eavs_turnout_tot": 700.0,
            "eavs_regist_tot": 1000.0,
            "eavs_mail_trans_tot": 250.0,
            "eavs_mail_ret": 200.0,
            "eavs_mail_count": 190.0,
            "eavs_mail_rej_tot": 10.0,
            "eavs_turnout_mail": 190.0,
            "prov_outcomes": 50.0,
            "prov_outcomes_rejected": 5.0,
            "eavs_remov_tot": 40.0,
        }

    sr_fields = _names("turnout_tot regist_tot mail_ret mail_rej_tot prov_tot prov_rej remov_tot")
    sr_defaults = (700.0, 1000.0, 200.0, 10.0, 100.0, 5.0, 50.0)
    sr_specs = [
        # AK: exact 90% pairwise mail (10/1000), 89% prov (dropped), 10% purge (dropped), 100% turnout.
        ("AK", 100.0, 40.0, 100.0, 1000.0, None, 100.0, 5.0, 10.0),
        ("AK", 110.0, 80.0, 110.0, 100.0, 1.0, 100.0, None, None),
        ("AK", 790.0, 620.0, 790.0, 900.0, 9.0, 100.0, 5.0, None),
        *((st, 1000.0, *sr_defaults) for st in ("WY", "VT", "DE", "ND", "DC")),
    ]
    sr_rows = [
        {"Year": 2024, "State_Abbr": st, "voters": voters} | dict(zip(sr_fields, vals, strict=True))
        for st, voters, *vals in sr_specs
    ]
    for row in sr_rows:
        counted = None if row["prov_rej"] is None else row["prov_tot"] - row["prov_rej"]
        row |= {"prov_countfull": counted, "prov_countpart": None, "prov_oth": None}
        row |= {"mail_trans_tot": row["mail_ret"], "mail_count": None, "turnout_mail": None}

    ts_cols = {
        c: (I64 if k == "year" else F64 if k == "number" else STR)
        for c, k in answers.SOURCES["timeseries"]["columns"].items()
    } | {
        "county_fips_2022": STR,
        "canonical_geo_id": STR,
        "geo_resolution": STR,
        "wrong_row": STR,
        "registration_conflict": pa.bool_(),
    }
    j_base = {c: None for c in ts_cols} | {
        "Year": 2024,
        "geo_resolution": "municipality_single_county",
        "registration_conflict": False,
        "turnout_tot": 600.0,
        "regist_tot": 1000.0,
        "mail_ret": 200.0,
        "mail_rej_tot": 4.0,
        "prov_tot": 50.0,
        "prov_countfull": 48.0,
        "prov_rej": 2.0,
        "remov_tot": 20.0,
    }
    town_specs = [
        ("ME", "2300500001", "23005", "2301"),
        ("ME", "2300500002", "23005", "2301"),
        ("ME", "2300700001", "23007", "2302"),
        ("ME", "2300900001", "23009", "2303"),
        ("ME", "2301100001", "23011", "2304"),
        ("ME", "2301300001", "23013", "2305"),
        ("RI", "4400100001", "44001", "4401"),
    ]

    def serr(state: str, **ov) -> dict:
        return {
            "Year": 2024,
            "State_Abbr": state,
            "turnout_error": False,
            "mail_swap": False,
            "zero_mail_rejections": False,
            "zero_removals": False,
        } | ov

    def cerr(state: str, fips: str, **ov) -> dict:
        return {
            "Year": 2024,
            "State_Abbr": state,
            "county_fips_2022": fips,
            "turnout_error": False,
            "mail_swap": False,
            "registration_error": False,
        } | ov

    def cd_row(cd: str, state: str, county: str, whole=False, basis="block_vap_2020") -> dict:
        return {
            "congress": 119,
            "cd_geoid": cd,
            "State_Abbr": state,
            "county": county,
            "weight_basis": basis,
            "share": 1.0,
            "weight": 100.0,
            "is_split": False,
            "is_whole_state": whole,
        }

    al_fips = ("01001", "01003", "01005", "01007", "01009")
    at_large = (
        ("AK", "0200"),
        ("WY", "5600"),
        ("VT", "5000"),
        ("DE", "1000"),
        ("ND", "3800"),
        ("DC", "1198"),
    )
    me_cds = (
        ("2301", "23005"),
        ("2302", "23007"),
        ("2303", "23009"),
        ("2304", "23011"),
        ("2305", "23013"),
    )
    counties = [ct_row("AL", f, 0.10 if f == "01009" else 0.0) for f in al_fips]
    counties += [ct_row("MS", "28001"), ct_row("DC", "11001"), ct_row("ME", "23013")]
    return {
        "county_totals": pa.Table.from_pylist(counties),
        "county_rates": pa.Table.from_pylist(
            [
                {k: row[k] for k in ("Year", "State_Abbr", "county_fips_2022")}
                | {"rate": "rejected", "part": row["eavs_mail_rej_tot"]}
                | {"whole": row["eavs_mail_ret"]}
                for row in counties
            ]
        ),
        "state_rows": pa.Table.from_pylist(sr_rows),
        "state_unmarked_rows": pa.Table.from_pylist(sr_rows),
        "jurisdictions": pa.Table.from_pylist(
            [
                j_base
                | {
                    "State_Abbr": st,
                    "FIPSCode": fips10,
                    "county_fips_2022": county,
                    "canonical_geo_id": fips10,
                }
                for st, fips10, county, _ in town_specs
            ],
            schema=pa.schema(ts_cols),
        ),
        "state_errors": pa.Table.from_pylist(
            [
                serr("WY", mail_swap=True),
                serr("VT", zero_mail_rejections=True),
                serr("DE", zero_removals=True),
                serr("ND", turnout_error=True),
                serr("MS", turnout_error=True, zero_mail_rejections=True, zero_removals=True),
                serr("RI", turnout_error=True, zero_mail_rejections=True, zero_removals=True),
            ]
        ),
        "county_errors": pa.Table.from_pylist(
            [
                cerr("AL", "01003", mail_swap=True),
                cerr("AL", "01005", turnout_error=True),
                cerr("AL", "01007", registration_error=True),
                cerr("DC", "11001", turnout_error=True, mail_swap=True, registration_error=True),
                cerr("ME", "23007", mail_swap=True),
                cerr("ME", "23009", turnout_error=True),
                cerr("ME", "23011", registration_error=True),
            ]
        ),
        "office_errors": pa.Table.from_pylist(
            [
                {
                    "Year": 2024,
                    "State_Abbr": "ME",
                    "canonical_geo_id": "2300500001",
                    "fips_10_digit": "2300500001",
                    "registration_error": True,
                    "mail_swap": False,
                    "turnout_error": True,
                },
                {
                    "Year": 2024,
                    "State_Abbr": "ME",
                    "canonical_geo_id": "2301300001",
                    "fips_10_digit": "2301300001",
                    "registration_error": True,
                    "mail_swap": False,
                    "turnout_error": False,
                },
            ]
        ),
        "county_districts": pa.Table.from_pylist(
            [
                *(cd_row(f"010{i}", "AL", f) for i, f in enumerate(al_fips, 1)),
                cd_row("2801", "MS", "28001"),
                *(
                    cd_row(cd, st, f"{cd[:2]}001", whole=True, basis="statewide_at_large")
                    for st, cd in at_large
                ),
                *(cd_row(cd, "ME", f) for cd, f in me_cds),
                cd_row("4401", "RI", "44001"),
            ]
        ),
        "town_districts": pa.Table.from_pylist(
            [
                {
                    "congress": 119,
                    "Year": 2024,
                    "cd_geoid": cd,
                    "canonical_geo_id": fips10,
                    "share": 1.0,
                    "adults": 100.0,
                    "is_split": False,
                    "is_small": False,
                }
                for _, fips10, _, cd in town_specs
            ]
        ),
        "precinct_county_districts": _empty(
            ints="Year congress",
            strs="cd_geoid State_Abbr county weight_basis",
            floats="share weight",
            bools="is_split is_whole_state is_complete",
        ),
    }


def _assert_mail_guards(rows: dict[str, dict]) -> None:
    monroe = rows["12087"]
    assert monroe["stage_8_rejected_total"] == 107.0
    assert [monroe[c] for c in REJ_OUTPUT_COLS] == [53.0, None, 9.0, 0.0, None]
    assert monroe["signature_mismatch_share_of_returned"] is None

    unfiled = rows["12001"]
    assert [unfiled[c] for c in REJ_OUTPUT_COLS] == [20.0, 10.0, 5.0, 0.0, 15.0]

    for fips, expect_total in (("12003", None), ("12007", 100.0)):
        rec = rows[fips]
        assert rec["stage_8_rejected_total"] == expect_total
        assert all(rec[c] is None for c in REJ_OUTPUT_COLS)

    env = rows["12005"]
    assert [env[c] for c in REJ_OUTPUT_COLS] == [10.0, 5.0, 4.0, None, None]

    # Uncorrected jurisdictions.sql-blanked NULL in single-col signature stays NULL (not 0.0).
    j_null = rows["12009"]
    assert [j_null[c] for c in REJ_OUTPUT_COLS] == [20.0, None, 10.0, 0.0, None]


def _assert_budget_guards(rows: dict[str, dict]) -> None:
    partial = rows["01001"]
    assert partial["eavs_active_voters"] is None
    assert partial["eavs_fed_general_ballots_4yr"] is None
    assert partial["cycle4_total_spend_per_active_voter"] is None
    assert partial["cycle4_operating_spend_per_fed_general_ballot"] is None
    assert partial["is_headline_comparable"] is False

    exact90 = rows["01003"]
    assert exact90["eavs_active_voters"] == 900.0
    assert exact90["eavs_fed_general_ballots_4yr"] == 1400.0
    assert exact90["cycle4_total_spend_per_active_voter"] == pytest.approx(10000.0 / 4.0 / 900.0)
    assert exact90["is_headline_comparable"] is True

    turnout_partial = rows["01005"]
    assert turnout_partial["eavs_active_voters"] == 1000.0
    assert turnout_partial["eavs_fed_general_ballots_4yr"] is None
    assert turnout_partial["cycle4_operating_spend_per_fed_general_ballot"] is None
    assert turnout_partial["cycle4_total_spend_per_active_voter"] == pytest.approx(2.5)
    assert turnout_partial["is_headline_comparable"] is True


def _assert_polling_guards(rows: dict[str, dict]) -> None:
    poll_metrics = _names(
        "active turnout election_day early mail precincts sites "
        "early_sites workers voters_per_site active_per_site"
    )
    partial = rows["01001"]
    for col in poll_metrics:
        assert partial[col] is None, f"01001.{col} should be NULL under 85% coverage"
    assert partial["modes_add_up"] is False

    full = rows["01003"]
    assert [full[c] for c in poll_metrics[:9]] == [
        920.0,
        600.0,
        300.0,
        200.0,
        100.0,
        12.0,
        6.0,
        2.0,
        30.0,
    ]
    assert full["voters_per_site"] == pytest.approx(50.0)
    assert full["active_per_site"] == pytest.approx(920.0 / 6.0)

    all_mail = rows["01005"]
    assert all_mail["sites"] == 2.0
    assert all_mail["voters_per_site"] == pytest.approx(20.0)
    assert all_mail["active_per_site"] == pytest.approx(25.0)

    one_sided = rows["01007"]
    assert (one_sided["sites"], one_sided["active"]) == (10.0, 1000.0)
    assert one_sided["active_per_site"] == pytest.approx(100.0)
    assert one_sided["election_day"] is None
    assert one_sided["voters_per_site"] is None

    impossible_drop = rows["01009"]
    assert (impossible_drop["active"], impossible_drop["turnout"]) == (1000.0, 600.0)
    assert all(impossible_drop[c] is None for c in ("sites", "voters_per_site", "active_per_site"))

    marked = rows["01011"]
    assert (marked["sites"], marked["mail"], marked["turnout"]) == (None, None, 530.0)
    assert marked["voters_per_site"] == pytest.approx(50.0)
    assert rows["01013"]["mail"] == 600.0


def _assert_district_guards(by_key: dict[tuple[str, str], dict]) -> None:
    # At-large state AK (choice=4): exact 90% pairwise mail (10/1000), 89% prov & 10% purge dropped.
    assert by_key[("0200", "mail_rejection_rate")]["cd_metric_point_safe"] == pytest.approx(0.01)
    assert ("0200", "provisional_rejection_rate") not in by_key
    assert ("0200", "purge_rate") not in by_key
    assert by_key[("0200", "turnout_rate_registered")]["cd_metric_point_safe"] == pytest.approx(
        0.74
    )

    all_metrics = (
        "mail_rejection_rate",
        "provisional_rejection_rate",
        "purge_rate",
        "turnout_rate_registered",
    )
    assert all(("0101", m) in by_key for m in all_metrics)
    for dropped, kept in (
        (("5600", "mail_rejection_rate"), ("5600", "turnout_rate_registered")),
        (("5000", "mail_rejection_rate"), ("5000", "purge_rate")),
        (("1000", "purge_rate"), ("1000", "mail_rejection_rate")),
        (("3800", "turnout_rate_registered"), ("3800", "purge_rate")),
        (("0102", "mail_rejection_rate"), ("0102", "turnout_rate_registered")),
        (("0103", "turnout_rate_registered"), ("0103", "mail_rejection_rate")),
        (("0104", "purge_rate"), ("0104", "turnout_rate_registered")),
        (("0105", "purge_rate"), ("0105", "mail_rejection_rate")),
        (("2302", "mail_rejection_rate"), ("2302", "turnout_rate_registered")),
        (("2303", "turnout_rate_registered"), ("2303", "purge_rate")),
        (("2304", "purge_rate"), ("2304", "turnout_rate_registered")),
    ):
        assert dropped not in by_key
        assert kept in by_key

    # State errors on county (2801) & town (4401), plus DC (1198) county_errors must NOT fall back to choice=4.
    for cd in ("2801", "4401", "1198"):
        assert (cd, "provisional_rejection_rate") in by_key
        assert all((cd, m) not in by_key for m in all_metrics if m != "provisional_rejection_rate")

    # Town office registration_error & turnout_error mask only 1 of 2 towns -> sibling stays intact (50% answered).
    for metric in ("purge_rate", "turnout_rate_registered"):
        assert by_key[("2301", metric)]["cd_metric_point_safe"] is None
        assert by_key[("2301", metric)]["answered_people_share"] == pytest.approx(0.5)
    assert by_key[("2301", "mail_rejection_rate")]["cd_metric_point_safe"] is not None

    # Town CD 2305 with all towns suppressed by office_errors must NOT fall back to county_totals (choice=3).
    assert ("2305", "purge_rate") not in by_key
    assert by_key[("2305", "turnout_rate_registered")]["cd_aggregation_grain"] == "vcu_town"


def _load_duck(con: duckdb.DuckDBPyConnection, tables: dict[str, pa.Table]) -> None:
    for name, table in tables.items():
        con.register(f"in_{name}", table)
        con.execute(f"CREATE TABLE {name} AS SELECT * FROM in_{name}")


def test_mail_lifecycle_funnel_respects_wrong_row_and_wrong_county() -> None:
    con = duckdb.connect()
    _add_macros(con, "unless", "share", "reported")
    _load_duck(con, _mail_inputs())
    con.execute(f"CREATE TABLE mail_ballot_totals AS {_duck_sql('mail_ballot_totals')}")
    con.execute(
        f"CREATE TABLE mail_lifecycle_funnel_7state AS {_duck_sql('mail_lifecycle_funnel_7state')}"
    )
    cur = con.execute("SELECT * FROM mail_lifecycle_funnel_7state")
    cols = [d[0] for d in cur.description]
    rows = {
        r[cols.index("county_fips_2022")]: dict(zip(cols, r, strict=True)) for r in cur.fetchall()
    }
    _assert_mail_guards(rows)


def test_county_election_budgets_harmonized_gates_partial_voter_coverage() -> None:
    con = duckdb.connect()
    _add_macros(
        con, "unless", "few_answered", "material_blank", "budget_tier", "budget_rank", "code"
    )
    _load_duck(con, _budget_inputs())
    con.execute(f"CREATE TABLE budgets AS {_duck_sql('county_election_budgets_harmonized')}")
    cur = con.execute('SELECT * FROM budgets WHERE "Year" = 2024')
    cols = [d[0] for d in cur.description]
    rows = {
        r[cols.index("county_fips_2022")]: dict(zip(cols, r, strict=True)) for r in cur.fetchall()
    }
    _assert_budget_guards(rows)


def test_county_polling_places_gates_partial_voter_coverage() -> None:
    con = duckdb.connect()
    _add_macros(
        con, "unless", "share", "few_answered", "material_blank", "reported", "impossible_sites"
    )
    _load_duck(con, _polling_inputs())
    con.execute(f"CREATE TABLE polling AS {_duck_sql('county_polling_places')}")
    cur = con.execute("SELECT * FROM polling")
    cols = [d[0] for d in cur.description]
    rows = {
        r[cols.index("county_fips_2022")]: dict(zip(cols, r, strict=True)) for r in cur.fetchall()
    }
    _assert_polling_guards(rows)


def test_district_rates_pairwise_coverage_and_error_guards() -> None:
    con = duckdb.connect(config={"threads": 1})
    functions = _names(
        "unless steady code few_answered provisional_outcomes impossible_mail counted_as_sent mail_rejections_unsure"
    )
    _add_macros(con, *functions)
    _load_duck(con, _district_inputs())
    con.execute(f"CREATE TABLE rates AS {_duck_sql('district_rates')}")
    cur = con.execute("SELECT * FROM rates")
    cols = [d[0] for d in cur.description]
    by_key = {
        (r[cols.index("cd_geoid")], r[cols.index("metric_name")]): dict(zip(cols, r, strict=True))
        for r in cur.fetchall()
    }
    _assert_district_guards(by_key)


def _run_docspec(
    work: Path,
    tables: dict[str, pa.Table],
    steps: list[dict],
    outputs: list[tuple[str, list[str], list[str]]],
) -> dict[str, list[dict]]:
    inputs = []
    for name, table in tables.items():
        path = work / f"{name}.parquet"
        pq.write_table(table, path)
        inputs.append({"kind": "parquet", "name": name, "path": str(path.resolve())})
    out_specs = [
        {
            "name": name,
            "path": str((work / f"out_{name}.parquet").resolve()),
            "sql": f"SELECT {', '.join(f'"{c}"' for c in cols)}, {', '.join(f'"{k}" AS sort_{i}' for i, k in enumerate(keys))} FROM {name}",
            "settings": {
                "profile": "whole",
                "row_group_rows": 65536,
                "order_by": [f"sort_{i}" for i in range(len(keys))],
                "columns": cols,
                "dictionary_columns": [],
                "delta_columns": [],
                "key_column": None,
                "created_by": "dad_data",
                "footer_limit": 1 << 20,
            },
        }
        for name, cols, keys in outputs
    ]
    spec = {
        "id": f"guards_{sha256(','.join(n for n, _, _ in outputs).encode()).hexdigest()[:8]}",
        "scratch": str(work.resolve()),
        "functions": [{"path": str(answers.ROOT / "functions")}],
        "inputs": inputs,
        "steps": steps,
        "outputs": out_specs,
    }
    spec_path = work / "job.json"
    spec_path.write_text(json.dumps(spec))
    done = subprocess.run(
        [
            answers.DOCSPEC,
            "--limits",
            str(answers.HERE / "limits.json"),
            "job",
            "--spec",
            str(spec_path),
        ],
        check=False,
        cwd=answers.ROOT,
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr + done.stdout
    return {name: pq.read_table(work / f"out_{name}.parquet").to_pylist() for name, _, _ in outputs}


def test_docspec_datafusion_executes_guarded_answer_tables(tmp_path: Path) -> None:
    if shutil.which(answers.DOCSPEC) is None:
        pytest.skip("docspec binary not available")

    def sql(name: str) -> str:
        return answers.expand((answers.ROOT / "answers" / "tables" / f"{name}.sql").read_text())

    def contract_out(name: str) -> tuple[str, list[str], list[str]]:
        declared = answers.contract_columns(name)
        keys = [
            c["name"]
            for c in sorted(
                (c for c in declared if c.get("primaryKey")),
                key=lambda c: c["primaryKeyPosition"],
            )
        ]
        return name, [c["name"] for c in declared], keys

    mail_dir = tmp_path / "mail"
    mail_dir.mkdir()
    mail_out = _run_docspec(
        mail_dir,
        _mail_inputs(),
        [
            {"name": "mail_ballot_totals", "sql": sql("mail_ballot_totals")},
            {"name": "mail_lifecycle_funnel_7state", "sql": sql("mail_lifecycle_funnel_7state")},
        ],
        [contract_out("mail_lifecycle_funnel_7state")],
    )
    _assert_mail_guards(
        {r["county_fips_2022"]: r for r in mail_out["mail_lifecycle_funnel_7state"]}
    )

    poll_dir = tmp_path / "poll"
    poll_dir.mkdir()
    poll_cols = _names(
        "Year county_fips_2022 active turnout election_day early mail precincts "
        "early_sites workers sites voters_per_site active_per_site modes_add_up"
    )
    poll_out = _run_docspec(
        poll_dir,
        _polling_inputs(),
        [{"name": "county_polling_places", "sql": sql("county_polling_places")}],
        [("county_polling_places", poll_cols, ["Year", "county_fips_2022"])],
    )
    _assert_polling_guards({r["county_fips_2022"]: r for r in poll_out["county_polling_places"]})

    budget_dir = tmp_path / "budget"
    budget_dir.mkdir()
    budget_out = _run_docspec(
        budget_dir,
        _budget_inputs(),
        [
            {
                "name": "county_election_budgets_harmonized",
                "sql": sql("county_election_budgets_harmonized"),
            }
        ],
        [contract_out("county_election_budgets_harmonized")],
    )
    _assert_budget_guards(
        {
            r["county_fips_2022"]: r
            for r in budget_out["county_election_budgets_harmonized"]
            if r["Year"] == 2024
        }
    )

    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    dist_cols = _names(
        "Year congress cd_geoid metric_name aggregation_mode weight_basis n_counties_total "
        "n_unsplit_counties n_split_counties exact_share has_split_counties "
        "requires_manski_bounds answered_people_share cd_metric_lower cd_metric_weighted_est "
        "cd_metric_upper manski_bound_width cd_denom_weighted_est cd_metric_point_safe "
        "cd_aggregation_grain vcu_unit_count das_small_area_risk_flag"
    )
    dist_out = _run_docspec(
        dist_dir,
        _district_inputs(),
        [{"name": "district_rates", "sql": sql("district_rates")}],
        [("district_rates", dist_cols, ["Year", "congress", "cd_geoid", "metric_name"])],
    )
    _assert_district_guards(
        {(r["cd_geoid"], r["metric_name"]): r for r in dist_out["district_rates"]}
    )
