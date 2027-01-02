"""Offline tests for `privacy_tombstones.json`, `publish_tombstones.py`, and `publish.py` hooks."""

from __future__ import annotations

from dataclasses import replace
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
from threading import Thread

import httpx
import pytest
from test_publish_cas import stage_release

import publish
import publish_tombstones as pt

_LIVE_RELEASE = "2310f20b8e9df5c15bcd20b47aa5cf6a7ed7f6b11ca2cb055fbf51f42cbefac8"
_SHA_A = "a" * 64
_SHA_B = "b" * 64
_KEY_A = f"data/objects/{_SHA_A}/sample_a.parquet"
_KEY_B = "data/external/sample/sample_b.parquet"


def _entry(
    *,
    remote_key: str = _KEY_A,
    digest: str = _SHA_A,
    table: str = "sample_a",
    issue_ref: str = "V4-10-B1",
    reason: str = "Superseded pre-remediation object.",
    superseded_by_release: str = _LIVE_RELEASE,
) -> dict[str, str]:
    return {
        "remote_key": remote_key,
        "sha256": digest,
        "table": table,
        "issue_ref": issue_ref,
        "reason": reason,
        "superseded_by_release": superseded_by_release,
    }


def _write_registry(path: Path, entries: list[dict[str, str]], **overrides: object) -> Path:
    payload: dict[str, object] = {
        "schema_version": pt.SCHEMA_VERSION,
        "bucket": "dad-spicygov",
        "public_base_url": "https://dad.spicygov.ai",
        "tombstones": entries,
    } | overrides
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_real_privacy_tombstones_registry_validates_and_includes_required_shas() -> None:
    tombstones = pt.load_tombstones(pt.TOMBSTONES_PATH)
    assert len(tombstones) == 17
    keys = [item.remote_key for item in tombstones]
    assert len(keys) == len(set(keys))
    sha_prefixes = {item.sha256[:8] for item in tombstones}
    # All 6 named V4-10-B1 / V4-11-B1 object SHAs, earlier funnel/external SHAs, and 2 dd-9l5y CVR SHAs.
    required_prefixes = {
        "02766a59",
        "80433320",
        "f8902e6e",
        "af347afd",
        "79192d52",
        "f0aa81b2",
        "823474f3",
        "8f5dfdb0",
        "127b9d96",
        "b0b33ba2",
        "b35ab3ba",
        "cc3da47b",
        "04b0f284",
        "0fc86e02",
        "88fe2823",
        "06428b8f",
        "90e9ec9d",
    }
    assert required_prefixes <= sha_prefixes
    assert all(item.remote_key.startswith("data/") for item in tombstones)
    assert all(len(item.sha256) == 64 and item.reason.strip() for item in tombstones)
    assert all("fl_2012_2016_evid_5min_checkins" not in item.remote_key for item in tombstones)


@pytest.mark.parametrize(
    ("entries", "overrides", "match"),
    [
        ([_entry(), _entry()], {}, "duplicates"),
        ([_entry(remote_key="data/../secret.parquet")], {}, "canonical relative key"),
        ([_entry(remote_key="/data/objects/a/b.parquet")], {}, "safe 'data/...' key"),
        ([_entry(remote_key="data/objects//b.parquet")], {}, "canonical relative key"),
        ([_entry(remote_key="data\\objects\\a.parquet")], {}, "safe 'data/...' key"),
        ([_entry(remote_key="ddk-catalogs/eavs-clc/current.json")], {}, "safe 'data/...' key"),
        ([_entry(remote_key="data/objects/*/b.parquet")], {}, "safe 'data/...' key"),
        ([_entry(remote_key="data/objects/a.parquet?v=1")], {}, "safe 'data/...' key"),
        ([_entry(remote_key="data/objects/a.parquet#frag")], {}, "safe 'data/...' key"),
        ([_entry(remote_key="data/objects/%2e%2e/b.parquet")], {}, "safe 'data/...' key"),
        ([_entry(digest="BADSHA")], {}, "64 lowercase hex"),
        ([_entry(digest="A" * 64)], {}, "64 lowercase hex"),
        ([_entry(superseded_by_release="not-a-release")], {}, "64 lowercase hex"),
        ([_entry(reason="   ")], {}, "reason must be a non-empty string"),
        ([_entry(table="")], {}, "table must be a non-empty string"),
        ([_entry(issue_ref="")], {}, "issue_ref must be a non-empty string"),
        ([], {"schema_version": "wrong.v0"}, "Unsupported tombstone schema_version"),
        ([], {"bucket": "bad/bucket"}, "Invalid bucket name"),
        ([], {"public_base_url": "ftp://example.invalid"}, "Invalid public_base_url"),
    ],
)
def test_load_tombstones_fails_closed_on_invalid_registries(
    tmp_path: Path, entries: list[dict[str, str]], overrides: dict[str, object], match: str
) -> None:
    path = _write_registry(tmp_path / "bad.json", entries, **overrides)
    with pytest.raises(ValueError, match=match):
        pt.load_tombstones(path)


