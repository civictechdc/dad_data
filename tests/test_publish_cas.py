"""Offline release tests against DDK's HTTP, S3 and local storage adapters."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from functools import partial
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
from pathlib import Path
from threading import Barrier, Thread

from botocore.exceptions import ClientError
from ddk.catalog_access import CatalogError
from ddk.platform import (
    CloudflareR2StorageAdapter,
    LocalFilesystemStorageAdapter,
    R2S3StorageAdapter,
)
from ddk.publication import ExpectedPointer
import httpx
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import answers
import publish


def test_default_transport_reuses_a_connection_for_head_and_get():
    connections = []

    class Site(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_HEAD(self):
            connections.append(self.connection)
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_GET = do_HEAD

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Site) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            for method in ("HEAD", "GET"):
                url = f"http://127.0.0.1:{server.server_port}/object"
                assert publish.whole_answer(method, url, {}, None, 5)[0] == 200
        finally:
            server.shutdown()
    assert len(connections) == 2 and connections[0] is connections[1]


def test_injected_client_keeps_headers_and_per_request_timeouts():
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(200, content=b"data" if request.method == "GET" else b"")

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        fetch = partial(publish.whole_answer, client=client)
        url = "https://public.example/object"
        fetch("HEAD", url, {}, None, 2)
        headers = {"accept-encoding": "gzip", "If-Match": '"one"'}
        assert fetch("GET", url, headers, None, 120)[2] == b"data"
        assert not client.is_closed
    assert [call.method for call in calls] == ["HEAD", "GET"]
    for call, timeout in zip(calls, (2, 120), strict=True):
        assert call.headers["user-agent"] == publish.USER_AGENT
        assert call.headers["accept-encoding"] == "identity"
        assert set(call.extensions["timeout"].values()) == {timeout}
    assert calls[1].headers["if-match"] == '"one"'


def test_whole_answer_overlaps_requests_on_one_client():
    ready = Barrier(4, timeout=5)

    def respond(request):
        ready.wait()
        return httpx.Response(200, content=request.url.path.encode())

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:

        def fetch(index):
            url = f"https://public.example/{index}"
            return publish.whole_answer("GET", url, {}, None, 5, client=client)[2]

        with ThreadPoolExecutor(max_workers=4) as pool:
            assert list(pool.map(fetch, range(4))) == [b"/0", b"/1", b"/2", b"/3"]


def test_reader_only_parallelizes_known_or_opted_in_sources(tmp_path):
    class Concurrent(CloudflareR2StorageAdapter):
        thread_safe = True

    config = {"bucket": "public", "public_base_url": "https://public.example"}
    assert not publish.reader(CloudflareR2StorageAdapter(**config)).thread_safe
    assert publish.reader(Concurrent(**config)).thread_safe
    assert publish.reader(LocalFilesystemStorageAdapter(tmp_path)).thread_safe
    assert publish.reader(publish.ONLINE).thread_safe


@pytest.mark.parametrize("status, tag", [(200, '"one"'), (412, '"two"'), (200, '"two"')])
def test_readback_requires_the_version_seen_by_head(status, tag):
    methods = []

    def respond(request):
        methods.append(request.method)
        if request.method == "HEAD":
            return httpx.Response(200, headers={"etag": '"one"'})
        assert request.headers["if-match"] == '"one"'
        return httpx.Response(status, headers={"etag": tag}, content=b"contents")

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        public = CloudflareR2StorageAdapter(
            bucket="public",
            public_base_url="https://public.example",
            http_transport=partial(publish.whole_answer, client=client),
        )
        fetch = publish.reader(public)
        if tag == '"one"':
            assert fetch("manifest") == (b"contents", tag)
        else:
            with pytest.raises(CatalogError, match="ETag"):
                fetch("manifest")
    assert methods == ["HEAD", "GET"]


@pytest.mark.parametrize("etag", [None, "", 'W/"weak"', "*"])
def test_readback_refuses_an_unusable_etag_before_get(tmp_path, etag):
    class NoVersion(LocalFilesystemStorageAdapter):
        def head_object(self, key):
            return {"etag": etag}

        def get_bytes(self, key, **options):
            pytest.fail("GET without a strong ETag")

    with pytest.raises(CatalogError, match="ETag"):
        publish.reader(NoVersion(tmp_path))("manifest")


def test_origin_precondition_failure_stops_the_initial_pointer_read(tmp_path):
    class S3:
        def head_object(self, **kwargs):
            assert kwargs["Key"] == publish.POINTER
            return {"ETag": '"one"'}

        def get_object(self, **kwargs):
            assert kwargs["IfMatch"] == '"one"'
            raise ClientError({"Error": {"Code": "PreconditionFailed"}}, "GetObject")

    store = R2S3StorageAdapter(bucket="test", client=S3())
    with pytest.raises(CatalogError, match="precondition failed") as error:
        publish.publish_copies(store, tmp_path, tmp_path / "release", [], {})
    assert error.value.code == "CATALOG-UPSTREAM-MUTATED"


def test_missing_live_pointer_cannot_start_a_release(tmp_path):
    storage = LocalFilesystemStorageAdapter(tmp_path / "origin")
    with pytest.raises(CatalogError, match="current.json") as error:
        publish.publish_copies(storage, tmp_path, tmp_path / "release", [], {})
    assert error.value.code == "CATALOG-OBJECT-MISSING"
    assert not list(storage.root.iterdir())


@pytest.mark.parametrize("metadata, options", [({}, {}), ({"etag": None}, {"if_match": None})])
def test_rehearsal_refuses_an_unversioned_overwrite(tmp_path, metadata, options):
    class NoVersion(LocalFilesystemStorageAdapter):
        def head_object(self, key):
            return metadata

    store = publish.Rehearsal(tmp_path / "here", online=NoVersion(tmp_path / "origin"))
    with pytest.raises(CatalogError) as error:
        store.put_bytes(publish.POINTER, b"new", **options)
    assert error.value.code == "CATALOG-REMOTE-CONFLICT"
    assert not list(store.root.iterdir())


def test_rehearsal_accepts_the_same_strong_tag_without_quotes(tmp_path):
    online = LocalFilesystemStorageAdapter(tmp_path / "origin")
    tag = online.put_bytes(publish.POINTER, b"old")["etag"]
    store = publish.Rehearsal(tmp_path / "here", online=online)
    store.put_bytes(publish.POINTER, b"new", if_match=tag.strip('"'))
    assert store.get_bytes(publish.POINTER) == b"new"
    assert online.get_bytes(publish.POINTER) == b"old"


def table_bytes(name: str, row: dict, *, version: str, wrong_schema: bool = False) -> bytes:
    """One row with the columns of this contract. The version is only in the Parquet metadata."""
    columns = publish.public_contract(name)["schema"][0]["properties"]
    schema = pa.schema([(c["name"], pa.type_for_alias(c["physicalType"])) for c in columns])
    if wrong_schema:
        schema = schema.append(pa.field("wrong_col", pa.string()))
    data = BytesIO()
    table = pa.Table.from_pylist([row], schema=schema.with_metadata({"version": version}))
    pq.write_table(table, data)
    return data.getvalue()


def survey_bytes(name: str = "timeseries", *, version: str = "base") -> bytes:
    return table_bytes(name, {"eavs_row_id": "a:1:2024"}, version=version)


def state_bytes(
    *, version: str = "base", wrong_schema: bool = False, state_full: str = "Ohio"
) -> bytes:
    row = {
        "State_Abbr": "OH",
        "state_fips": "39",
        "state_full": state_full,
        "ocd_id": "ocd-division/country:us/state:oh",
        "is_territory": False,
        "eavs_reporting_grain": "county",
        "admin_authority_grain": "county",
        "has_county_election_admin": True,
    }
    return table_bytes("dim_state", row, version=version, wrong_schema=wrong_schema)


def stage_release(root: Path, *, changed=True, survey=False):
    """An existing release, a private build and a rehearsal backed by a local origin."""
    online = LocalFilesystemStorageAdapter(root / "origin")
    store = publish.Rehearsal(root / "rehearsal", online=online)
    base = state_bytes()
    digest = sha256(base).hexdigest()
    key = f"data/objects/{digest}/dim_state.parquet"
    online.put_bytes(key, base)
    member = {
        "remote_key": key,
        "url": f"{publish.SITE}/{key}",
        "sha256": digest,
        "size": len(base),
        "rows": 1,
    }
    manifest = {
        "dataset": "test",
        "logical_tables": [{"table_name": "dim-state", "members": [member], "partition_keys": []}],
    }
    contract = publish.public_contract("dim_state")
    dataset_id = "urn:ddk:dataset:dim-state"
    dataset = {
        "alias": "dim-state",
        "id": dataset_id,
        "status": "active",
        "title": contract["name"],
        "role": "derived",
        "origin": "rule",
        "definition": {"object": "dim_state", "contractId": contract["id"], "version": "1.0.0"},
        "contract": {"description": contract["description"]},
    }
    key = "urn:ddk:publisher:discovery"
    extensions = {key: {"schemaVersion": 1, "records": []}}
    assembly = {
        "projectExtensions": [{"extensions": extensions}],
        "datasetDefinitions": {"dim-state": contract["schema"][0]},
    }
    catalog = {
        "id": "urn:ddk:catalog:test",
        "project": {"id": "urn:ddk:project:test", "version": "1.0.0"},
        "audience": "public",
        "currentSelection": {},
        "datasets": [dataset],
        "identities": [],
        "relationships": [],
        "concepts": [],
        "products": [
            {
                "alias": "states",
                "id": "urn:test:product:states",
                "name": "States",
                "version": "1.0.0",
                "status": "active",
                "ports": [
                    {
                        "dataset": "dim-state",
                        "direction": "output",
                        "port": "states",
                        "version": "1.0.0",
                    }
                ],
            }
        ],
        "extensions": {publish.ASSEMBLY: assembly},
    }
    if survey:
        survey_id = "urn:ddk:dataset:timeseries"
        survey, survey_contract = survey_bytes(), publish.public_contract("timeseries")
        digest = sha256(survey).hexdigest()
        survey_key = f"data/objects/{digest}/timeseries.parquet"
        online.put_bytes(survey_key, survey)
        manifest["logical_tables"].append(
            {
                "table_name": "timeseries",
                "partition_keys": [],
                "members": [
                    member
                    | {"remote_key": survey_key, "url": f"{publish.SITE}/{survey_key}"}
                    | {"sha256": digest, "size": len(survey)}
                ],
            }
        )
        catalog["datasets"].append(
            dataset
            | {
                "id": survey_id,
                "alias": "timeseries",
                "definition": {
                    "object": "timeseries",
                    "contractId": "urn:test:contract:survey",
                    "version": "1.0.0",
                },
                "contract": {"description": survey_contract["description"]},
            }
        )
        assembly["datasetDefinitions"]["timeseries"] = survey_contract["schema"][0]
    for item in catalog["datasets"]:
        target = {
            "kind": "dataset",
            "datasetId": item["id"],
            "definition": item["definition"] | {"sourceSha256": "a" * 64},
        }
        extensions[key]["records"].append({"target": target, "topics": []})
    release = "a" * 64
    prefix = f"{publish.RELEASES}/{release}/catalog"
    online.put_bytes(f"{prefix}/catalog.ddk.json", json.dumps(catalog).encode())
    online.put_bytes(f"{prefix}/release.manifest.json", json.dumps(manifest).encode())
    pointer = {
        "release_id": release,
        "federation": {"url": "https://public.example/federation/current.json"},
    }
    online.put_bytes(publish.POINTER, json.dumps(pointer).encode())
    link = {
        "table": "dim_state",
        "to": "dim_state",
        "cardinality": "one_to_one",
        "meaning": "The same state.",
        "column": "State_Abbr",
        "to_column": "State_Abbr",
    }
    settings = {"added": {}, "linked": [link], "retired": {}, "concepts": {}, "peers": {}}
    if survey:
        settings["linked"].append(link | {"table": "timeseries", "cardinality": "many_to_one"})
    # Authorize the synthetic project only, using the same publisher gate as a real release.
    project = catalog["project"]
    grant = {
        "identifiers": [project["id"]],
        "projectExtensions": [{"project": project, "extensions": [key]}],
    }
    review = extensions[key] | {
        "defaults": {"terms": [{"label": "Review required", "scope": "data"}]}
    }
    raw = json.dumps(review).encode()
    (root / "eavs-clc.policy_grant.json").write_bytes(json.dumps(grant).encode())
    (root / "eavs-clc.discovery.json").write_bytes(raw)
    settings["discovery_sha256"] = sha256(raw).hexdigest()
    (root / "expected_changes.json").write_text("{}")
    (root / "columns.json").write_text("{}")
    for name in ("wording", "plain_words", "publishers", "questions"):
        (root / f"{name}.json").write_bytes((publish.ROOT / f"{name}.json").read_bytes())
    built = root / "built"
    built.mkdir()
    (built / "dim_state.parquet").write_bytes(state_bytes(version="new") if changed else base)
    inputs = publish.PublishInputs(
        root=root, settings=settings, contracts=("dim_state",), check_rows=lambda _: []
    )
    made = answers.finished(built, contracts=inputs.contracts)
    (built / answers.FINISHED).write_text(json.dumps(made))
    return store, built, inputs


@pytest.mark.parametrize("drift", ["changed", "missing"])
def test_bundle_pins_original_version_and_drift_blocks_all_uploads(tmp_path, drift):
    store, built, inputs = stage_release(tmp_path)

    class NoUploads(publish.Rehearsal):
        def put_bytes(self, key, data, **options):
            pytest.fail(f"attempted upload of {key} after pointer drift")

    store = NoUploads(store.root, online=store.online)
    pointer = store.head_object(publish.POINTER)
    raw = store.get_bytes(publish.POINTER)
    seen = []

    def build(**kwargs):
        seen.append(kwargs["expected_pointer"])
        # Even an edit that preserves release_id invalidates this build.
        if drift == "changed":
            store.online.put_bytes(publish.POINTER, raw + b"\n")
        else:
            (store.online.root / publish.POINTER).unlink()

    with pytest.raises(CatalogError, match="current.json") as error:
        publish.publish_copies(
            store, built, tmp_path / "out", [], {}, inputs=inputs, build_bundle=build
        )
    assert seen == [ExpectedPointer.present(pointer["etag"], sha256(raw).hexdigest(), len(raw))]
    assert error.value.code == (
        "CATALOG-REMOTE-CONFLICT" if drift == "changed" else "CATALOG-OBJECT-MISSING"
    )
    assert not list(store.root.iterdir())


def test_ddk_refuses_a_same_release_pointer_edit_after_the_first_upload(tmp_path):
    store, built, inputs = stage_release(tmp_path)
    moved = store.online.get_bytes(publish.POINTER) + b"\n"
    writes = []

    class ConcurrentPublish(publish.Rehearsal):
        def put_bytes(self, key, data, **options):
            writes.append(key)
            result = super().put_bytes(key, data, **options)
            if len(writes) == 1:
                self.online.put_bytes(publish.POINTER, moved)
            return result

    storage = ConcurrentPublish(store.root, online=store.online)
    with pytest.raises(CatalogError, match="CAS precondition failed") as error:
        publish.publish(storage, built, tmp_path / "out", inputs=inputs)
    assert error.value.code == "CATALOG-REMOTE-CONFLICT"
    assert writes[0].endswith("/dim_state.parquet")
    assert publish.POINTER not in writes
    assert storage.get_bytes(publish.POINTER) == moved
