"""Acceptance-scoping and survey-freshness gates for `publish.py`."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from answers_io import file_sha256
from tools.r2_silver_intake.r2_silver_intake.k11_companion_gates import (
    check_nc_early_vote_disclosure,
    check_sentinel_anomaly_cross_table,
)
from tools.r2_silver_intake.r2_silver_intake.k11_strata import (
    DEFAULT_K11_THRESHOLD,
    audit_2d_table_maxflow_disclosure,
    audit_cross_table_geo_slivers,
    check_birdie_sibling_nc_race,
    check_flagged_suppression_margins,
    check_grouped_disclosure,
    format_sliver_witness,
)
from tools.r2_silver_intake.r2_silver_intake.k11_wide_gate import (
    check_wide_k11_disclosure,
    has_wide_k11_columns,
)

SURVEY_FILE_TABLE = "survey_filed"
# The survey tables to publish. `ddk run` makes all of them from the government's file.
SURVEY_TABLES = ("timeseries", "eavs_geo_bridge", "survey_changed_values", "survey_changed_words")
# `publish.py` leaves the first beside a rehearsed release. `test:release` copies it to the second once the tests pass.
REHEARSED, TESTED = "rehearsed.json", "tested.json"
_DEFAULT_POINTER_KEY = "ddk-catalogs/eavs-clc/current.json"
_HEX64_RE = re.compile(r"\A[0-9a-f]{64}\Z")
_UTC_ISO_RE = re.compile(r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\Z")
_RELEASE_NOTE_KEYS = frozenset({"release_id", "observed_at", "prior_release_id"})


def _read_rehearsal_file(rehearsal: Path, root: Path, rel: Path) -> str:
    if rel.is_absolute() or ".." in rel.parts or not rel.parts:
        raise ValueError(f"invalid rehearsal path: {rel}")
    current = rehearsal
    for part in rel.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(f"symlink not allowed: {current}")
    resolved = current.resolve(strict=True)
    if not resolved.is_relative_to(root) or resolved == root:
        raise ValueError(f"path escapes rehearsal directory: {current}")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(resolved, flags)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError(f"not a regular file: {current}")
        fh = os.fdopen(fd, "r", encoding="utf-8")
        fd = -1
        with fh:
            return fh.read()
    finally:
        if fd >= 0:
            os.close(fd)


def _validate_release_note(note: Any) -> dict[str, str]:
    if not isinstance(note, dict) or set(note.keys()) != _RELEASE_NOTE_KEYS:
        raise ValueError("release note must contain release_id, observed_at, and prior_release_id")
    release_id = note["release_id"]
    observed_at = note["observed_at"]
    prior_release_id = note["prior_release_id"]
    if not isinstance(release_id, str) or not _HEX64_RE.fullmatch(release_id):
        raise ValueError("invalid release_id")
    if not isinstance(observed_at, str) or not _UTC_ISO_RE.fullmatch(observed_at):
        raise ValueError("invalid observed_at")
    datetime.fromisoformat(observed_at)
    if not isinstance(prior_release_id, str) or not _HEX64_RE.fullmatch(prior_release_id):
        raise ValueError("invalid prior_release_id")
    return {
        "release_id": release_id,
        "observed_at": observed_at,
        "prior_release_id": prior_release_id,
    }


def tested_release(rehearsal: Path, *, pointer_key: str = _DEFAULT_POINTER_KEY) -> dict[str, str]:
    """The number, time, and prior release of the rehearsed release that the website's tests passed on."""
    try:
        rehearsal_stat = os.lstat(rehearsal)
        if stat.S_ISLNK(rehearsal_stat.st_mode) or not stat.S_ISDIR(rehearsal_stat.st_mode):
            raise ValueError("rehearsal path must be a non-symlink directory")
        root = rehearsal.resolve(strict=True)
        tested = _validate_release_note(
            json.loads(_read_rehearsal_file(rehearsal, root, Path(TESTED)))
        )
        rehearsed = _validate_release_note(
            json.loads(_read_rehearsal_file(rehearsal, root, Path(REHEARSED)))
        )
        if tested != rehearsed:
            raise ValueError("tested.json does not match rehearsed.json")
        pointer = json.loads(_read_rehearsal_file(rehearsal, root, Path(pointer_key)))
        if not isinstance(pointer, dict) or pointer.get("release_id") != tested["release_id"]:
            raise ValueError("current.json release_id does not match tested.json")
        return tested
    except (OSError, ValueError, KeyError, TypeError, UnicodeDecodeError, RecursionError):
        raise SystemExit(
            f"Nothing was published. The website's tests haven't passed on the release in {rehearsal}. "
            "Run publish.py, then npm --prefix site run test:release."
        ) from None