def test_load_tombstones_rejects_malformed_json(tmp_path: Path) -> None:
    bad = tmp_path / "malformed.json"
    bad.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(ValueError, match="Unreadable tombstone registry"):
        pt.load_tombstones(bad)
    non_list = _write_registry(tmp_path / "non_list.json", [], tombstones={})
    with pytest.raises(TypeError, match="JSON list"):
        pt.load_tombstones(non_list)


def test_check_no_tombstoned_members_blocks_key_and_sha_matches() -> None:
    tombstones = (pt.PrivacyTombstone(**_entry()),)
    assert (
        pt.check_no_tombstoned_members(
            [{"table_name": "ok", "members": [{"remote_key": _KEY_B, "sha256": _SHA_B}]}],
            tombstones,
        )
        == []
    )
    key_hits = pt.check_no_tombstoned_members(
        [{"table_name": "reused_key", "members": [{"remote_key": _KEY_A, "sha256": _SHA_B}]}],
        tombstones,
    )
    assert len(key_hits) == 1 and "remote_key" in key_hits[0] and _KEY_A in key_hits[0]
    sha_hits = pt.check_no_tombstoned_members(
        [{"table_name": "renamed_copy", "members": [{"remote_key": _KEY_B, "sha256": _SHA_A}]}],
        tombstones,
    )
    assert len(sha_hits) == 1 and "sha256" in sha_hits[0] and _SHA_A in sha_hits[0]

    encoded_key = _KEY_A.replace("m", "%6d", 1)
    for member, expected in (
        ({"remote_key": f"/{_KEY_A}", "sha256": _SHA_B}, "remote_key"),
        ({"remote_key": _KEY_A.replace("/", "//"), "sha256": _SHA_B}, "remote_key"),
        ({"remote_key": encoded_key, "sha256": _SHA_B}, "remote_key"),
        (
            {
                "remote_key": _KEY_B,
                "url": f"https://dad.spicygov.ai/{encoded_key}",
                "sha256": _SHA_B,
            },
            "url",
        ),
        ({"remote_key": _KEY_B, "sha256": _SHA_A.upper()}, "sha256"),
        ({"remote_key": "data/objects/..%2fsecret.parquet", "sha256": _SHA_B}, "Path traversal"),
    ):
        hits = pt.check_no_tombstoned_members(
            [{"table_name": "t", "members": [member]}], tombstones
        )
        assert any(expected in err for err in hits), f"expected {expected!r} in {hits!r}"


@pytest.mark.parametrize(
    ("head_status", "get_status", "expect_errors"),
    [
        (404, 404, 0),
        (200, 404, 1),
        (404, 200, 1),
        (404, 206, 1),
        (404, 416, 1),
        (403, 404, 1),
        (404, 403, 1),
        (301, 404, 1),
        (500, 500, 2),
    ],
)
def test_verify_tombstones_absent_requires_404_on_both_head_and_get(
    head_status: int, get_status: int, expect_errors: int
) -> None:
    seen: list[tuple[str, str, dict[str, str]]] = []

    def fake_transport(method, url, headers, body, timeout):
        seen.append((method, url, headers))
        return (head_status if method == "HEAD" else get_status), {}, b""

    errors = pt.verify_tombstones_absent(
        (pt.PrivacyTombstone(**_entry()),),
        base_url="https://dad.spicygov.ai",
        transport=fake_transport,
    )
    assert len(errors) == expect_errors
    assert [method for method, _, _ in seen] == ["HEAD", "GET"]
    for method, url, headers in seen:
        assert url == f"https://dad.spicygov.ai/{_KEY_A}"
        assert headers["Cache-Control"] == "no-cache"
        assert headers["User-Agent"] == pt.USER_AGENT
        if method == "GET":
            assert headers["Range"] == "bytes=0-15"
        else:
            assert "Range" not in headers


