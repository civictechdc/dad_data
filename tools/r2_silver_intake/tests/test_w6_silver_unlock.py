"""Regression and verification tests for Wave 6 Stream 1C-b (Silver & Intake Unlock)."""

from __future__ import annotations

import gzip
import hashlib
import io
import json
from pathlib import Path
import tarfile
from typing import Any

import pandas as pd
import pyarrow.parquet as pq
import pytest

from r2_silver_intake.cli._runner_common import (
    FL_DOS_PRECINCT_19_HEADERS,
    NYC_EDLEVEL_22_HEADERS,
    assert_r2_keys_group_closure,
    duckdb_stream_csv_to_parquet,
    resolve_canonical_header_override,
)
from r2_silver_intake.cli.normalize_r2_json_and_rescues import _validate_ne_provisional_payload
from r2_silver_intake.cli.normalize_r2_private_enclave import (
    _coerce_private_tabular_frame,
    _process_private_archive,
)
from r2_silver_intake.cli.normalize_r2_silver import (
    _aggregate_cvr_tar_bundle,
    _is_row_admissible,
    _isolate_cross_state_remap_slug,
    run_enr_family,
    run_geojson_family,
)
from r2_silver_intake.cli.promote_h1_ring0 import (
    _default_cvr_reparse_fn,
    _default_geojson_reparse_fn,
    _is_harvest_summary_scraper_log,
    promote_enclave,
)
from r2_silver_intake.common import receipt_path_for
from r2_silver_intake.intake.oracle import lookup_mirror_quarantine_or_remap
from r2_silver_intake.intake.pii_policy import (
    classify_pii_columns,
    has_individual_pii,
    is_path_hard_blocked,
    sanitize_dataframe_for_silver,
)
from r2_silver_intake.intake.schema_probe import sniff_magic_format
from r2_silver_intake.io_utils import write_parquet_atomic


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class _FakeR2Client:
    """Minimal in-memory R2 client supporting download_to_file and stream_verify_object."""

    def __init__(self, objects: dict[str, bytes]) -> None:
        self._objects = dict(objects)
        self.downloaded: list[str] = []

    def download_to_file(self, key: str, dest: Path, **_kwargs: Any) -> Any:
        from types import SimpleNamespace

        if key not in self._objects:
            raise FileNotFoundError(key)
        self.downloaded.append(key)
        body = self._objects[key]
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(body)
        return SimpleNamespace(
            key=key,
            size=len(body),
            sha256=_sha256_bytes(body),
            md5=hashlib.md5(body).hexdigest(),
            etag=hashlib.md5(body).hexdigest(),
            body=None,
        )

    def stream_verify_object(self, key: str, **_kwargs: Any) -> Any:
        from types import SimpleNamespace

        if key not in self._objects:
            raise FileNotFoundError(key)
        self.downloaded.append(key)
        body = self._objects[key]
        return SimpleNamespace(
            key=key,
            size=len(body),
            sha256=_sha256_bytes(body),
            md5=hashlib.md5(body).hexdigest(),
            etag=hashlib.md5(body).hexdigest(),
            body=body,
        )


def _stage_fake_enclave(
    objects: dict[str, bytes],
    tmp_dir: Path,
    *,
    family: str,
    filename: str,
    df: pd.DataFrame,
    raw_r2_keys: list[str],
    source_group: str,
) -> dict[str, Any]:
    pq_path = tmp_dir / filename
    write_parquet_atomic(df, pq_path)
    pq_bytes = pq_path.read_bytes()
    pq_sha = _sha256_bytes(pq_bytes)
    pq_md5 = hashlib.md5(pq_bytes).hexdigest()
    silver_r2_key = f"silver_private/v1/{family}/{filename}"
    receipt_r2_key = f"{silver_r2_key}.sha256.json"
    receipt = {
        "schema_version": "silver_receipt.v2",
        "visibility": "private",
        "enclave_classification": "private_enclave_do_not_publish_public",
        "silver_r2_key": silver_r2_key,
        "parquet_sha256": pq_sha,
        "parquet_bytes": len(pq_bytes),
        "row_count": len(df),
        "entity_grain": "private_enclave_tabular",
        "adapter_id": f"private_{family}",
        "parser_version": "private@1.0.0",
        "source_urls": [f"r2://dad-spicygov-raw/{k}" for k in raw_r2_keys],
        "raw_sha256": {k: "a" * 64 for k in raw_r2_keys},
        "conservation": {
            "raw_rows": len(df),
            "silver_rows": len(df),
            "banner_rows": 0,
            "header_rows": 0,
            "footer_rows": 0,
            "blank_rows": 0,
            "bad_rows": 0,
        },
        "extra_meta": {"source_group": source_group},
    }
    objects[silver_r2_key] = pq_bytes
    objects[receipt_r2_key] = json.dumps(receipt).encode("utf-8")
    return {
        "silver_r2_key": silver_r2_key,
        "receipt_r2_key": receipt_r2_key,
        "parquet_sha256": pq_sha,
        "parquet_md5": pq_md5,
        "parquet_bytes": len(pq_bytes),
        "row_count": len(df),
        "raw_r2_keys": raw_r2_keys,
    }


