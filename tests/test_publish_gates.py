"""DI-driven unit and contract tests for `publish_gates.py` and `publish.py` gates."""

import ast
import inspect
import json
import os
from pathlib import Path

from ddk import table_compare
from ddk.platform import LocalFilesystemStorageAdapter
from ddk.table_compare import table_sha256
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import publish
import publish_gates


def _extract_ddk_finding_rules() -> set[str]:
    tree = ast.parse(inspect.getsource(table_compare))
    rules: set[str] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "Finding"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
            and node.args[0].value.startswith("IMPACT-DATA-")
        ):
            rules.add(node.args[0].value)
        elif isinstance(node, ast.FunctionDef) and node.name in (
            "_column_changes",
            "_row_findings",
        ):
            for child in ast.walk(node):
                if (
                    isinstance(child, ast.Constant)
                    and isinstance(child.value, str)
                    and child.value.startswith("IMPACT-DATA-")
                ):
                    rules.add(child.value)
    return rules


def test_ddk_table_compare_rule_inventory_matches_publish_gates() -> None:
    value_rules = publish.VALUE_RULES
    schema_rules = publish.SCHEMA_COLUMN_RULES
    row_group_rules = publish.ROW_GROUP_RULES
    assert value_rules == publish_gates.VALUE_RULES
    assert schema_rules == publish_gates.SCHEMA_COLUMN_RULES
    assert row_group_rules == publish_gates.ROW_GROUP_RULES
    assert "IMPACT-DATA-VALUES" not in value_rules
    assert value_rules.isdisjoint(schema_rules)
    assert value_rules.isdisjoint(row_group_rules)
    assert schema_rules.isdisjoint(row_group_rules)
    assert _extract_ddk_finding_rules() == value_rules | schema_rules | row_group_rules


def test_expected_changes_enforces_scoping_malformed_accept_and_non_dict_entries(
    tmp_path: Path,
) -> None:
    storage = LocalFilesystemStorageAdapter(tmp_path / "online")
    expected_path = tmp_path / "expected.json"
    old, new = tmp_path / "online" / "t", tmp_path / "t.parquet"
    place = {"State_Abbr": "PA", "Year": 2024}

    def check(expected: object) -> list[str]:
        expected_path.write_text(json.dumps(expected), encoding="utf-8")
        return publish.unexpected_changes(
            storage, {"t": [{"remote_key": "t"}]}, [new], {}, expected_path=expected_path
        )

    def accept(*items: object, extra: dict | None = None) -> list[str]:
        held = {"base": table_sha256(old), "file": table_sha256(new)} | (extra or {})
        return check({"t": held | {"accept": list(items)}})

    def write(path: Path, ballots: list) -> None:
        rows = {"State_Abbr": ["OH", "PA", "PA"], "Year": [2024, 2024, 2024], "ballots": ballots}
        pq.write_table(pa.table(rows), path)

    write(old, [100, 100, 100])
    write(new, [100, 500, 500])
    shift = {"rule": "IMPACT-DATA-SHIFT", "group": place, "reason": "Broad."}
    for bad in (
        shift,
        shift | {"column": " "},
        shift | {"column": "ballots", "group": {}},
        {"rule": "IMPACT-DATA-SHIFT", "max_affected": 1, "reason": "Missing column."},
    ):
        assert any("column and group" in line for line in accept(bad))
    assert accept(shift | {"column": "ballots"}) == []
    assert (
        accept(
            {
                "rule": "IMPACT-DATA-SHIFT",
                "column": "ballots",
                "max_affected": 1,
                "reason": "One shift.",
            }
        )
        == []
    )

    for bad_entry in ({"t": None}, {"t": ["not", "a", "dict"]}, []):
        assert any("must be a JSON object" in line for line in check(bad_entry))
    held = {"base": table_sha256(old), "file": table_sha256(new)}
    assert any("accept must be a JSON list" in line for line in check({"t": held}))
    for bad_accept in ("", None, {}, 123):
        assert any(
            "accept must be a JSON list" in line
            for line in check({"t": held | {"accept": bad_accept}})
        )
    assert any("must be a JSON object" in line for line in accept("bad"))
    for bad_rule in (None, "", ["IMPACT-DATA-SHIFT"]):
        assert any(
            "rule must be a non-empty string" in line
            for line in accept({"rule": bad_rule, "reason": "Bad rule."})
        )
    assert any(
        "unknown rule" in line
        for line in accept({"rule": "IMPACT-DATA-TYPO", "reason": "Unknown."})
    )
    for bad_group in (None, "PA"):
        assert any(
            "group must be a JSON object" in line
            for line in accept(
                {
                    "rule": "IMPACT-DATA-SHIFT",
                    "column": "ballots",
                    "group": bad_group,
                    "max_affected": 1,
                    "reason": "Bad group.",
                }
            )
        )
    assert any(
        "Accepted differences need exactly two fields" in line
        for line in accept(shift | {"column": "ballots"}, extra={"unexpected": 1})
    )

    write(old, [10, 10, 10])
    write(new, [10, 0, 0])
    zero = {"rule": "IMPACT-DATA-ZERO", "group": place, "reason": "All zeros."}
    for bad_zero in (zero, {"rule": "IMPACT-DATA-ZERO", "max_affected": 1, "reason": "No col."}):
        assert any("column and group" in line for line in accept(bad_zero))
    assert accept(zero | {"column": "ballots"}, shift | {"column": "ballots"}) == []

    pq.write_table(pa.table({"State_Abbr": ["OH", "PA", "PA"], "Year": [2024, 2024, 2024]}), new)
    lost = {"rule": "IMPACT-DATA-COLUMN-LOST", "group": place, "max_affected": 1, "reason": "Drop."}
    assert any("must specify column" in line for line in accept(lost))
    assert accept({"rule": "IMPACT-DATA-COLUMN-LOST", "column": "ballots", "reason": "Drop."}) == []

    write(new, ["10", "10", "10"])
    kind = {"rule": "IMPACT-DATA-TYPE", "group": place, "max_affected": 1, "reason": "Text."}
    assert any("must specify column" in line for line in accept(kind))
    assert accept({"rule": "IMPACT-DATA-TYPE", "column": "ballots", "reason": "Text."}) == []


