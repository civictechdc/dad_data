"""Pre-normalized Parquet index and disclosure tests."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from h1_fixtures import _df_to_parquet_bytes, _MockR2Client, _write_schema_catalog
import pandas as pd
import pytest

from r2_silver_intake.cli import (
    DEFAULT_RAW_BUCKET,
    assert_no_private_leaks,
)
from r2_silver_intake.cli.audit_silver_outputs import (
    _contains_silver_private,
)
from r2_silver_intake.cli.promote_h1_ring0 import (
    PRE_NORMALIZED_SCHEMA_VERSION,
    index_pre_normalized_parquets,
)
from r2_silver_intake.cli.promote_h1_ring0 import main as promote_main


def test_index_pre_normalized_local_reuse_pii_and_k11_disclosure_gates(tmp_path: Path) -> None:
    """Verify local corpora reuse, hard-block path rejection, PII blocking, and k>=11 gates."""
    client = _MockR2Client()
    corpora_root = tmp_path / "corpora"

    # 1. Local pre-normalized clean Parquet under corpora_root/eavs_big_harvests/ -> reused offline!
    local_rk = "companions-cache/eavs_big_harvests/w5/eavs_2024_clean_summary.parquet"
    local_pq = corpora_root / "eavs_big_harvests" / "w5" / "eavs_2024_clean_summary.parquet"
    local_pq.parent.mkdir(parents=True, exist_ok=True)
    local_df = pd.DataFrame({"county": ["Wake", "Durham"], "turnout_count": [500, 350]})
    local_pq.write_bytes(_df_to_parquet_bytes(local_df))
    local_sha = hashlib.sha256(local_pq.read_bytes()).hexdigest()
    local_sz = local_pq.stat().st_size
    Path(str(local_pq) + ".sha256.json").write_text(
        json.dumps(
            {
                "artifact": local_pq.name,
                "source_urls": ["https://eac.gov/eavs/2024.csv"],
                "raw_sha256": {"raw/core-and-tier-a/eavs_2024.csv": "1" * 64},
                "adapter_id": "eavs_companion",
                "parser_version": "eavs@2.0.0",
                "entity_grain": "voter_aggregate",
            }
        ),
        encoding="utf-8",
    )

    # 2. Hard-blocked non-aggregate NY Socrata filers -> excluded without download.
    ny_filers_rk = "companions-cache/eavs_big_harvests/w5/ny_socrata_filers_1974_2026.parquet"

    # 3. Hard-blocked voter_roll aggregate exception WITH k>=11 & zero PII -> ADMITTED via lineage!
    nc_ok_rk = (
        "companions-cache/eavs_big_harvests/w5/nc_voter_roll_county_demo_agg_public_k11.parquet"
    )
    nc_ok_bytes = _df_to_parquet_bytes(
        pd.DataFrame(
            {
                "county": ["Wake", "Mecklenburg", "Durham"],
                "year": [2024, 2024, 2024],
                "voter_count": [15, 0, 11],
                "share_rate": [0.04, 0.0, 0.02],
            }
        )
    )
    nc_ok_sha, _, nc_ok_sz = client.put_raw(nc_ok_rk, nc_ok_bytes)

    # 3b. Clean companions-cache Parquet with NO sibling receipt AND NO lineage -> FAIL CLOSED!
    undoc_rk = "companions-cache/eavs_big_harvests/w5/undocumented_orphan.parquet"
    undoc_bytes = _df_to_parquet_bytes(pd.DataFrame({"county": ["Wake"], "votes": [90]}))
    undoc_sha, _, undoc_sz = client.put_raw(undoc_rk, undoc_bytes)

    # 4. Hard-blocked cure aggregate exception WITH small cell (count=4 < 11) -> EXCLUDED!
    nv_small_rk = (
        "companions-cache/eavs_big_harvests/w5/nv_washoe_daily_mail_cure_agg_public_k11.parquet"
    )
    nv_small_bytes = _df_to_parquet_bytes(
        pd.DataFrame({"cure_date": ["2024-11-01", "2024-11-02"], "cured_ballots": [18, 4]})
    )
    nv_small_sha, _, nv_small_sz = client.put_raw(nv_small_rk, nv_small_bytes)

    # 5. Aggregate exception with PII column (first_name) -> EXCLUDED!
    nc_pii_rk = "companions-cache/eavs_big_harvests/w5/nc_voter_roll_bad_agg.parquet"
    nc_pii_bytes = _df_to_parquet_bytes(
        pd.DataFrame({"county": ["Wake"], "first_name": ["Jane"], "voter_count": [25]})
    )
    nc_pii_sha, _, nc_pii_sz = client.put_raw(nc_pii_rk, nc_pii_bytes)

    # 6. sentinel_voter_churn_k11 with small cell (7 < 11) -> EXCLUDED; clean churn -> ADMITTED!
    churn_bad_rk = "companions-cache/eavs_big_harvests/w5/sentinel_voter_churn_k11.parquet"
    churn_bad_bytes = _df_to_parquet_bytes(
        pd.DataFrame({"county": ["King"], "year": [2024], "churn_count": [7]})
    )
    churn_bad_sha, _, churn_bad_sz = client.put_raw(churn_bad_rk, churn_bad_bytes)

    # 7. Clean non-k11 raw/fetched-tier-bc Parquet -> ADMITTED!
    raw_ok_rk = "raw/fetched-tier-bc/tx/county_turnout_2024.parquet"
    raw_ok_bytes = _df_to_parquet_bytes(
        pd.DataFrame({"county": ["Travis", "Bexar"], "ballots_cast": [5, 100]})
    )
    raw_ok_sha, _, raw_ok_sz = client.put_raw(raw_ok_rk, raw_ok_bytes)

    # 8. Clean path with SSN value in string column -> EXCLUDED!
    ssn_ok_rk = "raw/fetched-tier-bc/tx/notes_table.parquet"
    ssn_ok_bytes = _df_to_parquet_bytes(
        pd.DataFrame({"county": ["Travis"], "note": ["id 999-88-7777"]})
    )
    ssn_ok_sha, _, ssn_ok_sz = client.put_raw(ssn_ok_rk, ssn_ok_bytes)

    sc_path = _write_schema_catalog(
        tmp_path / "schema_catalog.parquet",
        [
            {"r2_key": "raw/core-and-tier-a/eavs_2024.csv"},
            {"r2_key": "raw/fetched-tier-bc/nc_sbe/ncvoter_statewide.zip"},
            {
                "r2_key": local_rk,
                "route": "skip_already_parquet",
                "source_group": "w5",
                "stored_bytes": local_sz,
                "sha256": local_sha,
            },
            {
                "r2_key": ny_filers_rk,
                "route": "skip_already_parquet",
                "source_group": "w5",
                "stored_bytes": 5000,
                "sha256": "9" * 64,
            },
            {
                "r2_key": nc_ok_rk,
                "route": "skip_already_parquet",
                "source_group": "w5",
                "source_slug": "nc_demo_agg",
                "license_class": "public_domain_state",
                "source_trust": "official_or_primary",
                "stored_bytes": nc_ok_sz,
                "sha256": nc_ok_sha,
            },
            {
                "r2_key": undoc_rk,
                "route": "skip_already_parquet",
                "source_group": "w5",
                "stored_bytes": undoc_sz,
                "sha256": undoc_sha,
            },
            {
                "r2_key": nv_small_rk,
                "route": "skip_already_parquet",
                "source_group": "w5",
                "stored_bytes": nv_small_sz,
                "sha256": nv_small_sha,
            },
            {
                "r2_key": nc_pii_rk,
                "route": "skip_already_parquet",
                "source_group": "w5",
                "stored_bytes": nc_pii_sz,
                "sha256": nc_pii_sha,
            },
            {
                "r2_key": churn_bad_rk,
                "route": "skip_already_parquet",
                "source_group": "w5",
                "stored_bytes": churn_bad_sz,
                "sha256": churn_bad_sha,
            },
            {
                "r2_key": raw_ok_rk,
                "route": "skip_already_parquet",
                "source_group": "tx",
                "stored_bytes": raw_ok_sz,
                "sha256": raw_ok_sha,
            },
            {
                "r2_key": ssn_ok_rk,
                "route": "skip_already_parquet",
                "source_group": "tx",
                "stored_bytes": ssn_ok_sz,
                "sha256": ssn_ok_sha,
            },
            # Non-matching route must be ignored.
            {"r2_key": "raw/other/file.csv", "route": "tabular", "source_group": "other"},
        ],
    )

    lineage_path = tmp_path / "parquet_to_raw_lineage.v1.json"
    lineage_path.write_text(
        json.dumps(
            {
                "schema_version": "parquet_to_raw_lineage.v1",
                "datasets": {
                    "eavs_big_harvests:w5/nc_voter_roll_county_demo_agg_public_k11.parquet": {
                        "trace_status": "traced_complete",
                        "raw_sources": [
                            {
                                "r2_key": "raw/fetched-tier-bc/nc_sbe/ncvoter_statewide.zip",
                                "sha256": "7" * 64,
                                "url": "https://s3.amazonaws.com/dl.ncsbe.gov/data/ncvoter.zip",
                            }
                        ],
                        "source_urls": ["https://s3.amazonaws.com/dl.ncsbe.gov/data/ncvoter.zip"],
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    out_json = tmp_path / "pre_normalized_parquets.v1.json"
    res = index_pre_normalized_parquets(
        schema_catalog_path=sc_path,
        out_path=out_json,
        corpora_root=corpora_root,
        lineage_json_path=lineage_path,
        client=client,
        workers=2,
    )

    assert res["schema_version"] == PRE_NORMALIZED_SCHEMA_VERSION
    assert_no_private_leaks(res, label=out_json.name)
    assert not _contains_silver_private(res)

    # Local file and hard-blocked NY filers were NEVER downloaded from R2!
    assert local_rk not in client.downloaded
    assert ny_filers_rk not in client.downloaded

    admitted_by_key = {e["r2_key"]: e for e in res["admitted"]}
    assert sorted(admitted_by_key.keys()) == sorted([local_rk, nc_ok_rk, raw_ok_rk])
    # Sibling receipt provenance on local companions-cache Parquet:
    assert admitted_by_key[local_rk]["receipt_r2_key"] == f"{local_rk}.sha256.json"
    assert admitted_by_key[local_rk]["adapter_id"] == "eavs_companion"
    assert admitted_by_key[local_rk]["parser_version"] == "eavs@2.0.0"
    assert admitted_by_key[local_rk]["source_urls"] == ["https://eac.gov/eavs/2024.csv"]
    assert admitted_by_key[local_rk]["raw_input_sha256_count"] == 1
    # Lineage-joined k>=11 aggregate provenance:
    assert admitted_by_key[nc_ok_rk]["disclosure_k_min_verified"] == 11
    assert admitted_by_key[nc_ok_rk]["trace_status"] == "traced_complete"
    assert admitted_by_key[nc_ok_rk]["lineage_dataset_key"].endswith(
        "nc_voter_roll_county_demo_agg_public_k11.parquet"
    )
    assert admitted_by_key[nc_ok_rk]["raw_r2_keys"] == [
        "raw/fetched-tier-bc/nc_sbe/ncvoter_statewide.zip"
    ]
    assert admitted_by_key[nc_ok_rk]["adapter_id"] == "pre_normalized_parquet"
    assert admitted_by_key[nc_ok_rk]["parser_version"] == "pre_normalized.v1"
    # Self-provenance on raw/fetched-tier-bc/*.parquet:
    assert admitted_by_key[raw_ok_rk]["adapter_id"] == "raw_parquet_passthru"
    assert admitted_by_key[raw_ok_rk]["parser_version"] == "raw_parquet.v1"
    assert admitted_by_key[raw_ok_rk]["trace_status"] == "raw_parquet_self"
    assert admitted_by_key[raw_ok_rk]["raw_r2_keys"] == [raw_ok_rk]
    assert admitted_by_key[raw_ok_rk]["source_urls"] == [f"r2://{DEFAULT_RAW_BUCKET}/{raw_ok_rk}"]

    assert res["summary"]["admitted_count"] == 3
    assert res["summary"]["admitted_rows"] == 7

    excl_by_key = {e["r2_key"]: e["reason"] for e in res["excluded"]}
    assert excl_by_key[ny_filers_rk] == "hard_block_path_individual_grain"
    assert excl_by_key[nv_small_rk] == "small_cell_disclosure_below_k11"
    assert excl_by_key[nc_pii_rk] == "individual_pii_detected"
    assert excl_by_key[churn_bad_rk] == "small_cell_disclosure_below_k11"
    assert excl_by_key[ssn_ok_rk] == "individual_pii_detected"
    assert excl_by_key[undoc_rk] == "missing_documented_provenance"


def test_index_pre_normalized_stale_local_fallback_clean_k11_and_oversized_guard(
    tmp_path: Path,
) -> None:
    """Verify stale local file falls back to R2, clean churn k>=11 passes, oversized k11 blocks."""

    client = _MockR2Client()
    corpora_root = tmp_path / "corpora"

    # 1. Stale local file (wrong size/sha) -> must fall back to R2 instead of reusing stale bytes!
    stale_rk = "companions-cache/eavs_big_harvests/w5/stale_local.parquet"
    stale_local = corpora_root / "eavs_big_harvests" / "w5" / "stale_local.parquet"
    stale_local.parent.mkdir(parents=True, exist_ok=True)
    stale_local.write_bytes(b"corrupt stale bytes")
    fresh_bytes = _df_to_parquet_bytes(pd.DataFrame({"county": ["Wake"], "votes": [250]}))
    fresh_sha, _, fresh_sz = client.put_raw(stale_rk, fresh_bytes)
    client.put_raw(
        f"{stale_rk}.sha256.json",
        json.dumps(
            {
                "artifact": "stale_local.parquet",
                "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/raw/nc/stale_local.csv"],
                "raw_sha256": {"raw/nc/stale_local.csv": "1" * 64},
            }
        ).encode("utf-8"),
    )

    # 2. Clean sentinel_voter_churn_k11 with all counts >= 11 (and 0 / None) -> ADMITTED!
    churn_ok_rk = "companions-cache/eavs_big_harvests/w5/sentinel_voter_churn_k11.parquet"
    churn_ok_bytes = _df_to_parquet_bytes(
        pd.DataFrame(
            {
                "county": ["King", "Pierce", "Spokane"],
                "year": [2024, 2024, 2024],
                "churn_count": [14, 0, None],
                "churn_rate": [0.03, 0.0, None],
            }
        )
    )
    churn_ok_sha, _, churn_ok_sz = client.put_raw(churn_ok_rk, churn_ok_bytes)
    client.put_raw(
        f"{churn_ok_rk}.sha256.json",
        json.dumps(
            {
                "artifact": "sentinel_voter_churn_k11.parquet",
                "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/raw/wa/voter_churn_src.csv"],
                "raw_sha256": {"raw/wa/voter_churn_src.csv": "2" * 64},
            }
        ).encode("utf-8"),
    )

    # 3. Unlisted companions-cache live Parquet discovered when include_companions_cache_live=True.
    live_extra_rk = "companions-cache/extra/unlisted_clean.parquet"
    client.put_raw(
        live_extra_rk, _df_to_parquet_bytes(pd.DataFrame({"state": ["WA"], "total": [50]}))
    )
    client.put_raw(
        f"{live_extra_rk}.sha256.json",
        json.dumps(
            {
                "artifact": "unlisted_clean.parquet",
                "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/raw/wa/unlisted_src.csv"],
                "raw_sha256": {"raw/wa/unlisted_src.csv": "3" * 64},
            }
        ).encode("utf-8"),
    )

    sc_path = _write_schema_catalog(
        tmp_path / "sc.parquet",
        [
            {"r2_key": "raw/wa/voter_churn_src.csv"},
            {"r2_key": "raw/nc/stale_local.csv"},
            {
                "r2_key": stale_rk,
                "route": "skip_already_parquet",
                "source_group": "w5",
                "stored_bytes": fresh_sz,
                "sha256": fresh_sha,
            },
            {
                "r2_key": churn_ok_rk,
                "route": "skip_already_parquet",
                "source_group": "w5",
                "stored_bytes": churn_ok_sz,
                "sha256": churn_ok_sha,
            },
        ],
    )

    out_json = tmp_path / "pre_norm_live.json"
    res = index_pre_normalized_parquets(
        schema_catalog_path=sc_path,
        out_path=out_json,
        corpora_root=corpora_root,
        client=client,
        include_companions_cache_live=True,
        workers=1,
    )
    assert stale_rk in client.downloaded
    admitted_keys = {e["r2_key"] for e in res["admitted"]}
    assert admitted_keys == {stale_rk, churn_ok_rk}
    assert live_extra_rk not in client.downloaded
    assert {e["r2_key"]: e["reason"] for e in res["excluded"]}[
        live_extra_rk
    ] == "unreviewed_license"
    churn_entry = next(e for e in res["admitted"] if e["r2_key"] == churn_ok_rk)
    assert churn_entry["disclosure_k_min_verified"] == 11

    # 4. Oversized k11 file fails closed rather than skipping disclosure verification.
    out_over = tmp_path / "pre_norm_over.json"
    res_over = index_pre_normalized_parquets(
        schema_catalog_path=sc_path,
        out_path=out_over,
        max_scan_bytes=10,
        corpora_root=corpora_root,
        client=client,
        workers=1,
    )
    excl_over = {e["r2_key"]: e["reason"] for e in res_over["excluded"]}
    assert excl_over[churn_ok_rk] == "k11_disclosure_unverifiable_oversized"


def test_p0_1_k11_hard_blocked_pre_agg_string_counts_and_zero_count_cols_fail_closed(
    tmp_path: Path,
) -> None:
    """P0-1: Hard-blocked _PRE_AGG_PUBLIC_SUFFIXES must block string <11 & zero count cols."""
    client = _MockR2Client()

    def _put_with_receipt(rk: str, df: pd.DataFrame) -> tuple[str, int]:
        raw_b = _df_to_parquet_bytes(df)
        sha, _, sz = client.put_raw(rk, raw_b)
        client.put_raw(
            f"{rk}.sha256.json",
            json.dumps(
                {
                    "artifact": Path(rk).name,
                    "parquet_sha256": sha,
                    "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/raw/nc/source.csv"],
                    "raw_sha256": {"raw/nc/source.csv": "1" * 64},
                }
            ).encode("utf-8"),
        )
        return sha, sz

    # 1. Hard-blocked voter_roll + _county.parquet with string-encoded count "5" -> BLOCKED!
    bad_str_rk = "companions-cache/eavs_big_harvests/w5/voter_roll_bad_county.parquet"
    bad_str_sha, bad_str_sz = _put_with_receipt(
        bad_str_rk, pd.DataFrame({"county": ["Wake", "Durham"], "voter_count": ["25", "5"]})
    )

    # 2. Hard-blocked voter_roll + _county.parquet with zero count columns -> BLOCKED!
    no_cnt_rk = "companions-cache/eavs_big_harvests/w5/voter_roll_nocount_county.parquet"
    no_cnt_sha, no_cnt_sz = _put_with_receipt(
        no_cnt_rk, pd.DataFrame({"county": ["Wake"], "status": ["active"]})
    )

    # 3. Hard-blocked voter_roll + _county.parquet with zero rows -> BLOCKED!
    empty_rk = "companions-cache/eavs_big_harvests/w5/voter_roll_empty_county.parquet"
    empty_sha, empty_sz = _put_with_receipt(
        empty_rk,
        pd.DataFrame(
            {"county": pd.Series([], dtype="str"), "voter_count": pd.Series([], dtype="int64")}
        ),
    )

    # 4. Hard-blocked voter_roll + _county.parquet with string counts >= 11 -> ADMITTED!
    good_str_rk = "companions-cache/eavs_big_harvests/w5/voter_roll_good_county.parquet"
    good_str_sha, good_str_sz = _put_with_receipt(
        good_str_rk, pd.DataFrame({"county": ["Wake", "Durham"], "voter_count": ["15", "1,250"]})
    )

    # 5. Non-hard-blocked _k11.parquet with zero count cols -> admitted WITHOUT k11 stamp!
    meta_k11_rk = "companions-cache/eavs_big_harvests/w5/county_labels_k11.parquet"
    meta_k11_sha, meta_k11_sz = _put_with_receipt(
        meta_k11_rk, pd.DataFrame({"county": ["Wake"], "region": ["Piedmont"]})
    )

    sc_path = _write_schema_catalog(
        tmp_path / "sc_k11.parquet",
        [
            {"r2_key": "raw/nc/source.csv"},
            {
                "r2_key": bad_str_rk,
                "route": "skip_already_parquet",
                "stored_bytes": bad_str_sz,
                "sha256": bad_str_sha,
            },
            {
                "r2_key": no_cnt_rk,
                "route": "skip_already_parquet",
                "stored_bytes": no_cnt_sz,
                "sha256": no_cnt_sha,
            },
            {
                "r2_key": empty_rk,
                "route": "skip_already_parquet",
                "stored_bytes": empty_sz,
                "sha256": empty_sha,
            },
            {
                "r2_key": good_str_rk,
                "route": "skip_already_parquet",
                "stored_bytes": good_str_sz,
                "sha256": good_str_sha,
            },
            {
                "r2_key": meta_k11_rk,
                "route": "skip_already_parquet",
                "stored_bytes": meta_k11_sz,
                "sha256": meta_k11_sha,
            },
        ],
    )
    res = index_pre_normalized_parquets(
        schema_catalog_path=sc_path,
        out_path=tmp_path / "out_k11.json",
        client=client,
        workers=1,
    )
    excl = {e["r2_key"]: e["reason"] for e in res["excluded"]}
    assert excl[bad_str_rk] == "small_cell_disclosure_below_k11"
    assert excl[no_cnt_rk] == "k11_no_verifiable_count_columns"
    assert excl[empty_rk] == "k11_no_verifiable_count_columns"

    adm = {e["r2_key"]: e for e in res["admitted"]}
    assert adm[good_str_rk]["disclosure_k_min_verified"] == 11
    assert "disclosure_k_min_verified" not in adm[meta_k11_rk]


def test_p1_1_and_p2_4_pre_normalized_r2_sha_mismatch_stale_local_receipt_and_live_cli(
    tmp_path: Path,
) -> None:
    """P1-1 & P2-4: Verify R2 SHA mismatch, no stale local receipt pairing, and live CLI error."""

    client = _MockR2Client()
    corpora_root = tmp_path / "corpora"

    # 1. R2 fallback where size matches stored_bytes but sha256 differs -> sha256_mismatch!
    bad_sha_rk = "raw/tx/sha_mismatch.parquet"
    raw_b = _df_to_parquet_bytes(pd.DataFrame({"county": ["Travis"], "votes": [100]}))
    _, _, sz = client.put_raw(bad_sha_rk, raw_b)

    # 2. Stale local file + stale local receipt with WRONG sha; fresh R2 file + fresh R2 receipt!
    stale_rk = "companions-cache/eavs_big_harvests/w5/stale_pair.parquet"
    stale_local = corpora_root / "eavs_big_harvests" / "w5" / "stale_pair.parquet"
    stale_local.parent.mkdir(parents=True, exist_ok=True)
    stale_local.write_bytes(b"stale-local-bytes")
    Path(str(stale_local) + ".sha256.json").write_text(
        json.dumps(
            {
                "artifact": "stale_pair.parquet",
                "parquet_sha256": "0" * 64,
                "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/raw/old/stale.csv"],
                "raw_sha256": {"raw/old/stale.csv": "0" * 64},
            }
        ),
        encoding="utf-8",
    )
    fresh_b = _df_to_parquet_bytes(pd.DataFrame({"county": ["Wake"], "votes": [500]}))
    fresh_sha, _, fresh_sz = client.put_raw(stale_rk, fresh_b)
    client.put_raw(
        f"{stale_rk}.sha256.json",
        json.dumps(
            {
                "artifact": "stale_pair.parquet",
                "parquet_sha256": fresh_sha,
                "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/raw/nc/fresh.csv"],
                "raw_sha256": {"raw/nc/fresh.csv": "9" * 64},
            }
        ).encode("utf-8"),
    )

    # 3. Receipt with mismatched parquet_sha256 -> receipt_sha256_mismatch!
    bad_rec_rk = "companions-cache/eavs_big_harvests/w5/bad_rec_sha.parquet"
    br_sha, _, br_sz = client.put_raw(bad_rec_rk, fresh_b)
    client.put_raw(
        f"{bad_rec_rk}.sha256.json",
        json.dumps(
            {
                "artifact": "bad_rec_sha.parquet",
                "parquet_sha256": "f" * 64,
                "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/raw/nc/other.csv"],
                "raw_sha256": {"raw/nc/other.csv": "8" * 64},
            }
        ).encode("utf-8"),
    )

    sc_path = _write_schema_catalog(
        tmp_path / "sc_sha.parquet",
        [
            {"r2_key": "raw/nc/fresh.csv"},
            {"r2_key": "raw/nc/other.csv"},
            {
                "r2_key": bad_sha_rk,
                "route": "skip_already_parquet",
                "stored_bytes": sz,
                "sha256": "e" * 64,
            },
            {
                "r2_key": stale_rk,
                "route": "skip_already_parquet",
                "stored_bytes": fresh_sz,
                "sha256": fresh_sha,
            },
            {
                "r2_key": bad_rec_rk,
                "route": "skip_already_parquet",
                "stored_bytes": br_sz,
                "sha256": br_sha,
            },
        ],
    )
    res = index_pre_normalized_parquets(
        schema_catalog_path=sc_path,
        out_path=tmp_path / "out_sha.json",
        corpora_root=corpora_root,
        client=client,
        workers=1,
    )
    excl = {e["r2_key"]: e["reason"] for e in res["excluded"]}
    assert excl[bad_sha_rk] == "sha256_mismatch"
    assert excl[bad_rec_rk] == "receipt_sha256_mismatch"
    adm = {e["r2_key"]: e for e in res["admitted"]}
    # Must have used the fresh R2 receipt, NEVER the stale local receipt!
    assert adm[stale_rk]["raw_r2_keys"] == ["raw/nc/fresh.csv"]

    # CLI --include-companions-cache-live MUST fail closed if _build_client raises!
    def _boom(**_kw: Any) -> Any:
        raise RuntimeError("Missing R2_ADMIN_TOKEN")

    with pytest.raises(RuntimeError, match="Missing R2_ADMIN_TOKEN"):
        promote_main(
            [
                "index-pre-normalized",
                "--schema-catalog",
                str(sc_path),
                "--out",
                str(tmp_path / "fail_live.json"),
                "--corpora-root",
                str(corpora_root),
                "--include-companions-cache-live",
            ],
            client_factory=_boom,
        )
