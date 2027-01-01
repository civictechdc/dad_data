"""Regression tests for rehearsal destination defaults, env overrides, and live credential gates."""

from __future__ import annotations

from dataclasses import replace
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from ddk.platform import ObjectStoragePort, R2S3StorageAdapter
from ddk.publication import RemoteDestination
import pytest
from test_publish_cas import stage_release

import publish
import publish_gates

_VALID_RELEASE_ID = "1" * 64
_VALID_PRIOR_ID = "a" * 64
_VALID_OBSERVED_AT = "2026-10-15T12:34:56Z"


def _write_rehearsal_fixture(
    rehearsal: Path,
    *,
    release_id: str = _VALID_RELEASE_ID,
    observed_at: str = _VALID_OBSERVED_AT,
    prior_release_id: str = _VALID_PRIOR_ID,
    pointer_release_id: str | None = None,
    write_tested: bool = True,
) -> dict[str, str]:
    rehearsal.mkdir(parents=True, exist_ok=True)
    note = {
        "release_id": release_id,
        "observed_at": observed_at,
        "prior_release_id": prior_release_id,
    }
    raw = json.dumps(note)
    (rehearsal / publish_gates.REHEARSED).write_text(raw, encoding="utf-8")
    if write_tested:
        (rehearsal / publish_gates.TESTED).write_text(raw, encoding="utf-8")
    pointer_path = rehearsal / publish.POINTER
    pointer_path.parent.mkdir(parents=True, exist_ok=True)
    pointer_path.write_text(
        json.dumps({"release_id": pointer_release_id or release_id}), encoding="utf-8"
    )
    return note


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


def test_publish_exports_rehearsal_symbols() -> None:
    for symbol in ("rehearse", "REHEARSED", "TESTED", "tested_release"):
        assert symbol in publish.__all__
        assert hasattr(publish, symbol)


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


def test_only_the_rehearsed_release_goes_live(tmp_path: Path) -> None:
    storage, built, inputs = stage_release(tmp_path)
    live, output = storage.online, tmp_path / "out"

    def say(text: str) -> None:
        wording = json.loads((publish.ROOT / "wording.json").read_text())
        wording["dim_state"]["limitations"] = [text]
        (tmp_path / "wording.json").write_text(json.dumps(wording))

    def release_id(store: ObjectStoragePort) -> str:
        return json.loads(store.get_bytes(publish.POINTER))["release_id"]

    publish.publish(live, built, output, inputs=inputs)
    first = release_id(live)
    say("It has 56 rows.")
    # Pre-plant stale tested.json and stale release pins; rehearse must clear both.
    (storage.root / publish_gates.TESTED).write_text("stale", encoding="utf-8")
    publish.rehearse(
        storage,
        built,
        output,
        inputs=replace(inputs, release_id="0" * 64, prior_release_id="0" * 64),
    )
    assert not (storage.root / publish_gates.TESTED).exists()
    shutil.copy(storage.root / publish_gates.REHEARSED, storage.root / publish_gates.TESTED)
    tested = publish_gates.tested_release(storage.root)
    assert tested["prior_release_id"] == first
    assert release_id(live) == first != tested["release_id"] == release_id(storage)

    def go_live(**changes: str) -> None:
        publish.publish(live, built, output, inputs=replace(inputs, **(tested | changes)))

    online = {path for path in live.root.rglob("*") if path.is_file()}
    with pytest.raises(SystemExit, match="rehearse and test again"):
        go_live(observed_at="2001-01-01T00:00:00Z")
    # Falsy empty release_id must fail closed, never bypass the match check.
    with pytest.raises(SystemExit, match="rehearse and test again"):
        go_live(release_id="")
    say("Nobody tested this text.")
    with pytest.raises(SystemExit, match="rehearse and test again"):
        go_live()
    assert {path for path in live.root.rglob("*") if path.is_file()} == online
    say("It has 56 rows.")
    go_live()
    assert release_id(live) == tested["release_id"]


