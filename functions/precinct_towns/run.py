"""Calls the project's own precinct rules, so there is one copy of them."""

from docspec_function import table_function

from functions.precinct_towns.rules import run_precinct_towns


@table_function
def precinct_towns(tables, parameters):
    return run_precinct_towns(tables["precincts"].to_pandas(), tables["towns"].to_pandas())
