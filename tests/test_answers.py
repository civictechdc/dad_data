"""The answer tables' job reads each source file once and builds everything else itself."""

from fnmatch import fnmatch
from hashlib import sha256
import json
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import answers

COUNTY = {"county_fips": ["1001"], "cvap_5yr_est": [9.0], "cvap_5yr_moe": [1.0]}


@pytest.fixture
def folders(tmp_path: Path) -> tuple[Path, Path, Path]:
    data = tmp_path / "data"
    data.mkdir()
    return data, tmp_path / "out", tmp_path / "work"


def test_every_table_builds_and_every_source_is_read(folders) -> None:
    job = answers.job(*folders, list(answers.CONTRACTS), allow_missing=True)
    steps = [step["name"] for step in job["steps"]]
    assert len(steps) == len(set(steps))
    fixed = {step for step in steps if step.startswith("uncorrected_")}
    assert set(steps) - fixed - {answers.UNUSED} == answers.SOURCES.keys() | answers.TABLES.keys()


def test_a_line_of_table_corrections_fixes_only_the_value_it_names() -> None:
    name = "audit_recount_laws"
    con = duckdb.connect()
    con.execute(f"""CREATE TABLE uncorrected_{name} AS SELECT * FROM (VALUES
        ('AL', 2024, true, true), ('AL', 2026, true, true), ('CA', 2024, true, false)
    ) t ("State_Abbr", "Year", audit_statute_required_flag, rla_authorized_or_required_flag)""")
    fixed = con.execute(f"{answers.corrected(name)} ORDER BY 1, 2").fetchall()
    assert fixed == [("AL", 2024, False, True), ("AL", 2026, True, True), ("CA", 2024, True, False)]
    unused = [line for (line,) in con.execute(answers.unused_corrections([name])).fetchall()]
    assert not any("State_Abbr=AL;Year=2024" in line for line in unused)
    assert any("State_Abbr=CA;Year=2024" in line for line in unused)


def test_each_year_of_a_correction_must_still_be_needed(tmp_path, monkeypatch) -> None:
    lines = tmp_path / "table_corrections.csv"
    head = "table,key,column,was,value,source,reason\n"
    lines.write_text(head + "audit_recount_laws,State_Abbr=AL;Year=2024|2028,flag,true,false,,\n")
    monkeypatch.setattr(answers, "TABLE_CORRECTIONS", lines)
    answers.corrections.cache_clear()
    con = duckdb.connect()
    con.execute("""CREATE TABLE uncorrected_audit_recount_laws AS
        SELECT 'AL' AS "State_Abbr", 2024 AS "Year", true AS flag""")
    unused = con.execute(answers.unused_corrections(["audit_recount_laws"])).fetchall()
    assert unused == [("audit_recount_laws State_Abbr=AL;Year=2028 flag",)]
    lines.write_text(head + "audit_recount_law,State_Abbr=AL,flag,true,false,,\n")
    answers.corrections.cache_clear()
    with pytest.raises(ValueError, match="unknown tables: .*audit_recount_law'"):
        answers.corrections("audit_recount_laws")
    answers.corrections.cache_clear()


def test_the_checksum_of_the_survey_file_is_kept(tmp_path) -> None:
    survey = tmp_path / "timeseries.parquet"
    survey.write_bytes(b"counts")
    inputs = [
        {"name": "timeseries_file_0", "path": str(survey)},
        {"name": "corrections_file_0", "path": "elsewhere"},
    ]
    digest = sha256(b"counts").hexdigest()
    assert answers.files_read({"inputs": inputs}) == {"timeseries.parquet": digest}


def test_no_source_reads_a_file_that_a_table_writes() -> None:
    patterns = {
        (name, pattern.rsplit("/", 1)[-1])
        for name, source in answers.SOURCES.items()
        for pattern in source.get("files", [source.get("path", "")])
    }
    clashes = {
        (name, table)
        for name, pattern in patterns
        for table in answers.TABLES
        if fnmatch(f"{table}.parquet", pattern)
    }
    assert not clashes


def test_no_file_is_declared_twice() -> None:
    first = [json.dumps(s["files"][:1]) for s in answers.SOURCES.values() if "files" in s]
    assert len(first) == len(set(first))


def test_every_source_made_elsewhere_says_what_made_it() -> None:
    here = [Path(f"{path.stem}.parquet") for path in (answers.ROOT / "sources").glob("*.json")]
    survey = {"timeseries", "timeseries_details", "timeseries_sentinels", "timeseries_missingness"}
    survey |= {"eavs_geo_bridge", "state_rates", "policy_survey"}
    others = {
        name
        for name, source in answers.SOURCES.items()
        if "asset" not in source and not answers.newest(source, here)
    }
    named = {name for name, source in answers.SOURCES.items() if "made_by" in source}
    assert named == others - survey


def test_a_missing_file_stops_the_build_unless_it_is_optional(folders, capsys) -> None:
    with pytest.raises(FileNotFoundError, match="law_in_force_elections"):
        answers.job(*folders, ["law_in_force_master_panel"])
    optional = {name for name, source in answers.SOURCES.items() if "optional" in source}
    with pytest.raises(FileNotFoundError) as error:
        answers.job(*folders, list(answers.CONTRACTS))
    assert not [name for name in optional if f"{name} (" in str(error.value)]
    answers.job(*folders, ["law_in_force_master_panel"], allow_missing=True)
    assert "law_in_force_elections" in capsys.readouterr().err


