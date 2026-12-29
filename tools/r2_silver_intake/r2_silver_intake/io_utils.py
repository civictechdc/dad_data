"""Shared text decoding, Parquet I/O, Arrow schema conversion, and bounded DuckDB sessions."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import tempfile
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa

from r2_silver_intake.compression_utils import (
    COMPRESSED_DECOMPRESS_ERRORS,
    decompress_bytes_if_needed,
)

PARQUET_KWARGS: dict[str, Any] = {
    "engine": "pyarrow",
    "compression": "zstd",
    "compression_level": 3,
    "index": False,
    "write_statistics": True,
}

_EXACT_INT_FLOAT64_LIMIT: float = float(1 << 53)
DEFAULT_FILE_MODE: int = 0o644


def detect_bomless_utf16(raw: bytes, *, scan_bytes: int = 4096) -> str | None:
    """Detect BOM-less UTF-16LE/BE text via alternating-NUL byte density.

    Returns ``"utf-16-le"``, ``"utf-16-be"``, or ``None`` when ``raw`` does not exhibit
    alternating NUL structure (``null_ratio >= 0.15`` and ``even_nulls/half > 0.7`` or
    ``odd_nulls/half > 0.7`` over ``min(len(raw), scan_bytes)``).
    """
    sample = raw[:scan_bytes]
    if len(sample) < 4:
        return None
    null_ratio = sample.count(b"\x00") / len(sample)
    if null_ratio < 0.15:
        return None
    even_nulls = sum(1 for i in range(0, len(sample), 2) if sample[i] == 0)
    odd_nulls = sum(1 for i in range(1, len(sample), 2) if sample[i] == 0)
    half = max(len(sample) // 2, 1)
    even_ratio = even_nulls / half
    odd_ratio = odd_nulls / half
    if even_ratio > 0.7 and odd_ratio < 0.1:
        return "utf-16-be"
    if odd_ratio > 0.7 and even_ratio < 0.1:
        return "utf-16-le"
    return None


def decode_text_bytes(raw: bytes, *, hint_encoding: str = "") -> str:
    """Decode raw bytes to text, honoring BOMs/BOM-less UTF-16 and failing closed on binary.

    Handles:
    - GZIP/BZIP2 unwrap when magic bytes match ``b"\\x1f\\x8b"`` or ``b"BZh"`` (corrupt
      streams raise ``ValueError("corrupt_compressed_text: ...")``).
    - Fail-closed magic-byte rejection for ZIP/PK00, PDF, Parquet (``PAR1``), and OLE2 XLS.
    - UTF-16 with BOM, explicit ``hint_encoding``, or BOM-less alternating-NUL detection.
    - UTF-8 BOM stripping, UTF-8 / cp1252 fallback, and DOS EOF (``\\x1a``) stripping.
    - Isolated NUL stripping (<1% density on non-UTF-16; <=5% isolated field-marker NULs
      without packed ``\\x00\\x00\\x00\\x00`` binary blocks on UTF-16 SQL Server BCP exports);
      fail-closed otherwise and on >2% ctrl/U+FFFD.
    """
    try:
        raw = decompress_bytes_if_needed(raw)
    except COMPRESSED_DECOMPRESS_ERRORS as exc:
        raise ValueError(f"corrupt_compressed_text: {type(exc).__name__}") from exc
    if raw[:4] in (b"PK\x03\x04", b"PK00", b"%PDF", b"PAR1"):
        raise ValueError("binary_container_not_text")
    if raw[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        raise ValueError("ole2_xls_not_text")
    if not raw:
        return ""

    decoded_utf16 = False
    hint_low = hint_encoding.lower().strip()
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        text = raw.decode("utf-16", errors="replace").lstrip("\ufeff")
        decoded_utf16 = True
    elif hint_low.startswith(("utf-16", "utf_16")):
        if "le" in hint_low:
            enc = "utf-16-le"
        elif "be" in hint_low:
            enc = "utf-16-be"
        else:
            enc = detect_bomless_utf16(raw) or "utf-16"
        text = raw.decode(enc, errors="replace").lstrip("\ufeff")
        decoded_utf16 = True
    elif raw[:3] == b"\xef\xbb\xbf":
        text = raw.decode("utf-8-sig", errors="replace")
    elif (bomless_enc := detect_bomless_utf16(raw)) is not None:
        text = raw.decode(bomless_enc, errors="replace").lstrip("\ufeff")
        decoded_utf16 = True
    elif hint_low in ("iso-8859-1", "latin-1", "latin1"):
        text = raw.decode("latin-1")
    else:
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("cp1252", errors="replace")

    # Strip trailing DOS EOF (Ctrl-Z, \x1a) markers found in legacy county CSV exports
    # before evaluating control-byte density so short valid CSVs don't trip the >2% guard.
    if text.endswith("\x1a"):
        text = text.rstrip("\x1a")

    # Fail closed if decoded prefix looks like binary garbage (>=1% nulls on non-UTF-16 or >2%
    # control bytes). Legitimate SQL Server BCP UTF-16 exports (e.g. NC provisional_*.txt and
    # polling places) encode NULL columns as isolated U+0000 field markers ("\t\x00\t", ~1.5%
    # density): allow up to <=5% isolated NULs on UTF-16 while rejecting packed "\x00\x00\x00\x00"
    # binary zero blocks and stripping NULs cleanly before checking control characters.
    probe = text[:8192]
    if probe:
        null_count = probe.count("\x00")
        if null_count > 0:
            null_ratio = null_count / len(probe)
            if "\x00\x00\x00\x00" in text:
                raise ValueError("binary_null_bytes_in_text")
            if decoded_utf16:
                if null_ratio > 0.05 or (text.count("\x00") / len(text)) > 0.05:
                    raise ValueError("binary_null_bytes_in_text")
            elif null_ratio >= 0.01 or (text.count("\x00") / len(text)) >= 0.01:
                raise ValueError("binary_null_bytes_in_text")
            text = text.replace("\x00", "")
            probe = text[:8192]
        elif "\x00" in text:
            if "\x00\x00\x00\x00" in text:
                raise ValueError("binary_null_bytes_in_text")
            if decoded_utf16:
                if (text.count("\x00") / len(text)) > 0.05:
                    raise ValueError("binary_null_bytes_in_text")
                text = text.replace("\x00", "")
                probe = text[:8192]
            elif (text.count("\x00") / len(text)) >= 0.01:
                raise ValueError("binary_null_bytes_in_text")
            else:
                text = text.replace("\x00", "")
                probe = text[:8192]
        if probe:
            ctrl = sum(
                1
                for ch in probe
                if (ord(ch) < 32 and ch not in ("\n", "\r", "\t")) or ch == "\ufffd"
            )
            if (ctrl / len(probe)) > 0.02:
                raise ValueError("binary_control_bytes_in_text")
    if "\x1a" in text:
        text = text.replace("\x1a", "")
    return text


def apply_default_file_mode(path: Path) -> None:
    """Ensure atomically written files get readable `0o644` permissions instead of `0o600`."""
    if os.name == "posix":
        os.chmod(path, DEFAULT_FILE_MODE)


def _normalize_large_strings_for_parquet(df: pd.DataFrame) -> pd.DataFrame:
    """Cast `StringDtype` / Arrow `large_string` columns to canonical Arrow `string` (`Utf8`)."""
    to_cast = [
        col
        for col, dtype in df.dtypes.items()
        if isinstance(dtype, pd.StringDtype)
        or (isinstance(dtype, pd.ArrowDtype) and pa.types.is_large_string(dtype.pyarrow_dtype))
    ]
    if not to_cast:
        return df
    out = df.copy(deep=False)
    target = pd.ArrowDtype(pa.string())
    for col in to_cast:
        out[col] = out[col].astype(target)
    return out


def write_parquet_atomic(
    df: pd.DataFrame,
    path: Path,
    *,
    single_row_group: bool = True,
) -> Path:
    """Write a ZSTD-3 Parquet file atomically via a sibling temporary file.

    Normalizes pandas `StringDtype` and Arrow `large_string` columns to canonical Arrow `string`
    (`Utf8`) so join keys share one exact physical type across all emitted Parquets.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    out_df = _normalize_large_strings_for_parquet(df)
    kwargs: dict[str, Any] = dict(PARQUET_KWARGS)
    if single_row_group:
        kwargs["row_group_size"] = max(len(out_df), 1)

    with tempfile.NamedTemporaryFile(
        dir=target.parent,
        prefix=f".{target.name}.",
        suffix=".tmp",
        delete=False,
    ) as tmp_file:
        tmp_path = Path(tmp_file.name)

    try:
        out_df.to_parquet(tmp_path, **kwargs)
        apply_default_file_mode(tmp_path)
        os.replace(tmp_path, target)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    return target


