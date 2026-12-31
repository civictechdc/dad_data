"""Staging, transport errors, subtotal scans and private path handling."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from h1_fixtures import (
    _df_to_parquet_bytes,
    _licensed_catalog,
    _MockR2Client,
    _stage_enclave_object,
    _write_schema_catalog,
)
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from r2_silver_intake.cli import (
    DEFAULT_RAW_BUCKET,
    R2ObjectInfo,
    StreamVerificationResult,
    assert_no_private_leaks,
)
from r2_silver_intake.cli.promote_h1_ring0 import (
    index_pre_normalized_parquets,
    promote_enclave,
)
from r2_silver_intake.cli.promote_h1_ring0 import main as promote_main
from r2_silver_intake.common import ENCLAVE_CLASSIFICATION
from r2_silver_intake.intake.pii_policy import PRIVATE_RESTRICTED_LICENSE


def test_p1_3_enclave_missing_receipt_transport_error_and_list_objects_propagation(
    tmp_path: Path,
) -> None:
    """P1-3: Missing enclave receipt fails closed; transport & list_objects errors propagate."""

    client = _MockR2Client()

    # 1. Missing sibling enclave receipt -> needs_reparse: missing_enclave_receipt!
    df_ok = pd.DataFrame(
        {"county": ["King"], "votes": [200], "source_r2_key": ["raw/wa/no_rec.csv"]}
    )
    no_rec_key = "silver_private/v1/tabular/priv_tab_missing_rec.parquet"
    no_rec_sha, no_rec_md5, no_rec_sz = client.put_raw(no_rec_key, _df_to_parquet_bytes(df_ok))
    missing_rec_art = {
        "silver_r2_key": no_rec_key,
        "receipt_r2_key": f"{no_rec_key}.sha256.json",
        "raw_r2_keys": ["raw/wa/no_rec.csv"],
        "parquet_bytes": no_rec_sz,
        "parquet_sha256": no_rec_sha,
        "parquet_md5": no_rec_md5,
        "row_count": 1,
        "col_count": 3,
    }

    # 2. Parquet download mismatch -> enclave_parquet_download_error (separate from invalid receipt)
    bad_dl_art = _stage_enclave_object(
        client,
        family="tabular",
        filename="priv_tab_bad_md5.parquet",
        df=df_ok,
        raw_r2_keys=["raw/wa/bad_md5.csv"],
    )
    bad_dl_art["parquet_md5"] = "0" * 32

    rep = promote_enclave(
        private_catalog={
            "schema_version": "eavs_silver_private_catalog.v1",
            "families": {"tabular": {"artifacts": [missing_rec_art, bad_dl_art]}},
        },
        out_stage=tmp_path / "stage_p13",
        report_out=tmp_path / "rep_p13.json",
        needs_reparse_out=tmp_path / "nr_p13.json",
        promoted_private_keys_out=tmp_path / "pk_p13.txt",
        client=client,
        workers=1,
    )
    nr_map = {n["enclave_r2_key"]: n["reason"] for n in rep["needs_reparse"]}
    assert nr_map[no_rec_key] == "missing_enclave_receipt"
    assert nr_map[bad_dl_art["silver_r2_key"]] == "enclave_parquet_download_error"

    # 3. Non-404 transport error when fetching sibling receipt MUST propagate!
    orig_dl = client.download_to_file

    def _dl_500(key: str, dest: Path, **kw: Any) -> StreamVerificationResult:
        if key.endswith(".sha256.json"):
            raise ConnectionError("R2 503 transient failure")
        return orig_dl(key, dest, **kw)

    client.download_to_file = _dl_500  # type: ignore[method-assign]
    with pytest.raises(ConnectionError, match="R2 503"):
        promote_enclave(
            private_catalog={
                "schema_version": "eavs_silver_private_catalog.v1",
                "families": {"tabular": {"artifacts": [missing_rec_art]}},
            },
            out_stage=tmp_path / "stage_503",
            report_out=tmp_path / "rep_503.json",
            needs_reparse_out=tmp_path / "nr_503.json",
            promoted_private_keys_out=tmp_path / "pk_503.txt",
            client=client,
            workers=1,
        )

    # 4. main() promote-enclave MUST propagate client.list_objects(prefix="silver/v1/") errors!
    priv_cat_path = tmp_path / "pc.json"
    priv_cat_path.write_text(
        json.dumps({"schema_version": "eavs_silver_private_catalog.v1", "families": {}}),
        encoding="utf-8",
    )

    class _FailingListClient(_MockR2Client):
        def list_objects(self, prefix: str | None = None) -> list[R2ObjectInfo]:
            raise RuntimeError("list_objects exploded")

    with pytest.raises(RuntimeError, match="list_objects exploded"):
        promote_main(
            [
                "promote-enclave",
                "--private-catalog",
                str(priv_cat_path),
                "--out-stage",
                str(tmp_path / "s_fail"),
                "--report-out",
                str(tmp_path / "r_fail.json"),
                "--needs-reparse-out",
                str(tmp_path / "n_fail.json"),
                "--promoted-private-keys-out",
                str(tmp_path / "k_fail.txt"),
            ],
            client_factory=lambda **kw: _FailingListClient(),
        )


def test_p1_4_subtotal_scan_dictionary_multidim_and_tail_row_group(tmp_path: Path) -> None:
    """P1-4: Catch subtotals in dictionary cols, secondary dim cols, and >100k tail row group."""
    client = _MockR2Client()

    # 1. Dictionary-encoded county column with "Grand Total".
    dict_tbl = pa.table(
        {
            "state": pa.array(["WA", "WA"]),
            "county": pa.array(["King", "Grand Total"]).dictionary_encode(),
            "votes": pa.array([100, 100]),
            "source_r2_key": pa.array(["raw/wa/dict_sub.csv"] * 2),
        }
    )
    sink1 = pa.BufferOutputStream()
    pq.write_table(dict_tbl, sink1, compression="zstd")
    dict_key = "silver_private/v1/tabular/priv_tab_dict_sub.parquet"
    d_sha, d_md5, d_sz = client.put_raw(dict_key, sink1.getvalue().to_pybytes())
    client.put_raw(
        f"{dict_key}.sha256.json",
        json.dumps(
            {
                "receipt_version": "silver_receipt.v2",
                "visibility": "private",
                "enclave_classification": ENCLAVE_CLASSIFICATION,
                "silver_r2_key": dict_key,
                "sha256": d_sha,
                "parquet_sha256": d_sha,
                "md5": d_md5,
                "bytes": d_sz,
                "rows": 2,
                "adapter_id": "private_tabular",
                "parser_version": "enclave@1.0.0",
                "raw_sha256": {"raw/wa/dict_sub.csv": "1" * 64},
                "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/raw/wa/dict_sub.csv"],
            }
        ).encode("utf-8"),
    )
    dict_art = {
        "silver_r2_key": dict_key,
        "receipt_r2_key": f"{dict_key}.sha256.json",
        "raw_r2_keys": ["raw/wa/dict_sub.csv"],
        "parquet_bytes": d_sz,
        "parquet_sha256": d_sha,
        "parquet_md5": d_md5,
        "row_count": 2,
        "col_count": 4,
    }

    # 2. >100,000-row Parquet across 2 row groups with trailing "Grand Total" in last row group!
    rg1 = pa.table(
        {
            "state": pa.array(["WA"] * 100_050),
            "county": pa.array(["King"] * 100_050),
            "votes": pa.array([10] * 100_050),
            "source_r2_key": pa.array(["raw/wa/tail_sub.csv"] * 100_050),
        }
    )
    rg2 = pa.table(
        {
            "state": pa.array(["WA", "WA"]),
            "county": pa.array(["Pierce", "Grand Total"]),
            "votes": pa.array([20, 1000520]),
            "source_r2_key": pa.array(["raw/wa/tail_sub.csv"] * 2),
        }
    )
    tail_pq = tmp_path / "tail_sub.parquet"
    with pq.ParquetWriter(tail_pq, rg1.schema, compression="zstd") as writer:
        writer.write_table(rg1)
        writer.write_table(rg2)
    tail_key = "silver_private/v1/tabular/priv_tab_tail_sub.parquet"
    t_sha, t_md5, t_sz = client.put_raw(tail_key, tail_pq.read_bytes())
    client.put_raw(
        f"{tail_key}.sha256.json",
        json.dumps(
            {
                "receipt_version": "silver_receipt.v2",
                "visibility": "private",
                "enclave_classification": ENCLAVE_CLASSIFICATION,
                "silver_r2_key": tail_key,
                "sha256": t_sha,
                "parquet_sha256": t_sha,
                "md5": t_md5,
                "bytes": t_sz,
                "rows": 100_052,
                "adapter_id": "private_tabular",
                "parser_version": "enclave@1.0.0",
                "raw_sha256": {"raw/wa/tail_sub.csv": "2" * 64},
                "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/raw/wa/tail_sub.csv"],
            }
        ).encode("utf-8"),
    )
    tail_art = {
        "silver_r2_key": tail_key,
        "receipt_r2_key": f"{tail_key}.sha256.json",
        "raw_r2_keys": ["raw/wa/tail_sub.csv"],
        "parquet_bytes": t_sz,
        "parquet_sha256": t_sha,
        "parquet_md5": t_md5,
        "row_count": 100_052,
        "col_count": 4,
    }

    rep = promote_enclave(
        schema_catalog_path=_licensed_catalog(tmp_path, dict_art, tail_art),
        private_catalog={
            "schema_version": "eavs_silver_private_catalog.v1",
            "families": {"tabular": {"artifacts": [dict_art, tail_art]}},
        },
        out_stage=tmp_path / "stage_sub",
        report_out=tmp_path / "rep_sub.json",
        needs_reparse_out=tmp_path / "nr_sub.json",
        promoted_private_keys_out=tmp_path / "pk_sub.txt",
        client=client,
        workers=1,
    )
    nr_map = {n["enclave_r2_key"]: n for n in rep["needs_reparse"]}
    assert nr_map[dict_key]["reason"] == "tabular_subtotal_rows_present"
    assert nr_map[dict_key]["detail"]["subtotal_col"] == "county"
    assert nr_map[tail_key]["reason"] == "tabular_subtotal_rows_present"
    assert nr_map[tail_key]["detail"]["subtotal_col"] == "county"


def test_p1_5_and_w2_w5_enclave_isolation_scrub_mixed_synth_lineage_and_compaction(
    tmp_path: Path,
) -> None:
    """P1-5 & W2/W5: Host-path receipt isolates to needs_reparse, mixed synth, ambiguous suffix."""
    from r2_silver_intake.cli.promote_h1_ring0 import (
        _load_lineage_index,
        _match_lineage_entry,
        _scrub_private_values,
    )

    client = _MockR2Client()

    # 1. Host path leak inside extra_meta isolates THAT artifact without crashing sibling!
    leak_path_str = "/" + "Users" + "/alice/local_cache/data.csv"
    bad_meta_art = _stage_enclave_object(
        client,
        family="tabular",
        filename="priv_tab_host_path_meta.parquet",
        df=pd.DataFrame({"county": ["King"], "votes": [50], "source_r2_key": ["raw/wa/a.csv"]}),
        raw_r2_keys=["raw/wa/a.csv"],
        extra_meta={"debug_src": leak_path_str},
    )
    good_art = _stage_enclave_object(
        client,
        family="tabular",
        filename="priv_tab_sibling_clean.parquet",
        df=pd.DataFrame({"county": ["King"], "votes": [60], "source_r2_key": ["raw/wa/b.csv"]}),
        raw_r2_keys=["raw/wa/b.csv"],
        extra_meta={
            "flag": "private_enclave_restricted",
            "ok_note": "keep_me",
        },
    )
    # 2. Mixed synthetic headers >=50% -> headerless_synthetic_columns.
    mixed_synth_art = _stage_enclave_object(
        client,
        family="tabular",
        filename="priv_tab_mixed_synth.parquet",
        df=pd.DataFrame(
            {
                "county": ["King"],
                "col_0": ["10"],
                "col_1": ["20"],
                "source_r2_key": ["raw/wa/mixed.csv"],
            }
        ),
        raw_r2_keys=["raw/wa/mixed.csv"],
    )

    rep = promote_enclave(
        schema_catalog_path=_licensed_catalog(tmp_path, bad_meta_art, good_art, mixed_synth_art),
        private_catalog={
            "schema_version": "eavs_silver_private_catalog.v1",
            "families": {"tabular": {"artifacts": [bad_meta_art, good_art, mixed_synth_art]}},
        },
        out_stage=tmp_path / "stage_iso",
        report_out=tmp_path / "rep_iso.json",
        needs_reparse_out=tmp_path / "nr_iso.json",
        promoted_private_keys_out=tmp_path / "pk_iso.txt",
        client=client,
        workers=1,
    )
    assert rep["summary"]["promoted_ring0_count"] == 1
    nr_map = {n["enclave_r2_key"]: n["reason"] for n in rep["needs_reparse"]}
    assert nr_map[bad_meta_art["silver_r2_key"]] == "ring0_receipt_sanitization_failed"
    assert nr_map[mixed_synth_art["silver_r2_key"]] == "headerless_synthetic_columns"

    # Verify _scrub_private_values dropped PRIVATE_RESTRICTED_LICENSE & private_enclave_restricted.
    scrubbed = _scrub_private_values(
        {
            "a": PRIVATE_RESTRICTED_LICENSE,
            "b": "private_enclave_restricted",
            "c": ["ok", PRIVATE_RESTRICTED_LICENSE],
        }
    )
    assert "a" not in scrubbed and "b" not in scrubbed
    assert scrubbed["c"] == ["ok"]

    # 3. _load_lineage_index tracks ambiguous_suffixes and refuses cross-matching them.
    lin_path = tmp_path / "ambig_lineage.json"
    lin_path.write_text(
        json.dumps(
            {
                "datasets": {
                    "bucket_a:shared/dup.parquet": {"trace_status": "a", "raw_sources": []},
                    "bucket_b:shared/dup.parquet": {"trace_status": "b", "raw_sources": []},
                }
            }
        ),
        encoding="utf-8",
    )
    lin_idx = _load_lineage_index(lin_path)
    assert "shared/dup.parquet" in lin_idx["ambiguous_suffixes"]
    assert _match_lineage_entry("companions-cache/other/shared/dup.parquet", lin_idx) is None
    assert (
        _match_lineage_entry("companions-cache/bucket_a/shared/dup.parquet", lin_idx)["dataset_key"]
        == "bucket_a:shared/dup.parquet"
    )

    # 4. Compaction handles differing nullability (nullable=False vs nullable=True) cleanly.
    c2 = _MockR2Client()
    schema_nn = pa.schema(
        [
            pa.field("precinct_id", pa.string(), nullable=False),
            pa.field("votes", pa.int64(), nullable=False),
            pa.field("source_r2_key", pa.string(), nullable=False),
        ]
    )
    schema_nl = pa.schema(
        [
            pa.field("precinct_id", pa.string(), nullable=True),
            pa.field("votes", pa.int64(), nullable=True),
            pa.field("source_r2_key", pa.string(), nullable=True),
        ]
    )
    t1 = pa.table(
        {"precinct_id": ["P1"], "votes": [10], "source_r2_key": ["raw/media_nyt_precinct/a.csv"]},
        schema=schema_nn,
    )
    t2 = pa.table(
        {"precinct_id": ["P2"], "votes": [None], "source_r2_key": ["raw/media_nyt_precinct/b.csv"]},
        schema=schema_nl,
    )
    arts_comp = []
    for name, tbl, rk in (
        ("priv_tab_media_nyt_precinct_a.parquet", t1, "raw/media_nyt_precinct/a.csv"),
        ("priv_tab_media_nyt_precinct_b.parquet", t2, "raw/media_nyt_precinct/b.csv"),
    ):
        s_buf = pa.BufferOutputStream()
        pq.write_table(tbl, s_buf, compression="zstd")
        srk = f"silver_private/v1/tabular/{name}"
        sha, md5, sz = c2.put_raw(srk, s_buf.getvalue().to_pybytes())
        c2.put_raw(
            f"{srk}.sha256.json",
            json.dumps(
                {
                    "receipt_version": "silver_receipt.v2",
                    "visibility": "private",
                    "enclave_classification": ENCLAVE_CLASSIFICATION,
                    "silver_r2_key": srk,
                    "sha256": sha,
                    "parquet_sha256": sha,
                    "md5": md5,
                    "bytes": sz,
                    "rows": 1,
                    "adapter_id": "private_tabular",
                    "parser_version": "enclave@1.0.0",
                    "raw_sha256": {rk: "1" * 64},
                    "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/{rk}"],
                }
            ).encode("utf-8"),
        )
        arts_comp.append(
            {
                "silver_r2_key": srk,
                "receipt_r2_key": f"{srk}.sha256.json",
                "raw_r2_keys": [rk],
                "parquet_bytes": sz,
                "parquet_sha256": sha,
                "parquet_md5": md5,
                "row_count": 1,
                "col_count": 3,
            }
        )
    rep_comp = promote_enclave(
        schema_catalog_path=_licensed_catalog(tmp_path, *arts_comp),
        private_catalog={
            "schema_version": "eavs_silver_private_catalog.v1",
            "families": {"tabular": {"artifacts": arts_comp}},
        },
        out_stage=tmp_path / "stage_comp_nl",
        report_out=tmp_path / "rep_comp_nl.json",
        needs_reparse_out=tmp_path / "nr_comp_nl.json",
        promoted_private_keys_out=tmp_path / "pk_comp_nl.txt",
        client=c2,
        compact_series=True,
        workers=1,
    )
    assert rep_comp["summary"]["compacted_series_count"] == 1
    assert rep_comp["compacted_series"][0]["row_count"] == 2


def test_promote_enclave_isolates_parquet_data_row_private_path_leak(tmp_path: Path) -> None:
    """Data-row host path leak (e.g. ca_swdb_g20_sov_svprec) isolates cleanly to needs_reparse."""
    client = _MockR2Client()

    leaked_host_path = "/" + "Users" + "/someone/corpora/foo/ca_swdb_g20_sov_svprec.parquet"
    leaked_art = _stage_enclave_object(
        client,
        family="tabular",
        filename="priv_tab_ca_swdb_g20_sov_svprec.parquet",
        df=pd.DataFrame(
            {
                "svprec": ["0001", "0002"],
                "votes": [120, 140],
                "parquet_path": [leaked_host_path, leaked_host_path],
                "receipt_path": [f"{leaked_host_path}.sha256.json"] * 2,
                "source_r2_key": ["raw/st_ca_swdb_svra/ca_swdb_g20_sov_svprec.csv"] * 2,
            }
        ),
        raw_r2_keys=["raw/st_ca_swdb_svra/ca_swdb_g20_sov_svprec.csv"],
        source_group="st_ca_swdb_svra",
    )
    clean_art = _stage_enclave_object(
        client,
        family="tabular",
        filename="priv_tab_clean_sibling.parquet",
        df=pd.DataFrame(
            {
                "county": ["Alameda", "Contra Costa"],
                "votes": [500, 400],
                "source_r2_key": ["raw/ca/clean_sibling.csv"] * 2,
            }
        ),
        raw_r2_keys=["raw/ca/clean_sibling.csv"],
        source_group="ca_clean",
    )

    out_stage = tmp_path / "stage_data_leak"
    report_out = tmp_path / "report_data_leak.json"
    needs_reparse_out = tmp_path / "needs_reparse_data_leak.json"
    promoted_keys_out = tmp_path / "promoted_keys_data_leak.txt"

    report = promote_enclave(
        schema_catalog_path=_licensed_catalog(tmp_path, leaked_art, clean_art),
        private_catalog={
            "schema_version": "eavs_silver_private_catalog.v1",
            "families": {"tabular": {"artifacts": [leaked_art, clean_art]}},
        },
        out_stage=out_stage,
        report_out=report_out,
        needs_reparse_out=needs_reparse_out,
        promoted_private_keys_out=promoted_keys_out,
        client=client,
        workers=2,
    )

    # Batch completes cleanly: clean sibling promotes, leaked artifact routes to needs_reparse.
    assert report["summary"]["promoted_ring0_count"] == 1
    assert report["summary"]["needs_reparse_count"] == 1
    nr_doc = json.loads(needs_reparse_out.read_text(encoding="utf-8"))
    assert len(nr_doc["items"]) == 1
    assert nr_doc["items"][0]["silver_r2_key"] == leaked_art["silver_r2_key"]
    assert nr_doc["items"][0]["reason"] == "parquet_data_private_path_leak"

    # No leaked file or receipt exists in staging; clean sibling IS staged.
    staged_parquets = sorted(
        p.name for p in (out_stage / "silver" / "v1" / "tabular").glob("*.parquet")
    )
    assert staged_parquets == ["tab_clean_sibling.parquet"]
    assert not (
        out_stage / "silver" / "v1" / "tabular" / "tab_ca_swdb_g20_sov_svprec.parquet"
    ).exists()
    assert not (
        out_stage / "silver" / "v1" / "tabular" / "tab_ca_swdb_g20_sov_svprec.parquet.sha256.json"
    ).exists()

    # Manifests contain zero private host path tokens.
    assert_no_private_leaks(nr_doc, label=needs_reparse_out.name)
    assert_no_private_leaks(report, label=report_out.name)
    assert "/" + "Users" + "/" not in needs_reparse_out.read_text(encoding="utf-8")
    assert "/" + "Users" + "/" not in report_out.read_text(encoding="utf-8")


def test_ff_promote_h1_redacts_host_paths_from_oserror_and_arrow_invalid(
    tmp_path: Path,
) -> None:
    """W8: OSError/ArrowInvalid with /private/tmp or /Users paths are redacted cleanly."""

    leaked_tmp_path = "/" + "private/tmp/h1_prom_abc/secret.parquet"
    leaked_user_path = "/" + "Users" + "/alice/Work/dad_data/enclave.parquet"

    # 1. Enclave promotion: download/receipt OSError & ArrowInvalid with host paths -> redacted!
    client = _MockR2Client()
    bad_dl_art = _stage_enclave_object(
        client,
        family="tabular",
        filename="priv_tab_dl_err.parquet",
        df=pd.DataFrame({"county": ["Ada"], "votes": [10]}),
        raw_r2_keys=["raw/id/dl_err.csv"],
        source_group="id_dl",
    )
    missing_rcp_art = _stage_enclave_object(
        client,
        family="tabular",
        filename="priv_tab_miss_rcp.parquet",
        df=pd.DataFrame({"county": ["Ada"], "votes": [11]}),
        raw_r2_keys=["raw/id/miss_rcp.csv"],
        source_group="id_miss",
    )
    invalid_rcp_art = _stage_enclave_object(
        client,
        family="tabular",
        filename="priv_tab_inv_rcp.parquet",
        df=pd.DataFrame({"county": ["Ada"], "votes": [12]}),
        raw_r2_keys=["raw/id/inv_rcp.csv"],
        source_group="id_inv",
    )
    corrupt_key = "silver_private/v1/tabular/priv_tab_corrupt.parquet"
    corrupt_bytes = b"not-a-valid-parquet-file"
    c_sha, c_md5, c_sz = client.put_raw(corrupt_key, corrupt_bytes)
    client.put_raw(
        f"{corrupt_key}.sha256.json",
        json.dumps(
            {
                "receipt_version": "silver_receipt.v2",
                "visibility": "private",
                "enclave_classification": ENCLAVE_CLASSIFICATION,
                "silver_r2_key": corrupt_key,
                "sha256": c_sha,
                "parquet_sha256": c_sha,
                "md5": c_md5,
                "bytes": c_sz,
                "rows": 1,
                "raw_sha256": {"raw/id/corrupt.csv": "9" * 64},
                "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/raw/id/corrupt.csv"],
            }
        ).encode("utf-8"),
    )
    corrupt_art = {
        "silver_r2_key": corrupt_key,
        "receipt_r2_key": f"{corrupt_key}.sha256.json",
        "parquet_sha256": c_sha,
        "parquet_md5": c_md5,
        "parquet_bytes": c_sz,
        "row_count": 1,
        "raw_r2_keys": ["raw/id/corrupt.csv"],
    }

    from r2_silver_intake.cli import _h1_sources as prom_mod

    orig_fetch = prom_mod._fetch_enclave_artifact_to_temp

    def _patched_fetch(**kw: Any) -> Any:
        srk = kw["silver_r2_key"]
        if srk == bad_dl_art["silver_r2_key"]:
            raise prom_mod._EnclaveParquetDownloadError(
                f"OSError: [Errno 2] No such file or directory: {leaked_user_path}"
            )
        if srk == missing_rcp_art["silver_r2_key"]:
            raise prom_mod._EnclaveReceiptMissingError(
                f"Missing receipt at {leaked_tmp_path}.sha256.json"
            )
        if srk == invalid_rcp_art["silver_r2_key"]:
            raise prom_mod._EnclaveReceiptInvalidError(
                f"Corrupt JSON receipt at {leaked_user_path}.sha256.json"
            )
        return orig_fetch(**kw)

    orig_pq_file = pq.ParquetFile

    def _patched_pq_file(path: Any, *args: Any, **kwargs: Any) -> Any:
        if Path(path).name == "priv_tab_corrupt.parquet":
            raise pa.ArrowInvalid(f"Parquet magic bytes not found in {leaked_tmp_path}")
        return orig_pq_file(path, *args, **kwargs)

    out_stage = tmp_path / "stage_redact"
    report_out = tmp_path / "report_redact.json"
    nr_out = tmp_path / "nr_redact.json"
    keys_out = tmp_path / "keys_redact.txt"
    rep = promote_enclave(
        fetch_artifact=_patched_fetch,
        open_parquet=_patched_pq_file,
        private_catalog={
            "schema_version": "eavs_silver_private_catalog.v1",
            "families": {
                "tabular": {
                    "artifacts": [bad_dl_art, missing_rcp_art, invalid_rcp_art, corrupt_art]
                }
            },
        },
        out_stage=out_stage,
        report_out=report_out,
        needs_reparse_out=nr_out,
        promoted_private_keys_out=keys_out,
        client=client,
        workers=1,
    )
    assert rep["summary"]["needs_reparse_count"] == 4
    nr_doc = json.loads(nr_out.read_text(encoding="utf-8"))
    assert_no_private_leaks(nr_doc, label="nr_redact.json")
    assert_no_private_leaks(rep, label="report_redact.json")
    nr_by_key = {it["silver_r2_key"]: it for it in nr_doc["items"]}
    for key_k, expected_reason in (
        (bad_dl_art["silver_r2_key"], "enclave_parquet_download_error"),
        (missing_rcp_art["silver_r2_key"], "missing_enclave_receipt"),
        (invalid_rcp_art["silver_r2_key"], "invalid_enclave_receipt"),
        (corrupt_key, "unreadable_parquet"),
    ):
        assert nr_by_key[key_k]["reason"] == expected_reason
        assert "redacted" in nr_by_key[key_k]["detail"].lower()
    assert "/" + "Users" + "/" not in nr_out.read_text(encoding="utf-8")
    assert "/" + "private/tmp/" not in nr_out.read_text(encoding="utf-8")

    # 2. Redact local paths on ArrowInvalid in the pre-normalized indexer.
    pre_rk = "raw/tx/corrupt_prenorm.parquet"
    pre_sha, pre_md5, pre_sz = client.put_raw(pre_rk, b"bad-bytes")
    sc_path = _write_schema_catalog(
        tmp_path / "sc_prenorm.parquet",
        [
            {
                "r2_key": pre_rk,
                "route": "skip_already_parquet",
                "source_group": "tx",
                "license_class": "public_domain_state",
                "stored_bytes": pre_sz,
                "raw_bytes": pre_sz,
                "sha256": pre_sha,
            }
        ],
    )

    def _patched_pq_prenorm(path: Any, *args: Any, **kwargs: Any) -> Any:
        if Path(path).name == "corrupt_prenorm.parquet":
            raise pa.ArrowInvalid(f"Invalid parquet at {leaked_user_path}")
        return orig_pq_file(path, *args, **kwargs)

    pre_out = tmp_path / "pre_norm_redact.json"
    pre_idx = index_pre_normalized_parquets(
        schema_catalog_path=sc_path,
        out_path=pre_out,
        open_parquet=_patched_pq_prenorm,
        client=client,
        workers=1,
    )
    assert pre_idx["summary"]["excluded_count"] == 1
    assert pre_idx["excluded"][0]["reason"] == "unreadable_parquet"
    assert "redacted" in pre_idx["excluded"][0]["detail"].lower()
    assert_no_private_leaks(pre_idx, label="pre_norm_redact.json")
    assert "/" + "Users" + "/" not in pre_out.read_text(encoding="utf-8")
