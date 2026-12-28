"""Calls the project's own rules for ERIC membership over unique (Year, State_Abbr) pairs."""

from docspec_function import table_function

from functions.eric_membership.rules import derive_eric_cycle_membership

COLUMNS = ["Year", "State_Abbr", "eric_member_election_day", "eric_member_intercycle"]


@table_function
def eric_membership(tables, parameters):
    """Return the Cartesian product of unique requested Year and State_Abbr values."""
    asked = tables["state_years"].to_pandas()
    if asked.empty:
        return derive_eric_cycle_membership(years=[], states=[])[COLUMNS]
    membership = derive_eric_cycle_membership(
        years=asked["Year"].tolist(), states=asked["State_Abbr"].tolist()
    )
    return membership[COLUMNS]
