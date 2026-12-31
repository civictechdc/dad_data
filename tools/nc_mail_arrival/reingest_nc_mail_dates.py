"""Stream-reingest NC S3 absentee ZIPs preserving ISO mail dates, UOCAVA flag, and k>=11 curves.

Strict privacy and disk guardrails:
1. Checks free disk headroom (>= 20 GiB) before downloading official NC S3 ZIP archives.
2. Streams ZIP archives into an ephemeral ``chmod 700`` staging directory and reads CSV rows
   directly from the compressed ZIP stream without ever writing uncompressed CSVs to disk.
3. Computes keyed HMAC-SHA256 ``voter_hmac`` via ``panel_hmac.py`` (using external ``.pepper.env``)
   strictly inside the private panel boundary, drops all names/addresses/raw IDs, converts exact
   age to ``age_band_5yr``, normalizes ``ballot_send_dt`` and ``ballot_rtn_dt`` to ISO
   ``YYYY-MM-DD``, and derives genuine ``uocava_flag`` from request/delivery/military/overseas
   fields.
4. Verifies exact column allowlist compliance (``ALLOWED_PANEL_COLUMNS``), non-shrink row counts,
   and >= 99.8% ``voter_hmac`` linkage against ``nc_voter_roll_panel.parquet`` BEFORE atomically
   swapping ``chmod 600`` ``nc_absentee_panel.parquet``.
5. Removes downloaded ZIPs only after verification and swap. Failed runs retain private inputs.
6. Emits zero-PII public county mail-arrival curves (``T-7 / T-3 / T-1 / T-0`` + late-arrival vs.
   signature/witness/envelope defect rates) and ``k >= 11`` primary + complementary suppressed
   race-disaggregated arrival aggregates under the target output directory, each verified via
   ``project_allowlist_columns``, ``assert_entity_grain_pii_clean``, ``verify_parquet_receipt``,
   and ODCS v3.2.0 Arrow parity.
"""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
import csv
from datetime import date, datetime
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any
import zipfile

import httpx
from loguru import logger
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from helpers import (
    DEFAULT_USER_AGENT,
    MIN_FREE_DISK_GIB,
    NC_ABSENTEE_2024G_URL,
    NC_ABSENTEE_2026G_URL,
    assert_disk_headroom,
    assert_entity_grain_pii_clean,
    assert_odcs_arrow_parity,
    build_odcs_contract_from_parquet,
    file_sha256,
    resolve_nc_county_fips,
    verify_parquet_receipt,
    write_odcs_contract,
    write_parquet_with_receipt,
)
from nc_mail_aggregates import MEREDITH_UNDERSTATEMENT_NOTE as MEREDITH_UNDERSTATEMENT_NOTE
from nc_mail_aggregates import (
    NC_MAIL_ARRIVAL_COUNTY_RACE_K11_SCHEMA as NC_MAIL_ARRIVAL_COUNTY_RACE_K11_SCHEMA,
)
from nc_mail_aggregates import NC_MAIL_ARRIVAL_COUNTY_SCHEMA as NC_MAIL_ARRIVAL_COUNTY_SCHEMA
from nc_mail_aggregates import (
    NC_MAIL_COUNTY_RACE_SPEC,
    NC_MAIL_COUNTY_SPEC,
    _MailArrivalAccumulator,
    classify_nc_ballot_outcome,
)
from suppression import (  # noqa: F401
    K_SUPPRESSION_THRESHOLD,
    NC_RACE_K11_COL_PARENT_BOUNDS,
    NC_RACE_K11_PAIRED_SUPPRESS_GROUPS,
    NC_RACE_K11_STRATUM_COMPLEMENTARY_COLS,
    NC_RACE_K11_SUBCOUNT_RATE_PAIRS,
    NC_RACE_K11_SUPPRESS_VALUE_COLS,
    _apply_row_pair_closure,
    apply_k11_primary_and_complementary_suppression,
    suppress_nc_mail_race_k11,
    validate_k_threshold,
)
from zip_filters import (  # noqa: F401
    NC_ABSENTEE_CSV_SUFFIXES,
    is_ignored_zip_member,
    is_unsafe_zip_member,
    select_nc_zip_csv_members,
)

NC_SOURCES_DEFAULT: tuple[tuple[int, str, str, str], ...] = (
    (2024, "2024-11-05", "nc_absentee_2024g", NC_ABSENTEE_2024G_URL),
    (2026, "2026-11-03", "nc_absentee_2026g", NC_ABSENTEE_2026G_URL),
)