def test_verify_tombstones_absent_default_probe_streams_range_without_body_read() -> None:
    seen: list[tuple[str, str | None]] = []
    status = {"get": 206}

    class RangeHandler(BaseHTTPRequestHandler):
        def do_HEAD(self) -> None:
            seen.append(("HEAD", self.headers.get("Range")))
            self.send_response(404)
            self.end_headers()

        def do_GET(self) -> None:
            seen.append(("GET", self.headers.get("Range")))
            code = status["get"]
            self.send_response(code)
            if code == 206:
                self.send_header("Content-Range", "bytes 0-15/1000")
                self.send_header("Content-Length", "16")
                self.end_headers()
                self.wfile.write(b"0123456789abcdef")
            elif code == 200:
                self.send_header("Content-Length", str(64 * 1024 * 1024))
                self.end_headers()
            else:
                self.end_headers()

        def log_message(self, *args: object) -> None:
            pass

    item = (pt.PrivacyTombstone(**_entry()),)
    with ThreadingHTTPServer(("127.0.0.1", 0), RangeHandler) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{server.server_port}"
            errs_206 = pt.verify_tombstones_absent(item, base_url=url)
            assert len(errs_206) == 1 and "HTTP 206 != 404" in errs_206[0]
            status["get"] = 200
            errs_200 = pt.verify_tombstones_absent(item, base_url=url)
            assert len(errs_200) == 1 and "HTTP 200 != 404" in errs_200[0]
            status["get"] = 404
            assert pt.verify_tombstones_absent(item, base_url=url) == []
        finally:
            server.shutdown()
    assert seen == [
        ("HEAD", None),
        ("GET", "bytes=0-15"),
        ("HEAD", None),
        ("GET", "bytes=0-15"),
        ("HEAD", None),
        ("GET", "bytes=0-15"),
    ]


def test_verify_tombstones_absent_fails_closed_on_transport_error() -> None:
    def boom(method, url, headers, body, timeout):
        raise httpx.ConnectError("offline")

    errors = pt.verify_tombstones_absent(
        (pt.PrivacyTombstone(**_entry()),), base_url="https://dad.spicygov.ai", transport=boom
    )
    assert len(errors) == 2 and all("ConnectError" in err for err in errors)


def test_purge_tombstones_refuses_live_overlap_and_verifies_post_delete() -> None:
    item = pt.PrivacyTombstone(**_entry())
    deleted: list[str] = []
    purged: list[list[str]] = []

    for live_keys, live_shas in ((set(), {_SHA_B}), ({_KEY_B}, set())):
        with pytest.raises(ValueError, match="must be non-empty"):
            pt.purge_tombstones(
                (item,),
                live_member_keys=live_keys,
                live_member_sha256s=live_shas,
                delete_object=deleted.append,
                public_verify=lambda _items: [],
                cdn_purge=purged.append,
                dry_run=True,
            )

    encoded_key = _KEY_A.replace("m", "%6d", 1)
    for live_keys, live_shas in (
        ({_KEY_A}, {_SHA_B}),
        ({f"/{_KEY_A}"}, {_SHA_B}),
        ({_KEY_A.replace("/", "//")}, {_SHA_B}),
        ({encoded_key}, {_SHA_B}),
        ({_KEY_B}, {_SHA_A}),
        ({_KEY_B}, {_SHA_A.upper()}),
    ):
        with pytest.raises(ValueError, match="live release still references"):
            pt.purge_tombstones(
                (item,),
                live_member_keys=live_keys,
                live_member_sha256s=live_shas,
                delete_object=deleted.append,
                public_verify=lambda _items: [],
                cdn_purge=purged.append,
                dry_run=True,
            )
    assert deleted == [] and purged == []

    dry = pt.purge_tombstones(
        (item,),
        live_member_keys={_KEY_B},
        live_member_sha256s={_SHA_B},
        delete_object=deleted.append,
        public_verify=lambda _items: ["should not run"],
        cdn_purge=purged.append,
        dry_run=True,
    )
    assert dry == {
        "dry_run": True,
        "would_delete": [_KEY_A],
        "deleted": [],
        "cdn_purged": False,
        "verification_errors": [],
    }
    assert deleted == [] and purged == []

    # Post-delete still seeing 200 fails closed.
    with pytest.raises(RuntimeError, match="public verification failed"):
        pt.purge_tombstones(
            (item,),
            live_member_keys={_KEY_B},
            live_member_sha256s={_SHA_B},
            delete_object=deleted.append,
            public_verify=lambda _items: ["GET returned HTTP 200"],
            cdn_purge=purged.append,
            dry_run=False,
        )
    assert deleted == [_KEY_A] and purged == [[_KEY_A]]

    deleted.clear()
    purged.clear()
    ok = pt.purge_tombstones(
        (item,),
        live_member_keys={_KEY_B},
        live_member_sha256s={_SHA_B},
        delete_object=deleted.append,
        public_verify=lambda _items: [],
        cdn_purge=purged.append,
        dry_run=False,
    )
    assert ok["deleted"] == [_KEY_A] and ok["cdn_purged"] is True
    assert deleted == [_KEY_A] and purged == [[_KEY_A]]