K11_GATED_TABLES: tuple[tuple[str, bool], ...] = (
    ("mail_lifecycle_birdie_disparities_k11", True),
    ("nc_mail_arrival_county_race_k11", False),
    ("sentinel_voter_churn_k11", False),
)
WIDE_K11_GATED_TABLES: tuple[str, ...] = (
    "fl_2012_2016_evid_5min_checkins",
    "silver_fl_evid_hourly_checkins",
)
NC_EARLY_VOTE_GATED_TABLES: tuple[str, ...] = ("nc_2020_2026_early_vote_site_daily",)
_SENTINEL_ANOMALY_NAMES = frozenset(
    {"sentinel_churn_anomaly_scores", "sentinel-churn-anomaly-scores"}
)
_FL_HOURLY_NAMES = frozenset({"silver_fl_evid_hourly_checkins", "silver-fl-evid-hourly-checkins"})
_HOURLY_COMPANION_ENV = "DAD_SILVER_FL_EVID_HOURLY_PATH"
_SUPPRESSION_FLAG_COLS: frozenset[str] = frozenset(
    {
        "k_suppressed",
        "is_suppressed",
        "is_k11_suppressed",
        "sdr_suppressed",
        "accepted_suppressed",
        "suppression_flag",
        "demographic_suppressed",
        "demographic_suppressed_flag",
    }
)


def _contract_schema_names(table: dict) -> list[str]:
    contract = table.get("contract")
    schemas = contract.get("schema") if isinstance(contract, dict) else None
    if not isinstance(schemas, list):
        return []
    return [
        p["name"]
        for s in schemas
        if isinstance(s, dict)
        for p in s.get("properties", [])
        if isinstance(p, dict) and isinstance(p.get("name"), str)
    ]


def _load_single_member(
    table: dict, name: str, replacements: dict[str, Path], read: Callable[[str], bytes]
) -> bytes:
    if len(table["members"]) != 1:
        raise SystemExit(f"{name} needs one complete file to check all race groups.")
    [member] = table["members"]
    key = member["remote_key"]
    data = replacements[key].read_bytes() if key in replacements else read(key)
    if hashlib.sha256(data).hexdigest() != member["sha256"]:
        raise SystemExit(f"{name} digest differs from the candidate release.")
    return data


def _has_suppression_flag(file: Path | bytes) -> bool:
    """Whether a Parquet file has a column that says which counts are hidden."""
    with pa.BufferReader(file) if isinstance(file, bytes) else pa.OSFile(str(file)) as source:
        if source.read(4) != b"PAR1":
            return False
        names = pq.read_schema(source).names
    return any(name.casefold() in _SUPPRESSION_FLAG_COLS for name in names)


def _find_table_bytes(
    tables: list[dict],
    names: frozenset[str],
    display_name: str,
    replacements: dict[str, Path],
    read: Callable[[str], bytes],
) -> bytes | None:
    for table in tables:
        if table.get("contract_object") in names or table.get("table_name") in names:
            if len(table["members"]) != 1:
                raise SystemExit(
                    f"{display_name} needs one complete file to verify cross-table k>=11 privacy."
                )
            return _load_single_member(table, display_name, replacements, read)
    return None