def test_a_source_reads_the_newest_file(folders) -> None:
    data, out, work = folders
    (data / "external").mkdir()
    for year in (2024, 2025):
        table = pa.table(COUNTY | {"acs_end_year": [year]})
        pq.write_table(table, data / "external" / f"county_cvap_5yr_{year}.parquet")
    job = answers.job(data, out, work, ["dim_county_2022"], allow_missing=True)
    paths = [i["path"] for i in job["inputs"] if i["name"].startswith("county_cvap_file")]
    assert [Path(path).name for path in paths] == ["county_cvap_5yr_2025.parquet"]


def test_every_reference_list_is_found(tmp_path) -> None:
    lists = [name for name, source in answers.SOURCES.items() if "asset" in source]
    assert lists
    for name in lists:
        assert pq.read_metadata(answers.asset_file(name, tmp_path)).num_rows > 0


def test_a_source_that_was_built_here_is_used_before_an_older_one(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(answers, "OUT", tmp_path / "out")
    built = tmp_path / "out" / "data" / "covi_values.parquet"
    older = tmp_path / "old" / "external" / "covi_values.parquet"
    for path in (built, older):
        path.parent.mkdir(parents=True)
        pq.write_table(pa.table({"Year": [2024]}), path)
    assert answers.find_files("covi", tmp_path / "old") == [built]
    built.unlink()
    assert answers.find_files("covi", tmp_path / "old") == [older]


def test_every_column_read_from_a_table_built_here_is_in_its_contract() -> None:
    checked = 0
    for contract in (answers.ROOT / "sources").glob("*.json"):
        table = json.loads(contract.read_text())["schema"][0]
        columns = {column["name"] for column in table["properties"]}
        for name, source in answers.SOURCES.items():
            if not answers.newest(source, [Path(f"{contract.stem}.parquet")]):
                continue
            for column, rule in source["columns"].items():
                rule = {"rule": rule} if isinstance(rule, str) else rule
                if "missing" not in rule and rule["rule"] not in ("words", "flag"):
                    wanted = set(rule.get("from", [column]))
                    assert wanted & columns, f"{name}.{column} is not in {contract.name}"
            checked += 1
    assert checked > 30


def test_a_republished_file_is_found_under_its_new_folder(monkeypatch, tmp_path):
    moved = Path("objects/1a2b/timeseries.parquet")
    monkeypatch.setattr(answers, "OUT", tmp_path)
    monkeypatch.setattr(answers, "published_files", lambda: [Path("cleaned/other.parquet"), moved])
    monkeypatch.setattr(answers, "published", lambda path: path)
    assert answers.find_files("timeseries", None) == [moved]


def test_a_renamed_column_stops_the_build(folders) -> None:
    data, out, work = folders
    renamed = {name.replace("_moe", "_margin"): values for name, values in COUNTY.items()}
    (data / "external").mkdir()
    pq.write_table(pa.table(renamed), data / "external" / "county_cvap_5yr_2024.parquet")
    with pytest.raises(ValueError, match=r"renamed\? county_cvap \(cvap_5yr_moe\)"):
        answers.job(data, out, work, ["dim_county_2022"], allow_missing=True)


def test_a_table_that_failed_its_checks_is_not_replaced_by_an_older_one(monkeypatch, tmp_path):
    (tmp_path / "failed").mkdir()
    (tmp_path / "failed" / "county_cvap_5yr.parquet").touch()
    monkeypatch.setattr(answers, "OUT", tmp_path)
    monkeypatch.setattr(answers, "published_files", lambda: [Path("county_cvap_5yr.parquet")])
    with pytest.raises(ValueError, match="failed its checks"):
        answers.find_files("county_cvap", None)


def test_county_rule_rejects_mcd_and_zero_codes() -> None:
    expr = answers.clean("raw_code", "county", pa.string())
    con = duckdb.connect()
    samples = [
        ("1001", "01001"),
        ("01001.0", "01001"),
        ("0100100000", "01001"),
        ("0900174190", None),
        ("00000", None),
        ("0000000000", None),
        ("123456", None),
        ("02000", "02000"),
    ]
    con.execute("CREATE TABLE codes (raw_code VARCHAR)")
    con.executemany("INSERT INTO codes VALUES (?)", [(s,) for s, _ in samples])
    got = [r[0] for r in con.execute(f"SELECT {expr} FROM codes").fetchall()]
    assert got == [expected for _, expected in samples]


def test_table_corrections_sha256_pin_matches_and_fails_closed(tmp_path, monkeypatch) -> None:
    lines = answers.TABLE_CORRECTIONS.read_text().splitlines()
    vrs_lines = [line for line in lines if line.startswith("voter_removal_scores,")]
    assert len(vrs_lines) == 43
    pinned = answers.source_sha256_pin("voter_removal_scores")
    assert pinned
    assert all(f",sha256:{pinned}," in line for line in vrs_lines)
    sql = answers.corrected("voter_removal_scores")
    assert '"reason_mix_score" IS NOT NULL' in sql
    assert "0.024214301473998532" not in sql

    bad = tmp_path / "table_corrections.csv"
    bad.write_text(
        "table,key,column,was,value,source,reason\n"
        "voter_removal_scores,county_fips_2022=09110;Year=2018,reason_mix_score,sha256:deadbeef,,,\n"
    )
    monkeypatch.setattr(answers, "TABLE_CORRECTIONS", bad)
    answers.corrections.cache_clear()
    with pytest.raises(ValueError, match="hash mismatch for voter_removal_scores"):
        answers.corrections("voter_removal_scores")
    answers.corrections.cache_clear()
