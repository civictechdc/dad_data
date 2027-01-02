"""Tests for `read_archive.py` streaming, gzip-wrapped ZIP wildcards, and `read_*.py` tracking."""

from __future__ import annotations

import gzip
import io
from pathlib import Path
from typing import Any
import zipfile

import pytest

import answers_receipts
import publish_gates
import read
import read_archive

ROOT = Path(__file__).resolve().parents[1]


def _build_mixed_zip_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("b/2.csv", "a\n2\n")
        archive.writestr("b/1.csv", "a\n1\n")
        archive.writestr("b/notes.txt", "ignore\n")
        archive.writestr("__MACOSX/b/1.csv", b"\x00\xff__META__")
        archive.writestr("b/._1.csv", b"\x00\xff__APPLEDOUBLE__")
        archive.writestr(".DS_Store", b"\x00\xff__FINDER__")
        archive.writestr("b/", b"")
        archive.writestr("b/fake.csv/", b"")
    return buf.getvalue()


def _build_metadata_only_zip_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("__MACOSX/a.csv", b"\x00\xff")
        archive.writestr("._a.csv", b"\x00\xff")
        archive.writestr("dir.csv/", b"")
    return buf.getvalue()


def test_read_reexports_read_archive_entrypoints() -> None:
    assert read.GZIP == read_archive.GZIP
    assert read.unpacked is read_archive.unpacked
    assert read.files_inside is read_archive.files_inside
    assert read._is_ignored_zip_member is read_archive._is_ignored_zip_member
    assert read._matching_zip_members is read_archive._matching_zip_members
    assert read.survey_inputs_digest is publish_gates.survey_inputs_digest


def test_gzip_wrapped_zip_wildcards_filter_metadata_and_fail_closed(tmp_path: Path) -> None:
    gz_zip_bytes = gzip.compress(_build_mixed_zip_bytes())
    gz_zip_path = tmp_path / "archive.zip.gz"
    gz_zip_path.write_bytes(gz_zip_bytes)

    for source in (gz_zip_bytes, gz_zip_path):
        found = read_archive.files_inside(source, {"format": "csv", "member": "*.csv"})
        assert [item["member"] for item in found] == ["b/1.csv", "b/2.csv"]
        assert read.raw_table("a", {"format": "csv", "member": "*.csv"}, source).to_pylist() == [
            {"a": "1"},
            {"a": "2"},
        ]
        with pytest.raises(ValueError, match="no file inside it is named c/\\*.csv"):
            read_archive.files_inside(source, {"format": "csv", "member": "c/*.csv"})

    meta_only_gz = gzip.compress(_build_metadata_only_zip_bytes())
    with pytest.raises(ValueError, match="no file inside it is named \\*.csv"):
        read_archive.files_inside(meta_only_gz, {"format": "csv", "member": "*.csv"})


@pytest.mark.parametrize("raise_mid_stream", [False, True])
def test_unpacked_closes_raw_gzip_and_zip_handles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raise_mid_stream: bool
) -> None:
    archive_path = tmp_path / "data.zip.gz"
    archive_path.write_bytes(gzip.compress(_build_mixed_zip_bytes()))

    captured: dict[str, Any] = {}
    orig_open = Path.open
    orig_gzip = read_archive.gzip.GzipFile
    orig_zip = read_archive.zipfile.ZipFile

    def spy_open(self: Path, *args, **kwargs):
        handle = orig_open(self, *args, **kwargs)
        if self == archive_path:
            captured["raw"] = handle
        return handle

    def spy_gzip(*args, **kwargs):
        handle = orig_gzip(*args, **kwargs)
        captured["gzip"] = handle
        return handle

    def spy_zip(*args, **kwargs):
        handle = orig_zip(*args, **kwargs)
        captured["zip"] = handle
        return handle

    monkeypatch.setattr(Path, "open", spy_open)
    monkeypatch.setattr(read_archive.gzip, "GzipFile", spy_gzip)
    monkeypatch.setattr(read_archive.zipfile, "ZipFile", spy_zip)

    if raise_mid_stream:
        with (
            pytest.raises(RuntimeError, match="mid-stream boom"),
            read_archive.unpacked(archive_path, {"member": "b/1.csv"}) as stream,
        ):
            assert stream.readline() == b"a\n"
            assert not captured["raw"].closed
            assert not captured["gzip"].closed
            assert captured["zip"].fp is not None
            raise RuntimeError("mid-stream boom")
    else:
        with read_archive.unpacked(archive_path, {"member": "b/1.csv"}) as stream:
            assert stream.read() == b"a\n1\n"
            assert not captured["raw"].closed
            assert not captured["gzip"].closed
            assert captured["zip"].fp is not None

    assert stream.closed
    assert captured["raw"].closed
    assert captured["gzip"].closed
    assert captured["zip"].fp is None


