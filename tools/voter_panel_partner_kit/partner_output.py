"""Validate aggregate columns and write Parquet, schema and receipt files offline."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from cross_snapshot_suppression import PartnerSnapshotInput
from partner_suppression import SuppressionPlan
from validation import (
    DEFAULT_MIN_CELL_K,
)

ODCS_API_VERSION: str = "v3.2.0"
ODCS_CONTRACT_VERSION: str = "1.0.0"
DDK_ARROW_EXACT_PROFILE: str = "urn:ddk:odcs:arrow-declaration:3"
DDK_ARROW_OBSERVER_PROFILE: str = "urn:ddk:metadata:arrow-odcs:3"

# ---------------------------------------------------------------------------
# Vendored Hardened PII Column Guard (mirrors companions/common.py)
# ---------------------------------------------------------------------------

_GLOBAL_PII_BLOCK_RE = re.compile(
    r"^contact\d*$|"
    r"(^|_)(ssn|social_?sec(?:urity)?|dob|date_?of_?birth|birth_?date|birth_?year|voter_?id|"
    r"sos_?voter|ncid|county_?voter_?id|drivers?_?lic(?:ense)?(?:_?num(?:ber)?)?\d*|"
    r"ip_?addr|user_?ip|remote_?addr|"
    r"lalvoterid|dwid|dw_?id|voter_?base_?id|t_?smart_?exact_?track|voter_?hmac|"
    r"voter_?reg(?:istration)?_?num(?:ber)?|"
    r"contact\d*_?(?:name|email|e_?mail|phone|tel(?:ephone)?|mobile|cell|fax|person|user|"
    r"addr(?:ess)?|info|num(?:ber)?)|"
    r"poc\d*_?(?:name|email|e_?mail|phone|tel(?:ephone)?|mobile|cell|fax|contact|person|user|"
    r"addr(?:ess)?|info|num(?:ber)?)|"
    r"editor\d*|creator\d*|last_?edited_?user\d*|last_?edit_?user\d*|edit_?user\d*|"
    r"created_?user\d*|create_?user\d*|"
    r"modified_?by\d*|updated_?by\d*|last_?edited_?by\d*|edited_?by\d*|created_?by\d*|"
    r"staff_?name\d*|clerk_?name\d*)($|_)",
    re.IGNORECASE,
)

_VOTER_AGG_PII_BLOCK_RE = re.compile(
    r"(^|_)(first_?name|last_?name|middle_?name|midl_?name|full_?name|voter_?name|"
    r"(?:street|res|mail(?:ing)?|home)_?addr(?:ess)?\d*|"
    r"(?:res|mail(?:ing)?|home)_?street(?:_?addr(?:ess)?)?\d*|"
    r"email|e_?mail|phone|telephone|mobile|cell)($|_)",
    re.IGNORECASE,
)

_CAMEL_ACRONYM_RE = re.compile(r"([A-Z]+)([A-Z][a-z])")
_CAMEL_LOWER_UPPER_RE = re.compile(r"([a-z0-9])([A-Z])")
_COL_SEP_NORM_RE = re.compile(r"[\s\-./]+")
_MULTI_UNDERSCORE_RE = re.compile(r"_+")


def normalize_pii_column_name(raw_col: Any) -> str:
    """Split camelCase/acronyms and normalize separators to lowercase snake_case."""
    text = str(raw_col).strip()
    text = _CAMEL_ACRONYM_RE.sub(r"\1_\2", text)
    text = _CAMEL_LOWER_UPPER_RE.sub(r"\1_\2", text)
    text = _COL_SEP_NORM_RE.sub("_", text).lower()
    return _MULTI_UNDERSCORE_RE.sub("_", text).strip("_")


def assert_voter_aggregate_pii_clean(
    column_names: Sequence[str],
    *,
    context: str = "table",
) -> None:
    """Fail closed if any output column name matches global or voter-aggregate PII patterns."""
    violations: list[str] = []
    for raw_col in column_names:
        col = str(raw_col).strip()
        norm = normalize_pii_column_name(col)
        if _GLOBAL_PII_BLOCK_RE.search(norm):
            violations.append(f"{col} (global PII block)")
            continue
        if _VOTER_AGG_PII_BLOCK_RE.search(norm):
            violations.append(f"{col} (voter_aggregate PII block)")
    if violations:
        raise ValueError(
            f"Zero-PII guard blocked {context} (voter_aggregate): {', '.join(violations)}"
        )


# ---------------------------------------------------------------------------
# Minimal ODCS v3.2.0 (urn:ddk:odcs:arrow-declaration:3) & Receipt Writers
# ---------------------------------------------------------------------------

_CONCEPT_DEFS: dict[str, dict[str, Any]] = {
    "State_Abbr": {
        "urn": "urn:ddk:geography:concept:state-abbr",
        "kind": "identifier",
        "description": (
            "Two-letter uppercase USPS/ANSI postal abbreviation for a U.S. state, District of "
            "Columbia, territory, or freely associated area, e.g. AL, CT, DC, PR."
        ),
        "pattern": r"^[A-Z]{2}$",
    },
    "county_fips_2022": {
        "urn": "urn:ddk:geography:concept:county-fips-2022",
        "kind": "identifier",
        "description": (
            "Five-digit zero-padded Census 2022+ vintage county, county-equivalent, or "
            "Connecticut Planning Region FIPS GEOID (STATE + COUNTY), e.g. 01001, 09110, 48201."
        ),
        "pattern": r"^[0-9]{5}$",
    },
    "voter_churn_rate": {
        "urn": "urn:ddk:eavs:concept:voter-churn-rate",
        "kind": "attribute",
        "description": "Longitudinal voter-roll transition or removal churn rate share.",
        "pattern": None,
    },
    "race_taxonomy_vintage": {
        "urn": "urn:ddk:eavs:concept:race-taxonomy-vintage",
        "kind": "attribute",
        "description": (
            "Controlled race and ethnicity taxonomy vintage "
            "(omb_1997, omb_2024_spd15, state_voter_file_legacy, bisg_2020_5cat)."
        ),
        "pattern": None,
    },
}


def arrow_type_to_odcs_minimal(pa_type: pa.DataType) -> dict[str, Any]:
    """Map core Arrow scalar types to exact ODCS v3.2.0 arrow-declaration:3 specs."""
    if pa.types.is_string(pa_type):
        return {"logicalType": "string", "physicalType": "Utf8"}
    if pa.types.is_int64(pa_type):
        return {
            "logicalType": "integer",
            "logicalTypeOptions": {"format": "i64"},
            "physicalType": "Int64",
        }
    if pa.types.is_float64(pa_type):
        return {
            "logicalType": "number",
            "logicalTypeOptions": {"format": "f64"},
            "physicalType": "Float64",
        }
    if pa.types.is_boolean(pa_type):
        return {"logicalType": "boolean", "physicalType": "Boolean"}
    raise ValueError(f"Unsupported Arrow type in Partner Kit ODCS emitter: {pa_type!r}")


def build_partner_odcs_contract(
    schema: pa.Schema,
    *,
    dataset_id: str,
    table_name: str,
    primary_key: Sequence[str],
    data_license: str,
    description: str,
    min_cell_k: int = DEFAULT_MIN_CELL_K,
) -> dict[str, Any]:
    """Build a standalone ODCS v3.2.0 DataContract under urn:ddk:odcs:arrow-declaration:3."""
    pk_pos = {k: idx + 1 for idx, k in enumerate(primary_key)}
    properties: list[dict[str, Any]] = []
    for fld in schema:
        prop: dict[str, Any] = {"name": fld.name}
        prop.update(arrow_type_to_odcs_minimal(fld.type))
        prop["required"] = not fld.nullable
        if fld.name in pk_pos:
            prop["primaryKey"] = True
            prop["primaryKeyPosition"] = pk_pos[fld.name]
        if fld.name in _CONCEPT_DEFS:
            cdef = _CONCEPT_DEFS[fld.name]
            if cdef["pattern"] and prop.get("physicalType") == "Utf8":
                opts = dict(prop.get("logicalTypeOptions") or {})
                opts["pattern"] = cdef["pattern"]
                prop["logicalTypeOptions"] = opts
            prop["customProperties"] = [
                {"vendor": "ddk", "property": "concept", "value": cdef["urn"]},
                {"vendor": "ddk", "property": "conceptKind", "value": cdef["kind"]},
                {
                    "vendor": "ddk",
                    "property": "conceptDescription",
                    "value": cdef["description"],
                },
            ]
        properties.append(prop)

    caveats = [
        f"Enforces k >= {min_cell_k} primary + complementary within-stratum and cross-table "
        "cell suppression; zero (0) is kept distinct from suppressed NULL + is_suppressed=true.",
        "Zero voter PII emitted; raw snapshot files never leave partner firewall.",
        "Utah MN2 privacy-tier guardrail excludes confidential/at-risk/protected voters.",
        f"Derived aggregate data license: {data_license} (independent of MIT code license).",
    ]

    return {
        "apiVersion": ODCS_API_VERSION,
        "kind": "DataContract",
        "id": f"urn:dad-data:odcs:{dataset_id}",
        "version": ODCS_CONTRACT_VERSION,
        "name": f"dad_data {table_name}",
        "status": "active",
        "domain": "dad_data",
        "dataProduct": "dad_data",
        "description": {
            "purpose": description,
            "usage": "Verify Parquet Arrow schema parity under urn:ddk:odcs:arrow-declaration:3.",
            "limitations": " ".join(caveats),
        },
        "tags": sorted(
            {
                "grain:voter_aggregate",
                "origin:third_party",
                "tier:C",
                "visibility:public",
                "partner_kit",
                f"license:{data_license}",
            }
        ),
        "customProperties": [
            {"vendor": "ddk", "property": "mappingProfile", "value": DDK_ARROW_EXACT_PROFILE},
            {"vendor": "ddk", "property": "observerProfile", "value": DDK_ARROW_OBSERVER_PROFILE},
            {"vendor": "eavs", "property": "origin", "value": "third_party"},
            {"vendor": "eavs", "property": "tier", "value": "C"},
            {"vendor": "eavs", "property": "entity_grain", "value": "voter_aggregate"},
            {"vendor": "eavs", "property": "pii_status", "value": "no_pii_aggregate"},
            {"vendor": "eavs", "property": "visibility", "value": "public"},
            {"vendor": "eavs", "property": "data_license", "value": data_license},
            {"vendor": "eavs", "property": "k_anonymity_threshold", "value": int(min_cell_k)},
            {"vendor": "eavs", "property": "caveats", "value": caveats},
        ],
        "schema": [
            {
                "id": table_name,
                "name": table_name,
                "physicalName": f"{table_name}.parquet",
                "logicalType": "object",
                "physicalType": "parquet",
                "description": description,
                "properties": properties,
                "customProperties": [
                    {"vendor": "ddk", "property": "rowIdentity", "value": list(primary_key)}
                ],
                "relationships": [
                    {
                        "id": f"{table_name}_to_dim_county_2022_county_fips_2022",
                        "type": "foreignKey",
                        "from": f"{table_name}.county_fips_2022",
                        "to": "dim_county_2022.county_fips_2022",
                        "customProperties": [
                            {"vendor": "ddk", "property": "match", "value": "equal"},
                            {"vendor": "ddk", "property": "cardinality", "value": "many_to_one"},
                            {
                                "vendor": "eavs",
                                "property": "description",
                                "value": (
                                    "County foreign key to single-PK dim_county_2022 "
                                    "(5-digit Census 2022 FIPS)."
                                ),
                            },
                        ],
                    }
                ],
            }
        ],
    }


def _file_sha256(path: Path, *, chunk_size: int = 1_048_576) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        while True:
            buf = fh.read(chunk_size)
            if not buf:
                break
            h.update(buf)
    return h.hexdigest()


def _write_text_atomic(text: str, dest: Path) -> Path:
    target = Path(dest)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = Path(fh.name)
            fh.write(text)
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, target)
        tmp_path = None
        return target
    except BaseException:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise


def _write_parquet_with_odcs_and_receipt(
    table: pa.Table,
    out_path: Path,
    *,
    dataset_id: str,
    table_name: str,
    primary_key: Sequence[str],
    description: str,
    data_license: str,
    min_cell_k: int,
    raw_sha256: Mapping[str, str],
    extra_meta: Mapping[str, Any],
) -> tuple[Path, Path, Path]:
    """Run PII guard, embed ODCS footer, write ZSTD-3 Parquet + `.odcs.json` + `.sha256.json`."""
    assert_voter_aggregate_pii_clean(table.schema.names, context=table_name)
    contract = build_partner_odcs_contract(
        table.schema,
        dataset_id=dataset_id,
        table_name=table_name,
        primary_key=primary_key,
        data_license=data_license,
        description=description,
        min_cell_k=min_cell_k,
    )
    contract_json = json.dumps(contract, indent=2, ensure_ascii=False) + "\n"
    existing_meta = dict(table.schema.metadata or {})
    existing_meta[b"ddk:mappingProfile"] = DDK_ARROW_EXACT_PROFILE.encode("utf-8")
    existing_meta[b"odcs:apiVersion"] = ODCS_API_VERSION.encode("utf-8")
    existing_meta[b"eavs:data_license"] = data_license.encode("utf-8")
    existing_meta[b"odcs:contract"] = json.dumps(
        contract, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    table_with_meta = table.replace_schema_metadata(existing_meta)

    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = Path(fh.name)
        pq.write_table(
            table_with_meta,
            tmp_path,
            compression="zstd",
            compression_level=3,
            row_group_size=max(table_with_meta.num_rows, 1),
        )
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, target)
        tmp_path = None
    except BaseException:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise

    odcs_path = target.with_suffix(".odcs.json")
    _write_text_atomic(contract_json, odcs_path)

    meta = pq.read_metadata(target)
    receipt: dict[str, Any] = {
        "artifact": target.name,
        "col_count": int(meta.num_columns),
        "entity_grain": "voter_aggregate",
        "extra_meta": {
            "data_license": data_license,
            "k_anonymity_threshold": int(min_cell_k),
            "odcs_profile": DDK_ARROW_EXACT_PROFILE,
            "protected_voter_filter_applied": True,
            **dict(extra_meta),
        },
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "parquet_sha256": _file_sha256(target),
        "raw_sha256": dict(raw_sha256),
        "row_count": int(meta.num_rows),
        "size_bytes": int(target.stat().st_size),
        "source_urls": ["partner://offline-local-voter-panel"],
        "tier": "C",
    }
    rec_path = target.with_name(f"{target.name}.sha256.json")
    _write_text_atomic(json.dumps(receipt, indent=2, sort_keys=True) + "\n", rec_path)
    return target, rec_path, odcs_path


@dataclass(frozen=True)
class PartnerExportResult:
    """Summary of generated zero-PII partner churn Parquets, receipts, and ODCS contracts."""

    output_dir: Path
    parquets: dict[str, Path]
    receipts: dict[str, Path]
    odcs_contracts: dict[str, Path]
    row_counts: dict[str, int]
    suppressed_counts: dict[str, int]
    race_table_emitted: bool
    data_license: str
    linkage_engine: str = "exact"
    effective_linkage_backend: str = "exact_voter_key"


def write_aggregates(
    snapshot: PartnerSnapshotInput,
    plan: SuppressionPlan,
    *,
    output_dir: str | Path,
    st: str,
    t0_date: str,
    min_cell_k: int,
    data_license: str,
    raw_hashes: Mapping[str, str],
    linkage_engine: str,
    effective_backend: str,
    linkage_receipt: dict[str, Any],
    race_taxonomy_vintage: str,
) -> PartnerExportResult:
    """Write only the counts used for planning, without reopening the input files."""
    t1_date = snapshot.snapshot_t1_date
    t1_counts = snapshot.t1_counts
    td_counts = snapshot.td_counts
    county_t0_totals = snapshot.county_t0_totals
    emit_race = "race" in td_counts
    out_root = Path(output_dir).resolve()
    out_root.mkdir(parents=True, exist_ok=True)

    parquets: dict[str, Path] = {}
    receipts: dict[str, Path] = {}
    odcs_contracts: dict[str, Path] = {}
    row_counts: dict[str, int] = {}
    suppressed_counts: dict[str, int] = {}

    def _safe_total(county: str) -> int | None:
        if county in plan.suppressed_county_t0_totals:
            return None
        tot = county_t0_totals.get(county, 0)
        return tot if tot >= min_cell_k else None

    def _safe_rate(cohort: str, cnt: int | None, tot: int | None) -> float | None:
        if cohort != "t0_panel" or cnt is None or tot is None or tot <= 0:
            return None
        return float(cnt) / float(tot)

    # --- Build & Write Table 1: county_status_transitions.parquet ---
    t1_schema = pa.schema(
        [
            pa.field("State_Abbr", pa.string(), nullable=False),
            pa.field("county_fips_2022", pa.string(), nullable=False),
            pa.field("snapshot_t0_date", pa.string(), nullable=False),
            pa.field("snapshot_t1_date", pa.string(), nullable=False),
            pa.field("cohort_group", pa.string(), nullable=False),
            pa.field("status_transition", pa.string(), nullable=False),
            pa.field("voter_count", pa.int64(), nullable=True),
            pa.field("is_suppressed", pa.bool_(), nullable=False),
            pa.field("suppression_role", pa.string(), nullable=False),
            pa.field("county_t0_total", pa.int64(), nullable=True),
            pa.field("voter_churn_rate", pa.float64(), nullable=True),
            pa.field("data_license", pa.string(), nullable=False),
        ]
    )
    t1_cols: dict[str, list[Any]] = {f.name: [] for f in t1_schema}
    for (county, cohort, trans), exact_cnt in sorted(t1_counts.items()):
        if cohort == "t0_panel" and county in plan.blackout_t0_counties:
            continue
        if cohort == "t1_entrants" and county in plan.blackout_t1_entrant_counties:
            continue
        role = plan.t1_roles.get((county, cohort, trans), "none")
        is_supp = role != "none"
        pub_role = "suppressed" if is_supp else "none"
        pub_cnt = None if is_supp else exact_cnt
        pub_tot = _safe_total(county)
        t1_cols["State_Abbr"].append(st)
        t1_cols["county_fips_2022"].append(county)
        t1_cols["snapshot_t0_date"].append(t0_date)
        t1_cols["snapshot_t1_date"].append(t1_date)
        t1_cols["cohort_group"].append(cohort)
        t1_cols["status_transition"].append(trans)
        t1_cols["voter_count"].append(pub_cnt)
        t1_cols["is_suppressed"].append(is_supp)
        t1_cols["suppression_role"].append(pub_role)
        t1_cols["county_t0_total"].append(pub_tot)
        t1_cols["voter_churn_rate"].append(_safe_rate(cohort, pub_cnt, pub_tot))
        t1_cols["data_license"].append(data_license)

    t1_table = pa.Table.from_arrays(
        [pa.array(t1_cols[f.name], type=f.type) for f in t1_schema],
        schema=t1_schema,
    )
    t1_supp_n = sum(1 for x in t1_cols["is_suppressed"] if x)
    t1_min_pub = min(
        (c for c in t1_cols["voter_count"] if c is not None and c > 0),
        default=None,
    )
    pq_p, rec_p, odcs_p = _write_parquet_with_odcs_and_receipt(
        t1_table,
        out_root / "county_status_transitions.parquet",
        dataset_id="voter_panel_county_status_transitions",
        table_name="county_status_transitions",
        primary_key=(
            "State_Abbr",
            "county_fips_2022",
            "snapshot_t0_date",
            "snapshot_t1_date",
            "cohort_group",
            "status_transition",
        ),
        description=(
            "Zero-PII county x status_transition longitudinal voter-roll churn aggregates "
            "with k >= 11 primary and complementary suppression."
        ),
        data_license=data_license,
        min_cell_k=min_cell_k,
        raw_sha256=raw_hashes,
        extra_meta={
            "effective_linkage_backend": effective_backend,
            "grain": "county_fips_2022 x status_transition",
            "linkage_engine": linkage_engine,
            "linkage_diagnostics": linkage_receipt,
            "min_unsuppressed_nonzero_cell": t1_min_pub,
            "suppressed_cell_count": t1_supp_n,
        },
    )
    parquets["county_status_transitions"] = pq_p
    receipts["county_status_transitions"] = rec_p
    odcs_contracts["county_status_transitions"] = odcs_p
    row_counts["county_status_transitions"] = t1_table.num_rows
    suppressed_counts["county_status_transitions"] = t1_supp_n

    # --- Build & Write 2D Tables: age, party, optional race ---
    dim_specs: list[tuple[str, str, str, str, str, bool]] = [
        (
            "age",
            "county_age_transitions",
            "voter_panel_county_age_transitions",
            "age_band_5yr",
            "Zero-PII county x age_band_5yr x status_transition voter-roll churn aggregates "
            "with k >= 11 primary and complementary suppression.",
            False,
        ),
        (
            "party",
            "county_party_transitions",
            "voter_panel_county_party_transitions",
            "party_bucket",
            "Zero-PII county x party_bucket x status_transition voter-roll churn aggregates "
            "with k >= 11 primary and complementary suppression.",
            False,
        ),
    ]
    if emit_race:
        dim_specs.append(
            (
                "race",
                "county_race_transitions",
                "voter_panel_county_race_transitions",
                "self_reported_race",
                "Zero-PII county x self_reported_race x status_transition voter-roll churn "
                "aggregates (self-reported race states only) with k >= 11 suppression.",
                True,
            )
        )

    for dim_key, tbl_name, ds_id, dim_col, desc, include_vintage in dim_specs:
        fields = [
            pa.field("State_Abbr", pa.string(), nullable=False),
            pa.field("county_fips_2022", pa.string(), nullable=False),
            pa.field("snapshot_t0_date", pa.string(), nullable=False),
            pa.field("snapshot_t1_date", pa.string(), nullable=False),
            pa.field("cohort_group", pa.string(), nullable=False),
            pa.field(dim_col, pa.string(), nullable=False),
        ]
        if include_vintage:
            fields.append(pa.field("race_taxonomy_vintage", pa.string(), nullable=False))
        fields.extend(
            [
                pa.field("status_transition", pa.string(), nullable=False),
                pa.field("voter_count", pa.int64(), nullable=True),
                pa.field("is_suppressed", pa.bool_(), nullable=False),
                pa.field("suppression_role", pa.string(), nullable=False),
                pa.field("county_t0_total", pa.int64(), nullable=True),
                pa.field("voter_churn_rate", pa.float64(), nullable=True),
                pa.field("data_license", pa.string(), nullable=False),
            ]
        )
        schema_d = pa.schema(fields)
        cols_d: dict[str, list[Any]] = {f.name: [] for f in schema_d}
        counts_d = td_counts[dim_key]
        roles_d = plan.td_roles[dim_key]
        for (county, cohort, dim_val, trans), exact_cnt in sorted(counts_d.items()):
            if cohort == "t0_panel" and county in plan.blackout_t0_counties:
                continue
            if cohort == "t1_entrants" and county in plan.blackout_t1_entrant_counties:
                continue
            role = roles_d.get((county, cohort, dim_val, trans), "none")
            is_supp = role != "none"
            pub_role = "suppressed" if is_supp else "none"
            pub_cnt = None if is_supp else exact_cnt
            pub_tot = _safe_total(county)
            cols_d["State_Abbr"].append(st)
            cols_d["county_fips_2022"].append(county)
            cols_d["snapshot_t0_date"].append(t0_date)
            cols_d["snapshot_t1_date"].append(t1_date)
            cols_d["cohort_group"].append(cohort)
            cols_d[dim_col].append(dim_val)
            if include_vintage:
                cols_d["race_taxonomy_vintage"].append(race_taxonomy_vintage)
            cols_d["status_transition"].append(trans)
            cols_d["voter_count"].append(pub_cnt)
            cols_d["is_suppressed"].append(is_supp)
            cols_d["suppression_role"].append(pub_role)
            cols_d["county_t0_total"].append(pub_tot)
            cols_d["voter_churn_rate"].append(_safe_rate(cohort, pub_cnt, pub_tot))
            cols_d["data_license"].append(data_license)

        tbl_d = pa.Table.from_arrays(
            [pa.array(cols_d[f.name], type=f.type) for f in schema_d],
            schema=schema_d,
        )
        supp_n = sum(1 for x in cols_d["is_suppressed"] if x)
        min_pub = min(
            (c for c in cols_d["voter_count"] if c is not None and c > 0),
            default=None,
        )
        pq_p, rec_p, odcs_p = _write_parquet_with_odcs_and_receipt(
            tbl_d,
            out_root / f"{tbl_name}.parquet",
            dataset_id=ds_id,
            table_name=tbl_name,
            primary_key=(
                "State_Abbr",
                "county_fips_2022",
                "snapshot_t0_date",
                "snapshot_t1_date",
                "cohort_group",
                dim_col,
                "status_transition",
            ),
            description=desc,
            data_license=data_license,
            min_cell_k=min_cell_k,
            raw_sha256=raw_hashes,
            extra_meta={
                "grain": f"county_fips_2022 x {dim_col} x status_transition",
                "linkage_diagnostics": linkage_receipt,
                "min_unsuppressed_nonzero_cell": min_pub,
                "suppressed_cell_count": supp_n,
            },
        )
        parquets[tbl_name] = pq_p
        receipts[tbl_name] = rec_p
        odcs_contracts[tbl_name] = odcs_p
        row_counts[tbl_name] = tbl_d.num_rows
        suppressed_counts[tbl_name] = supp_n

    return PartnerExportResult(
        output_dir=out_root,
        parquets=parquets,
        receipts=receipts,
        odcs_contracts=odcs_contracts,
        row_counts=row_counts,
        suppressed_counts=suppressed_counts,
        race_table_emitted=emit_race,
        data_license=data_license,
        linkage_engine=linkage_engine,
        effective_linkage_backend=effective_backend,
    )
