"""Unit, parity, standalone, and negative-control tests for native state_survey_ratios."""

from __future__ import annotations

import ast
import json
import logging
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
import pytest
from test_answer_tables import add_functions, answer_sql

import answers
from functions._eavs_core.topic_helpers import (
    LIST_MAINTENANCE_METHODOLOGY_NOTE,
    extract_valid_years,
)
from functions.state_survey_ratios.equipment import (
    _compute_in_person_turnout,
)
from functions.state_survey_ratios.rules import (
    KEYS,
    MIN_ANSWERED,
    run_state_survey_ratios,
    without_partial_counts,
)
from functions.state_survey_ratios.topics import (
    compute_confirmation_notice_state_ratios,
)
from functions.state_survey_ratios.uocava import (
    _is_statewide_uocava_geo,
    compute_uocava_metrics,
    detect_uocava_cross_item_anomalies,
    detect_uocava_structural_quarantine,
)

HERE = Path(__file__).resolve().parents[1]
SSR_DIR = HERE / "functions" / "state_survey_ratios"
NRS_DIR = HERE / "functions" / "notice_reason_shares"
CORE_DIR = HERE / "functions" / "_eavs_core"
TABLE: dict = json.loads(
    (HERE / "answers" / "tables" / "state_survey_ratios.json").read_text(encoding="utf-8")
)
TABLE_COLUMNS: list[str] = TABLE["parameters"]["columns"]


def _row(year: int, abbr: str, fips: str, name: str, **overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "eavs_row_id": f"{year}|{abbr}|{fips}",
        "Year": year,
        "State_Abbr": abbr,
        "State_Full": abbr,
        "FIPSCode": fips,
        "Jurisdiction_Name": name,
        "regist_tot": 1000.0,
        "regist_actv": 850.0,
        "turnout_tot": 700.0,
        "turnout_ed": 350.0,
        "turnout_ev": 150.0,
        "turnout_mail": 200.0,
        "mail_ret": 200.0,
        "mail_impossible": False,
    }
    base.update(overrides)
    return base


