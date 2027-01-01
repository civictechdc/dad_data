"""Check election results, cast vote records and geographic features in Silver files."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
import re
from typing import Any

import pandas as pd

from r2_silver_intake.cli._audit_context import (
    _CTRL_OR_REPL_RE,
    _GEOJSON_MAX_NULL_RATIO,
    _NEWLINE_RE,
    _PURE_INT_ID_RE,
    _US_STATE_TERR_ABBRS,
    ParquetInspectContext,
)
from r2_silver_intake.cli._audit_receipts import _verified_s1_remap_directive
from r2_silver_intake.cli.normalize_r2_silver import _infer_state_abbr
from r2_silver_intake.intake.adapters.cvr_canonical import CVR_CANONICAL_COLUMNS, is_cvr_meta_column
from r2_silver_intake.intake.adapters.enr import reconcile_vote_type_totals
from r2_silver_intake.intake.adapters.geojson import validate_state_bbox
from r2_silver_intake.intake.oracle import (
    check_geo_state_consistency,
)

_CVR_MIN_TOTAL_VOTES_FOR_UV_COLLAPSE = 20
_CVR_NUMERIC_SELECTION_P1_THRESHOLD = 0.05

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


def _check_enr_family(ctx: ParquetInspectContext) -> None:
    """Rule 3 / Rule 8 checks for ENR canonical outputs."""
    if ctx.family != "enr" or "votes" not in ctx.col_names:
        return
    df = pd.read_parquet(ctx.pq_path)
    neg_n = int((df["votes"] < 0).sum())
    if neg_n > 0:
        ctx.p0_failures.append({"gate": "negative_votes", "file": ctx.rel, "count": neg_n})
    if "vendor_total_votes" in df.columns:
        mismatches = reconcile_vote_type_totals(df)
        if mismatches:
            ctx.p0_failures.append(
                {
                    "gate": "enr_vote_conservation",
                    "file": ctx.rel,
                    "mismatch_count": len(mismatches),
                    "sample": mismatches[:3],
                }
            )
    if "choice_name" in df.columns:
        c_blank = df["choice_name"].fillna("").astype(str).str.strip().eq("")
        blank_n = int(c_blank.sum())
        if blank_n > 0:
            ctx.p0_failures.append(
                {"gate": "enr_blank_choice_name", "file": ctx.rel, "count": blank_n}
            )
    top = df.nlargest(min(3, len(df)), "votes")
    for _, tr in top.iterrows():
        ctx.slices["high_vote_outliers"].append(
            {
                "file": ctx.rel,
                "vendor": str(tr.get("vendor", "")),
                "contest": str(tr.get("contest_name", ""))[:80],
                "choice": str(tr.get("choice_name", ""))[:80],
                "votes": int(tr["votes"]),
            }
        )


_CVR_HEADER_PREC_TOKENS: frozenset[str] = frozenset(
    {"precinct", "precinct name", "precinctname", "precinctportion", "precinct portion"}
)
_CVR_HEADER_BTYPE_TOKENS: frozenset[str] = frozenset(
    {
        "ballot style",
        "ballot type",
        "ballotstyle",
        "ballottype",
        "counting group",
        "countinggroup",
    }
)
_CVR_HEADER_CONTEST_TOKENS: frozenset[str] = frozenset(
    {"contest", "contest name", "contest title", "contestname"}
)
_INVALID_RAW_KEY_SEG_RE = re.compile(r"(?:^|/)invalid_[^/]+", re.IGNORECASE)


def _check_cvr_family(ctx: ParquetInspectContext) -> None:
    """Rule 3 / Rule 6 checks for canonical CVR Parquets."""
    if ctx.family != "cvr_canonical":
        return
    bad_cols = sorted(set(ctx.col_names) & _FORBIDDEN_CVR_BALLOT_COLS)
    if bad_cols:
        ctx.p0_failures.append(
            {"gate": "cvr_ballot_level_column_leak", "file": ctx.rel, "cols": bad_cols}
        )
    if tuple(ctx.col_names) != CVR_CANONICAL_COLUMNS:
        ctx.p0_failures.append(
            {"gate": "cvr_schema_mismatch", "file": ctx.rel, "cols": ctx.col_names}
        )

    req_cvr = [
        c
        for c in (
            "votes",
            "is_undervote",
            "is_overvote",
            "source_trust",
            "reconciled_vs_official",
            "precinct_name",
            "ballot_type",
            "contest_name",
            "selection_name",
            "jurisdiction_name",
            "source_r2_key",
        )
        if c in ctx.col_names
    ]
    if not req_cvr:
        return

    neg_votes = 0
    bad_trust_rows = 0
    ones_rows = 0
    corrupt_rows = 0
    newline_contest_rows = 0
    numeric_id_rows = 0
    numeric_sel_rows = 0
    repeated_header_rows = 0
    repeated_header_votes = 0
    meta_contests: set[str] = set()
    cross_state_hits: list[dict[str, str]] = []
    seen_state_pairs: set[tuple[str, str]] = set()
    uv_totals_by_key: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    bin_totals_by_key: dict[str, list[int]] = defaultdict(lambda: [0, 0])

    for batch in ctx.pf.iter_batches(columns=req_cvr, batch_size=262_144):
        bdf = batch.to_pandas()
        if "votes" in bdf.columns:
            neg_votes += int((bdf["votes"] < 0).sum())
            ones_rows += int((bdf["votes"] == 1).sum())
        if {"votes", "is_undervote"}.issubset(bdf.columns):
            votes_ser = pd.to_numeric(bdf["votes"], errors="coerce").fillna(0).astype("int64")
            is_uv_flag = bdf["is_undervote"].fillna(False).astype(bool)
            is_ov_flag = (
                bdf["is_overvote"].fillna(False).astype(bool)
                if "is_overvote" in bdf.columns
                else pd.Series(False, index=bdf.index)
            )
            is_uv = is_uv_flag
            if "selection_name" in bdf.columns:
                sel_up = bdf["selection_name"].fillna("").astype(str).str.strip().str.upper()
                is_uv = is_uv | sel_up.eq("UNDERVOTE")
            rk_ser = (
                bdf["source_r2_key"].fillna("").astype(str)
                if "source_r2_key" in bdf.columns
                else pd.Series([ctx.rel] * len(bdf), index=bdf.index)
            )
            grp_df = pd.DataFrame(
                {"rk": rk_ser, "tot": votes_ser, "non_uv": votes_ser.where(~is_uv, 0)}
            )
            for rk_key, row_agg in (
                grp_df.groupby("rk", dropna=False)[["tot", "non_uv"]].sum().iterrows()
            ):
                entry = uv_totals_by_key[str(rk_key or ctx.rel)]
                entry[0] += int(row_agg["tot"])
                entry[1] += int(row_agg["non_uv"])
            if "selection_name" in bdf.columns:
                sel_strip = bdf["selection_name"].fillna("").astype(str).str.strip()
                is_non_uv_ov = ~is_uv_flag & ~is_ov_flag
                is_bin = is_non_uv_ov & sel_strip.isin(("0", "1"))
                bin_df = pd.DataFrame(
                    {
                        "rk": rk_ser,
                        "tot": votes_ser.where(is_non_uv_ov, 0),
                        "bin": votes_ser.where(is_bin, 0),
                    }
                )
                for rk_key, row_agg in (
                    bin_df.groupby("rk", dropna=False)[["tot", "bin"]].sum().iterrows()
                ):
                    b_entry = bin_totals_by_key[str(rk_key or ctx.rel)]
                    b_entry[0] += int(row_agg["tot"])
                    b_entry[1] += int(row_agg["bin"])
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
                remap_dir = _verified_s1_remap_directive(rk_s, ctx.receipt, ctx.overrides)
                remapped_state = (remap_dir.remap_state or "") if remap_dir is not None else ""
                mismatch = check_geo_state_consistency(
                    rk_s,
                    j_up,
                    valid_states=_US_STATE_TERR_ABBRS,
                    remapped_state=remapped_state,
                    overrides=ctx.overrides if remap_dir is not None else (),
                )
                if mismatch is not None:
                    cross_state_hits.append(mismatch)
        c_num_mask: pd.Series | None = None
        if "contest_name" in bdf.columns:
            c_raw = bdf["contest_name"].fillna("").astype(str)
            newline_contest_rows += int(c_raw.str.contains(_NEWLINE_RE, regex=True).sum())
            c_str = c_raw.str.strip()
            for cn in c_str[c_str != ""].unique():
                if is_cvr_meta_column(cn):
                    meta_contests.add(cn)
                if _CTRL_OR_REPL_RE.search(cn):
                    corrupt_rows += 1
            c_num_mask = c_str.str.match(_PURE_INT_ID_RE)
        if "selection_name" in bdf.columns:
            s_str = bdf["selection_name"].fillna("").astype(str).str.strip()
            corrupt_rows += int(s_str.str.contains(_CTRL_OR_REPL_RE, regex=True).sum())
            s_num_mask = s_str.str.match(_PURE_INT_ID_RE)
            numeric_sel_rows += int(s_num_mask.sum())
            c_num_mask = s_num_mask if c_num_mask is None else (c_num_mask | s_num_mask)
        if c_num_mask is not None:
            numeric_id_rows += int(c_num_mask.sum())
        hdr_mask = pd.Series(False, index=bdf.index)
        if {"precinct_name", "ballot_type"}.issubset(bdf.columns):
            p_low = bdf["precinct_name"].fillna("").astype(str).str.strip().str.lower()
            bt_low = bdf["ballot_type"].fillna("").astype(str).str.strip().str.lower()
            hdr_mask = hdr_mask | (
                p_low.isin(_CVR_HEADER_PREC_TOKENS) & bt_low.isin(_CVR_HEADER_BTYPE_TOKENS)
            )
        if "contest_name" in bdf.columns:
            cn_low = bdf["contest_name"].fillna("").astype(str).str.strip().str.lower()
            hdr_mask = hdr_mask | cn_low.isin(_CVR_HEADER_CONTEST_TOKENS)
        if bool(hdr_mask.any()):
            repeated_header_rows += int(hdr_mask.sum())
            if "votes" in bdf.columns:
                v_ser = pd.to_numeric(bdf["votes"], errors="coerce").fillna(0).astype("int64")
                repeated_header_votes += int(v_ser.loc[hdr_mask].sum())

    if neg_votes > 0:
        ctx.p0_failures.append({"gate": "cvr_negative_votes", "file": ctx.rel, "count": neg_votes})
    for rk_key, (tot_v, non_uv_v) in sorted(uv_totals_by_key.items()):
        if tot_v >= _CVR_MIN_TOTAL_VOTES_FOR_UV_COLLAPSE and non_uv_v == 0:
            ctx.p0_failures.append(
                {
                    "gate": "cvr_all_undervote_collapse",
                    "file": ctx.rel,
                    "source_r2_key": rk_key,
                    "total_votes": tot_v,
                }
            )
    for rk_key, (non_uv_ov_v, bin_v) in sorted(bin_totals_by_key.items()):
        if non_uv_ov_v >= 50 and bin_v >= max(50, int(non_uv_ov_v * 0.01)):
            ctx.p0_failures.append(
                {
                    "gate": "cvr_binary_selection_collapse",
                    "file": ctx.rel,
                    "source_r2_key": rk_key,
                    "total_votes": non_uv_ov_v,
                    "binary_selection_votes": bin_v,
                }
            )
    if bad_trust_rows > 0:
        ctx.p0_failures.append(
            {"gate": "cvr_mirror_marked_reconciled", "file": ctx.rel, "rows": bad_trust_rows}
        )
    if meta_contests:
        ctx.p0_failures.append(
            {
                "gate": "cvr_meta_contest_leak",
                "file": ctx.rel,
                "contests": sorted(meta_contests)[:10],
            }
        )
    if repeated_header_rows > 0:
        ctx.p0_failures.append(
            {
                "gate": "cvr_repeated_header_row_leak",
                "file": ctx.rel,
                "rows": repeated_header_rows,
                "votes": repeated_header_votes,
            }
        )
    if newline_contest_rows > 0:
        ctx.p0_failures.append(
            {
                "gate": "cvr_newline_in_contest_name",
                "file": ctx.rel,
                "rows": newline_contest_rows,
            }
        )
    if corrupt_rows > 0:
        ctx.p0_failures.append(
            {
                "gate": "cvr_binary_or_utf_corruption",
                "file": ctx.rel,
                "corrupt_hits": corrupt_rows,
            }
        )
    if cross_state_hits:
        ctx.p0_failures.append(
            {
                "gate": "cvr_cross_state_misattribution",
                "file": ctx.rel,
                "mismatches": cross_state_hits[:5],
            }
        )
    if ctx.num_rows > 0 and (
        (numeric_id_rows / ctx.num_rows) > 0.50
        or (numeric_sel_rows / ctx.num_rows) >= _CVR_NUMERIC_SELECTION_P1_THRESHOLD
    ):
        ctx.p1_warnings.append(
            {
                "gate": "cvr_numeric_id_names",
                "file": ctx.rel,
                "numeric_rows": numeric_id_rows,
                "numeric_selection_rows": numeric_sel_rows,
                "total_rows": ctx.num_rows,
                "ratio": round(numeric_id_rows / ctx.num_rows, 4),
                "selection_ratio": round(numeric_sel_rows / ctx.num_rows, 4),
            }
        )
    if ctx.num_rows >= 5000 and (ones_rows / ctx.num_rows) > 0.35:
        ctx.p1_warnings.append(
            {
                "gate": "cvr_high_votes_eq_1_ratio",
                "file": ctx.rel,
                "ones_rows": ones_rows,
                "total_rows": ctx.num_rows,
                "ratio": round(ones_rows / ctx.num_rows, 4),
            }
        )


def _check_geojson_family(ctx: ParquetInspectContext) -> None:
    """Rule 6 GeoJSON geometry validity, null ratio, and state bbox checks."""
    if ctx.family != "geojson":
        return
    if "coords_valid" in ctx.col_names:
        proj_cols = [
            c for c in ("coords_valid", "lon_min", "lat_min", "geometry_type") if c in ctx.col_names
        ]
        has_geom_cols = any(c in ctx.col_names for c in ("lon_min", "lat_min", "geometry_type"))
        invalid_nonempty_n = 0
        null_geom_n = 0
        for batch in ctx.pf.iter_batches(columns=proj_cols, batch_size=262_144):
            bdf = batch.to_pandas()
            is_valid = bdf["coords_valid"].fillna(False).astype(bool)
            if has_geom_cols:
                has_geom = pd.Series(False, index=bdf.index)
                if "lon_min" in bdf.columns:
                    has_geom = has_geom | bdf["lon_min"].notna()
                if "lat_min" in bdf.columns:
                    has_geom = has_geom | bdf["lat_min"].notna()
                if "geometry_type" in bdf.columns:
                    has_geom = has_geom | bdf["geometry_type"].fillna("").astype(
                        str
                    ).str.strip().ne("")
            else:
                has_geom = pd.Series(True, index=bdf.index)
            invalid_nonempty_n += int((has_geom & ~is_valid).sum())
            null_geom_n += int((~has_geom & ~is_valid).sum())
        if invalid_nonempty_n > 0:
            ctx.p0_failures.append(
                {
                    "gate": "geojson_invalid_coords",
                    "file": ctx.rel,
                    "invalid_rows": invalid_nonempty_n,
                    "total_rows": ctx.num_rows,
                }
            )
            ctx.slices["invalid_geojson_coords"].append(
                {
                    "file": ctx.rel,
                    "invalid_rows": invalid_nonempty_n,
                    "total_rows": ctx.num_rows,
                }
            )
        if (
            not ctx.allow_null_geom
            and null_geom_n > 0
            and (null_geom_n / ctx.num_rows) > _GEOJSON_MAX_NULL_RATIO
        ):
            ctx.p0_failures.append(
                {
                    "gate": "geojson_excessive_null_geometries",
                    "file": ctx.rel,
                    "null_geometry_rows": null_geom_n,
                    "total_rows": ctx.num_rows,
                    "ratio": round(null_geom_n / ctx.num_rows, 4),
                }
            )
        elif null_geom_n > 0:
            ctx.slices["invalid_geojson_coords"].append(
                {
                    "file": ctx.rel,
                    "null_geometry_rows": null_geom_n,
                    "total_rows": ctx.num_rows,
                }
            )

    if {"lon_min", "lat_min", "lon_max", "lat_max", "geometry_type"}.issubset(ctx.col_names):
        bbox_src_col = next(
            (c for c in ("source_r2_key", "_source_r2_key") if c in ctx.col_names), None
        )
        bbox_cols = ["lon_min", "lat_min", "lon_max", "lat_max", "geometry_type"]
        if bbox_src_col is not None:
            bbox_cols.append(bbox_src_col)
        bbox_df = pd.read_parquet(ctx.pq_path, columns=bbox_cols)
        if bbox_src_col is not None:
            for rk_val, sub_df in bbox_df.groupby(bbox_src_col, dropna=False):
                rk_s = "" if pd.isna(rk_val) else str(rk_val)
                remap_dir = _verified_s1_remap_directive(rk_s, ctx.receipt, ctx.overrides)
                state_abbr = (
                    remap_dir.remap_state.strip().upper()
                    if (remap_dir is not None and remap_dir.remap_state)
                    else _infer_state_abbr(rk_s)
                )
                bb_res = validate_state_bbox(sub_df, state_abbr=state_abbr)
                _record_bbox_result(ctx, rk_s, bb_res)
        else:
            bb_res = validate_state_bbox(bbox_df, state_abbr="")
            _record_bbox_result(ctx, "", bb_res)


def _record_bbox_result(ctx: ParquetInspectContext, rk_s: str, bb_res: Mapping[str, Any]) -> None:
    if not bb_res["valid"]:
        ctx.p0_failures.append(
            {
                "gate": "geojson_wrong_state_swap",
                "file": ctx.rel,
                "source_r2_key": rk_s,
                "state_abbr": bb_res["state_abbr"],
                "reason": bb_res["reason"],
                "in_state_rows": bb_res["in_state_rows"],
                "in_us_ratio": bb_res["in_us_ratio"],
            }
        )
        return
    if bb_res.get("multi_state_superset"):
        ctx.p1_warnings.append(
            {
                "gate": "geojson_multi_state_superset",
                "file": ctx.rel,
                "source_r2_key": rk_s,
                "state_abbr": bb_res["state_abbr"],
                "warning": bb_res["warning"],
                "distinct_states_hit": bb_res["distinct_states_hit"],
            }
        )
    if bb_res.get("out_of_us_rows", 0) > 0:
        ctx.p1_warnings.append(
            {
                "gate": "geojson_sparse_out_of_us_coords",
                "file": ctx.rel,
                "source_r2_key": rk_s,
                "out_of_us_rows": bb_res["out_of_us_rows"],
                "checked_rows": bb_res["checked_rows"],
                "sample_out_of_us": bb_res["sample_out_of_us"],
            }
        )