@pytest.mark.parametrize("name", publish.SURVEY_TABLES)
def test_a_survey_table_must_be_the_one_that_the_last_run_made(tmp_path: Path, name: str) -> None:
    """`ddk run` makes it from the government's file, so the download's checksum isn't the table's own."""
    data, root = tmp_path / "data", tmp_path / "root"
    data.mkdir()
    (root / "sources").mkdir(parents=True)
    record = {"sha256": "the government's file", "inputs_sha256": "inputs"}
    record_file = data / "survey_filed.downloads.json"
    record_file.write_text(json.dumps([record]), encoding="utf-8")
    record_ns = record_file.stat().st_mtime_ns
    for made in (*publish.SURVEY_TABLES, "split_cities"):
        path = data / f"{made}.parquet"
        path.write_bytes(b"rows")
        os.utime(path, ns=(record_ns, record_ns))
    copy = tmp_path / f"{name}.parquet"

    def check(rows: bytes, inputs: str = "inputs") -> list[str]:
        copy.write_bytes(rows)
        return publish.unchecked_survey(copy, data, root=root, inputs_digest=lambda _: inputs)

    assert check(b"rows") == []
    assert check(b"other") == [f"the last run made another {name}.parquet"]
    assert "survey rules or assets changed" in check(b"rows", "newer inputs")[0]
    for bad_record in (
        {},
        {"sha256": None},
        {"sha256": ""},
        {"sha256": "   "},
        {"sha256": 123},
        {"sha256": True},
    ):
        record_file.write_text(
            json.dumps([bad_record | {"inputs_sha256": "inputs"}]), encoding="utf-8"
        )
        assert check(b"rows") == ["the last run left an unreadable survey_filed.downloads.json"]
    record_file.write_text(json.dumps([record]), encoding="utf-8")
    os.utime(record_file, ns=(record_ns, record_ns))
    sibling = next(other for other in publish.SURVEY_TABLES if other != name)
    (data / f"{sibling}.parquet").unlink()
    assert check(b"rows") == [f"{sibling} was not built from it"]
    (data / f"{sibling}.parquet").write_bytes(b"rows")
    os.utime(data / f"{sibling}.parquet", ns=(record_ns, record_ns))
    (data / f"{name}.parquet").unlink()
    assert check(b"rows") == [f"the last run made no {name}.parquet"]