def _build_full_fixture() -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build 2020/2022/2024 multi-state survey and wide sentinel matrix covering every rule."""
    ga_common: dict[str, object] = {
        "trans_tot": 100.0,
        "retrn_tot": 80.0,
        "count_tot": 70.0,
        "rej_tot": 10.0,
        "rej_late_tot": 4.0,
        "rej_sign_tot": 3.0,
        "fpca_tot": 20.0,
        "fpca_rej_tot": 2.0,
        "sdr_tot": 50.0,
        "sdr_ed": 30.0,
        "sdr_noed": 20.0,
        "pworker_tot": 20.0,
        "epb_use": 1.0,
        "mail_cure_tot": 10.0,
        "mail_cure_count": 6.0,
        "mail_cure_rej": 4.0,
        "dropbox_ed_tot": 1.0,
        "dropbox_ev_tot": 1.0,
        "confnotc_tot": 100.0,
        "confnotc_unret": 20.0,
        "confnotc_udeliv": 10.0,
        "confnotc_nochange": 30.0,
        "confnotc_update": 10.0,
    }
    rows = [
        _row(
            2020,
            "GA",
            "1300100000",
            "APPLING",
            **ga_common,
            pworker_new=5.0,
            drenovvpat_use=1.0,
            pworker_recruit="Very difficult",
            dropbox_tot=2.0,
            mail_ret_dropbox_tot=25.0,
        ),
        _row(
            2022,
            "GA",
            "1300100000",
            "APPLING",
            **ga_common,
            fwab_rec_tot=5.0,
            fwab_count_tot=4.0,
            fwab_rej_tot=1.0,
            pworker_new=4.0,
            drenovvpat_use=0.0,
            pworker_recruit="Somewhat easy",
            dropbox_tot=3.0,
            mail_ret_dropbox_tot=40.0,
        ),
        _row(
            2024,
            "GA",
            "1300100000",
            "APPLING",
            **{**ga_common, "mail_cure_tot": 20.0, "mail_cure_count": 12.0, "mail_cure_rej": 6.0},
            pworker_new=5.0,
            drenovvpat_use=1.0,
            pworker_recruit="Somewhat difficult",
            dropbox_tot=4.0,
            mail_ret_dropbox_tot=50.0,
        ),
        # AL 2024 structural UOCAVA quarantine.
        _row(
            2024,
            "AL",
            "0100100000",
            "AUTAUGA",
            mail_trans_tot=200.0,
            trans_tot=200.0,
            retrn_tot=np.nan,
            count_tot=5.0,
            rej_tot=1.0,
        ),
        # ME 2024 dedicated statewide UOCAVA unit exempting municipal rows.
        _row(
            2024,
            "ME",
            "2300000000",
            "UOCAVA-ME",
            regist_tot=np.nan,
            turnout_tot=60.0,
            trans_tot=100.0,
            retrn_tot=60.0,
            count_tot=54.0,
            rej_tot=6.0,
            rej_late_tot=3.0,
            rej_sign_tot=2.0,
            fpca_tot=20.0,
            fpca_rej_tot=1.0,
        ),
        _row(2024, "ME", "2300100000", "ANDROSCOGGIN", regist_tot=2000.0, turnout_tot=1500.0),
        # Harris TX 2024 cross-item anomalies + > 1.0 return rate.
        _row(
            2024,
            "TX",
            "4820100000",
            "HARRIS",
            trans_tot=100.0,
            retrn_tot=120.0,
            count_tot=100.0,
            rej_tot=30.0,
            rej_late_tot=40.0,
            rej_sign_tot=10.0,
            rej_postmark_tot=5.0,
            rej_oth_tot=5.0,
            fpca_tot=10.0,
            fpca_rej_tot=12.0,
            fwab_rec_tot=10.0,
            fwab_count_tot=8.0,
            fwab_rej_tot=5.0,
            pworker_recruit="DNA",
        ),
        # CA 2020 active-sibling joint subset for UOCAVA count + rej.
        _row(
            2020,
            "CA",
            "0600100000",
            "ALAMEDA",
            regist_tot=850.0,
            turnout_tot=600.0,
            trans_tot=100.0,
            retrn_tot=80.0,
            count_tot=60.0,
            rej_tot=20.0,
            rej_late_tot=8.0,
            rej_sign_tot=4.0,
        ),
        _row(
            2020,
            "CA",
            "0600300000",
            "ALPINE",
            regist_tot=150.0,
            turnout_tot=100.0,
            trans_tot=20.0,
            retrn_tot=15.0,
            count_tot=10.0,
            rej_tot=np.nan,
        ),
        # HI 2024 mail-curing active-sibling joint subset + strict-binomial exclusion.
        # Hawaii County holds 50/60 = 83.3% >= 80% of mail_cure_tot once Honolulu (15 > 10) drops.
        _row(
            2024,
            "HI",
            "1500100000",
            "HAWAII",
            regist_tot=900.0,
            turnout_tot=600.0,
            mail_ret=100.0,
            mail_cure_tot=50.0,
            mail_cure_count=30.0,
            mail_cure_rej=15.0,
            mail_ret_dropbox_tot=50.0,
            dropbox_tot=2.0,
        ),
        _row(
            2024,
            "HI",
            "1500300000",
            "HONOLULU",
            regist_tot=100.0,
            turnout_tot=80.0,
            mail_ret=10.0,
            mail_cure_tot=10.0,
            mail_cure_count=15.0,
            mail_cure_rej=2.0,
            mail_ret_dropbox_tot=20.0,
            dropbox_tot=1.0,
        ),
        # IN 2024 single-publishable mail-cure sibling.
        _row(
            2024,
            "IN",
            "1800100000",
            "ADAMS",
            mail_cure_tot=20.0,
            mail_cure_count=np.nan,
            mail_cure_rej=8.0,
        ),
        # NH 2024 single-publishable statutory -88 SDR sibling (ED only).
        _row(
            2024,
            "NH",
            "3300100000",
            "BELKNAP",
            sdr_tot=40.0,
            sdr_ed=40.0,
            sdr_noed=np.nan,
            turnout_ed=300.0,
            turnout_ev=np.nan,
            pworker_recruit="Not enough information to answer",
        ),
        # ND 2024 zero-registration state (falls back to turnout_tot for DRE/EPB weights).
        _row(
            2024,
            "ND",
            "3800100000",
            "ADAMS",
            regist_tot=np.nan,
            regist_actv=np.nan,
            turnout_tot=500.0,
            turnout_ed=np.nan,
            turnout_ev=250.0,
            drenovvpat_use=1.0,
            epb_use=0.0,
            pworker_tot=10.0,
            pworker_new=2.0,
            sdr_tot=np.nan,
            pworker_recruit="Custom ambiguous response",
        ),
        # OH 2024 4-sibling confirmation-notice joint subset + share sum > 1 flag.
        _row(
            2024,
            "OH",
            "3900100000",
            "ADAMS",
            regist_tot=900.0,
            turnout_tot=600.0,
            confnotc_tot=100.0,
            confnotc_unret=40.0,
            confnotc_udeliv=30.0,
            confnotc_nochange=25.0,
            confnotc_update=20.0,
        ),
        _row(
            2024,
            "OH",
            "3900300000",
            "ALLEN",
            regist_tot=100.0,
            turnout_tot=80.0,
            confnotc_tot=10.0,
            confnotc_unret=5.0,
            confnotc_udeliv=3.0,
            confnotc_nochange=2.0,
            confnotc_update=np.nan,
        ),
        # VT 2024 SDR share > 1.0 flag + parent -88 mail-cure propagation.
        _row(2024, "VT", "5000100000", "ADDISON", sdr_tot=100.0, sdr_ed=102.0, sdr_noed=0.0),
        # Territory (PR) and AK statewide UOCAVA rows.
        _row(
            2024,
            "PR",
            "7200000000",
            "UOCAVA-PR",
            regist_tot=np.nan,
            turnout_tot=100.0,
            trans_tot=50.0,
            retrn_tot=40.0,
            count_tot=35.0,
            rej_tot=5.0,
        ),
        _row(
            2024,
            "AK",
            "0200100000",
            "UOCAVA-AK",
            regist_tot=np.nan,
            turnout_tot=100.0,
            trans_tot=50.0,
            retrn_tot=40.0,
            count_tot=38.0,
            rej_tot=2.0,
        ),
    ]
    sentinels = pd.DataFrame(
        [
            {
                "eavs_row_id": "2020|CA|0600300000",
                "Year": 2020,
                "State_Abbr": "CA",
                "FIPSCode": "0600300000",
                "Jurisdiction_Name": "ALPINE",
                "rej_tot": -99,
            },
            {
                "eavs_row_id": "2024|IN|1800100000",
                "Year": 2024,
                "State_Abbr": "IN",
                "FIPSCode": "1800100000",
                "Jurisdiction_Name": "ADAMS",
                "mail_cure_count": -99,
            },
            {
                "eavs_row_id": "2024|NH|3300100000",
                "Year": 2024,
                "State_Abbr": "NH",
                "FIPSCode": "3300100000",
                "Jurisdiction_Name": "BELKNAP",
                "sdr_noed": -88,
                "turnout_ev": -88,
            },
            {
                "eavs_row_id": "2024|ND|3800100000",
                "Year": 2024,
                "State_Abbr": "ND",
                "FIPSCode": "3800100000",
                "Jurisdiction_Name": "ADAMS",
                "turnout_ed": -77,
                "sdr_tot": -99,
            },
            {
                "eavs_row_id": "2024|VT|5000100000",
                "Year": 2024,
                "State_Abbr": "VT",
                "FIPSCode": "5000100000",
                "Jurisdiction_Name": "ADDISON",
                "mail_cure_tot": -88,
                "mail_cure_count": -77,
                "mail_cure_rej": -77,
            },
            {
                "eavs_row_id": "2024|OH|3900300000",
                "Year": 2024,
                "State_Abbr": "OH",
                "FIPSCode": "3900300000",
                "Jurisdiction_Name": "ALLEN",
                "confnotc_update": -99,
            },
        ]
    )
    return pd.DataFrame(rows), sentinels


def _collect_local_module_imports(entry: Path) -> set[str]:
    """Transitively collect repo-relative `functions/...py` files imported by `entry`."""
    seen: set[str] = set()
    stack = [entry]
    while stack:
        current = stack.pop()
        rel = current.relative_to(HERE).as_posix()
        if rel in seen:
            continue
        seen.add(rel)
        tree = ast.parse(current.read_text(encoding="utf-8"), filename=str(current))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.ImportFrom)
                and node.module
                and node.module.startswith("functions.")
            ):
                mod_path = HERE.joinpath(*node.module.split(".")).with_suffix(".py")
                if mod_path.is_file():
                    stack.append(mod_path)
    return seen


def test_no_eavs_or_loguru_imports_and_function_json_completeness() -> None:
    forbidden = ("eavs", "loguru")
    py_files = sorted([*SSR_DIR.glob("*.py"), *CORE_DIR.glob("*.py"), *NRS_DIR.glob("*.py")])
    assert py_files
    for path in py_files:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            names = (
                [a.name for a in node.names]
                if isinstance(node, ast.Import)
                else ([node.module] if isinstance(node, ast.ImportFrom) and node.module else [])
            )
            for name in names:
                for pkg in forbidden:
                    assert name != pkg and not name.startswith(f"{pkg}."), (
                        f"Forbidden {pkg} import in {path}: {name}"
                    )

    for fn_dir in (SSR_DIR, NRS_DIR):
        spec = json.loads((fn_dir / "function.json").read_text(encoding="utf-8"))
        listed = set(spec["files"])
        required = _collect_local_module_imports(fn_dir / "run.py") | {"uv.lock"}
        assert required.issubset(listed), f"{fn_dir.name} missing files: {required - listed}"
        for rel in listed:
            assert (HERE / rel).is_file(), f"{fn_dir.name} lists missing file: {rel}"


def test_standalone_rules_and_quarantine_warning(caplog: pytest.LogCaptureFixture) -> None:
    survey, sentinels = _build_full_fixture()
    with caplog.at_level(logging.WARNING, logger="functions.state_survey_ratios.uocava"):
        out = run_state_survey_ratios(survey, sentinels, TABLE_COLUMNS)

    assert list(out.columns) == [*KEYS, *TABLE_COLUMNS]
    assert len(TABLE_COLUMNS) == 40
    assert any("Quarantined 1 UOCAVA state-year(s) (AL 2024)" in r.message for r in caplog.records)

    ix = out.set_index(["Year", "State_Abbr"])
    ga20, ga22, ga24 = ix.loc[(2020, "GA")], ix.loc[(2022, "GA")], ix.loc[(2024, "GA")]
    for col in (
        "mail_cure_success_rate",
        "dropbox_mail_return_share",
        "new_pollworker_share",
        "epb_voter_share",
        "confnotc_update_share",
    ):
        assert pd.isna(ga20[col])
    assert ga22["cured_share_of_returned_mail"] == pytest.approx(0.03)
    assert pd.isna(ga22["mail_cure_success_rate"])
    assert ga22["dropbox_mail_return_share"] == pytest.approx(0.20)
    assert ga22["new_pollworker_share"] == pytest.approx(0.20)
    assert pd.isna(ga22["epb_voter_share"])
    assert ga24["mail_cure_success_rate"] == pytest.approx(0.60)
    assert ga24["mail_cure_rejection_rate"] == pytest.approx(0.30)
    assert ga24["dropboxes_per_100k_registered"] == pytest.approx(400.0)
    assert ga24["epb_voter_share"] == pytest.approx(1.0)
    assert ga24["confnotc_update_share"] == pytest.approx(0.10)

    al = ix.loc[(2024, "AL")]
    assert bool(al["uocava_structural_quarantine_flag"]) is True
    assert pd.isna(al["trans_tot_clean"]) and pd.isna(al["uocava_return_rate"])
    assert pd.isna(al["uocava_rate_exceeds_one_flag"])

    me = ix.loc[(2024, "ME")]
    assert me["trans_tot_clean"] == pytest.approx(100.0)
    assert me["uocava_return_rate"] == pytest.approx(0.60)
    assert me["uocava_count_rate"] == pytest.approx(0.90)

    tx = ix.loc[(2024, "TX")]
    assert pd.isna(tx["uocava_return_rate"])
    assert bool(tx["uocava_rate_exceeds_one_flag"]) is True
    assert tx["uocava_cross_item_anomaly_count"] >= 4

    hi = ix.loc[(2024, "HI")]
    assert hi["mail_cure_success_rate"] == pytest.approx(0.60)
    assert hi["mail_cure_rejection_rate"] == pytest.approx(0.30)

    in24 = ix.loc[(2024, "IN")]
    assert pd.isna(in24["mail_cure_success_rate"])
    assert in24["mail_cure_rejection_rate"] == pytest.approx(0.40)

    oh = ix.loc[(2024, "OH")]
    assert oh["confnotc_unreturned_share"] == pytest.approx(0.40)
    assert bool(oh["confnotc_share_sum_exceeds_one_flag"]) is True

    nd = ix.loc[(2024, "ND")]
    assert nd["paperless_dre_voter_share"] == pytest.approx(1.0)
    assert nd["epb_voter_share"] == pytest.approx(0.0)
    assert nd["in_person_turnout"] == pytest.approx(250.0)

    assert bool(ix.loc[(2024, "VT"), "sdr_rate_exceeds_one_flag"]) is True

    empty_conf = compute_confirmation_notice_state_ratios(pd.DataFrame(), years=(2024,))
    assert empty_conf.empty
    assert empty_conf.attrs["methodology_note"] == LIST_MAINTENANCE_METHODOLOGY_NOTE


def test_in_person_turnout_sentinel_precedence_and_geo_rules() -> None:
    df = pd.DataFrame(
        {
            "Year": [2024] * 6,
            "State_Abbr": ["GA"] * 6,
            "FIPSCode": [f"1300{i}00000" for i in range(6)],
            "Jurisdiction_Name": [f"J{i}" for i in range(6)],
            "turnout_ed": [100.0, 100.0, 100.0, np.nan, np.nan, np.nan],
            "turnout_ev": [50.0, np.nan, np.nan, 40.0, 40.0, np.nan],
        }
    )
    sents = pd.DataFrame(
        {
            "Year": [2024] * 6,
            "State_Abbr": ["GA"] * 6,
            "FIPSCode": df["FIPSCode"],
            "Jurisdiction_Name": df["Jurisdiction_Name"],
            "turnout_ed": [np.nan, np.nan, np.nan, -88, -99, -88],
            "turnout_ev": [np.nan, -77, -99, np.nan, np.nan, -99],
        }
    )
    ip, comb = _compute_in_person_turnout(df, sentinels=sents)
    assert ip.iloc[0] == pytest.approx(150.0)
    assert ip.iloc[1] == pytest.approx(100.0)
    assert pd.isna(ip.iloc[2]) and comb.iloc[2] == -99.0
    assert ip.iloc[3] == pytest.approx(40.0)
    assert pd.isna(ip.iloc[4]) and comb.iloc[4] == -99.0
    assert pd.isna(ip.iloc[5]) and comb.iloc[5] == -99.0

    for abbr in ("AS", "GU", "MP", "PR", "VI"):
        assert _is_statewide_uocava_geo("7200100000", abbr) is True
    for code, abbr, expected in (
        ("0200100000", "AK", True),
        ("2300000000", "ME", True),
        ("23", "ME", True),
        ("23000", "ME", True),
        ("00001", "ME", True),
        ("55000", "WI", False),
        ("1714000000", "IL", False),
        ("2300100000", "ME", False),
    ):
        assert _is_statewide_uocava_geo(code, abbr) is expected


def test_negative_controls_and_partial_counts_fail_closed() -> None:
    for bad in (
        pd.DataFrame(),
        pd.DataFrame({"Year": [pd.NA], "State_Abbr": ["GA"]}),
        pd.DataFrame({"Year": [2024], "State_Abbr": [pd.NA]}),
        pd.DataFrame({"Year": [2018], "State_Abbr": ["GA"]}),
        pd.DataFrame({"Year": [True, False], "State_Abbr": ["GA", "GA"]}),
        pd.DataFrame({"Year": [2024.5, float("nan"), float("inf")], "State_Abbr": ["GA"] * 3}),
    ):
        out = run_state_survey_ratios(bad, pd.DataFrame(), TABLE_COLUMNS)
        assert out.empty and list(out.columns) == [*KEYS, *TABLE_COLUMNS]

    mixed = pd.DataFrame(
        {"Year": pd.Series([True, 2024.5, np.nan, np.inf, 2022, "2024"], dtype=object)}
    )
    assert extract_valid_years(mixed, min_year=2020) == [2022, 2024]

    mixed_rows = pd.DataFrame(
        [
            _row(2024, "GA", "1300100000", "APPLING", trans_tot=10.0, retrn_tot=8.0),
            {**_row(2024, "GA", "1300300000", "ATKINSON"), "Year": 2024.5},
            {**_row(2024, "GA", "1300500000", "BACON"), "State_Abbr": None},
        ]
    )
    mixed_out = run_state_survey_ratios(mixed_rows, pd.DataFrame(), TABLE_COLUMNS)
    assert len(mixed_out) == 1
    assert pd.api.types.is_integer_dtype(mixed_out["Year"].dtype)
    assert mixed_out["Year"].iloc[0] == 2024 and mixed_out["State_Abbr"].iloc[0] == "GA"

    state = pd.DataFrame({"Year": [2024], "State_Abbr": ["ZZ"], "pworker_tot": [10.0]})
    no_voters = pd.DataFrame({"Year": [2024], "State_Abbr": ["ZZ"], "pworker_tot": [10.0]})
    assert pd.isna(
        without_partial_counts(
            state.copy(), no_voters, {"pworker_tot": "pworker_tot"}, MIN_ANSWERED
        )["pworker_tot"].iloc[0]
    )

    non_statewide = pd.DataFrame(
        [
            _row(
                2024,
                "ME",
                "2300100000",
                "UOCAVA COUNTY OFFICE",
                regist_tot=np.nan,
                turnout_tot=100.0,
                trans_tot=50.0,
                retrn_tot=40.0,
                count_tot=35.0,
                rej_tot=5.0,
            ),
            _row(2024, "ME", "2300300000", "AROOSTOOK", regist_tot=5000.0, turnout_tot=4000.0),
        ]
    )
    uoc_ns, _ = compute_uocava_metrics(non_statewide, years=(2024,))
    assert pd.isna(uoc_ns["uocava_return_rate"].iloc[0])
    assert detect_uocava_structural_quarantine(pd.DataFrame()).empty
    assert detect_uocava_cross_item_anomalies(pd.DataFrame()).empty


def _state_of(offices: list[dict[str, object]], table: str) -> pd.Series:
    """What a table that calls the function says about a state of these offices, by the tables' own SQL."""
    con = duckdb.connect()
    con.execute("CREATE MACRO regexp_like(text, pattern) AS regexp_matches(text, pattern)")
    add_functions(con, "impossible_mail", "material_blank", "unless")
    survey = answers.SOURCES["timeseries"]["columns"].items()
    numbers = {name: "float64" for name, rule in survey if rule == "number"} | {"voters": "float64"}
    names = [
        *dict.fromkeys(
            [
                *(name for name, _ in survey),
                "voters",
                "wrong_row",
                "wrong_answer",
                "wrong_state_answer",
            ]
        )
    ]
    text_cols = {"wrong_row": "string", "wrong_answer": "string", "wrong_state_answer": "string"}
    enriched = [
        {
            "voters": office.get(
                "voters", office.get("regist_tot", office.get("turnout_tot", 1000.0))
            )
        }
        | office
        for office in offices
    ]
    rows = pd.DataFrame(enriched).reindex(columns=names).astype(numbers | text_cols)
    con.register("state_rows", rows)
    con.execute(f"CREATE TABLE state_unmarked_rows AS {answer_sql('state_unmarked_rows')}")
    call = json.loads((HERE / "answers" / "tables" / f"{table}.json").read_text(encoding="utf-8"))
    given = con.sql(call["inputs"]["survey"]).df()
    return run_state_survey_ratios(given, pd.DataFrame(), call["parameters"]["columns"]).iloc[0]