def test_intervening_live_release_blocks_publish_even_if_bundle_id_matches(tmp_path: Path) -> None:
    storage, built, inputs = stage_release(tmp_path)
    live, output = storage.online, tmp_path / "out"

    def say(text: str) -> None:
        wording = json.loads((publish.ROOT / "wording.json").read_text())
        wording["dim_state"]["limitations"] = [text]
        (tmp_path / "wording.json").write_text(json.dumps(wording))

    publish.publish(live, built, output, inputs=inputs)
    say("Rehearsed copy.")
    publish.rehearse(storage, built, output, inputs=inputs)
    shutil.copy(storage.root / publish_gates.REHEARSED, storage.root / publish_gates.TESTED)
    tested = publish_gates.tested_release(storage.root)

    # Another release goes live while the rehearsal is waiting.
    say("Intervening live copy.")
    publish.publish(live, built, output, inputs=inputs)
    live_after_intervening = json.loads(live.get_bytes(publish.POINTER))["release_id"]
    assert live_after_intervening != tested["prior_release_id"]

    class _MatchingBundle:
        release_id = tested["release_id"]

    def never_called_bundle(**_kwargs):
        pytest.fail("build_bundle should not run after prior_release_id mismatch")
        return _MatchingBundle()

    with pytest.raises(SystemExit, match="Another release went live in between"):
        publish.publish_copies(
            live,
            built,
            output,
            (),
            {},
            inputs=replace(inputs, **tested),
            build_bundle=never_called_bundle,
        )
    assert json.loads(live.get_bytes(publish.POINTER))["release_id"] == live_after_intervening


@pytest.mark.parametrize(
    "inputs",
    [
        publish.PublishInputs(),
        publish.PublishInputs(release_id=_VALID_RELEASE_ID, observed_at=_VALID_OBSERVED_AT),
        publish.PublishInputs(release_id=_VALID_RELEASE_ID, prior_release_id=_VALID_PRIOR_ID),
        publish.PublishInputs(observed_at=_VALID_OBSERVED_AT, prior_release_id=_VALID_PRIOR_ID),
    ],
)
def test_live_r2_storage_requires_tested_release_pins(
    tmp_path: Path, inputs: publish.PublishInputs
) -> None:
    pointer_bytes = json.dumps({"release_id": _VALID_PRIOR_ID}).encode("utf-8")

    class S3:
        def head_object(self, **kwargs):
            assert kwargs["Key"] == publish.POINTER
            return {"ETag": '"one"'}

        def get_object(self, **kwargs):
            assert kwargs["Key"] == publish.POINTER
            return {"ETag": '"one"', "Body": BytesIO(pointer_bytes)}

    store = R2S3StorageAdapter(bucket="test", client=S3())
    with pytest.raises(SystemExit, match="Live storage requires a tested release"):
        publish.publish_copies(store, tmp_path, tmp_path / "release", [], {}, inputs=inputs)


def test_rehearsal_init_rejects_symlink_directory(tmp_path: Path) -> None:
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    link_dir = tmp_path / "link"
    link_dir.symlink_to(real_dir)
    with pytest.raises(SystemExit, match="Refusing symlinked rehearsal directory"):
        publish.Rehearsal(link_dir)


def test_rehearse_cleans_symlinked_tmp_note_without_touching_target(tmp_path: Path) -> None:
    storage, built, inputs = stage_release(tmp_path)
    output = tmp_path / "out"
    # Seed a full DDK release (with catalog.lock.json) on origin so restore() can verify it.
    publish.publish(storage.online, built, output, inputs=inputs)

    outside = tmp_path / "outside-sentinel.txt"
    outside.write_text("keep-me", encoding="utf-8")
    tmp_note = storage.root / f".{publish_gates.REHEARSED}.tmp"
    tmp_note.symlink_to(outside)

    publish.rehearse(storage, built, output, inputs=inputs)

    assert outside.read_text(encoding="utf-8") == "keep-me"
    assert not tmp_note.exists() and not tmp_note.is_symlink()
    assert (storage.root / publish_gates.REHEARSED).is_file()

    # Also verify _write_release_note itself unlinks an intra-root symlink before O_CREAT|O_EXCL.
    tmp_note.symlink_to(outside)
    publish._write_release_note(storage.root, publish_gates.REHEARSED, '{"ok": true}')
    assert outside.read_text(encoding="utf-8") == "keep-me"
    assert not tmp_note.exists() and not tmp_note.is_symlink()
    assert (storage.root / publish_gates.REHEARSED).read_text(encoding="utf-8") == '{"ok": true}'


