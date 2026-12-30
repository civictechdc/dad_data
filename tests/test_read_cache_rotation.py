"""Planted negative-control tests for dd-4fa9 mirror_key cache addressing and stale pins."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

import read


def test_mirror_key_rotation_uses_distinct_cache_keys_on_same_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = "https://a.test/archive.zip"
    old_bytes = b"mirror-v4-payload"
    new_bytes = b"mirror-v7-payload"
    old_sha = hashlib.sha256(old_bytes).hexdigest()
    new_sha = hashlib.sha256(new_bytes).hexdigest()
    old_key = f"raw/dad_data_mirrors/{old_sha}/archive.zip"
    new_key = f"raw/dad_data_mirrors/{new_sha}/archive.zip"

    old_read = {"by_hand": True, "sha256": old_sha, "mirror_key": old_key}
    new_read = {"by_hand": True, "sha256": new_sha, "mirror_key": new_key}
    assert read.request(url, old_read) != read.request(url, new_read)

    # Unkeyed by_hand contract keeps exact backwards-compatible key and fail-closed behavior.
    unkeyed_read = {"by_hand": True, "sha256": old_sha}
    assert read.request(url, unkeyed_read) == json.dumps(
        [url, None, None, None, None], sort_keys=True
    )
    with pytest.raises(FileNotFoundError, match="in a browser"):
        read.fetch(url, unkeyed_read, tmp_path / "unkeyed")

    monkeypatch.setattr(read, "_raw_mirror_config", lambda: ("acct", "bucket", "tok"))
    seen: list[str] = []

    def fake_mirror_dl(
        mirror_key: str, expected_sha: str, dest: Path, *_cfg: str
    ) -> tuple[int, str]:
        seen.append(mirror_key)
        payload = old_bytes if mirror_key == old_key else new_bytes
        digest = hashlib.sha256(payload).hexdigest()
        assert digest == expected_sha
        dest.write_bytes(payload)
        return len(payload), digest

    monkeypatch.setattr(read, "_download_r2_mirror_to_file", fake_mirror_dl)

    raw_old, rec_old = read.fetch(url, old_read, tmp_path)
    raw_new, rec_new = read.fetch(url, new_read, tmp_path)
    assert raw_old != raw_new
    assert raw_old.read_bytes() == old_bytes
    assert raw_new.read_bytes() == new_bytes
    assert rec_old["sha256"] == old_sha
    assert rec_new["sha256"] == new_sha
    assert seen == [old_key, new_key]

    # Re-reading either pinned revision stays cached without re-downloading.
    assert read.fetch(url, old_read, tmp_path)[0] == raw_old
    assert read.fetch(url, new_read, tmp_path)[0] == raw_new
    assert seen == [old_key, new_key]

    # Missing raw with existing sidecar re-fetches from the pinned R2 mirror into the same key.
    raw_new.unlink()
    assert read.fetch(url, new_read, tmp_path)[0] == raw_new
    assert raw_new.read_bytes() == new_bytes
    assert seen == [old_key, new_key, new_key]


def test_non_by_hand_pinned_url_refetches_stale_cache_atomically(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = "https://a.test/data.csv"
    v1_bytes = b"col\n1\n"
    v2_bytes = b"col\n2\n"
    v1_sha = hashlib.sha256(v1_bytes).hexdigest()
    v2_sha = hashlib.sha256(v2_bytes).hexdigest()

    served = {"payload": v1_bytes, "calls": 0}

    def fake_dl(_address: str, _read: dict, dest: Path) -> tuple[int, str]:
        served["calls"] += 1
        data = served["payload"]
        dest.write_bytes(data)
        return len(data), hashlib.sha256(data).hexdigest()

    monkeypatch.setattr(read, "_download_with_retries_to_file", fake_dl)

    # Initial fetch caches v1.
    raw_v1, rec_v1 = read.fetch(url, {"sha256": v1_sha}, tmp_path)
    assert (raw_v1.read_bytes(), rec_v1["sha256"], served["calls"]) == (v1_bytes, v1_sha, 1)

    # Contract rotates pin to v2 while upstream still serves v1 -> fails closed and keeps v1 intact.
    with pytest.raises(ValueError, match="sha256"):
        read.fetch(url, {"sha256": v2_sha}, tmp_path)
    assert served["calls"] == 2
    assert raw_v1.read_bytes() == v1_bytes
    assert json.loads((tmp_path / f"{raw_v1.name}.json").read_text())["sha256"] == v1_sha
    assert list(tmp_path.glob(".*.tmp")) == []
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".")] == []

    # Upstream now serves v2 -> stale cached pin atomically re-fetches v2 without refresh=True.
    served["payload"] = v2_bytes
    raw_v2, rec_v2 = read.fetch(url, {"sha256": v2_sha}, tmp_path)
    assert served["calls"] == 3
    assert raw_v2 == raw_v1
    assert raw_v2.read_bytes() == v2_bytes
    assert rec_v2["sha256"] == v2_sha
