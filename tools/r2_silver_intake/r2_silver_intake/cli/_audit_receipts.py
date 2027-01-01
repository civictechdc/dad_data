"""Validate Silver receipt provenance, checksums and exceptions against the source files."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import json
from pathlib import Path
from typing import Any

from r2_silver_intake.cli import find_forbidden_tokens
from r2_silver_intake.cli._audit_context import (
    _SHA256_LOWER_HEX_RE,
    AuditVisibility,
    _has_valid_promoted_enclave_sha256,
    _is_cluster_index_filename,
    _matching_overrides,
    _parse_nonneg_int,
    _requires_documented_provenance_for_rel,
)
from r2_silver_intake.common import ENCLAVE_CLASSIFICATION, receipt_path_for
from r2_silver_intake.intake.oracle import (
    KNOWN_MANUAL_REVIEW_GATES,
    KNOWN_MISLABELED_MIRROR_KEYS,
    RemapDirective,
    lookup_known_mirror_entry,
    lookup_mirror_quarantine_or_remap,
)
from r2_silver_intake.intake.overrides import (
    IntakeOverride,
)

_TRUNCATION_CLIFF_ROWS: frozenset[int] = frozenset({1_000, 2_000, 50_000, 1_048_575})


def _collect_receipt_source_keys(
    receipt: Mapping[str, Any],
    parquet_source_keys: set[str],
) -> list[str]:
    keys: list[str] = list(parquet_source_keys)
    for field_name in ("raw_input_sha256", "raw_sha256"):
        raw_val = receipt.get(field_name)
        if isinstance(raw_val, Mapping):
            keys.extend(str(k) for k in raw_val.keys() if k)
    extra = receipt.get("extra_meta")
    if isinstance(extra, Mapping):
        single = extra.get("source_r2_key")
        if isinstance(single, str) and single.strip():
            keys.append(single.strip())
        many = extra.get("source_r2_keys")
        if isinstance(many, (list, tuple)):
            keys.extend(str(k) for k in many if k)
    return sorted(set(keys))


def _load_receipt_payload(
    *,
    rel: str,
    pq_path: Path,
    visibility: AuditVisibility,
    require_receipts: bool,
    p0_failures: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, bool]:
    """Load sibling ``.sha256.json`` receipt once and check path/missing enclave rules."""
    rel_has_silver_private = "silver_private" in rel.split("/")
    emitted_private_leak = False
    if visibility == "public" and rel_has_silver_private:
        p0_failures.append(
            {
                "gate": "private_enclave_leak_in_public",
                "file": rel,
                "detail": "Path contains silver_private segment in public audit mode.",
            }
        )
        emitted_private_leak = True

    rp = receipt_path_for(pq_path)
    if not rp.is_file():
        if visibility == "private":
            p0_failures.append(
                {
                    "gate": "missing_private_enclave_stamp",
                    "file": rel,
                    "detail": "Missing sibling .sha256.json receipt in private enclave.",
                }
            )
        elif require_receipts:
            p0_failures.append(
                {
                    "gate": "missing_parquet_receipt",
                    "file": rel,
                    "detail": "Missing sibling .sha256.json receipt.",
                }
            )
        return None, emitted_private_leak

    try:
        receipt = json.loads(rp.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        p0_failures.append({"gate": "invalid_parquet_receipt", "file": rel, "detail": str(exc)})
        return None, emitted_private_leak
    if not isinstance(receipt, dict):
        p0_failures.append(
            {
                "gate": "invalid_parquet_receipt",
                "file": rel,
                "detail": "Receipt payload is not a JSON object.",
            }
        )
        return None, emitted_private_leak
    return receipt, emitted_private_leak


def _has_nonempty_str_map(val: Any) -> bool:
    """Return True iff ``val`` is a Mapping with >=1 non-empty string key AND value."""
    return isinstance(val, Mapping) and any(
        isinstance(k, str) and bool(k.strip()) and isinstance(v, str) and bool(v.strip())
        for k, v in val.items()
    )


def _has_nonempty_derived_from(val: Any) -> bool:
    """Return True iff ``val`` carries >=1 non-empty string lineage reference."""
    if isinstance(val, str):
        return bool(val.strip())
    if isinstance(val, (list, tuple)):
        return any(isinstance(item, str) and bool(item.strip()) for item in val)
    if isinstance(val, Mapping):
        return _has_nonempty_str_map(val)
    return False


def _verified_s1_remap_directive(
    r2_key: str,
    receipt: Mapping[str, Any] | None,
    overrides: Sequence[IntakeOverride],
) -> RemapDirective | None:
    """Return an audited S1 ``RemapDirective`` ONLY when sibling receipt documents remap lineage."""
    if not r2_key or not isinstance(receipt, Mapping):
        return None
    q_entry, remap_dir = lookup_mirror_quarantine_or_remap(r2_key, overrides=overrides)
    if q_entry is not None or remap_dir is None:
        return None

    em = receipt.get("extra_meta") if isinstance(receipt.get("extra_meta"), Mapping) else {}
    target_keys = {k for k in (r2_key, remap_dir.remapped_from_r2_key) if k}

    remapped_from = str(
        em.get("remapped_from_r2_key") or receipt.get("remapped_from_r2_key") or ""
    ).strip()
    remap_reason = str(receipt.get("remap_reason") or em.get("remap_reason") or "").strip()
    if remapped_from and remap_reason:
        from_tokens = {tok.strip() for tok in remapped_from.split(";") if tok.strip()}
        if remapped_from in target_keys or bool(from_tokens & target_keys):
            return remap_dir

    remapped_inputs = em.get("remapped_inputs")
    if isinstance(remapped_inputs, Sequence) and not isinstance(remapped_inputs, (str, bytes)):
        for item in remapped_inputs:
            if not isinstance(item, Mapping):
                continue
            item_from = str(item.get("remapped_from_r2_key") or "").strip()
            item_rk = str(item.get("r2_key") or "").strip()
            item_reason = str(item.get("remap_reason") or "").strip()
            if item_reason and (item_from in target_keys or item_rk in target_keys):
                return remap_dir

    return None


def _is_verified_la_vsap_codebook_receipt(
    r2_key: str,
    receipt: Mapping[str, Any] | None,
) -> bool:
    """Return True iff LA VSAP ``la.csv.gz`` carries verified CandidateCodes codebook provenance."""
    if not r2_key or not isinstance(receipt, Mapping):
        return False
    if lookup_known_mirror_entry(r2_key, KNOWN_MANUAL_REVIEW_GATES) is not None:
        return False
    known = lookup_known_mirror_entry(r2_key, KNOWN_MISLABELED_MIRROR_KEYS)
    if known is None or known[0] != "UNMAPPED_VSAP_CODEBOOK":
        return False

    em = receipt.get("extra_meta")
    raw_shas = receipt.get("raw_sha256")
    if not isinstance(em, Mapping) or not isinstance(raw_shas, Mapping):
        return False
    cb_key = str(em.get("la_vsap_codebook_r2_key") or "").strip()
    cb_sha = str(em.get("la_vsap_codebook_sha256") or "").strip()
    if not cb_key or "candidatecodes" not in cb_key.lower():
        return False
    if not _SHA256_LOWER_HEX_RE.match(cb_sha):
        return False
    return str(raw_shas.get(cb_key) or "").strip() == cb_sha


def _validate_receipt_payload(
    *,
    rel: str,
    receipt: Mapping[str, Any],
    emitted_private_leak: bool,
    visibility: AuditVisibility,
    parquet_source_keys: set[str],
    overrides: Sequence[IntakeOverride],
    num_rows: int,
    family: str,
    p0_failures: list[dict[str, Any]],
    p1_warnings: list[dict[str, Any]],
    require_documented_provenance: bool = True,
) -> None:
    """Validate receipt visibility, path leaks, conservation counts, and truncation gaps."""
    leak_hits = find_forbidden_tokens(receipt, path=f"$.receipt[{rel}]")
    if leak_hits:
        p0_failures.append(
            {"gate": "receipt_private_path_leak", "file": rel, "hits": leak_hits[:5]}
        )

    enclave_cls = str(receipt.get("enclave_classification") or "").strip()
    silver_key = str(receipt.get("silver_r2_key") or "").strip()
    silver_prefix = str(receipt.get("silver_prefix") or "").strip()
    receipt_vis = str(receipt.get("visibility") or "").strip()
    extra_meta = receipt.get("extra_meta")
    extra_enclave_cls = (
        str(extra_meta.get("enclave_classification") or "").strip()
        if isinstance(extra_meta, Mapping)
        else ""
    )

    if visibility == "public":
        if not emitted_private_leak and (
            enclave_cls == ENCLAVE_CLASSIFICATION
            or extra_enclave_cls == ENCLAVE_CLASSIFICATION
            or receipt_vis == "private"
            or "silver_private" in silver_prefix
            or silver_key.startswith("silver_private/")
            or "silver_private/" in silver_key
        ):
            p0_failures.append(
                {
                    "gate": "private_enclave_leak_in_public",
                    "file": rel,
                    "enclave_classification": enclave_cls or extra_enclave_cls,
                    "silver_r2_key": silver_key,
                }
            )
    else:
        if receipt_vis == "public":
            p0_failures.append(
                {
                    "gate": "public_prefix_leak_in_private",
                    "file": rel,
                    "visibility": receipt_vis,
                    "detail": "Contradictory visibility='public' stamp in private enclave receipt.",
                }
            )
        if enclave_cls != ENCLAVE_CLASSIFICATION:
            p0_failures.append(
                {
                    "gate": "missing_private_enclave_stamp",
                    "file": rel,
                    "enclave_classification": enclave_cls,
                }
            )
        if "silver/v1/" in silver_key:
            p0_failures.append(
                {
                    "gate": "public_prefix_leak_in_private",
                    "file": rel,
                    "silver_r2_key": silver_key,
                }
            )
        elif not silver_key.startswith("silver_private/v1/"):
            p0_failures.append(
                {
                    "gate": "missing_private_enclave_stamp",
                    "file": rel,
                    "silver_r2_key": silver_key,
                    "detail": "silver_r2_key must start with silver_private/v1/.",
                }
            )

    conservation = receipt.get("conservation")
    if conservation is not None and not isinstance(conservation, Mapping):
        p0_failures.append(
            {
                "gate": "invalid_parquet_receipt",
                "file": rel,
                "detail": "Receipt conservation field must be a JSON object or null.",
            }
        )
        return
    if isinstance(conservation, Mapping):
        bad_rows_raw = conservation.get("bad_rows")
        bad_rows_allowed_raw = conservation.get("bad_rows_allowed")
        bad_rows: int | None = 0 if bad_rows_raw is None else _parse_nonneg_int(bad_rows_raw)
        if bad_rows is None:
            p0_failures.append(
                {
                    "gate": "invalid_parquet_receipt",
                    "file": rel,
                    "detail": f"Invalid conservation.bad_rows value: {bad_rows_raw!r}",
                }
            )
        if bad_rows_allowed_raw is not None and _parse_nonneg_int(bad_rows_allowed_raw) is None:
            p0_failures.append(
                {
                    "gate": "invalid_parquet_receipt",
                    "file": rel,
                    "detail": (
                        f"Invalid conservation.bad_rows_allowed value: {bad_rows_allowed_raw!r}"
                    ),
                }
            )
        if bad_rows is not None:
            cand_keys = _collect_receipt_source_keys(receipt, parquet_source_keys)
            matched_ovs = _matching_overrides(cand_keys, overrides)
            allowed = max((ov.bad_rows_allowed for ov in matched_ovs), default=0)
            if bad_rows > allowed:
                p0_failures.append(
                    {
                        "gate": "receipt_bad_rows_exceeded",
                        "file": rel,
                        "bad_rows": bad_rows,
                        "allowed": allowed,
                    }
                )

        raw_members = {
            "archive_members_total": conservation.get("archive_members_total"),
            "archive_members_ingested": conservation.get("archive_members_ingested"),
            "archive_members_skipped": conservation.get("archive_members_skipped"),
        }
        if any(v is not None for v in raw_members.values()):
            parsed_members: dict[str, int] = {}
            invalid_member_fields: dict[str, Any] = {}
            for k, v in raw_members.items():
                if v is None:
                    continue
                pv = _parse_nonneg_int(v)
                if pv is None:
                    invalid_member_fields[k] = v
                else:
                    parsed_members[k] = pv
            if invalid_member_fields:
                p0_failures.append(
                    {
                        "gate": "invalid_parquet_receipt",
                        "file": rel,
                        "detail": (
                            f"Invalid conservation member count(s): {invalid_member_fields!r}"
                        ),
                    }
                )
            elif (
                len(parsed_members) != 3
                or (
                    parsed_members["archive_members_ingested"]
                    + parsed_members["archive_members_skipped"]
                )
                != parsed_members["archive_members_total"]
            ):
                p0_failures.append(
                    {
                        "gate": "receipt_member_conservation_mismatch",
                        "file": rel,
                        **raw_members,
                    }
                )

    em = extra_meta if isinstance(extra_meta, Mapping) else {}
    is_census_cd_pl = (
        str(receipt.get("adapter_id") or "") == "census_cd_pl_zip"
        or em.get("archive_kind") == "census_cd_pl_zip"
    )
    if is_census_cd_pl:
        cons = conservation if isinstance(conservation, Mapping) else {}
        skipped_raw = cons.get("archive_members_skipped")
        if skipped_raw is None:
            skipped_raw = em.get("archive_members_skipped")
        skipped_int = _parse_nonneg_int(skipped_raw) if skipped_raw is not None else 0
        if em.get("member_conservation_ok") is False or (
            skipped_int is not None and skipped_int > 0
        ):
            p0_failures.append(
                {
                    "gate": "census_member_conservation_failed",
                    "file": rel,
                    "member_conservation_ok": em.get("member_conservation_ok"),
                    "archive_members_total": (
                        cons.get("archive_members_total")
                        if cons.get("archive_members_total") is not None
                        else em.get("archive_members_total")
                    ),
                    "archive_members_ingested": (
                        cons.get("archive_members_ingested")
                        if cons.get("archive_members_ingested") is not None
                        else em.get("archive_members_ingested")
                    ),
                    "archive_members_skipped": skipped_raw,
                }
            )

    # Gate 2 fail-closed documented provenance completeness (public, private, derived & indexes).
    # Never exempt arbitrary `_*.parquet` filenames (e.g., `tabular/_helper.parquet`).
    is_cluster_index = _is_cluster_index_filename(rel)
    if _requires_documented_provenance_for_rel(rel):
        missing_prov: list[str] = []
        if require_documented_provenance:
            raw_source_urls = receipt.get("source_urls")
            clean_source_urls = (
                [u.strip() for u in raw_source_urls if isinstance(u, str) and u.strip()]
                if isinstance(raw_source_urls, list)
                else []
            )
            has_source_urls = bool(clean_source_urls)
            if not has_source_urls:
                missing_prov.append("source_urls")

            raw_sha_val = receipt.get("raw_sha256")
            raw_in_sha_val = receipt.get("raw_input_sha256")
            em_keys = em.get("source_r2_keys")
            em_single_key = em.get("source_r2_key")
            has_derived_from = any(
                _has_nonempty_derived_from(v)
                for v in (receipt.get("derived_from"), em.get("derived_from"))
            )
            has_cluster_catalog_ref = is_cluster_index and any(
                u.endswith("/manifests/schema_catalog.parquet")
                or u == "manifests/schema_catalog.parquet"
                for u in clean_source_urls
            )
            has_raw_lineage = (
                _has_nonempty_str_map(raw_sha_val)
                or (isinstance(raw_sha_val, str) and bool(raw_sha_val.strip()))
                or _has_nonempty_str_map(raw_in_sha_val)
                or (isinstance(raw_in_sha_val, str) and bool(raw_in_sha_val.strip()))
                or (isinstance(em_single_key, str) and bool(em_single_key.strip()))
                or (
                    isinstance(em_keys, (list, tuple))
                    and any(isinstance(k, str) and bool(k.strip()) for k in em_keys)
                )
                or has_derived_from
                or has_cluster_catalog_ref
                or _has_valid_promoted_enclave_sha256(receipt)
            )
            if not has_raw_lineage:
                missing_prov.append("raw_lineage")

            if str(receipt.get("receipt_version") or "").strip() == "silver_receipt.v2":
                if not str(receipt.get("adapter_id") or "").strip():
                    missing_prov.append("adapter_id")
                if not str(receipt.get("parser_version") or "").strip():
                    missing_prov.append("parser_version")

        remapped_from = str(
            em.get("remapped_from_r2_key") or receipt.get("remapped_from_r2_key") or ""
        ).strip()
        if remapped_from:
            remap_reason = str(receipt.get("remap_reason") or em.get("remap_reason") or "").strip()
            if not remap_reason:
                missing_prov.append("remap_reason")

        if missing_prov:
            p0_failures.append(
                {
                    "gate": "receipt_missing_documented_provenance",
                    "file": rel,
                    "missing": missing_prov,
                }
            )

    # Rule 5b: API exceededTransferLimit / exact row-cliff truncation audit.
    if bool(em.get("exceeded_transfer_limit")) and not em.get("source_gaps"):
        p1_warnings.append(
            {
                "gate": "receipt_unannotated_truncation_cliff",
                "file": rel,
                "row_count": num_rows,
                "reason": "exceeded_transfer_limit_without_source_gaps",
            }
        )
    elif (
        family in ("tabular", "excel", "geojson")
        and num_rows in _TRUNCATION_CLIFF_ROWS
        and not em.get("source_gaps")
        and not em.get("exceeded_transfer_limit")
    ):
        p1_warnings.append(
            {
                "gate": "receipt_unannotated_truncation_cliff",
                "file": rel,
                "row_count": num_rows,
                "reason": "exact_platform_row_cliff",
            }
        )
