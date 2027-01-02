"""Publish the tables built here to the live catalog, next to the tables it already has.

    uv run python publish.py                  # build the release in out/release, change nothing online
    uv run python publish.py --publish        # upload it and make it live, once the website's tests passed on it
    uv run python publish.py --restore ID     # make an earlier release live again

A release is the live catalog with the tables in `out/answers` put in their place, and with the
sources that the answers were made from: those of the survey, and those under `rebuilt` in
`catalog.json`. Every other table, link and product is carried over as it is. A changed file gets a
new address, made from its contents, so nothing online is overwritten and every earlier release
keeps working.

A release stops when a rule in `answers/contracts` names a wrong row, or when a table lost or changed
more than DDK's comparison allows against the live one. `expected_changes.json` gives the reason for
each change that is meant, by table, in the form that `ddk compare --accept` reads. Its `base` is the
live file it was written for and its `file` the new one, so a reason never covers a later release or a
later build. A reason about one state names it in `group`, so that it can't hide a change in another.

`catalog.json` says where the catalog lives, which tables are retired, which sources go out with the
answers and why the others keep their published file (`carried`), and where a new table belongs:
which table it is like, its topics, its links and what it was made from. `catalog_links.py` reads the
rest of it: the links between published tables and to other catalogs, and the columns that share a
meaning. `wording.json` holds the plain text of each table, and `publishers.json` the publishers and
licenses that it names. `columns.json` describes the columns whose own contract doesn't. `--publish` and `--restore` need the storage keys in R2_ENDPOINT, R2_ACCESS_KEY_ID and
R2_SECRET_ACCESS_KEY (R2_BUCKET_NAME optionally overrides `catalog.json`'s `owned_prefix`).
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile
from threading import Lock
from typing import Any

from ddk.catalog_access import CatalogError, _strong_etags_match
from ddk.platform import (
    CloudflareR2StorageAdapter,
    LocalFilesystemStorageAdapter,
    ObjectStoragePort,
    R2S3StorageAdapter,
)
from ddk.publication import (
    ExpectedPointer,
    RemoteDestination,
    build_external_generation_bundle,
    publish_and_verify_remote_publication,
    verify_http_consumer_readback,
    verify_parquet_schema_parity,
)
import httpx
import pyarrow.parquet as pq

from answers import (
    CONTRACTS,
    FINISHED,
    ROOT,
    contract_columns,
    contract_path,
    finished,
    recipe,
    wrong_rows,
)
from answers_io import USER_AGENT, file_sha256, http_client
from catalog_links import (
    column_of,
    connect_tables,
    link,
    link_id,
    merge_concepts,
    read_peers,
    with_concepts,
)
from publish_catalog import (
    ASSEMBLY,
    BOILERPLATE,
    PLACEHOLDER,
    REBUILT,
    SETTINGS,
    SITE,
    UNIT,
    add_sources,
    add_tables,
    add_texts,
    add_wording,
    ask_plainly,
    backfill_carried_footers,
    carried_contract,
    describe_columns,
    described_by,
    drop_placeholders,
    field_names,
    follow_keys,
    key_field,
    key_fields,
    keys_of,
    live_descriptor,
    live_keys,
    product,
    public_contract,
    replace_carried,
    replace_file,
    replace_tables,
    retire_tables,
    strong_etag,
    use_plain_words,
)
from publish_changes import EXPECTED, GROUPS, old_sources, unexpected_changes
from publish_coverage import state_coverage
from publish_gates import (
    REHEARSED,
    ROW_GROUP_RULES,
    SCHEMA_COLUMN_RULES,
    SURVEY_TABLES,
    TESTED,
    VALUE_RULES,
    check_mail_disparities,
    check_survey_freshness,
    tested_release,
    validate_acceptance_caps,
)
from publish_tombstones import (
    TOMBSTONES_PATH,
    PrivacyTombstone,
    check_no_tombstoned_members,
    load_tombstones,
    verify_tombstones_absent,
)
from publisher_discovery import check_disclosure
from read import survey_inputs_digest as _survey_inputs_digest

# Keep the original import surface for scripts, tests and the quality-publish brief.
__all__ = [
    "ASSEMBLY",
    "BOILERPLATE",
    "BUCKET",
    "CONTRACTS",
    "DESTINATION",
    "EXPECTED",
    "FINISHED",
    "GROUPS",
    "ONLINE",
    "PLACEHOLDER",
    "POINTER",
    "REBUILT",
    "REHEARSED",
    "RELEASES",
    "ROOT",
    "ROW_GROUP_RULES",
    "SCHEMA_COLUMN_RULES",
    "SETTINGS",
    "SITE",
    "SURVEY_RUN",
    "SURVEY_TABLES",
    "TESTED",
    "UNIT",
    "USER_AGENT",
    "VALUE_RULES",
    "PublishInputs",
    "Rehearsal",
    "add_sources",
    "add_tables",
    "add_texts",
    "add_wording",
    "ask_plainly",
    "carried_contract",
    "check_survey_freshness",
    "column_of",
    "connect_tables",
    "contract_columns",
    "contract_path",
    "describe_columns",
    "described_by",
    "drop_placeholders",
    "field_names",
    "finished",
    "follow_keys",
    "key_field",
    "key_fields",
    "keys_of",
    "link",
    "link_id",
    "live_descriptor",
    "live_keys",
    "live_storage",
    "main",
    "merge_concepts",
    "old_sources",
    "pq",
    "product",
    "public_contract",
    "publish",
    "publish_copies",
    "put_once",
    "read_peers",
    "reader",
    "rehearse",
    "release",
    "replace_carried",
    "replace_file",
    "replace_tables",
    "restore",
    "retire_tables",
    "saved_pointer",
    "survey_inputs_digest",
    "tested_release",
    "unchecked_survey",
    "unexpected_changes",
    "use_plain_words",
    "validate_acceptance_caps",
    "whole_answer",
    "with_concepts",
    "wrong_rows",
]


def _resolve_destination(
    settings: Mapping[str, Any] = SETTINGS, env: Mapping[str, str] = os.environ
) -> tuple[str, dict[str, Any]]:
    configured = dict(settings["destination"])
    override = env.get("R2_BUCKET_NAME", "").strip()
    if override:
        if "/" in override or any(ch.isspace() for ch in override):
            raise ValueError(f"Invalid R2_BUCKET_NAME override: {override!r}")
        resolved = {**configured, "owned_prefix": f"s3://{override}"}
        RemoteDestination(**resolved)
        return override, resolved
    owned_prefix = configured.get("owned_prefix")
    if not isinstance(owned_prefix, str) or not owned_prefix.startswith("s3://"):
        raise ValueError(f"Invalid destination owned_prefix: {owned_prefix!r}")
    bucket = owned_prefix.removeprefix("s3://").split("/", 1)[0]
    if not bucket or any(ch.isspace() for ch in owned_prefix):
        raise ValueError(f"Invalid destination owned_prefix: {owned_prefix!r}")
    RemoteDestination(**configured)
    return bucket, configured


BUCKET, DESTINATION = _resolve_destination()
POINTER = DESTINATION["pointer_key"]
RELEASES = DESTINATION["release_prefix"]
_SURVEY_DIR = Path("out") / "data"
SURVEY_RUN = ROOT / _SURVEY_DIR
_CLIENT_LOCK = Lock()


def whole_answer(
    method: str,
    url: str,
    headers: dict[str, str],
    body: bytes | None,
    timeout: float,
    *,
    client: httpx.Client | None = None,
) -> tuple[int, dict[str, str], bytes]:
    """Read the entire object through the shared pool. DDK's default reader stops at 8 MiB."""
    if client is None:
        # functools.cache alone may run the factory twice on concurrent first use.
        with _CLIENT_LOCK:
            client = http_client()
    request_headers = httpx.Headers(headers)
    request_headers.setdefault("User-Agent", USER_AGENT)
    request_headers["Accept-Encoding"] = "identity"
    answer = client.request(
        method, url, headers=request_headers, content=body, timeout=timeout, follow_redirects=False
    )
    return answer.status_code, dict(answer.headers), answer.content