def write_text_atomic(
    content: str,
    path: Path,
    *,
    encoding: str = "utf-8",
) -> Path:
    """Write text atomically via a sibling temporary file and `os.replace`."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding=encoding,
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp_file:
            tmp_path = Path(tmp_file.name)
            tmp_file.write(content)
        apply_default_file_mode(tmp_path)
        os.replace(tmp_path, target)
    except BaseException:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise
    return target


def file_sha256(path: Path) -> str:
    """Compute lowercase hexadecimal SHA-256 digest of `path` using streaming reads."""
    with Path(path).open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def coerce_arrow_int(series: pd.Series, dtype: pd.ArrowDtype) -> pd.Series:
    """Coerce `series` to nullable Arrow integer without float64 precision loss on int strings."""
    if pd.api.types.is_integer_dtype(series.dtype):
        return series.astype(dtype)
    if pd.api.types.is_float_dtype(series.dtype):
        non_null = series.dropna()
        if not non_null.empty and not is_exact_int_array(
            non_null.to_numpy(dtype="float64", copy=False)
        ):
            raise TypeError(
                "cannot safely cast non-equivalent float Series (fractional, non-finite, or "
                "beyond float64 exact-integer precision) to integer"
            )
        return series.astype("Float64").astype("Int64").astype(dtype)

    parsed: list[int | None] = []
    for val in series.tolist():
        if val is None:
            parsed.append(None)
            continue
        if isinstance(val, (bool, np.bool_)):
            parsed.append(int(val))
            continue
        if isinstance(val, (int, np.integer)):
            parsed.append(int(val))
            continue
        if isinstance(val, (float, np.floating)):
            if np.isnan(val):
                parsed.append(None)
                continue
            if (
                not np.isfinite(val)
                or val != np.trunc(val)
                or abs(float(val)) >= _EXACT_INT_FLOAT64_LIMIT
            ):
                raise TypeError(f"cannot safely cast non-equivalent float {val!r} to integer")
            parsed.append(int(val))
            continue
        if pd.isna(val):
            parsed.append(None)
            continue
        text = str(val).strip()
        if not text:
            parsed.append(None)
            continue
        try:
            parsed.append(int(text))
            continue
        except ValueError:
            pass
        try:
            fval = float(text)
        except ValueError:
            parsed.append(None)
            continue
        if np.isnan(fval):
            parsed.append(None)
            continue
        if not np.isfinite(fval) or fval != np.trunc(fval) or abs(fval) >= _EXACT_INT_FLOAT64_LIMIT:
            raise TypeError(f"cannot safely cast non-equivalent float {text!r} to integer")
        parsed.append(int(fval))
    return pd.Series(parsed, index=series.index, dtype=dtype)


def to_arrow_string(series: pd.Series) -> pd.Series:
    """Safely cast any Series (including mixed-type object Series) to nullable Arrow string."""
    target_dtype = pd.ArrowDtype(pa.string())
    if series.dtype == target_dtype:
        return series
    return series.astype("string").astype(target_dtype)


def apply_arrow_schema(
    df: pd.DataFrame,
    schema: pa.Schema | Sequence[tuple[str, pa.DataType]],
) -> pd.DataFrame:
    """Enforce exact column order and nullable Arrow dtypes on empty or populated DataFrames."""
    fields: list[tuple[str, pa.DataType]] = (
        [(field.name, field.type) for field in schema]
        if isinstance(schema, pa.Schema)
        else list(schema)
    )
    if df.empty:
        return pd.DataFrame(
            {col: pd.Series([], dtype=pd.ArrowDtype(pa_type)) for col, pa_type in fields}
        )

    out = df.copy()
    for col, pa_type in fields:
        dtype = pd.ArrowDtype(pa_type)
        if col not in out.columns:
            out[col] = pd.Series([pd.NA] * len(out), index=out.index, dtype=dtype)
        elif out[col].dtype == dtype:
            continue
        elif isinstance(out[col].dtype, pd.ArrowDtype) and pa.types.is_null(
            out[col].dtype.pyarrow_dtype
        ):
            out[col] = out[col].astype(dtype)
        elif pa.types.is_integer(pa_type):
            out[col] = coerce_arrow_int(out[col], dtype)
        elif pa.types.is_floating(pa_type):
            out[col] = pd.to_numeric(out[col], errors="coerce").astype("Float64").astype(dtype)
        elif pa.types.is_boolean(pa_type):
            out[col] = out[col].astype("boolean").astype(dtype)
        elif pa.types.is_string(pa_type):
            out[col] = to_arrow_string(out[col])
        elif pa.types.is_large_string(pa_type):
            out[col] = out[col].astype("string").astype(dtype)
        else:
            out[col] = out[col].astype(dtype)
    return out.loc[:, [col for col, _ in fields]]


def is_exact_int_array(values: pd.Series | np.ndarray) -> bool:
    """Return True iff all values are finite exact integers (strict < 2^53 for float/object)."""
    if isinstance(values, pd.Series):
        if pd.api.types.is_integer_dtype(values.dtype):
            return not bool(values.isna().any())
        arr = values.to_numpy(dtype=np.float64, na_value=np.nan)
    else:
        raw = np.asarray(values)
        if np.issubdtype(raw.dtype, np.integer):
            return True
        arr = np.asarray(raw, dtype=np.float64)
    return arr.size == 0 or bool(
        np.all(np.isfinite(arr) & (arr == np.trunc(arr)) & (np.abs(arr) < _EXACT_INT_FLOAT64_LIMIT))
    )


DEFAULT_DUCKDB_MEMORY_LIMIT = "2GB"
DEFAULT_DUCKDB_MAX_TEMP_SIZE = "8GB"


def bounded_duckdb_pragmas(
    *,
    memory_limit: str = DEFAULT_DUCKDB_MEMORY_LIMIT,
    threads: int = 1,
    temp_directory: Path | None = None,
    max_temp_directory_size: str = DEFAULT_DUCKDB_MAX_TEMP_SIZE,
    preserve_insertion_order: bool | None = None,
    load_spatial: bool = False,
) -> str:
    """Build DuckDB resource-bound SET pragmas with explicit memory and temp-spill ceilings."""

    def _q(val: str) -> str:
        return "'" + val.replace("'", "''") + "'"

    stmts = [
        f"SET memory_limit = {_q(memory_limit)};",
        f"SET threads = {max(1, int(threads))};",
        f"SET max_temp_directory_size = {_q(max_temp_directory_size)};",
    ]
    if temp_directory is not None:
        stmts.append(f"SET temp_directory = {_q(str(temp_directory.resolve()))};")
    if preserve_insertion_order is not None:
        stmts.append(
            f"SET preserve_insertion_order = {'true' if preserve_insertion_order else 'false'};"
        )
    if load_spatial:
        stmts.append("LOAD spatial;")
        stmts.append("SET geometry_always_xy = true;")
    return "\n".join(stmts) + "\n"


def iter_table_rows(table: pa.Table, *, batch_size: int = 4096) -> Iterator[dict[str, Any]]:
    """Stream PyArrow table rows in bounded RecordBatch chunks without full-table to_pylist()."""
    for batch in table.to_batches(max_chunksize=max(1, int(batch_size))):
        yield from batch.to_pylist()


@contextmanager
def open_bounded_duckdb(
    *,
    memory_limit: str = DEFAULT_DUCKDB_MEMORY_LIMIT,
    threads: int = 1,
    max_temp_directory_size: str = DEFAULT_DUCKDB_MAX_TEMP_SIZE,
    preserve_insertion_order: bool | None = None,
    load_spatial: bool = False,
    spill_prefix: str = "r2_duckdb_spill_",
    spill_parent: Path | None = None,
) -> Iterator[Any]:
    """Open an in-memory DuckDB connection with bounded RAM and managed temp spill dir."""
    import duckdb

    with tempfile.TemporaryDirectory(dir=spill_parent, prefix=spill_prefix) as spill_td:
        con = duckdb.connect(":memory:")
        try:
            con.execute(
                bounded_duckdb_pragmas(
                    memory_limit=memory_limit,
                    threads=threads,
                    temp_directory=Path(spill_td),
                    max_temp_directory_size=max_temp_directory_size,
                    preserve_insertion_order=preserve_insertion_order,
                    load_spatial=load_spatial,
                )
            )
            yield con
        finally:
            con.close()
