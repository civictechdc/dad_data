"""Unit tests for W5-Wire-Core (UTF-16 NULs, EAVS/Policy Survey PII, OR dedup, WY Dem RCV JSON)."""

from __future__ import annotations

import gzip
import inspect
import json
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import pytest

from r2_silver_intake.cli import _runner_common
from r2_silver_intake.cli.normalize_r2_private_enclave import (
    _decode_private_text_bytes,
    _duckdb_private_csv_to_parquet,
    _probe_text_stream_encoding,
    _read_small_delimited_private,
    _transcode_delimited_strict_to_rfc4180_csv,
    _transcode_mixed_utf8_cp1252_to_utf8_file,
    _transcode_stream_to_utf8_file,
    select_private_enclave_targets,
)
from r2_silver_intake.cli.probe_r2_archive import recompute_catalog_routes
from r2_silver_intake.intake.adapters.cvr_canonical import (
    CVR_CANONICAL_COLUMNS,
    assert_cvr_source_allowed,
    parse_wy_dem_ballots_json,
)
from r2_silver_intake.intake.oracle import (
    KNOWN_DUPLICATE_MIRROR_KEYS,
    KNOWN_ENCRYPTED_ARCHIVE_KEYS,
    KNOWN_MISLABELED_MIRROR_KEYS,
    MirrorFileInput,
    evaluate_mirror_batch,
    lookup_mirror_quarantine_or_remap,
)
from r2_silver_intake.intake.overrides import load_intake_overrides, match_intake_override
from r2_silver_intake.intake.pii_policy import (
    PRIVATE_RESTRICTED_LICENSE,
    classify_pii_columns,
    evaluate_ring_routing,
    sanitize_dataframe_for_silver,
)
from r2_silver_intake.intake.registry import route_probe_record, should_suppress_remap_route
from r2_silver_intake.intake.schema_probe import probe_bytes_sample
from r2_silver_intake.io_utils import decode_text_bytes

# ---------------------------------------------------------------------------
# 1. io_utils.decode_text_bytes: UTF-16 isolated NUL field-marker fix
# ---------------------------------------------------------------------------


def test_decode_text_bytes_utf16_isolated_bcp_nulls_and_negative_controls() -> None:
    # Mimic NC provisional_*.txt SQL Server BCP UTF-16LE with BOM and ~1.46% isolated "\t\x00\t"
    header = "county_desc\telection_lbl\tprecinct_abbrv\tballot_style\tstatus_cd\treason\n"
    row = "WAKE_COUNTY\t11/05/2024\t01-01\t\x00\tAPPROVED\t\x00\tOK\n"
    # ~45 chars per row with 2 isolated NULs -> ~4.4% density, or pad for ~1.5% density
    row_15pct = (
        "WAKE_COUNTY\t11/05/2024\tPRECINCT_01_01\tSTYLE_A\t\x00\tAPPROVED\t"
        "PROVISIONAL_OK\t\x00\t" + ("X" * 55) + "\n"
    )
    text_15pct = header + (row_15pct * 80)
    probe_ratio = text_15pct[:8192].count("\x00") / len(text_15pct[:8192])
    assert 0.01 < probe_ratio < 0.02

    # UTF-16LE with BOM (raw and .txt.gz)
    raw_u16_bom = text_15pct.encode("utf-16")
    assert raw_u16_bom[:2] == b"\xff\xfe"
    decoded = decode_text_bytes(raw_u16_bom)
    assert "\x00" not in decoded
    assert decoded.startswith("county_desc\telection_lbl\t")
    assert "STYLE_A\t\tAPPROVED" in decoded
    assert decode_text_bytes(gzip.compress(raw_u16_bom)) == decoded

    # UTF-16BE with BOM, explicit hint_encoding, and BOM-less UTF-16LE up to <=5% isolated NULs
    text_45pct = header + (row * 250)
    r45 = text_45pct[:8192].count("\x00") / len(text_45pct[:8192])
    assert 0.04 < r45 <= 0.05
    assert "\x00" not in decode_text_bytes(b"\xfe\xff" + text_45pct.encode("utf-16-be"))
    assert "\x00" not in decode_text_bytes(
        text_45pct.encode("utf-16-le"), hint_encoding="utf-16-le"
    )
    assert "\x00" not in decode_text_bytes(text_45pct.encode("utf-16-le"))

    # UTF-16 where isolated NULs appear only after the 8192-char probe prefix
    late_nul_text = ("A\tB\tC\n" + ("1234567890\tABCDEFGHIJ\tOK\n" * 400)) + "WAKE\t\x00\tOK\n"
    decoded_late = decode_text_bytes(late_nul_text.encode("utf-16"))
    assert "\x00" not in decoded_late
    assert "WAKE\t\tOK" in decoded_late

    # Negative control 1: UTF-16 with >5% isolated NULs MUST fail closed!
    high_nul_row = "A\t\x00\tB\t\x00\tC\t\x00\n"  # 3/12 = 25% > 5%
    with pytest.raises(ValueError, match="binary_null_bytes_in_text"):
        decode_text_bytes((header + high_nul_row * 100).encode("utf-16"))

    # Negative control 2: UTF-16 with packed consecutive "\x00\x00\x00\x00" binary block MUST fail!
    packed_block_text = header + ("WAKE_COUNTY\t11/05/2024\tOK\n" * 200)
    packed_block_text = packed_block_text[:500] + "\x00\x00\x00\x00" + packed_block_text[500:]
    assert (packed_block_text[:8192].count("\x00") / len(packed_block_text[:8192])) < 0.01
    with pytest.raises(ValueError, match="binary_null_bytes_in_text"):
        decode_text_bytes(packed_block_text.encode("utf-16"))

    # Negative control 2b: UTF-16 with isolated NUL in probe AND late "\x00\x00\x00\x00" past 8192!
    late_packed_block = "A\t\x00\tB\n" + ("X" * 9000) + "\x00\x00\x00\x00"
    with pytest.raises(ValueError, match="binary_null_bytes_in_text"):
        decode_text_bytes(late_packed_block.encode("utf-16"))

    # Negative control 3: Non-UTF-16 (UTF-8 / cp1252) with >=1% NULs MUST stay strictly fail-closed!
    with pytest.raises(ValueError, match="binary_null_bytes_in_text"):
        decode_text_bytes(text_15pct.encode("utf-8"))

    # Negative control 4: UTF-16 with <=5% isolated NULs + >2% control bytes MUST fail on ctrl!
    ctrl_row = "WAKE_COUNTY\t11/05/2024\tPRECINCT_01\t\x00\tAPPROVED\t\x01\x02\x03\x04\n"
    ctrl_text = header + (ctrl_row * 100)
    assert ctrl_text[:8192].count("\x00") / len(ctrl_text[:8192]) <= 0.05
    with pytest.raises(ValueError, match="binary_control_bytes_in_text"):
        decode_text_bytes(ctrl_text.encode("utf-16"))


