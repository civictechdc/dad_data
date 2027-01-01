"""Regression tests for rehearsal destination defaults, env overrides, and live credential gates."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

from ddk.publication import RemoteDestination
import pytest
from test_publish_cas import stage_release

import publish


def test_default_destination_comes_from_catalog_without_rehearsal_bucket() -> None:
    expected = json.loads((publish.ROOT / "catalog.json").read_text(encoding="utf-8"))[
        "destination"
    ]
    assert expected["owned_prefix"] == "s3://dad-spicygov"
    bucket, destination = publish._resolve_destination({"destination": expected}, {})
    assert bucket == "dad-spicygov"
    assert destination == expected
    assert RemoteDestination(**destination).owned_prefix == "s3://dad-spicygov"

    blank_bucket, blank_dest = publish._resolve_destination(
        {"destination": expected}, {"R2_BUCKET_NAME": "   "}
    )
    assert (blank_bucket, blank_dest["owned_prefix"]) == ("dad-spicygov", "s3://dad-spicygov")

    override_bucket, override_dest = publish._resolve_destination(
        {"destination": expected}, {"R2_BUCKET_NAME": "custom-bucket"}
    )
    assert (override_bucket, override_dest["owned_prefix"]) == (
        "custom-bucket",
        "s3://custom-bucket",
    )

    for bad_prefix in (
        None,
        "",
        "dad-spicygov",
        "s3://",
        "https://dad-spicygov",
        "s3:///subpath",
        "s3://bad bucket",
    ):
        with pytest.raises(ValueError, match="Invalid destination owned_prefix"):
            publish._resolve_destination(
                {"destination": expected | {"owned_prefix": bad_prefix}}, {}
            )

    for bad_override in ("dad-spicygov/sub", "s3://dad-spicygov", "bad bucket"):
        with pytest.raises(ValueError, match="Invalid R2_BUCKET_NAME override"):
            publish._resolve_destination(
                {"destination": expected}, {"R2_BUCKET_NAME": bad_override}
            )


@pytest.mark.parametrize(
    ("override", "expected_bucket"),
    [(None, "dad-spicygov"), ("staging-bucket", "staging-bucket")],
)
def test_module_import_uses_catalog_bucket_or_env_override(
    override: str | None, expected_bucket: str
) -> None:
    env = os.environ.copy()
    env.pop("R2_BUCKET_NAME", None)
    if override is not None:
        env["R2_BUCKET_NAME"] = override
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import json, publish; print(json.dumps({'bucket': publish.BUCKET, 'prefix': publish.DESTINATION['owned_prefix']}))",
        ],
        cwd=publish.ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    loaded = json.loads(result.stdout)
    assert loaded == {"bucket": expected_bucket, "prefix": f"s3://{expected_bucket}"}


@pytest.mark.parametrize("missing_var", ["R2_ENDPOINT", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY"])
def test_live_storage_fails_closed_when_credential_env_missing(
    monkeypatch: pytest.MonkeyPatch, missing_var: str
) -> None:
    for var, value in (
        ("R2_ENDPOINT", "https://r2.example.invalid"),
        ("R2_ACCESS_KEY_ID", "test-key"),
        ("R2_SECRET_ACCESS_KEY", "test-secret"),
    ):
        monkeypatch.setenv(var, value)
    monkeypatch.delenv(missing_var)
    with pytest.raises(KeyError, match=missing_var):
        publish.live_storage()


def test_rehearsal_bundle_uses_catalog_owned_prefix_and_leaves_origin_untouched(
    tmp_path: Path,
) -> None:
    storage, built, inputs = stage_release(tmp_path)
    origin_before = {
        path: path.read_bytes() for path in storage.online.root.rglob("*") if path.is_file()
    }
    captured_destinations: list[RemoteDestination] = []

    def capture_bundle(**kwargs):
        captured_destinations.append(kwargs["destination"])
        return publish.build_external_generation_bundle(**kwargs)

    release_dir = tmp_path / "release"
    assert (
        publish.publish_copies(
            storage,
            built,
            release_dir,
            (),
            {},
            inputs=inputs,
            build_bundle=capture_bundle,
        )
        == "a" * 64
    )
    assert len(captured_destinations) == 1
    assert captured_destinations[0].owned_prefix == publish.DESTINATION["owned_prefix"]
    assert captured_destinations[0].owned_prefix != "s3://rehearsal"
    assert {
        path: path.read_bytes() for path in storage.online.root.rglob("*") if path.is_file()
    } == origin_before