# ---------------------------------------------------------------------------
# 1. T0A-4: Empty/whitespace -> SQL NULL & group closure assertion
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("rfc4180_quoting", [False, True])
def test_duckdb_stream_csv_nulls_empty_and_whitespace_preserving_provenance(
    tmp_path: Path, rfc4180_quoting: bool
) -> None:
    csv_path = tmp_path / "sample.csv"
    csv_path.write_text(
        "county,note,source_r2_key,value\n"
        'Adams,"","raw/a.csv",10\n'
        'Boone,"   ","",20\n'
        'Cass,"\t","",30\n'
        'Dane,"\r\n","",40\n'
        'Erie,"\v\f","",50\n'
        'Fulton," keep me ","",60\n',
        encoding="utf-8",
    )
    out_pq = tmp_path / "out.parquet"
    res = duckdb_stream_csv_to_parquet(
        csv_path,
        out_pq,
        source_r2_key="raw/test/sample.csv",
        source_sha256="b" * 64,
        visibility="public",
        rfc4180_quoting=rfc4180_quoting,
    )
    assert res.silver_rows == 6
    tbl = pq.read_table(out_pq)
    notes = tbl.column("note").to_pylist()
    assert notes == [None, None, None, None, None, " keep me "]
    # Provenance column excluded from empty-string nulling (non-empty string preserved verbatim).
    src_keys = tbl.column("source_r2_key").to_pylist()
    assert src_keys[0] == "raw/a.csv"
    assert src_keys[1] in (None, "")


def test_coerce_private_tabular_frame_nulls_empty_and_whitespace() -> None:
    df = pd.DataFrame(
        {
            "county": ["Adams", "", "   "],
            "metric": ["ok", None, "  x  "],
            "_source_r2_key": ["raw/a.csv", "", "raw/c.csv"],
        }
    )
    out = _coerce_private_tabular_frame(df)
    assert pd.isna(out.loc[1, "county"])
    assert pd.isna(out.loc[2, "county"])
    assert pd.isna(out.loc[1, "metric"])
    assert out.loc[2, "metric"] == "  x  "
    assert out.loc[1, "_source_r2_key"] == ""


def test_assert_r2_keys_group_closure() -> None:
    parts = {
        "raw/arch.zip": ["raw/arch.zip.part000", "raw/arch.zip.part001"],
    }
    # Partial selection fails closed.
    with pytest.raises(ValueError, match="r2_keys_file_incomplete_part_group"):
        assert_r2_keys_group_closure(
            frozenset({"raw/arch.zip.part000"}),
            part_groups=parts,
        )
    # Full sibling selection passes.
    assert_r2_keys_group_closure(
        frozenset({"raw/arch.zip.part000", "raw/arch.zip.part001"}),
        part_groups=parts,
    )
    # Base key selection passes.
    assert_r2_keys_group_closure(frozenset({"raw/arch.zip"}), part_groups=parts)
    # Partial cluster selection fails closed.
    with pytest.raises(ValueError, match="r2_keys_file_incomplete_cluster_group"):
        assert_r2_keys_group_closure(
            frozenset({"raw/grp/a.csv"}),
            cluster_groups={"grp": ["raw/grp/a.csv", "raw/grp/b.csv"]},
        )


# ---------------------------------------------------------------------------
# 2. T0B-1: FL-19 / NYC-22 headers, harvest_summary exclusion, subtotal/CVR/GeoJSON repairs
# ---------------------------------------------------------------------------


def test_canonical_header_overrides_fl19_and_nyc22() -> None:
    fl_rk = (
        "raw/fetched-tier-bc/p2/st_fl_precinct_results_zips/"
        "fl_precinct_results_2020_2026/2025-gen_sd-15-hd-40.zip::ORA_PctResults20250902.txt"
    )
    nyc_rk = (
        "raw/fetched-tier-bc/nyc/nyc_edlevel_residual_votes/"
        "00000100000Citywide_President_Vice_President_Citywide_EDLevel.csv"
    )
    assert resolve_canonical_header_override(fl_rk, col_count=19) == FL_DOS_PRECINCT_19_HEADERS
    assert resolve_canonical_header_override(fl_rk, col_count=18) is None
    assert resolve_canonical_header_override(nyc_rk, col_count=22) == NYC_EDLEVEL_22_HEADERS
    assert resolve_canonical_header_override(nyc_rk, col_count=4) is None


