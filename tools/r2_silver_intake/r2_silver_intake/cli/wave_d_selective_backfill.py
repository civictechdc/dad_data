"""Targeted local Wave D Silver selective backfill and ``--baseline-dir`` replay diff CLI.

Dependency tier 4: strictly read-only on R2 (zero uploads, pointer swaps, or deletes).
Slices ``schema_catalog.parquet`` to the exact Wave D repaired raw keys, normalizes them into
a local candidate directory, runs ``audit_silver_outputs.py --baseline-dir`` plus the ODCS
quality gate, and emits a leak-checked ``replay_diff_receipt.json``.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Literal, Protocol

import pandas as pd
import pyarrow.parquet as pq

from r2_silver_intake.cli import (
    DEFAULT_ACCOUNT_ID,
    DEFAULT_RAW_BUCKET,
    R2Client,
    assert_no_private_leaks,
    load_r2_token,
    sha256_and_md5_file,
)
from r2_silver_intake.cli._runner_common import adapter_parser_version, load_r2_keys_file
from r2_silver_intake.cli.audit_silver_outputs import audit_silver_directory
from r2_silver_intake.common import assert_disk_headroom
from r2_silver_intake.intake.adapters import CVR_CANONICAL_ARROW_SCHEMA, CVR_CANONICAL_COLUMNS
from r2_silver_intake.intake.gold_bridge import infer_source_trust
from r2_silver_intake.intake.oracle import (
    KNOWN_DUPLICATE_MIRROR_KEYS,
    KNOWN_ENCRYPTED_ARCHIVE_KEYS,
    KNOWN_MIRROR_INNER_DUPLICATES,
    KNOWN_MISLABELED_MIRROR_KEYS,
)
from r2_silver_intake.intake.path_safety import run_checked_cli, safe_files
from r2_silver_intake.intake.pii_policy import is_license_restricted, is_path_hard_blocked
from r2_silver_intake.intake.silver_odcs_gate import (
    SILVER_FAMILIES,
    run_silver_odcs_quality_gate,
)
from r2_silver_intake.intake.tar_cvr_recovery import recover_tar_cvr_bundle
from r2_silver_intake.intake.writers import write_silver_parquet
from r2_silver_intake.io_utils import write_text_atomic

RunnerKind = Literal[
    "archives",
    "silver_cvr",
    "silver_tar_bundle",
    "silver_tabular_excel",
    "json_rescues",
    "tar_cvr_recovery",
]


@dataclass(frozen=True)
class WaveDTargetGroup:
    """Declarative Wave D selective backfill group bound to one intake runner."""

    group_id: str
    description: str
    runner: RunnerKind
    raw_keys: tuple[str, ...] = ()
    closure_source_groups: tuple[str, ...] = ()
    closure_route: str = ""


DEFAULT_WAVE_D_GROUPS: tuple[WaveDTargetGroup, ...] = (
    WaveDTargetGroup(
        group_id="dominion_4row_cvr",
        description="Dominion 4-row San Joaquin and Salem CVR ZIP archives",
        runner="archives",
        raw_keys=(
            "raw/fetched-tier-bc/tier4_serp_ca/cvr_mirror/ca_sanjoaquin_2024_cvr.zip",
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/ca/"
            "san_joaquin__CVR_2022_San_Joaquin.zip",
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/nj/"
            "pre2024__salem__CVR_Export_20220506102242_1.zip",
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/nj/"
            "pre2024__salem__CVR_Export_20220624110815.zip",
        ),
    ),
    WaveDTargetGroup(
        group_id="hart_nist_xml_cvr",
        description="Hart/NIST XML CVRs with full votedatabase_cvr_mirror/va cluster closure",
        runner="silver_cvr",
        closure_source_groups=("votedatabase_cvr_mirror/va",),
        closure_route="cvr_canonical",
    ),
    WaveDTargetGroup(
        group_id="ma_pd43_precinct_tars",
        description="Wide Massachusetts PD43 precinct CSV tar.gz bundles",
        runner="silver_tar_bundle",
        raw_keys=(
            "raw/fetched-tier-bc/tier21a_ma_nm_terr/ma_pd43/ma_pd43_2024_precinct_csvs.tar.gz",
            "raw/fetched-tier-bc/tier21a_ma_nm_terr/ma_pd43/ma_pd43_2026_precinct_csvs.tar.gz",
            "raw/fetched-tier-bc/tier21a_ma_nm_terr/ma_pd43/"
            "ma_pd43_2024_2026_ballot_questions_precinct_csvs.tar.gz",
        ),
    ),
    WaveDTargetGroup(
        group_id="recoverable_tar_cvr",
        description="Recoverable .tar.gz CVR bundles (glenn inner-dup guard + montgomery)",
        runner="tar_cvr_recovery",
        raw_keys=(
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/2024_glenn_json_bundle.tar.gz",
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/montgomery__2015_2022_csvs.tar.gz",
        ),
    ),
    WaveDTargetGroup(
        group_id="wrapped_openstates_json",
        description="Wrapped OpenStates v3 election bills JSON",
        runner="json_rescues",
        raw_keys=(
            "raw/fetched-tier-bc/openstates/openstates_bills/openstates_v3_election_15states.json",
        ),
    ),
    WaveDTargetGroup(
        group_id="headerless_noaa_nws_and_usda_excel",
        description="Headerless NWS zone-county crosswalk and USDA ERS Excel FIPS workbooks",
        runner="silver_tabular_excel",
        raw_keys=(
            "raw/tier-bc-harvests/w2_shocks_polls/raw/companions/shocks_polls/"
            "noaa_storms/bp16ap26.dbx",
            "raw/core-and-tier-a/external/usda_ers/raw/ERSCT/2025/2025-04-11/"
            "ers-county-typology-codes-2025-edition.xlsx",
            "raw/core-and-tier-a/external/usda_ers/raw/RUCC/2023/2024-01-22/"
            "2023-rural-urban-continuum-codes.xlsx",
            "raw/core-and-tier-a/external/usda_ers/raw/UIC/2024/2024-12-13/"
            "2024-urban-influence-codes.xlsx",
        ),
    ),
)

_GROUPS_BY_ID: dict[str, WaveDTargetGroup] = {g.group_id: g for g in DEFAULT_WAVE_D_GROUPS}
_SAFE_SLUG_RE = re.compile(r"[^a-z0-9_]+")
_CLUSTER_INDEX_RE = re.compile(r"^_[a-z0-9_]+_cluster_index\.parquet$")


class ReadOnlyR2Store(Protocol):
    """Minimal read-only R2 download protocol for DI and strict write prohibition."""

    def download_to_file(
        self,
        key: str,
        dest_path: Path,
        *,
        expected_size: int | None = None,
        expected_etag: str | None = None,
    ) -> Any: ...


class ReadOnlyR2Client:
    """Fail-closed proxy wrapping ``R2Client`` to guarantee zero R2 writes or deletions."""

    def __init__(self, inner: R2Client) -> None:
        self._inner = inner

    def download_to_file(
        self,
        key: str,
        dest_path: Path,
        *,
        expected_size: int | None = None,
        expected_etag: str | None = None,
    ) -> Any:
        return self._inner.download_to_file(
            key,
            dest_path,
            expected_size=expected_size,
            expected_etag=expected_etag,
        )

    def stream_verify_object(self, key: str, **kwargs: Any) -> Any:
        return self._inner.stream_verify_object(key, **kwargs)

    def list_objects(self, prefix: str | None = None) -> Any:
        return self._inner.list_objects(prefix=prefix)

    def put_bytes(self, *args: Any, **kwargs: Any) -> None:
        raise PermissionError("ReadOnlyR2Client forbids R2 put_bytes during Wave D backfill.")

    def put_file(self, *args: Any, **kwargs: Any) -> None:
        raise PermissionError("ReadOnlyR2Client forbids R2 put_file during Wave D backfill.")

    def put_json(self, *args: Any, **kwargs: Any) -> None:
        raise PermissionError("ReadOnlyR2Client forbids R2 put_json during Wave D backfill.")

    def delete_object(self, *args: Any, **kwargs: Any) -> None:
        raise PermissionError("ReadOnlyR2Client forbids R2 delete_object during Wave D backfill.")


@dataclass(frozen=True)
class WaveDSlicePlan:
    """Deterministic sliced catalog plan partitioning Wave D keys by runner and disposition."""

    sliced_df: pd.DataFrame
    selected_groups: tuple[str, ...]
    runnable_by_runner: dict[RunnerKind, tuple[str, ...]]
    quarantined_keys: dict[str, str]
    private_enclave_keys: dict[str, str]
    missing_keys: tuple[str, ...]


def _utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _slug(text: str, *, max_len: int = 72) -> str:
    cleaned = _SAFE_SLUG_RE.sub("_", text.lower()).strip("_")
    return (cleaned or "bundle")[:max_len]


def _oracle_quarantine_reason(r2_key: str) -> str | None:
    if r2_key in KNOWN_MIRROR_INNER_DUPLICATES:
        return f"oracle_inner_duplicate:{KNOWN_MIRROR_INNER_DUPLICATES[r2_key][0]}"
    if r2_key in KNOWN_DUPLICATE_MIRROR_KEYS:
        return f"oracle_duplicate:{KNOWN_DUPLICATE_MIRROR_KEYS[r2_key][0]}"
    if r2_key in KNOWN_MISLABELED_MIRROR_KEYS:
        return f"oracle_mislabeled:{KNOWN_MISLABELED_MIRROR_KEYS[r2_key][0]}"
    if r2_key in KNOWN_ENCRYPTED_ARCHIVE_KEYS:
        return "oracle_encrypted_archive"
    return None


def _infer_runner_for_row(row: Mapping[str, Any]) -> RunnerKind:
    r2_key = str(row.get("r2_key") or "")
    route = str(row.get("route") or "")
    low = r2_key.lower()
    if route == "cvr_canonical" and low.endswith((".tar.gz", ".tgz", ".tar")):
        return "tar_cvr_recovery"
    if route == "cvr_canonical":
        return "silver_cvr"
    if route == "tar_bundle":
        return "silver_tar_bundle"
    if route in ("tabular", "excel"):
        return "silver_tabular_excel"
    if route in ("json_tabular", "json_enr"):
        return "json_rescues"
    return "archives"


def slice_schema_catalog(
    catalog_df: pd.DataFrame,
    *,
    groups: Sequence[WaveDTargetGroup] = DEFAULT_WAVE_D_GROUPS,
    extra_raw_keys: Sequence[str] = (),
) -> WaveDSlicePlan:
    """Slice ``schema_catalog.parquet`` to targeted Wave D keys with fail-closed dispositions."""
    if "r2_key" not in catalog_df.columns:
        raise ValueError("schema_catalog.parquet missing required 'r2_key' column.")

    by_key: dict[str, dict[str, Any]] = {
        str(rec["r2_key"]): rec
        for rec in catalog_df.to_dict(orient="records")
        if str(rec.get("r2_key") or "")
    }
    requested: list[tuple[str, RunnerKind | None]] = []
    seen_req: set[str] = set()

    for grp in groups:
        for rk in grp.raw_keys:
            if rk not in seen_req:
                seen_req.add(rk)
                requested.append((rk, grp.runner))
        if grp.closure_source_groups:
            sg_set = set(grp.closure_source_groups)
            matched = [
                rk
                for rk, rec in sorted(by_key.items())
                if str(rec.get("source_group") or "") in sg_set
                and (not grp.closure_route or str(rec.get("route") or "") == grp.closure_route)
            ]
            for rk in matched:
                if rk not in seen_req:
                    seen_req.add(rk)
                    requested.append((rk, grp.runner))

    for rk in extra_raw_keys:
        clean = str(rk).strip()
        if clean and clean not in seen_req:
            seen_req.add(clean)
            requested.append((clean, None))

    runnable_lists: dict[RunnerKind, list[str]] = {}
    quarantined: dict[str, str] = {}
    private_keys: dict[str, str] = {}
    missing: list[str] = []
    admitted_keys: list[str] = []

    for rk, explicit_runner in requested:
        rec = by_key.get(rk)
        if rec is None:
            missing.append(rk)
            continue
        hard_block = is_path_hard_blocked(rk)
        lic = str(rec.get("license_class") or "")
        if hard_block is not None:
            private_keys[rk] = f"needs_private_enclave:{hard_block}"
            continue
        if is_license_restricted(lic):
            private_keys[rk] = f"needs_private_enclave:license={lic}"
            continue
        q_reason = _oracle_quarantine_reason(rk)
        if q_reason is not None:
            quarantined[rk] = q_reason
            continue
        runner = explicit_runner or _infer_runner_for_row(rec)
        runnable_lists.setdefault(runner, []).append(rk)
        admitted_keys.append(rk)

    admitted_set = set(admitted_keys)
    sliced_df = catalog_df[catalog_df["r2_key"].isin(admitted_set)].copy()
    return WaveDSlicePlan(
        sliced_df=sliced_df,
        selected_groups=tuple(g.group_id for g in groups),
        runnable_by_runner={k: tuple(v) for k, v in runnable_lists.items()},
        quarantined_keys=quarantined,
        private_enclave_keys=private_keys,
        missing_keys=tuple(sorted(missing)),
    )


def resolve_baseline_silver_keys(
    lineage_doc: Mapping[str, Any],
    target_raw_keys: Sequence[str],
) -> tuple[str, ...]:
    """Return sorted live ``silver/v1/...`` keys covering any of ``target_raw_keys``."""
    wanted = set(target_raw_keys)
    entries = lineage_doc.get("entries") or {}
    found: set[str] = set()
    if isinstance(entries, Mapping):
        for silver_key, entry in entries.items():
            raw_list = entry.get("raw_r2_keys") or () if isinstance(entry, Mapping) else entry
            if any(str(rk) in wanted for rk in raw_list):
                found.add(str(silver_key))
    return tuple(sorted(found))


def _prune_partial_cluster_indices(silver_v1_dir: Path) -> list[str]:
    """Remove selective-slice ``_*_cluster_index.parquet`` files so diffs stay table-scoped."""
    removed: list[str] = []
    for pq_path in safe_files(silver_v1_dir, "*.parquet", missing_ok=True):
        if _CLUSTER_INDEX_RE.match(pq_path.name):
            rel = pq_path.relative_to(silver_v1_dir).as_posix()
            pq_path.unlink(missing_ok=True)
            sidecar = Path(str(pq_path) + ".sha256.json")
            sidecar.unlink(missing_ok=True)
            removed.append(rel)
    return sorted(removed)


def _run_tar_cvr_recovery_keys(
    r2_keys: Sequence[str],
    *,
    catalog_rows_by_key: Mapping[str, Mapping[str, Any]],
    r2_store: ReadOnlyR2Store,
    raw_cache_dir: Path,
    candidate_dir: Path,
    bucket: str,
) -> list[dict[str, Any]]:
    """Recover non-quarantined ``.tar.gz`` CVR bundles into candidate ``cvr_canonical``."""
    out_dir = candidate_dir / "silver" / "v1" / "cvr_canonical"
    out_dir.mkdir(parents=True, exist_ok=True)
    artifacts: list[dict[str, Any]] = []

    for r2_key in r2_keys:
        row = catalog_rows_by_key[r2_key]
        src_group = str(row.get("source_group") or "votedatabase_cvr_mirror")
        lic = str(row.get("license_class") or "open_academic_civic")
        raw_local = raw_cache_dir / r2_key
        if not raw_local.is_file():
            r2_store.download_to_file(r2_key, raw_local)
        sha_hex, _, _ = sha256_and_md5_file(raw_local)
        trust = infer_source_trust(r2_key, source_group=src_group)
        rec_res = recover_tar_cvr_bundle(
            raw_local,
            source_r2_key=r2_key,
            source_sha256=sha_hex,
            source_trust=trust,
            license_class=lic,
            reconciled_vs_official=False,
            allow_quarantined=False,
        )
        if rec_res.cvr_df.empty:
            raise ValueError(f"tar_cvr_recovery yielded 0 rows for {r2_key!r}")
        stem = Path(r2_key).name
        for suf in (".tar.gz", ".tgz", ".tar"):
            if stem.lower().endswith(suf):
                stem = stem[: -len(suf)]
                break
        slug = _slug(f"{src_group}_{stem}", max_len=72)
        h8 = hashlib.sha256(r2_key.encode("utf-8")).hexdigest()[:8]
        fname = f"tar_cvr_{slug}_{h8}.parquet"
        out_pq = out_dir / fname
        silver_key = f"silver/v1/cvr_canonical/{fname}"
        write_silver_parquet(
            rec_res.cvr_df,
            out_pq,
            expected_columns=CVR_CANONICAL_COLUMNS,
            arrow_schema=CVR_CANONICAL_ARROW_SCHEMA,
            source_urls=[f"r2://{bucket}/{r2_key}"],
            entity_grain="voter_aggregate",
            raw_sha256={r2_key: sha_hex},
            visibility="public",
            parser_version=adapter_parser_version("tar_cvr_recovery"),
            adapter_id="tar_cvr_recovery",
            silver_r2_key=silver_key,
            conservation={
                "raw_rows": len(rec_res.cvr_df),
                "silver_rows": len(rec_res.cvr_df),
                "bad_rows": 0,
            },
            extra_meta={
                "source_group": src_group,
                "bundle_kind": rec_res.bundle_kind,
                "members_parsed_count": len(rec_res.members_parsed),
                "members_skipped_count": len(rec_res.members_skipped),
                "total_votes_aggregated": rec_res.total_votes,
            },
        )
        artifacts.append(
            {
                "silver_r2_key": silver_key,
                "raw_r2_key": r2_key,
                "row_count": int(len(rec_res.cvr_df)),
                "total_votes": int(rec_res.total_votes),
                "bundle_kind": rec_res.bundle_kind,
                "members_parsed": len(rec_res.members_parsed),
            }
        )
    return artifacts


def _default_cli_runner(runner: RunnerKind, argv: list[str]) -> int:
    if "--upload" in argv:
        raise PermissionError("Read-only Wave D backfill forbids --upload")
    if runner in ("silver_cvr", "silver_tar_bundle", "silver_tabular_excel"):
        from r2_silver_intake.cli import normalize_r2_silver

        return int(normalize_r2_silver.main(argv))
    if runner == "archives":
        from r2_silver_intake.cli import normalize_r2_archives

        return int(normalize_r2_archives.main(argv))
    if runner == "json_rescues":
        from r2_silver_intake.cli import normalize_r2_json_and_rescues

        return int(normalize_r2_json_and_rescues.main(argv))
    raise ValueError(f"No CLI dispatch for runner={runner!r}")


def _build_runner_argv(
    runner: RunnerKind,
    *,
    sliced_catalog_path: Path,
    keys_file: Path,
    candidate_dir: Path,
    audit_json_path: Path | None,
    env_file: Path | None,
    account_id: str,
    bucket: str,
    only_stale: bool = False,
) -> list[str]:
    argv = [
        "--schema-catalog",
        str(sliced_catalog_path),
        "--stage-dir",
        str(candidate_dir),
        "--r2-keys-file",
        str(keys_file),
        "--account-id",
        account_id,
        "--bucket",
        bucket,
        "--keep-local",
    ]
    if only_stale:
        argv.append("--only-stale")
    if audit_json_path is not None:
        argv.extend(["--audit-json", str(audit_json_path)])
    if env_file is not None:
        argv.extend(["--env-file", str(env_file)])
    if runner == "silver_cvr":
        argv.extend(["--families", "cvr_canonical"])
    elif runner == "silver_tar_bundle":
        argv.extend(["--families", "tar_bundle"])
    elif runner == "silver_tabular_excel":
        argv.extend(["--families", "tabular,excel"])
    elif runner == "archives":
        argv.extend(["--kinds", "zip", "--workers", "1"])
    elif runner == "json_rescues":
        argv.extend(["--phases", "a"])
    else:
        raise ValueError(f"Unsupported CLI runner={runner!r}")
    return argv


def _parquet_source_r2_keys(path: Path) -> set[str]:
    """Read distinct ``source_r2_key`` values (stripping ``::member`` suffixes) when present."""
    schema = pq.read_schema(path)
    if "source_r2_key" not in schema.names:
        return set()
    col = pq.read_table(path, columns=["source_r2_key"]).column("source_r2_key")
    return {str(val).split("::", 1)[0] for val in col.unique().to_pylist() if val}


def _summarize_table_deltas(
    baseline_silver_v1: Path,
    candidate_silver_v1: Path,
    replay_report: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], list[str]]:
    base_map = {
        p.relative_to(baseline_silver_v1).as_posix(): p
        for p in safe_files(baseline_silver_v1, "*.parquet", missing_ok=True)
    }
    cand_map = {
        p.relative_to(candidate_silver_v1).as_posix(): p
        for p in safe_files(candidate_silver_v1, "*.parquet", missing_ok=True)
    }
    cand_by_raw_key: dict[str, set[str]] = {}
    for rel, c_path in cand_map.items():
        for rk in _parquet_source_r2_keys(c_path):
            cand_by_raw_key.setdefault(rk, set()).add(rel)

    replay_tables = replay_report.get("tables") or {}
    summaries: list[dict[str, Any]] = []
    missing_raw_keys: set[str] = set()
    for rel in sorted(set(base_map) | set(cand_map)):
        b_path = base_map.get(rel)
        c_path = cand_map.get(rel)
        b_rows = int(pq.read_metadata(b_path).num_rows) if b_path is not None else None
        c_rows = int(pq.read_metadata(c_path).num_rows) if c_path is not None else None
        b_sha = sha256_and_md5_file(b_path)[0] if b_path is not None else None
        c_sha = sha256_and_md5_file(c_path)[0] if c_path is not None else None
        t_rep = replay_tables.get(rel) if isinstance(replay_tables, Mapping) else None
        retagged_to: list[str] = []
        if b_rows is None and c_rows is not None:
            status = "added_recovered"
        elif c_rows is None:
            base_rks = _parquet_source_r2_keys(b_path) if b_path is not None else set()
            matched_cands = sorted({r for rk in base_rks for r in cand_by_raw_key.get(rk, ())})
            matched_rows = sum(int(pq.read_metadata(cand_map[r]).num_rows) for r in matched_cands)
            missing_raw_keys.update(rk for rk in base_rks if rk not in cand_by_raw_key)
            if (
                base_rks
                and all(rk in cand_by_raw_key for rk in base_rks)
                and matched_rows >= (b_rows or 0)
            ):
                status = "retagged_signature"
                retagged_to = matched_cands
            else:
                status = "missing_regression"
        elif isinstance(t_rep, Mapping) and t_rep.get("verdict") == "PASS":
            status = "exact_match"
        elif c_rows > (b_rows or 0):
            status = "expanded_recovery"
        elif c_rows < (b_rows or 0):
            status = "row_count_regression"
        else:
            status = "content_or_schema_diff"
        entry: dict[str, Any] = {
            "table": rel,
            "status": status,
            "base_rows": b_rows,
            "candidate_rows": c_rows,
            "delta_rows": (c_rows - b_rows)
            if (b_rows is not None and c_rows is not None)
            else c_rows,
            "base_sha256": b_sha,
            "candidate_sha256": c_sha,
            "replay_verdict": t_rep.get("verdict") if isinstance(t_rep, Mapping) else None,
        }
        if retagged_to:
            entry["retagged_to"] = retagged_to
        summaries.append(entry)
    return summaries, sorted(missing_raw_keys)


def run_wave_d_backfill(
    *,
    schema_catalog_path: Path,
    lineage_path: Path,
    work_dir: Path,
    r2_store: ReadOnlyR2Store,
    groups: Sequence[WaveDTargetGroup] = DEFAULT_WAVE_D_GROUPS,
    extra_raw_keys: Sequence[str] = (),
    audit_json_path: Path | None = None,
    env_file: Path | None = None,
    account_id: str = DEFAULT_ACCOUNT_ID,
    bucket: str = DEFAULT_RAW_BUCKET,
    only_stale: bool = False,
    cli_runner: Callable[[RunnerKind, list[str]], int] = _default_cli_runner,
    odcs_gate_fn: Callable[..., dict[str, Any]] = run_silver_odcs_quality_gate,
    audit_fn: Callable[..., dict[str, Any]] = audit_silver_directory,
) -> dict[str, Any]:
    """Execute selective Wave D local backfill, ODCS gate, and ``--baseline-dir`` replay diff."""
    work_dir = Path(work_dir)
    candidate_dir = work_dir / "candidate"
    baseline_dir = work_dir / "baseline"
    raw_cache_dir = work_dir / "raw_cache"
    slice_dir = work_dir / "slice"
    for d in (candidate_dir, baseline_dir, raw_cache_dir, slice_dir):
        d.mkdir(parents=True, exist_ok=True)
    assert_disk_headroom(work_dir, min_free_gib=2.0)

    catalog_df = pd.read_parquet(schema_catalog_path)
    plan = slice_schema_catalog(catalog_df, groups=groups, extra_raw_keys=extra_raw_keys)
    if plan.missing_keys:
        raise ValueError(
            f"Requested Wave D raw keys missing from schema_catalog: {list(plan.missing_keys)}"
        )

    sliced_catalog_path = slice_dir / "schema_catalog_wave_d.parquet"
    plan.sliced_df.to_parquet(sliced_catalog_path, index=False)

    all_runnable_keys = sorted(k for keys in plan.runnable_by_runner.values() for k in keys)
    lineage_doc = json.loads(lineage_path.read_text(encoding="utf-8"))
    baseline_silver_keys = resolve_baseline_silver_keys(lineage_doc, all_runnable_keys)
    for skey in baseline_silver_keys:
        dest = baseline_dir / skey
        if not dest.is_file():
            r2_store.download_to_file(skey, dest)

    runner_results: dict[str, Any] = {}
    catalog_rows_by_key = {
        str(rec["r2_key"]): rec for rec in plan.sliced_df.to_dict(orient="records")
    }
    for runner, keys in sorted(plan.runnable_by_runner.items()):
        if not keys:
            continue
        if runner == "tar_cvr_recovery":
            tar_artifacts = _run_tar_cvr_recovery_keys(
                keys,
                catalog_rows_by_key=catalog_rows_by_key,
                r2_store=r2_store,
                raw_cache_dir=raw_cache_dir,
                candidate_dir=candidate_dir,
                bucket=bucket,
            )
            runner_results[runner] = {"key_count": len(keys), "artifacts": tar_artifacts}
            continue
        keys_file = slice_dir / f"{runner}_r2_keys.txt"
        write_text_atomic("\n".join(keys) + "\n", keys_file)
        argv = _build_runner_argv(
            runner,
            sliced_catalog_path=sliced_catalog_path,
            keys_file=keys_file,
            candidate_dir=candidate_dir,
            audit_json_path=audit_json_path,
            env_file=env_file,
            account_id=account_id,
            bucket=bucket,
            only_stale=only_stale,
        )
        rc = cli_runner(runner, argv)
        if rc != 0:
            raise RuntimeError(f"Selective Wave D runner {runner!r} exited with code {rc}")
        runner_results[runner] = {"key_count": len(keys), "exit_code": rc}

    candidate_silver_v1 = candidate_dir / "silver" / "v1"
    baseline_silver_v1 = baseline_dir / "silver" / "v1"
    pruned_indices = _prune_partial_cluster_indices(candidate_silver_v1)

    audit_receipt = audit_fn(
        candidate_silver_v1,
        baseline_dir=baseline_silver_v1 if baseline_silver_keys else None,
        allow_added_tables=True,
        schema_catalog_path=sliced_catalog_path,
        audit_json_path=audit_json_path,
        require_receipts=True,
        visibility="public",
        workers=4,
    )

    present_odcs_families = [
        fam
        for fam in SILVER_FAMILIES
        if safe_files(candidate_silver_v1 / fam, "*.parquet", recursive=False, missing_ok=True)
    ]
    odcs_receipt: dict[str, Any] = (
        odcs_gate_fn(candidate_silver_v1, families=present_odcs_families)
        if present_odcs_families
        else {
            "verdict": "SKIPPED",
            "targets_checked": 0,
            "total_rule_count": 0,
            "failed_rule_count": 0,
        }
    )

    replay_report = audit_receipt.get("replay_diff") or {}
    table_deltas, missing_raw_keys = _summarize_table_deltas(
        baseline_silver_v1, candidate_silver_v1, replay_report
    )
    regressions = [
        t for t in table_deltas if t["status"] in ("missing_regression", "row_count_regression")
    ]
    non_replay_p0 = [
        f for f in (audit_receipt.get("p0_failures") or ()) if f.get("gate") != "replay_diff"
    ]
    pii_failures = [
        f
        for f in non_replay_p0
        if "pii" in str(f.get("gate") or "").lower() or "leak" in str(f.get("gate") or "").lower()
    ]
    odcs_ok = odcs_receipt.get("verdict") in ("PASS", "SKIPPED")
    overall_pass = (
        len(non_replay_p0) == 0
        and len(regressions) == 0
        and len(missing_raw_keys) == 0
        and not (replay_report.get("comparison_errors") or {})
        and odcs_ok
        and len(table_deltas) > 0
    )

    receipt: dict[str, Any] = {
        "schema_version": "wave_d_selective_backfill_receipt.v1",
        "generated_at_utc": _utc_now(),
        "live_r2_mutations": 0,
        "selected_groups": list(plan.selected_groups),
        "targeted_raw_key_count": len(all_runnable_keys),
        "baseline_silver_key_count": len(baseline_silver_keys),
        "baseline_raw_keys_missing": missing_raw_keys,
        "quarantined_keys": plan.quarantined_keys,
        "private_enclave_keys": plan.private_enclave_keys,
        "pruned_partial_cluster_indices": pruned_indices,
        "runners": runner_results,
        "summary": {
            "verdict": "PASS" if overall_pass else "FAIL",
            "audit_verdict": audit_receipt.get("verdict"),
            "audit_p0_failure_count": int(audit_receipt.get("p0_failure_count") or 0),
            "non_replay_p0_count": len(non_replay_p0),
            "pii_failure_count": len(pii_failures),
            "regression_count": len(regressions),
            "missing_raw_key_count": len(missing_raw_keys),
            "odcs_verdict": odcs_receipt.get("verdict"),
            "odcs_passed_rules": int(odcs_receipt.get("passed_rule_count") or 0),
            "odcs_total_rules": int(odcs_receipt.get("total_rule_count") or 0),
            "candidate_tables": len(table_deltas),
            "exact_match_tables": sum(1 for t in table_deltas if t["status"] == "exact_match"),
            "expanded_recovery_tables": sum(
                1 for t in table_deltas if t["status"] == "expanded_recovery"
            ),
            "content_or_schema_upgrade_tables": sum(
                1 for t in table_deltas if t["status"] == "content_or_schema_diff"
            ),
            "retagged_signature_tables": sum(
                1 for t in table_deltas if t["status"] == "retagged_signature"
            ),
            "added_recovered_tables": sum(
                1 for t in table_deltas if t["status"] == "added_recovered"
            ),
        },
        "table_deltas": table_deltas,
        "audit_silver_outputs": {
            "verdict": audit_receipt.get("verdict"),
            "parquets_audited": audit_receipt.get("parquets_audited"),
            "p0_failure_count": audit_receipt.get("p0_failure_count"),
            "p0_failures": audit_receipt.get("p0_failures"),
            "p1_warning_count": audit_receipt.get("p1_warning_count"),
            "p1_warning_counts_by_gate": audit_receipt.get("p1_warning_counts_by_gate"),
            "family_stats": audit_receipt.get("family_stats"),
            "replay_diff": replay_report,
        },
        "odcs_gate": {
            "verdict": odcs_receipt.get("verdict"),
            "engine": odcs_receipt.get("engine"),
            "targets_checked": odcs_receipt.get("targets_checked"),
            "passed_rule_count": odcs_receipt.get("passed_rule_count"),
            "total_rule_count": odcs_receipt.get("total_rule_count"),
            "failed_rule_count": odcs_receipt.get("failed_rule_count"),
            "failures": odcs_receipt.get("failures", []),
        },
    }
    assert_no_private_leaks(receipt, label="replay_diff_receipt.json")
    receipt_path = work_dir / "replay_diff_receipt.json"
    write_text_atomic(json.dumps(receipt, indent=2, sort_keys=True) + "\n", receipt_path)
    return receipt


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description=(
            "Run strictly read-only selective Wave D Silver backfill into a local candidate "
            "directory with audit_silver_outputs --baseline-dir and ODCS verification."
        )
    )
    p.add_argument(
        "--work-dir",
        type=Path,
        default=Path.home() / ".cache" / "dad-data-wave-d-backfill",
        help="Local work directory (holds manifests/, baseline/, candidate/, receipt).",
    )
    p.add_argument("--schema-catalog", type=Path, default=None)
    p.add_argument("--lineage-json", type=Path, default=None)
    p.add_argument("--audit-json", type=Path, default=None)
    p.add_argument("--env-file", type=Path, default=None)
    p.add_argument("--account-id", default=DEFAULT_ACCOUNT_ID)
    p.add_argument("--bucket", default=DEFAULT_RAW_BUCKET)
    p.add_argument(
        "--groups",
        default="all",
        help=f"Comma-separated subset of {','.join(_GROUPS_BY_ID)} or 'all'.",
    )
    p.add_argument(
        "--raw-keys-file",
        type=Path,
        default=None,
        help="Optional extra newline/JSON allowlist of raw r2_keys to include in the slice.",
    )
    p.add_argument(
        "--only-stale",
        action="store_true",
        help="Forward --only-stale to selective runners to reuse valid local candidate outputs.",
    )
    return p


def _ensure_manifest(
    r2_store: ReadOnlyR2Store,
    explicit_path: Path | None,
    manifest_dir: Path,
    r2_key: str,
    filename: str,
) -> Path:
    if explicit_path is not None:
        return explicit_path
    dest = manifest_dir / filename
    if not dest.is_file():
        r2_store.download_to_file(r2_key, dest)
    return dest


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.groups.strip().lower() == "all":
        selected_groups = DEFAULT_WAVE_D_GROUPS
    else:
        ids = [tok.strip() for tok in args.groups.split(",") if tok.strip()]
        unknown = [gid for gid in ids if gid not in _GROUPS_BY_ID]
        if unknown:
            raise ValueError(f"Unknown --groups {unknown}; valid={sorted(_GROUPS_BY_ID)}")
        selected_groups = tuple(_GROUPS_BY_ID[gid] for gid in ids)

    extra_keys = sorted(load_r2_keys_file(args.raw_keys_file) or ())
    token = load_r2_token(env_file=args.env_file)
    r2_store = ReadOnlyR2Client(
        R2Client(account_id=args.account_id, bucket=args.bucket, token=token)
    )
    manifest_dir = args.work_dir / "manifests"
    manifest_dir.mkdir(parents=True, exist_ok=True)
    schema_catalog = _ensure_manifest(
        r2_store,
        args.schema_catalog,
        manifest_dir,
        "manifests/schema_catalog.parquet",
        "schema_catalog.parquet",
    )
    lineage_json = _ensure_manifest(
        r2_store,
        args.lineage_json,
        manifest_dir,
        "manifests/silver_lineage.v1.json",
        "silver_lineage.v1.json",
    )
    audit_json = _ensure_manifest(
        r2_store,
        args.audit_json,
        manifest_dir,
        "manifests/raw_invalid_data_audit.v1.json",
        "raw_invalid_data_audit.v1.json",
    )
    receipt = run_wave_d_backfill(
        schema_catalog_path=schema_catalog,
        lineage_path=lineage_json,
        work_dir=args.work_dir,
        r2_store=r2_store,
        groups=selected_groups,
        extra_raw_keys=extra_keys,
        audit_json_path=audit_json,
        env_file=args.env_file,
        account_id=args.account_id,
        bucket=args.bucket,
        only_stale=bool(args.only_stale),
    )
    print(json.dumps(receipt["summary"], indent=2, sort_keys=True))
    return 0 if receipt["summary"]["verdict"] == "PASS" else 1


if __name__ == "__main__":
    run_checked_cli(main)