def _read_external_companion(
    name: str, external_companions: Mapping[str, Path] | None
) -> bytes | None:
    path: Path | None = None
    if external_companions is not None:
        path = external_companions.get(name) or external_companions.get(name.replace("_", "-"))
    elif name == "silver_fl_evid_hourly_checkins":
        env_val = os.environ.get(_HOURLY_COMPANION_ENV, "").strip()
        if env_val:
            path = Path(env_val)
    if path is None:
        return None
    if not path.is_file():
        raise SystemExit(
            f"{name} external companion path is missing or not a file: {path}. "
            "Provide a valid companion Parquet before publishing."
        )
    try:
        return path.read_bytes()
    except OSError as exc:
        raise SystemExit(f"{name} external companion could not be read: {exc}") from None


def _check_wide_k11_tables(
    tables: list[dict],
    wide_bytes: dict[str, bytes],
    replacements: dict[str, Path],
    read: Callable[[str], bytes],
    *,
    external_companions: Mapping[str, Path] | None = None,
    require_fl_evid_hourly_companion: bool = False,
) -> None:
    hourly_raw = wide_bytes.get("silver_fl_evid_hourly_checkins")
    if hourly_raw is None and "fl_2012_2016_evid_5min_checkins" in wide_bytes:
        hourly_raw = _find_table_bytes(
            tables, _FL_HOURLY_NAMES, "silver_fl_evid_hourly_checkins", replacements, read
        )
    if hourly_raw is None and "fl_2012_2016_evid_5min_checkins" in wide_bytes:
        hourly_raw = _read_external_companion("silver_fl_evid_hourly_checkins", external_companions)
    if (
        hourly_raw is None
        and "fl_2012_2016_evid_5min_checkins" in wide_bytes
        and require_fl_evid_hourly_companion
    ):
        raise SystemExit(
            "fl_2012_2016_evid_5min_checkins requires silver_fl_evid_hourly_checkins "
            "for cross-table k>=11 hourly closure (include it in the catalog, pass "
            f"external_companions, or set {_HOURLY_COMPANION_ENV})."
        )
    for name, raw in wide_bytes.items():
        use_hourly = name == "fl_2012_2016_evid_5min_checkins" and hourly_raw is not None
        with pq.ParquetFile(pa.BufferReader(raw)) as pf:
            if use_hourly:
                assert hourly_raw is not None
                with pq.ParquetFile(pa.BufferReader(hourly_raw)) as hourly_pf:
                    ok, reason, detail = check_wide_k11_disclosure(
                        pf, hourly_pf=hourly_pf, require_wide_columns=True
                    )
            else:
                ok, reason, detail = check_wide_k11_disclosure(pf, require_wide_columns=True)
        if not ok:
            raise SystemExit(
                f"{name} failed {reason} {detail}. Rebuild {name} with "
                "all k>=11 privacy gates satisfied before publishing."
            )


