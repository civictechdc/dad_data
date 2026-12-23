import json

import build


def test_every_contract_turns_into_sql_and_rules():
    for path in (build.HERE / "sources").glob("*.json"):
        contract = json.loads(path.read_text())
        assert path.stem == contract["schema"][0]["name"]
        assert build.select(path.stem, contract, 2).count("_raw_") == 2
        assert build.checks(path.stem, contract)["rules"]


def test_a_broken_rule_is_named():
    rule = {"query": "q", "column": "c", "mustBe": 0, "description": "Rates are 0 to 1."}
    results = {"q": {"c": 3}, "rows_t": {"n": 9}}
    assert build.broken_rules("t", [rule], results) == [
        "t: 3 rows break this rule: Rates are 0 to 1."
    ]
    assert build.broken_rules("t", [rule], {"q": {"c": 0}, "rows_t": {"n": 0}}) == ["t: no rows"]


def test_a_columns_own_words_win_over_the_shared_ones():
    shared = {"type": "definition", "url": "../shared/State_Abbr.json"}
    column = {"name": "State_Abbr", "transformLogic": "st", "authoritativeDefinitions": [shared]}
    [found] = build.columns({"schema": [{"properties": [column]}]})
    assert (found["transformLogic"], found["logicalType"]) == ("st", "string")
