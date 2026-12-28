"""Calls the project's own rules for why confirmation notices were sent."""

from docspec_function import table_function
import pandas as pd

from functions.notice_reason_shares.rules import compute_confirmation_notice_reason_shares

COLUMNS = ["Year", "State_Abbr", "reason_key", "share_of_notices", "meets_coverage_threshold"]


def _empty_result() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "Year": pd.Series([], dtype="int64"),
            "State_Abbr": pd.Series([], dtype="string"),
            "reason_key": pd.Series([], dtype="string"),
            "share_of_notices": pd.Series([], dtype="float64"),
            "meets_coverage_threshold": pd.Series([], dtype="bool"),
        }
    )


@table_function
def notice_reason_shares(tables, parameters):
    # A column the survey file doesn't have arrives empty. The rules expect it to be absent.
    survey, codes = (
        tables[name].to_pandas().dropna(axis=1, how="all") for name in ("survey", "answer_codes")
    )
    if survey.empty or "Year" not in survey:
        return _empty_result()
    years = sorted(
        int(year)
        for year in pd.to_numeric(survey["Year"], errors="coerce").dropna().unique()
        if int(year) >= 2024
    )
    if not years:
        return _empty_result()
    shares = compute_confirmation_notice_reason_shares(
        survey, sentinels=None if codes.empty else codes, years=years
    )
    return shares.reset_index()[COLUMNS]
