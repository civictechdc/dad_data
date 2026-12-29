"""Count actual streaming passes on staged files, including the DDK comparison."""

from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from hashlib import file_digest, sha256
import json
from pathlib import Path
import sys

from ddk.platform import LocalFilesystemStorageAdapter
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from test_publish_cas import stage_release, state_bytes, survey_bytes

import publish
from read import survey_inputs_digest


@contextmanager
def parquet_reads():
    """Observe stdlib file operations on this thread without replacing any functions."""
    passes, reads = Counter(), Counter()

    def count(frame, event, arg):
        if event != "call":
            return
        if frame.f_code is file_digest.__code__:
            path = Path(frame.f_locals["fileobj"].name)
            if path.suffix == ".parquet":
                passes[path] += 1
        elif frame.f_code is Path.read_bytes.__code__:
            path = frame.f_locals["self"]
            if path.suffix == ".parquet":
                reads[path] += 1

    previous = sys.getprofile()
    sys.setprofile(count)
    try:
        yield passes, reads
    finally:
        sys.setprofile(previous)


def write_survey_run(data: Path, root: Path, rows: bytes) -> None:
    """What `ddk run` leaves after it made this `timeseries` with the survey rules in `root`."""
    data.mkdir(parents=True)
    record = {"sha256": "raw", "inputs_sha256": survey_inputs_digest("raw", root)}
    (data / "survey_filed.downloads.json").write_text(json.dumps([record]))
    (data / "split_cities.parquet").touch()
    for name in publish.SURVEY_TABLES:
        (data / f"{name}.parquet").write_bytes(rows if name == "timeseries" else b"")


def test_survey_record_and_rules_share_one_streamed_digest(tmp_path):
    file = tmp_path / "timeseries.parquet"
    rows = b"survey" * 100_000
    file.write_bytes(rows)
    data = tmp_path / "data"
    write_survey_run(data, tmp_path, rows)
    with parquet_reads() as (passes, reads):
        assert publish.unchecked_survey(file, data, root=tmp_path) == []
    assert passes == {file: 1, data / file.name: 1}
    assert not reads
    file.write_bytes(rows + b"changed")
    assert publish.unchecked_survey(file, data, root=tmp_path) == [
        "the last run made another timeseries.parquet"
    ]


def test_replacement_and_acceptance_share_ddk_candidate_digest(tmp_path):
    storage = LocalFilesystemStorageAdapter(tmp_path / "old")
    old, new = storage.root / "old", tmp_path / "dim_state.parquet"
    for file, n in [(old, 100), (new, 101)]:
        pq.write_table(pa.table({"State_Abbr": ["OH"], "places": [n]}), file)
    base = sha256(old.read_bytes()).hexdigest()
    digest = sha256(new.read_bytes()).hexdigest()
    rule = {
        "rule": "IMPACT-DATA-CHANGED",
        "column": "places",
        "group": {"State_Abbr": "OH"},
        "reason": "The state corrected one place.",
    }
    expected = tmp_path / "expected.json"
    entry = {"base": base, "file": digest, "accept": [rule]}
    expected.write_text(json.dumps({"dim_state": entry}))
    live = {"dim_state": [{"remote_key": "old", "sha256": base}]}
    table = {
        "contract_object": "dim_state",
        "contract": {"id": "state", "version": "1"},
        "members": live["dim_state"],
    }
    digests = {}

    def compare():
        return publish.unexpected_changes(
            storage, live, [new], {}, expected_path=expected, digests=digests
        )

    with parquet_reads() as (passes, reads):
        assert compare() == []
        assert digests == {new: digest}
        files = publish.replace_tables(
            {"tables": [table]}, tmp_path, contracts=("dim_state",), digests=digests
        )
    assert files == {f"data/objects/{digest}/{new.name}": new}
    assert passes[new] == 1
    assert not reads
    digests[new] = base
    assert any("staged file changed" in line for line in compare())
    assert digests[new] == base
    digests[new] = digest
    expected.write_text(json.dumps({"dim_state": entry | {"file": base}}))
    assert any("not for this new file" in line for line in compare())


def test_replace_file_without_a_map_streams_instead_of_reading_all_bytes(tmp_path):
    file = tmp_path / "direct.parquet"
    pq.write_table(pa.table({"n": [1]}), file)
    table = {"members": [{"sha256": None}]}
    with parquet_reads() as (passes, reads):
        assert publish.replace_file(table, file)
    assert passes == {file: 1}
    assert not reads
    assert table["members"][0]["sha256"] == sha256(file.read_bytes()).hexdigest()


@pytest.mark.parametrize("changed", [True, False])
def test_publish_hashes_each_private_copy_once_and_reads_only_upload_payloads(tmp_path, changed):
    storage, built, inputs = stage_release(tmp_path, changed=changed, survey=True)
    survey = tmp_path / "timeseries.parquet"
    survey.write_bytes(survey_bytes(version="corrected"))
    write_survey_run(tmp_path / "out" / "data", tmp_path, survey.read_bytes())

    with parquet_reads() as (passes, reads):
        assert (
            publish.publish(storage, built, tmp_path / "release", [survey], inputs=inputs)
            == "a" * 64
        )

    def staged(counts):
        return {p.name: n for p, n in counts.items() if p.parent.name in {"tables", "others"}}

    assert staged(passes) == {"dim_state.parquet": 1, "timeseries.parquet": 1}
    # The storage API takes one byte payload per upload. Unchanged files need none.
    expected = {"timeseries.parquet": 1}
    if changed:
        expected["dim_state.parquet"] = 1
    assert staged(reads) == expected


@pytest.mark.parametrize(
    "claim_is_live, state_full", [(False, "Ohio"), (True, "Ohio"), (False, "Changed after build")]
)
def test_build_receipt_cannot_substitute_for_hashing_the_copy(tmp_path, claim_is_live, state_full):
    storage, built, inputs = stage_release(tmp_path, changed=not claim_is_live)
    # A stale receipt takes priority even when DDK also finds a changed row.
    (built / "dim_state.parquet").write_bytes(
        state_bytes(version="unrecorded", state_full=state_full)
    )
    with pytest.raises(SystemExit, match="finished build"):
        publish.publish(storage, built, tmp_path / "release", inputs=inputs)
    assert not list(storage.root.iterdir())


def test_new_table_without_a_live_comparison_still_gets_one_verified_digest(tmp_path):
    file = tmp_path / "first.parquet"
    pq.write_table(pa.table({"n": [1]}), file)
    expected = tmp_path / "expected.json"
    expected.write_text("{}")
    storage = LocalFilesystemStorageAdapter(tmp_path / "online")
    table = {"members": [{"sha256": None}]}
    digests = {}
    with parquet_reads() as (passes, reads):
        assert (
            publish.unexpected_changes(
                storage, {}, [file], {}, expected_path=expected, digests=digests
            )
            == []
        )
        assert publish.replace_file(table, file, digests=digests)
    assert passes == {file: 1}
    assert not reads
    assert digests == {file: sha256(file.read_bytes()).hexdigest()}