def test_unchecked_survey_freshness_and_failed_dir(tmp_path: Path) -> None:
    run = tmp_path / "run"
    data = run / "data"
    data.mkdir(parents=True)
    survey = tmp_path / "timeseries.parquet"
    survey.write_bytes(b"rows")
    (data / survey.name).write_bytes(b"rows")
    expected_inputs = "expected-inputs-digest"
    root = tmp_path / "fake_root"
    (root / "sources").mkdir(parents=True)
    (root / "sources" / "survey_counts.json").write_text("{}", encoding="utf-8")
    (root / "sources" / "survey_parts.json").write_text("{}", encoding="utf-8")

    def check() -> list[str]:
        return publish.unchecked_survey(
            survey, data, root=root, inputs_digest=lambda _: expected_inputs
        )

    record = data / "survey_filed.downloads.json"
    valid = {"sha256": "the government's file", "inputs_sha256": expected_inputs}
    record.write_text(json.dumps([valid]), encoding="utf-8")
    record_ns = record.stat().st_mtime_ns
    for name in ("survey_counts", "survey_parts", "split_cities", *publish.SURVEY_TABLES):
        table = data / f"{name}.parquet"
        table.touch()
        os.utime(table, ns=(record_ns, record_ns))
    assert check() == []

    for inputs in ({"inputs_sha256": "stale"}, {}):
        record.write_text(json.dumps([{"sha256": valid["sha256"]} | inputs]), encoding="utf-8")
        os.utime(record, ns=(record_ns, record_ns))
        assert any("survey rules or assets changed" in line for line in check())

    # Restore the valid record, then test stale parquet, directory spoofing, failed/, and bad JSON.
    record.write_text(json.dumps([valid]), encoding="utf-8")
    os.utime(record, ns=(record_ns, record_ns))
    parts = data / "survey_parts.parquet"
    os.utime(parts, ns=(record_ns - 1_000_000_000, record_ns - 1_000_000_000))
    assert any("survey_parts" in line and "older than" in line for line in check())
    os.utime(parts, ns=(record_ns, record_ns))

    failed = run / "failed"
    failed.write_text("marker", encoding="utf-8")
    assert any("failed" in line for line in check())
    failed.unlink()
    failed.mkdir()
    leftover = failed / "survey_totals.parquet"
    leftover.touch()
    assert any("failed" in line for line in check())
    leftover.unlink()
    assert check() == []

    parts.unlink()
    parts.mkdir()
    assert any("survey_parts" in line for line in check())
    parts.rmdir()
    parts.touch()
    os.utime(parts, ns=(record_ns, record_ns))

    for broken in ("{corrupt", "{}", "[]"):
        record.write_text(broken, encoding="utf-8")
        assert check() == ["the last run left an unreadable survey_filed.downloads.json"]


@pytest.mark.parametrize(
    "name",
    [
        "says_no_answer",
        "county_key",
        "without_contacts",
        "survey_public_text",
        "survey_comment_key",
    ],
)
def test_survey_inputs_digest_tracks_survey_functions(tmp_path: Path, name: str) -> None:
    function = tmp_path / "functions" / name / "function.json"
    function.parent.mkdir(parents=True)
    function.write_text('{"v": 1}', encoding="utf-8")
    base = publish_gates.survey_inputs_digest("raw", tmp_path)
    function.write_text('{"v": 2}', encoding="utf-8")
    assert publish_gates.survey_inputs_digest("raw", tmp_path) != base
    function.write_text('{"v": 1}', encoding="utf-8")
    assert publish_gates.survey_inputs_digest("raw", tmp_path) == base


