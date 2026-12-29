"""The answer tables' job reads each source file once and builds everything else itself."""

import errno
from fnmatch import fnmatch
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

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
    other = tmp_path / "county_cvap_5yr_2024.parquet"
    other.write_bytes(b"cvap")
    inputs = [
        {"name": "timeseries_file_0", "path": str(survey)},
        {"name": "county_cvap_file_0", "path": str(other)},
        {"name": "corrections_file_0", "path": "elsewhere"},
    ]
    assert answers.files_read({"inputs": inputs}) == {
        "timeseries.parquet": sha256(b"counts").hexdigest(),
        "county_cvap_5yr_2024.parquet": sha256(b"cvap").hexdigest(),
    }


def test_files_read_separates_local_built_inputs(tmp_path) -> None:
    built_dir = tmp_path / "out" / "data"
    built_dir.mkdir(parents=True)
    local_built = built_dir / "openfema_disasters.parquet"
    local_built.write_bytes(b"built")
    stray_external = built_dir / "policy_survey.parquet"
    stray_external.write_bytes(b"stray-policy")
    external = tmp_path / "cleaned" / "timeseries.parquet"
    external.parent.mkdir(parents=True)
    external.write_bytes(b"live")
    inputs = [
        {"name": "fema_declarations_file_0", "path": str(local_built)},
        {"name": "policy_survey_file_0", "path": str(stray_external)},
        {"name": "timeseries_file_0", "path": str(external)},
        {"name": "timeseries_details_file_0", "path": str(external)},
    ]
    assert answers.files_read({"inputs": inputs}, built_dir=built_dir) == {
        "policy_survey.parquet": sha256(b"stray-policy").hexdigest(),
        "timeseries.parquet": sha256(b"live").hexdigest(),
    }
    assert answers.files_built({"inputs": inputs}, built_dir=built_dir) == {
        "openfema_disasters.parquet": sha256(b"built").hexdigest(),
    }


def test_clean_county_rejects_short_codes_without_state_prefix() -> None:
    con = duckdb.connect()
    expr = answers.clean("v", "county", pa.string())
    got = con.execute(
        f"SELECT v, {expr} FROM (VALUES ('1'), ('123'), ('1001'), ('01001'), ('5507900000'), ('5507953000'), ('00123')) t(v)"
    ).fetchall()
    assert got == [
        ("1", None),
        ("123", None),
        ("1001", "01001"),
        ("01001", "01001"),
        ("5507900000", "55079"),
        ("5507953000", None),
        ("00123", None),
    ]


def test_published_cache_verifies_manifest_sha256_atomically(tmp_path) -> None:
    import httpx

    payload = b"good-parquet-bytes"
    digest = sha256(payload).hexdigest()
    rel = Path("external/demo.parquet")
    members = {rel: {"url": f"{answers.FILES}/{rel.as_posix()}", "sha256": digest}}
    cached = tmp_path / "published" / rel
    cached.parent.mkdir(parents=True)
    cached.write_bytes(b"stale-bytes")
    seen_ua: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_ua.append(request.headers.get("user-agent"))
        return httpx.Response(200, content=payload, request=request)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        out = answers.published(
            rel, client=client, sleep=lambda _: None, work_dir=tmp_path, members=members
        )
        assert out == cached and out.read_bytes() == payload
        assert seen_ua == [answers.USER_AGENT]
        # Second call reuses verified cached bytes with zero extra network call.
        assert (
            answers.published(
                rel, client=client, sleep=lambda _: None, work_dir=tmp_path, members=members
            )
            == cached
        )
        assert len(seen_ua) == 1
        # Corrupt manifest digest fails closed without overwriting verified cache or retrying.
        bad_members = {rel: {"url": f"{answers.FILES}/{rel.as_posix()}", "sha256": "0" * 64}}
        sleeps: list[float] = []
        with pytest.raises(ValueError, match="sha256"):
            answers.published(
                rel, client=client, sleep=sleeps.append, work_dir=tmp_path, members=bad_members
            )
        assert sleeps == []
        assert len(seen_ua) == 2
        assert cached.read_bytes() == payload


def test_files_read_qualifies_colliding_partition_basenames(tmp_path) -> None:
    a = tmp_path / "precinct_crosswalk_2024" / "state=AL.parquet"
    b = tmp_path / "precinct_block_weights_2024" / "state=AL.parquet"
    a.parent.mkdir()
    b.parent.mkdir()
    a.write_bytes(b"crosswalk-al")
    b.write_bytes(b"weights-al")
    inputs = [
        {"name": "timeseries_file_0", "path": str(a)},
        {"name": "state_rates_file_0", "path": str(b)},
    ]
    assert answers.files_read({"inputs": inputs}) == {
        "precinct_crosswalk_2024/state=AL.parquet": sha256(b"crosswalk-al").hexdigest(),
        "precinct_block_weights_2024/state=AL.parquet": sha256(b"weights-al").hexdigest(),
    }