def test_credential_builders_fail_closed_without_echoing_secrets() -> None:
    with pytest.raises(RuntimeError, match="Missing R2 delete credentials"):
        pt._build_r2_deleter("dad-spicygov", env={})
    with pytest.raises(ValueError, match="invalid header characters") as exc:
        pt._build_r2_deleter(
            "dad-spicygov", env={"R2_ADMIN_TOKEN": "bad\ntoken", "CLOUDFLARE_ACCOUNT_ID": "acct"}
        )
    assert "bad\ntoken" not in str(exc.value)
    assert pt._build_cdn_purger("https://dad.spicygov.ai", env={}) is None
    with pytest.raises(ValueError, match="invalid header characters") as cdn_exc:
        pt._build_cdn_purger(
            "https://dad.spicygov.ai",
            env={"CLOUDFLARE_ZONE_ID": "zone", "CLOUDFLARE_API_TOKEN": "sec\rret"},
        )
    assert "sec\rret" not in str(cdn_exc.value)
    s3_deleter = pt._build_r2_deleter(
        "dad-spicygov",
        env={
            "R2_ENDPOINT": "https://r2.example.invalid",
            "R2_ACCESS_KEY_ID": "test-ak",
            "R2_SECRET_ACCESS_KEY": "test-sk",
        },
    )
    assert callable(s3_deleter)


def test_publish_copies_blocks_tombstoned_live_member_and_runs_post_publish_hook(
    tmp_path: Path,
) -> None:
    storage, built, inputs = stage_release(tmp_path)
    built_sha = sha256((built / "dim_state.parquet").read_bytes()).hexdigest()
    built_key = f"data/objects/{built_sha}/dim_state.parquet"

    # 1. Block candidate publish when registry matches replacement member by remote_key or sha256.
    for idx, entry in enumerate(
        (
            _entry(remote_key=built_key, digest=_SHA_B),
            _entry(remote_key=_KEY_B, digest=built_sha),
        )
    ):
        reg = _write_registry(tmp_path / f"block_{idx}.json", [entry])
        with pytest.raises(SystemExit, match="tombstoned privacy objects"):
            publish.publish_copies(
                storage,
                built,
                tmp_path / f"out_{idx}",
                [],
                {},
                inputs=replace(inputs, tombstones_path=reg),
            )
    assert not list(storage.root.iterdir())

    # 2. Disjoint registry triggers pre-upload DI hook and fails closed with zero writes.
    clean_reg = _write_registry(tmp_path / "clean.json", [_entry()])
    hook_calls: list[tuple[pt.PrivacyTombstone, ...]] = []
    writes: list[str] = []

    class SpyRehearsal(publish.Rehearsal):
        def put_bytes(self, key, data, **options):
            writes.append(key)
            return super().put_bytes(key, data, **options)

    spy_storage = SpyRehearsal(storage.root, online=storage.online)

    def failing_hook(items):
        hook_calls.append(tuple(items))
        return [f"GET {_KEY_A} HTTP 206 != 404"]

    with pytest.raises(SystemExit, match="Privacy tombstone check failed before upload"):
        publish.publish_copies(
            spy_storage,
            built,
            tmp_path / "out_fail_hook",
            [],
            {},
            inputs=replace(inputs, tombstones_path=clean_reg, verify_tombstones=failing_hook),
        )
    assert len(hook_calls) == 1 and hook_calls[0][0].remote_key == _KEY_A
    assert writes == [] and not list(spy_storage.root.iterdir())

    # 3. Clean pre-upload hook succeeds on a fresh rehearsal.
    fresh_storage, fresh_built, fresh_inputs = stage_release(tmp_path / "ok")
    ok_calls: list[int] = []
    publish.publish_copies(
        fresh_storage,
        fresh_built,
        tmp_path / "ok_out",
        [],
        {},
        inputs=replace(
            fresh_inputs,
            tombstones_path=clean_reg,
            verify_tombstones=lambda items: (ok_calls.append(len(items)), [])[1],
        ),
    )
    assert ok_calls == [1]


