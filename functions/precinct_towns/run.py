"""Calls the project's own precinct rules, so there is one copy of them."""

from docspec_function import table_function
import pandas as pd

from functions.precinct_towns.rules import match_precincts_to_towns


@table_function
def precinct_towns(tables, parameters):
    precincts = tables["precincts"].to_pandas()
    towns = tables["towns"].to_pandas()
    names = precincts.rename(columns={"precinct": "precinct_id_canonical"}).reset_index(drop=True)
    found = [
        pd.Series(pd.NA, index=group.index, dtype="string")
        if pd.isna(state)
        else match_precincts_to_towns(state, group, towns[towns["State_Abbr"] == state]).astype(
            "string"
        )
        for (state, _), group in names.groupby(["State_Abbr", "Year"], dropna=False)
    ]
    matched = (
        pd.concat(found).reindex(names.index).astype("string")
        if found
        else pd.Series(pd.NA, index=names.index, dtype="string")
    )
    precincts["canonical_geo_id"] = pd.Series(
        matched.to_numpy(na_value=pd.NA), index=precincts.index, dtype="string"
    )
    return precincts