def test_promote_enclave_excludes_harvest_summary_and_repairs_fl_nyc_subtotals_cvr_geo(
    tmp_path: Path,
) -> None:
    objects: dict[str, bytes] = {}
    stage_src = tmp_path / "src"
    stage_src.mkdir()

    # 1. Scraper log harvest_summary*.json -> always excluded even without repair_reparse.
    hs_rk = "raw/tier-bc-harvests/w5_expansion/5e_precinct_gis/harvest_summary_5e.json"
    assert _is_harvest_summary_scraper_log("silver_private/v1/tabular/x.parquet", [hs_rk])
    hs_art = _stage_fake_enclave(
        objects,
        stage_src,
        family="tabular",
        filename="priv_tab_w5_expansion_harvest_summary_5e.parquet",
        df=pd.DataFrame({"summary": ["ok"], "source_r2_key": [hs_rk]}),
        raw_r2_keys=[hs_rk],
        source_group="w5_expansion",
    )

    # 2. FL DOS 19-col headerless col_0..col_18
    fl_rk = (
        "raw/fetched-tier-bc/p2/st_fl_precinct_results_zips/"
        "fl_precinct_results_2020_2026/2025-gen_sd-15-hd-40.zip"
    )
    fl_df = pd.DataFrame({f"col_{i}": [f"v{i}"] for i in range(19)} | {"_source_r2_key": [fl_rk]})
    fl_art = _stage_fake_enclave(
        objects,
        stage_src,
        family="tabular",
        filename="priv_tab_st_fl_precinct_2025.parquet",
        df=fl_df,
        raw_r2_keys=[fl_rk],
        source_group="st_fl_precinct_results_zips",
    )

    # 3. NYC EDLevel 22-col headerless col_0..col_21
    nyc_rk = (
        "raw/fetched-tier-bc/nyc/nyc_edlevel_residual_votes/"
        "00000100000Citywide_President_Vice_President_Citywide_EDLevel.csv"
    )
    nyc_df = pd.DataFrame({f"col_{i}": [f"v{i}"] for i in range(22)} | {"_source_r2_key": [nyc_rk]})
    nyc_art = _stage_fake_enclave(
        objects,
        stage_src,
        family="tabular",
        filename="priv_tab_nyc_edlevel_pres.parquet",
        df=nyc_df,
        raw_r2_keys=[nyc_rk],
        source_group="nyc_edlevel",
    )

    # 4. Subtotal-polluted nv_vr_2026
    nv_rk = "raw/fetched-tier-bc/local_browser_harvest/nv_vr_2026/nv_2026_excel_0_20681.xlsx"
    nv_df = pd.DataFrame(
        {
            "county": ["Clark", "Washoe", "Total"],
            "active_voters": ["100", "200", "300"],
            "_source_r2_key": [nv_rk] * 3,
        }
    )
    nv_art = _stage_fake_enclave(
        objects,
        stage_src,
        family="tabular",
        filename="priv_tab_nv_vr_2026_0.parquet",
        df=nv_df,
        raw_r2_keys=[nv_rk],
        source_group="nv_vr_2026",
    )

    # 5. CVR Unnamed:* repair hook
    cvr_rk = "raw/fetched-tier-bc/tier7_hcr_gov_cvr/or/umatilla_2026g.xlsx"
    cvr_df = pd.DataFrame(
        {
            "vendor_format": ["ess"],
            "source_r2_key": [cvr_rk],
            "source_sha256": ["a" * 64],
            "source_trust": ["official_or_primary"],
            "reconciled_vs_official": [False],
            "jurisdiction_name": ["Umatilla, OR"],
            "election_label": ["2026G"],
            "precinct_name": ["P1"],
            "ballot_type": ["All"],
            "contest_name": ["President"],
            "selection_name": ["Unnamed: 3"],
            "party": ["DEM"],
            "is_overvote": [False],
            "is_undervote": [False],
            "is_writein": [False],
            "votes": [42],
        }
    )
    cvr_art = _stage_fake_enclave(
        objects,
        stage_src,
        family="cvr_canonical",
        filename="priv_cvr_umatilla_2026g.parquet",
        df=cvr_df,
        raw_r2_keys=[cvr_rk],
        source_group="tier7_hcr_gov_cvr",
    )

    # 6. GeoJSON CRS repair hook
    geo_rk = "raw/fetched-tier-bc/p2/st_ma_massgis_boston_precincts_gis/wards.json"
    geo_df = pd.DataFrame(
        {
            "source_r2_key": [geo_rk],
            "source_sha256": ["a" * 64],
            "feature_index": [0],
            "feature_id": ["1"],
            "geometry_type": ["Point"],
            "lon_min": [-71.06],
            "lat_min": [42.36],
            "lon_max": [-71.06],
            "lat_max": [42.36],
            "centroid_lon": [-71.06],
            "centroid_lat": [42.36],
            "coords_valid": [True],
            "properties_json": ['{"ward": "1"}'],
            "geometry_json": ['{"type":"Point","coordinates":[-71.06,42.36]}'],
        }
    )
    geo_art = _stage_fake_enclave(
        objects,
        stage_src,
        family="geojson",
        filename="priv_gis_ma_wards.parquet",
        df=geo_df,
        raw_r2_keys=[geo_rk],
        source_group="st_ma_massgis",
    )

    geo_hook_called: list[str] = []

    def _geo_hook(pq_path: Path, **kwargs: Any) -> bool:
        geo_hook_called.append(kwargs["silver_r2_key"])
        return True

    private_catalog = {
        "schema_version": "eavs_silver_private_catalog.v1",
        "families": {
            "tabular": {"artifacts": [hs_art, fl_art, nyc_art, nv_art]},
            "cvr_canonical": {"artifacts": [cvr_art]},
            "geojson": {"artifacts": [geo_art]},
        },
    }
    client = _FakeR2Client(objects)
    out_stage = tmp_path / "out_stage"
    report = promote_enclave(
        private_catalog=private_catalog,
        out_stage=out_stage,
        report_out=tmp_path / "report.json",
        needs_reparse_out=tmp_path / "needs_reparse.json",
        promoted_private_keys_out=tmp_path / "promoted_keys.txt",
        client=client,  # type: ignore[arg-type]
        workers=1,
        repair_reparse=True,
        geojson_reparse_fn=_geo_hook,
    )

    excl_map = {e["enclave_r2_key"]: e["excluded_reason"] for e in report["excluded"]}
    assert excl_map[hs_art["silver_r2_key"]] == "scraper_log_harvest_summary"
    assert hs_art["silver_r2_key"] not in client.downloaded

    prom_map = {p["enclave_r2_key"]: p for p in report["promoted"]}
    assert fl_art["silver_r2_key"] in prom_map
    assert nyc_art["silver_r2_key"] in prom_map
    assert nv_art["silver_r2_key"] in prom_map
    assert cvr_art["silver_r2_key"] not in prom_map
    nr_map = {n["enclave_r2_key"]: n["reason"] for n in report["needs_reparse"]}
    assert nr_map[cvr_art["silver_r2_key"]] == "cvr_unnamed_requires_source_reparse"
    assert geo_art["silver_r2_key"] in prom_map
    assert geo_hook_called == [geo_art["silver_r2_key"]]

    # Verify repaired schemas and receipts.
    fl_out = out_stage / prom_map[fl_art["silver_r2_key"]]["ring0_r2_key"]
    assert pq.read_schema(fl_out).names[:19] == list(FL_DOS_PRECINCT_19_HEADERS)
    nyc_out = out_stage / prom_map[nyc_art["silver_r2_key"]]["ring0_r2_key"]
    assert pq.read_schema(nyc_out).names[:22] == list(NYC_EDLEVEL_22_HEADERS)
    nv_out = out_stage / prom_map[nv_art["silver_r2_key"]]["ring0_r2_key"]
    assert pq.read_metadata(nv_out).num_rows == 2
    nv_rec = json.loads(receipt_path_for(nv_out).read_text(encoding="utf-8"))
    assert nv_rec["extra_meta"]["reparse_repair"].startswith("strip_subtotal_rows:")
    assert nv_rec["extra_meta"]["enclave_source_sha256"] == nv_art["parquet_sha256"]