# ---------------------------------------------------------------------------
# 2. intake/pii_policy.py: EAVS_Time_Series & Policy_Survey_Time_Series Ring-0
# ---------------------------------------------------------------------------

_EAVS_TS_EMAIL_COLS = (
    "trans_email_tot",
    "trans_email_us",
    "trans_email_oc",
    "retrn_email_tot",
    "retrn_email_us",
    "retrn_email_oc",
    "retrn_undel_email",
    "count_email_tot",
    "count_email_us",
    "count_email_oc",
)

_POLICY_SURVEY_FLAG_COLS = (
    "onlineregdoc_ssn",
    "curenotif_email",
    "curenotif_phone",
    "adaremoteacc_email",
    "eballotretmode_email",
    "uocavatrans_email",
    "uocavaret_email",
)


def test_eavs_time_series_and_policy_survey_ring0_unlock_and_negative_controls() -> None:
    # 1. EAVS_Time_Series_2004_2024.xlsx -> Ring-0 public admissible + safe Silver aliases
    eavs_cols = ["FIPSCode", "Jurisdiction_Name", "State_Abbr", "Year", *_EAVS_TS_EMAIL_COLS]
    for eavs_key in (
        "raw/eac/timeseries/EAVS_Time_Series_2004_2024.xlsx",
        "raw/eac/EAVS_Time_Series_2004_2024.xlsx",
    ):
        pol = classify_pii_columns(eavs_cols, r2_key=eavs_key)
        assert pol["admissible"] is True, (eavs_key, pol)
        assert pol["real_pii_cols"] == []
        assert set(pol["benign_cols"]) == set(_EAVS_TS_EMAIL_COLS)

        ring = evaluate_ring_routing(eavs_cols, r2_key=eavs_key)
        assert ring["ring"] == "ring0_public"
        assert ring["admissible_public"] is True
        assert ring["has_pii"] is False

        clean_df, rename_map = sanitize_dataframe_for_silver(
            pd.DataFrame({c: [1] for c in eavs_cols}), pol, context="eavs_time_series"
        )
        assert len(rename_map) == len(_EAVS_TS_EMAIL_COLS)
        assert all("email" not in col.lower() for col in clean_df.columns)

    # 2. Policy_Survey_Time_Series_2008_2024.xlsx -> Ring-0 public admissible + safe SSN alias
    ps_cols = ["FIPSCode", "State_Abbr", "Year", *_POLICY_SURVEY_FLAG_COLS]
    for ps_key in (
        "raw/eac/policy_survey/Policy_Survey_Time_Series_2008_2024.xlsx",
        "raw/eac/Policy_Survey_Time_Series_2008_2024.xlsx",
    ):
        pol = classify_pii_columns(ps_cols, r2_key=ps_key)
        assert pol["admissible"] is True, (ps_key, pol)
        assert pol["real_pii_cols"] == []
        assert set(pol["benign_cols"]) == set(_POLICY_SURVEY_FLAG_COLS)

        ring = evaluate_ring_routing(ps_cols, r2_key=ps_key)
        assert ring["ring"] == "ring0_public"
        assert ring["admissible_public"] is True

        clean_df, rename_map = sanitize_dataframe_for_silver(
            pd.DataFrame({c: ["Yes"] for c in ps_cols}), pol, context="policy_survey_time_series"
        )
        assert rename_map["onlineregdoc_ssn"] == "onlineregdoc_ident_policy"
        assert "onlineregdoc_ident_policy" in clean_df.columns
        assert all("ssn" not in col.lower() for col in clean_df.columns)
        assert all("email" not in col.lower() for col in clean_df.columns)
        assert all("phone" not in col.lower() for col in clean_df.columns)

    # Negative control A: onlineregdoc_ssn MUST stay blocked outside policy_survey datasets
    # (including on EAVS_Time_Series and generic files!)
    for non_ps_key in (
        "raw/eac/timeseries/EAVS_Time_Series_2004_2024.xlsx",
        "raw/generic/state_table.xlsx",
    ):
        pol_block = classify_pii_columns(["State_Abbr", "onlineregdoc_ssn"], r2_key=non_ps_key)
        assert pol_block["admissible"] is False, non_ps_key
        assert "onlineregdoc_ssn" in pol_block["real_pii_cols"]

    # Negative control B: Policy_Survey with ANY real personal PII column MUST stay blocked!
    ps_key = "raw/eac/policy_survey/Policy_Survey_Time_Series_2008_2024.xlsx"
    for bad_cols in (
        ["ssn"],
        ["voter_id"],
        ["voterid"],
        ["dob"],
        ["first_name", "last_name"],
    ):
        pol_bad = classify_pii_columns([*ps_cols, *bad_cols], r2_key=ps_key)
        assert pol_bad["admissible"] is False, bad_cols
        ring_bad = evaluate_ring_routing([*ps_cols, *bad_cols], r2_key=ps_key)
        assert ring_bad["ring"] == "ring_p_private"

    # Negative control C: EAVS_Time_Series with voter_id or first+last MUST stay blocked!
    eavs_key = "raw/eac/timeseries/EAVS_Time_Series_2004_2024.xlsx"
    for bad_cols in (["voter_id"], ["ssn"], ["first_name", "last_name"]):
        pol_bad = classify_pii_columns([*eavs_cols, *bad_cols], r2_key=eavs_key)
        assert pol_bad["admissible"] is False, bad_cols

    # Negative control D: SSN value inside Policy_Survey rows still triggers ring_p_private!
    ring_ssn_val = evaluate_ring_routing(
        ps_cols,
        sample_rows=[{"onlineregdoc_ssn": "123-45-6789"}],
        r2_key=ps_key,
    )
    assert ring_ssn_val["ring"] == "ring_p_private"
    assert ring_ssn_val["has_pii"] is True

    # Negative control E: UOCAVA/policy columns MUST remain blocked on generic datasets!
    for col in ("trans_email_tot", "curenotif_email", "curenotif_phone", "onlineregdoc_ssn"):
        assert (
            classify_pii_columns(["county", col], r2_key="raw/generic/data.csv")["admissible"]
            is False
        )