def test_publish_copies_runs_tombstone_probe_for_non_r2s3_remote_adapter_before_write(
    tmp_path: Path,
) -> None:
    storage, built, inputs = stage_release(tmp_path)
    clean_reg = _write_registry(tmp_path / "remote.json", [_entry()])
    seen: list[tuple[str, str | None]] = []
    get_status = {"code": 206}

    class TombstoneServer(BaseHTTPRequestHandler):
        def do_HEAD(self) -> None:
            seen.append(("HEAD", self.headers.get("Range")))
            self.send_response(404)
            self.end_headers()

        def do_GET(self) -> None:
            seen.append(("GET", self.headers.get("Range")))
            self.send_response(get_status["code"])
            self.end_headers()

        def log_message(self, *args: object) -> None:
            pass

    class CustomRemoteStorage:
        """Remote-shaped ObjectStoragePort not subclassing LocalFilesystem or R2S3."""

        thread_safe = True

        def __init__(self, backing) -> None:
            self._backing = backing
            self.bucket = "test-remote"
            self.endpoint_url = "https://remote.example.invalid"
            self.writes: list[str] = []

        def get_bytes(self, key: str, **options: object) -> bytes:
            return self._backing.get_bytes(key, **options)

        def head_object(self, key: str) -> dict[str, object]:
            return self._backing.head_object(key)

        def put_bytes(self, key: str, data: bytes, **options: object) -> dict[str, object]:
            self.writes.append(key)
            return self._backing.put_bytes(key, data, **options)

    with ThreadingHTTPServer(("127.0.0.1", 0), TombstoneServer) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{server.server_port}"
            settings = inputs.settings | {"destination": {"properties": {"public_base_url": url}}}
            # Local/offline rehearsal skips HTTP probing when verify_tombstones is None.
            publish.publish_copies(
                storage,
                built,
                tmp_path / "local_out",
                [],
                {},
                inputs=replace(inputs, settings=settings, tombstones_path=clean_reg),
            )
            assert seen == []

            # Custom non-R2S3 remote adapter MUST run pre-upload probe and stop before writing.
            remote_root = tmp_path / "remote_store"
            remote_storage, remote_built, remote_inputs = stage_release(remote_root)
            remote = CustomRemoteStorage(remote_storage)
            remote_settings = remote_inputs.settings | {
                "destination": {"properties": {"public_base_url": url}}
            }
            with pytest.raises(SystemExit, match="Privacy tombstone check failed before upload"):
                publish.publish_copies(
                    remote,
                    remote_built,
                    remote_root / "out_fail",
                    [],
                    {},
                    inputs=replace(
                        remote_inputs, settings=remote_settings, tombstones_path=clean_reg
                    ),
                )
            assert remote.writes == []
            assert seen == [("HEAD", None), ("GET", "bytes=0-15")]

            # Once HEAD and ranged GET both return 404, upload proceeds.
            seen.clear()
            get_status["code"] = 404
            publish.publish_copies(
                remote,
                remote_built,
                remote_root / "out_ok",
                [],
                {},
                inputs=replace(remote_inputs, settings=remote_settings, tombstones_path=clean_reg),
            )
            assert seen == [("HEAD", None), ("GET", "bytes=0-15")]
            assert len(remote.writes) > 0
        finally:
            server.shutdown()