def test_both_calls_of_the_function_name_every_column_that_it_returns() -> None:
    """DocSpec stops the build of all tables at a call that names fewer columns than the function promises."""
    folder = HERE / "functions" / "state_survey_ratios"
    returns = json.loads((folder / "function.json").read_text(encoding="utf-8"))["returns"]
    for table in ("state_survey_counts", "state_survey_ratios"):
        call = json.loads((HERE / "answers" / "tables" / f"{table}.json").read_text("utf-8"))
        assert ["Year", "State_Abbr", *call["parameters"]["columns"]] == [
            c["name"] for c in returns
        ]


def test_a_number_marked_as_wrong_withholds_material_state_total_and_excludes_immaterial() -> None:
    """Decision A4: Flagler FL's 2,024 poll workers (>1% of state sum) withhold state pworker_tot; <=1% excludes cleanly."""
    sound = _row(
        2024, "FL", "1200100000", "ALACHUA", regist_tot=9e3, turnout_tot=9e3, pworker_tot=5.0
    )
    flagler = _row(2024, "FL", "1203500000", "FLAGLER", pworker_tot=2024.0)
    marked = flagler | {
        "wrong_row": "^(pworker_tot)$",
        "wrong_answer": "^(pworker_tot)$",
        "wrong_state_answer": "^(pworker_tot)$",
    }
    ratio = "in_person_voters_per_pollworker"
    assert _state_of([sound, flagler], "state_survey_ratios")[ratio] == pytest.approx(1000 / 2029)
    assert _state_of([sound, marked], "state_survey_ratios")[ratio] == pytest.approx(500 / 5)
    counts = _state_of([sound, marked], "state_survey_counts")
    assert pd.isna(counts["pworker_tot"])
    assert counts["in_person_turnout"] == 1000.0
    # Immaterial blank (<=1% of both sum and voters): excluded cleanly from state count without withholding.
    big = _row(
        2024, "FL", "1208600000", "MIAMI-DADE", regist_tot=1e6, turnout_tot=7e5, pworker_tot=5000.0
    )
    tiny_bad = _row(
        2024, "FL", "1207700000", "LIBERTY", regist_tot=5e3, turnout_tot=3e3, pworker_tot=20.0
    ) | {
        "wrong_row": "^(pworker_tot)$",
        "wrong_answer": "^(pworker_tot)$",
        "wrong_state_answer": "^(pworker_tot)$",
    }
    assert _state_of([big, tiny_bad], "state_survey_counts")["pworker_tot"] == 5000.0