# ---------------------------------------------------------------------------
# 3. T0B-2: tally_enr_json wiring, tar CVR unpacking vs tar_pdf_deferred,
#    invalid-cluster isolation, schema_probe non-tabular extensions
# ---------------------------------------------------------------------------


def test_run_enr_family_wires_tally_enr_json(tmp_path: Path) -> None:
    payload = {
        "ElectionData": {"ElectionName": "2026 General", "ElectionDate": "2026-11-03"},
        "TurnoutData": {"TotalPrecincts": 10, "PrecinctsReporting": 10},
        "ContestData": [
            {
                "ContestID": "c1",
                "Name": "Governor",
                "Choices": [
                    {"ID": "a", "Name": "Alice", "Party": "DEM", "TotalVotes": 120},
                    {"ID": "b", "Name": "Bob", "Party": "REP", "TotalVotes": 80},
                ],
            }
        ],
    }
    raw_gz = gzip.compress(json.dumps(payload).encode("utf-8"))
    rk = (
        "raw/fetched-tier-bc/tier18_greedy_2026_terr/"
        "mo_tally_enr/mo_2026g_tally_FullDataFile.json.gz"
    )
    client = _FakeR2Client({rk: raw_gz})
    rep = run_enr_family(
        [
            {
                "r2_key": rk,
                "sha256": _sha256_bytes(raw_gz),
                "stored_bytes": len(raw_gz),
                "source_group": "mo_tally_enr",
                "route": "json_enr",
                "vendor_hint": "tally_enr_json",
                "license_class": "open_academic_civic",
            }
        ],
        client=client,  # type: ignore[arg-type]
        stage_dir=tmp_path,
        max_bytes=10 * 1024 * 1024,
        upload=False,
        keep_local=True,
        extra_quarantine={},
    )
    assert rep["processed_files"] == 1
    out_pq = tmp_path / "silver/v1/enr/election_results_canonical.parquet"
    df = pd.read_parquet(out_pq)
    assert set(df["vendor"]) == {"tally_enr_json"}
    assert int(df["votes"].sum()) == 200


def test_aggregate_cvr_tar_bundle_structured_vs_pdf_deferred(tmp_path: Path) -> None:
    # 1. Deferred PDF CVR tar
    for name in (
        "ct_town_tabulator_pdfs.tar.gz",
        "harrison__cvr_pdfs.tar.gz",
        "shackleford__cvr_pdfs.tar.gz",
    ):
        tar_p = tmp_path / name
        with tarfile.open(tar_p, "w:gz") as tf:
            pdf_bytes = b"%PDF-1.4\nstub\n"
            ti = tarfile.TarInfo(name="page1.pdf")
            ti.size = len(pdf_bytes)
            tf.addfile(ti, io.BytesIO(pdf_bytes))
        df_pdf, reason = _aggregate_cvr_tar_bundle(
            tar_p,
            source_r2_key=f"raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/{name}",
            source_sha256="c" * 64,
            source_trust="unverified_third_party_mirror",
        )
        assert df_pdf is None
        assert reason == "tar_pdf_deferred"

    # 2. Structured CSV CVR tar unpacks cleanly
    csv_bytes = (
        b"Cast Vote Record,Precinct,Ballot Style,President\n"
        b"1,Pct 1,Style A,Alice\n"
        b"2,Pct 1,Style A,Bob\n"
        b"3,Pct 1,Style A,Alice\n"
    )
    good_tar = tmp_path / "mclennan__cvr_csvs.tar.gz"
    with tarfile.open(good_tar, "w:gz") as tf:
        ti = tarfile.TarInfo(name="batch1.csv")
        ti.size = len(csv_bytes)
        tf.addfile(ti, io.BytesIO(csv_bytes))
    df_good, reason_good = _aggregate_cvr_tar_bundle(
        good_tar,
        source_r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/mclennan__cvr_csvs.tar.gz",
        source_sha256="d" * 64,
        source_trust="unverified_third_party_mirror",
    )
    assert reason_good == ""
    assert df_good is not None
    assert int(df_good["votes"].sum()) == 3


def test_cross_state_invalid_cluster_isolation_and_erath_block() -> None:
    dc_rk = "raw/fetched-tier-bc/votedatabase_cvr_mirror/dc/xyz.csv.gz"
    mclean_rk = (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/ca/"
        "mclean_not_including_city_of_bloomington__McLean_IL_2022_Primary.csv.gz"
    )
    _, dc_remap = lookup_mirror_quarantine_or_remap(dc_rk)
    _, mc_remap = lookup_mirror_quarantine_or_remap(mclean_rk)
    assert _isolate_cross_state_remap_slug("votedatabase_cvr_mirror", dc_remap, group_size=42) == (
        "remapped_mo_gasconade_2024p"
    )
    assert (
        _isolate_cross_state_remap_slug(
            "votedatabase_cvr_mirror_2022_primaries_ca", mc_remap, group_size=10
        )
        == "remapped_il_mclean_2022p"
    )
    # Single-file cluster keeps base_slug so W5 tests remain untouched.
    assert (
        _isolate_cross_state_remap_slug("tier4_serp_mo", dc_remap, group_size=1) == "tier4_serp_mo"
    )
    # Erath .part000..003 stay quarantined fail-closed.
    for i in range(4):
        ok, reason = _is_row_admissible(
            {
                "r2_key": (
                    "raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/"
                    f"Erath__CVR_November_2020.zip.part{i:03d}"
                ),
                "route": "quarantine_mislabel",
            },
            {},
        )
        assert not ok
        assert reason == "MISLABELED_COUNTY"


