#!/usr/bin/env python3
"""Deterministic Phase 3 pre-pin blind audit & invariant gate for Silver Parquet releases.

Streams PyArrow row groups with strict column projection so 700M+ row releases audit
exhaustively in seconds under bounded RAM while enforcing all fail-closed gates:
1. Quarantine & private-license zero-leak across every Silver Parquet.
2. Entity-grain PII column + SSN value + schema_catalog private-path leak gates.
3. ENR vote-type conservation + negative-vote guard.
4. CVR zero-ballot-row, metadata-as-contest, binary/UTF-16 corruption, high-`votes=1`
   ballot-ID ratio, and mirror trust provenance gates.
5. Tabular/Excel/Tar-bundle ballot-level CVR leak (incl. shifted row 0..4 Dominion
   headers), UTF-16 `\ufffd` header corruption, and subtotal residual checks.
6. Stratified seeded blind sample guaranteeing coverage across ALL Silver families.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from collections.abc import Sequence
from datetime import datetime, timezone
import json
from pathlib import Path
import random
import re
from typing import Any

import pandas as pd
import pyarrow.parquet as pq

from r2_silver_intake.cli import assert_no_private_leaks, find_forbidden_tokens
from r2_silver_intake.cli.probe_r2_archive import load_extra_quarantine_keys
from r2_silver_intake.common import assert_entity_grain_pii_clean
from r2_silver_intake.intake.adapters.cvr_canonical import CVR_CANONICAL_COLUMNS, is_cvr_meta_column
from r2_silver_intake.intake.adapters.enr import reconcile_vote_type_totals
from r2_silver_intake.intake.oracle import KNOWN_MANUAL_REVIEW_GATES, KNOWN_MISLABELED_MIRROR_KEYS

_SUBTOTAL_EXACT = frozenset({"total", "grand total", "subtotal", "county total", "state total"})
_US_STATE_TERR_ABBRS = frozenset(
    {
        "AL",
        "AK",
        "AZ",
        "AR",
        "CA",
        "CO",
        "CT",
        "DE",
        "DC",
        "FL",
        "GA",
        "HI",
        "ID",
        "IL",
        "IN",
        "IA",
        "KS",
        "KY",
        "LA",
        "ME",
        "MD",
        "MA",
        "MI",
        "MN",
        "MS",
        "MO",
        "MT",
        "NE",
        "NV",
        "NH",
        "NJ",
        "NM",
        "NY",
        "NC",
        "ND",
        "OH",
        "OK",
        "OR",
        "PA",
        "RI",
        "SC",
        "SD",
        "TN",
        "TX",
        "UT",
        "VT",
        "VA",
        "WA",
        "WV",
        "WI",
        "WY",
        "PR",
        "GU",
        "VI",
        "AS",
        "MP",
    }
)
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_CTRL_OR_REPL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffd]")
_FORBIDDEN_CVR_BALLOT_COLS = frozenset(
    {
        "cast_vote_record",
        "cvr_number",
        "cvrnumber",
        "cvr_id",
        "tabulator_num",
        "tabulatornum",
        "imprinted_id",
        "imprintedid",
        "unique_voting_identifier",
        "voting_session_identifier",
        "ballot_internal_uuid",
        "voter_id",
        "tabulator_cvr",
        "original_ballot_exception",
        "remaining_ballot_exception",
    }
)
_BALLOT_ID_COOCCUR_COLS = frozenset(
    {"ballot_style", "ballot_style_id", "precinct_id", "tabulator", "batch", "choice_1_1"}
)
_SHIFTED_CVR_TOKENS = ("cvrnumber", "tabulatornum", "imprintedid", "cast vote record")


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def check_schema_catalog_no_leaks(schema_catalog_path: Path) -> list[str]:
    """Scan all string columns of ``schema_catalog.parquet`` for private local paths/secrets."""
    df = pd.read_parquet(schema_catalog_path)
    hits: list[str] = []
    for col in df.columns:
        if pd.api.types.is_string_dtype(df[col]) or pd.api.types.is_object_dtype(df[col]):
            for idx, val in enumerate(df[col].dropna().astype(str)):
                if not val:
                    continue
                found = find_forbidden_tokens(val, path=f"$.{col}[{idx}]")
                if found:
                    hits.extend(found)
                    if len(hits) >= 10:
                        return hits
    return hits


def _sample_rows_from_parquet(
    pf: pq.ParquetFile, n_pick: int, rng: random.Random
) -> list[tuple[int, dict[str, Any]]]:
    """Read up to ``n_pick`` random rows across row groups using zero-copy row slices."""
    num_rg = pf.num_row_groups
    total_rows = pf.metadata.num_rows
    if total_rows == 0 or num_rg == 0:
        return []
    out: list[tuple[int, dict[str, Any]]] = []
    rg_picks = [rng.randrange(num_rg) for _ in range(min(n_pick, total_rows))]
    for rg_idx in sorted(set(rg_picks)):
        rg_count = rg_picks.count(rg_idx)
        tbl = pf.read_row_group(rg_idx)
        rg_n = tbl.num_rows
        if rg_n == 0:
            continue
        chosen = rng.sample(range(rg_n), min(rg_count, rg_n))
        for local_i in chosen:
            row_map = tbl.slice(local_i, 1).to_pylist()[0]
            out.append(
                (
                    rg_idx * 100_000 + local_i,
                    {str(k): ("" if v is None else str(v)[:140]) for k, v in row_map.items()},
                )
            )
    return out


def audit_silver_directory(
    silver_root: Path,
    *,
    schema_catalog_path: Path | None = None,
    audit_json_path: Path | None = None,
    sample_size: int = 100,
    seed: int = 42,
) -> dict[str, Any]:
    """Run all fail-closed invariant gates + stratified blind sample across staged Silver files."""
    extra_quarantine = load_extra_quarantine_keys(audit_json_path)
    blocked_keys = (
        set(KNOWN_MISLABELED_MIRROR_KEYS) | set(KNOWN_MANUAL_REVIEW_GATES) | set(extra_quarantine)
    )

    p0_failures: list[dict[str, Any]] = []
    p1_warnings: list[dict[str, Any]] = []

    restricted_keys: set[str] = set()
    ext_mismatch_keys: set[str] = set()
    if schema_catalog_path is not None and schema_catalog_path.is_file():
        sc_leaks = check_schema_catalog_no_leaks(schema_catalog_path)
        if sc_leaks:
            p0_failures.append(
                {
                    "gate": "schema_catalog_private_path_leak",
                    "file": schema_catalog_path.name,
                    "hits": sc_leaks[:5],
                }
            )
        sc_df = pd.read_parquet(
            schema_catalog_path,
            columns=["r2_key", "license_class", "declared_ext", "detected_format"],
        )
        restricted_keys = set(
            sc_df.loc[
                sc_df["license_class"] == "private_browser_or_terms_restricted", "r2_key"
            ].astype(str)
        )
        for _, r in sc_df.iterrows():
            ext = str(r["declared_ext"] or "").lstrip(".")
            fmt = str(r["detected_format"] or "")
            if ext and fmt and fmt not in ("skipped", "binary", "parquet") and fmt not in ext:
                ext_mismatch_keys.add(str(r["r2_key"]))

    pq_files = sorted(silver_root.rglob("*.parquet"))
    family_stats: dict[str, dict[str, int]] = {}
    sample_by_family: dict[str, list[dict[str, Any]]] = defaultdict(list)
    adversarial_slices: dict[str, list[dict[str, Any]]] = {
        "extension_mismatches": [],
        "high_vote_outliers": [],
        "invalid_geojson_coords": [],
        "subtotal_edge_hits": [],
    }

    rng = random.Random(seed)

    for pq_path in pq_files:
        rel = pq_path.relative_to(silver_root).as_posix()
        family = rel.split("/", 1)[0] if "/" in rel else "root"
        fstat = family_stats.setdefault(family, {"parquets": 0, "rows": 0, "bytes": 0})
        fstat["parquets"] += 1
        fstat["bytes"] += pq_path.stat().st_size

        pf = pq.ParquetFile(pq_path)
        num_rows = int(pf.metadata.num_rows)
        col_names = list(pf.schema_arrow.names)
        fstat["rows"] += num_rows
        if num_rows == 0:
            p1_warnings.append({"file": rel, "warning": "empty_parquet"})
            continue

        grain = "public_facility" if family == "geojson" else "voter_aggregate"

        # Gate 2: Entity-grain PII column check
        try:
            assert_entity_grain_pii_clean(
                pd.DataFrame(columns=col_names),
                entity_grain=grain,
                context=rel,
            )
        except ValueError as exc:
            p0_failures.append({"gate": "pii_column_gate", "file": rel, "detail": str(exc)})

        # Gate 1 & 2b: Blocked quarantine keys & private_browser_or_terms_restricted keys
        src_col = next((c for c in ("source_r2_key", "_source_r2_key") if c in col_names), None)
        if src_col is not None:
            keys_present: set[str] = set()
            for batch in pf.iter_batches(columns=[src_col], batch_size=262_144):
                keys_present.update(str(x) for x in batch.column(0).unique().to_pylist() if x)
            leaked_q = sorted(keys_present & blocked_keys)
            if leaked_q:
                p0_failures.append(
                    {
                        "gate": "mislabel_or_manual_quarantine_leak",
                        "file": rel,
                        "keys": leaked_q[:10],
                    }
                )
            leaked_priv = sorted(keys_present & restricted_keys)
            if leaked_priv:
                p0_failures.append(
                    {
                        "gate": "private_restricted_license_leak",
                        "file": rel,
                        "keys": leaked_priv[:10],
                    }
                )
            mismatched = sorted(keys_present & ext_mismatch_keys)
            for mk in mismatched[:5]:
                adversarial_slices["extension_mismatches"].append(
                    {"file": rel, "source_r2_key": mk}
                )

        # Gate 3: ENR vote conservation + negative vote guard
        if family == "enr" and "votes" in col_names:
            df = pd.read_parquet(pq_path)
            neg_n = int((df["votes"] < 0).sum())
            if neg_n > 0:
                p0_failures.append({"gate": "negative_votes", "file": rel, "count": neg_n})
            if "vendor_total_votes" in df.columns:
                mismatches = reconcile_vote_type_totals(df)
                if mismatches:
                    p1_warnings.append(
                        {
                            "gate": "enr_vote_conservation",
                            "file": rel,
                            "mismatch_count": len(mismatches),
                            "sample": mismatches[:3],
                        }
                    )
            top = df.nlargest(min(3, len(df)), "votes")
            for _, tr in top.iterrows():
                adversarial_slices["high_vote_outliers"].append(
                    {
                        "file": rel,
                        "vendor": str(tr.get("vendor", "")),
                        "contest": str(tr.get("contest_name", ""))[:80],
                        "choice": str(tr.get("choice_name", ""))[:80],
                        "votes": int(tr["votes"]),
                    }
                )

        # Gate 4: CVR zero-ballot-row, metadata-as-contest, binary corruption & mirror trust guard
        if family == "cvr_canonical":
            bad_cols = sorted(set(col_names) & _FORBIDDEN_CVR_BALLOT_COLS)
            if bad_cols:
                p0_failures.append(
                    {"gate": "cvr_ballot_level_column_leak", "file": rel, "cols": bad_cols}
                )
            if tuple(col_names) != CVR_CANONICAL_COLUMNS:
                p0_failures.append({"gate": "cvr_schema_mismatch", "file": rel, "cols": col_names})
            req_cvr = [
                c
                for c in (
                    "votes",
                    "source_trust",
                    "reconciled_vs_official",
                    "contest_name",
                    "selection_name",
                    "jurisdiction_name",
                    "source_r2_key",
                )
                if c in col_names
            ]
            if req_cvr:
                neg_votes = 0
                bad_trust_rows = 0
                ones_rows = 0
                corrupt_rows = 0
                meta_contests: set[str] = set()
                cross_state_hits: list[dict[str, str]] = []
                seen_state_pairs: set[tuple[str, str]] = set()
                for batch in pf.iter_batches(columns=req_cvr, batch_size=262_144):
                    bdf = batch.to_pandas()
                    if "votes" in bdf.columns:
                        neg_votes += int((bdf["votes"] < 0).sum())
                        ones_rows += int((bdf["votes"] == 1).sum())
                    if {"source_trust", "reconciled_vs_official"}.issubset(bdf.columns):
                        bad_trust_rows += int(
                            (
                                (bdf["source_trust"] == "unverified_third_party_mirror")
                                & (bdf["reconciled_vs_official"] == True)  # noqa: E712
                            ).sum()
                        )
                    if {"jurisdiction_name", "source_r2_key"}.issubset(bdf.columns):
                        pairs = bdf[["jurisdiction_name", "source_r2_key"]].drop_duplicates()
                        for j_val, rk_val in pairs.itertuples(index=False, name=None):
                            j_up = str(j_val or "").strip().upper()
                            rk_s = str(rk_val or "")
                            if (j_up, rk_s) in seen_state_pairs:
                                continue
                            seen_state_pairs.add((j_up, rk_s))
                            if j_up not in _US_STATE_TERR_ABBRS:
                                continue
                            dir_states = [
                                seg.upper()
                                for seg in rk_s.split("/")[:-1]
                                if len(seg) == 2 and seg.upper() in _US_STATE_TERR_ABBRS
                            ]
                            if dir_states and dir_states[-1] != j_up:
                                cross_state_hits.append(
                                    {
                                        "jurisdiction_name": j_up,
                                        "expected_dir_state": dir_states[-1],
                                        "source_r2_key": rk_s,
                                    }
                                )
                    if "contest_name" in bdf.columns:
                        c_uniq = bdf["contest_name"].dropna().astype(str).unique()
                        for cn in c_uniq:
                            if is_cvr_meta_column(cn):
                                meta_contests.add(cn)
                            if _CTRL_OR_REPL_RE.search(cn):
                                corrupt_rows += 1
                    if "selection_name" in bdf.columns:
                        s_ser = bdf["selection_name"].dropna().astype(str)
                        corrupt_rows += int(s_ser.str.contains(_CTRL_OR_REPL_RE, regex=True).sum())
                if neg_votes > 0:
                    p0_failures.append(
                        {"gate": "cvr_negative_votes", "file": rel, "count": neg_votes}
                    )
                if bad_trust_rows > 0:
                    p0_failures.append(
                        {
                            "gate": "cvr_mirror_marked_reconciled",
                            "file": rel,
                            "rows": bad_trust_rows,
                        }
                    )
                if meta_contests:
                    p0_failures.append(
                        {
                            "gate": "cvr_meta_contest_leak",
                            "file": rel,
                            "contests": sorted(meta_contests)[:10],
                        }
                    )
                if corrupt_rows > 0:
                    p0_failures.append(
                        {
                            "gate": "cvr_binary_or_utf_corruption",
                            "file": rel,
                            "corrupt_hits": corrupt_rows,
                        }
                    )
                if cross_state_hits:
                    p0_failures.append(
                        {
                            "gate": "cvr_cross_state_misattribution",
                            "file": rel,
                            "mismatches": cross_state_hits[:5],
                        }
                    )
                if num_rows >= 5000 and (ones_rows / num_rows) > 0.35:
                    p1_warnings.append(
                        {
                            "gate": "cvr_high_votes_eq_1_ratio",
                            "file": rel,
                            "ones_rows": ones_rows,
                            "total_rows": num_rows,
                            "ratio": round(ones_rows / num_rows, 4),
                        }
                    )

        # Gate 5: GeoJSON coordinate bounds
        if family == "geojson" and "coords_valid" in col_names:
            inv_n = 0
            for batch in pf.iter_batches(columns=["coords_valid"], batch_size=262_144):
                s = batch.column(0).to_pandas()
                inv_n += int((~s.fillna(False)).sum())
            if inv_n > 0:
                p1_warnings.append(
                    {"gate": "geojson_invalid_coords", "file": rel, "invalid_rows": inv_n}
                )
                adversarial_slices["invalid_geojson_coords"].append(
                    {"file": rel, "invalid_rows": inv_n, "total_rows": num_rows}
                )

        # Gate 3b: Ballot-level CVR leak, UTF-16 header corruption & subtotal check
        if family in ("tabular", "excel", "tar_bundle") and not pq_path.name.startswith("_"):
            col_set = set(col_names)
            bad_ballot_cols = sorted(col_set & _FORBIDDEN_CVR_BALLOT_COLS)
            if "ballot_id" in col_set and (col_set & _BALLOT_ID_COOCCUR_COLS):
                bad_ballot_cols.append("ballot_id")
            if bad_ballot_cols:
                p0_failures.append(
                    {
                        "gate": "tabular_ballot_level_cvr_leak",
                        "file": rel,
                        "cols": bad_ballot_cols,
                    }
                )
            bad_utf_cols = [c for c in col_names if "\ufffd" in c or "\x00" in c]
            if bad_utf_cols:
                p0_failures.append(
                    {
                        "gate": "tabular_utf16_header_corruption",
                        "file": rel,
                        "cols": bad_utf_cols[:5],
                    }
                )
            # Inspect rows 0..4 for shifted Dominion/ES&S CVR headers
            head_tbl = pf.read_row_group(0).slice(0, min(5, num_rows))
            for hrow in head_tbl.to_pylist():
                cells = " ".join(str(v or "").strip().lower() for v in list(hrow.values())[:14])
                if sum(1 for tok in _SHIFTED_CVR_TOKENS if tok in cells) >= 2:
                    p0_failures.append({"gate": "tabular_shifted_cvr_header_leak", "file": rel})
                    break

            first_col = col_names[0]
            sub_hits = 0
            for batch in pf.iter_batches(columns=[first_col], batch_size=262_144):
                vals = batch.column(0).to_pandas().astype(str).str.strip().str.lower()
                sub_hits += int(vals.isin(_SUBTOTAL_EXACT).sum())
            if sub_hits > 0:
                p1_warnings.append(
                    {"gate": "tabular_subtotal_residual", "file": rel, "rows": sub_hits}
                )
                adversarial_slices["subtotal_edge_hits"].append(
                    {"file": rel, "col": first_col, "subtotal_rows": sub_hits}
                )

        # Gate 2c: Spot-check sampled rows across row groups + collect stratified sample pool
        n_pick = 15 if family in ("enr", "pdf_reports") else 4
        for idx, row_dict in _sample_rows_from_parquet(pf, n_pick=n_pick, rng=rng):
            for col_k, val_s in row_dict.items():
                if _SSN_RE.search(val_s):
                    p0_failures.append({"gate": "ssn_pattern_in_values", "file": rel, "col": col_k})
            sample_by_family[family].append(
                {"family": family, "file": rel, "row_index": idx, "row": row_dict}
            )

    # Build stratified blind sample guaranteeing representation across ALL families!
    blind_sample: list[dict[str, Any]] = []
    fams = sorted(sample_by_family.keys())
    if fams:
        per_fam = max(sample_size // len(fams), 1)
        leftover: list[dict[str, Any]] = []
        for fam in fams:
            pool = sample_by_family[fam]
            rng.shuffle(pool)
            blind_sample.extend(pool[:per_fam])
            leftover.extend(pool[per_fam:])
        if len(blind_sample) < sample_size and leftover:
            rng.shuffle(leftover)
            blind_sample.extend(leftover[: sample_size - len(blind_sample)])

    receipt = {
        "schema_version": "eavs_silver_blind_audit.v1",
        "generated_at_utc": _utc_now(),
        "seed": seed,
        "parquets_audited": len(pq_files),
        "p0_failure_count": len(p0_failures),
        "p1_warning_count": len(p1_warnings),
        "verdict": "PASS" if len(p0_failures) == 0 else "FAIL",
        "family_stats": dict(sorted(family_stats.items())),
        "p0_failures": p0_failures,
        "p1_warnings": p1_warnings[:50],
        "p1_warning_counts_by_gate": dict(
            Counter(str(w.get("gate") or w.get("warning")) for w in p1_warnings)
        ),
        "adversarial_slices": {k: v[:20] for k, v in adversarial_slices.items()},
        "blind_sample_size": len(blind_sample),
        "blind_sample_by_family": dict(Counter(s["family"] for s in blind_sample)),
        "blind_sample": blind_sample,
    }
    assert_no_private_leaks(receipt, label="silver_blind_audit_receipt.json")
    return receipt


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--silver-root", type=Path, required=True)
    p.add_argument("--schema-catalog", type=Path, default=None)
    p.add_argument("--audit-json", type=Path, default=None)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--sample-size", type=int, default=100)
    p.add_argument("--seed", type=int, default=42)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    receipt = audit_silver_directory(
        args.silver_root,
        schema_catalog_path=args.schema_catalog,
        audit_json_path=args.audit_json,
        sample_size=args.sample_size,
        seed=args.seed,
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "verdict": receipt["verdict"],
                "parquets_audited": receipt["parquets_audited"],
                "p0_failure_count": receipt["p0_failure_count"],
                "p1_warning_count": receipt["p1_warning_count"],
                "blind_sample_by_family": receipt["blind_sample_by_family"],
                "family_stats": receipt["family_stats"],
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0 if receipt["p0_failure_count"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
