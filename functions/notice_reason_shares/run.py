"""Calls the project's own rules for why confirmation notices were sent."""

from docspec_function import table_function

from functions.notice_reason_shares.rules import COLUMNS, run_notice_reason_shares


@table_function
def notice_reason_shares(tables, parameters):
    return run_notice_reason_shares(
        tables["survey"].to_pandas(), tables["answer_codes"].to_pandas()
    )


__all__ = ["COLUMNS", "notice_reason_shares"]
