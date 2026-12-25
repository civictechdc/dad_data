"""Reusable Wave 2A adapters: delimited CSV/TSV/TXT (DuckDB v2.0.0), Excel (calamine), tar.gz."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Sequence
import csv
import io
import json
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
from typing import Any

import pandas as pd

from r2_silver_intake.excel_helpers import list_excel_sheets_calamine, read_excel_calamine
from r2_silver_intake.intake.schema_probe import sniff_csv_header_and_dialect

_SUBTOTAL_LABEL_RE = ("total", "grand total", "subtotal", "county total", "state total")
_PURE_NUMBER_RE = re.compile(
    r"^[+-]?(?:(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?|\d{1,3}(?:,\d{3})+(?:\.\d+)?)$"
)
_CTRL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_NON_TABULAR_TAR_EXTS: tuple[str, ...] = (
    ".pdf",
    ".json",
    ".jsonl",
    ".ndjson",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".tif",
    ".tiff",
    ".webp",
    ".bmp",
    ".zip",
    ".gz",
    ".bz2",
    ".xz",
    ".tar",
    ".tgz",
    ".7z",
    ".rar",
    ".shp",
    ".shx",
    ".dbf",
    ".prj",
    ".cpg",
    ".sbn",
    ".sbx",
    ".gpkg",
    ".kml",
    ".kmz",
    ".fgb",
    ".geojson",
    ".xml",
    ".html",
    ".htm",
    ".md",
    ".markdown",
    ".doc",
    ".docx",
    ".ppt",
    ".pptx",
    ".parquet",
    ".sqlite",
    ".sqlite3",
    ".db",
    ".rds",
    ".dta",
    ".sav",
    ".py",
    ".sh",
    ".js",
    ".css",
    ".exe",
    ".dll",
    ".so",
    ".dylib",
    ".bin",
)
_BINARY_MAGIC_PREFIXES: tuple[bytes, ...] = (
    b"%PDF",
    b"PK\x03\x04",
    b"PK00",
    b"\x89PNG\r\n\x1a\n",
    b"\xff\xd8\xff",
    b"PAR1",
    b"\x1f\x8b",
    b"BZh",
    b"\xfd7zXZ\x00",
    b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1",
    b"SQLite format 3\x00",
)


def _is_pure_number_cell(value: Any) -> bool:
    """Return True when ``value`` parses as a pure number or Census/Stata ``.`` missing token."""
    if value is None:
        return False
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return not pd.isna(value)
    s = str(value).strip()
    if not s:
        return False
    if s == ".":
        return True
    return _PURE_NUMBER_RE.match(s) is not None


def _is_year_header_token(token: str) -> bool:
    """Return True for clean 4-digit calendar year labels like ``2020`` (avoid headerless FP)."""
    s = token.strip()
    return len(s) == 4 and s.isdigit() and 1900 <= int(s) <= 2099


def is_headerless_first_row(
    row0: Sequence[Any],
    row1: Sequence[Any] | None = None,
) -> bool:
    """Conservatively detect when ``row0`` is data rather than a column header row.

    Returns ``True`` when ``len(row0) >= 4`` (with at least 4 non-empty cells) and either:
    - ``>= 40%`` of ``row0`` cells parse as pure numbers (e.g., ``7562464``, ``0000001``,
      ``.``, ``-12.3``), or
    - ``row0`` contains numeric cells whose column positions match ``row1``'s numeric columns
      (or match ``row1``'s numeric columns alongside repeated literal code tokens).

    Guards against false positives on year-indexed column headers like
    ``County, State, 2018, 2020, 2022, 2024``.
    """
    r0 = ["" if (v is None or pd.isna(v)) else str(v).strip() for v in row0]
    if len(r0) < 4:
        return False
    if sum(1 for c in r0 if c) < 4:
        return False

    num_flags0 = [_is_pure_number_cell(c) for c in r0]
    num_cells0 = [c for c, flag in zip(r0, num_flags0, strict=True) if flag]
    num_count0 = len(num_cells0)
    if num_count0 == 0:
        return False

    r1: list[str] | None = None
    if row1 is not None:
        r1 = ["" if (v is None or pd.isna(v)) else str(v).strip() for v in row1]

    # Guard against year-column headers (e.g., County, State, 2018, 2020, 2022, 2024).
    all_distinct_years = all(_is_year_header_token(c) for c in num_cells0) and len(
        set(num_cells0)
    ) == len(num_cells0)
    if all_distinct_years:
        repeated_code_with_r1 = False
        if r1 is not None:
            m_y = min(len(r0), len(r1))
            repeated_code_with_r1 = any(
                r0[i] and not num_flags0[i] and r0[i] == r1[i] for i in range(m_y)
            )
        if not repeated_code_with_r1:
            return False

    if (num_count0 / len(r0)) >= 0.40:
        return True

    if r1 is not None:
        m = min(len(r0), len(r1))
        if m >= 4:
            num_flags1 = [_is_pure_number_cell(r1[i]) for i in range(m)]
            r0_n = sum(num_flags0[:m])
            r1_n = sum(num_flags1)
            both_n = sum(1 for i in range(m) if num_flags0[i] and num_flags1[i])
            if r0_n >= 2 and r1_n >= 2 and both_n == r0_n and both_n >= max(2, int(0.75 * r1_n)):
                return True
            repeated_non_num = sum(
                1 for i in range(m) if r0[i] and not num_flags0[i] and r0[i] == r1[i]
            )
            if r0_n >= 1 and both_n == r0_n and repeated_non_num >= 2:
                return True

    return False


def _is_hidden_tar_member(member_name: str) -> bool:
    """Return True for macOS resource forks, ``__MACOSX/`` entries, or hidden dotfiles."""
    norm = member_name.replace("\\", "/")
    parts = [p for p in norm.split("/") if p]
    if not parts:
        return True
    if any(p == "__MACOSX" for p in parts):
        return True
    base = parts[-1]
    return base.startswith(".") or base in ("Thumbs.db", "desktop.ini")


def _looks_like_delimited_text_bytes(raw: bytes) -> bool:
    """Sniff the first 4 KiB for valid UTF-8/latin-1 multi-line CSV/TSV content."""
    head = raw[:4096]
    if not head.strip():
        return False
    if b"\x00" in head:
        return False
    if head.startswith(_BINARY_MAGIC_PREFIXES):
        return False
    try:
        text = head.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = head.decode("latin-1")
    if text and (len(_CTRL_CHAR_RE.findall(text)) / len(text)) > 0.01:
        return False

    stripped = text.lstrip()
    if stripped.startswith(("{", "[", "<", "\\section", "\\subsection")):
        return False

    lines = [ln for ln in text.splitlines() if ln.strip()]
    if len(raw) > 4096 and not head.endswith((b"\n", b"\r")) and len(lines) > 2:
        lines = lines[:-1]
    if len(lines) < 2:
        return False

    sample_lines = lines[:10]
    for delim in (",", "\t"):
        counts: list[int] = []
        for ln in sample_lines:
            if delim not in ln:
                counts.append(1)
                continue
            try:
                counts.append(len(next(csv.reader([ln], delimiter=delim))))
            except csv.Error:
                counts.append(0)
        ge2 = [c for c in counts if c >= 2]
        if len(ge2) < 2:
            continue
        _, mode_n = Counter(ge2).most_common(1)[0]
        if mode_n >= 2 and mode_n >= (len(sample_lines) / 2.0):
            return True
    return False


def detect_excel_header_row(raw_df: pd.DataFrame, *, max_scan_rows: int = 10) -> int:
    """Detect the true table header row in a raw (``header=None``) Excel sheet.

    Scans up to the first ``max_scan_rows`` rows, skipping leading blank rows and
    single-cell or sparse merged title banner rows when a subsequent row in rows ``0..8``
    has ``>= 2x`` as many non-empty non-numeric header strings, preferring the densest
    unique-text header row above data.
    """
    if raw_df.empty:
        return 0
    n_scan = min(int(max_scan_rows), len(raw_df))
    stats: list[tuple[int, int, int, int]] = []
    # Tuple per row: (n_non_empty, n_text, n_unique_text, n_numeric)
    for i in range(n_scan):
        cells = [str(v).strip() if pd.notna(v) else "" for v in raw_df.iloc[i].tolist()]
        non_empty = [c for c in cells if c]
        text_cells = [c for c in non_empty if not _is_pure_number_cell(c)]
        n_non_empty = len(non_empty)
        n_text = len(text_cells)
        n_unique_text = len({c.lower() for c in text_cells})
        n_numeric = n_non_empty - n_text
        stats.append((n_non_empty, n_text, n_unique_text, n_numeric))

    first_non_blank = next((i for i, st in enumerate(stats) if st[0] > 0), None)
    if first_non_blank is None:
        return 0
    if raw_df.shape[1] <= 1 or first_non_blank >= len(raw_df) - 1:
        return first_non_blank

    candidate_end = min(n_scan, 9)
    max_text_in_window = max(stats[i][1] for i in range(first_non_blank, candidate_end))
    first_non_empty, first_text, _, _ = stats[first_non_blank]

    is_sparse_banner = (first_non_empty <= 1 and max_text_in_window >= 2) or (
        first_text > 0 and max_text_in_window >= (2 * first_text) and max_text_in_window >= 2
    )
    if not is_sparse_banner:
        return first_non_blank

    # Prefer candidate header rows that still have at least one row below them.
    last_row_idx = len(raw_df) - 1
    candidates = [
        i
        for i in range(first_non_blank, candidate_end)
        if stats[i][1] >= 2
        and (stats[i][1] >= 2 * max(first_text, 1) or first_non_empty <= 1)
        and i < last_row_idx
    ]
    if not candidates:
        candidates = [
            i
            for i in range(first_non_blank, candidate_end)
            if stats[i][1] >= 2 and (stats[i][1] >= 2 * max(first_text, 1) or first_non_empty <= 1)
        ]
    if not candidates:
        return first_non_blank

    return max(
        candidates,
        key=lambda i: (stats[i][2], stats[i][1], -stats[i][3], -i),
    )


def _dedupe_excel_header_names(raw_row: Sequence[Any]) -> list[str]:
    seen: Counter[str] = Counter()
    cols: list[str] = []
    for idx, val in enumerate(raw_row):
        base = "" if pd.isna(val) else str(val).strip()
        if not base:
            base = f"Unnamed: {idx}"
        seen[base] += 1
        cols.append(base if seen[base] == 1 else f"{base}.{seen[base] - 1}")
    return cols


def _normalize_excel_sheet_df(raw_df: pd.DataFrame) -> pd.DataFrame:
    """Slice a ``header=None`` Excel sheet at its detected header row and drop blank rows."""
    if raw_df.empty:
        return pd.DataFrame()
    hdr_idx = detect_excel_header_row(raw_df)
    if hdr_idx >= len(raw_df) - 1:
        return pd.DataFrame()

    cols = _dedupe_excel_header_names(raw_df.iloc[hdr_idx].tolist())
    data = raw_df.iloc[hdr_idx + 1 :].copy()
    data.columns = cols

    # Drop completely empty rows (e.g. blank separator rows right below merged headers).
    non_blank_mask = data.apply(
        lambda row: any(pd.notna(v) and str(v).strip() != "" for v in row),
        axis=1,
    )
    data = data.loc[non_blank_mask].reset_index(drop=True)
    if data.empty:
        return data

    # Drop trailing/phantom Unnamed columns that are 100% blank across all data rows.
    keep_cols: list[str] = []
    for col in data.columns:
        if str(col).startswith("Unnamed:") and not any(
            pd.notna(v) and str(v).strip() != "" for v in data[col].tolist()
        ):
            continue
        keep_cols.append(col)
    if keep_cols and len(keep_cols) < len(data.columns):
        data = data.loc[:, keep_cols]
    return data


def drop_subtotal_rows(df: pd.DataFrame, *, key_col: str | None = None) -> tuple[pd.DataFrame, int]:
    """Remove trailing/inline aggregate subtotal rows cleanly while returning count removed."""
    if df.empty:
        return df, 0
    col = key_col if key_col and key_col in df.columns else df.columns[0]
    norm = df[col].astype(str).str.strip().str.lower()
    mask = norm.isin(_SUBTOTAL_LABEL_RE) | norm.str.startswith("total ")
    dropped = int(mask.sum())
    if dropped == 0:
        return df, 0
    return df.loc[~mask].reset_index(drop=True), dropped


def csv_to_parquet_duckdb(
    csv_path: Path,
    out_parquet: Path,
    *,
    delimiter: str = "",
    skip_rows: int = 0,
    memory_limit: str = "2GB",
    threads: int = 4,
    timeout: float = 120.0,
) -> int:
    """Convert CSV/TSV/TXT(.gz) directly to ZSTD Parquet via DuckDB v2.0.0 CLI (-dark-mode).

    Returns the exact Parquet row count verified via DuckDB ``COUNT(*)``.
    """
    duckdb_bin = shutil.which("duckdb")
    if not duckdb_bin:
        raise RuntimeError("duckdb CLI not found on PATH.")
    out_parquet.parent.mkdir(parents=True, exist_ok=True)
    tmp_pq = out_parquet.with_suffix(".parquet.tmp")

    src_sql = str(csv_path.resolve()).replace("'", "''")
    dst_sql = str(tmp_pq.resolve()).replace("'", "''")
    opts = ["header=true", "all_varchar=false", "null_padding=true"]
    if delimiter:
        delim_sql = delimiter.replace("'", "''")
        opts.append(f"delim='{delim_sql}'")
    if skip_rows > 0:
        opts.append(f"skip={int(skip_rows)}")
    opts_str = ", ".join(opts)

    sql = (
        f"SET memory_limit = '{memory_limit}';\n"
        f"SET threads = {int(threads)};\n"
        "SET preserve_insertion_order = false;\n"
        f"COPY (SELECT * FROM read_csv('{src_sql}', {opts_str})) "
        f"TO '{dst_sql}' (FORMAT PARQUET, COMPRESSION ZSTD);\n"
        f"SELECT COUNT(*) AS n FROM read_parquet('{dst_sql}');\n"
    )
    proc = subprocess.run(
        [duckdb_bin, "-no-init", "-dark-mode", "-json"],
        input=sql,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if proc.returncode != 0:
        tmp_pq.unlink(missing_ok=True)
        raise RuntimeError(f"DuckDB csv_to_parquet failed: {proc.stderr.strip()}")
    tmp_pq.replace(out_parquet)
    rows = json.loads(proc.stdout.strip())
    return int(rows[0]["n"])


def read_excel_workbook_calamine(
    path: Path,
    *,
    sheets: Sequence[str] | None = None,
    skip_empty_sheets: bool = True,
    detect_header: bool = True,
) -> dict[str, pd.DataFrame]:
    """Read workbook sheets strictly via shared ``python-calamine`` helpers (never openpyxl).

    When ``detect_header=True`` (default), scans the first 10 rows of each sheet to skip
    leading blank rows and sparse single-cell/merged title banner rows before assigning
    column headers.
    """
    available = list_excel_sheets_calamine(path)
    targets = list(sheets) if sheets is not None else available
    out: dict[str, pd.DataFrame] = {}
    for sname in targets:
        if sname not in available:
            continue
        if detect_header:
            raw_df = read_excel_calamine(path, sheet_name=sname, header=None)
            df = _normalize_excel_sheet_df(raw_df)
        else:
            df = read_excel_calamine(path, sheet_name=sname)
        if skip_empty_sheets and df.empty:
            continue
        out[sname] = df
    return out


parse_excel_workbook_tabular = read_excel_workbook_calamine


def _frame_to_str_cells(df: pd.DataFrame) -> pd.DataFrame:
    """Coerce every cell of a DataFrame to plain string (``""`` for NaN/None)."""
    out = df.copy()
    for col in out.columns:
        out[col] = out[col].map(lambda v: "" if pd.isna(v) else str(v))
    return out


def stream_tar_csv_bundle(
    tar_path: Path,
    *,
    source_r2_key: str,
    member_filter: Callable[[str], bool] | None = None,
    max_members: int = 0,
) -> tuple[pd.DataFrame, list[dict[str, Any]]]:
    """Stream tabular members inside ``.tar`` / ``.tar.gz`` without unpacking the whole archive.

    Supports ``.csv``/``.tsv``, POSIX 100-char tar-truncated or extensionless delimited text
    members (detected by sniffing the first 4 KiB), and ``.xlsx``/``.xls``/``.xlsm`` workbooks.
    Adds ``_source_bundle_key``, ``_source_member``, and ``_source_cols_json`` provenance
    columns and returns ``(combined_df, skipped_log)``.
    """
    frames: list[pd.DataFrame] = []
    skipped: list[dict[str, Any]] = []
    seen = 0

    with (
        tarfile.open(tar_path, "r:*") as tf,
        tempfile.TemporaryDirectory(prefix="tar_bundle_xlsx_") as xlsx_td,
    ):
        xlsx_root = Path(xlsx_td)
        for idx, member in enumerate(tf):
            if not member.isfile():
                continue
            if _is_hidden_tar_member(member.name):
                continue
            if member_filter is not None and not member_filter(member.name):
                continue
            if max_members and seen >= max_members:
                break

            low = member.name.lower()
            is_explicit_delim = low.endswith((".csv", ".tsv"))
            is_excel = low.endswith((".xlsx", ".xls", ".xlsm"))

            if not is_explicit_delim and not is_excel:
                if low.endswith(_NON_TABULAR_TAR_EXTS):
                    continue
                fh = tf.extractfile(member)
                if fh is None:
                    continue
                raw = fh.read()
                if not _looks_like_delimited_text_bytes(raw):
                    continue
            else:
                fh = tf.extractfile(member)
                if fh is None:
                    continue
                raw = fh.read()

            if not raw.strip():
                skipped.append({"member": member.name, "reason": "empty"})
                continue

            if is_excel:
                ext = ".xls" if low.endswith(".xls") else ".xlsx"
                tmp_xlsx = xlsx_root / f"member_{idx}{ext}"
                try:
                    tmp_xlsx.write_bytes(raw)
                    sheets = read_excel_workbook_calamine(tmp_xlsx)
                except Exception as exc:
                    skipped.append({"member": member.name, "reason": str(exc)[:120]})
                    continue
                finally:
                    tmp_xlsx.unlink(missing_ok=True)
                added_any = False
                for sname, sdf in sheets.items():
                    if sdf.empty:
                        continue
                    str_df = _frame_to_str_cells(sdf)
                    str_df["_source_bundle_key"] = source_r2_key
                    str_df["_source_member"] = f"{member.name}::{sname}"
                    str_df["_source_cols_json"] = json.dumps(list(str_df.columns))
                    frames.append(str_df)
                    added_any = True
                if not added_any:
                    skipped.append({"member": member.name, "reason": "zero_rows"})
                    continue
                seen += 1
                continue

            try:
                head_txt = raw[:16_384].decode("utf-8-sig", errors="replace")
                delim, hdr_idx, hdr_span, _, _ = sniff_csv_header_and_dialect(head_txt)
                if hdr_span >= 3:
                    skipped.append({"member": member.name, "reason": "multirow_cvr_header"})
                    continue
                df = pd.read_csv(
                    io.BytesIO(raw),
                    sep=delim,
                    skiprows=hdr_idx,
                    dtype=str,
                    keep_default_na=False,
                    index_col=False,
                    encoding="utf-8-sig",
                    encoding_errors="replace",
                )
            except Exception as exc:
                skipped.append({"member": member.name, "reason": str(exc)[:120]})
                continue
            if df.empty:
                skipped.append({"member": member.name, "reason": "zero_rows"})
                continue
            df["_source_bundle_key"] = source_r2_key
            df["_source_member"] = member.name
            df["_source_cols_json"] = json.dumps(list(df.columns))
            frames.append(df)
            seen += 1

    if not frames:
        return pd.DataFrame(), skipped
    return pd.concat(frames, ignore_index=True, sort=False), skipped


parse_tar_bundle_tabular = stream_tar_csv_bundle
