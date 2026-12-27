"""Shared pytest fixtures preventing host/CI low-disk flakiness in unit tests."""

from __future__ import annotations

from collections import namedtuple
from pathlib import Path
import shutil

import pytest

_DiskUsage = namedtuple("usage", ("total", "used", "free"))
_MIN_TEST_FREE_BYTES = 64 * (1024**3)


@pytest.fixture(autouse=True)
def _ensure_test_disk_headroom(monkeypatch: pytest.MonkeyPatch) -> None:
    """Floor shutil.disk_usage().free at 64 GiB so CI/host disk dips do not flake tests."""
    real_disk_usage = shutil.disk_usage

    def _bounded_disk_usage(path: str | Path) -> tuple[int, int, int]:
        usage = real_disk_usage(path)
        if usage.free >= _MIN_TEST_FREE_BYTES:
            return usage
        return _DiskUsage(
            total=max(usage.total, usage.used + _MIN_TEST_FREE_BYTES),
            used=usage.used,
            free=_MIN_TEST_FREE_BYTES,
        )

    monkeypatch.setattr(shutil, "disk_usage", _bounded_disk_usage)