def check_mail_disparities(
    tables: list[dict],
    replacements: dict[str, Path],
    read: Callable[[str], bytes],
    *,
    external_companions: Mapping[str, Path] | None = None,
    require_fl_evid_hourly_companion: bool = False,
) -> None:
    """Verify explicit, wide, and schema-discovered k>=11 tables pass privacy gates before upload."""
    gated = {k: (n, req) for n, req in K11_GATED_TABLES for k in (n, n.replace("_", "-"))}
    wide_gated = {k: n for n in WIDE_K11_GATED_TABLES for k in (n, n.replace("_", "-"))}
    nc_ev_gated = {k: n for n in NC_EARLY_VOTE_GATED_TABLES for k in (n, n.replace("_", "-"))}
    loaded_bytes: dict[str, bytes] = {}
    wide_bytes: dict[str, bytes] = {}
    for table in tables:
        obj, tname = table.get("contract_object"), table.get("table_name")
        # Rollback reads the verified manifest, which identifies tables by catalog name.
        nc_ev_name = nc_ev_gated.get(obj) or nc_ev_gated.get(tname)
        if nc_ev_name is not None:
            data = _load_single_member(table, nc_ev_name, replacements, read)
            with pq.ParquetFile(pa.BufferReader(data)) as pf:
                ok, reason, detail = check_nc_early_vote_disclosure(pf)
                if ok:
                    ok, reason, detail = check_flagged_suppression_margins(
                        pf,
                        flag_cols=("is_suppressed", "sdr_suppressed", "accepted_suppressed"),
                    )
            if not ok:
                raise SystemExit(
                    f"{nc_ev_name} failed {reason} {detail}. Rebuild {nc_ev_name} with "
                    "all k>=11 privacy gates satisfied before publishing."
                )
            loaded_bytes[nc_ev_name] = data
            continue
        match = gated.get(obj) or gated.get(tname)
        if match is not None:
            name, require_disparities = match
            data = _load_single_member(table, name, replacements, read)
            with pq.ParquetFile(pa.BufferReader(data)) as pf:
                ok, reason, detail = check_grouped_disclosure(
                    pf, require_disparities=require_disparities, require_grouped=True
                )
            if not ok:
                raise SystemExit(
                    f"{name} failed {reason} {detail}. Rebuild {name} with "
                    "all k>=11 privacy gates satisfied before publishing."
                )
            loaded_bytes[name] = data
            continue

        wide_name = wide_gated.get(obj) or wide_gated.get(tname)
        contract_cols = _contract_schema_names(table)
        contract_is_wide = has_wide_k11_columns(contract_cols)
        contract_flags = {
            c.casefold() for c in contract_cols if c.casefold() in _SUPPRESSION_FLAG_COLS
        }
        suffix_is_k11 = any(
            isinstance(n, str) and n.casefold().endswith(("_k11", "-k11")) for n in (obj, tname)
        )
        data: bytes | None = None
        if wide_name is None and not contract_is_wide and not suffix_is_k11 and not contract_flags:
            if len(table.get("members") or ()) != 1:
                continue
            # Most tables hide nothing. Of a file on this machine, read only the column names.
            local = replacements.get(table["members"][0]["remote_key"])
            if local is not None and not _has_suppression_flag(local):
                continue
            data = _load_single_member(
                table, str(obj or tname).replace("-", "_"), replacements, read
            )
            if local is None and not _has_suppression_flag(data):
                continue
        name = wide_name or str(obj or tname).replace("-", "_")
        if data is None:
            data = _load_single_member(table, name, replacements, read)
        with pq.ParquetFile(pa.BufferReader(data)) as pf:
            if (
                wide_name is not None
                or contract_is_wide
                or has_wide_k11_columns(pf.schema_arrow.names)
            ):
                wide_bytes[name] = data
            elif suffix_is_k11:
                ok, reason, detail = check_grouped_disclosure(
                    pf, require_disparities=False, require_grouped=True
                )
                if ok:
                    present_flags = tuple(
                        sorted(
                            c.casefold()
                            for c in pf.schema_arrow.names
                            if c.casefold() in _SUPPRESSION_FLAG_COLS
                        )
                    )
                    if present_flags:
                        ok, reason, detail = check_flagged_suppression_margins(
                            pf, flag_cols=present_flags
                        )
                if not ok:
                    raise SystemExit(
                        f"{name} failed {reason} {detail}. Rebuild {name} with "
                        "all k>=11 privacy gates satisfied before publishing."
                    )
                loaded_bytes[name] = data
            else:
                present_flags = {
                    c.casefold()
                    for c in pf.schema_arrow.names
                    if c.casefold() in _SUPPRESSION_FLAG_COLS
                }
                if not contract_flags.issubset(present_flags):
                    raise SystemExit(
                        f"{name} failed k11_unverifiable_strata "
                        f"missing_flags={sorted(contract_flags - present_flags)}. Rebuild {name} "
                        "with all k>=11 privacy gates satisfied before publishing."
                    )
                ok, reason, detail = check_grouped_disclosure(
                    pf, require_disparities=False, require_grouped=False
                )
                if ok:
                    ok, reason, detail = check_flagged_suppression_margins(
                        pf, flag_cols=tuple(sorted(present_flags))
                    )
                if not ok:
                    raise SystemExit(
                        f"{name} failed {reason} {detail}. Rebuild {name} with "
                        "all k>=11 privacy gates satisfied before publishing."
                    )
                loaded_bytes[name] = data

    if wide_bytes:
        _check_wide_k11_tables(
            tables,
            wide_bytes,
            replacements,
            read,
            external_companions=external_companions,
            require_fl_evid_hourly_companion=require_fl_evid_hourly_companion,
        )

    funnel_names = frozenset({"mail_lifecycle_funnel_7state", "mail-lifecycle-funnel-7state"})
    for name, raw_2d in loaded_bytes.items():
        with pq.ParquetFile(pa.BufferReader(raw_2d)) as pf_2d:
            _maybe_check_2d_contingency_maxflow(pf_2d, name=name)
    birdie_raw = loaded_bytes.get("mail_lifecycle_birdie_disparities_k11")
    nc_race_raw = loaded_bytes.get("nc_mail_arrival_county_race_k11")
    if birdie_raw is not None:
        funnel_raw = _find_table_bytes(
            tables, funnel_names, "mail_lifecycle_funnel_7state", replacements, read
        )
        if nc_race_raw is not None or funnel_raw is not None:
            with pq.ParquetFile(pa.BufferReader(birdie_raw)) as birdie_pf:
                nc_race_pf = (
                    pq.ParquetFile(pa.BufferReader(nc_race_raw))
                    if nc_race_raw is not None
                    else None
                )
                funnel_pf = (
                    pq.ParquetFile(pa.BufferReader(funnel_raw)) if funnel_raw is not None else None
                )
                try:
                    ok, reason, detail = check_birdie_sibling_nc_race(
                        birdie_pf, nc_race_pf, funnel_pf=funnel_pf
                    )
                finally:
                    if nc_race_pf is not None:
                        nc_race_pf.close()
                    if funnel_pf is not None:
                        funnel_pf.close()
            if not ok:
                raise SystemExit(
                    f"mail_lifecycle_birdie_disparities_k11 failed {reason} {detail} against "
                    "sibling NC mail tables. Rebuild with --sibling-nc-race before publishing."
                )

    sentinel_raw = loaded_bytes.get("sentinel_voter_churn_k11")
    if sentinel_raw is not None:
        anomaly_raw = _find_table_bytes(
            tables, _SENTINEL_ANOMALY_NAMES, "sentinel_churn_anomaly_scores", replacements, read
        )
        if anomaly_raw is None:
            anomaly_raw = _read_external_companion(
                "sentinel_churn_anomaly_scores", external_companions
            )
        if anomaly_raw is not None:
            with (
                pq.ParquetFile(pa.BufferReader(sentinel_raw)) as churn_pf,
                pq.ParquetFile(pa.BufferReader(anomaly_raw)) as anomaly_pf,
            ):
                ok, reason, detail = check_sentinel_anomaly_cross_table(churn_pf, anomaly_pf)
            if not ok:
                raise SystemExit(
                    f"sentinel_voter_churn_k11 failed {reason} {detail} against "
                    "sentinel_churn_anomaly_scores. Rebuild with non-removal companions "
                    "before publishing."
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
        base / "read.py",
        *sorted(base.glob("read_*.py")),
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


_MARGINAL_LABELS = frozenset({"all", "total", "overall", "grand total"})
_2D_VALUE_CANDIDATES = (
    "voter_count",
    "voters",
    "ballots_sent",
    "ballots_returned",
    "denominator_n",
    "total_checkins",
    "ballot_records",
    "count",
    "n",
)


_ROW_FLAG_COLS: frozenset[str] = frozenset(
    {"k_suppressed", "is_suppressed", "is_k11_suppressed", "suppression_flag"}
)
_NON_SLICE_COL_RE = re.compile(
    r"(?:^|_)(?:rate|share|pct|percent|ratio|prop|proportion|frac|fraction|"
    r"ci\d*|se|stderr|moe|mae|rmse|disparity|pp|reason|kind|note|notes|"
    r"comment|comments|provenance|url|hash|sha256|flag|suppressed|"
    r"numerator|denom|denominator|margin|total|tot|count|voters|ballots|"
    r"checkins|records|removals|registrations)(?:$|_)",
    re.IGNORECASE,
)


def _is_slice_dtype(dtype: pa.DataType) -> bool:
    return (
        pa.types.is_string(dtype)
        or pa.types.is_large_string(dtype)
        or pa.types.is_integer(dtype)
        or pa.types.is_date(dtype)
        or pa.types.is_timestamp(dtype)
        or pa.types.is_dictionary(dtype)
    )


def _flags_for_value_col(flag_cols: tuple[str, ...], value_col: str) -> tuple[str, ...]:
    vc_cf = value_col.casefold()
    out: list[str] = []
    for fc in flag_cols:
        fc_cf = fc.casefold()
        if (
            fc_cf in _ROW_FLAG_COLS
            or (
                fc_cf.endswith("_suppressed")
                and vc_cf.startswith(f"{fc_cf.removesuffix('_suppressed')}_")
            )
            or (
                fc_cf.endswith("_suppressed_flag")
                and vc_cf.startswith(f"{fc_cf.removesuffix('_suppressed_flag')}_")
            )
        ):
            out.append(fc)
    return tuple(out)


def _maybe_check_2d_contingency_maxflow(pf: pq.ParquetFile, *, name: str) -> None:
    """Invoke 2D max-flow gate per slice and count col on tables with row & col marginals."""
    schema = pf.schema_arrow
    by_cf = {f.name.casefold(): f.name for f in schema}
    value_cols = [by_cf[c] for c in _2D_VALUE_CANDIDATES if c in by_cf]
    if not value_cols:
        return
    flag_cols = tuple(sorted(f.name for f in schema if f.name.casefold() in _SUPPRESSION_FLAG_COLS))
    excluded = {*value_cols, *flag_cols}
    str_cols = [
        f.name
        for f in schema
        if (pa.types.is_string(f.type) or pa.types.is_large_string(f.type))
        and f.name not in excluded
    ]
    if len(str_cols) < 2:
        return
    probe = pf.read(columns=str_cols)
    marg_cols = [
        col
        for col in str_cols
        if col.casefold() != "stratification_dim"
        and any(
            isinstance(v, str) and v.strip().casefold() in _MARGINAL_LABELS
            for v in probe[col].to_pylist()
        )
    ]
    if len(marg_cols) != 2:
        return
    r_vals = probe[marg_cols[0]].to_pylist()
    c_vals = probe[marg_cols[1]].to_pylist()

    def _is_m(v: Any) -> bool:
        return isinstance(v, str) and v.strip().casefold() in _MARGINAL_LABELS

    row_mask = [not _is_m(r) and _is_m(c) for r, c in zip(r_vals, c_vals, strict=True)]
    col_mask = [_is_m(r) and not _is_m(c) for r, c in zip(r_vals, c_vals, strict=True)]
    if not (any(row_mask) and any(col_mask)):
        return
    int_mask = [not _is_m(r) and not _is_m(c) for r, c in zip(r_vals, c_vals, strict=True)]
    cand_slice_cols = [
        f.name
        for f in schema
        if f.name not in excluded
        and f.name not in marg_cols
        and f.name.casefold() != "stratification_dim"
        and _is_slice_dtype(f.type)
        and not _NON_SLICE_COL_RE.search(f.name)
    ]
    full_cols = list(dict.fromkeys([*marg_cols, *cand_slice_cols, *value_cols, *flag_cols]))
    full_tbl = pf.read(columns=full_cols)
    slice_cols: list[str] = []
    for col in cand_slice_cols:
        vals = full_tbl[col].to_pylist()
        g_row = {v for v, m in zip(vals, row_mask, strict=True) if m}
        g_col = {v for v, m in zip(vals, col_mask, strict=True) if m}
        g_int = {v for v, m in zip(vals, int_mask, strict=True) if m}
        shared = g_row & g_col
        if shared and (not g_int or bool(shared & g_int)):
            slice_cols.append(col)
    if slice_cols:
        slice_data = [full_tbl[col].to_pylist() for col in slice_cols]
        slices: dict[tuple[Any, ...], list[int]] = {}
        for idx, skey in enumerate(zip(*slice_data, strict=True)):
            slices.setdefault(skey, []).append(idx)
    else:
        slices = {(): list(range(full_tbl.num_rows))}

    for value_col in value_cols:
        vc_flags = _flags_for_value_col(flag_cols, value_col)
        for skey, idxs in slices.items():
            sub_tbl = full_tbl.take(pa.array(idxs, type=pa.int64()))
            label = f"{name}[{value_col}]" if not skey else f"{name}[{value_col}@{skey!r}]"
            check_2d_maxflow_disclosure(
                sub_tbl,
                name=label,
                row_col=marg_cols[0],
                col_col=marg_cols[1],
                value_col=value_col,
                flag_cols=vc_flags,
                require_marginals=True,
            )


def check_2d_maxflow_disclosure(
    table_or_pf: Any,
    *,
    name: str,
    row_col: str,
    col_col: str,
    value_col: str,
    flag_cols: tuple[str, ...] = (),
    row_totals: Mapping[Any, int] | None = None,
    col_totals: Mapping[Any, int] | None = None,
    k_min: int = DEFAULT_K11_THRESHOLD,
    positive_hidden: bool = True,
    require_marginals: bool = True,
) -> None:
    """Fail closed if 2D Dinic max-flow bounds expose any cell in ``[1, k_min]``."""
    try:
        res = audit_2d_table_maxflow_disclosure(
            table_or_pf,
            row_col=row_col,
            col_col=col_col,
            value_col=value_col,
            flag_cols=flag_cols,
            row_totals=row_totals,
            col_totals=col_totals,
            k_min=k_min,
            positive_hidden=positive_hidden,
            require_marginals=require_marginals,
        )
    except (ValueError, TypeError) as exc:
        raise SystemExit(
            f"{name} failed k11_2d_invalid_input {exc}. "
            "Fix input counts, flags, or marginal parameters before publishing."
        ) from None
    if res.ok:
        return
    cert = ""
    if res.violations:
        v = res.violations[0]
        cert = (
            f" cell=({v.row_key!r},{v.col_key!r}) bounds=[{v.lower_bound},{v.upper_bound}]"
            f" cut_rows={v.min_cut_rows!r} cut_cols={v.min_cut_cols!r}"
        )
    raise SystemExit(
        f"{name} failed {res.reason}{cert} {res.detail}. "
        "Add 2D complementary suppression or collapse the stratum before publishing."
    )


def check_cross_table_geo_slivers(
    published_totals: Mapping[str, Any],
    incidence: Mapping[str, Mapping[str, Any]],
    *,
    name: str = "cross_table_pack",
    k_min: int = DEFAULT_K11_THRESHOLD,
) -> None:
    """Fail closed when cross-table geography totals expose an atomic sliver ``0 < c < k_min``."""
    try:
        res = audit_cross_table_geo_slivers(published_totals, incidence, k_min=k_min)
    except (ValueError, TypeError) as exc:
        raise SystemExit(
            f"{name} failed geo_sliver_invalid_input {exc}. "
            "Fix geography totals or incidence weights before publishing."
        ) from None
    if res.ok:
        return
    witness = f" {format_sliver_witness(res.witnesses[0])}" if res.witnesses else ""
    raise SystemExit(
        f"{name} failed {res.reason}{witness} {res.detail}. "
        "Suppress or coarsen overlapping geographies before publishing."
    )