def test_unpacked_and_files_inside_close_handles_on_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive_path = tmp_path / "data.zip.gz"
    archive_path.write_bytes(gzip.compress(_build_mixed_zip_bytes()))

    captured: list[list[Any]] = []
    orig_open = Path.open
    orig_gzip = read_archive.gzip.GzipFile
    orig_zip = read_archive.zipfile.ZipFile

    def spy_open(self: Path, *args, **kwargs):
        handle = orig_open(self, *args, **kwargs)
        if self == archive_path:
            captured.append([handle, None, None])
        return handle

    def spy_gzip(*args, **kwargs):
        handle = orig_gzip(*args, **kwargs)
        captured[-1][1] = handle
        return handle

    def spy_zip(*args, **kwargs):
        handle = orig_zip(*args, **kwargs)
        captured[-1][2] = handle
        return handle

    monkeypatch.setattr(Path, "open", spy_open)
    monkeypatch.setattr(read_archive.gzip, "GzipFile", spy_gzip)
    monkeypatch.setattr(read_archive.zipfile, "ZipFile", spy_zip)

    with pytest.raises(KeyError):
        read_archive.unpacked(archive_path, {"member": "missing.csv"})
    with pytest.raises(ValueError, match="no file inside it"):
        read_archive.files_inside(archive_path, {"format": "csv", "member": "none/*.csv"})

    assert len(captured) == 2
    for raw_fh, gz_fh, zf in captured:
        assert raw_fh.closed
        assert gz_fh.closed
        assert zf.fp is None


def test_recipe_and_survey_inputs_digest_auto_track_read_modules(tmp_path: Path) -> None:
    here = tmp_path / "answers"
    for rel in (
        "answers/tables",
        "answers/assets",
        "answers/contracts",
        "functions",
        "shared",
        "sources",
    ):
        (tmp_path / rel).mkdir(parents=True)
    for rel, body in (
        ("answers.py", "# a\n"),
        ("answers_io.py", "# io\n"),
        ("answers_receipts.py", "# receipts\n"),
        ("answers.ddk.json", "{}\n"),
        ("answers/limits.json", "{}\n"),
        ("answers/sources.json", "{}\n"),
        ("uv.lock", "# lock\n"),
        ("read.py", "# read\n"),
        ("read_http.py", "# http\n"),
        ("read_archive.py", "# archive v1\n"),
    ):
        (tmp_path / rel).write_text(body, encoding="utf-8")

    def digests() -> tuple[str, str]:
        return (
            answers_receipts.recipe(root=tmp_path, here=here),
            publish_gates.survey_inputs_digest("raw", tmp_path),
        )

    base_recipe, base_survey = digests()

    # Editing read.py or read_archive.py changes both digests.
    read_file = tmp_path / "read.py"
    read_file.write_text("# read v2\n", encoding="utf-8")
    r_read, s_read = digests()
    assert r_read != base_recipe
    assert s_read != base_survey
    read_file.write_text("# read\n", encoding="utf-8")
    assert digests() == (base_recipe, base_survey)

    read_archive_file = tmp_path / "read_archive.py"
    read_archive_file.write_text("# archive v2\n", encoding="utf-8")
    r2, s2 = digests()
    assert r2 != base_recipe
    assert s2 != base_survey
    read_archive_file.write_text("# archive v1\n", encoding="utf-8")
    assert digests() == (base_recipe, base_survey)

    # Adding and editing a brand-new read_extra.py sibling auto-invalidates both digests.
    extra = tmp_path / "read_extra.py"
    extra.write_text("# extra v1\n", encoding="utf-8")
    r3, s3 = digests()
    assert r3 != base_recipe
    assert s3 != base_survey
    extra.write_text("# extra v2\n", encoding="utf-8")
    r4, s4 = digests()
    assert r4 != r3
    assert s4 != s3
    extra.unlink()
    assert digests() == (base_recipe, base_survey)

    # Verify the real repo exposes both extracted read_*.py modules.
    assert sorted(p.name for p in ROOT.glob("read_*.py")) == ["read_archive.py", "read_http.py"]