def test_key_migration_unfiltered_changes_can_be_explicitly_accepted_and_still_fail_closed(
    tmp_path: Path,
) -> None:
    storage = LocalFilesystemStorageAdapter(tmp_path / "online")
    expected_path = tmp_path / "expected.json"
    old, new = tmp_path / "online" / "d", tmp_path / "dim_state.parquet"
    key = publish.field_names(publish.key_fields("dim_state"))
    pq.write_table(
        pa.table({"old_id": ["a", "b"], "Year": [2024, 2024], "ballots": [10, 20]}),
        old,
    )
    pq.write_table(
        pa.table(
            {name: ["1", "2"] for name in key}
            | {"old_id": ["a", None], "Year": [2024, 2024], "ballots": [10, 20]}
        ),
        new,
    )
    expected_path.write_text("{}", encoding="utf-8")
    err = publish.unexpected_changes(
        storage,
        {"dim_state": [{"remote_key": "d"}]},
        [new],
        {"dim_state": ["old_id"]},
        expected_path=expected_path,
    )
    assert any("unfiltered group changes" in line for line in err)

    accepted = {
        "dim_state": {
            "base": table_sha256(old),
            "file": table_sha256(new),
            "accept": [
                {
                    "rule": "IMPACT-DATA-BLANK",
                    "column": "old_id",
                    "group": {"Year": 2024},
                    "reason": "PK migration intentionally makes old_id nullable.",
                },
                {
                    "rule": "IMPACT-DATA-KEY-LOST",
                    "group": {"Year": 2024},
                    "reason": "Null old_id row moved to new primary key.",
                },
                {
                    "rule": "IMPACT-DATA-ROWS",
                    "group": {"Year": 2024},
                    "reason": "Filtered old-key comparison drops the null old_id row.",
                },
                {
                    "rule": "IMPACT-DATA-SHIFT",
                    "column": "ballots",
                    "group": {"Year": 2024},
                    "reason": "Filtered old-key comparison excludes the null old_id row.",
                },
            ],
        }
    }
    expected_path.write_text(json.dumps(accepted), encoding="utf-8")
    assert (
        publish.unexpected_changes(
            storage,
            {"dim_state": [{"remote_key": "d"}]},
            [new],
            {"dim_state": ["old_id"]},
            expected_path=expected_path,
        )
        == []
    )

    def run_check(payload: dict) -> list[str]:
        expected_path.write_text(json.dumps(payload), encoding="utf-8")
        return publish.unexpected_changes(
            storage,
            {"dim_state": [{"remote_key": "d"}]},
            [new],
            {"dim_state": ["old_id"]},
            expected_path=expected_path,
        )

    base_entry = accepted["dim_state"]

    # (a) Extra unused acceptance must fail closed.
    extra_unused = dict(base_entry) | {
        "accept": [
            *base_entry["accept"],
            {
                "rule": "IMPACT-DATA-ZERO",
                "column": "ballots",
                "group": {"Year": 2024},
                "reason": "Unused extra acceptance.",
            },
        ]
    }
    assert any(
        "IMPACT-DATA-ACCEPT-UNUSED" in line for line in run_check({"dim_state": extra_unused})
    )

    # (b) Duplicate copy of an already-matched acceptance must fail closed (multiset multiplicity).
    duplicate_rule = dict(base_entry) | {
        "accept": [*base_entry["accept"], dict(base_entry["accept"][0])]
    }
    assert any(
        "IMPACT-DATA-ACCEPT-UNUSED" in line for line in run_check({"dim_state": duplicate_rule})
    )

    # (c) Mismatched base SHA-256 must fail closed as expired.
    wrong_base = dict(base_entry) | {"base": "0" * 64}
    assert any(
        "IMPACT-DATA-ACCEPT-EXPIRED" in line for line in run_check({"dim_state": wrong_base})
    )

    # (d) Mismatched file SHA-256 must fail closed.
    wrong_file = dict(base_entry) | {"file": "0" * 64}
    assert any("not for this new file" in line for line in run_check({"dim_state": wrong_file}))

    # (e) Omitting the unfiltered IMPACT-DATA-BLANK acceptance while keeping filtered acceptances
    # must fail closed on unfiltered group changes.
    missing_unfiltered = dict(base_entry) | {"accept": list(base_entry["accept"][1:])}
    assert any(
        "unfiltered group changes" in line for line in run_check({"dim_state": missing_unfiltered})
    )


def _pq_bytes(rows: list[dict[str, object]]) -> bytes:
    buf = pa.BufferOutputStream()
    pq.write_table(pa.Table.from_pylist(rows), buf)
    return buf.getvalue().to_pybytes()


def test_k11_unknown_schema_fails_closed_on_publish_gates() -> None:
    import hashlib

    raw = _pq_bytes([{"county_fips_2022": "37001", "some_metric": 42, "is_suppressed": False}])
    digest = hashlib.sha256(raw).hexdigest()
    for obj in ("sentinel_voter_churn_k11", "unlisted_counts_k11"):
        table = {"contract_object": obj, "members": [{"remote_key": "r", "sha256": digest}]}
        with pytest.raises(SystemExit, match="k11_unrecognized_grouped_schema"):
            publish_gates.check_mail_disparities([table], {}, {"r": raw}.__getitem__)


@pytest.mark.parametrize("is_replaced", [True, False])
def test_flag_missing_from_the_contract_still_triggers_the_privacy_gate(
    tmp_path: Path, is_replaced: bool
) -> None:
    import hashlib

    def check(rows: list[dict[str, object]]) -> None:
        raw = _pq_bytes(rows)
        (tmp_path / "t.parquet").write_bytes(raw)
        member = {"remote_key": "r", "sha256": hashlib.sha256(raw).hexdigest()}
        files = {"r": tmp_path / "t.parquet"} if is_replaced else {}
        publish_gates.check_mail_disparities(
            [{"contract_object": "site_counts", "members": [member]}], files, {"r": raw}.__getitem__
        )

    row = {"county_fips_2022": "37001", "State_Abbr": "NC", "stratum_id": "s1", "voters": None}
    with pytest.raises(SystemExit, match="site_counts failed"):
        check([row | {"demographic_group": "A", "is_suppressed": True}])
    check([row | {"demographic_group": "A"}])