def test_published_manifest_requires_sha256() -> None:
    import httpx

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url).endswith("current.json"):
            return httpx.Response(
                200,
                json={"release_id": "r1", "release_manifest": {"remote_key": "m.json"}},
                request=request,
            )
        return httpx.Response(200, json={"logical_tables": []}, request=request)

    with (
        httpx.Client(transport=httpx.MockTransport(handler)) as client,
        pytest.raises(ValueError, match="omits sha256"),
    ):
        answers._fetch_published_manifest(client=client, sleep=lambda _: None)


def test_recipe_includes_answers_ddk_and_limits() -> None:
    before = answers.recipe()
    assert len(before) == 64
    assert (answers.ROOT / "answers_io.py").is_file()
    assert (answers.ROOT / "answers_receipts.py").is_file()
    assert (answers.ROOT / "answers.ddk.json").is_file()
    assert (answers.HERE / "limits.json").is_file()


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
    # The survey has hundreds of columns, so its list of them is in parts.
    parts = {"timeseries_details", "timeseries_other_answers"}
    sources = [s for name, s in answers.SOURCES.items() if name not in parts]
    first = [json.dumps(s["files"][:1]) for s in sources if "files" in s]
    assert len(first) == len(set(first))


def test_every_source_made_elsewhere_says_what_made_it() -> None:
    here = [Path(f"{path.stem}.parquet") for path in (answers.ROOT / "sources").glob("*.json")]
    survey = {"timeseries", "timeseries_details", "timeseries_other_answers"}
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


def test_a_table_lacks_files_if_a_table_that_it_reads_does(folders) -> None:
    given = {n for n in answers.SOURCES if n != "silver_enr_ballot_mode_rollup"}

    def planned() -> dict:
        job = answers.job(
            *folders, ["stage_reconciliation_county", "dim_state"], allow_missing=True
        )
        return job | {"inputs": [{"name": f"{name}_file_0"} for name in sorted(given)]}

    assert answers.without_files(planned()) == {
        "enr_ballot_mode_county_summary",
        "stage_reconciliation_county",
    }
    given.add("silver_enr_ballot_mode_rollup")
    assert answers.without_files(planned()) == set()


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
    assert {"ct_towns", "historical_places"} <= set(lists)
    for name in lists:
        csv_path = answers.HERE / "assets" / answers.SOURCES[name]["asset"]
        assert csv_path.is_file(), f"missing local asset {csv_path}"
        assert pq.read_metadata(answers.asset_file(name, tmp_path)).num_rows > 0

    empty_assets = tmp_path / "empty_assets"
    empty_assets.mkdir()
    with pytest.raises(FileNotFoundError, match="missing local asset for ct_towns"):
        answers.asset_file("ct_towns", tmp_path, assets_dir=empty_assets)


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


def test_literal_and_corrected_quote_string_fips_and_validate_kinds() -> None:
    assert answers.literal("09110", "string") == "'09110'"
    assert answers.literal("18141", "string") == "'18141'"
    assert answers.literal("true", "string") == "'true'"
    assert answers.literal("a'b", "string") == "'a''b'"
    assert answers.literal("09110") == "'09110'"
    assert answers.literal("2018", "integer") == "2018"
    assert answers.literal("-1", "integer") == "-1"
    assert answers.literal("0", "integer") == "0"
    assert answers.literal("2018", "number") == "2018"
    assert answers.literal("-1", "number") == "-1"
    assert answers.literal("0.5", "number") == "0.5"
    assert answers.literal("0", "number") == "0"
    assert answers.literal("true", "boolean") == "true"
    assert answers.literal("false", "boolean") == "false"
    assert answers.literal("", "number") == "NULL"
    assert answers.literal("", "integer") == "NULL"
    with pytest.raises(ValueError, match="invalid boolean literal"):
        answers.literal("yes", "boolean")
    with pytest.raises(ValueError, match="invalid integer literal"):
        answers.literal("2024.5", "integer")
    with pytest.raises(ValueError, match="invalid integer literal"):
        answers.literal("09110", "integer")
    with pytest.raises(ValueError, match="invalid numeric literal"):
        answers.literal("09110", "number")
    with pytest.raises(ValueError, match="invalid numeric literal"):
        answers.literal("abc", "number")
    with pytest.raises(ValueError, match="unknown literal kind"):
        answers.literal("1", "bogus")
    assert answers._column_kind("voter_removal_scores", "county_fips_2022") == "string"
    assert answers._column_kind("voter_removal_scores", "Year") == "integer"
    assert answers._column_kind("voter_removal_scores", "reason_mix_score") == "number"
    assert answers._column_kind("voter_removal_scores", "is_unusual") == "boolean"
    assert answers._column_kind("mart_1_turnout_residual_votes", "State_Abbr") == "string"
    assert answers._column_kind("mart_1_turnout_residual_votes", "Year") == "integer"
    assert answers._column_kind("mart_1_turnout_residual_votes", "eavs_turnout_tot") == "number"
    assert answers._column_kind("mart_1_turnout_residual_votes", "has_state_rates") == "boolean"
    assert answers._column_kind("audit_recount_laws", "audit_statute_required_flag") is None
    with pytest.raises(ValueError, match="unknown column 'bogus_col' on voter_removal_scores"):
        answers._column_kind("voter_removal_scores", "bogus_col")
    with pytest.raises(
        ValueError, match="unknown column 'bogus_col' on mart_1_turnout_residual_votes"
    ):
        answers._column_kind("mart_1_turnout_residual_votes", "bogus_col")
    sql = answers.corrected("voter_removal_scores")
    assert "\"county_fips_2022\" = '09110'" in sql
    assert "\"county_fips_2022\" = '18141'" in sql
    assert '"Year" = 2018' in sql