def test_schema_probe_skips_png_jpg_tex_but_not_sqlite3() -> None:
    assert sniff_magic_format(b"not-a-png,a,b\n1,2,3\n", "raw/x/img.png") == "text_doc"
    assert sniff_magic_format(b"not-a-jpg,a,b\n1,2,3\n", "raw/x/photo.jpg") == "text_doc"
    assert sniff_magic_format(b"a,b\n1,2\n", "raw/x/paper.tex") == "text_doc"
    assert sniff_magic_format(b"SQLite format 3\x00" + b"\x00" * 80, "raw/x/data.sqlite3") == (
        "sqlite"
    )


# ---------------------------------------------------------------------------
# 4. T0B-3: Audited exact-key PII allowlists + planted-voter negative controls
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("r2_key", "extra_cols"),
    [
        (
            "companions-cache/eavs_big_harvests/w1_and_w2a/external/companions/federal/fvap_evag/fvap_election_offices.parquet",
            ["office_street_address", "office_phone", "office_email"],
        ),
        (
            "companions-cache/eavs_big_harvests/w2_shocks_polls/external/companions/shocks_polls/polling_registry/polling_places_national_registry.parquet",
            ["facility_street_address"],
        ),
        (
            "companions-cache/eavs_big_harvests/w2_shocks_polls/external/companions/shocks_polls/publici_polling/publici_polling_sites.parquet",
            ["facility_street_address"],
        ),
        (
            "companions-cache/eavs_big_harvests/w3_pdf_extract/external/companions_local/pdf_extract/fl_ev_dropbox_locations.parquet",
            ["facility_street_address"],
        ),
        (
            "companions-cache/eavs_big_harvests/w3_pdf_extract/external/companions_local/pdf_extract/md_dropbox_locations.parquet",
            ["facility_street_address"],
        ),
        (
            "companions-cache/eavs_big_harvests/w5_expansion/5b_policy_surveys_dv/fvap_pevs_leo_jurisdiction_2014_2016.parquet",
            [
                "transmitted by email",
                "undeliverable by email",
                "received by email",
                "late by email",
                "percent rejected by email",
                "counted by email",
            ],
        ),
        (
            "companions-cache/eavs_big_harvests/w5_expansion/5h_tier2_enrichment/usps_modernization_facilities_2026.parquet",
            ["facility_street_address"],
        ),
        (
            "companions-cache/eavs_big_harvests/w5_expansion/5h_tier2_enrichment/usps_zip_delivery_consolidation_2026.parquet",
            ["facility_street_address"],
        ),
        (
            "raw/tier-bc-harvests/w1_and_w2a/raw/companions/federal/fvap_evag/ak_election_offices.xml",
            [
                "address_street_address",
                "election_office_address_street_address",
                "election_office_email_email_address",
                "election_office_email_is_primary_address",
                "election_office_phone_number_is_fax",
                "election_office_phone_number_number",
                "email_email_address",
                "email_is_primary_address",
                "phone_number_is_fax",
                "phone_number_number",
            ],
        ),
        (
            "raw/fetched-tier-bc/tier4_serp_ga/gis/ga_forsyth_election_boundaries_l0.geojson",
            ["pocemail", "pocname", "pocphone", "created_user", "last_edited_user"],
        ),
        (
            "raw/fetched-tier-bc/tier4_serp_ga/gis/ga_forsyth_election_boundaries_l1.geojson",
            ["precinctid", "name", "created_user", "last_edited_user"],
        ),
    ],
)
def test_exact_allowlists_pass_clean_and_fail_closed_on_planted_voter_pii(
    r2_key: str, extra_cols: list[str]
) -> None:
    clean_cols = ["state_abbr", "county_fips_2022", *extra_cols]
    policy = classify_pii_columns(clean_cols, r2_key=r2_key, enforce_license_gate=False)
    assert policy["admissible"], f"Expected admissible for {r2_key}: {policy}"
    clean_df, _ = sanitize_dataframe_for_silver(
        pd.DataFrame({c: ["x"] for c in clean_cols}),
        policy,
        entity_grain="voter_aggregate",
        context=r2_key,
    )
    assert not clean_df.empty
    # Post-sanitization (ArcGIS drop_cols stripped, benign headers aliased) MUST be PII-clean.
    res = has_individual_pii(list(clean_df.columns), r2_key=r2_key, enforce_license_gate=False)
    assert not res["has_pii"], f"Expected clean post-sanitize for {r2_key}: {res}"
    if not policy.get("drop_cols"):
        raw_res = has_individual_pii(clean_cols, r2_key=r2_key, enforce_license_gate=False)
        assert not raw_res["has_pii"], f"Expected clean raw for {r2_key}: {raw_res}"

    # Negative controls: ANY planted voter identifier MUST still fail closed!
    for bad_col in ("voter_id", "ssn", "dob", "res_address"):
        poisoned = [*clean_cols, bad_col]
        bad_res = has_individual_pii(poisoned, r2_key=r2_key, enforce_license_gate=False)
        assert bad_res["has_pii"], f"Planted {bad_col} escaped allowlist on {r2_key}"
        bad_pol = classify_pii_columns(poisoned, r2_key=r2_key, enforce_license_gate=False)
        assert not bad_pol["admissible"], f"Planted {bad_col} admissible on {r2_key}"