def test_external_hourly_companion_di_and_env_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import hashlib

    five_min = _pq_bytes(
        [
            {
                "county_fips_2022": "12086",
                "state_abbr": "FL",
                "county_code": "DAD",
                "county_name": "Miami-Dade",
                "election_year": 2016,
                "voting_date": "2016-11-04",
                "polling_location": "Site A",
                "bucket_5min_local": "10:00",
                "bucket_hour_local": 10,
                "after_7pm_flag": False,
                "total_checkins": 20,
                "after_7pm_checkins": 0,
                "white_checkins_k11": None,
                "black_checkins_k11": None,
                "hispanic_checkins_k11": None,
                "asian_other_unknown_checkins_k11": None,
                "demographic_suppressed_flag": True,
            },
            {
                "county_fips_2022": "12086",
                "state_abbr": "FL",
                "county_code": "DAD",
                "county_name": "Miami-Dade",
                "election_year": 2016,
                "voting_date": "2016-11-04",
                "polling_location": "Site B",
                "bucket_5min_local": "10:00",
                "bucket_hour_local": 10,
                "after_7pm_flag": False,
                "total_checkins": None,
                "after_7pm_checkins": None,
                "white_checkins_k11": None,
                "black_checkins_k11": None,
                "hispanic_checkins_k11": None,
                "asian_other_unknown_checkins_k11": None,
                "demographic_suppressed_flag": True,
            },
        ]
    )
    hourly_leak = tmp_path / "hourly_leak.parquet"
    hourly_safe = tmp_path / "hourly_safe.parquet"
    base_hr = {
        "election_year": 2016,
        "state_abbr": "FL",
        "county_fips_2022": "12086",
        "county_code": "DAD",
        "county_name": "Miami-Dade",
        "voting_date": "2016-11-04",
        "bucket_hour_local": 10,
        "n_polling_locations": 2,
        "n_5min_buckets": 2,
        "total_checkins": 35,
        "after_7pm_checkins": 0,
        "k_suppressed": False,
        "suppression_kind": "none",
        "demographic_suppressed": True,
        "white_checkins_k11": None,
        "black_checkins_k11": None,
        "hispanic_checkins_k11": None,
        "asian_other_unknown_checkins_k11": None,
        "sqlite_county_year_total": None,
    }
    hourly_leak.write_bytes(_pq_bytes([base_hr]))
    hourly_safe.write_bytes(_pq_bytes([base_hr | {"n_5min_buckets": 3}]))

    entry = {
        "contract_object": "fl_2012_2016_evid_5min_checkins",
        "members": [{"remote_key": "r", "sha256": hashlib.sha256(five_min).hexdigest()}],
    }

    # Explicit DI catches cross-table leak and rejects missing companion file.
    with pytest.raises(SystemExit, match="wide_k11_hourly_subtraction_leak"):
        publish_gates.check_mail_disparities(
            [entry],
            {},
            {"r": five_min}.__getitem__,
            external_companions={"silver_fl_evid_hourly_checkins": hourly_leak},
        )
    with pytest.raises(SystemExit, match="missing or not a file"):
        publish_gates.check_mail_disparities(
            [entry],
            {},
            {"r": five_min}.__getitem__,
            external_companions={"silver_fl_evid_hourly_checkins": tmp_path / "missing.parquet"},
        )
    # Safe companion passes.
    publish_gates.check_mail_disparities(
        [entry],
        {},
        {"r": five_min}.__getitem__,
        external_companions={"silver_fl_evid_hourly_checkins": hourly_safe},
    )

    # Env fallback works when external_companions is omitted, fails closed when missing,
    # and is overridden by explicit external_companions={}.
    monkeypatch.setenv("DAD_SILVER_FL_EVID_HOURLY_PATH", str(hourly_leak))
    with pytest.raises(SystemExit, match="wide_k11_hourly_subtraction_leak"):
        publish_gates.check_mail_disparities([entry], {}, {"r": five_min}.__getitem__)
    publish_gates.check_mail_disparities(
        [entry], {}, {"r": five_min}.__getitem__, external_companions={}
    )
    monkeypatch.setenv("DAD_SILVER_FL_EVID_HOURLY_PATH", str(tmp_path / "missing.parquet"))
    with pytest.raises(SystemExit, match="missing or not a file"):
        publish_gates.check_mail_disparities([entry], {}, {"r": five_min}.__getitem__)