@pytest.mark.parametrize(
    ("year", "state", "fips", "place", "bad_cols", "is_intra_state_swap"),
    [
        (
            2020,
            "WV",
            "5402900000",
            "HANCOCK COUNTY",
            "^(pworker_tot)$",
            False,
        ),  # WV_2020_HANCOCK_COPIED
        (
            2020,
            "CO",
            "0800100000",
            "ADAMS COUNTY",
            "^(pworker_tot)$",
            True,
        ),  # CO_2020_POLL_WORKERS_ONE_ROW_OFF
        (
            2024,
            "SD",
            "4601700000",
            "BUFFALO COUNTY",
            "^(pworker_tot)$",
            False,
        ),  # SD_2024_BUFFALO_OLD_YEAR
    ],
)
def test_state_ratios_mask_wrong_row_even_when_wrong_answer_is_null(
    year: int, state: str, fips: str, place: str, bad_cols: str, is_intra_state_swap: bool
) -> None:
    """`state_unmarked_rows` masks `wrong_row`; Decision A4 withholds material non-swap counts while keeping swaps."""
    sound = _row(
        year, state, f"{state}_OK", "SOUND COUNTY", regist_tot=9e3, turnout_tot=9e3, pworker_tot=5.0
    )
    copied = _row(year, state, fips, place, regist_tot=1e3, turnout_tot=1e3, pworker_tot=200.0)
    marked = copied | {
        "wrong_row": bad_cols,
        "wrong_answer": None,
        "wrong_state_answer": None if is_intra_state_swap else bad_cols,
    }
    ratio = "in_person_voters_per_pollworker"
    assert _state_of([sound, marked], "state_survey_ratios")[ratio] == pytest.approx(500 / 5)
    counts = _state_of([sound, marked], "state_survey_counts")
    if is_intra_state_swap:
        assert counts["pworker_tot"] == 205.0
    else:
        assert pd.isna(counts["pworker_tot"])
    assert counts["in_person_turnout"] == 1000.0