MIN_LINKAGE_RATE: float = 0.998

# Official USPS domestic state/territory postal abbreviations (excluding AE/AA/AP military APO/FPO)
_US_DOMESTIC_STATES: frozenset[str] = frozenset(
    {
        "AL",
        "AK",
        "AZ",
        "AR",
        "CA",
        "CO",
        "CT",
        "DE",
        "DC",
        "FL",
        "GA",
        "HI",
        "ID",
        "IL",
        "IN",
        "IA",
        "KS",
        "KY",
        "LA",
        "ME",
        "MD",
        "MA",
        "MI",
        "MN",
        "MS",
        "MO",
        "MT",
        "NE",
        "NV",
        "NH",
        "NJ",
        "NM",
        "NY",
        "NC",
        "ND",
        "OH",
        "OK",
        "OR",
        "PA",
        "RI",
        "SC",
        "SD",
        "TN",
        "TX",
        "UT",
        "VT",
        "VA",
        "WA",
        "WV",
        "WI",
        "WY",
        "PR",
        "VI",
        "GU",
        "AS",
        "MP",
    }
)
_MILITARY_STATE_CODES: frozenset[str] = frozenset({"AA", "AE", "AP"})
_UOCAVA_KEYWORDS: tuple[str, ...] = (
    "MILITARY",
    "OVERSEAS",
    "UOCAVA",
    "FPCA",
    "FWAB",
    "E-MAIL",
    "EMAIL",
    "ELECTRONIC",
    "PORTAL",
    "ONLINE",
    "FAX",
)
_ISO_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_US_DATE_RE = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})$")

PRIVATE_NC_PANEL_SCHEMA: pa.Schema = pa.schema(
    [
        ("voter_hmac", pa.string()),
        ("state_abbr", pa.string()),
        ("election_year", pa.int64()),
        ("snapshot_date", pa.string()),
        ("county_name", pa.string()),
        ("county_fips_2022", pa.string()),
        ("precinct", pa.string()),
        ("age_band_5yr", pa.string()),
        ("race", pa.string()),
        ("ethnicity", pa.string()),
        ("gender", pa.string()),
        ("party", pa.string()),
        ("ballot_style", pa.string()),
        ("voting_method", pa.string()),
        ("ballot_status", pa.string()),
        ("status_reason", pa.string()),
        ("ballot_send_dt", pa.string()),
        ("ballot_rtn_dt", pa.string()),
        ("uocava_flag", pa.bool_()),
        ("provisional_flag", pa.bool_()),
        ("source_dataset_id", pa.string()),
    ]
)