# ---------------------------------------------------------------------------
# 3. intake/oracle.py + overrides.json: OR 7 duplicates + 2 encrypted ZIPs
# ---------------------------------------------------------------------------

_OR_DUP_KEYS = (
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/or/pre2024__clatsop__Nov2020CVR_1.xlsx",
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/or/pre2024__columbia__Cast-Vote-Record_11-2020ColumbiaOR.xlsx",
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/or/pre2024__coos__cvr.csv.gz",
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/or/pre2024__deschutes__cvr.csv.gz",
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/or/pre2024__douglas__cvr.csv.gz",
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/or/pre2024__lincoln__LincolnORCast_Vote_Records_11032020.xlsx",
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/or/pre2024__polk__CVR__Export.xlsx",
)

_OR_PRIMARY_AND_HARNEY_KEYS = (
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/or/pre2024__clatsop__cvr.csv.gz",
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/or/pre2024__columbia__Columbia_OR.csv.gz",
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/or/pre2024__coos__November32020GeneralElectionCVR.csv.gz",
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/or/pre2024__deschutes__OR_Deschutes_2020_Nov_General_Official_Election.cvr.csv.gz",
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/or/pre2024__douglas__November_2020_Douglas_County_General.cvr.csv.gz",
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/or/pre2024__lincoln__cvr.csv.gz",
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/or/pre2024__polk__cvr.csv.gz",
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/or/pre2024__harney__2020_General_CVR.csv.gz",
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/or/pre2024__harney__2022_Primary_CVR.csv.gz",
)

_ENCRYPTED_ZIP_KEYS = (
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/ca/san_diego__Vote_Cast_2022_GP_San_Diego.zip",
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/pre2024__contracosta__CVR_Export_20220829091808.zip",
)


def test_oracle_or_duplicates_primary_preservation_and_encrypted_zips() -> None:
    # Existing KNOWN_MISLABELED_MIRROR_KEYS count updated for Bexar__CVR.{csv.gz,xlsx} (57 -> 59)
    assert len(KNOWN_MISLABELED_MIRROR_KEYS) == 59
    assert set(KNOWN_DUPLICATE_MIRROR_KEYS) == set(_OR_DUP_KEYS)
    assert set(KNOWN_ENCRYPTED_ARCHIVE_KEYS) == set(_ENCRYPTED_ZIP_KEYS)

    overrides = load_intake_overrides()

    # 1. All 7 OR duplicate keys are quarantined via oracle, overrides, router, & CVR gate
    for dup_key in _OR_DUP_KEYS:
        q_entry, remap_dir = lookup_mirror_quarantine_or_remap(dup_key)
        assert q_entry is not None, dup_key
        assert remap_dir is None
        assert q_entry[0] == "DUPLICATE_MIRROR_CVR"
        assert q_entry[1] == "quarantine_dedup_same_state"

        ov = match_intake_override(dup_key, overrides)
        assert ov is not None and ov.format == "superseded_skip", dup_key

        assert (
            route_probe_record(
                {
                    "r2_key": dup_key,
                    "detected_format": "csv",
                    "quarantine_reason": q_entry[0],
                }
            )
            == "quarantine_mislabel"
        )

        with pytest.raises(ValueError, match="DUPLICATE_MIRROR_CVR"):
            assert_cvr_source_allowed(dup_key)

    # 2. All 7 OR primary keys + Harney's 2 distinct elections remain admissible!
    for ok_key in _OR_PRIMARY_AND_HARNEY_KEYS:
        q_entry, remap_dir = lookup_mirror_quarantine_or_remap(ok_key)
        assert q_entry is None and remap_dir is None, ok_key
        assert_cvr_source_allowed(ok_key)

    records = [
        MirrorFileInput(r2_key=k, state_folder="OR", expected_year="2020")
        for k in (*_OR_DUP_KEYS, *_OR_PRIMARY_AND_HARNEY_KEYS)
    ]
    for apply_remaps in (False, True):
        by_key = {
            v.r2_key: v for v in evaluate_mirror_batch(records, apply_remap_overrides=apply_remaps)
        }
        for dup_key in _OR_DUP_KEYS:
            v = by_key[dup_key]
            assert v.admissible_for_l1 is False
            assert v.verdict == "DUPLICATE_MIRROR_CVR"
            assert v.quarantine_action == "quarantine_dedup_same_state"
        for ok_key in _OR_PRIMARY_AND_HARNEY_KEYS:
            assert by_key[ok_key].admissible_for_l1 is True

    # 3. San Diego & Contra Costa encrypted ZIPs fail closed (including alternate folder / .part000)
    enc_variants = (
        *_ENCRYPTED_ZIP_KEYS,
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/san_diego__Vote_Cast_2022_GP_San_Diego.zip",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/pre2024__contracosta__CVR_Export_20220829091808.zip.part000",
    )
    for enc_key in enc_variants:
        q_entry, remap_dir = lookup_mirror_quarantine_or_remap(enc_key)
        assert q_entry is not None and remap_dir is None, enc_key
        assert q_entry[0] == "ENCRYPTED_ARCHIVE"
        assert q_entry[1] == "quarantine_encrypted_archive"

        ov = match_intake_override(enc_key, overrides)
        assert ov is not None and ov.format == "encrypted_archive_skip", enc_key

        with pytest.raises(ValueError, match="ENCRYPTED_ARCHIVE"):
            assert_cvr_source_allowed(enc_key)

    enc_verdicts = {
        v.r2_key: v
        for v in evaluate_mirror_batch(
            [MirrorFileInput(r2_key=k, state_folder="CA") for k in _ENCRYPTED_ZIP_KEYS],
            apply_remap_overrides=False,
        )
    }
    for enc_key in _ENCRYPTED_ZIP_KEYS:
        assert enc_verdicts[enc_key].admissible_for_l1 is False
        assert enc_verdicts[enc_key].verdict == "ENCRYPTED_ARCHIVE"
        assert enc_verdicts[enc_key].quarantine_action == "quarantine_encrypted_archive"


