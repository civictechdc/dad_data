"""Calls the project's own state-level survey rules, so there is one copy of them."""

from docspec_function import table_function
from eavs.state_topic_metrics import (
    _compute_in_person_turnout,
    compute_confirmation_notice_state_ratios,
    compute_dropbox_metrics,
    compute_equipment_and_pollworker_metrics,
    compute_mail_curing_metrics,
    compute_sdr_metrics,
    compute_uocava_metrics,
)
import pandas as pd

KEYS = ["Year", "State_Abbr"]
# Counts that are published as filed. The rules above only check how many offices are behind a rate.
# They need nine tenths of the voters behind them, as every other total does (functions/few_answered).
MIN_ANSWERED = 0.9
COUNTS = ("pworker_tot", "pworker_new", "sdr_tot", "in_person_turnout")
# Many small counties have no overseas voters and leave these blank, so half of the state's voters is enough.
MIN_ANSWERED_OVERSEAS = 0.5
OVERSEAS_COUNTS = {
    f"{name}_clean": name for name in ("trans_tot", "retrn_tot", "count_tot", "rej_tot")
}
RATES = ("uocava_return_rate", "uocava_count_rate", "uocava_rejection_rate")


def without_partial_counts(result, survey, counts, enough):
    """Leaves out a state's count when the offices that gave it hold too few of its voters."""
    voters = survey[["regist_tot", "turnout_tot"]].astype("float64").max(axis=1).fillna(0)
    states = [survey[key] for key in KEYS]
    # North Dakota has no registration, so there this says nothing about an office.
    registered = survey["regist_tot"].astype("float64").fillna(0)
    for_others = (registered == 0) & (registered.groupby(states).transform("sum") > 0)
    for name, question in counts.items():
        if question not in survey:
            continue
        answered = survey[question].notna()
        share = voters.where(answered, 0).groupby(states).sum() / voters.groupby(states).sum()
        # Keep a state where an office without registered voters of its own gives most of the count,
        # as Maine's does for voters overseas (in some years it files their ballots as its turnout, so
        # turnout doesn't tell it apart). Fail closed (0) when a state has zero or missing total voters.
        given = survey[question].astype("float64").fillna(0)
        for_all = given.where(for_others, 0).groupby(states).sum() * 2 > given.groupby(states).sum()
        effective_share = share.where(~for_all, 1.0).fillna(0.0)
        behind = pd.Series(
            pd.MultiIndex.from_frame(result[KEYS]).map(effective_share), index=result.index
        ).fillna(0.0)
        result[name] = result[name].where(behind >= enough)
    return result


@table_function
def state_survey_ratios(tables, parameters):
    # A column the survey file doesn't have arrives empty. The rules expect it to be absent.
    survey, codes = (
        tables[name].to_pandas().dropna(axis=1, how="all") for name in ("survey", "answer_codes")
    )
    years = sorted(int(year) for year in survey["Year"].unique() if year >= 2020)
    columns = [*KEYS, *parameters["columns"]]
    if not years:
        return pd.DataFrame(columns=columns)
    options = {"sentinels": None if codes.empty else codes, "years": years}
    parts = [
        compute_uocava_metrics(survey, **options)[0],
        compute_sdr_metrics(survey, **options),
        compute_equipment_and_pollworker_metrics(survey, **options),
        compute_confirmation_notice_state_ratios(survey, **options).reset_index(),
    ]
    # The survey added these questions in 2022.
    recent = [year for year in years if year >= 2022]
    if recent:
        options["years"] = recent
        parts += [
            compute_mail_curing_metrics(survey, **options),
            compute_dropbox_metrics(survey, **options),
        ]
    result = survey.loc[survey["Year"].isin(years), KEYS].drop_duplicates()
    for part in parts:
        new = [name for name in part.columns if name not in result.columns]
        result = result.merge(part[[*KEYS, *new]], on=KEYS, how="left")
    # An office counts here when it gave both its Election Day and its early voters, or doesn't have the one.
    in_person = _compute_in_person_turnout(survey, sentinels=options["sentinels"])[0]
    survey = survey.assign(in_person_turnout=in_person)
    result = without_partial_counts(result, survey, {name: name for name in COUNTS}, MIN_ANSWERED)
    result = without_partial_counts(result, survey, OVERSEAS_COUNTS, MIN_ANSWERED_OVERSEAS)
    # More ballots can't come back than went out. One of the two counts is wrong.
    for name in RATES:
        result[name] = result[name].where(result[name] <= 1)
    return result.reindex(columns=columns)