def test_in_person_turnout_blocks_sentinel_fallback_when_sibling_withheld() -> None:
    """When material_blank withholds turnout_ed for a state, -88 fallback on another row must not emit ev."""
    from functions.state_survey_ratios.equipment import _compute_in_person_turnout

    sub = pd.DataFrame(
        [
            {
                "eavs_row_id": "1",
                "Year": 2024,
                "State_Abbr": "NJ",
                "turnout_ed": None,
                "turnout_ev": 500.0,
            },
            {
                "eavs_row_id": "2",
                "Year": 2024,
                "State_Abbr": "NJ",
                "turnout_ed": None,
                "turnout_ev": 100.0,
            },
            {
                "eavs_row_id": "3",
                "Year": 2024,
                "State_Abbr": "OR",
                "turnout_ed": None,
                "turnout_ev": 200.0,
            },
        ]
    )
    sent = pd.DataFrame(
        [
            {
                "eavs_row_id": "1",
                "Year": 2024,
                "State_Abbr": "NJ",
                "turnout_ed": None,
                "turnout_ev": None,
            },
            {
                "eavs_row_id": "2",
                "Year": 2024,
                "State_Abbr": "NJ",
                "turnout_ed": -88.0,
                "turnout_ev": None,
            },
            {
                "eavs_row_id": "3",
                "Year": 2024,
                "State_Abbr": "OR",
                "turnout_ed": -88.0,
                "turnout_ev": None,
            },
        ]
    )
    ip, _ = _compute_in_person_turnout(sub, sentinels=sent)
    assert pd.isna(ip.iloc[0]) and pd.isna(ip.iloc[1])
    assert ip.iloc[2] == 200.0