ONLINE = CloudflareR2StorageAdapter(
    bucket="public", public_base_url=SITE, http_transport=whole_answer, timeout_seconds=120
)


def release(storage: ObjectStoragePort, release_id: str) -> tuple[dict, dict]:
    """The file list and the catalog of a published release."""
    folder = f"{RELEASES}/{release_id}/catalog"
    names = ("release.manifest.json", "catalog.ddk.json")
    manifest, catalog = (json.loads(storage.get_bytes(f"{folder}/{name}")) for name in names)
    return manifest, catalog


def survey_inputs_digest(survey: Path) -> str:
    """Hash the survey file's SHA-256 together with all local survey rules, assets, and contracts."""
    return _survey_inputs_digest(file_sha256(survey), ROOT)


def unchecked_survey(
    survey: Path,
    data: Path,
    *,
    root: Path | None = None,
    inputs_digest: Callable[[Path], str] | None = None,
    survey_sha: str | None = None,
) -> list[str]:
    """What is missing from a run of the survey rules on this survey file.

    `ddk run` leaves tables in `data` only when every rule passes.
    """
    return check_survey_freshness(
        survey,
        data,
        root=root if root is not None else ROOT,
        inputs_digest=inputs_digest,
        survey_sha=survey_sha,
    )


class Rehearsal(LocalFilesystemStorageAdapter):
    """The live storage as everyone sees it, with every change kept in a folder here instead."""

    thread_safe = True

    def __init__(self, root: Path | str, *, online: ObjectStoragePort = ONLINE) -> None:
        if Path(root).is_symlink():
            sys.exit(f"Refusing symlinked rehearsal directory: {root}")
        super().__init__(root)
        self.online = online

    def _here(self, key: str) -> bool:
        return self._resolve(key).is_file()

    def get_bytes(self, key: str, **options: Any) -> bytes:
        return (super() if self._here(key) else self.online).get_bytes(key, **options)

    def head_object(self, key: str) -> dict[str, Any]:
        return (super() if self._here(key) else self.online).head_object(key)

    def put_bytes(self, key: str, data: bytes, **options: Any) -> dict[str, Any]:
        if not self._here(key):
            try:
                live = self.online.head_object(key)
            except CatalogError as error:
                if error.code != "CATALOG-OBJECT-MISSING":
                    raise
            else:
                if options.get("if_none_match") or not _strong_etags_match(
                    live.get("etag"), options.get("if_match")
                ):
                    raise CatalogError("CATALOG-REMOTE-CONFLICT", f"{key} is already online")
                options.pop("if_match", None)
        return super().put_bytes(key, data, **options)


