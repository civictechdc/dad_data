"""Unit tests for read-only ``publish_silver_release(..., dry_run=True, merge_live=True)``."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import tempfile
from typing import Any

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from r2_silver_intake.cli import DEFAULT_RAW_BUCKET, R2ObjectInfo, StreamVerificationResult
from r2_silver_intake.cli._release_merge import _merge_live_catalog_entries
from r2_silver_intake.cli.normalize_r2_silver import (
    TABULAR_INDEX_ARROW_SCHEMA,
    TABULAR_INDEX_COLUMNS,
)
from r2_silver_intake.cli.publish_silver_release import publish_silver_release
from r2_silver_intake.intake.writers import write_silver_parquet


class _ReadOnlyMockR2Client:
    """In-memory R2 fake that fails loudly on any write/delete method."""

    def __init__(self, initial: dict[str, bytes] | None = None) -> None:
        self.bucket = DEFAULT_RAW_BUCKET
        self.account_id = "0" * 32
        self.objects: dict[str, bytes] = dict(initial or {})
        self.read_ops: list[tuple[str, str]] = []
        self.write_ops: list[tuple[str, str]] = []

    def put_raw(self, key: str, data: bytes) -> tuple[str, str, int]:
        """Seed initial fixture state directly without going through write API."""
        self.objects[key] = data
        return (
            hashlib.sha256(data).hexdigest(),
            hashlib.md5(data).hexdigest(),
            len(data),
        )

    def _info(self, key: str, data: bytes) -> R2ObjectInfo:
        return R2ObjectInfo(
            key=key,
            size=len(data),
            etag=hashlib.md5(data).hexdigest(),
        )

    def list_objects(self, prefix: str | None = None) -> list[R2ObjectInfo]:
        self.read_ops.append(("list_objects", prefix or ""))
        return [
            self._info(k, v)
            for k, v in sorted(self.objects.items())
            if not prefix or k.startswith(prefix)
        ]

    def download_to_file(
        self,
        key: str,
        dest: Path,
        *,
        expected_size: int | None = None,
        expected_etag: str | None = None,
    ) -> None:
        self.read_ops.append(("download_to_file", key))
        data = self.objects[key]
        if expected_size is not None:
            assert len(data) == expected_size
        if expected_etag is not None:
            assert hashlib.md5(data).hexdigest() == expected_etag.strip('"')
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)

    def stream_verify_object(
        self,
        key: str,
        *,
        expected_size: int | None = None,
        expected_etag: str | None = None,
        capture_max_bytes: int | None = None,
    ) -> StreamVerificationResult:
        self.read_ops.append(("stream_verify_object", key))
        data = self.objects[key]
        sha = hashlib.sha256(data).hexdigest()
        md5 = hashlib.md5(data).hexdigest()
        if expected_size is not None:
            assert len(data) == expected_size
        if expected_etag is not None:
            assert md5 == expected_etag.strip('"')
        body = data if (capture_max_bytes is None or len(data) <= capture_max_bytes) else None
        return StreamVerificationResult(
            key=key, size=len(data), sha256=sha, md5=md5, etag=md5, body=body
        )

    def put_file(self, key: str, *args: Any, **kwargs: Any) -> Any:
        self.write_ops.append(("put_file", key))
        raise AssertionError(f"Unexpected write put_file({key}) in dry-run")

    def put_bytes(self, key: str, *args: Any, **kwargs: Any) -> Any:
        self.write_ops.append(("put_bytes", key))
        raise AssertionError(f"Unexpected write put_bytes({key}) in dry-run")

    def put_json(self, key: str, *args: Any, **kwargs: Any) -> Any:
        self.write_ops.append(("put_json", key))
        raise AssertionError(f"Unexpected write put_json({key}) in dry-run")

    def delete_object(self, key: str, *args: Any, **kwargs: Any) -> Any:
        self.write_ops.append(("delete_object", key))
        raise AssertionError(f"Unexpected delete_object({key}) in dry-run")


def _snapshot_tree(root: Path) -> dict[str, tuple[str, int, int]]:
    snap: dict[str, tuple[str, int, int]] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            st = p.stat()
            snap[p.relative_to(root).as_posix()] = (
                hashlib.sha256(p.read_bytes()).hexdigest(),
                st.st_size,
                st.st_mtime_ns,
            )
    return snap


def _write_schema_catalog(path: Path, keys: list[str]) -> Path:
    df = pd.DataFrame(
        [
            {
                "r2_key": k,
                "route": "tabular",
                "declared_ext": ".csv",
                "detected_format": "csv",
                "license_class": "public_domain_state",
                "stored_bytes": 100,
                "pii_columns": "[]",
                "quarantine_reason": "",
            }
            for k in keys
        ]
    )
    df.to_parquet(path, index=False)
    return path


def _make_cluster_index_bytes(rows: list[dict[str, Any]], *, silver_r2_key: str) -> bytes:
    with tempfile.TemporaryDirectory() as td:
        pq_path = Path(td) / "_tabular_cluster_index.parquet"
        df = pd.DataFrame(rows).reindex(columns=list(TABULAR_INDEX_COLUMNS))
        write_silver_parquet(
            df,
            pq_path,
            expected_columns=TABULAR_INDEX_COLUMNS,
            arrow_schema=TABULAR_INDEX_ARROW_SCHEMA,
            source_urls=[f"r2://{DEFAULT_RAW_BUCKET}/manifests/schema_catalog.parquet"],
            entity_grain="voter_aggregate",
            adapter_id="cluster_index",
            parser_version="silver_cluster_index.v2",
            silver_r2_key=silver_r2_key,
            extra_meta={"family": "tabular", "cluster_count": len(df)},
        )
        return pq_path.read_bytes()


def _make_staged_tabular_parquet(
    tab_dir: Path,
    *,
    filename: str,
    raw_key: str,
    county: str,
    votes: int,
) -> Path:
    tab_dir.mkdir(parents=True, exist_ok=True)
    pq_path = tab_dir / filename
    df = pd.DataFrame({"county": [county], "votes": [votes], "source_r2_key": [raw_key]})
    schema = pa.schema(
        [("county", pa.string()), ("votes", pa.int64()), ("source_r2_key", pa.string())]
    )
    pq.write_table(pa.Table.from_pandas(df, schema=schema, preserve_index=False), pq_path)
    data = pq_path.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    md5 = hashlib.md5(data).hexdigest()
    Path(str(pq_path) + ".sha256.json").write_text(
        json.dumps(
            {
                "receipt_version": "silver_receipt.v2",
                "visibility": "public",
                "artifact": filename,
                "silver_r2_key": f"silver/v1/tabular/{filename}",
                "adapter_id": "tabular_adapter",
                "parser_version": "tabular@2.0.0",
                "entity_grain": "voter_aggregate",
                "sha256": sha,
                "parquet_sha256": sha,
                "md5": md5,
                "bytes": len(data),
                "rows": len(df),
                "raw_sha256": {raw_key: "a" * 64},
                "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/{raw_key}"],
                "extra_meta": {"source_group": "new_grp", "header_sig": "sig_new"},
            }
        ),
        encoding="utf-8",
    )
    return pq_path


def test_dry_run_merge_live_simulates_without_writes_or_source_mutation(tmp_path: Path) -> None:
    client = _ReadOnlyMockR2Client()

    # Seed live tabular artifact + live cluster index + seal ordinal 2 + lineage sidecar.
    live_key = "silver/v1/tabular/live_grp__sig_live.parquet"
    live_df = pd.DataFrame({"county": ["Ada"], "votes": [10]})
    with tempfile.TemporaryDirectory() as td:
        lp = Path(td) / "live.parquet"
        live_df.to_parquet(lp, index=False, compression="zstd")
        live_bytes = lp.read_bytes()
    live_sha, live_md5, live_sz = client.put_raw(live_key, live_bytes)

    idx_key = "silver/v1/tabular/_tabular_cluster_index.parquet"
    live_idx_bytes = _make_cluster_index_bytes(
        [
            {
                "source_group": "live_grp",
                "header_sig": "sig_live",
                "silver_r2_key": live_key,
                "parquet_sha256": live_sha,
                "parquet_bytes": live_sz,
                "row_count": 1,
                "col_count": 2,
                "source_file_count": 1,
                "source_r2_keys_json": json.dumps(["raw/id/live.csv"]),
            }
        ],
        silver_r2_key=idx_key,
    )
    idx_sha, idx_md5, idx_sz = client.put_raw(idx_key, live_idx_bytes)

    pre_norm_payload = {
        "schema_version": "eavs_pre_normalized_parquets.v1",
        "generated_at_utc": "2026-12-27T00:00:00Z",
        "summary": {
            "admitted_count": 1,
            "admitted_rows": 50,
            "admitted_bytes": 2048,
            "excluded_count": 0,
        },
        "entries": [
            {
                "r2_key": "companions-cache/example/pre.parquet",
                "license_class": "public_domain_state",
                "row_count": 50,
                "parquet_bytes": 2048,
                "parquet_sha256": "b" * 64,
                "adapter_id": "pre_norm_adapter",
                "parser_version": "pre_norm@1.0.0",
                "raw_r2_keys": ["raw/id/pre.csv"],
                "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/raw/id/pre.csv"],
                "entity_grain": "voter_aggregate",
            }
        ],
        "excluded": [],
    }
    live_catalog = {
        "schema_version": "eavs_silver_catalog.v1",
        "bucket": DEFAULT_RAW_BUCKET,
        "release_ordinal": 2,
        "pre_normalized_parquets": pre_norm_payload,
        "families": {
            "tabular": {
                "artifacts": [
                    {
                        "silver_r2_key": live_key,
                        "receipt_r2_key": f"{live_key}.sha256.json",
                        "adapter_id": "tabular_adapter",
                        "parser_version": "tabular@2.0.0",
                        "raw_r2_key_count": 1,
                        "raw_r2_keys": ["raw/id/live.csv"],
                        "raw_r2_keys_truncated": False,
                        "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/raw/id/live.csv"],
                        "entity_grain": "voter_aggregate",
                        "source_trust": "official_or_primary",
                        "parquet_bytes": live_sz,
                        "parquet_sha256": live_sha,
                        "parquet_md5": live_md5,
                        "row_count": 1,
                        "col_count": 2,
                    },
                    {
                        "silver_r2_key": idx_key,
                        "receipt_r2_key": f"{idx_key}.sha256.json",
                        "adapter_id": "cluster_index",
                        "parser_version": "silver_cluster_index.v2",
                        "raw_r2_key_count": 1,
                        "raw_r2_keys": ["manifests/schema_catalog.parquet"],
                        "raw_r2_keys_truncated": False,
                        "source_urls": [
                            f"r2://{DEFAULT_RAW_BUCKET}/manifests/schema_catalog.parquet"
                        ],
                        "entity_grain": "voter_aggregate",
                        "source_trust": "official_or_primary",
                        "parquet_bytes": idx_sz,
                        "parquet_sha256": idx_sha,
                        "parquet_md5": idx_md5,
                        "row_count": 1,
                        "col_count": len(TABULAR_INDEX_COLUMNS),
                    },
                ]
            }
        },
        "derived_families": {},
    }
    client.put_raw("manifests/silver_catalog.v1.json", json.dumps(live_catalog).encode("utf-8"))
    client.put_raw(
        "manifests/seals/silver_release.000002.20261227T000000Z.seal.json",
        b"{}\n",
    )
    prior_lineage = {
        "schema_version": "eavs_silver_lineage.v1",
        "catalog_r2_key": "manifests/silver_catalog.v1.json",
        "visibility": "public",
        "artifact_count": 1,
        "truncated_in_catalog_count": 0,
        "entries": {
            live_key: {
                "silver_r2_key": live_key,
                "receipt_r2_key": f"{live_key}.sha256.json",
                "family": "tabular",
                "adapter_id": "tabular_adapter",
                "parser_version": "tabular@2.0.0",
                "raw_r2_key_count": 1,
                "raw_r2_keys": ["raw/id/live.csv"],
                "raw_r2_keys_truncated": False,
                "truncated_in_catalog": False,
                "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/raw/id/live.csv"],
                "entity_grain": "voter_aggregate",
                "source_trust": "official_or_primary",
                "promoted_from_enclave_sha256": None,
                "remapped_from_r2_key": None,
                "raw_input_sha256_count": 1,
            }
        },
    }
    client.put_raw("manifests/silver_lineage.v1.json", json.dumps(prior_lineage).encode("utf-8"))

    silver_v1 = tmp_path / "silver_v1"
    _make_staged_tabular_parquet(
        silver_v1 / "tabular",
        filename="new_grp__sig_new.parquet",
        raw_key="raw/id/new.csv",
        county="Canyon",
        votes=30,
    )
    # Record exact source tree before dry-run (note: no _tabular_cluster_index.parquet yet!).
    before_snap = _snapshot_tree(silver_v1)

    sc_path = _write_schema_catalog(
        tmp_path / "schema_catalog.parquet",
        ["raw/id/new.csv", "raw/id/pre.csv", "companions-cache/example/pre.parquet"],
    )
    out_dir = tmp_path / "dry_out"
    out_cat = out_dir / "silver_catalog.dry.v1.json"

    tmp_root = Path(tempfile.gettempdir())
    before_sim_dirs = {p.name for p in tmp_root.glob("silver_dry_run_merge_*")}

    res = publish_silver_release(
        silver_v1_root=silver_v1,
        schema_catalog_path=sc_path,
        out_catalog_path=out_cat,
        client=client,
        dry_run=True,
        merge_live=True,
        auto_shard=True,
        auto_rebuild_indexes=True,
        run_odcs_gate=False,
    )

    after_sim_dirs = {p.name for p in tmp_root.glob("silver_dry_run_merge_*")}
    assert after_sim_dirs == before_sim_dirs
    assert _snapshot_tree(silver_v1) == before_snap
    assert client.write_ops == []
    assert any(op == "list_objects" for op, _ in client.read_ops)
    assert any(key == idx_key for _, key in client.read_ops)

    assert res["dry_run"] is True
    assert res["merge_live"] is True
    assert res["release_ordinal"] == 3
    assert res["seal_preview"]["release_ordinal"] == 3
    assert res["merged_index_families"] == ["tabular"]
    assert res["carried_forward_count"] == 1
    assert res["summary"]["total_silver_parquets"] == 3
    assert res["summary"]["pre_normalized_parquet_count"] == 1

    cat_doc = json.loads(out_cat.read_text(encoding="utf-8"))
    assert cat_doc["release_ordinal"] == 3
    assert cat_doc["pre_normalized_parquets"]["summary"]["admitted_count"] == 1
    tab_arts = {a["silver_r2_key"]: a for a in cat_doc["families"]["tabular"]["artifacts"]}
    assert set(tab_arts) == {
        live_key,
        "silver/v1/tabular/new_grp__sig_new.parquet",
        idx_key,
    }
    assert tab_arts[idx_key]["row_count"] == 2

    lineage_doc = json.loads((out_dir / "silver_lineage.v1.json").read_text(encoding="utf-8"))
    assert set(lineage_doc["entries"]) == set(tab_arts)


def test_dry_run_merge_live_empty_bucket_stays_read_only(tmp_path: Path) -> None:
    client = _ReadOnlyMockR2Client()
    silver_v1 = tmp_path / "silver_v1"
    _make_staged_tabular_parquet(
        silver_v1 / "tabular",
        filename="only_grp__sig_only.parquet",
        raw_key="raw/id/only.csv",
        county="Boise",
        votes=12,
    )
    before_snap = _snapshot_tree(silver_v1)
    sc_path = _write_schema_catalog(tmp_path / "sc.parquet", ["raw/id/only.csv"])
    out_cat = tmp_path / "out" / "catalog.json"

    res = publish_silver_release(
        silver_v1_root=silver_v1,
        schema_catalog_path=sc_path,
        out_catalog_path=out_cat,
        client=client,
        dry_run=True,
        merge_live=True,
        auto_shard=True,
        auto_rebuild_indexes=True,
        run_odcs_gate=False,
    )
    assert client.write_ops == []
    assert _snapshot_tree(silver_v1) == before_snap
    assert res["release_ordinal"] == 1
    assert res["merged_index_families"] == []
    assert res["carried_forward_count"] == 0
    assert res["summary"]["total_silver_parquets"] == 2


def test_public_merge_checks_ordinary_derived_and_truncated_sources(tmp_path: Path) -> None:
    """Exercise release 3 -> 4 with hidden, quarantined and unverifiable inputs."""
    client = _ReadOnlyMockR2Client()
    clear_key = "raw/tx/counts.csv"
    restricted = "raw/fetched-tier-bc/pa_voter_file/report.csv"
    held = "raw/tx/pending.csv"
    old: dict[str, Any] = {"release_ordinal": 3, "families": {}, "derived_families": {}}
    prior: dict[str, Any] = {}

    def seed(name: str, keys: list[str], *, derived: bool = False, **extra: Any) -> str:
        family = "derived" if derived else "tabular"
        key = f"silver/v1/{family}/{name}.parquet"
        sha, md5, size = client.put_raw(key, b"synthetic prior artifact")
        art = dict(
            silver_r2_key=key,
            receipt_r2_key=f"{key}.sha256.json",
            adapter_id="tabular",
            parser_version="v1",
            row_count=7,
            parquet_bytes=size,
            parquet_sha256=sha,
            parquet_md5=md5,
            raw_r2_keys=keys,
            **extra,
        )
        section = old["derived_families" if derived else "families"]
        section.setdefault(family, {"artifacts": []})["artifacts"].append(art)
        return key

    keep = seed("keep", [clear_key])
    denied = seed("restricted", [clear_key, restricted])
    pending = seed("pending", [held], derived=True)
    latched = seed("latched", ["raw/tx/reviewed.csv"])
    client.put_raw(
        "manifests/raw_archive_manifest.v1.json",
        json.dumps(
            {
                "objects": [
                    {"r2_key": "raw/tx/reviewed.csv", "disposition": "ring1_enclave_permanent"}
                ]
            }
        ).encode(),
    )
    partial = seed("partial", [clear_key], raw_r2_keys_truncated=True, raw_r2_key_count=2)
    concealed = seed("masked", [clear_key], raw_r2_keys_truncated=True, raw_r2_key_count=2)
    prior[concealed] = dict(
        silver_r2_key=concealed,
        raw_r2_key_count=2,
        raw_r2_keys=[clear_key, restricted],
        raw_r2_keys_truncated=False,
    )
    legacy = seed("legacy", [])
    client.put_raw(
        f"{legacy}.sha256.json",
        json.dumps({"raw_sha256": {"raw/pa/2024_Deficiency_List.pdf": "a" * 64}}).encode(),
    )
    client.put_raw("manifests/silver_catalog.v1.json", json.dumps(old).encode())
    client.put_raw("manifests/silver_lineage.v1.json", json.dumps({"entries": prior}).encode())
    idx_key = "silver/v1/tabular/_tabular_cluster_index.parquet"
    client.put_raw(
        idx_key,
        _make_cluster_index_bytes(
            [
                dict(
                    source_group="group",
                    header_sig="s",
                    silver_r2_key=denied,
                    parquet_sha256="a" * 64,
                    parquet_bytes=1,
                    row_count=7,
                    col_count=2,
                    source_file_count=1,
                    source_r2_keys_json=json.dumps([restricted]),
                ),
            ],
            silver_r2_key=idx_key,
        ),
    )
    root = tmp_path / "staged"
    staged = _make_staged_tabular_parquet(
        root / "tabular", filename="new.parquet", raw_key=clear_key, county="Test", votes=120
    )
    schema = _write_schema_catalog(tmp_path / "sc.parquet", [clear_key, held])
    df = pd.read_parquet(schema)
    df.loc[df.r2_key == held, "quarantine_reason"] = "incomplete review"
    df.to_parquet(schema, index=False)
    out = tmp_path / "report/silver_catalog.v1.json"
    result = publish_silver_release(
        silver_v1_root=root,
        schema_catalog_path=schema,
        out_catalog_path=out,
        client=client,
        dry_run=True,
        merge_live=True,
        run_odcs_gate=False,
    )
    assert client.write_ops == []
    assert result["release_ordinal"] == 4
    assert result["carried_forward_count"] == 1
    catalog = json.loads(out.read_text(encoding="utf-8"))
    exclusions = catalog["carry_forward_exclusions"]
    assert {e["silver_r2_key"]: e["reason"] for e in exclusions} == {
        denied: "ring1_enclave_permanent",
        pending: "quarantine_unreviewed",
        latched: "ring1_enclave_permanent",
        partial: "raw_r2_keys_truncated",
        concealed: "ring1_enclave_permanent",
        legacy: "ring1_enclave_permanent",
    }
    assert sum(e["row_count"] for e in exclusions) == 42
    assert result["carry_forward_exclusions"] == exclusions
    assert restricted not in json.dumps(catalog)
    assert not catalog["derived_families"]
    arts = {a["silver_r2_key"]: a for a in catalog["families"]["tabular"]["artifacts"]}
    assert set(arts) == {keep, idx_key, f"silver/v1/tabular/{staged.name}"}
    assert arts[idx_key]["row_count"] == 1
    assert catalog["summary"]["total_silver_rows"] == 9
    lineage = json.loads((out.parent / "silver_lineage.v1.json").read_text(encoding="utf-8"))
    assert set(lineage["entries"]) == set(arts)


def test_public_merge_without_receipts_excludes_incomplete_or_held_siblings() -> None:
    """Direct catalog merges have no client to fill in truncated or missing sources."""
    clean = "raw/tx/counts.csv"
    cases = {
        "ok": {"raw_r2_keys": [clean]},
        "review": {"raw_r2_keys": [clean], "allow_public_silver": False},
        "blocked": {"raw_r2_keys": [clean, "raw/pa/2024_Deficiency_List.pdf"]},
        "truncated": {"raw_r2_keys": [clean], "raw_r2_keys_truncated": True},
        "short": {"raw_r2_keys": [clean], "raw_r2_key_count": 2},
        "unknown": {},
    }
    keys = {name: f"silver/v1/tabular/{name}.parquet" for name in cases}
    md5 = "a" * 32
    arts = [
        {"silver_r2_key": keys[name], "parquet_md5": md5, "row_count": 1, **fields}
        for name, fields in cases.items()
    ]
    live = {"families": {"tabular": {"artifacts": arts}}}
    before = json.dumps(live)
    catalog: dict[str, Any] = {}
    carried = _merge_live_catalog_entries(
        catalog,
        live_catalog=live,
        existing_objects={k: R2ObjectInfo(key=k, size=1, etag=md5) for k in keys.values()},
        staged_keys=set(),
        staged_base_keys=set(),
        explicit_prune_keys=set(),
    )
    assert carried == [keys["ok"]]
    assert {e["silver_r2_key"]: e["reason"] for e in catalog["carry_forward_exclusions"]} == {
        keys["review"]: "quarantine_unreviewed",
        keys["blocked"]: "ring1_enclave_permanent",
        keys["truncated"]: "raw_r2_keys_truncated",
        keys["short"]: "raw_r2_keys_truncated",
        keys["unknown"]: "missing_raw_sources",
    }
    assert catalog["summary"]["total_silver_rows"] == 1
    assert json.dumps(live) == before
