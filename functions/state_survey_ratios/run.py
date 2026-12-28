"""Calls the project's native state-level survey ratio rules."""

from docspec_function import table_function

from functions.state_survey_ratios.rules import (
    COUNTS,
    KEYS,
    MIN_ANSWERED,
    MIN_ANSWERED_OVERSEAS,
    OVERSEAS_COUNTS,
    RATES,
    run_state_survey_ratios,
    without_partial_counts,
)


@table_function
def state_survey_ratios(tables, parameters):
    return run_state_survey_ratios(
        tables["survey"].to_pandas(),
        tables["answer_codes"].to_pandas(),
        parameters["columns"],
    )


__all__ = [
    "COUNTS",
    "KEYS",
    "MIN_ANSWERED",
    "MIN_ANSWERED_OVERSEAS",
    "OVERSEAS_COUNTS",
    "RATES",
    "state_survey_ratios",
    "without_partial_counts",
]