def test_duckdb_applies_string_fips_corrections_without_int_cast() -> None:
    con = duckdb.connect()
    con.execute("""
        CREATE TABLE uncorrected_voter_removal_scores AS
        SELECT * FROM (VALUES
            ('01001', 2018, 3.0),
            ('09110', 2018, 1.0),
            ('9110', 2018, 2.0),
            ('18141', 2018, 5.0),
            ('NONNUMERIC', 2018, 4.0)
        ) t (county_fips_2022, "Year", reason_mix_score)
    """)
    rows = con.execute(
        f"{answers.corrected('voter_removal_scores')} ORDER BY county_fips_2022"
    ).fetchall()
    assert rows == [
        ("01001", 2018, 3.0),
        ("09110", 2018, None),
        ("18141", 2018, None),
        ("9110", 2018, 2.0),
        ("NONNUMERIC", 2018, 4.0),
    ]
    unused = [
        line
        for (line,) in con.execute(answers.unused_corrections(["voter_removal_scores"])).fetchall()
    ]
    assert "voter_removal_scores county_fips_2022=09110;Year=2018 reason_mix_score" not in unused
    assert "voter_removal_scores county_fips_2022=18141;Year=2018 reason_mix_score" not in unused
    assert "voter_removal_scores county_fips_2022=09120;Year=2018 reason_mix_score" in unused