@pytest.mark.parametrize(
    "bad_tested",
    [
        None,
        "",
        "[]",
        "{}",
        "null",
        json.dumps(
            {
                "release_id": None,
                "observed_at": _VALID_OBSERVED_AT,
                "prior_release_id": _VALID_PRIOR_ID,
            }
        ),
        json.dumps(
            {
                "release_id": "",
                "observed_at": _VALID_OBSERVED_AT,
                "prior_release_id": _VALID_PRIOR_ID,
            }
        ),
        json.dumps(
            {
                "release_id": False,
                "observed_at": _VALID_OBSERVED_AT,
                "prior_release_id": _VALID_PRIOR_ID,
            }
        ),
        json.dumps(
            {
                "release_id": 0,
                "observed_at": _VALID_OBSERVED_AT,
                "prior_release_id": _VALID_PRIOR_ID,
            }
        ),
        json.dumps(
            {
                "release_id": "A" * 64,
                "observed_at": _VALID_OBSERVED_AT,
                "prior_release_id": _VALID_PRIOR_ID,
            }
        ),
        json.dumps(
            {
                "release_id": "1" * 63,
                "observed_at": _VALID_OBSERVED_AT,
                "prior_release_id": _VALID_PRIOR_ID,
            }
        ),
        json.dumps(
            {
                "release_id": _VALID_RELEASE_ID,
                "observed_at": "2026-02-30T00:00:00Z",
                "prior_release_id": _VALID_PRIOR_ID,
            }
        ),
        json.dumps(
            {
                "release_id": _VALID_RELEASE_ID,
                "observed_at": "2026-10-15T12:34:56+00:00",
                "prior_release_id": _VALID_PRIOR_ID,
            }
        ),
        json.dumps(
            {
                "release_id": _VALID_RELEASE_ID,
                "observed_at": _VALID_OBSERVED_AT,
                "prior_release_id": None,
            }
        ),
        json.dumps(
            {
                "release_id": _VALID_RELEASE_ID,
                "observed_at": _VALID_OBSERVED_AT,
                "prior_release_id": "",
            }
        ),
        json.dumps(
            {
                "release_id": _VALID_RELEASE_ID,
                "observed_at": _VALID_OBSERVED_AT,
            }
        ),
        json.dumps(
            {
                "release_id": _VALID_RELEASE_ID,
                "observed_at": _VALID_OBSERVED_AT,
                "prior_release_id": _VALID_PRIOR_ID,
                "extra": "nope",
            }
        ),
    ],
)
def test_nothing_goes_live_before_the_website_is_tested(
    tmp_path: Path, bad_tested: str | None
) -> None:
    rehearsal = tmp_path / "rehearsal"
    _write_rehearsal_fixture(rehearsal, write_tested=False)
    if bad_tested is not None:
        (rehearsal / publish_gates.TESTED).write_text(bad_tested, encoding="utf-8")
    with pytest.raises(SystemExit, match="test:release"):
        publish_gates.tested_release(rehearsal)