def test_ne_provisional_exact_aggregate_exception_and_negative_control() -> None:
    ne_key = "raw/fetched-tier-bc/tier1_ne/ne_provisional_data.json"
    ne_cols = [
        "CountyID",
        "CountyName",
        "PrecinctsPartial",
        "PrecinctsReporting",
        "TotalPrecincts",
        "__type",
        "calcProvisionalBallots",
        "calcProvisionalCounted",
    ]
    assert is_path_hard_blocked(ne_key, columns=ne_cols) is None
    assert not has_individual_pii(ne_cols, r2_key=ne_key)["has_pii"]

    # Negative controls: empty cols, ["d"], unexpected person/ballot cols, or wrong path block!
    assert is_path_hard_blocked(ne_key) is not None
    assert is_path_hard_blocked(ne_key, columns=["d"]) is not None
    assert has_individual_pii(["name", "address", "ballot_id", "zip"], r2_key=ne_key)["has_pii"]
    assert has_individual_pii([*ne_cols, "voter_status"], r2_key=ne_key)["has_pii"]
    assert has_individual_pii([*ne_cols, "signature_status"], r2_key=ne_key)["has_pii"]
    assert (
        is_path_hard_blocked("raw/fetched-tier-bc/tier1_ne/ne_provisional_voters.json") is not None
    )
    assert is_path_hard_blocked(ne_key, columns=[*ne_cols, "voter_id"]) is not None
    assert has_individual_pii([*ne_cols, "res_address"], r2_key=ne_key)["has_pii"]
    assert has_individual_pii([*ne_cols, "dob"], r2_key=ne_key)["has_pii"]
    assert has_individual_pii([*ne_cols, "ssn"], r2_key=ne_key)["has_pii"]

    # Runtime payload validator accepts exact NE county-aggregate JSON and rejects mutations.
    valid_payload = json.dumps(
        {
            "d": [
                {
                    "__type": "ProvisionalData:#NEResultsWebService",
                    "CountyID": "14",
                    "CountyName": "Adams",
                    "PrecinctsPartial": 0,
                    "PrecinctsReporting": 22,
                    "TotalPrecincts": 22,
                    "calcProvisionalBallots": 0,
                    "calcProvisionalCounted": 0,
                }
            ]
        }
    ).encode("utf-8")
    assert "CountyID" in _validate_ne_provisional_payload(valid_payload)
    for bad_obj in (
        {"d": [], "extra": 1},
        {"d": [{"__type": "Other", "CountyID": "1"}]},
        {"d": [{"__type": "ProvisionalData:#NEResultsWebService", "CountyID": "1", "name": "Jo"}]},
        {"d": [{"__type": "ProvisionalData:#NEResultsWebService", "CountyID": {"nested": 1}}]},
    ):
        with pytest.raises(PermissionError):
            _validate_ne_provisional_payload(json.dumps(bad_obj).encode("utf-8"))


def test_allowlist_does_not_leak_to_other_datasets() -> None:
    other = "raw/unknown/random_table.parquet"
    for col in ("facility_street_address", "office_street_address", "transmitted by email"):
        assert has_individual_pii([col], r2_key=other)["has_pii"]


def test_fvap_evag_xml_subpath_bypass_rejected() -> None:
    base = "raw/tier-bc-harvests/w1_and_w2a/raw/companions/federal/fvap_evag/"
    for bad_key in (
        f"{base}evil_subdir/ak_election_offices.xml",
        f"{base}anything_election_offices.xml",
        f"{base}sub/dir/ca_election_offices.xml.gz",
    ):
        res = has_individual_pii(["email_email_address"], r2_key=bad_key)
        assert res["has_pii"], f"Expected subpath bypass blocked: {bad_key}"


def test_cvr_tar_bundle_blocks_pii_members_headers_and_tar_bombs(tmp_path: Path) -> None:
    # 1. PII filename + SSN/VoterName headers blocked BEFORE CVR aggregation.
    bad_name_tar = tmp_path / "bad_name.tar.gz"
    csv_pii = b"Cast Vote Record,Precinct,VoterName,SSN\n1,P1,Jane Doe,123-45-6789\n"
    with tarfile.open(bad_name_tar, "w:gz") as tf:
        ti = tarfile.TarInfo(name="voter_file.csv")
        ti.size = len(csv_pii)
        tf.addfile(ti, io.BytesIO(csv_pii))
    df_bn, reason_bn = _aggregate_cvr_tar_bundle(
        bad_name_tar,
        source_r2_key="raw/cvr/bundle.tar.gz",
        source_sha256="e" * 64,
        source_trust="unverified_third_party_mirror",
    )
    assert df_bn is None
    assert reason_bn == "pii_member_blocked"

    # 2. Benign filename with VoterName/SSN header still blocked fail-closed.
    bad_hdr_tar = tmp_path / "bad_hdr.tar.gz"
    with tarfile.open(bad_hdr_tar, "w:gz") as tf:
        ti = tarfile.TarInfo(name="batch1.csv")
        ti.size = len(csv_pii)
        tf.addfile(ti, io.BytesIO(csv_pii))
    df_bh, reason_bh = _aggregate_cvr_tar_bundle(
        bad_hdr_tar,
        source_r2_key="raw/cvr/bundle.tar.gz",
        source_sha256="f" * 64,
        source_trust="unverified_third_party_mirror",
    )
    assert df_bh is None
    assert reason_bh == "pii_member_blocked"

    # 3. Cumulative extracted-bytes bomb cap enforced.
    clean_csv = b"Cast Vote Record,Precinct,Ballot Style,President\n1,P1,S1,Alice\n"
    bomb_tar = tmp_path / "bomb.tar.gz"
    with tarfile.open(bomb_tar, "w:gz") as tf:
        ti = tarfile.TarInfo(name="part1.csv")
        ti.size = len(clean_csv)
        tf.addfile(ti, io.BytesIO(clean_csv))
    df_bomb, reason_bomb = _aggregate_cvr_tar_bundle(
        bomb_tar,
        source_r2_key="raw/cvr/bomb.tar.gz",
        source_sha256="1" * 64,
        source_trust="unverified_third_party_mirror",
        max_tar_extracted_bytes=10,
    )
    assert df_bomb is None
    assert reason_bomb == "tar_extracted_size_exceeded"