def run_docspec(spec: Path) -> None:
    limits = str(answers.HERE / "limits.json")
    command = [answers.DOCSPEC, "--limits", limits, "job", "--spec", str(spec)]
    done = subprocess.run(command, check=False, cwd=answers.ROOT, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr + done.stdout


def test_a_postal_district_is_found_under_both_of_its_names(folders) -> None:
    if shutil.which(answers.DOCSPEC) is None:
        pytest.skip("docspec binary not available")
    data, out, work = folders
    columns = dict.fromkeys(answers.SOURCES["usps_spm_zcta3"]["columns"], pa.nulls(3))
    columns |= {"Year": [2026] * 3, "week": ["2026-W41"] * 3, "mail_class": ["election_mail"] * 3}
    columns |= {"district_name": ["DE-PA2", "DE-PA2", "CALIFORNIA 1"]}
    columns |= {"zcta3": ["190", "191", "945"]}
    (data / "external").mkdir()
    pq.write_table(pa.table(columns), data / "external" / "usps_spm_zcta3.parquet")
    job = answers.job(data, out, work, ["dim_postal_district"])
    (work / "job.json").write_text(json.dumps(job))
    run_docspec(work / "job.json")
    names = ("postal_district", "report_name", "zcta3_count")
    assert pq.read_table(out / "dim_postal_district.parquet").to_pylist() == [
        dict(zip(names, ("CALIFORNIA 1", "California 1", 1), strict=True)),
        dict(zip(names, ("DE-PA2", "De-Pa2", 2), strict=True)),
    ]


def test_docspec_applies_leading_zero_fips_correction_without_int_cast(tmp_path: Path) -> None:
    if shutil.which(answers.DOCSPEC) is None:
        pytest.skip("docspec binary not available")
    work = tmp_path / "work"
    work.mkdir()
    src = work / "vrs.parquet"
    pq.write_table(
        pa.table(
            {
                "county_fips_2022": ["09110", "9110", "01001", "NONNUMERIC"],
                "Year": [2018, 2018, 2018, 2018],
                "reason_mix_score": [1.0, 2.0, 3.0, 4.0],
            }
        ),
        src,
    )
    vrs_cols = [
        {
            "name": "county_fips_2022",
            "physicalType": "Utf8",
            "primaryKey": True,
            "primaryKeyPosition": 1,
        },
        {"name": "Year", "physicalType": "Int64", "primaryKey": True, "primaryKeyPosition": 2},
        {"name": "reason_mix_score", "physicalType": "Float64"},
    ]
    line_cols = [
        {"name": "line", "physicalType": "Utf8", "primaryKey": True, "primaryKeyPosition": 1}
    ]
    spec = {
        "id": "vrs_fips_test",
        "scratch": str(work.resolve()),
        "functions": [{"path": str(answers.ROOT / "functions")}],
        "inputs": [{"kind": "parquet", "name": "vrs_in", "path": str(src.resolve())}],
        "steps": [
            {
                "name": "uncorrected_voter_removal_scores",
                "sql": "SELECT * FROM vrs_in",
                "materialize": True,
            },
            {"name": "voter_removal_scores", "sql": answers.corrected("voter_removal_scores")},
            {
                "name": answers.UNUSED,
                "sql": answers.unused_corrections(["voter_removal_scores"]),
            },
        ],
        "outputs": [
            answers.output("voter_removal_scores", work, vrs_cols),
            answers.output(answers.UNUSED, work, line_cols),
        ],
    }
    spec_path = work / "job.json"
    spec_path.write_text(json.dumps(spec))
    run_docspec(spec_path)
    rows = pq.read_table(work / "voter_removal_scores.parquet").to_pylist()
    assert rows == [
        {"county_fips_2022": "01001", "Year": 2018, "reason_mix_score": 3.0},
        {"county_fips_2022": "09110", "Year": 2018, "reason_mix_score": None},
        {"county_fips_2022": "9110", "Year": 2018, "reason_mix_score": 2.0},
        {"county_fips_2022": "NONNUMERIC", "Year": 2018, "reason_mix_score": 4.0},
    ]
    unused = pq.read_table(work / f"{answers.UNUSED}.parquet")["line"].to_pylist()
    assert "voter_removal_scores county_fips_2022=09110;Year=2018 reason_mix_score" not in unused
    assert "voter_removal_scores county_fips_2022=09120;Year=2018 reason_mix_score" in unused


def test_expand_includes_dict_columns_and_fails_on_empty_match() -> None:
    cols = [c.strip() for c in answers.expand("{each number in mohr_mit_opcap: $c}").split(",")]
    assert "total" in cols
    assert len(cols) == 17
    with pytest.raises(ValueError, match="no 'nonexistent' columns in 'mohr_mit_opcap'"):
        answers.expand("{each nonexistent in mohr_mit_opcap: $c}")


def test_main_unlinks_stale_unused_corrections_when_not_planned(tmp_path, monkeypatch) -> None:
    out_dir, work_dir = tmp_path / "out", tmp_path / "work"
    scratch = work_dir / "answers"
    scratch.mkdir(parents=True)
    stale = scratch / f"{answers.UNUSED}.parquet"
    stale.write_bytes(b"stale-parquet")
    monkeypatch.setattr(answers, "OUT", out_dir)
    monkeypatch.setattr(answers, "WORK", work_dir)
    monkeypatch.setattr(
        answers, "job", lambda *_a, **_kw: {"inputs": [], "steps": [], "outputs": []}
    )
    monkeypatch.setattr(answers, "empty_tables", lambda *_: [])
    monkeypatch.setattr(answers, "wrong_rows", lambda *_: [])
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 0, stdout="{}", stderr=""),
    )
    monkeypatch.setattr(sys, "argv", ["answers.py", "--allow-missing"])
    answers.main()
    assert not stale.exists()


def test_published_closes_fd_and_removes_tmp_on_http_error(tmp_path) -> None:
    import httpx

    rel = Path("external/fail.parquet")
    members = {rel: {"url": f"{answers.FILES}/{rel.as_posix()}", "sha256": "a" * 64}}

    created: list[tuple[int, Path]] = []
    real_mkstemp = tempfile.mkstemp

    def tracking_mkstemp(*args, **kwargs):
        fd, name = real_mkstemp(*args, **kwargs)
        created.append((fd, Path(name)))
        return fd, name

    def failing_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    sleeps: list[float] = []
    with (
        httpx.Client(transport=httpx.MockTransport(failing_handler)) as client,
        pytest.raises(httpx.HTTPError),
    ):
        answers.published(
            rel,
            client=client,
            sleep=sleeps.append,
            work_dir=tmp_path,
            members=members,
            mkstemp=tracking_mkstemp,
        )
    assert len(created) == answers.HTTP_MAX_ATTEMPTS
    assert sleeps == [1.0, 2.0]
    for fd, tmp in created:
        assert not tmp.exists()
        still_open = False
        try:
            os.fstat(fd)
            still_open = True
        except OSError as exc:
            assert exc.errno == errno.EBADF
        if still_open:
            os.close(fd)
        assert not still_open, "raw temp file descriptor leaked on HTTP error"