def test_sentinel_anomaly_cross_table_blocks_single_and_tight_removal_leaks(
    tmp_path: Path,
) -> None:
    import hashlib

    def _srow(tr: str, cnt: int | None, sup: bool, *, t0: int = 8798, t1: str = "2026-12-14"):
        return {
            "State_Abbr": "NC",
            "county_fips_2022": "37029",
            "snapshot_t0_date": "2024-11-05",
            "snapshot_t1_date": t1,
            "eric_status": "never_eric",
            "cohort_group": "t0_panel",
            "status_transition": tr,
            "stratification_dim": "overall",
            "stratum_value": "ALL",
            "voter_count": cnt,
            "county_t0_total": t0,
            "is_suppressed": sup,
        }

    def _anom(rate: float, *, win: float = 769.0):
        return {
            "Year": 2026,
            "county_fips_2022": "37029",
            "data_source_tier": "sentinel_roll_panel",
            "window_days": win,
            "observed_removal_rate": rate,
        }

    def _entry(name: str, raw: bytes, key: str) -> dict:
        return {
            "contract_object": name,
            "members": [{"remote_key": key, "sha256": hashlib.sha256(raw).hexdigest()}],
        }

    # NC 37029 pre-fix: active_to_dropped_from_file=None (single suppressed removal!) -> FAIL.
    churn_bad = _pq_bytes(
        [
            _srow("active_to_active", 6647, False),
            _srow("active_to_dropped_from_file", None, True),
            _srow("active_to_inactive", 747, False),
            _srow("active_to_removed", 200, False),
            _srow("inactive_to_active", 188, False),
            _srow("inactive_to_dropped_from_file", 631, False),
            _srow("inactive_to_inactive", None, True),
            _srow("inactive_to_removed", 316, False),
        ]
    )
    anom = _pq_bytes([_anom(1197 / 8798)])
    anom_path = tmp_path / "anomaly.parquet"
    anom_path.write_bytes(anom)
    with pytest.raises(SystemExit, match="sentinel_anomaly_removal_rate_leak"):
        publish_gates.check_mail_disparities(
            [
                _entry("sentinel_voter_churn_k11", churn_bad, "c"),
                _entry("sentinel_churn_anomaly_scores", anom, "a"),
            ],
            {},
            {"c": churn_bad, "a": anom}.__getitem__,
        )
    with pytest.raises(SystemExit, match="sentinel_anomaly_removal_rate_leak"):
        publish_gates.check_mail_disparities(
            [_entry("sentinel_voter_churn_k11", churn_bad, "c")],
            {},
            {"c": churn_bad}.__getitem__,
            external_companions={"sentinel_churn_anomaly_scores": anom_path},
        )

    # NC 37029 post-fix: inactive_to_active=None, all 4 removal transitions visible -> PASS.
    churn_good = _pq_bytes(
        [
            _srow("active_to_active", 6647, False),
            _srow("active_to_dropped_from_file", 50, False),
            _srow("active_to_inactive", 747, False),
            _srow("active_to_removed", 200, False),
            _srow("inactive_to_active", None, True),
            _srow("inactive_to_dropped_from_file", 631, False),
            _srow("inactive_to_inactive", None, True),
            _srow("inactive_to_removed", 316, False),
        ]
    )
    publish_gates.check_mail_disparities(
        [_entry("sentinel_voter_churn_k11", churn_good, "c")],
        {},
        {"c": churn_good}.__getitem__,
        external_companions={"sentinel_churn_anomaly_scores": anom_path},
    )

    # Tight 2-suppressed removal slack (rem_diff=12 -> slack=11<=11) -> FAIL; rem_diff=20 -> PASS.
    # Include 2 hidden non-removal transitions so county_t0_total AND the non-removal half stay safe.
    churn_tight = _pq_bytes(
        [
            _srow("active_to_active", 6400, False, t0=7000),
            _srow("active_to_inactive", None, True, t0=7000),
            _srow("inactive_to_inactive", None, True, t0=7000),
            _srow("active_to_dropped_from_file", None, True, t0=7000),
            _srow("active_to_removed", None, True, t0=7000),
            _srow("inactive_to_dropped_from_file", 200, False, t0=7000),
            _srow("inactive_to_removed", 141, False, t0=7000),
        ]
    )
    anom_tight = _pq_bytes([_anom(353 / 7000)])
    with pytest.raises(SystemExit, match="sentinel_anomaly_removal_rate_leak"):
        publish_gates.check_mail_disparities(
            [
                _entry("sentinel_voter_churn_k11", churn_tight, "c"),
                _entry("sentinel_churn_anomaly_scores", anom_tight, "a"),
            ],
            {},
            {"c": churn_tight, "a": anom_tight}.__getitem__,
        )
    anom_safe = _pq_bytes([_anom(361 / 7000)])
    # Non-matching window_days is ignored; matching safe window passes.
    anom_other_win = _pq_bytes([_anom(353 / 7000, win=100.0)])
    for ok_anom in (anom_safe, anom_other_win):
        publish_gates.check_mail_disparities(
            [
                _entry("sentinel_voter_churn_k11", churn_tight, "c"),
                _entry("sentinel_churn_anomaly_scores", ok_anom, "a"),
            ],
            {},
            {"c": churn_tight, "a": ok_anom}.__getitem__,
        )

    # P0-1: 2 safe suppressed removals + 1 suppressed non-removal leaks via (1 - rate) * t0!
    churn_non_rem_leak = _pq_bytes(
        [
            _srow("active_to_active", 6400, False, t0=7000),
            _srow("inactive_to_inactive", None, True, t0=7000),
            _srow("active_to_dropped_from_file", None, True, t0=7000),
            _srow("active_to_removed", None, True, t0=7000),
            _srow("inactive_to_dropped_from_file", 200, False, t0=7000),
            _srow("inactive_to_removed", 141, False, t0=7000),
        ]
    )
    with pytest.raises(SystemExit, match="sentinel_anomaly_removal_rate_leak"):
        publish_gates.check_mail_disparities(
            [
                _entry("sentinel_voter_churn_k11", churn_non_rem_leak, "c"),
                _entry("sentinel_churn_anomaly_scores", anom_safe, "a"),
            ],
            {},
            {"c": churn_non_rem_leak, "a": anom_safe}.__getitem__,
        )

    # P0-1 Attack-B: 2 suppressed removals with rem_diff=20, max_lb=10+1=11 -> slack=10<=11 -> FAIL.
    churn_ab = _pq_bytes(
        [
            _srow("active_to_active", 6400, False, t0=7000),
            _srow("active_to_inactive", None, True, t0=7000),
            _srow("inactive_to_inactive", None, True, t0=7000),
            _srow("active_to_dropped_from_file", None, True, t0=7000),
            _srow("active_to_removed", None, True, t0=7000),
            _srow("inactive_to_dropped_from_file", 200, False, t0=7000),
            _srow("inactive_to_removed", 141, False, t0=7000),
            *[
                _srow("active_to_dropped_from_file", None, True, t0=7000)
                | {"stratification_dim": "age_band_5yr", "stratum_value": f"B{j}"}
                for j in range(10)
            ],
        ]
    )
    with pytest.raises(SystemExit, match="sentinel_anomaly_removal_rate_leak"):
        publish_gates.check_mail_disparities(
            [
                _entry("sentinel_voter_churn_k11", churn_ab, "c"),
                _entry("sentinel_churn_anomaly_scores", anom_safe, "a"),
            ],
            {},
            {"c": churn_ab, "a": anom_safe}.__getitem__,
        )

    # P1-2: ambiguous missing window_days across 2 snapshot windows MUST fail closed.
    churn_two_wins = _pq_bytes(
        [
            _srow("active_to_active", 100, False, t0=100, t1="2026-06-01"),
            _srow("active_to_active", 100, False, t0=100, t1="2026-12-14"),
        ]
    )
    anom_no_win = _pq_bytes(
        [
            {
                "Year": 2026,
                "county_fips_2022": "37029",
                "data_source_tier": "sentinel_roll_panel",
                "window_days": None,
                "observed_removal_rate": 0.0,
            }
        ]
    )
    with pytest.raises(SystemExit, match="sentinel_anomaly_ambiguous_window"):
        publish_gates.check_mail_disparities(
            [
                _entry("sentinel_voter_churn_k11", churn_two_wins, "c"),
                _entry("sentinel_churn_anomaly_scores", anom_no_win, "a"),
            ],
            {},
            {"c": churn_two_wins, "a": anom_no_win}.__getitem__,
        )