def test_restore_blocks_rollback_to_tombstoned_release(tmp_path: Path) -> None:
    from test_publish_cas import state_bytes

    storage, built, inputs = stage_release(tmp_path)
    clean_reg = _write_registry(tmp_path / "clean.json", [_entry()])
    publish.publish_copies(
        storage,
        built,
        tmp_path / "out_1",
        [],
        {},
        inputs=replace(inputs, tombstones_path=clean_reg),
    )
    first_id = json.loads(storage.get_bytes(publish.POINTER))["release_id"]
    first_manifest, _ = publish.release(storage, first_id)
    dim_member = first_manifest["logical_tables"][0]["members"][0]

    # Publish a second release so first_id is a real, lock-pinned prior release on disk.
    (built / "dim_state.parquet").write_bytes(state_bytes(version="next", state_full="Ohio"))
    publish.publish_copies(
        storage,
        built,
        tmp_path / "out_2",
        [],
        {},
        inputs=replace(inputs, tombstones_path=clean_reg),
    )
    pointer_before = storage.get_bytes(publish.POINTER)
    assert json.loads(pointer_before)["release_id"] != first_id

    for idx, entry in enumerate(
        (
            _entry(remote_key=dim_member["remote_key"], digest=_SHA_B),
            _entry(remote_key=_KEY_B, digest=dim_member["sha256"]),
        )
    ):
        reg = _write_registry(tmp_path / f"restore_block_{idx}.json", [entry])
        with pytest.raises(SystemExit, match="Nothing was restored. Release references tombstoned"):
            publish.restore(storage, first_id, tombstones_path=reg)
        assert storage.get_bytes(publish.POINTER) == pointer_before

    # Disjoint registry allows rollback normally.
    publish.restore(storage, first_id, tombstones_path=clean_reg)
    assert json.loads(storage.get_bytes(publish.POINTER))["release_id"] == first_id