def test_private_archive_uniform_fl19_canonical_headers_and_null_padding(tmp_path: Path) -> None:
    import zipfile

    zip_path = tmp_path / "fl_uniform.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        for code, cname in (("ALA", "Alachua"), ("BAY", "Bay")):
            line = "\t".join(
                [
                    code,
                    cname,
                    "10282",
                    "11/05/2024",
                    "2024 General",
                    "001",
                    "Pct 1",
                    "100",
                    "40",
                    "40",
                    "20",
                    "President",
                    " ",
                    "100001",
                    "Alice",
                    "DEM",
                    "0",
                    "90001",
                    "55",
                ]
            )
            zf.writestr(f"{code}_PctResults20241105.txt", line + "\n")
    rk = (
        "raw/fetched-tier-bc/p2/st_fl_precinct_results_zips/"
        "fl_precinct_results_2020_2026/fl_uniform.zip"
    )
    (tmp_path / "tmp").mkdir(parents=True, exist_ok=True)
    (tmp_path / "stage").mkdir(parents=True, exist_ok=True)
    arts, _, _ = _process_private_archive(
        zip_path,
        source_r2_key=rk,
        source_sha256=_sha256_bytes(zip_path.read_bytes()),
        slug="fl_uniform",
        source_group="st_fl_precinct_results_zips",
        source_trust="official_or_primary",
        source_urls=[f"r2://dad-spicygov-raw/{rk}"],
        raw_sha256={rk: _sha256_bytes(zip_path.read_bytes())},
        is_chunked=False,
        tmp_root=tmp_path / "tmp",
        stage_dir=tmp_path / "stage",
        client=None,
        upload=False,
        keep_local=True,
        max_pdf_pages=10,
        min_free_gib=0.1,
        duckdb_csv_threshold_bytes=0,
        apply_canonical_headers=True,
    )
    assert len(arts) == 1
    out_pq = (
        tmp_path
        / "stage"
        / "silver_private"
        / "v1"
        / "tabular"
        / Path(arts[0]["silver_r2_key"]).name
    )
    assert pq.read_schema(out_pq).names[:19] == list(FL_DOS_PRECINCT_19_HEADERS)


def test_geojson_family_single_skip_count_and_col1_subtotal_repair_plus_default_hooks(
    tmp_path: Path,
) -> None:
    # 1. Single inadmissible GeoJSON must report skipped_files == 1 (not 2).
    bad_geo_row = {
        "r2_key": (
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/Erath__CVR_November_2020.zip.part000"
        ),
        "sha256": "0" * 64,
        "stored_bytes": 100,
        "source_group": "bad_geo",
        "route": "geojson",
    }
    (tmp_path / "geo_stage").mkdir(parents=True, exist_ok=True)
    geo_rep = run_geojson_family(
        [bad_geo_row],
        client=_FakeR2Client({}),  # type: ignore[arg-type]
        stage_dir=tmp_path / "geo_stage",
        max_bytes=1024 * 1024,
        upload=False,
        keep_local=True,
        extra_quarantine={},
    )
    assert geo_rep["skipped_files"] == 1

    # 2. promote_h1_ring0 strips subtotals in col 1 (key_col=sub_col), chains FL-19 rename +
    #    subtotal stripping, preserves banner/header/blank conservation, and runs default hooks.
    objects: dict[str, bytes] = {}
    src = tmp_path / "src"
    src.mkdir()
    fl_rk = (
        "raw/fetched-tier-bc/p2/st_fl_precinct_results_zips/"
        "fl_precinct_results_2020_2026/2025-fl-sub.zip"
    )
    row_data = {f"col_{i}": [f"v{i}", "Total"] for i in range(19)} | {"_source_r2_key": [fl_rk] * 2}
    fl_art = _stage_fake_enclave(
        objects,
        src,
        family="tabular",
        filename="priv_tab_fl_sub.parquet",
        df=pd.DataFrame(row_data),
        raw_r2_keys=[fl_rk],
        source_group="st_fl_precinct_results_zips",
    )
    rec_obj = json.loads(objects[fl_art["receipt_r2_key"]].decode("utf-8"))
    rec_obj["conservation"]["banner_rows"] = 2
    rec_obj["conservation"]["header_rows"] = 1
    objects[fl_art["receipt_r2_key"]] = json.dumps(rec_obj).encode("utf-8")

    col1_rk = "raw/az/az_vr.csv"
    col1_art = _stage_fake_enclave(
        objects,
        src,
        family="tabular",
        filename="priv_tab_az_vr_col1.parquet",
        df=pd.DataFrame(
            {
                "state": ["AZ", "AZ", "AZ"],
                "county": ["Maricopa", "Pima", "Grand Total"],
                "registered": ["10", "20", "30"],
                "_source_r2_key": [col1_rk] * 3,
            }
        ),
        raw_r2_keys=[col1_rk],
        source_group="az_vr",
    )
    # 3. Default GeoJSON CRS repair reprojects EPSG:3857 raw GeoJSON.
    geo_rk = "raw/mn/wards_3857.geojson"
    raw_3857 = json.dumps(
        {
            "type": "FeatureCollection",
            "crs": {"type": "name", "properties": {"name": "EPSG:3857"}},
            "features": [
                {
                    "type": "Feature",
                    "properties": {"ward": "1"},
                    "geometry": {"type": "Point", "coordinates": [-10383882.0, 5617665.0]},
                }
            ],
        }
    ).encode("utf-8")
    objects[geo_rk] = raw_3857
    geo_art = _stage_fake_enclave(
        objects,
        src,
        family="geojson",
        filename="priv_gis_mn_3857.parquet",
        df=pd.DataFrame(
            {
                "source_r2_key": [geo_rk],
                "source_sha256": [_sha256_bytes(raw_3857)],
                "feature_index": [0],
                "feature_id": ["1"],
                "geometry_type": ["Point"],
                "lon_min": [-10383882.0],
                "lat_min": [5617665.0],
                "lon_max": [-10383882.0],
                "lat_max": [5617665.0],
                "centroid_lon": [-10383882.0],
                "centroid_lat": [5617665.0],
                "coords_valid": [False],
                "properties_json": ['{"ward": "1"}'],
                "geometry_json": ['{"type":"Point","coordinates":[-10383882.0,5617665.0]}'],
            }
        ),
        raw_r2_keys=[geo_rk],
        source_group="mn_wards",
    )
    client = _FakeR2Client(objects)
    out_stage = tmp_path / "prom_out"
    rep = promote_enclave(
        private_catalog={
            "schema_version": "eavs_silver_private_catalog.v1",
            "families": {
                "tabular": {"artifacts": [fl_art, col1_art]},
                "geojson": {"artifacts": [geo_art]},
            },
        },
        out_stage=out_stage,
        report_out=tmp_path / "rep.json",
        needs_reparse_out=tmp_path / "nr.json",
        promoted_private_keys_out=tmp_path / "pk.txt",
        client=client,  # type: ignore[arg-type]
        workers=1,
        repair_reparse=True,
        cvr_reparse_fn=_default_cvr_reparse_fn,
        geojson_reparse_fn=_default_geojson_reparse_fn,
    )
    prom_map = {p["enclave_r2_key"]: p for p in rep["promoted"]}
    assert fl_art["silver_r2_key"] in prom_map
    assert col1_art["silver_r2_key"] in prom_map
    assert geo_art["silver_r2_key"] in prom_map
    fl_out = out_stage / prom_map[fl_art["silver_r2_key"]]["ring0_r2_key"]
    assert pq.read_schema(fl_out).names[:19] == list(FL_DOS_PRECINCT_19_HEADERS)
    assert pq.read_metadata(fl_out).num_rows == 1
    fl_rec = json.loads(receipt_path_for(fl_out).read_text(encoding="utf-8"))
    assert fl_rec["conservation"]["banner_rows"] == 2
    assert fl_rec["conservation"]["header_rows"] == 1
    assert fl_rec["conservation"]["footer_rows"] == 1
    col1_out = out_stage / prom_map[col1_art["silver_r2_key"]]["ring0_r2_key"]
    assert pq.read_metadata(col1_out).num_rows == 2
    geo_out = out_stage / prom_map[geo_art["silver_r2_key"]]["ring0_r2_key"]
    gdf = pd.read_parquet(geo_out)
    assert bool(gdf["coords_valid"].all())
    assert -94.0 < float(gdf["lon_min"].iloc[0]) < -92.5