def parse_nc_iso_date(raw: str | None) -> str | None:
    """Normalize NC SBE ``MM/DD/YYYY`` or ISO ``YYYY-MM-DD`` dates strictly to ``YYYY-MM-DD``."""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text or text.upper() in {"NA", "N/A", "NULL", "NONE", "00/00/0000"}:
        return None
    # Strip optional timestamp suffix (e.g., "10/25/2024 00:00:00")
    head = text.split(" ", 1)[0].strip()
    m_iso = _ISO_DATE_RE.match(head)
    if m_iso:
        try:
            dt = date(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3)))
            return dt.isoformat()
        except ValueError:
            return None
    m_us = _US_DATE_RE.match(head)
    if m_us:
        try:
            dt = date(int(m_us.group(3)), int(m_us.group(1)), int(m_us.group(2)))
            return dt.isoformat()
        except ValueError:
            return None
    for fmt in ("%Y/%m/%d", "%m-%d-%Y", "%d-%b-%Y"):
        try:
            return datetime.strptime(head, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def classify_nc_uocava(
    ballot_req_type: str,
    ballot_req_delivery_type: str,
    *,
    ballot_mail_state: str = "",
    other_city_state_zip: str = "",
    ballot_rtn_status: str = "",
) -> bool:
    """Determine genuine NC UOCAVA (military/overseas) status from non-PII delivery fields."""
    req_u = (ballot_req_type or "").strip().upper()
    del_u = (ballot_req_delivery_type or "").strip().upper()
    st_u = (ballot_mail_state or "").strip().upper()
    other_u = (other_city_state_zip or "").strip().upper()
    rtn_u = (ballot_rtn_status or "").strip().upper()

    if req_u in {"EARLY VOTING", "ONE-STOP", "ONE STOP"}:
        return False

    combined = f"{req_u} | {del_u} | {rtn_u}"
    if any(tok in combined for tok in _UOCAVA_KEYWORDS):
        return True
    if st_u in _MILITARY_STATE_CODES:
        return True
    if st_u and len(st_u) == 2 and st_u.isalpha() and st_u not in _US_DOMESTIC_STATES:
        return True
    if any(tok in other_u for tok in ("APO ", "FPO ", "DPO ", " AE ", " AP ", " AA ")):
        return True
    return False


def _load_panel_hmac_module(panel_dir: Path) -> Any:
    mod_path = Path(panel_dir) / "panel_hmac.py"
    if not mod_path.is_file():
        raise FileNotFoundError(f"Missing private panel HMAC helper: {mod_path}")
    spec = importlib.util.spec_from_file_location("private_panel_hmac", mod_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load module spec from {mod_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _parse_age_int(raw: str | None) -> int | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        val = int(float(text))
    except ValueError:
        return None
    return val if 18 <= val <= 120 else None


def _open_zip_csv_stream(zf: zipfile.ZipFile, member: str) -> io.TextIOWrapper:
    with zf.open(member, "r") as probe:
        head = probe.read(65_536)
    if head.startswith((b"\xff\xfe", b"\xfe\xff")):
        enc = "utf-16"
    elif head.startswith(b"\xef\xbb\xbf"):
        enc = "utf-8-sig"
    else:
        try:
            head.decode("utf-8")
            enc = "utf-8"
        except UnicodeDecodeError:
            enc = "latin-1"
    return io.TextIOWrapper(zf.open(member, "r"), encoding=enc, errors="replace", newline="")


def _download_zip_to_secure_dir(url: str, dest: Path, *, timeout: float = 180.0) -> str:
    """Download NC S3 ZIP atomically into chmod-700 temp dir and return its SHA-256."""
    assert_disk_headroom(dest.parent, min_free_gib=MIN_FREE_DISK_GIB)
    tmp_path = dest.with_suffix(".zip.part")
    try:
        with (
            httpx.Client(
                headers={"User-Agent": DEFAULT_USER_AGENT},
                follow_redirects=True,
                timeout=timeout,
            ) as client,
            client.stream("GET", url) as resp,
        ):
            resp.raise_for_status()
            with tmp_path.open("wb") as out_fh:
                os.chmod(tmp_path, 0o600)
                for chunk in resp.iter_bytes(chunk_size=1_048_576):
                    out_fh.write(chunk)
        os.replace(tmp_path, dest)
        os.chmod(dest, 0o600)
        if not zipfile.is_zipfile(dest):
            raise ValueError(f"Downloaded file is not a valid ZIP archive: {dest.name}")
        return file_sha256(dest)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def stream_nc_absentee_source(
    src_path: Path,
    *,
    year: int,
    election_date_iso: str,
    source_dataset_id: str,
    pepper: bytes,
    hmac_fn: Any,
    age_band_fn: Any,
    writer: pq.ParquetWriter,
    accumulator: _MailArrivalAccumulator,
    batch_size: int = 100_000,
) -> dict[str, Any]:
    """Stream one NC absentee ZIP or CSV into the private Parquet writer and public accumulator."""
    eday = date.fromisoformat(election_date_iso)
    diag: dict[str, Any] = {
        "rows_written": 0,
        "mail_rows": 0,
        "uocava_rows": 0,
        "send_dt_non_null": 0,
        "rtn_dt_non_null": 0,
        "skipped_zip_member_count": 0,
        "req_type_counts": Counter(),
        "delivery_type_counts": Counter(),
    }

    buf: dict[str, list[Any]] = {fld.name: [] for fld in PRIVATE_NC_PANEL_SCHEMA}

    def _flush() -> None:
        if not buf["voter_hmac"]:
            return
        arrays = [pa.array(buf[fld.name], type=fld.type) for fld in PRIVATE_NC_PANEL_SCHEMA]
        writer.write_table(pa.Table.from_arrays(arrays, schema=PRIVATE_NC_PANEL_SCHEMA))
        for lst in buf.values():
            lst.clear()

    def _consume_reader(reader: csv.DictReader[str]) -> None:
        if not reader.fieldnames:
            return
        fmap = {f.strip().lower(): f for f in reader.fieldnames if f is not None}

        def _g(row: Mapping[str, str], *keys: str) -> str:
            for k in keys:
                actual = fmap.get(k)
                if actual is not None:
                    v = row.get(actual)
                    if v is not None:
                        s = v.replace("\x00", "").strip()
                        if s:
                            return s
            return ""

        for raw_row in reader:
            fips, cname = resolve_nc_county_fips(_g(raw_row, "county_desc", "county_name"))
            if fips is None:
                continue
            raw_ncid = _g(raw_row, "ncid", "voter_reg_num")
            vhmac = hmac_fn("NC", raw_ncid, pepper=pepper)
            if not vhmac:
                continue

            req_type = (_g(raw_row, "ballot_req_type", "abs_request_type") or "UNKNOWN").upper()
            del_type = (_g(raw_row, "ballot_req_delivery_type") or "UNKNOWN").upper()
            rtn_status = (_g(raw_row, "ballot_rtn_status", "status") or "UNKNOWN").upper()
            veri_status = _g(raw_row, "mail_veri_status", "ballot_rtn_reason", "reason").upper()
            send_dt = parse_nc_iso_date(_g(raw_row, "ballot_send_dt"))
            rtn_dt = parse_nc_iso_date(_g(raw_row, "ballot_rtn_dt"))
            elec_dt_parsed = parse_nc_iso_date(_g(raw_row, "election_dt")) or election_date_iso
            race = (_g(raw_row, "race", "race_desc") or "UNDESIGNATED").upper()
            eth = (_g(raw_row, "ethnicity", "ethnicity_desc") or "UNDESIGNATED").upper()
            gender = (_g(raw_row, "gender", "gender_code") or "U").upper()
            party = (_g(raw_row, "voter_party_code", "party_cd") or "UNA").upper()
            precinct = _g(raw_row, "precinct_desc", "precinct") or None
            age_band = age_band_fn(_parse_age_int(_g(raw_row, "age", "voter_age")))
            uocava = classify_nc_uocava(
                req_type,
                del_type,
                ballot_mail_state=_g(raw_row, "ballot_mail_state"),
                other_city_state_zip=_g(raw_row, "other_city_state_zip"),
                ballot_rtn_status=rtn_status,
            )

            buf["voter_hmac"].append(vhmac)
            buf["state_abbr"].append("NC")
            buf["election_year"].append(year)
            buf["snapshot_date"].append(elec_dt_parsed)
            buf["county_name"].append(cname)
            buf["county_fips_2022"].append(fips)
            buf["precinct"].append(precinct)
            buf["age_band_5yr"].append(age_band)
            buf["race"].append(race)
            buf["ethnicity"].append(eth)
            buf["gender"].append(gender)
            buf["party"].append(party)
            buf["ballot_style"].append(req_type)
            buf["voting_method"].append(del_type)
            buf["ballot_status"].append(rtn_status)
            buf["status_reason"].append(veri_status)
            buf["ballot_send_dt"].append(send_dt)
            buf["ballot_rtn_dt"].append(rtn_dt)
            buf["uocava_flag"].append(bool(uocava))
            buf["provisional_flag"].append(False)
            buf["source_dataset_id"].append(source_dataset_id)

            diag["rows_written"] += 1
            diag["req_type_counts"][req_type] += 1
            diag["delivery_type_counts"][del_type] += 1
            if uocava:
                diag["uocava_rows"] += 1
            if send_dt is not None:
                diag["send_dt_non_null"] += 1
            if rtn_dt is not None:
                diag["rtn_dt_non_null"] += 1

            # Accumulate mail-only public arrival curves (strictly excluding Early Voting)
            if req_type != "EARLY VOTING" and del_type != "IN PERSON":
                diag["mail_rows"] += 1
                channel = "uocava_mail" if uocava else "domestic_mail"
                outcome = classify_nc_ballot_outcome(rtn_status)
                accumulator.add_mail_record(
                    year=year,
                    election_date_iso=election_date_iso,
                    county_fips=fips,
                    county_name=cname,
                    mail_channel=channel,
                    race=race,
                    ethnicity=eth,
                    ballot_send_dt=send_dt,
                    ballot_rtn_dt=rtn_dt,
                    outcome=outcome,
                    eday=eday,
                )

            if len(buf["voter_hmac"]) >= batch_size:
                _flush()

        _flush()

    if zipfile.is_zipfile(src_path):
        with zipfile.ZipFile(src_path, "r") as zf:
            all_members = zf.namelist()
            members = select_nc_zip_csv_members(all_members)
            diag["skipped_zip_member_count"] = len(all_members) - len(members)
            for member in members:
                with _open_zip_csv_stream(zf, member) as txt_fh:
                    sample = txt_fh.read(4096)
                    txt_fh.seek(0)
                    delim = "\t" if sample.count("\t") > sample.count(",") else ","
                    _consume_reader(csv.DictReader(txt_fh, delimiter=delim))
    else:
        with src_path.open("r", encoding="latin-1", errors="replace", newline="") as fh:
            sample = fh.read(4096)
            fh.seek(0)
            delim = "\t" if sample.count("\t") > sample.count(",") else ","
            _consume_reader(csv.DictReader(fh, delimiter=delim))

    diag["req_type_counts"] = dict(diag["req_type_counts"])
    diag["delivery_type_counts"] = dict(diag["delivery_type_counts"])
    return diag


def verify_panel_linkage_and_swap(
    candidate_parquet: Path,
    target_parquet: Path,
    voter_roll_parquet: Path,
    *,
    allowed_columns: frozenset[str],
    min_linkage_rate: float = MIN_LINKAGE_RATE,
    expected_min_rows: int | None = None,
) -> dict[str, Any]:
    """Validate candidate private panel schema, row count, and voter-roll linkage before swap."""
    cand_schema = pq.read_schema(candidate_parquet)
    extra_cols = sorted(set(cand_schema.names) - set(allowed_columns))
    if extra_cols:
        raise ValueError(f"Candidate panel has columns outside ALLOWED_PANEL_COLUMNS: {extra_cols}")

    cand_meta = pq.read_metadata(candidate_parquet)
    cand_rows = int(cand_meta.num_rows)
    if expected_min_rows is not None and cand_rows < expected_min_rows:
        raise RuntimeError(
            f"Candidate row count shrink blocked swap: {cand_rows:,} < {expected_min_rows:,}"
        )

    vr_df = pd.read_parquet(voter_roll_parquet, columns=["voter_hmac"])
    vr_set = set(vr_df["voter_hmac"].dropna().unique())
    del vr_df

    cand_df = pd.read_parquet(
        candidate_parquet,
        columns=["voter_hmac", "election_year", "uocava_flag", "ballot_send_dt", "ballot_rtn_dt"],
    )
    overall_link = float(cand_df["voter_hmac"].isin(vr_set).mean()) if len(cand_df) else 0.0
    per_year: dict[str, dict[str, Any]] = {}
    for yr, grp in cand_df.groupby("election_year"):
        per_year[str(int(yr))] = {
            "rows": int(len(grp)),
            "linkage_rate": round(float(grp["voter_hmac"].isin(vr_set).mean()), 6),
            "uocava_true": int(grp["uocava_flag"].fillna(False).sum()),
            "send_dt_non_null": int(grp["ballot_send_dt"].notna().sum()),
            "rtn_dt_non_null": int(grp["ballot_rtn_dt"].notna().sum()),
        }
    del cand_df, vr_set

    if overall_link < min_linkage_rate:
        raise RuntimeError(
            f"Candidate voter_hmac linkage {overall_link:.4%} < required {min_linkage_rate:.2%}; "
            "aborting swap!"
        )

    os.chmod(candidate_parquet, 0o600)
    os.replace(candidate_parquet, target_parquet)
    os.chmod(target_parquet, 0o600)
    return {
        "rows": cand_rows,
        "overall_linkage_rate": round(overall_link, 6),
        "per_year": per_year,
    }


def run_reingest_nc_mail_dates(
    *,
    panel_dir: Path,
    out_dir: Path,
    sources: Sequence[tuple[int, str, str, str]] = NC_SOURCES_DEFAULT,
    local_files: Mapping[int, Path] | None = None,
    download_zip: Callable[[str, Path], str] = _download_zip_to_secure_dir,
    load_panel: Callable[[Path], Any] = _load_panel_hmac_module,
    min_linkage_rate: float = MIN_LINKAGE_RATE,
) -> dict[str, Any]:
    """End-to-end stream-reingest of NC S3 absentee ZIPs into private panel + public curves."""
    panel_root = Path(panel_dir).resolve()
    out_root = Path(out_dir).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    assert_disk_headroom(panel_root, min_free_gib=MIN_FREE_DISK_GIB)
    assert_disk_headroom(out_root, min_free_gib=MIN_FREE_DISK_GIB)

    panel_mod = load_panel(panel_root)
    pepper = panel_mod.load_pepper(env_file=panel_root / ".pepper.env")
    allowed_cols: frozenset[str] = panel_mod.ALLOWED_PANEL_COLUMNS
    hmac_fn = panel_mod.hmac_voter_id
    age_band_fn = panel_mod.age_to_5yr_band

    target_panel = panel_root / "nc_absentee_panel.parquet"
    voter_roll_panel = panel_root / "nc_voter_roll_panel.parquet"
    prior_rows = int(pq.read_metadata(target_panel).num_rows) if target_panel.is_file() else None

    secure_tmp = Path(tempfile.mkdtemp(prefix="nc_reingest_secure_", dir=panel_root))
    os.chmod(secure_tmp, 0o700)
    cand_panel = panel_root / ".nc_absentee_panel.candidate.parquet"

    accumulator = _MailArrivalAccumulator()
    raw_sha_map: dict[str, str] = {}
    source_urls: list[str] = []
    per_source_diag: dict[str, Any] = {}
    downloads: list[str] = []

    try:
        writer = pq.ParquetWriter(
            cand_panel,
            PRIVATE_NC_PANEL_SCHEMA,
            compression="zstd",
            compression_level=3,
        )
        os.chmod(cand_panel, 0o600)
        try:
            for year, edate_iso, ds_id, url in sources:
                source_urls.append(url)
                if local_files and year in local_files:
                    src_file = Path(local_files[year])
                    raw_sha_map[ds_id] = file_sha256(src_file)
                else:
                    if Path(ds_id).name != ds_id or not ds_id or ds_id in raw_sha_map:
                        raise ValueError(
                            "Expected a unique source identifier without directory names"
                        )
                    zip_dest = secure_tmp / f"{ds_id}.zip"
                    logger.info(f"Streaming NC S3 absentee archive {ds_id} into chmod 700 tmp...")
                    raw_sha_map[ds_id] = download_zip(url, zip_dest)
                    src_file = zip_dest
                    downloads.append(src_file.name)

                diag = stream_nc_absentee_source(
                    src_file,
                    year=year,
                    election_date_iso=edate_iso,
                    source_dataset_id=ds_id,
                    pepper=pepper,
                    hmac_fn=hmac_fn,
                    age_band_fn=age_band_fn,
                    writer=writer,
                    accumulator=accumulator,
                )
                per_source_diag[ds_id] = diag
                logger.info(
                    f"Streamed {ds_id}: rows={diag['rows_written']:,}, "
                    f"mail={diag['mail_rows']:,}, uocava={diag['uocava_rows']:,}, "
                    f"send_dt={diag['send_dt_non_null']:,}, rtn_dt={diag['rtn_dt_non_null']:,}"
                )
        finally:
            writer.close()

        swap_report = verify_panel_linkage_and_swap(
            cand_panel,
            target_panel,
            voter_roll_panel,
            allowed_columns=allowed_cols,
            min_linkage_rate=min_linkage_rate,
            expected_min_rows=prior_rows,
        )
    except BaseException:
        cand_panel.unlink(missing_ok=True)
        if any(secure_tmp.iterdir()):
            logger.warning(
                "Retained private inputs under the panel directory in {}", secure_tmp.name
            )
        else:
            secure_tmp.rmdir()
        raise
    else:
        shutil.rmtree(secure_tmp)

    # Emit zero-PII public county arrival curves + k>=11 county x race curves
    county_df = accumulator.build_county_dataframe()
    assert_entity_grain_pii_clean(
        county_df, entity_grain="voter_aggregate", context="nc_mail_arrival_county_agg"
    )
    county_pq, county_rec = write_parquet_with_receipt(
        county_df,
        out_root / "nc_mail_arrival_county_agg.parquet",
        source_urls=source_urls,
        entity_grain="voter_aggregate",
        tier="C",
        raw_sha256=raw_sha_map,
        extra_meta={
            "panel_rows": swap_report["rows"],
            "panel_linkage_rate": swap_report["overall_linkage_rate"],
            "shredded_raw_files": downloads,
        },
    )
    verify_parquet_receipt(county_pq)
    county_odcs = build_odcs_contract_from_parquet(county_pq, NC_MAIL_COUNTY_SPEC)
    assert_odcs_arrow_parity(county_pq, county_odcs)
    write_odcs_contract(county_odcs, out_root / "nc_mail_arrival_county_agg.odcs.json")

    race_df = accumulator.build_county_race_k11_dataframe()
    assert_entity_grain_pii_clean(
        race_df, entity_grain="voter_aggregate", context="nc_mail_arrival_county_race_k11"
    )
    race_pq, race_rec = write_parquet_with_receipt(
        race_df,
        out_root / "nc_mail_arrival_county_race_k11.parquet",
        source_urls=source_urls,
        entity_grain="voter_aggregate",
        tier="C",
        raw_sha256=raw_sha_map,
        extra_meta={
            "k_suppression_threshold": K_SUPPRESSION_THRESHOLD,
            "suppressed_rows": int(race_df["k_suppressed"].sum()),
            "total_rows": int(len(race_df)),
        },
    )
    verify_parquet_receipt(race_pq)
    race_odcs = build_odcs_contract_from_parquet(race_pq, NC_MAIL_COUNTY_RACE_SPEC)
    assert_odcs_arrow_parity(race_pq, race_odcs)
    write_odcs_contract(race_odcs, out_root / "nc_mail_arrival_county_race_k11.odcs.json")

    summary = {
        "prior_panel_rows": prior_rows,
        "swap_report": swap_report,
        "per_source": per_source_diag,
        "shredded_raw_files": downloads,
        "county_agg_rows": int(len(county_df)),
        "county_race_k11_rows": int(len(race_df)),
        "county_race_k11_suppressed": int(race_df["k_suppressed"].sum()),
        "artifacts": [county_pq.name, county_rec.name, race_pq.name, race_rec.name],
    }
    report_path = out_root / "nc_reingest_summary.json"
    report_path.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    logger.success(
        f"NC re-ingest complete: panel={swap_report['rows']:,} rows "
        f"(linkage={swap_report['overall_linkage_rate']:.4%}), "
        f"county_agg={len(county_df):,}, race_k11={len(race_df):,}"
    )
    return summary


def rebuild_nc_aggregates_from_panel(
    *,
    panel_dir: Path,
    out_dir: Path,
    sources: Sequence[tuple[int, str, str, str]] = NC_SOURCES_DEFAULT,
) -> dict[str, Any]:
    """Rebuild zero-PII NC county and k>=11 race Parquets from cleaned nc_absentee_panel.parquet."""
    panel_root = Path(panel_dir).resolve()
    out_root = Path(out_dir).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    assert_disk_headroom(out_root, min_free_gib=MIN_FREE_DISK_GIB)

    panel_path = panel_root / "nc_absentee_panel.parquet"
    if not panel_path.is_file():
        raise FileNotFoundError(f"Missing private NC absentee panel: {panel_path}")

    year_to_edate = {yr: ed for yr, ed, _, _ in sources}
    source_urls = [url for _, _, _, url in sources]
    raw_sha_map = {"nc_absentee_panel.parquet": file_sha256(panel_path)}

    cols = [
        "election_year",
        "county_fips_2022",
        "county_name",
        "race",
        "ethnicity",
        "ballot_style",
        "voting_method",
        "ballot_status",
        "ballot_send_dt",
        "ballot_rtn_dt",
        "uocava_flag",
    ]
    df = pd.read_parquet(panel_path, columns=cols)
    mail = df[(df["ballot_style"] != "EARLY VOTING") & (df["voting_method"] != "IN PERSON")]

    accumulator = _MailArrivalAccumulator()
    for yr, fips, cname, race, eth, bstat, sdt, rdt, uoc in zip(
        mail["election_year"].tolist(),
        mail["county_fips_2022"].tolist(),
        mail["county_name"].tolist(),
        mail["race"].tolist(),
        mail["ethnicity"].tolist(),
        mail["ballot_status"].tolist(),
        mail["ballot_send_dt"].tolist(),
        mail["ballot_rtn_dt"].tolist(),
        mail["uocava_flag"].tolist(),
        strict=True,
    ):
        yr_i = int(yr)
        ed_iso = year_to_edate.get(yr_i, f"{yr_i}-11-03")
        channel = "uocava_mail" if bool(uoc) else "domestic_mail"
        outcome = classify_nc_ballot_outcome(str(bstat or ""))
        accumulator.add_mail_record(
            year=yr_i,
            election_date_iso=ed_iso,
            county_fips=str(fips).zfill(5),
            county_name=str(cname),
            mail_channel=channel,
            race=str(race or "UNDESIGNATED"),
            ethnicity=str(eth or "UNDESIGNATED"),
            ballot_send_dt=None if pd.isna(sdt) else str(sdt),
            ballot_rtn_dt=None if pd.isna(rdt) else str(rdt),
            outcome=outcome,
            eday=date.fromisoformat(ed_iso),
        )

    date_typos = sum(int(c["date_typo_excluded"]) for c in accumulator.county_counts.values())
    county_df = accumulator.build_county_dataframe()
    assert_entity_grain_pii_clean(
        county_df, entity_grain="voter_aggregate", context="nc_mail_arrival_county_agg"
    )
    county_pq, county_rec = write_parquet_with_receipt(
        county_df,
        out_root / "nc_mail_arrival_county_agg.parquet",
        source_urls=source_urls,
        entity_grain="voter_aggregate",
        tier="C",
        raw_sha256=raw_sha_map,
        extra_meta={
            "rebuilt_from_panel": True,
            "panel_rows": int(len(df)),
            "mail_rows": int(len(mail)),
            "date_typos_excluded": date_typos,
        },
    )
    verify_parquet_receipt(county_pq)
    county_odcs = build_odcs_contract_from_parquet(county_pq, NC_MAIL_COUNTY_SPEC)
    assert_odcs_arrow_parity(county_pq, county_odcs)
    write_odcs_contract(county_odcs, out_root / "nc_mail_arrival_county_agg.odcs.json")

    race_df = accumulator.build_county_race_k11_dataframe()
    n_collapsed = int(accumulator.last_collapsed_strata)
    assert_entity_grain_pii_clean(
        race_df, entity_grain="voter_aggregate", context="nc_mail_arrival_county_race_k11"
    )
    race_pq, race_rec = write_parquet_with_receipt(
        race_df,
        out_root / "nc_mail_arrival_county_race_k11.parquet",
        source_urls=source_urls,
        entity_grain="voter_aggregate",
        tier="C",
        raw_sha256=raw_sha_map,
        extra_meta={
            "rebuilt_from_panel": True,
            "k_suppression_threshold": K_SUPPRESSION_THRESHOLD,
            "suppressed_rows": int(race_df["k_suppressed"].sum()),
            "collapsed_strata": n_collapsed,
            "total_rows": int(len(race_df)),
            "date_typos_excluded": date_typos,
        },
    )
    verify_parquet_receipt(race_pq)
    race_odcs = build_odcs_contract_from_parquet(race_pq, NC_MAIL_COUNTY_RACE_SPEC)
    assert_odcs_arrow_parity(race_pq, race_odcs)
    write_odcs_contract(race_odcs, out_root / "nc_mail_arrival_county_race_k11.odcs.json")

    n_suppressed = int(race_df["k_suppressed"].sum())
    summary_path = out_root / "nc_reingest_summary.json"
    summary_payload: dict[str, Any] = {}
    if summary_path.exists():
        summary_payload = json.loads(summary_path.read_text(encoding="utf-8"))
    summary_payload.update(
        {
            "county_agg_rows": int(len(county_df)),
            "county_race_k11_rows": int(len(race_df)),
            "county_race_k11_suppressed": n_suppressed,
            "county_race_k11_collapsed_strata": n_collapsed,
            "date_typos_excluded": date_typos,
            "artifacts": [county_pq.name, county_rec.name, race_pq.name, race_rec.name],
        }
    )
    summary_path.write_text(
        json.dumps(summary_payload, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    logger.success(
        f"Rebuilt NC public aggregates from panel: county_agg={len(county_df):,}, "
        f"race_k11={len(race_df):,} (collapsed={n_collapsed}), "
        f"date_typos_excluded={date_typos}"
    )
    return summary_payload


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Stream-reingest NC S3 absentee ZIPs preserving ISO mail dates & uocava_flag."
    )
    parser.add_argument(
        "--panel-dir",
        type=Path,
        default=Path(
            os.environ.get(
                "EAVS_PRIVATE_PANEL_DIR",
                str(Path.home() / "Work" / "corpora" / "private_voter_panel"),
            )
        ),
        help="Private chmod-700 voter panel directory containing panel_hmac.py and .pepper.env.",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path(
            os.environ.get(
                "EAVS_D4_OUT_DIR",
                str(
                    Path.home()
                    / "Work"
                    / "corpora"
                    / "eavs_big_harvests"
                    / "w6_dreams"
                    / "d4_mail_lifecycle"
                ),
            )
        ),
        help="Public output directory for zero-PII NC mail arrival Parquets & receipts.",
    )
    parser.add_argument(
        "--min-linkage-rate",
        type=float,
        default=MIN_LINKAGE_RATE,
        help="Minimum required voter_hmac linkage rate against nc_voter_roll_panel.parquet.",
    )
    parser.add_argument(
        "--from-panel-only",
        action="store_true",
        help="Rebuild public NC arrival Parquets from existing cleaned nc_absentee_panel.parquet.",
    )
    args = parser.parse_args(argv)
    if args.from_panel_only:
        rebuild_nc_aggregates_from_panel(panel_dir=args.panel_dir, out_dir=args.out_dir)
    else:
        run_reingest_nc_mail_dates(
            panel_dir=args.panel_dir,
            out_dir=args.out_dir,
            min_linkage_rate=args.min_linkage_rate,
        )


if __name__ == "__main__":
    main()
