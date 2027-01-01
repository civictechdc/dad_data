"""Acceptance-scoping and survey-freshness gates for `publish.py`."""

from __future__ import annotations

from collections.abc import Callable
import hashlib
import json
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from answers_io import file_sha256
from tools.r2_silver_intake.r2_silver_intake.k11_strata import check_grouped_disclosure

SURVEY_FILE_TABLE = "survey_filed"
# The survey tables to publish. `ddk run` makes all of them from the government's file.
SURVEY_TABLES = ("timeseries", "eavs_geo_bridge", "survey_changed_values", "survey_changed_words")
# `publish.py` leaves the first beside a rehearsed release. `test:release` copies it to the second once the tests pass.
REHEARSED, TESTED = "rehearsed.json", "tested.json"


def tested_release(rehearsal: Path) -> dict[str, str]:
    """The number and time of the rehearsed release that the website's tests passed on."""
    try:
        note = json.loads((rehearsal / TESTED).read_text(encoding="utf-8"))
        return {"release_id": note["release_id"], "observed_at": note["observed_at"]}
    except (OSError, ValueError, KeyError, TypeError):
        raise SystemExit(
            f"Nothing was published. The website's tests haven't passed on the release in {rehearsal}. "
            "Run publish.py, then npm --prefix site run test:release."
        ) from None


def check_mail_disparities(
    tables: list[dict], replacements: dict[str, Path], read: Callable[[str], bytes]
) -> None:
    """Check the candidate, including an unchanged external table, before any upload."""
    name = "mail_lifecycle_birdie_disparities_k11"
    alias = name.replace("_", "-")
    for table in tables:
        # Rollback reads the verified manifest, which identifies tables by catalog name.
        if table.get("contract_object") != name and table.get("table_name") != alias:
            continue
        if len(table["members"]) != 1:
            raise SystemExit(f"{name} needs one complete file to check all race groups.")
        [member] = table["members"]
        key = member["remote_key"]
        data = replacements[key].read_bytes() if key in replacements else read(key)
        if hashlib.sha256(data).hexdigest() != member["sha256"]:
            raise SystemExit(f"{name} digest differs from the candidate release.")
        with pq.ParquetFile(pa.BufferReader(data)) as pf:
            ok, reason, detail = check_grouped_disclosure(pf, require_disparities=True)
        if not ok:
            raise SystemExit(
                f"{name} failed {reason} {detail}. Rebuild the disparity file with "
                "sparse strata withheld before publishing."
            )


def survey_inputs_digest(survey_sha: str, root: Path | None = None) -> str:
    """Hash a survey file's SHA-256 with all local survey rules, assets, and contracts."""
    base = root or Path(__file__).resolve().parent
    digest = hashlib.sha256()
    digest.update(f"survey_sha256 {survey_sha}\n".encode())
    files = [
        base / "answers" / "assets" / "corrections.csv",
        base / "answers" / "assets" / "upstream_errata.csv",
        base / "answers" / "assets" / "historical_geo_overrides.csv",
        base / "functions" / "says_no_answer" / "function.json",
        base / "functions" / "county_key" / "function.json",
        base / "functions" / "without_contacts" / "function.json",
        base / "functions" / "survey_public_text" / "function.json",
        base / "functions" / "survey_comment_key" / "function.json",
        *sorted((base / "sources").glob("survey_*.sql")),
        *sorted((base / "sources").glob("survey_*.json")),
        *sorted((base / "sources").glob("survey_*.csv")),
        *sorted((base / "sources").glob("split_cities.*")),
        *sorted((base / "sources").glob("timeseries.*")),
        *sorted((base / "sources").glob("eavs_geo_bridge.*")),
    ]
    for path in files:
        if path.is_file():
            rel = path.relative_to(base).as_posix()
            digest.update(f"{rel}\n".encode() + path.read_bytes())
    return digest.hexdigest()


VALUE_RULES = frozenset(
    {
        "IMPACT-DATA-BLANK",
        "IMPACT-DATA-CHANGED",
        "IMPACT-DATA-FILLED",
        "IMPACT-DATA-SHIFT",
        "IMPACT-DATA-ZERO",
    }
)
SCHEMA_COLUMN_RULES = frozenset({"IMPACT-DATA-COLUMN-LOST", "IMPACT-DATA-TYPE"})
ROW_GROUP_RULES = frozenset(
    {
        "IMPACT-DATA-GROUP-LOST",
        "IMPACT-DATA-KEY-LOST",
        "IMPACT-DATA-KEY-NEW",
        "IMPACT-DATA-ROWS",
    }
)
ALL_IMPACT_RULES = VALUE_RULES | SCHEMA_COLUMN_RULES | ROW_GROUP_RULES