def test_published_retries_transient_5xx_and_midstream_drop_and_fails_fast_on_404(tmp_path) -> None:
    import httpx

    payload = b"recovered-parquet-bytes"
    digest = sha256(payload).hexdigest()
    rel = Path("external/flaky.parquet")
    members = {rel: {"url": f"{answers.FILES}/{rel.as_posix()}", "sha256": digest}}

    # 1. Transient 500 + 503 recover on attempt 3 with exponential backoff.
    attempts = 0

    def flaky_5xx(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(500, text="Internal Server Error", request=request)
        if attempts == 2:
            return httpx.Response(503, text="Service Unavailable", request=request)
        return httpx.Response(200, content=payload, request=request)

    sleeps: list[float] = []
    with httpx.Client(transport=httpx.MockTransport(flaky_5xx)) as client:
        out = answers.published(
            rel, client=client, sleep=sleeps.append, work_dir=tmp_path, members=members
        )
    assert out.read_bytes() == payload
    assert attempts == 3
    assert sleeps == [1.0, 2.0]

    # 2. Mid-stream TransportError discards partial bytes and recovers cleanly on attempt 2.
    out.unlink()
    stream_calls = 0

    class BrokenStream(httpx.SyncByteStream):
        def __iter__(self):
            yield b"partial-corrupt-"
            raise httpx.RemoteProtocolError("connection dropped mid-stream")

    def midstream_drop(request: httpx.Request) -> httpx.Response:
        nonlocal stream_calls
        stream_calls += 1
        if stream_calls == 1:
            return httpx.Response(200, stream=BrokenStream(), request=request)
        return httpx.Response(200, content=payload, request=request)

    sleeps_drop: list[float] = []
    with httpx.Client(transport=httpx.MockTransport(midstream_drop)) as client:
        out2 = answers.published(
            rel, client=client, sleep=sleeps_drop.append, work_dir=tmp_path, members=members
        )
    assert out2.read_bytes() == payload
    assert stream_calls == 2
    assert sleeps_drop == [1.0]

    # 3. Retryable 429 recovers; non-retryable 403 and 404 fail fast on attempt 1.
    out2.unlink()
    calls_429 = 0

    def rate_limited(request: httpx.Request) -> httpx.Response:
        nonlocal calls_429
        calls_429 += 1
        if calls_429 == 1:
            return httpx.Response(429, text="Too Many Requests", request=request)
        return httpx.Response(200, content=payload, request=request)

    sleeps_429: list[float] = []
    with httpx.Client(transport=httpx.MockTransport(rate_limited)) as client:
        out3 = answers.published(
            rel, client=client, sleep=sleeps_429.append, work_dir=tmp_path, members=members
        )
    assert out3.read_bytes() == payload
    assert calls_429 == 2
    assert sleeps_429 == [1.0]

    for status in (403, 404):
        out3.unlink(missing_ok=True)
        calls_err = 0

        def client_err(request: httpx.Request, code: int = status) -> httpx.Response:
            nonlocal calls_err
            calls_err += 1
            return httpx.Response(code, text="Client Error", request=request)

        sleeps_err: list[float] = []
        with (
            httpx.Client(transport=httpx.MockTransport(client_err)) as client,
            pytest.raises(httpx.HTTPStatusError),
        ):
            answers.published(
                rel, client=client, sleep=sleeps_err.append, work_dir=tmp_path, members=members
            )
        assert calls_err == 1
        assert sleeps_err == []


def test_fetch_published_manifest_retries_5xx_on_pooled_client() -> None:
    import httpx

    manifest_body = json.dumps({"logical_tables": []}).encode()
    manifest_sha = sha256(manifest_body).hexdigest()
    hits: dict[str, int] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        key = Path(request.url.path).name
        hits[key] = hits.get(key, 0) + 1
        if hits[key] == 1:
            return httpx.Response(502, text="Bad Gateway", request=request)
        if key == "current.json":
            return httpx.Response(
                200,
                json={
                    "release_id": "r1",
                    "release_manifest": {
                        "remote_key": "ddk-catalogs/eavs-clc/releases/r1/catalog/release.manifest.json",
                        "sha256": manifest_sha,
                    },
                },
                request=request,
            )
        return httpx.Response(200, content=manifest_body, request=request)

    sleeps: list[float] = []
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        got = answers._fetch_published_manifest(client=client, sleep=sleeps.append)
    assert got == {"logical_tables": []}
    assert hits == {"current.json": 2, "release.manifest.json": 2}
    assert sleeps == [1.0, 1.0]
    assert answers._http_client() is answers._http_client()


def test_write_check_tables_single_pass_matches_baseline_union_all(tmp_path) -> None:
    con = duckdb.connect(config={"threads": 1})
    con.execute("""
        CREATE TABLE dim_county_2022 AS SELECT * FROM (VALUES
            ('AL', '01001'), ('AL', '01003'), ('CA', '06001')
        ) t ("State_Abbr", county_fips_2022);
        CREATE TABLE state_t AS SELECT * FROM (VALUES
            (2020, 'AL', 100, -2.5, 'ok', true),
            (2020, 'CA', 200, NULL::DOUBLE, NULL::VARCHAR, false),
            (2024, 'AL', 150, 3.5, 'good', true),
            (2024, 'CA', NULL::BIGINT, NULL::DOUBLE, NULL::VARCHAR, NULL::BOOLEAN),
            (2026, 'AL', 50, 1.0, 'early', false)
        ) t ("Year", "State_Abbr", shared_num, rate_val, shared_txt, flag_col);
        CREATE TABLE county_t AS SELECT * FROM (VALUES
            (2020, '01001', 'mail', 60, 'ok'),
            (2020, '01003', 'ed', 40, 'ok'),
            (2024, '01001', 'mail', 90, 'good'),
            (2024, '06001', 'mail', 210, 'good')
        ) t ("Year", county_fips_2022, mode_pk, shared_num, shared_txt);
        CREATE TABLE solo_t AS SELECT * FROM (VALUES
            (2024, 'AL', '01001', 7)
        ) t ("Year", "State_Abbr", county_fips_2022, only_here);
        CREATE TABLE empty_t (
            "Year" BIGINT, "State_Abbr" VARCHAR, county_fips_2022 VARCHAR, shared_num BIGINT
        );
    """)
    schemas = {
        "state_t": [
            {"name": "Year", "physicalType": "Int64", "primaryKey": True},
            {"name": "State_Abbr", "physicalType": "Utf8", "primaryKey": True},
            {"name": "shared_num", "physicalType": "Int64"},
            {"name": "rate_val", "physicalType": "Float64"},
            {"name": "shared_txt", "physicalType": "Utf8"},
            {"name": "flag_col", "physicalType": "Boolean"},
        ],
        "county_t": [
            {"name": "Year", "physicalType": "Int64", "primaryKey": True},
            {"name": "county_fips_2022", "physicalType": "Utf8", "primaryKey": True},
            {"name": "mode_pk", "physicalType": "Utf8", "primaryKey": True},
            {"name": "shared_num", "physicalType": "Int64"},
            {"name": "shared_txt", "physicalType": "Utf8"},
        ],
        "solo_t": [
            {"name": "Year", "physicalType": "Int64", "primaryKey": True},
            {"name": "State_Abbr", "physicalType": "Utf8"},
            {"name": "county_fips_2022", "physicalType": "Utf8", "primaryKey": True},
            {"name": "only_here", "physicalType": "Int64"},
        ],
        "empty_t": [
            {"name": "Year", "physicalType": "Int64", "primaryKey": True},
            {"name": "State_Abbr", "physicalType": "Utf8"},
            {"name": "county_fips_2022", "physicalType": "Utf8", "primaryKey": True},
            {"name": "shared_num", "physicalType": "Int64"},
        ],
    }

    # Build reference baseline via original per-column UNION ALL logic.
    base_dir, new_dir = tmp_path / "baseline", tmp_path / "single_pass"
    base_dir.mkdir()
    new_dir.mkdir()
    from collections import Counter

    uses = Counter(c["name"] for cols in schemas.values() for c in cols)
    base_state, base_place = [], []
    for table, cols in schemas.items():
        names = [c["name"] for c in cols]
        place = next(n for n in answers.PLACES if n in names)
        head = {"Year", "State_Abbr", place, "eavs_row_id"}
        parts = [f'"{c["name"]}"' for c in cols if c.get("primaryKey") and c["name"] not in head]
        state = "" if "State_Abbr" in names else ', dim_county_2022."State_Abbr"'
        joined = "" if "State_Abbr" in names else "JOIN dim_county_2022 USING (county_fips_2022)"
        con.execute(f"""
            CREATE TEMP TABLE base_dated_{table} AS
            WITH years AS (SELECT "Year", count(*) AS n FROM {table} GROUP BY 1),
            full_years AS (
              SELECT "Year", row_number() OVER (ORDER BY "Year" DESC) - 1 AS elections_ago
              FROM years WHERE n * 2 >= (SELECT max(n) FROM years)
            )
            SELECT {table}.*, coalesce(
              elections_ago, CASE WHEN "Year" > (SELECT max("Year") FROM full_years) THEN -1 END
            ) AS elections_ago{state}
            FROM {table} LEFT JOIN full_years USING ("Year") {joined}
        """)
        measures = [c for c in cols if c["name"] not in head and not c.get("primaryKey")]
        compared = [c for c in measures if uses[c["name"]] > 1] or measures[:1]
        for col in measures:
            cname = col["name"]
            is_num = col["physicalType"] not in ("Utf8", "Boolean")
            num = f"CAST({f'"{cname}"' if is_num else 'NULL'} AS DOUBLE)"
            start = f"""SELECT '{table}' AS "table", "Year", elections_ago, "State_Abbr" """
            base_state.append(f"""{start}, '{cname}' AS item, count(*) AS rows,
                count("{cname}") AS filled, sum({num}) AS total,
                max(abs({num})) AS largest FROM base_dated_{table} GROUP BY ALL""")
            if col in compared:
                val = num if is_num else f'"{cname}"'
                pargs = ", ".join(parts) or "''"
                base_place.append(f"""{start}, '{place}' AS place_kind, "{place}" AS place,
                    concat_ws(' ', {pargs}) AS part, '{cname}' AS item,
                    CAST({val} AS VARCHAR) AS value FROM base_dated_{table}""")
    for name, sels in {"numbers_by_state": base_state, "values_by_place": base_place}.items():
        con.execute(f"COPY ({' UNION ALL '.join(sels)}) TO '{base_dir / name}.parquet'")

    answers.write_check_tables(con, new_dir, tables=schemas)

    # All dated_* temp tables created by write_check_tables are cleaned up.
    leftover = [
        r[0] for r in con.execute("SHOW TABLES").fetchall() if str(r[0]).startswith("dated_")
    ]
    assert leftover == []

    def sort_key(row: dict) -> tuple:
        return tuple((v is None, "" if v is None else repr(v)) for v in row.values())

    for fname in ("numbers_by_state.parquet", "values_by_place.parquet"):
        base_tbl = pq.read_table(base_dir / fname)
        new_tbl = pq.read_table(new_dir / fname)
        assert [(f.name, f.type) for f in new_tbl.schema] == [
            (f.name, f.type) for f in base_tbl.schema
        ], f"{fname} column/type drift"
        assert new_tbl["item"].null_count == 0
        assert sorted(new_tbl.to_pylist(), key=sort_key) == sorted(
            base_tbl.to_pylist(), key=sort_key
        )


def test_open_check_duckdb_enforces_limits_and_cleans_spill_dir(tmp_path) -> None:
    limits = json.loads((answers.HERE / "limits.json").read_text())
    seen_dir: Path | None = None
    with answers._open_check_duckdb(spill_parent=tmp_path) as con:
        thr, mem, max_tmp, tdir = con.execute(
            "SELECT current_setting('threads'), current_setting('memory_limit'), "
            "current_setting('max_temp_directory_size'), current_setting('temp_directory')"
        ).fetchone()
        seen_dir = Path(str(tdir))
        assert int(thr) == int(limits["compute_threads"])
        assert "GiB" in str(mem) or "MiB" in str(mem) or "MB" in str(mem)
        assert "GiB" in str(max_tmp) or "MiB" in str(max_tmp) or "MB" in str(max_tmp)
        assert seen_dir.is_dir()
        assert seen_dir.parent.resolve() == tmp_path.resolve()
    assert seen_dir is not None and not seen_dir.exists()

    err_dir: Path | None = None
    with (
        pytest.raises(RuntimeError, match="check-boom"),
        answers._open_check_duckdb(spill_parent=tmp_path) as con,
    ):
        err_dir = Path(str(con.execute("SELECT current_setting('temp_directory')").fetchone()[0]))
        assert err_dir.is_dir()
        raise RuntimeError("check-boom")
    assert err_dir is not None and not err_dir.exists()


def test_finished_hashes_tables_via_streaming_digest(tmp_path) -> None:
    payload = (b"streaming_parquet_payload_" * 10_000) + b"end"
    (tmp_path / "t_stream.parquet").write_bytes(payload)
    got = answers.finished(tmp_path, contracts=("t_stream",), recipe_fn=lambda: "recipe-sha")
    assert got == {"recipe": "recipe-sha", "tables": {"t_stream": sha256(payload).hexdigest()}}


def test_unused_reasons_handles_empty_rules(tmp_path, monkeypatch) -> None:
    reasons_csv = tmp_path / "checked_answers.csv"
    reasons_csv.write_text(
        "rule,table,years,state_abbr,item,reason\nevery_county,t1,2024,AL,x,why\n"
    )
    monkeypatch.setattr(answers, "REASONS", reasons_csv)
    got = answers.unused_reasons(duckdb.connect(), [])
    assert got == [
        "checked_answers.csv line 2: nothing needs t1 in table",
        "checked_answers.csv line 2: nothing needs 2024 in years",
        "checked_answers.csv line 2: nothing needs AL in state_abbr",
        "checked_answers.csv line 2: nothing needs x in item",
    ]


def test_full_build_refuses_zero_row_contract_table(tmp_path, monkeypatch) -> None:
    out_answers = tmp_path / "out" / "answers"
    work_answers = tmp_path / "work" / "answers"
    out_answers.mkdir(parents=True)
    work_answers.mkdir(parents=True)
    pq.write_table(pa.table({"x": pa.array([], type=pa.int64())}), out_answers / "empty_t.parquet")
    pq.write_table(pa.table({"x": [1]}), out_answers / "full_t.parquet")
    assert answers.empty_tables(out_answers, ("empty_t", "full_t")) == ["empty_t"]

    monkeypatch.setattr(answers, "OUT", tmp_path / "out")
    monkeypatch.setattr(answers, "WORK", tmp_path / "work")
    monkeypatch.setattr(answers, "CONTRACTS", {"empty_t": tmp_path / "empty_t.json"})
    monkeypatch.setattr(answers, "recipe", lambda: "recipe-sha")
    monkeypatch.setattr(
        answers,
        "job",
        lambda *_a, **_kw: {"inputs": [], "steps": [], "outputs": []},
    )
    monkeypatch.setattr(
        answers.subprocess,
        "run",
        lambda *_a, **_kw: type("Done", (), {"returncode": 0, "stdout": "{}", "stderr": ""})(),
    )
    monkeypatch.setattr(answers, "wrong_rows", lambda *_a, **_kw: [])

    monkeypatch.setattr(answers.sys, "argv", ["answers.py"])
    with pytest.raises(SystemExit, match="empty_t"):
        answers.main()
    assert not (out_answers / answers.FINISHED).exists()

    monkeypatch.setattr(answers.sys, "argv", ["answers.py", "--allow-missing"])
    answers.main()
    assert not (out_answers / answers.FINISHED).exists()


def test_allow_missing_summary_classifies_all_four_table_states(
    tmp_path, monkeypatch, capsys
) -> None:
    names = ["full_ok", "partly_ok", "empty_missing", "empty_unexplained"]
    empty = ["empty_missing", "empty_unexplained"]
    lacking = {"partly_ok", "empty_missing"}
    lines = answers.allow_missing_summary(names, empty, lacking)
    assert lines == [
        "Tables with rows: full_ok partly_ok",
        "Empty, since a file is missing: empty_missing",
        "Built without a file: partly_ok",
    ]
    filled_set, empty_missing_set, partly_set = (
        set(line.split(": ", 1)[1].split()) for line in lines
    )
    # `empty_missing` is disjoint from both filled and partly; `partly` stays inside `filled` so a
    # previously populated partial table cannot remain exempted across future PRs.
    assert empty_missing_set.isdisjoint(filled_set)
    assert empty_missing_set.isdisjoint(partly_set)
    assert partly_set <= filled_set
    assert "empty_unexplained" not in (filled_set | empty_missing_set | partly_set)

    # Also verify empty lists emit clean labels without trailing spaces.
    assert answers.allow_missing_summary([], [], set()) == [
        "Tables with rows:",
        "Empty, since a file is missing:",
        "Built without a file:",
    ]

    # Wire check through `answers.main()` with `--allow-missing`.
    out_answers = tmp_path / "out" / "answers"
    work_answers = tmp_path / "work" / "answers"
    out_answers.mkdir(parents=True)
    work_answers.mkdir(parents=True)
    monkeypatch.setattr(answers, "OUT", tmp_path / "out")
    monkeypatch.setattr(answers, "WORK", tmp_path / "work")
    monkeypatch.setattr(answers, "CONTRACTS", {name: tmp_path / f"{name}.json" for name in names})
    monkeypatch.setattr(answers, "recipe", lambda: "recipe-sha")
    monkeypatch.setattr(
        answers, "job", lambda *_a, **_kw: {"inputs": [], "steps": [], "outputs": []}
    )
    monkeypatch.setattr(answers, "empty_tables", lambda *_a, **_kw: empty)
    monkeypatch.setattr(answers, "without_files", lambda *_a, **_kw: lacking)
    monkeypatch.setattr(answers, "wrong_rows", lambda *_a, **_kw: [])
    monkeypatch.setattr(
        answers.subprocess,
        "run",
        lambda *_a, **_kw: type("Done", (), {"returncode": 0, "stdout": "{}", "stderr": ""})(),
    )
    monkeypatch.setattr(answers.sys, "argv", ["answers.py", "--allow-missing"])
    answers.main()
    stdout = capsys.readouterr().out.splitlines()
    for expected in lines:
        assert expected in stdout