# ---------------------------------------------------------------------------
# 4. intake/adapters/cvr_canonical.py: parse_wy_dem_ballots_json
# ---------------------------------------------------------------------------


def test_parse_wy_dem_ballots_json_signature_aggregation_and_conservation() -> None:
    sig = inspect.signature(parse_wy_dem_ballots_json)
    assert list(sig.parameters.keys()) == [
        "raw_bytes",
        "source_r2_key",
        "source_sha256",
        "source_trust",
        "jurisdiction_name",
        "election_label",
    ]
    assert sig.parameters["source_r2_key"].kind is inspect.Parameter.KEYWORD_ONLY
    assert sig.parameters["source_trust"].default == "unverified_third_party_mirror"
    assert sig.parameters["jurisdiction_name"].default == "WY"
    assert sig.parameters["election_label"].default == "2020_dem_primary"

    # Build realistic 15,428-ballot 5-rank WY 2020 Democratic Caucus RCV payload
    ballots: list[dict[str, object]] = []
    # 10,000 Biden -> Warren -> Sanders -> under -> ""
    for i in range(10_000):
        ballots.append(
            {
                "id": f"wy-ballot-{i + 1}",
                "votes": ["Joe Biden", "Elizabeth Warren", "Bernie Sanders", "under", ""],
            }
        )
    # 5,000 Sanders -> Warren -> Biden -> over -> under
    for i in range(5_000):
        ballots.append(
            {
                "id": f"wy-ballot-{10_001 + i}",
                "votes": ["Bernie Sanders", "Elizabeth Warren", "Joe Biden", "over", "under"],
            }
        )
    # 428 Warren -> Write-in: Other -> under -> under -> under
    for i in range(428):
        ballots.append(
            {
                "id": f"wy-ballot-{15_001 + i}",
                "votes": ["Elizabeth Warren", "Write-in: Other", "under", "under", "under"],
            }
        )
    assert len(ballots) == 15_428

    raw_json = json.dumps({"ballots": ballots}).encode("utf-8")
    r2_key = "raw/fetched-tier-bc/rcv/rcv_report_WY_dem_2020_04.tar.xz::04/ballots.json"
    df = parse_wy_dem_ballots_json(raw_json, source_r2_key=r2_key, source_sha256="a" * 64)

    assert list(df.columns) == list(CVR_CANONICAL_COLUMNS)
    assert set(df["vendor_format"]) == {"wy_rcv_ballots_json"}
    assert set(df["jurisdiction_name"]) == {"WY"}
    assert set(df["election_label"]) == {"2020_dem_primary"}
    assert set(df["source_trust"]) == {"unverified_third_party_mirror"}
    assert set(df["reconciled_vs_official"]) == {False}
    assert set(df["source_r2_key"]) == {r2_key}

    # Zero individual ballot IDs leaked anywhere
    assert not any("wy-ballot-" in str(v) for v in df.to_numpy().ravel())

    # Exact rank contest names and 15,428-vote conservation on every rank 1..5
    expected_contests = {f"2020 Wyoming Democratic Caucus | rcv_rank_{r}" for r in range(1, 6)}
    assert set(df["contest_name"]) == expected_contests
    for r in range(1, 6):
        c_df = df.loc[df["contest_name"] == f"2020 Wyoming Democratic Caucus | rcv_rank_{r}"]
        assert int(c_df["votes"].sum()) == 15_428
    assert int(df["votes"].sum()) == 15_428 * 5

    # Verify exact candidate, undervote, overvote, and write-in tallies
    def _tally(rank: int, sel: str) -> pd.Series:
        sub = df.loc[
            (df["contest_name"] == f"2020 Wyoming Democratic Caucus | rcv_rank_{rank}")
            & (df["selection_name"] == sel)
        ]
        assert len(sub) == 1, (rank, sel, sub)
        return sub.iloc[0]

    assert int(_tally(1, "Joe Biden")["votes"]) == 10_000
    assert int(_tally(1, "Bernie Sanders")["votes"]) == 5_000
    assert int(_tally(1, "Elizabeth Warren")["votes"]) == 428

    wi_row = _tally(2, "Write-in: Other")
    assert int(wi_row["votes"]) == 428
    assert bool(wi_row["is_writein"]) is True
    assert bool(wi_row["is_undervote"]) is False
    assert bool(wi_row["is_overvote"]) is False

    ov_row = _tally(4, "OVERVOTE")
    assert int(ov_row["votes"]) == 5_000
    assert bool(ov_row["is_overvote"]) is True
    assert bool(ov_row["is_undervote"]) is False

    uv4_row = _tally(4, "UNDERVOTE")
    assert int(uv4_row["votes"]) == 10_428
    assert bool(uv4_row["is_undervote"]) is True
    assert bool(uv4_row["is_overvote"]) is False

    # Rank 5 maps BOTH "" (10,000) and "under" (5,428) into one UNDERVOTE row of 15,428
    uv5_row = _tally(5, "UNDERVOTE")
    assert int(uv5_row["votes"]) == 15_428
    assert bool(uv5_row["is_undervote"]) is True

    # Gzip-compressed input produces identical totals
    df_gz = parse_wy_dem_ballots_json(gzip.compress(raw_json), source_r2_key=r2_key)
    assert int(df_gz["votes"].sum()) == 15_428 * 5

    # Empty input & empty ballots list return empty canonical DataFrame
    empty_df = parse_wy_dem_ballots_json(b"", source_r2_key=r2_key)
    assert empty_df.empty and list(empty_df.columns) == list(CVR_CANONICAL_COLUMNS)
    empty_list_df = parse_wy_dem_ballots_json(b'{"ballots": []}', source_r2_key=r2_key)
    assert empty_list_df.empty and list(empty_list_df.columns) == list(CVR_CANONICAL_COLUMNS)

    # Malformed / missing ballots list fails closed
    with pytest.raises(ValueError, match="wy_dem_ballots_json_missing_ballots_list"):
        parse_wy_dem_ballots_json(b'{"records": []}', source_r2_key=r2_key)