def test_restore_forwards_catalog_contracts_to_check_mail_disparities(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pyarrow as pa
    import pyarrow.parquet as pq

    import publish_gates

    storage, built, inputs = stage_release(tmp_path)
    clean_reg = _write_registry(tmp_path / "clean.json", [_entry()])
    publish.publish_copies(
        storage,
        built,
        tmp_path / "out_1",
        [],
        {},
        inputs=replace(inputs, tombstones_path=clean_reg),
    )
    prior_id = json.loads(storage.get_bytes(publish.POINTER))["release_id"]
    pointer_before = storage.get_bytes(publish.POINTER)
    storage.put_bytes(publish.saved_pointer(prior_id), pointer_before)

    # Plant a non-_k11-named table whose catalog contract declares *_k11 columns with count < 11.
    out = pa.BufferOutputStream()
    pq.write_table(
        pa.Table.from_pylist(
            [
                {
                    "county_fips_2022": "12001",
                    "election_year": 2024,
                    "voting_date": "2024-11-05",
                    "bucket_hour_local": 8,
                    "total_checkins": 5,
                    "group_a_k11": 5,
                    "group_b_k11": 0,
                }
            ]
        ),
        out,
    )
    raw = out.getvalue().to_pybytes()
    digest = sha256(raw).hexdigest()
    key = f"data/objects/{digest}/county_hourly_activity.parquet"
    storage.put_bytes(key, raw)

    manifest_entry = {
        "table_name": "county-hourly-activity",
        "partition_keys": [],
        "members": [{"remote_key": key, "sha256": digest, "size": len(raw), "rows": 1}],
    }
    # Without contract forwarding, check_mail_disparities skips this non-_k11-named table.
    publish_gates.check_mail_disparities([manifest_entry], {}, storage.get_bytes)

    schema_def = {
        "name": "county_hourly_activity",
        "properties": [
            {"name": "total_checkins", "physicalType": "integer"},
            {"name": "group_a_k11", "physicalType": "integer"},
            {"name": "group_b_k11", "physicalType": "integer"},
        ],
    }
    prior = {
        "manifest": {"logical_tables": [manifest_entry]},
        "catalog": {
            "datasets": [
                {
                    "alias": "county-hourly-activity",
                    "status": "active",
                    "title": "County hourly activity",
                    "definition": {
                        "object": "county_hourly_activity",
                        "contractId": "urn:test:contract:county-hourly-activity",
                        "version": "1.0.0",
                    },
                    "contract": {"description": {"purpose": "Test wide table."}},
                }
            ],
            "extensions": {
                publish.ASSEMBLY: {"datasetDefinitions": {"county-hourly-activity": schema_def}}
            },
        },
    }
    seen_tables: list[list[dict]] = []
    real_check = publish.check_mail_disparities

    def spy_check(tables, replacements, read):
        seen_tables.append(tables)
        return real_check(tables, replacements, read)

    monkeypatch.setattr(publish, "verify_http_consumer_readback", lambda *a, **kw: prior)
    monkeypatch.setattr(publish, "check_mail_disparities", spy_check)
    with pytest.raises(SystemExit, match="wide_k11_small_count_below_k11"):
        publish.restore(storage, prior_id, tombstones_path=clean_reg)

    # Prior manifest was not mutated, pointer was not swapped, and contract schema was forwarded.
    assert "contract" not in manifest_entry and "contract_object" not in manifest_entry
    assert storage.get_bytes(publish.POINTER) == pointer_before
    assert len(seen_tables) == 1
    forwarded = seen_tables[0][0]
    assert forwarded["contract_object"] == "county_hourly_activity"
    assert [p["name"] for p in forwarded["contract"]["schema"][0]["properties"]] == [
        "total_checkins",
        "group_a_k11",
        "group_b_k11",
    ]


def test_fetch_live_member_sets_validates_pointer_digest_and_non_empty() -> None:
    manifest = {
        "release_id": _LIVE_RELEASE,
        "logical_tables": [
            {
                "table_name": "ok",
                "members": [{"remote_key": f"/{_KEY_B}", "sha256": _SHA_B.upper()}],
            }
        ],
    }
    man_bytes = json.dumps(manifest).encode("utf-8")
    man_sha = sha256(man_bytes).hexdigest()
    man_key = f"ddk-catalogs/eavs-clc/releases/{_LIVE_RELEASE}/catalog/release.manifest.json"
    ptr_bytes = json.dumps(
        {
            "release_id": _LIVE_RELEASE,
            "release_manifest": {"remote_key": man_key, "sha256": man_sha},
        }
    ).encode("utf-8")
    ptr_min = json.dumps({"release_id": _LIVE_RELEASE}).encode("utf-8")
    seen_header_ids: list[int] = []

    def serve(responses: dict[str, tuple[int, bytes]]):
        def transport(method, url, headers, body, timeout):
            seen_header_ids.append(id(headers))
            path = url.split("https://dad.spicygov.ai/", 1)[1]
            status, payload = responses.get(path, (404, b""))
            return status, {}, payload

        return transport

    rid, keys, shas = pt.fetch_live_member_sets(
        base_url="https://dad.spicygov.ai",
        pointer_key="ddk-catalogs/eavs-clc/current.json",
        release_prefix="ddk-catalogs/eavs-clc/releases",
        transport=serve(
            {"ddk-catalogs/eavs-clc/current.json": (200, ptr_bytes), man_key: (200, man_bytes)}
        ),
    )
    assert rid == _LIVE_RELEASE and keys == {_KEY_B} and shas == {_SHA_B}
    assert len(seen_header_ids) == 2 and seen_header_ids[0] != seen_header_ids[1]

    assert pt.fetch_live_member_sets(
        base_url="https://dad.spicygov.ai",
        pointer_key="ddk-catalogs/eavs-clc/current.json",
        release_prefix="ddk-catalogs/eavs-clc/releases",
        transport=serve(
            {"ddk-catalogs/eavs-clc/current.json": (200, ptr_min), man_key: (200, man_bytes)}
        ),
    )[1] == {_KEY_B}

    bad_cases = [
        ({"ddk-catalogs/eavs-clc/current.json": (503, b"")}, "Failed to read live"),
        (
            {
                "ddk-catalogs/eavs-clc/current.json": (
                    200,
                    json.dumps({"release_id": "../bad"}).encode(),
                )
            },
            "64 lowercase hex",
        ),
        (
            {"ddk-catalogs/eavs-clc/current.json": (200, ptr_bytes), man_key: (200, b"{}")},
            "SHA-256 mismatch",
        ),
        (
            {
                "ddk-catalogs/eavs-clc/current.json": (200, ptr_min),
                man_key: (200, json.dumps({"release_id": _SHA_A, "logical_tables": []}).encode()),
            },
            "does not match pointer",
        ),
        (
            {
                "ddk-catalogs/eavs-clc/current.json": (200, ptr_min),
                man_key: (
                    200,
                    json.dumps({"release_id": _LIVE_RELEASE, "logical_tables": []}).encode(),
                ),
            },
            "empty member safety sets",
        ),
    ]
    for responses, match in bad_cases:
        with pytest.raises((RuntimeError, ValueError), match=match):
            pt.fetch_live_member_sets(
                base_url="https://dad.spicygov.ai",
                pointer_key="ddk-catalogs/eavs-clc/current.json",
                release_prefix="ddk-catalogs/eavs-clc/releases",
                transport=serve(responses),
            )


def test_resolve_bucket_validates_override() -> None:
    assert pt._resolve_bucket("dad-spicygov", env={}) == "dad-spicygov"
    assert pt._resolve_bucket("dad-spicygov", env={"R2_BUCKET_NAME": "  "}) == "dad-spicygov"
    assert pt._resolve_bucket("dad-spicygov", env={"R2_BUCKET_NAME": "alt-bucket"}) == "alt-bucket"
    for bad in ("dad/spicygov", "dad spicygov"):
        with pytest.raises(ValueError, match="Invalid R2_BUCKET_NAME override"):
            pt._resolve_bucket("dad-spicygov", env={"R2_BUCKET_NAME": bad})


def test_cli_help_and_offline_verify_and_dry_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    help_run = subprocess.run(
        [sys.executable, "publish_tombstones.py", "--help"],
        cwd=publish.ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "--verify" in help_run.stdout
    assert "--purge-dry-run" in help_run.stdout
    assert "--purge" in help_run.stdout

    status_code = {"value": 404}
    man_key = f"ddk-catalogs/eavs-clc/releases/{_LIVE_RELEASE}/catalog/release.manifest.json"
    man_bytes = json.dumps(
        {
            "release_id": _LIVE_RELEASE,
            "logical_tables": [
                {"table_name": "ok", "members": [{"remote_key": _KEY_B, "sha256": _SHA_B}]}
            ],
        }
    ).encode("utf-8")
    ptr_bytes = json.dumps(
        {
            "release_id": _LIVE_RELEASE,
            "release_manifest": {"remote_key": man_key, "sha256": sha256(man_bytes).hexdigest()},
        }
    ).encode("utf-8")
    routes = {"/ddk-catalogs/eavs-clc/current.json": ptr_bytes, f"/{man_key}": man_bytes}

    class Handler(BaseHTTPRequestHandler):
        def do_HEAD(self) -> None:
            self.send_response(status_code["value"])
            self.end_headers()

        def do_GET(self) -> None:
            if (body := routes.get(self.path)) is not None:
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(status_code["value"])
            self.end_headers()

        def log_message(self, *args: object) -> None:
            pass

    reg = _write_registry(tmp_path / "cli.json", [_entry(digest=sha256(b"x").hexdigest())])
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{server.server_port}"
            assert pt.main(["--verify", "--tombstones", str(reg), "--base-url", url]) == 0
            status_code["value"] = 200
            assert pt.main(["--verify", "--tombstones", str(reg), "--base-url", url]) == 1
            capsys.readouterr()
            assert pt.main(["--purge-dry-run", "--tombstones", str(reg), "--base-url", url]) == 0
            dry = json.loads(capsys.readouterr().out)
            assert (
                dry["dry_run"] is True and dry["deleted"] == [] and dry["would_delete"] == [_KEY_A]
            )
        finally:
            server.shutdown()