@pytest.mark.parametrize(
    ("returned", "cured", "by_dropbox"),
    [
        # The state has 10 and 50 of 200 ballots. With the second office it had 30 and 70 of 220.
        (20.0, 0.05, 0.25),
        # That office got a third of the ballots, so the others say too little about the state.
        (100.0, np.nan, np.nan),
    ],
)
def test_a_state_share_takes_no_office_whose_mail_counts_contradict_each_other(
    returned: float, cured: float, by_dropbox: float
) -> None:
    offices = [
        _row(
            2024,
            "KS",
            "2000100000",
            "ALLEN",
            mail_trans_tot=240.0,
            mail_count=190.0,
            mail_rej_tot=10.0,
            mail_cure_tot=20.0,
            mail_cure_count=10.0,
            mail_ret_dropbox_tot=50.0,
        ),
        # It counted every ballot that came back, and rejected a fifth of them.
        _row(
            2024,
            "KS",
            "2000300000",
            "ANDERSON",
            regist_tot=100.0,
            turnout_tot=70.0,
            mail_trans_tot=returned,
            mail_ret=returned,
            mail_count=returned,
            mail_rej_tot=returned / 5,
            mail_cure_tot=20.0,
            mail_cure_count=20.0,
            mail_ret_dropbox_tot=20.0,
        ),
    ]
    state = _state_of(offices, "state_survey_ratios")

    assert state["cured_share_of_returned_mail"] == pytest.approx(cured, nan_ok=True)
    assert state["dropbox_mail_return_share"] == pytest.approx(by_dropbox, nan_ok=True)
    # This rate asks nothing of the returned ballots, so it keeps both offices.
    assert state["mail_cure_success_rate"] == pytest.approx(0.75)