def test_tested_release_rejects_mismatches_and_symlinks(tmp_path: Path) -> None:
    # 1. tested.json != rehearsed.json
    mismatch_notes = tmp_path / "mismatch-notes"
    _write_rehearsal_fixture(mismatch_notes)
    (mismatch_notes / publish_gates.REHEARSED).write_text(
        json.dumps(
            {
                "release_id": "2" * 64,
                "observed_at": _VALID_OBSERVED_AT,
                "prior_release_id": _VALID_PRIOR_ID,
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(SystemExit, match="test:release"):
        publish_gates.tested_release(mismatch_notes)

    # 2. rehearsed.json != current.json
    mismatch_pointer = tmp_path / "mismatch-pointer"
    _write_rehearsal_fixture(mismatch_pointer, pointer_release_id="3" * 64)
    with pytest.raises(SystemExit, match="test:release"):
        publish_gates.tested_release(mismatch_pointer)

    # 3. symlinked tested.json pointing to rehearsed.json
    symlink_tested = tmp_path / "symlink-tested"
    _write_rehearsal_fixture(symlink_tested, write_tested=False)
    (symlink_tested / publish_gates.TESTED).symlink_to(symlink_tested / publish_gates.REHEARSED)
    with pytest.raises(SystemExit, match="test:release"):
        publish_gates.tested_release(symlink_tested)

    # 4. symlinked current.json
    symlink_pointer = tmp_path / "symlink-pointer"
    _write_rehearsal_fixture(symlink_pointer)
    outside = tmp_path / "outside-pointer.json"
    outside.write_text(json.dumps({"release_id": _VALID_RELEASE_ID}), encoding="utf-8")
    pointer = symlink_pointer / publish.POINTER
    pointer.unlink()
    pointer.symlink_to(outside)
    with pytest.raises(SystemExit, match="test:release"):
        publish_gates.tested_release(symlink_pointer)

    # 5. symlinked rehearsal directory
    real_dir = tmp_path / "real-rehearsal"
    _write_rehearsal_fixture(real_dir)
    link_dir = tmp_path / "link-rehearsal"
    link_dir.symlink_to(real_dir)
    with pytest.raises(SystemExit, match="test:release"):
        publish_gates.tested_release(link_dir)


def test_main_cli_paths_via_di(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    (root / "out" / "answers").mkdir(parents=True)
    rehearsal = root / "out" / "rehearsal"
    sentinel_live = object()

    # 1. --publish blocked without tested.json (before touching live_storage)
    with pytest.raises(SystemExit, match="test:release"):
        publish.main(
            ["--publish"],
            root=root,
            get_live_storage=lambda: pytest.fail("live_storage should not be called"),
            publish_fn=lambda *a, **kw: pytest.fail("publish should not be called"),
        )

    # 2. --restore works WITHOUT out/rehearsal
    restored: list[tuple[object, str]] = []
    assert not rehearsal.exists()
    publish.main(
        ["--restore", _VALID_PRIOR_ID],
        root=root,
        get_live_storage=lambda: sentinel_live,
        restore_fn=lambda store, rid: restored.append((store, rid)),
    )
    assert restored == [(sentinel_live, _VALID_PRIOR_ID)]

    # 3. --publish --replace forwards tested inputs and replacement file
    note = _write_rehearsal_fixture(rehearsal)
    replacement = tmp_path / "extra_table.parquet"
    replacement.write_bytes(b"parquet")
    published: list[tuple] = []
    publish.main(
        ["--publish", "--replace", str(replacement)],
        root=root,
        get_live_storage=lambda: sentinel_live,
        publish_fn=lambda store, folder, output, carried, *, inputs: (
            published.append((store, folder, output, carried, inputs)) or _VALID_PRIOR_ID
        ),
    )
    assert len(published) == 1
    store, folder, output, carried, inputs = published[0]
    assert store is sentinel_live
    assert folder == root / "out" / "answers"
    assert output == root / "out" / "release"
    assert carried == [replacement]
    assert (inputs.release_id, inputs.observed_at, inputs.prior_release_id) == (
        note["release_id"],
        note["observed_at"],
        note["prior_release_id"],
    )

    # 4. Default rehearsal clears stale tested.json before calling rehearse_fn
    seen_rehearse: list[bool] = []

    def fake_rehearse(storage, folder, output, carried):
        seen_rehearse.append((storage.root / publish_gates.TESTED).exists())

    publish.main(
        [],
        root=root,
        rehearsal_storage=lambda p: publish.Rehearsal(p, online=sentinel_live),
        rehearse_fn=fake_rehearse,
    )
    assert seen_rehearse == [False]

    # 5. Default rehearsal fails closed on symlinked rehearsal dir
    shutil.rmtree(rehearsal)
    target = tmp_path / "other"
    target.mkdir()
    rehearsal.symlink_to(target)
    with pytest.raises(SystemExit, match="Refusing symlinked rehearsal directory"):
        publish.main(
            [],
            root=root,
            rehearse_fn=lambda *a, **kw: pytest.fail("rehearse should not run on symlink"),
        )


def _make_fake_npm(
    bin_dir: Path, *, exit_code: int, record_file: Path, extra_body: str = ""
) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    npm = bin_dir / "npm"
    npm.write_text(
        "#!/bin/sh\n"
        f'printf "%s" "$DAD_REHEARSAL_DIR" > "{record_file}"\n'
        f"{extra_body}"
        f'[ "$*" = "run test:live" ] && exit {exit_code}\n'
        "exit 2\n",
        encoding="utf-8",
    )
    npm.chmod(0o755)


def _node_test_env(bin_dir: Path, rehearsal_dir: Path | None = None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in {"DAD_REHEARSAL_DIR", "npm_execpath"}}
    env["PATH"] = f"{bin_dir}:{os.environ['PATH']}"
    if rehearsal_dir is not None:
        env["DAD_REHEARSAL_DIR"] = str(rehearsal_dir)
    return env


@pytest.mark.parametrize("passed", [True, False])
def test_the_note_appears_only_when_the_website_tests_pass(tmp_path: Path, passed: bool) -> None:
    scripts = json.loads((publish.ROOT / "site" / "package.json").read_text())["scripts"]
    folder = tmp_path / "a folder"
    note = _write_rehearsal_fixture(folder, write_tested=False)
    # Plant a stale tested.json so a failing re-run must remove it.
    (folder / publish_gates.TESTED).write_text("stale tested note", encoding="utf-8")
    seen_env = tmp_path / "seen-env.txt"
    _make_fake_npm(tmp_path / "bin", exit_code=0 if passed else 1, record_file=seen_env)

    run = subprocess.run(
        ["sh", "-c", scripts["test:release"]],
        cwd=publish.ROOT / "site",
        env=_node_test_env(tmp_path / "bin", folder),
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == (0 if passed else 1), run.stderr
    assert seen_env.read_text(encoding="utf-8") == str(folder)
    assert not (folder / "testing.json").exists()
    if passed:
        assert json.loads((folder / publish_gates.TESTED).read_text(encoding="utf-8")) == note
    else:
        assert not (folder / publish_gates.TESTED).exists()


def test_release_script_defaults_rehearsal_dir_and_rejects_pointer_mismatch(tmp_path: Path) -> None:
    fake_repo = tmp_path / "repo"
    fake_site = fake_repo / "site"
    fake_site.mkdir(parents=True)
    default_rehearsal = fake_repo / "out" / "rehearsal"
    note = _write_rehearsal_fixture(default_rehearsal, write_tested=False)

    seen_env = tmp_path / "seen-default-env.txt"
    _make_fake_npm(tmp_path / "bin", exit_code=0, record_file=seen_env)
    env = _node_test_env(tmp_path / "bin")

    script_path = publish.ROOT / "site" / "scripts" / "test-release.mjs"
    run = subprocess.run(
        ["node", str(script_path)],
        cwd=fake_site,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == 0, run.stderr
    assert seen_env.read_text(encoding="utf-8") == "../out/rehearsal"
    assert (
        json.loads((default_rehearsal / publish_gates.TESTED).read_text(encoding="utf-8")) == note
    )

    # Now mismatch current.json and verify pre-existing tested.json is removed and script fails.
    (default_rehearsal / publish.POINTER).write_text(
        json.dumps({"release_id": "9" * 64}), encoding="utf-8"
    )
    bad_run = subprocess.run(
        ["node", str(script_path)],
        cwd=fake_site,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad_run.returncode != 0
    assert not (default_rehearsal / publish_gates.TESTED).exists()
    assert not (default_rehearsal / "testing.json").exists()


def test_release_script_rejects_mid_run_rehearsal_mutation(tmp_path: Path) -> None:
    folder = tmp_path / "rehearsal"
    _write_rehearsal_fixture(folder, write_tested=False)
    mutated = json.dumps(
        {
            "release_id": "2" * 64,
            "observed_at": _VALID_OBSERVED_AT,
            "prior_release_id": _VALID_PRIOR_ID,
        }
    )
    seen_env = tmp_path / "seen-mutated.txt"
    _make_fake_npm(
        tmp_path / "bin",
        exit_code=0,
        record_file=seen_env,
        extra_body=(
            f"printf '%s' '{mutated}' > \"{folder / publish_gates.REHEARSED}\"\n"
            f'printf \'%s\' \'{{"release_id":"{"2" * 64}"}}\' > "{folder / publish.POINTER}"\n'
        ),
    )
    script_path = publish.ROOT / "site" / "scripts" / "test-release.mjs"
    run = subprocess.run(
        ["node", str(script_path)],
        cwd=publish.ROOT / "site",
        env=_node_test_env(tmp_path / "bin", folder),
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode != 0
    assert "Rehearsal changed while website tests were running" in run.stderr
    assert not (folder / publish_gates.TESTED).exists()
    assert not (folder / "testing.json").exists()


@pytest.mark.parametrize(
    "case",
    ["rehearsal_dir", "rehearsed_json", "tested_json", "current_json"],
)
def test_release_script_rejects_symlinks(tmp_path: Path, case: str) -> None:
    script_path = publish.ROOT / "site" / "scripts" / "test-release.mjs"
    seen_env = tmp_path / "npm-ran.txt"
    _make_fake_npm(tmp_path / "bin", exit_code=0, record_file=seen_env)

    outside = tmp_path / "outside.json"
    outside.write_text("do-not-touch", encoding="utf-8")

    folder = tmp_path / "rehearsal"
    _write_rehearsal_fixture(folder, write_tested=False)
    target_dir = folder

    if case == "rehearsal_dir":
        target_dir = tmp_path / "link-rehearsal"
        target_dir.symlink_to(folder)
    elif case == "rehearsed_json":
        rehearsed = folder / publish_gates.REHEARSED
        rehearsed_copy = tmp_path / "outside-rehearsed.json"
        rehearsed_copy.write_text(rehearsed.read_text(encoding="utf-8"), encoding="utf-8")
        rehearsed.unlink()
        rehearsed.symlink_to(rehearsed_copy)
    elif case == "tested_json":
        (folder / publish_gates.TESTED).symlink_to(outside)
    elif case == "current_json":
        pointer = folder / publish.POINTER
        pointer_copy = tmp_path / "outside-pointer.json"
        pointer_copy.write_text(pointer.read_text(encoding="utf-8"), encoding="utf-8")
        pointer.unlink()
        pointer.symlink_to(pointer_copy)

    run = subprocess.run(
        ["node", str(script_path)],
        cwd=publish.ROOT / "site",
        env=_node_test_env(tmp_path / "bin", target_dir),
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode != 0
    assert not seen_env.exists()
    assert outside.read_text(encoding="utf-8") == "do-not-touch"
    if case != "tested_json":
        assert not (folder / publish_gates.TESTED).exists()


@pytest.mark.parametrize(
    "bad_rehearsed",
    [
        "not json",
        "[]",
        json.dumps(
            {
                "release_id": "Z" * 64,
                "observed_at": _VALID_OBSERVED_AT,
                "prior_release_id": _VALID_PRIOR_ID,
            }
        ),
        json.dumps(
            {
                "release_id": _VALID_RELEASE_ID,
                "observed_at": "2026-02-30T00:00:00Z",
                "prior_release_id": _VALID_PRIOR_ID,
            }
        ),
        json.dumps({"release_id": _VALID_RELEASE_ID, "observed_at": _VALID_OBSERVED_AT}),
        json.dumps(
            {
                "release_id": _VALID_RELEASE_ID,
                "observed_at": _VALID_OBSERVED_AT,
                "prior_release_id": _VALID_PRIOR_ID,
                "extra": "nope",
            }
        ),
    ],
)
def test_release_script_rejects_malformed_rehearsed_json(
    tmp_path: Path, bad_rehearsed: str
) -> None:
    folder = tmp_path / "rehearsal"
    _write_rehearsal_fixture(folder, write_tested=True)
    (folder / publish_gates.REHEARSED).write_text(bad_rehearsed, encoding="utf-8")
    seen_env = tmp_path / "npm-ran.txt"
    _make_fake_npm(tmp_path / "bin", exit_code=0, record_file=seen_env)

    script_path = publish.ROOT / "site" / "scripts" / "test-release.mjs"
    run = subprocess.run(
        ["node", str(script_path)],
        cwd=publish.ROOT / "site",
        env=_node_test_env(tmp_path / "bin", folder),
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode != 0
    assert not seen_env.exists()
    assert not (folder / publish_gates.TESTED).exists()
    assert not (folder / "testing.json").exists()