def live_storage() -> R2S3StorageAdapter:
    return R2S3StorageAdapter(
        bucket=BUCKET,
        endpoint_url=os.environ["R2_ENDPOINT"],
        access_key_id=os.environ["R2_ACCESS_KEY_ID"],
        secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"],
        timeout_seconds=120,
    )


def _read_version(storage: ObjectStoragePort, key: str) -> tuple[bytes, str]:
    etag = strong_etag(storage, key)
    return storage.get_bytes(key, if_match=etag), etag


def reader(storage: ObjectStoragePort) -> Callable:
    """Read the rehearsal locally and live releases through the public, unsigned endpoint."""
    source = ONLINE if isinstance(storage, R2S3StorageAdapter) else storage

    def fetch(key: str) -> tuple[bytes, str]:
        return _read_version(source, key)

    fetch.head_object = source.head_object
    fetch.thread_safe = (
        source is ONLINE
        or isinstance(source, LocalFilesystemStorageAdapter)
        or bool(getattr(source, "thread_safe", False))
    )
    return fetch


def put_once(storage: ObjectStoragePort, key: str, data: bytes, content_type: str) -> None:
    """Add a file that never changes. A file that is already there must be the same."""
    try:
        storage.put_bytes(key, data, content_type=content_type, if_none_match=True)
    except CatalogError as error:
        if error.code != "CATALOG-REMOTE-CONFLICT" or storage.get_bytes(key) != data:
            raise


