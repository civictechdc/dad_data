"""Tests for ES&S multi-vote XLSX merged-header forward-fill and fail-closed Unnamed:* gating."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import zipfile

import openpyxl
import pandas as pd
import pytest

from r2_silver_intake.cli.audit_silver_outputs import audit_silver_directory
from r2_silver_intake.cli.promote_h1_ring0 import (
    _default_cvr_reparse_fn,
    promote_enclave,
)
from r2_silver_intake.common import ENCLAVE_CLASSIFICATION, _emit_receipt_v2, receipt_path_for
from r2_silver_intake.intake.adapters.cvr_canonical import (
    aggregate_ess_xlsx_cvr,
    is_cvr_meta_column,
)
from r2_silver_intake.intake.adapters.cvr_vendor_fixes import (
    UnsafeElectionMember,
    UnsafeElectionXML,
    ess_contest_columns,
    extract_xlsx_header_merges,
)
from r2_silver_intake.io_utils import write_parquet_atomic


class _FakeR2:
    def __init__(self, objects: dict[str, bytes]) -> None:
        self._objects = dict(objects)

    def download_to_file(self, key: str, dest: Path, **_kwargs: object) -> object:
        from types import SimpleNamespace

        body = self._objects[key]
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(body)
        return SimpleNamespace(
            key=key,
            size=len(body),
            sha256=hashlib.sha256(body).hexdigest(),
            md5=hashlib.md5(body).hexdigest(),
            etag=hashlib.md5(body).hexdigest(),
            body=None,
        )

    def stream_verify_object(self, key: str, **_kwargs: object) -> object:
        from types import SimpleNamespace

        body = self._objects[key]
        return SimpleNamespace(
            key=key,
            size=len(body),
            sha256=hashlib.sha256(body).hexdigest(),
            md5=hashlib.md5(body).hexdigest(),
            etag=hashlib.md5(body).hexdigest(),
            body=body,
        )


def _stage_cvr_enclave(
    objects: dict[str, bytes],
    tmp_dir: Path,
    *,
    filename: str,
    df: pd.DataFrame,
    raw_key: str,
) -> dict[str, object]:
    srk = f"silver_private/v1/cvr_canonical/{filename}"
    pq_path = tmp_dir / filename
    write_parquet_atomic(df, pq_path)
    pq_bytes = pq_path.read_bytes()
    sha = hashlib.sha256(pq_bytes).hexdigest()
    md5 = hashlib.md5(pq_bytes).hexdigest()
    rec_doc = {
        "schema_version": "silver_receipt.v2",
        "visibility": "private",
        "enclave_classification": ENCLAVE_CLASSIFICATION,
        "silver_r2_key": srk,
        "parquet_sha256": sha,
        "parquet_bytes": len(pq_bytes),
        "row_count": len(df),
        "entity_grain": "private_enclave_tabular",
        "adapter_id": "private_cvr_canonical",
        "parser_version": "private@1.0.0",
        "source_urls": [f"r2://dad-spicygov-raw/{raw_key}"],
        "raw_sha256": {raw_key: "b" * 64},
        "conservation": {
            "raw_rows": len(df),
            "silver_rows": len(df),
            "banner_rows": 0,
            "header_rows": 0,
            "footer_rows": 0,
            "blank_rows": 0,
            "bad_rows": 0,
        },
        "extra_meta": {"source_group": "tier7_hcr_gov_cvr_tx"},
    }
    objects[srk] = pq_bytes
    objects[f"{srk}.sha256.json"] = json.dumps(rec_doc).encode("utf-8")
    return {
        "silver_r2_key": srk,
        "receipt_r2_key": f"{srk}.sha256.json",
        "parquet_sha256": sha,
        "parquet_md5": md5,
        "parquet_bytes": len(pq_bytes),
        "row_count": len(df),
        "raw_r2_keys": [raw_key],
    }


def _cvr_frame(
    *,
    contest: str,
    selection: str,
    votes: int,
    raw_key: str,
) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "vendor_format": ["ess_cvr_xlsx"],
            "source_r2_key": [raw_key],
            "source_sha256": ["b" * 64],
            "source_trust": ["official_or_primary"],
            "reconciled_vs_official": [False],
            "jurisdiction_name": ["TX"],
            "election_label": ["2024"],
            "precinct_name": ["1001"],
            "ballot_type": ["1001"],
            "contest_name": [contest],
            "selection_name": [selection],
            "party": [""],
            "is_overvote": [False],
            "is_undervote": [False],
            "is_writein": [False],
            "votes": [votes],
        }
    )


def test_ess_xlsx_merged_multivote_headers_preserve_votes_and_block_unmerged_bleed(
    tmp_path: Path,
) -> None:
    xlsx_path = tmp_path / "ess_merged.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Marked Sheet"
    ws.append(
        [
            "Cast Vote Record",  # A (0)
            "Precinct",  # B (1)
            "Ballot Style",  # C (2)
            "Tabulator",  # D (3) merged D1:E1 -> metadata, must NOT emit
            "",  # E (4)
            "Council, At Large City of Pilot Rock (691)",  # F (5) merged F1:H1 (3 cols)
            "",  # G (6)
            "",  # H (7)
            "",  # I (8) UNMERGED blank spacer/notes col -> must NOT bleed from F1!
            "Void (Vote for 0)",  # J (9) merged J1:K1 -> Vote for 0 must NOT emit
            "",  # K (10)
            "Directors (Vote for 2)",  # L (11) unmerged Vote for 2 -> carries L, M
            "",  # M (12)
            "Proposition A",  # N (13)
        ]
    )
    ws.merge_cells("D1:E1")
    ws.merge_cells("F1:H1")
    ws.merge_cells("J1:K1")
    ws.append(
        [
            "1",
            "P1",
            "S1",
            "Scanner-1",
            "Batch-9",
            "Alice",
            "Bob",
            "Carol",
            "Not Reviewed",
            "SkipMe",
            "SkipMe2",
            "Dan",
            "Eve",
            "For",
        ]
    )
    ws.append(
        [
            "2",
            "P1",
            "S1",
            "Scanner-1",
            "Batch-9",
            "Alice",
            "undervote",
            "",
            "Flagged",
            "",
            "",
            "Dan",
            "undervote",
            "Against",
        ]
    )
    wb.save(xlsx_path)

    merges = extract_xlsx_header_merges(xlsx_path)
    assert merges == {"Marked Sheet": {0: {3: 4, 5: 7, 9: 10}}}

    df = aggregate_ess_xlsx_cvr(
        xlsx_path,
        source_r2_key="raw/fetched-tier-bc/tier7_hcr_gov_cvr/or/ess_merged.xlsx",
        source_sha256="c" * 64,
        source_trust="official_or_primary",
        jurisdiction_name="OR",
        election_label="2026",
    )
    assert set(df["vendor_format"]) == {"ess_cvr_xlsx"}
    assert set(df["contest_name"]) == {
        "Council, At Large City of Pilot Rock (691)",
        "Directors (Vote for 2)",
        "Proposition A",
    }
    assert not any("unnamed" in c.lower() for c in df["contest_name"])
    assert "Not Reviewed" not in set(df["selection_name"])
    assert "Flagged" not in set(df["selection_name"])
    assert "Scanner-1" not in set(df["selection_name"])
    assert "SkipMe" not in set(df["selection_name"])
    # Votes: Pilot Rock (3 + 2 = 5), Directors (2 + 2 = 4), Prop A (1 + 1 = 2) => 11.
    assert int(df["votes"].sum()) == 11
    pilot = df[df["contest_name"] == "Council, At Large City of Pilot Rock (691)"]
    assert pilot.set_index("selection_name")["votes"].to_dict() == {
        "Alice": 2,
        "Bob": 1,
        "Carol": 1,
        "UNDERVOTE": 1,
    }


def test_ess_xlsx_row2_merged_header_under_title_banner(tmp_path: Path) -> None:
    xlsx_path = tmp_path / "ess_title_banner.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Sheet1"
    ws.append(["County General Election", "November 2024", "", "", ""])
    ws.append(["Cast Vote Record", "Precinct", "Ballot Style", "Board At Large", ""])
    ws.merge_cells("D2:E2")
    ws.append(["1", "10", "A", "Alice", "Bob"])
    wb.save(xlsx_path)

    df = aggregate_ess_xlsx_cvr(
        xlsx_path,
        source_r2_key="raw/tx/ess_title_banner.xlsx",
        jurisdiction_name="TX",
    )
    assert set(df["contest_name"]) == {"Board At Large"}
    assert df.set_index("selection_name")["votes"].to_dict() == {"Alice": 1, "Bob": 1}


def test_ess_contest_columns_strict_merge_and_fallback_modes() -> None:
    header = [
        "Precinct",
        "Board",
        "",
        "",
        "Mayor",
        "",
        "Unnamed: 6",
        "Total Votes",
        "",
    ]
    assert list(ess_contest_columns(header, is_cvr_meta_column, merge_spans={1: 2})) == [
        (1, "Board"),
        (2, "Board"),
        (4, "Mayor"),
    ]
    assert list(ess_contest_columns(header, is_cvr_meta_column, merge_spans=None)) == [
        (1, "Board"),
        (2, "Board"),
        (3, "Board"),
        (4, "Mayor"),
        (5, "Mayor"),
        (6, "Mayor"),
    ]


def test_extract_xlsx_header_merges_edge_cases_and_xml_guards(tmp_path: Path) -> None:
    # Non-ZIP legacy file returns {}.
    fake_xls = tmp_path / "legacy.xls"
    fake_xls.write_bytes(b"not-a-zip")
    assert extract_xlsx_header_merges(fake_xls) == {}

    # Self-closing <mergeCells/> returns {}.
    self_close = tmp_path / "self_close.xlsx"
    with zipfile.ZipFile(self_close, "w") as zf:
        zf.writestr(
            "xl/workbook.xml",
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets><sheet name="S1" r:id="rId1"/></sheets></workbook>',
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Target="/xl/worksheets/sheet1.xml"/></Relationships>',
        )
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            '<worksheet><sheetData/><mergeCells count="0"/></worksheet>',
        )
    assert extract_xlsx_header_merges(self_close) == {}

    # Prefixed <x:mergeCells> is parsed cleanly.
    prefixed = tmp_path / "prefixed.xlsx"
    with zipfile.ZipFile(prefixed, "w") as zf:
        zf.writestr(
            "xl/workbook.xml",
            '<x:workbook xmlns:x="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<x:sheets><x:sheet name="S1" r:id="rId1"/></x:sheets></x:workbook>',
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>',
        )
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            '<x:worksheet><x:sheetData/><x:mergeCells><x:mergeCell ref="BX1:CB1"/>'
            "</x:mergeCells></x:worksheet>",
        )
    assert extract_xlsx_header_merges(prefixed) == {"S1": {0: {75: 79}}}

    # DTD declaration in worksheet XML raises UnsafeElectionXML (never swallowed).
    dtd_xlsx = tmp_path / "dtd.xlsx"
    with zipfile.ZipFile(dtd_xlsx, "w") as zf:
        zf.writestr(
            "xl/workbook.xml",
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets><sheet name="S1" r:id="rId1"/></sheets></workbook>',
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>',
        )
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            "<!DOCTYPE worksheet [<!ENTITY x 'y'>]><worksheet/>",
        )
    with pytest.raises(UnsafeElectionXML):
        extract_xlsx_header_merges(dtd_xlsx)

    # Size cap violation raises UnsafeElectionMember.
    with pytest.raises(UnsafeElectionMember):
        extract_xlsx_header_merges(prefixed, max_sheet_bytes=10)


def test_default_cvr_reparse_and_promoter_fail_closed_on_unnamed(tmp_path: Path) -> None:
    raw_bad = "raw/fetched-tier-bc/tier7_hcr_gov_cvr/tx/dallas_bad.xlsx"
    raw_good = "raw/fetched-tier-bc/tier7_hcr_gov_cvr/tx/dallas_good.xlsx"
    bad_df = _cvr_frame(contest="Unnamed: 14", selection="Alice", votes=3597, raw_key=raw_bad)
    good_df = _cvr_frame(
        contest="Council, At Large City of Adams (610)",
        selection="Alice",
        votes=3597,
        raw_key=raw_good,
    )

    # Direct call refuses to mutate or null out Unnamed:* values.
    bad_pq = tmp_path / "bad.parquet"
    write_parquet_atomic(bad_df, bad_pq)
    orig_bytes = bad_pq.read_bytes()
    with pytest.raises(ValueError, match="^cvr_unnamed_requires_source_reparse:"):
        _default_cvr_reparse_fn(
            bad_pq,
            silver_r2_key="silver_private/v1/cvr_canonical/bad.parquet",
            raw_r2_keys=[raw_bad],
            source_group="tier7_hcr_gov_cvr_tx",
            local_corpora_root=None,
            client=None,
        )
    assert bad_pq.read_bytes() == orig_bytes

    # Schema-level Unnamed: N column also fails closed without dropping or mutating.
    bad_col_pq = tmp_path / "bad_col.parquet"
    bad_col_df = good_df.copy()
    bad_col_df["Unnamed: 9"] = "x"
    write_parquet_atomic(bad_col_df, bad_col_pq)
    orig_col_bytes = bad_col_pq.read_bytes()
    with pytest.raises(ValueError, match="^cvr_unnamed_requires_source_reparse:"):
        _default_cvr_reparse_fn(
            bad_col_pq,
            silver_r2_key="silver_private/v1/cvr_canonical/bad_col.parquet",
            raw_r2_keys=[raw_bad],
            source_group="tier7_hcr_gov_cvr_tx",
            local_corpora_root=None,
            client=None,
        )
    assert bad_col_pq.read_bytes() == orig_col_bytes

    # Clean CVR returns False untouched.
    good_pq = tmp_path / "good.parquet"
    write_parquet_atomic(good_df, good_pq)
    assert (
        _default_cvr_reparse_fn(
            good_pq,
            silver_r2_key="silver_private/v1/cvr_canonical/good.parquet",
            raw_r2_keys=[raw_good],
            source_group="tier7_hcr_gov_cvr_tx",
            local_corpora_root=None,
            client=None,
        )
        is False
    )

    # Planted negative control in promote_enclave: bad CVR quarantined, healthy sibling promoted.
    objects: dict[str, bytes] = {}
    stage_src = tmp_path / "src"
    bad_art = _stage_cvr_enclave(
        objects, stage_src, filename="priv_cvr_bad.parquet", df=bad_df, raw_key=raw_bad
    )
    good_art = _stage_cvr_enclave(
        objects, stage_src, filename="priv_cvr_good.parquet", df=good_df, raw_key=raw_good
    )
    out_stage = tmp_path / "out_stage"
    rep = promote_enclave(
        private_catalog={
            "schema_version": "eavs_silver_private_catalog.v1",
            "families": {"cvr_canonical": {"artifacts": [bad_art, good_art]}},
        },
        out_stage=out_stage,
        report_out=tmp_path / "report.json",
        needs_reparse_out=tmp_path / "needs_reparse.json",
        promoted_private_keys_out=tmp_path / "promoted_keys.txt",
        client=_FakeR2(objects),  # type: ignore[arg-type]
        workers=1,
        repair_reparse=True,
    )
    prom_keys = {p["enclave_r2_key"] for p in rep["promoted"]}
    nr_map = {n["enclave_r2_key"]: n["reason"] for n in rep["needs_reparse"]}
    assert bad_art["silver_r2_key"] not in prom_keys
    assert nr_map[bad_art["silver_r2_key"]] == "cvr_unnamed_requires_source_reparse"
    assert good_art["silver_r2_key"] in prom_keys
    good_out = out_stage / rep["promoted"][0]["ring0_r2_key"]
    assert receipt_path_for(good_out).is_file()

    # Public audit confirms promoted dir passes cleanly while dirty dir fails P0.
    assert (
        audit_silver_directory(
            out_stage / "silver/v1",
            visibility="public",
            require_receipts=True,
            workers=1,
        )["verdict"]
        == "PASS"
    )
    dirty_root = tmp_path / "dirty/cvr_canonical"
    dirty_pq = dirty_root / "dirty.parquet"
    write_parquet_atomic(bad_df, dirty_pq)
    _emit_receipt_v2(
        dirty_pq,
        source_urls=[f"r2://dad-spicygov-raw/{raw_bad}"],
        entity_grain="voter_aggregate",
        tier="B",
        raw_sha256={raw_bad: "b" * 64},
        extra_meta={"source_group": "tier7_hcr_gov_cvr_tx"},
        visibility="public",
        parser_version="test@1.0.0",
        adapter_id="ess_cvr_xlsx",
        conservation=None,
        silver_r2_key="silver/v1/cvr_canonical/dirty.parquet",
        enclave_classification=None,
    )
    dirty_res = audit_silver_directory(
        dirty_root.parent, visibility="public", require_receipts=True, workers=1
    )
    assert dirty_res["verdict"] == "FAIL"
    assert any(f["gate"] == "cvr_meta_contest_leak" for f in dirty_res["p0_failures"])