def test_nc_early_vote_explicit_gate_fails_closed_on_missing_flags_within_row_and_margins() -> None:
    import hashlib

    def _nc(site: str, day: str, tot: int | None, sdr: int | None, acc: int | None, **flags):
        base = {
            "county_fips_2022": "37001",
            "election_dt": "2024-11-05",
            "site_name": site,
            "ballot_rtn_dt": day,
            "total_checkins": tot,
            "sdr_checkins": sdr,
            "accepted_checkins": acc,
        }
        return base | flags

    def _check(rows: list[dict[str, object]]) -> None:
        raw = _pq_bytes(rows)
        entry = {
            "contract_object": "nc_2020_2026_early_vote_site_daily",
            "members": [{"remote_key": "n", "sha256": hashlib.sha256(raw).hexdigest()}],
        }
        publish_gates.check_mail_disparities([entry], {}, {"n": raw}.__getitem__)

    # Missing flag columns (live unsanitized NC) MUST fail closed.
    with pytest.raises(SystemExit, match="nc_early_vote_missing_suppression_flags"):
        _check([_nc("S1", "D1", 100, 20, 100)])

    ok_flags = {"is_suppressed": False, "sdr_suppressed": False, "accepted_suppressed": False}
    # Within-row complement leak (100 - 99 = 1).
    with pytest.raises(SystemExit, match="nc_early_vote_within_row_complement_below_k11"):
        _check([_nc("S1", "D1", 100, 99, 99, **ok_flags)])
    # sub > total.
    with pytest.raises(SystemExit, match="nc_early_vote_subcount_gt_total"):
        _check([_nc("S1", "D1", 100, 105, 100, **ok_flags)])
    # Direct small count.
    with pytest.raises(SystemExit, match="nc_early_vote_small_count_below_k11"):
        _check([_nc("S1", "D1", 5, 0, 5, **ok_flags)])
    # P1-2: suppressed total with unsuppressed subcount MUST fail closed.
    with pytest.raises(SystemExit, match="nc_early_vote_unsuppressed_subcount_on_suppressed_total"):
        _check(
            [
                _nc(
                    "S1",
                    "D1",
                    None,
                    50,
                    50,
                    is_suppressed=True,
                    sdr_suppressed=False,
                    accepted_suppressed=False,
                )
            ]
        )
    # P1-2: k_min validation rejects < 11 and bool in both companion gates.
    from tools.r2_silver_intake.r2_silver_intake.k11_companion_gates import (
        check_nc_early_vote_disclosure,
        check_sentinel_anomaly_cross_table,
    )

    dummy_raw = _pq_bytes([_nc("S1", "D1", 100, 20, 100, **ok_flags)])
    with pq.ParquetFile(pa.BufferReader(dummy_raw)) as dpf:
        for bad_k in (10, True):
            with pytest.raises(ValueError, match="k_min must be an int >= 11"):
                check_nc_early_vote_disclosure(dpf, k_min=bad_k)  # type: ignore[arg-type]
            with pytest.raises(ValueError, match="k_min must be an int >= 11"):
                check_sentinel_anomaly_cross_table(dpf, dpf, k_min=bad_k)  # type: ignore[arg-type]
    # Single-suppressed site/day margin leak.
    with pytest.raises(SystemExit, match="nc_early_vote_single_suppressed_margin"):
        _check(
            [
                _nc("S1", "D1", 100, 20, 100, **ok_flags),
                _nc(
                    "S1",
                    "D2",
                    100,
                    None,
                    100,
                    is_suppressed=False,
                    sdr_suppressed=True,
                    accepted_suppressed=False,
                ),
            ]
        )
    # Clean 2x2 grid with 2 suppressed cells per partial margin passes cleanly.
    _check(
        [
            _nc(
                "S1",
                "D1",
                100,
                None,
                100,
                is_suppressed=False,
                sdr_suppressed=True,
                accepted_suppressed=False,
            ),
            _nc(
                "S1",
                "D2",
                100,
                None,
                100,
                is_suppressed=False,
                sdr_suppressed=True,
                accepted_suppressed=False,
            ),
            _nc(
                "S2",
                "D1",
                100,
                None,
                100,
                is_suppressed=False,
                sdr_suppressed=True,
                accepted_suppressed=False,
            ),
            _nc(
                "S2",
                "D2",
                100,
                None,
                100,
                is_suppressed=False,
                sdr_suppressed=True,
                accepted_suppressed=False,
            ),
            _nc("S1", "D3", 100, 20, 100, **ok_flags),
            _nc("S2", "D3", 100, 20, 100, **ok_flags),
        ]
    )
