"""The answer tables' job reads each source file once and builds everything else itself."""

from fnmatch import fnmatch
import json
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import answers


@pytest.fixture
def folders(tmp_path: Path) -> tuple[Path, Path, Path]:
    data = tmp_path / "data"
    data.mkdir()
    return data, tmp_path / "out", tmp_path / "work"


def test_every_table_builds_and_every_source_is_read(folders) -> None:
    job = answers.job(*folders, list(answers.OUTPUTS), allow_missing=True)
    steps = [step["name"] for step in job["steps"]]
    assert len(steps) == len(set(steps))
    assert set(steps) == answers.SOURCES.keys() | answers.TABLES.keys()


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


def test_a_missing_file_stops_the_build_unless_it_is_optional(folders, capsys) -> None:
    with pytest.raises(FileNotFoundError, match="law_in_force_elections"):
        answers.job(*folders, ["law_in_force_master_panel"])
    optional = {name for name, source in answers.SOURCES.items() if "optional" in source}
    with pytest.raises(FileNotFoundError) as error:
        answers.job(*folders, list(answers.OUTPUTS))
    assert not [name for name in optional if f"{name} (" in str(error.value)]
    answers.job(*folders, ["law_in_force_master_panel"], allow_missing=True)
    assert "law_in_force_elections" in capsys.readouterr().err


def test_a_source_reads_the_newest_file(folders) -> None:
    data, out, work = folders
    (data / "external").mkdir()
    for year in (2024, 2025):
        table = pa.table({"county_fips": ["1001"], "acs_end_year": [year]})
        pq.write_table(table, data / "external" / f"county_cvap_5yr_{year}.parquet")
    job = answers.job(data, out, work, ["dim_county_2022"], allow_missing=True)
    paths = [i["path"] for i in job["inputs"] if i["name"].startswith("county_cvap_file")]
    assert [Path(path).name for path in paths] == ["county_cvap_5yr_2025.parquet"]


def test_every_reference_list_is_found(tmp_path) -> None:
    lists = [name for name, source in answers.SOURCES.items() if "asset" in source]
    assert lists
    for name in lists:
        assert pq.read_metadata(answers.asset_file(name, tmp_path)).num_rows > 0


def test_a_source_that_was_built_here_is_used_before_the_published_one(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(answers, "OUT", tmp_path / "out")
    monkeypatch.setattr(answers, "WORK", tmp_path / "work")
    (tmp_path / "out" / "data").mkdir(parents=True)
    built = tmp_path / "out" / "data" / "covi_values.parquet"
    pq.write_table(pa.table({"Year": [2024]}), built)
    monkeypatch.setattr(answers, "published_files", lambda: [Path("external/covi_scores.parquet")])
    found = answers.source_files("covi", answers.gather(["covi"]))
    assert [path.resolve() for path in found] == [built]
