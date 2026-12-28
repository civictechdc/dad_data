"""Native state-level survey ratio composition and voter-coverage guards.

Pure stdlib + numpy/pandas rules with zero eavs, loguru, network, R2, or PII side effects.
Derived from MIT-licensed eavs_clc@b670ddbd07; see LICENSES/eavs_clc-MIT.txt.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import pandas as pd

from functions._eavs_core.topic_helpers import (
    KEY_COLUMNS,
    drop_empty_data_columns,
    extract_valid_years,
    normalize_year_column,
    to_np_float,
)
from functions.state_survey_ratios.equipment import (
    _compute_in_person_turnout,
    compute_equipment_and_pollworker_metrics,
)
from functions.state_survey_ratios.topics import (
    compute_confirmation_notice_state_ratios,
    compute_dropbox_metrics,
    compute_mail_curing_metrics,
    compute_sdr_metrics,
)
from functions.state_survey_ratios.uocava import compute_uocava_metrics

KEYS: list[str] = ["Year", "State_Abbr"]
# Counts published as filed need nine tenths of voters behind them (like functions/few_answered).
MIN_ANSWERED: float = 0.9
COUNTS: tuple[str, ...] = ("pworker_tot", "pworker_new", "sdr_tot", "in_person_turnout")
# Many small counties have no overseas voters and leave these blank, so half of voters is enough.
MIN_ANSWERED_OVERSEAS: float = 0.5
OVERSEAS_COUNTS: dict[str, str] = {
    f"{name}_clean": name for name in ("trans_tot", "retrn_tot", "count_tot", "rej_tot")
}
RATES: tuple[str, ...] = ("uocava_return_rate", "uocava_count_rate", "uocava_rejection_rate")


def without_partial_counts(
    result: pd.DataFrame,
    survey: pd.DataFrame,
    counts: Mapping[str, str],
    enough: float,
) -> pd.DataFrame:
    """Leave out a state's count when the offices that gave it hold too few of its voters."""
    voter_cols = [col for col in ("regist_tot", "turnout_tot") if col in survey.columns]
    if voter_cols:
        voters = (
            pd.DataFrame({col: to_np_float(survey[col]) for col in voter_cols}, index=survey.index)
            .max(axis=1)
            .fillna(0.0)
        )
    else:
        voters = pd.Series(0.0, index=survey.index, dtype="float64")
    states = [survey[key] for key in KEYS]
    # North Dakota has no registration, so there this says nothing about an office.
    registered = (
        to_np_float(survey["regist_tot"]).fillna(0.0)
        if "regist_tot" in survey.columns
        else pd.Series(0.0, index=survey.index, dtype="float64")
    )
    for_others = (registered == 0) & (registered.groupby(states).transform("sum") > 0)
    total_voters = voters.groupby(states).sum()
    for name, question in counts.items():
        if name not in result.columns or question not in survey.columns:
            continue
        answered = survey[question].notna()
        share = voters.where(answered, 0.0).groupby(states).sum() / total_voters
        # Keep a state where an office without registered voters of its own gives most of the
        # count, as Maine's does for overseas voters (even when it files them as turnout too).
        # Fail closed (0.0) when a state has zero or missing total voters.
        given = to_np_float(survey[question]).fillna(0.0)
        for_all = (
            given.where(for_others, 0.0).groupby(states).sum() * 2 > given.groupby(states).sum()
        )
        effective_share = share.where(~for_all, 1.0).fillna(0.0)
        behind = pd.Series(
            pd.MultiIndex.from_frame(result[KEYS]).map(effective_share), index=result.index
        ).fillna(0.0)
        result[name] = result[name].where(behind >= enough)
    return result


def run_state_survey_ratios(
    survey: pd.DataFrame,
    answer_codes: pd.DataFrame,
    columns: Sequence[str],
) -> pd.DataFrame:
    """Compute the DocSpec state_survey_ratios table from raw pandas inputs."""
    out_columns = [*KEYS, *columns]
    # Keep key columns intact so State_Abbr guards and 4-tuple sentinel fallbacks stay safe.
    survey_df = drop_empty_data_columns(survey)
    codes_df = drop_empty_data_columns(answer_codes)
    if (
        survey_df.empty
        or "Year" not in survey_df.columns
        or "State_Abbr" not in survey_df.columns
        or survey_df["State_Abbr"].isna().all()
    ):
        return pd.DataFrame(columns=out_columns)
    years = extract_valid_years(survey_df, min_year=2020)
    if not years:
        return pd.DataFrame(columns=out_columns)
    survey_df = normalize_year_column(survey_df)
    codes_empty = codes_df.empty or not any(col not in KEY_COLUMNS for col in codes_df.columns)
    sentinels_opt: pd.DataFrame | None = None if codes_empty else codes_df
    parts = [
        compute_uocava_metrics(survey_df, sentinels=sentinels_opt, years=years)[0],
        compute_sdr_metrics(survey_df, sentinels=sentinels_opt, years=years),
        compute_equipment_and_pollworker_metrics(survey_df, sentinels=sentinels_opt, years=years),
        compute_confirmation_notice_state_ratios(
            survey_df, sentinels=sentinels_opt, years=years
        ).reset_index(),
    ]
    # The survey added mail-curing and drop-box questions in 2022.
    recent = [year for year in years if year >= 2022]
    if recent:
        parts += [
            compute_mail_curing_metrics(survey_df, sentinels=sentinels_opt, years=recent),
            compute_dropbox_metrics(survey_df, sentinels=sentinels_opt, years=recent),
        ]
    result = survey_df.loc[
        survey_df["Year"].isin(years) & survey_df["State_Abbr"].notna(), KEYS
    ].drop_duplicates()
    for part in parts:
        if part.empty:
            continue
        new = [name for name in part.columns if name not in result.columns]
        result = result.merge(part[[*KEYS, *new]], on=KEYS, how="left")
    # Count an office when it gave both Election Day and early voters, or lacks the other.
    in_person = _compute_in_person_turnout(survey_df, sentinels=sentinels_opt)[0]
    survey_with_in_person = survey_df.assign(in_person_turnout=in_person)
    result = without_partial_counts(
        result, survey_with_in_person, {name: name for name in COUNTS}, MIN_ANSWERED
    )
    result = without_partial_counts(
        result, survey_with_in_person, OVERSEAS_COUNTS, MIN_ANSWERED_OVERSEAS
    )
    # More ballots cannot come back than went out; one of the two counts is wrong.
    for name in RATES:
        if name in result.columns:
            result[name] = result[name].where(result[name] <= 1)
    return result.reindex(columns=out_columns)