def test_normalize_r2_silver_and_enclave_main_group_closure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from r2_silver_intake.cli import normalize_r2_private_enclave as npe
    from r2_silver_intake.cli import normalize_r2_silver as nrs

    # 1. Partial cluster key in normalize_r2_silver.main fails closed.
    cat_pq = tmp_path / "sc.parquet"
    pd.DataFrame(
        [
            {
                "r2_key": "raw/grp/a.csv",
                "sha256": "a" * 64,
                "stored_bytes": 10,
                "source_group": "grp",
                "header_sig": "sig1",
                "route": "tabular",
                "vendor_hint": "",
                "license_class": "open_academic_civic",
                "quarantine_reason": "",
            },
            {
                "r2_key": "raw/grp/b.csv",
                "sha256": "b" * 64,
                "stored_bytes": 10,
                "source_group": "grp",
                "header_sig": "sig1",
                "route": "tabular",
                "vendor_hint": "",
                "license_class": "open_academic_civic",
                "quarantine_reason": "",
            },
        ]
    ).to_parquet(cat_pq, index=False)
    kf = tmp_path / "keys.txt"
    kf.write_text("raw/grp/a.csv\n", encoding="utf-8")
    monkeypatch.setattr(nrs, "load_r2_token", lambda env_file=None: "tok")
    with pytest.raises(ValueError, match="r2_keys_file_incomplete_cluster_group"):
        nrs.main(
            [
                "--schema-catalog",
                str(cat_pq),
                "--stage-dir",
                str(tmp_path / "st_s"),
                "--families",
                "tabular",
                "--r2-keys-file",
                str(kf),
            ]
        )

    # 2. --limit 1 in normalize_r2_private_enclave.main must NOT clip part closure check!
    enc_pq = tmp_path / "enc_sc.parquet"
    enc_rows = []
    for base, sg in (("raw/priv/arch1.zip", "p1"), ("raw/priv/arch2.zip", "p2")):
        for idx in range(2):
            enc_rows.append(
                {
                    "r2_key": f"{base}.part{idx:03d}",
                    "sha256": f"{idx}" * 64,
                    "stored_bytes": 1024,
                    "source_group": sg,
                    "route": "quarantine_pii_restricted",
                    "detected_format": "zip",
                    "license_class": "private_browser_or_terms_restricted",
                    "quarantine_reason": "",
                }
            )
    pd.DataFrame(enc_rows).to_parquet(enc_pq, index=False)
    ekf = tmp_path / "ekeys.txt"
    ekf.write_text("raw/priv/arch2.zip.part000\n", encoding="utf-8")
    with pytest.raises(ValueError, match="r2_keys_file_incomplete_part_group"):
        npe.main(
            [
                "--schema-catalog",
                str(enc_pq),
                "--stage-dir",
                str(tmp_path / "st_e"),
                "--limit",
                "1",
                "--r2-keys-file",
                str(ekf),
            ]
        )
