"""Exercise numbered rows, XML decoding, and second-pass JSON privacy refusals offline."""

from __future__ import annotations

import gzip
import json
from pathlib import Path

import pandas as pd
import pytest

from r2_silver_intake.cli.normalize_r2_json_and_rescues import (
    run_phase_a_json_structured,
    run_phase_b_pii_rescues,
)
from r2_silver_intake.common import verify_parquet_receipt
from r2_silver_intake.intake.adapters.json_structured import parse_structured_json_table
from r2_silver_intake.intake.adapters.json_wrapper_explode import JsonPiiError
from r2_silver_intake.intake.adapters.tabular import (
    detect_excel_header_row,
    parse_fvap_evag_xml_bytes,
    read_csv_text_strict,
)
from r2_silver_intake.intake.adapters.tabular_header_guard import infer_csv_header


def test_repeated_county_label_is_data_even_with_sequential_counts() -> None:
    sample = [["County", "1", "2"], ["County", "3", "4"]]
    has_header, layout = infer_csv_header(sample, probe_has_header=True)
    assert not has_header and layout is not None
    frame, stats = read_csv_text_strict("County,1,2\nCounty,3,4\n")
    assert stats["header_rows"] == 0
    assert frame.values.tolist() == [["County", "1", "2"], ["County", "3", "4"]]


def test_numbered_banner_rows_do_not_displace_the_excel_header() -> None:
    raw = pd.DataFrame(
        [
            ["Report", None, None],
            ["County", "1", "2"],
            ["County", "3", "4"],
            ["District", "Votes", "Total"],
            ["North", 5, 10],
        ]
    )
    assert detect_excel_header_row(raw) == 3


@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-le", "utf-16-be"])
def test_evag_utf16_declarations_and_entity_guard(encoding: str) -> None:
    label = encoding.replace("-le", "LE").replace("-be", "BE")
    declaration = f'<?xml version="1.0" encoding="{label}"?>'
    body = (
        '<ElectionOffices state="PR">'
        "<ElectionOffice><County>Mayagüez</County></ElectionOffice>"
        "<ElectionOffice><County>San Juan</County></ElectionOffice></ElectionOffices>"
    )
    key = "raw/fvap/pr_election_offices.xml.gz"
    frame = parse_fvap_evag_xml_bytes(
        gzip.compress((declaration + body).encode(encoding)), source_r2_key=key
    )
    assert frame["county"].tolist() == ["Mayagüez", "San Juan"]
    for forbidden in (
        "<!DOCTYPE ElectionOffices>",
        "<!DOC" + "\x00" * 4 + "TYPE ElectionOffices>",
        '<!ENTITY xxe SYSTEM "urn:blocked">',
    ):
        with pytest.raises(ValueError, match="unsafe_xml_entity_or_doctype_blocked"):
            parse_fvap_evag_xml_bytes(
                gzip.compress((declaration + forbidden + body).encode(encoding)), source_r2_key=key
            )


@pytest.mark.parametrize("rescue", [False, True], ids=["phase-a", "phase-b"])
def test_reparse_quarantines_only_the_refused_json(tmp_path: Path, rescue: bool) -> None:
    # The first table wins on shared fields. After removing user_ip, only the
    # second table has a shared field, which the parser must refuse on re-read.
    raw = json.dumps(
        {
            "results": [{"user_ip": "x", "county": "A"}, {"user_ip": "y", "state": "B"}],
            "items": [{"ssn": "private-canary"}, {"ssn": "private-canary"}],
        }
    ).encode()
    good = b'[{"county":"A","votes":17}]'
    rows = []
    for name, data in (("blocked.json", raw), ("good.json", good)):
        (tmp_path / name).write_bytes(data)
        rows.append(
            {
                "r2_key": f"raw/core-and-tier-a/{name}",
                "source_group": "misc",
                "stored_bytes": len(data),
                "route": "quarantine_pii_restricted" if rescue else "json_tabular",
                "detected_format": "json",
                "license_class": "open_academic_civic",
                "columns_json": '["county"]',
            }
        )
    key = rows[0]["r2_key"]
    assert "user_ip" in parse_structured_json_table(raw, source_r2_key=key)
    with pytest.raises(JsonPiiError, match="ssn") as refusal:
        parse_structured_json_table(raw, source_r2_key=key, drop_cols=["user_ip"])

    phase = run_phase_b_pii_rescues if rescue else run_phase_a_json_structured
    stage = tmp_path / "stage"
    report = phase(
        rows,
        client=None,
        stage_dir=stage,
        eavs_data_dir=tmp_path,
        max_bytes=1024,
        upload=False,
        keep_local=True,
        resume=False,
        extra_quarantine={},
    )
    field = "still_quarantined_pii" if rescue else "pii_blocked"
    assert report[field + "_count"] == 1
    assert report[field] == [
        {
            "r2_key": key,
            "source_group": "misc",
            "reason": ("post_parse_" if rescue else "") + refusal.value.reason,
            "real_pii_cols": ["ssn"],
        }
    ]
    assert report["processed_files"] == 1 and report["skipped_files"] == 0
    assert "private-canary" not in json.dumps(report)
    [artifact] = (stage / "silver/v1/tabular").glob("*.parquet")
    frame = pd.read_parquet(artifact)
    assert list(verify_parquet_receipt(artifact)["raw_sha256"]) == [rows[1]["r2_key"]]
    assert frame["votes"].tolist() == ["17"]
    assert "ssn" not in frame and "private-canary" not in frame.to_json()
