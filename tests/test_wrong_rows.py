"""The build names each row that breaks a rule."""

import pyarrow as pa
import pyarrow.parquet as pq

import answers

ARROW = {
    "Int32": pa.int32(),
    "Int64": pa.int64(),
    "Float64": pa.float64(),
    "Boolean": pa.bool_(),
    "Utf8": pa.string(),
}


def test_a_missing_county_is_named_until_it_is_answered(tmp_path, monkeypatch) -> None:
    county = {"State_Abbr": "WY", "county_fips_2022": "56001", "county_name": "Albany"}
    rows = {
        "dim_state": [{"State_Abbr": "WY"}],
        "dim_county_2022": [
            county | {"is_ct_planning_region": False, "eavs_reporting_grain": "county"},
            county
            | {
                "county_fips_2022": "56003",
                "county_name": "Big Horn",
                "is_ct_planning_region": False,
                "eavs_reporting_grain": "county",
            },
        ],
        "mail_lifecycle_funnel_7state": [
            county | {"Year": 2024, "election_id": "2024_general", "mail_channel": "mail"}
        ],
    }
    for name in answers.CONTRACTS:
        schema = pa.schema(
            [(c["name"], ARROW[c["physicalType"]]) for c in answers.contract_columns(name)]
        )
        table = pa.Table.from_pylist(rows.get(name, []), schema=schema)
        pq.write_table(table, tmp_path / f"{name}.parquet")

    def found() -> list[str]:
        lines = answers.wrong_rows(tmp_path)
        start = next((i for i, line in enumerate(lines) if ".every_county (" in line), None)
        return [] if start is None else lines[start : start + 2]

    assert found() == [
        "mail_lifecycle_funnel_7state.every_county (1)",
        "  election_id 2024_general, State_Abbr WY, county_fips_2022 56003, county_name Big Horn",
    ]
    here = tmp_path / "answers"
    here.mkdir()
    reason = "rule,years,state_abbr,item,reason\nevery_county,2024,WY,56003,Checked.\n"
    (here / "checked_answers.csv").write_text(reason)
    monkeypatch.setattr(answers, "HERE", here)
    assert found() == []