# ---------------------------------------------------------------------------
# 5. normalize_r2_private_enclave: UTF-16 NUL guards, Fallback 2 & TSV hardening
# ---------------------------------------------------------------------------


def test_private_enclave_utf16_null_guards_probe_and_stream_transcode(tmp_path: Path) -> None:
    """Enclave text decoding & streaming transcode enforce <=5% NUL cap and full-stream blocks."""
    # 1. _decode_private_text_bytes rejects 25% UTF-16 NUL density (same cap as io_utils).
    dense_utf16 = ("A\t\x00\tB\t\x00\tC\t\x00\n" * 50).encode("utf-16")
    with pytest.raises(ValueError, match="binary_null_bytes_in_text"):
        _decode_private_text_bytes(dense_utf16)

    # 2. _decode_private_text_bytes rejects late "\x00\x00\x00\x00" past char 8192.
    late_packed = ("A\t\x00\tB\n" + ("X" * 9000) + "\x00\x00\x00\x00").encode("utf-16")
    with pytest.raises(ValueError, match="binary_null_bytes_in_text"):
        _decode_private_text_bytes(late_packed)

    # 3. _probe_text_stream_encoding preserves utf-16-le/be and detects BOM-less UTF-16 under hint.
    valid_text = "county\tprecinct\tstatus\n" + ("WAKE\t\x00\t" + ("A" * 60) + "\n") * 40
    bomless_le = tmp_path / "bomless_le.txt"
    bomless_le.write_bytes(valid_text.encode("utf-16-le"))
    bomless_be = tmp_path / "bomless_be.txt"
    bomless_be.write_bytes(valid_text.encode("utf-16-be"))

    assert _probe_text_stream_encoding(bomless_le, hint_encoding="utf-16") == (
        "utf-16-le",
        True,
        False,
        False,
    )
    assert _probe_text_stream_encoding(bomless_le, hint_encoding="utf-16-le") == (
        "utf-16-le",
        True,
        False,
        False,
    )
    assert _probe_text_stream_encoding(bomless_be, hint_encoding="utf-16") == (
        "utf-16-be",
        True,
        False,
        False,
    )
    assert _probe_text_stream_encoding(bomless_be, hint_encoding="utf-16-be") == (
        "utf-16-be",
        True,
        False,
        False,
    )

    # Valid BOM-less UTF-16 with ~1.5% isolated NULs transcodes cleanly to UTF-8 without NULs.
    out_ok = tmp_path / "ok.utf8.txt"
    _transcode_stream_to_utf8_file(
        bomless_le, out_ok, encoding="utf-16-le", is_gz=False, is_bz2=False
    )
    transcoded_txt = out_ok.read_text(encoding="utf-8")
    assert "\x00" not in transcoded_txt
    assert transcoded_txt.startswith("county\tprecinct\tstatus\n")

    # 4. _transcode_stream_to_utf8_file rejects 25% UTF-16 NUL density and cleans output file.
    dense_path = tmp_path / "dense_u16.txt"
    dense_path.write_bytes(dense_utf16)
    out_dense = tmp_path / "dense_out.txt"
    with pytest.raises(ValueError, match="binary_null_bytes_in_text"):
        _transcode_stream_to_utf8_file(
            dense_path, out_dense, encoding="utf-16", is_gz=False, is_bz2=False
        )
    assert not out_dense.exists()

    # 5. _transcode_stream_to_utf8_file rejects cross-chunk "\x00\x00\x00\x00" (spanning 1 MiB)!
    boundary_text = ("A" * ((1 << 20) - 2)) + "\x00\x00\x00\x00" + ("B" * 100)
    boundary_path = tmp_path / "cross_chunk_u16.txt"
    boundary_path.write_bytes(boundary_text.encode("utf-16"))
    out_boundary = tmp_path / "boundary_out.txt"
    with pytest.raises(ValueError, match="binary_null_bytes_in_text"):
        _transcode_stream_to_utf8_file(
            boundary_path, out_boundary, encoding="utf-16", is_gz=False, is_bz2=False
        )
    assert not out_boundary.exists()