@dataclass(frozen=True)
class PublishInputs:
    """The catalog files, set of built tables and answer checks for a release."""

    root: Path = ROOT
    settings: dict = field(default_factory=lambda: SETTINGS)
    contracts: tuple[str, ...] = tuple(CONTRACTS)
    check_rows: Callable[[Path], list[str]] = wrong_rows
    observed_at: str | None = None  # the time goes into the release's number
    release_id: str | None = None  # the only release that may go out, if given
    prior_release_id: str | None = None  # the live release this rehearsal was built on
    tombstones_path: Path | None = None  # defaults to TOMBSTONES_PATH when omitted
    verify_tombstones: Callable[[Sequence[PrivacyTombstone]], list[str]] | None = None
    external_companions: Mapping[str, Path] | None = None
    require_fl_evid_hourly_companion: bool | None = None


_UNFINISHED = (
    "Nothing was published. These tables aren't from a finished build of this version. "
    "Run answers.py without --allow-missing."
)


def publish(
    storage: ObjectStoragePort,
    folder: Path,
    output: Path,
    carried: Iterable[Path] = (),
    *,
    inputs: PublishInputs = PublishInputs(),
) -> str:
    """Check and publish private copies so another build cannot change them mid-release."""
    if absent := [n for n in inputs.contracts if not (folder / f"{n}.parquet").is_file()]:
        raise FileNotFoundError(f"not built yet: {', '.join(absent)}")
    with tempfile.TemporaryDirectory() as copies:
        tables, others = Path(copies) / "tables", Path(copies) / "others"
        tables.mkdir()
        others.mkdir()
        for name in inputs.contracts:
            shutil.copy(folder / f"{name}.parquet", tables)
        record = folder / FINISHED
        made = json.loads(record.read_text(encoding="utf-8")) if record.is_file() else {}
        if not isinstance(made, dict):
            sys.exit(_UNFINISHED)
        read = made.pop("read", {})
        built = made.pop("built", {})
        if (
            not isinstance(read, dict)
            or not isinstance(built, dict)
            or made.keys() != {"recipe", "tables"}
            or not isinstance(made["tables"], dict)
            or made["tables"].keys() != set(inputs.contracts)
            or made["recipe"] != recipe()
        ):
            sys.exit(_UNFINISHED)
        read = dict(read) | {k: v for k, v in built.items() if Path(k).stem in REBUILT}
        # The receipt predicts which files need comparison. Verify every prediction
        # against the private copies before using it in the catalog.
        digests = {tables / f"{name}.parquet": sha for name, sha in made["tables"].items()}
        files = [Path(shutil.copy(file, others)) for file in carried]
        return publish_copies(storage, tables, output, files, read, digests=digests, inputs=inputs)


def _checked_files(
    storage: ObjectStoragePort,
    folder: Path,
    carried: list[Path],
    before: dict[str, list],
    keys: dict[str, list[str]],
    inputs: PublishInputs,
    recorded: dict[Path, str],
) -> dict[Path, str]:
    """Hash new and unchanged copies locally. DDK hashes changed copies while comparing them."""
    files = [folder / f"{name}.parquet" for name in inputs.contracts]
    digests: dict[Path, str] = {}
    compare = []
    for file in [*files, *carried]:
        live = before.get(file.stem)
        if live and file in recorded and recorded[file] == live[0]["sha256"]:
            # Never skip a comparison based on finished.json alone.
            digests[file] = file_sha256(file)
            if digests[file] != recorded[file]:
                sys.exit(_UNFINISHED)
        else:
            compare.append(file)
    found = unexpected_changes(
        storage, before, compare, keys, expected_path=inputs.root / EXPECTED.name, digests=digests
    )
    if any(file in digests and digests[file] != sha for file, sha in recorded.items()):
        sys.exit(_UNFINISHED)
    if found:
        advice = f"Correct each one, or give its reason in {EXPECTED.name}."
        sys.exit(
            "\n".join(["Nothing was published. These changes have no reason:", *found, advice])
        )
    for file in carried:
        if file.stem in SURVEY_TABLES:
            issues = unchecked_survey(
                file,
                inputs.root / _SURVEY_DIR,
                root=inputs.root,
                survey_sha=digests[file],
            )
            if issues:
                sys.exit(
                    "\n".join(
                        ["Nothing was published. Run the survey rules on this file:", *issues]
                    )
                )
    return digests