def validate_acceptance_caps(
    table_name: str, reasons: Any
) -> tuple[dict[str, Any], list[int | None]]:
    """Strip optional max_affected caps and fail closed on malformed or unscoped acceptances."""
    if not isinstance(reasons, dict):
        raise TypeError(f"{table_name}: expected_changes entry must be a JSON object")
    cleaned = dict(reasons)
    items = cleaned.get("accept")
    if "accept" not in cleaned or not isinstance(items, list):
        raise ValueError(f"{table_name}: accept must be a JSON list")
    stripped_items: list[dict[str, Any]] = []
    caps: list[int | None] = []
    for idx, raw_item in enumerate(items):
        if not isinstance(raw_item, dict):
            raise TypeError(f"{table_name} accept[{idx}]: must be a JSON object")
        item = dict(raw_item)
        cap = item.pop("max_affected", None)
        if cap is not None and (not isinstance(cap, int) or isinstance(cap, bool) or cap < 1):
            raise ValueError(f"{table_name} accept[{idx}]: max_affected must be a positive integer")
        rule = item.get("rule")
        if not isinstance(rule, str) or not rule.strip():
            raise ValueError(f"{table_name} accept[{idx}]: rule must be a non-empty string")
        if rule not in ALL_IMPACT_RULES:
            raise ValueError(f"{table_name} accept[{idx}] ({rule}): unknown rule")
        if "group" in item and not isinstance(item["group"], dict):
            raise ValueError(f"{table_name} accept[{idx}] ({rule}): group must be a JSON object")
        has_group = isinstance(item.get("group"), dict) and bool(item["group"])
        has_col = isinstance(item.get("column"), str) and bool(item["column"].strip())
        prefix = f"{table_name} accept[{idx}] ({rule}): must specify"
        if rule in SCHEMA_COLUMN_RULES and not has_col:
            raise ValueError(f"{prefix} column")
        if rule in VALUE_RULES and not (has_col and (has_group or cap is not None)):
            raise ValueError(f"{prefix} column and group (or column and max_affected)")
        if rule in ROW_GROUP_RULES and not (has_group or cap is not None):
            raise ValueError(f"{prefix} group (or max_affected)")
        stripped_items.append(item)
        caps.append(cap)
    cleaned["accept"] = stripped_items
    return cleaned, caps


def check_survey_freshness(
    survey: Path,
    data: Path,
    *,
    root: Path,
    inputs_digest: Callable[[Path], str] | None = None,
    survey_sha: str | None = None,
) -> list[str]:
    """What is missing or stale from the run of the survey rules that made this survey table."""
    made, record = data / survey.name, data / f"{SURVEY_FILE_TABLE}.downloads.json"
    if not made.is_file() or not record.is_file():
        return [f"the last run made no {survey.name}"]
    try:
        read = json.loads(record.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return [f"the last run left an unreadable {record.name}"]
    # It has one file: the government's, with its checksum.
    if (
        not isinstance(read, list)
        or len(read) != 1
        or not isinstance(read[0], dict)
        or not isinstance(read[0].get("sha256"), str)
        or not read[0]["sha256"].strip()
    ):
        return [f"the last run left an unreadable {record.name}"]
    if file_sha256(made) != (survey_sha or file_sha256(survey)):
        return [f"the last run made another {survey.name}"]
    [read] = read
    expected_inputs = (
        inputs_digest(survey)
        if inputs_digest is not None
        else survey_inputs_digest(read["sha256"], root)
    )
    if read.get("inputs_sha256") != expected_inputs:
        msg = f"the survey rules or assets changed since the last run on {survey.name}"
        return [f"{msg} (expected inputs digest {expected_inputs[:12]})"]
    issues: list[str] = []
    failed_dir = data.parent / "failed"
    if (failed_dir.exists() or failed_dir.is_symlink()) and (
        not failed_dir.is_dir() or any(failed_dir.iterdir())
    ):
        issues.append(f"previous survey run left failed tables in {failed_dir.name}/")
    record_mtime_ns = record.stat().st_mtime_ns
    names = [path.stem for path in (root / "sources").glob("survey_*.json")]
    for name in sorted({*names, "split_cities", *SURVEY_TABLES}):
        table = data / f"{name}.parquet"
        if not table.is_file():
            issues.append(f"{name} was not built from it")
        elif table.stat().st_mtime_ns < record_mtime_ns:
            issues.append(f"{name} is older than {record.name} (stale parquet from an earlier run)")
    return issues