def test_private_enclave_fallback2_bad_rows_accounting_and_tsv_sentinel_dedup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fallback 2 preserves _n_bad & honors delimiter/has_header; TSV hardens sentinels/dups."""
    # 1. _transcode_delimited_strict_to_rfc4180_csv honors delimiter + has_header=False + bad_rows.
    pipe_path = tmp_path / "headerless.psv"
    pipe_path.write_text(
        "AL|100|200\nAK|150|250\nBAD_SHORT_ROW|999\nAZ|300|400\n",
        encoding="utf-8",
    )
    rfc_out = tmp_path / "headerless_rfc.csv"
    eff_hdr, data_rows, bad_rows = _transcode_delimited_strict_to_rfc4180_csv(
        pipe_path,
        rfc_out,
        delimiter="|",
        has_header=False,
        skip_rows=0,
        bad_rows_allowed=1,
    )
    assert eff_hdr is False
    assert data_rows == 3
    assert bad_rows == 1

    # 2. _duckdb_private_csv_to_parquet Fallback 2 adds _n_bad back into CsvStreamResult.
    import r2_silver_intake.cli.normalize_r2_private_enclave as npe
    from r2_silver_intake.intake.overrides import IntakeOverride

    test_key = "raw/private/test_fb2_bad_row.tsv"
    tsv_path = tmp_path / "fb2_input.tsv"
    tsv_path.write_text(
        'county\tname\tvotes\nWake\tO"Brien\t10\nBAD_RAGGED\tONLY_TWO\nDurham\tSmith\t20\n',
        encoding="utf-8",
    )
    ov = IntakeOverride(
        match_r2_key=test_key,
        delimiter="\t",
        has_header=True,
        bad_rows_allowed=1,
        reason="test fallback2 conservation",
    )
    monkeypatch.setattr(npe, "resolve_override", lambda rk: ov if rk == test_key else None)
    monkeypatch.setattr(
        _runner_common, "resolve_override", lambda rk: ov if rk == test_key else None
    )

    real_duckdb_stream = npe.duckdb_stream_csv_to_parquet
    call_count = 0

    def _fail_until_rfc(
        src: Path, *args: object, **kwargs: object
    ) -> _runner_common.CsvStreamResult:
        nonlocal call_count
        call_count += 1
        if ".strict_rfc4180_" not in src.name:
            raise RuntimeError("simulated_duckdb_quote_error")
        return real_duckdb_stream(src, *args, **kwargs)  # type: ignore[arg-type]

    out_pq = tmp_path / "fb2_out.parquet"
    with patch.object(npe, "duckdb_stream_csv_to_parquet", side_effect=_fail_until_rfc):
        res = _duckdb_private_csv_to_parquet(
            tsv_path,
            out_pq,
            source_r2_key=test_key,
            source_sha256="c" * 64,
            delimiter="\t",
            has_header=True,
            tmp_root=tmp_path,
        )
    assert call_count >= 2
    assert res.silver_rows == 2
    assert res.bad_rows == 1
    assert res.raw_rows == 3
    assert res.bad_rows_allowed == 1

    # 3. _read_small_delimited_private re-raises sentinel errors BEFORE TSV fallback.
    html_with_tabs = b"<!DOCTYPE html>\n<html>\t<body>\tnot tabular\t</body></html>\n"
    with pytest.raises(ValueError, match="non_tabular_prose_or_html"):
        _read_small_delimited_private(html_with_tabs, delimiter="\t")

    with (
        patch.object(
            npe,
            "read_delimited_text_checked",
            side_effect=ValueError("multirow_or_cvr_header"),
        ),
        pytest.raises(ValueError, match="multirow_or_cvr_header"),
    ):
        _read_small_delimited_private(b"a\tb\tc\n1\t2\t3\n", delimiter="\t")

    with pytest.raises(ValueError, match="binary_null_bytes_in_text"):
        _read_small_delimited_private(b"a\t\x00\x00\x00\x00\tb\n1\t2\t3\n", delimiter="\t")

    # 4. _read_small_delimited_private TSV fallback deduplicates duplicate/blank headers.
    dup_hdr_tsv = (
        'county\tvotes\tvotes\t\t\nWake\t10\t"20\t30\t40\nDurham\t11\t21\t31\t41\n'
    ).encode("utf-8")
    with patch.object(
        npe,
        "read_delimited_text_checked",
        side_effect=ValueError("simulated_quote_failure"),
    ):
        df_dup, stats_dup = _read_small_delimited_private(
            dup_hdr_tsv, delimiter="\t", return_stats=True
        )
    assert len(df_dup) == 2
    assert len(df_dup.columns) == len(set(df_dup.columns)) == 5
    assert stats_dup["bad_rows"] == 0
    assert stats_dup["raw_rows"] == 2


# ---------------------------------------------------------------------------
# 6. Final-C regressions: EMPTY_OR_CORRUPT remaps, ENCRYPTED_ARCHIVE, .gpkg.gz,
#    streaming control/NUL transcode guards, and Fallback 2 error clarity
# ---------------------------------------------------------------------------


def test_s1_remapped_key_empty_or_corrupt_stays_quarantine_mislabel() -> None:
    """S1-remapped keys flagged EMPTY_OR_CORRUPT must ALWAYS route to quarantine_mislabel."""
    s1_key = "raw/fetched-tier-bc/tier4_serp_mo/cvr/mo_boone_cvr.csv.gz"
    q_entry, remap_dir = lookup_mirror_quarantine_or_remap(s1_key)
    assert q_entry is None and remap_dir is not None
    assert remap_dir.remap_route == "cvr_canonical"

    # 1. route_probe_record + should_suppress_remap_route fail closed even when remap_active=True
    rec: dict[str, object] = {
        "r2_key": s1_key,
        "detected_format": "csv",
        "quarantine_reason": "EMPTY_OR_CORRUPT",
        "remap_active": True,
        "remap_route": "cvr_canonical",
    }
    assert should_suppress_remap_route(rec) is True
    assert route_probe_record(rec) == "quarantine_mislabel"

    rec_override = dict(rec, quarantine_reason="OVERRIDE_REMAP;EMPTY_OR_CORRUPT")
    assert should_suppress_remap_route(rec_override) is True
    assert route_probe_record(rec_override) == "quarantine_mislabel"

    # 2. probe_bytes_sample preserves EMPTY_OR_CORRUPT from extra_quarantine_keys on S1 remap
    probed = probe_bytes_sample(
        b"Cast Vote Record,Precinct,President\n1,01,Candidate A\n",
        r2_key=s1_key,
        sha256="d" * 64,
        extra_quarantine_keys={s1_key: "EMPTY_OR_CORRUPT"},
    )
    assert probed.quarantine_reason == "EMPTY_OR_CORRUPT"
    assert probed.route == "quarantine_mislabel"

    # 3. recompute_catalog_routes preserves EMPTY_OR_CORRUPT from row OR extra_quarantine_keys
    recomp_row = recompute_catalog_routes(
        [
            {
                "r2_key": s1_key,
                "detected_format": "csv",
                "quarantine_reason": "EMPTY_OR_CORRUPT",
                "route": "cvr_canonical",
            }
        ]
    )
    assert recomp_row[0]["quarantine_reason"] == "EMPTY_OR_CORRUPT"
    assert recomp_row[0]["route"] == "quarantine_mislabel"

    recomp_extra = recompute_catalog_routes(
        [
            {
                "r2_key": s1_key,
                "detected_format": "csv",
                "quarantine_reason": "",
                "route": "cvr_canonical",
            }
        ],
        extra_quarantine_keys={s1_key: "EMPTY_OR_CORRUPT"},
    )
    assert recomp_extra[0]["quarantine_reason"] == "EMPTY_OR_CORRUPT"
    assert recomp_extra[0]["route"] == "quarantine_mislabel"


def test_encrypted_archive_routing_and_private_enclave_excludes_encrypted_and_dupes() -> None:
    """ENCRYPTED_ARCHIVE routes to quarantine_mislabel; enclave excludes encrypted & dup mirrors."""
    # 1. route_probe_record routes San Diego 2022P & Contra Costa ENCRYPTED_ARCHIVE to
    #    quarantine_mislabel (even if remap_active=True or restricted license / PII columns).
    for enc_key in _ENCRYPTED_ZIP_KEYS:
        rec: dict[str, object] = {
            "r2_key": enc_key,
            "detected_format": "zip",
            "quarantine_reason": "ENCRYPTED_ARCHIVE",
            "license_class": PRIVATE_RESTRICTED_LICENSE,
            "remap_active": True,
            "remap_route": "cvr_canonical",
        }
        assert should_suppress_remap_route(rec) is True
        assert route_probe_record(rec) == "quarantine_mislabel"

        recomp = recompute_catalog_routes(
            [
                {
                    "r2_key": enc_key,
                    "detected_format": "zip",
                    "license_class": PRIVATE_RESTRICTED_LICENSE,
                    "quarantine_reason": "",
                    "route": "unmapped",
                }
            ]
        )
        assert recomp[0]["quarantine_reason"] == "ENCRYPTED_ARCHIVE"
        assert recomp[0]["route"] == "quarantine_mislabel"

    # 2. select_private_enclave_targets excludes KNOWN_ENCRYPTED_ARCHIVE_KEYS (single + chunked)
    #    and KNOWN_DUPLICATE_MIRROR_KEYS even when routed quarantine_pii_restricted!
    dup_key = _OR_DUP_KEYS[0]
    enc_sd_key, enc_cc_key = _ENCRYPTED_ZIP_KEYS
    enc_cc_part0 = f"{enc_cc_key}.part000"
    enc_cc_part1 = f"{enc_cc_key}.part001"
    generic_enc_q = "raw/private/custom_encrypted_payload.zip"
    generic_dup_q = "raw/private/custom_duplicate_cvr.csv.gz"
    legit_private_key = "raw/private/nc_voter_roll_sample.csv.gz"

    catalog_rows = [
        {
            "r2_key": enc_sd_key,
            "route": "quarantine_pii_restricted",
            "license_class": PRIVATE_RESTRICTED_LICENSE,
            "quarantine_reason": "",
            "stored_bytes": 1024,
        },
        {
            "r2_key": enc_cc_part0,
            "route": "quarantine_pii_restricted",
            "license_class": PRIVATE_RESTRICTED_LICENSE,
            "quarantine_reason": "",
            "stored_bytes": 1024,
        },
        {
            "r2_key": enc_cc_part1,
            "route": "quarantine_pii_restricted",
            "license_class": PRIVATE_RESTRICTED_LICENSE,
            "quarantine_reason": "",
            "stored_bytes": 1024,
        },
        {
            "r2_key": dup_key,
            "route": "quarantine_pii_restricted",
            "license_class": PRIVATE_RESTRICTED_LICENSE,
            "quarantine_reason": "",
            "stored_bytes": 2048,
        },
        {
            "r2_key": generic_enc_q,
            "route": "quarantine_pii_restricted",
            "license_class": PRIVATE_RESTRICTED_LICENSE,
            "quarantine_reason": "ENCRYPTED_ARCHIVE",
            "stored_bytes": 512,
        },
        {
            "r2_key": generic_dup_q,
            "route": "quarantine_pii_restricted",
            "license_class": PRIVATE_RESTRICTED_LICENSE,
            "quarantine_reason": "DUPLICATE_MIRROR_CVR",
            "stored_bytes": 512,
        },
        {
            "r2_key": legit_private_key,
            "route": "quarantine_pii_restricted",
            "license_class": PRIVATE_RESTRICTED_LICENSE,
            "quarantine_reason": "",
            "stored_bytes": 4096,
        },
    ]

    chunked, singles, excluded = select_private_enclave_targets(catalog_rows)
    assert chunked == []
    assert [row["r2_key"] for row in singles] == [legit_private_key]

    excl_by_key = {item["r2_key"]: item["reason"] for item in excluded}
    assert excl_by_key[enc_sd_key] == "known_encrypted:ENCRYPTED_ARCHIVE"
    assert excl_by_key[enc_cc_key] == "known_encrypted:ENCRYPTED_ARCHIVE"
    assert excl_by_key[dup_key] == "known_duplicate:DUPLICATE_MIRROR_CVR"
    assert excl_by_key[generic_enc_q] == "quarantine_reason:ENCRYPTED_ARCHIVE"
    assert excl_by_key[generic_dup_q] == "quarantine_reason:DUPLICATE_MIRROR_CVR"


def test_recompute_catalog_routes_does_not_promote_gzip_or_binary_gpkg_gz() -> None:
    """Non-SQLite binary/gzip payloads named .gpkg.gz must NOT promote to geopackage/geojson."""
    rows = [
        {
            "r2_key": "raw/gis/corrupt_layer.gpkg.gz",
            "detected_format": "gzip",
            "vendor_hint": "",
            "route": "unmapped",
        },
        {
            "r2_key": "raw/gis/opaque_blob.gpkg.gz",
            "detected_format": "binary",
            "vendor_hint": "",
            "route": "unmapped",
        },
        {
            "r2_key": "raw/gis/valid_sqlite.gpkg.gz",
            "detected_format": "sqlite",
            "vendor_hint": "",
            "route": "unmapped",
        },
    ]
    out = recompute_catalog_routes(rows)
    by_key = {r["r2_key"]: r for r in out}

    assert by_key["raw/gis/corrupt_layer.gpkg.gz"]["detected_format"] == "gzip"
    assert by_key["raw/gis/corrupt_layer.gpkg.gz"]["vendor_hint"] == ""
    assert by_key["raw/gis/corrupt_layer.gpkg.gz"]["route"] == "unmapped"

    assert by_key["raw/gis/opaque_blob.gpkg.gz"]["detected_format"] == "binary"
    assert by_key["raw/gis/opaque_blob.gpkg.gz"]["vendor_hint"] == ""
    assert by_key["raw/gis/opaque_blob.gpkg.gz"]["route"] == "unmapped"

    assert by_key["raw/gis/valid_sqlite.gpkg.gz"]["detected_format"] == "gpkg"
    assert by_key["raw/gis/valid_sqlite.gpkg.gz"]["vendor_hint"] == "geopackage"
    assert by_key["raw/gis/valid_sqlite.gpkg.gz"]["route"] == "geojson"


def test_transcode_stream_utf16_fffd_control_and_mixed_cp1252_null_guards(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Transcoders enforce >2% control/DEL/U+FFFD and mixed_utf8_cp1252 NUL guards & cleanup."""
    # 1. UTF-16 stream with >2% U+FFFD (unpaired UTF-16LE surrogates 0xD800) fails closed & unlinks.
    header_u16 = "county\tprecinct\tstatus\n".encode("utf-16-le")
    # Each row: 20 ASCII chars + 2 unpaired surrogate code units -> ~9% U+FFFD > 2%
    bad_row_u16 = (
        "WAKE_COUNTY\t01\tOK_".encode("utf-16-le") + b"\x00\xd8\x00\xd8" + "\n".encode("utf-16-le")
    )
    u16_fffd_src = tmp_path / "utf16_fffd.txt"
    u16_fffd_src.write_bytes(b"\xff\xfe" + header_u16 + bad_row_u16 * 30)
    u16_fffd_dest = tmp_path / "utf16_fffd_out.txt"
    with pytest.raises(ValueError, match="binary_control_bytes_in_text"):
        _transcode_stream_to_utf8_file(
            u16_fffd_src, u16_fffd_dest, encoding="utf-16", is_gz=False, is_bz2=False
        )
    assert not u16_fffd_dest.exists()

    # 2. UTF-16 stream with <=5% NULs + >2% DEL (\x7f)/control chars fails closed & unlinks.
    ctrl_u16_src = tmp_path / "utf16_ctrl.txt"
    ctrl_u16_src.write_bytes(
        (
            "county\telection\tstatus\n" + ("WAKE_COUNTY\t11/05/2024\t\x00\tOK\x7f\x01\x02\n" * 40)
        ).encode("utf-16")
    )
    ctrl_u16_dest = tmp_path / "utf16_ctrl_out.txt"
    with pytest.raises(ValueError, match="binary_control_bytes_in_text"):
        _transcode_stream_to_utf8_file(
            ctrl_u16_src, ctrl_u16_dest, encoding="utf-16", is_gz=False, is_bz2=False
        )
    assert not ctrl_u16_dest.exists()

    # 3. mixed_utf8_cp1252 carrying "\x00\x00\x00\x00" fails closed & unlinks dest_path.
    mixed_packed_src = tmp_path / "mixed_packed.csv"
    mixed_packed_src.write_bytes(b"county,name\nWake,Jos\xe9\nDurham,A\x00\x00\x00\x00B\n")
    mixed_packed_dest = tmp_path / "mixed_packed_out.csv"
    with pytest.raises(ValueError, match="binary_null_bytes_in_text"):
        _transcode_stream_to_utf8_file(
            mixed_packed_src,
            mixed_packed_dest,
            encoding="mixed_utf8_cp1252",
            is_gz=False,
            is_bz2=False,
        )
    assert not mixed_packed_dest.exists()

    # 4. mixed_utf8_cp1252 carrying >=1% isolated NULs fails closed & unlinks dest_path.
    mixed_dense_src = tmp_path / "mixed_dense_nul.csv"
    mixed_dense_src.write_bytes(b"county,name\n" + (b"Wake,Jos\xe9\x00_1234567890\n" * 40))
    mixed_dense_dest = tmp_path / "mixed_dense_nul_out.csv"
    with pytest.raises(ValueError, match="binary_null_bytes_in_text"):
        _transcode_stream_to_utf8_file(
            mixed_dense_src,
            mixed_dense_dest,
            encoding="mixed_utf8_cp1252",
            is_gz=False,
            is_bz2=False,
        )
    assert not mixed_dense_dest.exists()

    # 5. mixed_utf8_cp1252 with >2% non-NUL control bytes fails closed & unlinks dest_path.
    mixed_ctrl_src = tmp_path / "mixed_ctrl.csv"
    mixed_ctrl_src.write_bytes(b"county,name\n" + (b"Wake,Jos\xe9\x01\x02\x7f_ok\n" * 40))
    mixed_ctrl_dest = tmp_path / "mixed_ctrl_out.csv"
    with pytest.raises(ValueError, match="binary_control_bytes_in_text"):
        _transcode_mixed_utf8_cp1252_to_utf8_file(
            mixed_ctrl_src, mixed_ctrl_dest, is_gz=False, is_bz2=False
        )
    assert not mixed_ctrl_dest.exists()

    # 6. Fallback 1 fails closed when a non-UTF-8 payload has packed NULs past initial probe.
    import r2_silver_intake.cli.normalize_r2_private_enclave as npe

    corrupt_fb1 = tmp_path / "corrupt_fb1.csv"
    corrupt_fb1.write_bytes(b"county,name,votes\nWake,Smith,10\nDurham,A\x00\x00\x00\x00B,20\n")
    out_fb1 = tmp_path / "corrupt_fb1.parquet"
    with (
        patch.object(
            npe,
            "_probe_text_stream_encoding",
            return_value=("utf-8", False, False, False),
        ),
        patch.object(
            npe,
            "duckdb_stream_csv_to_parquet",
            side_effect=RuntimeError("simulated_deep_invalid_utf8"),
        ),
        pytest.raises(ValueError, match="binary_null_bytes_in_text"),
    ):
        _duckdb_private_csv_to_parquet(
            corrupt_fb1,
            out_fb1,
            source_r2_key="raw/private/corrupt_fb1.csv",
            source_sha256="f" * 64,
            delimiter=",",
            has_header=True,
            tmp_root=tmp_path,
        )
    assert not out_fb1.exists()

    # 7. Fallback 2 preserves csv_rejects_exceeded instead of masking with last_exc!
    ragged_csv = tmp_path / "ragged_fb2.csv"
    ragged_csv.write_text(
        "county,name,votes\nWake,Smith,10\nBAD_ROW_1,ONLY_TWO\nBAD_ROW_2,ONLY_TWO\n",
        encoding="utf-8",
    )
    out_pq = tmp_path / "ragged_fb2.parquet"
    monkeypatch.setattr(npe, "resolve_override", lambda _rk: None)
    monkeypatch.setattr(_runner_common, "resolve_override", lambda _rk: None)
    with (
        patch.object(
            npe,
            "duckdb_stream_csv_to_parquet",
            side_effect=RuntimeError("simulated_duckdb_parser_failure"),
        ),
        pytest.raises(ValueError, match=r"csv_rejects_exceeded:1>0"),
    ):
        _duckdb_private_csv_to_parquet(
            ragged_csv,
            out_pq,
            source_r2_key="raw/private/ragged_fb2.csv",
            source_sha256="e" * 64,
            delimiter=",",
            has_header=True,
            tmp_root=tmp_path,
        )
    assert not out_pq.exists()