def _check_tombstones_absent(
    storage: ObjectStoragePort,
    tombstones: Sequence[PrivacyTombstone],
    settings: Mapping[str, Any],
    inputs: PublishInputs,
) -> None:
    if inputs.verify_tombstones is not None:
        errors = inputs.verify_tombstones(tombstones)
    elif not isinstance(storage, LocalFilesystemStorageAdapter):
        dest = (settings.get("destination") or {}).get("properties") or {}
        errors = verify_tombstones_absent(tombstones, base_url=dest.get("public_base_url", SITE))
    else:
        return
    if errors:
        sys.exit("\n".join(["Privacy tombstone check failed before upload:", *errors]))


def _tables_with_contracts(
    manifest_tables: Sequence[Mapping[str, Any]], catalog: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """Shallow-copy manifest tables with matching ODCS contracts from catalog.ddk.json."""
    defs = (catalog.get("extensions") or {}).get(ASSEMBLY, {}).get("datasetDefinitions", {})
    by_alias = {
        ds["alias"]: (
            (ds.get("definition") or {}).get("object"),
            carried_contract(ds, sdef) if isinstance(sdef := defs.get(ds["alias"]), dict) else None,
        )
        for ds in catalog.get("datasets", ())
        if isinstance(ds.get("alias"), str)
    }
    out = []
    for entry in manifest_tables:
        obj, ct = by_alias.get(entry.get("table_name"), (None, None))
        extra = {
            k: v
            for k, v in (("contract_object", obj), ("contract", ct))
            if v is not None and k not in entry
        }
        out.append({**entry, **extra})
    return out


def publish_copies(
    storage: ObjectStoragePort,
    folder: Path,
    output: Path,
    carried: Iterable[Path],
    read: dict[str, str],
    *,
    digests: dict[Path, str] | None = None,
    inputs: PublishInputs = PublishInputs(),
    build_bundle: Callable = build_external_generation_bundle,
) -> str:
    """Verify receipt digests, then build and publish against the same pointer version."""
    pointer, pointer_etag = _read_pointer_with_etag(storage)
    live = json.loads(pointer)
    if isinstance(storage, R2S3StorageAdapter) and (
        inputs.release_id is None or inputs.observed_at is None or inputs.prior_release_id is None
    ):
        sys.exit(
            "Nothing was published. Live storage requires a tested release. "
            "Run publish.py, then npm --prefix site run test:release."
        )
    if inputs.prior_release_id is not None and live.get("release_id") != inputs.prior_release_id:
        sys.exit(
            f"Nothing was published. Live release is {live.get('release_id')}, "
            f"not {inputs.prior_release_id} from the rehearsal. "
            "Another release went live in between, so rehearse and test again."
        )
    manifest, catalog = release(storage, live["release_id"])
    descriptor = live_descriptor(manifest, catalog)
    before = {t["contract_object"]: t["members"] for t in descriptor["tables"]}
    files = list(carried)
    verified = _checked_files(
        storage, folder, files, before, live_keys(descriptor), inputs, digests or {}
    )
    settings = inputs.settings
    merge_concepts(catalog["concepts"], settings["concepts"])
    add_tables(descriptor, catalog["concepts"], settings["added"])
    new = replace_tables(descriptor, folder, contracts=inputs.contracts, digests=verified)
    new |= replace_carried(descriptor, files, digests=verified)
    built = {name: folder / f"{name}.parquet" for name in inputs.contracts}
    state_coverage(descriptor, built | {file.stem: file for file in files}, settings["added"])
    follow_keys(descriptor)
    members = (table["members"] for table in descriptor["tables"])
    if found := old_sources(members, read, root=inputs.root):
        sys.exit(
            "\n".join(["Nothing was published. These read another version of a table:", *found])
        )
    if found := inputs.check_rows(folder):
        sys.exit("\n".join(["Nothing was published. These rows look wrong:", *found]))
    retire_tables(descriptor, settings["retired"])
    require_hourly = (
        inputs.require_fl_evid_hourly_companion
        if inputs.require_fl_evid_hourly_companion is not None
        else (
            not isinstance(storage, LocalFilesystemStorageAdapter)
            or isinstance(storage, Rehearsal)
            or (inputs.root / "sources" / "silver_fl_evid_hourly_checkins.json").is_file()
        )
    )
    check_mail_disparities(
        descriptor["tables"],
        new,
        storage.get_bytes,
        external_companions=inputs.external_companions,
        require_fl_evid_hourly_companion=require_hourly,
    )
    tombstones = load_tombstones(inputs.tombstones_path or TOMBSTONES_PATH)
    if found := check_no_tombstoned_members(descriptor["tables"], tombstones):
        sys.exit(
            "\n".join(
                ["Nothing was published. Candidate references tombstoned privacy objects:", *found]
            )
        )
    with tempfile.TemporaryDirectory() as copies:
        pins, peers = read_peers(settings["peers"], Path(copies))
        if found := connect_tables(descriptor, settings, pins):
            advice = "Give each one a link in catalog.json, or our catalogs' graph leaves it out."
            sys.exit(
                "\n".join(["Nothing was published. No link reaches these tables:", *found, advice])
            )
        add_texts(
            descriptor,
            catalog["concepts"],
            root=inputs.root,
            settings=settings,
            replaced={file.stem for file in files},
        )
        backfill_carried_footers(descriptor, storage)
        shutil.rmtree(output, ignore_errors=True)
        bundle = build_bundle(
            descriptor=descriptor,
            destination=RemoteDestination(**DESTINATION),
            output_dir=output,
            storage=storage,
            expected_pointer=ExpectedPointer.present(
                pointer_etag, sha256(pointer).hexdigest(), len(pointer)
            ),
            expected_prior_release_id=live["release_id"],
            federation_url=live["federation"]["url"],
            peer_catalogs=peers,
            synthesize_iceberg=False,
            verify_schema_parity=False,  # verified locally below before uploading any Parquet to R2
            observed_at=inputs.observed_at,
        )
    if inputs.release_id is not None and bundle.release_id != inputs.release_id:
        sys.exit(
            f"Nothing was published. The website's tests passed on release {inputs.release_id}, "
            f"but this is {bundle.release_id}. Something has changed since, so rehearse and test again."
        )
    tables_by_key = {
        member["remote_key"]: table
        for table in descriptor["tables"]
        for member in table["members"]
        if member.get("remote_key") in new
    }
    for key, file in new.items():
        table = tables_by_key[key]
        verify_parquet_schema_parity(
            file, table["contract"], table_name=table["table_name"], check_order=True
        )
    if not _strong_etags_match(strong_etag(storage, POINTER), pointer_etag):
        raise CatalogError(
            "CATALOG-REMOTE-CONFLICT",
            f"{POINTER} changed before upload. Rebuild from the live release.",
        )
    check_disclosure(bundle.catalog_dir, descriptor)
    _check_tombstones_absent(storage, tombstones, settings, inputs)
    for key, file in new.items():
        put_once(storage, key, file.read_bytes(), "application/vnd.apache.parquet")
    put_once(storage, saved_pointer(live["release_id"]), pointer, "application/json")
    publish_and_verify_remote_publication(
        bundle,
        storage=storage,
        expected_prior_release_id=live["release_id"],
        anonymous_fetch=reader(storage),
    )
    print(f"{len(new)} new files. Release {bundle.release_id} replaces {live['release_id']}.")
    return live["release_id"]


def saved_pointer(release_id: str) -> str:
    return f"{POINTER.removesuffix('current.json')}pointers/{release_id}.json"


def _read_pointer_with_etag(storage: ObjectStoragePort) -> tuple[bytes, str]:
    """Every release extends an existing catalog. Missing or changed pointers stop the run."""
    return _read_version(storage, POINTER)


def restore(
    storage: ObjectStoragePort,
    release_id: str,
    *,
    tombstones_path: Path | None = None,
    external_companions: Mapping[str, Path] | None = None,
    require_fl_evid_hourly_companion: bool | None = None,
    _verify_prior_disclosure: bool = True,
) -> None:
    """Make an earlier release live again, after checking that all its files are still online."""
    if not _verify_prior_disclosure and not isinstance(storage, LocalFilesystemStorageAdapter):
        raise ValueError(
            "_verify_prior_disclosure=False is only allowed on LocalFilesystemStorageAdapter."
        )
    pointer = storage.get_bytes(saved_pointer(release_id))
    replaced, live = _read_pointer_with_etag(storage)
    fetch = reader(storage)
    checks = {"expected_release_id": release_id, "verify_member_head": True}
    destination = RemoteDestination(**DESTINATION).to_payload()
    prior = verify_http_consumer_readback(
        fetch, destination, staged_pointer_bytes=pointer, **checks
    )
    if _verify_prior_disclosure:
        tables = _tables_with_contracts(prior["manifest"]["logical_tables"], prior["catalog"])
        # Non-local restores default to failing closed while keeping plain
        # LocalFilesystemStorageAdapter / Rehearsal spy tests 3-arg compatible.
        require_hourly = (
            require_fl_evid_hourly_companion
            if require_fl_evid_hourly_companion is not None
            else not isinstance(storage, LocalFilesystemStorageAdapter)
        )
        if external_companions is not None or require_hourly:
            check_mail_disparities(
                tables,
                {},
                storage.get_bytes,
                external_companions=external_companions,
                require_fl_evid_hourly_companion=require_hourly,
            )
        else:
            check_mail_disparities(tables, {}, storage.get_bytes)
    tombstones = load_tombstones(tombstones_path or TOMBSTONES_PATH)
    if found := check_no_tombstoned_members(prior["manifest"]["logical_tables"], tombstones):
        sys.exit(
            "\n".join(
                ["Nothing was restored. Release references tombstoned privacy objects:", *found]
            )
        )
    put_once(
        storage, saved_pointer(json.loads(replaced)["release_id"]), replaced, "application/json"
    )
    storage.put_bytes(POINTER, pointer, content_type="application/json", if_match=live)
    verify_http_consumer_readback(fetch, destination, **checks)
    print(f"Release {release_id} is live again.")


def _unlink_note(path: Path) -> None:
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return
    if stat.S_ISDIR(st.st_mode):
        sys.exit(f"Refusing directory where release note belongs: {path}")
    path.unlink()


def _write_release_note(root: Path, filename: str, payload: str) -> None:
    target = root / filename
    tmp_path = root / f".{filename}.tmp"
    _unlink_note(tmp_path)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(tmp_path, flags, 0o644)
    try:
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fd = -1
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
        finally:
            if fd >= 0:
                os.close(fd)
        os.replace(tmp_path, target)
    finally:
        try:
            st = os.lstat(tmp_path)
        except FileNotFoundError:
            pass
        else:
            if not stat.S_ISLNK(st.st_mode) and stat.S_ISREG(st.st_mode):
                tmp_path.unlink()


def rehearse(
    storage: Rehearsal,
    folder: Path,
    output: Path,
    carried: Iterable[Path] = (),
    *,
    inputs: PublishInputs = PublishInputs(),
) -> None:
    """Publish to a folder here and go back. Then leave the new release there, with its number and time."""
    for name in (TESTED, REHEARSED, f".{REHEARSED}.tmp"):
        _unlink_note(storage.root / name)
    inputs = replace(
        inputs,
        observed_at=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        release_id=None,
        prior_release_id=None,
    )
    before = publish(storage, folder, output, carried, inputs=inputs)
    new = storage.get_bytes(POINTER)
    # Candidate passed disclosure gates inside publish(); test local rollback mechanics on legacy
    # `before` without re-blocking on prior unfixed Parquets. Tombstones & readback still run.
    restore(
        storage,
        before,
        tombstones_path=inputs.tombstones_path,
        external_companions=inputs.external_companions,
        require_fl_evid_hourly_companion=(
            inputs.require_fl_evid_hourly_companion
            if inputs.require_fl_evid_hourly_companion is not None
            else True
        ),
        _verify_prior_disclosure=False,
    )
    storage._resolve(POINTER).write_bytes(new)
    note = {
        "release_id": json.loads(new)["release_id"],
        "observed_at": inputs.observed_at,
        "prior_release_id": before,
    }
    _write_release_note(storage.root, REHEARSED, json.dumps(note))


def with_rebuilt_tables(given: Iterable[Path], data: Path = ROOT / _SURVEY_DIR) -> list[Path]:
    """The files given, and each published table that `ddk run` made again in `data`.

    The answer tables were made from those, so they are released together.
    """
    files = {file.stem: file for file in given}
    made = {name: data / f"{name}.parquet" for name in REBUILT}
    return list(({name: file for name, file in made.items() if file.is_file()} | files).values())


def _clear_rehearsal_dir(rehearsal: Path) -> None:
    if rehearsal.is_symlink():
        sys.exit(f"Refusing symlinked rehearsal directory: {rehearsal}")
    if not rehearsal.exists():
        return
    if not rehearsal.is_dir():
        sys.exit(f"Rehearsal path is not a directory: {rehearsal}")
    try:
        shutil.rmtree(rehearsal)
    except OSError as error:
        sys.exit(f"Could not clear rehearsal directory {rehearsal}: {error}")


def main(
    argv: list[str] | None = None,
    *,
    root: Path = ROOT,
    get_live_storage: Callable[[], ObjectStoragePort] = live_storage,
    rehearsal_storage: Callable[[Path], Rehearsal] = Rehearsal,
    publish_fn: Callable[..., str] = publish,
    rehearse_fn: Callable[..., None] = rehearse,
    restore_fn: Callable[[ObjectStoragePort, str], None] = restore,
) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--folder", type=Path, default=root / "out" / "answers")
    parser.add_argument(
        "--replace",
        type=Path,
        nargs="+",
        default=[],
        metavar="FILE",
        help="corrected files of tables made elsewhere, each named after its table",
    )
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--publish", action="store_true")
    action.add_argument("--restore", metavar="RELEASE")
    args = parser.parse_args(argv)
    carried = with_rebuilt_tables(args.replace, data=root / _SURVEY_DIR)
    rehearsal = root / "out" / "rehearsal"
    output = root / "out" / "release"
    if args.restore:
        restore_fn(get_live_storage(), args.restore)
    elif args.publish:
        inputs = PublishInputs(root=root, **tested_release(rehearsal, pointer_key=POINTER))
        publish_fn(get_live_storage(), args.folder, output, carried, inputs=inputs)
    else:
        _clear_rehearsal_dir(rehearsal)
        rehearse_fn(rehearsal_storage(rehearsal), args.folder, output, carried)
        print(f"Rehearsal only. Nothing online changed; the release is in {rehearsal}.")
        print("Before you publish, test the website with it: npm --prefix site run test:release")


if __name__ == "__main__":
    main()
