"""Offline Wave D regressions for member conservation, WGS84 geometry and JSON record grain."""

from __future__ import annotations

import bz2
import gzip
import io
import json
from pathlib import Path
import tarfile
import zipfile

import openpyxl
import pandas as pd
import pytest

from r2_silver_intake.cli.normalize_r2_archives import (
    _emit_gis_parquet,
    classify_catalog_row_kind,
    run_archive_normalization,
)
from r2_silver_intake.cli.normalize_r2_json_and_rescues import run_phase_a_json_structured
from r2_silver_intake.common import verify_parquet_receipt
from r2_silver_intake.intake.adapters.archive_unpacker import (
    convert_gis_to_geojson_silver,
    inspect_and_classify_zip,
    stream_census_cd_pl_zip_duckdb,
    unpack_json_zip,
    unpack_openelections_tar_bundle,
    unpack_tabular_zip,
)
from r2_silver_intake.intake.adapters.geojson import parse_geojson_features, validate_state_bbox
from r2_silver_intake.intake.adapters.json_structured import (
    parse_esri_json_to_geojson_df,
    parse_structured_json_table,
)


def _tar(path: Path, members: dict[str, bytes]) -> Path:
    with tarfile.open(path, "w:gz") as archive:
        for name, payload in members.items():
            member = tarfile.TarInfo(name)
            member.size = len(payload)
            archive.addfile(member, io.BytesIO(payload))
    return path


def _zip(path: Path, members: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, payload in members.items():
            archive.writestr(name, payload)
    return path


def _workbook() -> bytes:
    book = openpyxl.Workbook()
    book.active.title = "Results"
    book.active.append(["precinct", "office", "votes"])
    book.active.append(["007", "Mayor", "17"])
    buf = io.BytesIO()
    book.save(buf)
    return buf.getvalue()


def test_legiscan_excludes_people_and_metadata_before_counting(tmp_path: Path) -> None:
    path = tmp_path / "legiscan.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("NY/people/", "")
        archive.writestr("NY/people/p.json", '{"person":{"name":"ignored"}}')
        archive.writestr("NY\\PEOPLE\\p.json.gz", gzip.compress(b"{}"))
        archive.writestr("__MACOSX/NY/bill/b.json", "{}")
        archive.writestr("NY/harvest_summary_01.json", '{"count": 13}')
        for idx in range(5001):
            archive.writestr(f"NY/bill/{idx}.json", json.dumps({"bill": {"bill_id": idx}}))
        archive.writestr("NY/vote/last.json", '{"roll_call":{"roll_call_id":"009"}}')

    result = unpack_json_zip(path, source_r2_key=path.name)
    assert result["people_filtered_count"] == 2
    assert result["conservation"]["archive_members_total"] == 5002
    assert result["conservation"]["archive_members_ingested"] == 5002
    assert result["conservation"]["archive_members_skipped"] == 0
    assert result["bills_df"]["bill_id"].tolist() == [str(i) for i in range(5001)]
    assert result["rollcalls_df"]["roll_call_id"].tolist() == ["009"]
    assert result["other_df"].empty
    limited = unpack_json_zip(path, source_r2_key=path.name, max_members=2)
    assert limited["bills_df"]["bill_id"].tolist() == ["0", "1"]
    assert limited["conservation"]["archive_members_skipped"] == 5000
    assert limited["skipped_members"][-1]["reason"] == "max_members_limit"


def test_legiscan_public_names_are_scoped_to_bill_sponsors(tmp_path: Path) -> None:
    sponsor = {
        "people_id": 1,
        "first_name": "Jane",
        "middle_name": "A.",
        "last_name": "Legislator",
    }

    def bill(**extra) -> bytes:
        return json.dumps({"bill": {"bill_id": 1001, "sponsors": [{**sponsor, **extra}]}}).encode()

    blocked = {
        f"VA/bill/{n}.json": bill(**{field: "synthetic"})
        for n, field in enumerate(("ssn", "voter_id", "dob", "res_addr", "mailing_address"), 1002)
    }
    blocked.update(
        {
            "VA/bill/nested.json": bill(detail={"first_name": "private"}),
            "VA/bill/person.json": b'{"bill":{"person":{"last_name":"private"}}}',
            "VA/vote/person.json": b'{"roll_call":{"votes":[{"voter_id":"private"}]}}',
            "other.json": json.dumps({"records": [{"sponsors": [sponsor]}]}).encode(),
        }
    )
    path = _zip(tmp_path / "legiscan.zip", {"VA/bill/1001.json": bill(), **blocked})
    result = unpack_json_zip(path, source_r2_key="raw/legiscan/va.zip")
    assert result["bills_df"]["_source_member"].tolist() == ["VA/bill/1001.json"]
    assert json.loads(result["bills_df"].loc[0, "sponsors"]) == [sponsor]
    assert set(result["pii_blocked_members"]) == set(blocked)
    assert result["other_df"].empty and result["rollcalls_df"].empty


def test_json_limit_counts_empty_malformed_and_blocked_members(tmp_path: Path) -> None:
    invalid = [b"{}", b"{", b'{"ssn":"synthetic"}'] * 5
    path = _zip(
        tmp_path / "capped.zip",
        {
            "__MACOSX/junk.json": b"{}",
            "harvest_summary.json": b"{}",
            "VA/people/1.json": b"{}",
            **{f"bad{i}.json": raw for i, raw in enumerate(invalid)},
            **{f"good{i}.json": b'{"id":1}' for i in range(5)},
        },
    )
    result = unpack_json_zip(path, source_r2_key=path.name, max_members=10)
    assert result["tabular_df"].empty
    assert result["conservation"]["archive_members_examined"] == 10
    assert result["conservation"]["archive_members_total"] == 20
    assert result["conservation"]["archive_members_skipped"] == 20
    assert result["pii_blocked_members"] == ["bad2.json", "bad5.json", "bad8.json"]
    skipped = result["skipped_members"]
    assert [s["reason"] == "max_members_limit" for s in skipped] == [False] * 10 + [True] * 10


@pytest.mark.parametrize("inner_gzip", [False, True])
def test_json_zip_member_and_nested_expansion_limits(tmp_path: Path, inner_gzip: bool) -> None:
    raw = json.dumps({"id": "a" * 5000}).encode()
    data = gzip.compress(raw) if inner_gzip else raw
    path = _zip(tmp_path / "oversize.zip", {"a.json": data})
    with pytest.raises(ValueError, match="decompression_limit_exceeded"):
        unpack_json_zip(path, source_r2_key=path.name, max_member_bytes=1024)


@pytest.mark.parametrize("ext", ["pl", "cd18", "cd19"])
def test_census_selector_matches_typed_segment_outputs(tmp_path: Path, ext: str) -> None:
    geo = ["PLST", "AL", "040", "00", "00", "000", "00", "0000007", "0400000US01"]
    members = {f"algeo2020.{ext}": ("|".join(geo + ["0"] * (97 - len(geo))) + "\n").encode()}
    for i in range(1, 4):
        members[f"al{i:05d}2020.{ext}"] = f"PLST|AL|000|{i:02d}|0000007|{i}\n".encode()
    path = _zip(tmp_path / f"al2020.{ext}.zip", members)
    info = inspect_and_classify_zip(path, r2_key=path.name)
    assert info["kind"] == "census_cd_pl_zip"
    assert info["selected_members"] == list(members)
    result = stream_census_cd_pl_zip_duckdb(path, out_dir=tmp_path, source_r2_key=path.name)
    assert result["member_conservation_ok"]
    assert [item["member"] for item in result["outputs"]] == list(members)
    for item in result["outputs"]:
        df = pd.read_parquet(item["parquet_path"])
        assert df["LOGRECNO"].tolist() == ["0000007"]
        if item["is_geo"]:
            assert df.loc[0, "SUMLEV"] == "040"
            assert df.loc[0, "GEOID"] == "0400000US01"
        else:
            assert df.loc[0, "CIFSN"] == item["segment_id"][-2:]


def test_census_without_geography_is_still_recognized(tmp_path: Path) -> None:
    path = _zip(tmp_path / "segments.zip", {"al000012020.pl": b"PLST|AL|000|01|0000001|2\n"})
    assert inspect_and_classify_zip(path, r2_key=path.name)["kind"] == "census_cd_pl_zip"


@pytest.mark.parametrize("suffix,delimiter", [(".c", ","), (".cs", "\t"), (".", "|"), ("", ",")])
def test_tar_partial_names_keep_original_lineage(
    tmp_path: Path, suffix: str, delimiter: str
) -> None:
    name = "x" * (100 - len(suffix)) + suffix
    content = "precinct,office,votes\n\n" + "001,Mayor,10\n" * 5
    path = _tar(
        tmp_path / "ma_pd43_2026_precinct_csvs.tar.gz",
        {name: content.replace(",", delimiter).encode()},
    )
    result = unpack_openelections_tar_bundle(path, source_r2_key=path.name)
    assert result["members_ingested"] == 1
    assert result["tabular_df"]["precinct"].tolist() == ["001"] * 5
    assert set(result["tabular_df"]["_source_member"]) == {name}


def test_tar_ignores_documents_binary_and_inconsistent_lines(tmp_path: Path) -> None:
    csv = b"precinct,office,votes\n001,Mayor,10\n"
    path = _tar(
        tmp_path / "states.tar.gz",
        {
            "good.csv": csv,
            "README.md": csv,
            "LICENSE.txt": csv,
            "harvest_summary.json": b'{"count":2}',
            "ffmpeg": b"file 'data,1,a.mp4'\nfile 'data,2,b.mp4'\n",
            "h" * 100: b"<html>,foo,bar\n<body>,bar,baz\n",
            "p" * 100: b"%PDF-1.7,a,b\n001,Mayor,10\n",
            "z" * 100: b"\x89PNG\r\n\x1a\n" + csv,
            "m" * 100: b"|Column|Column|\n|---|---|\n|1|2|\n",
            "u" * 100: csv + b"002,Mayor\n",
            "b" * 100: b"ab,cd\n1,2\n",
        },
    )
    result = unpack_openelections_tar_bundle(path, source_r2_key=path.name)
    assert result["members_ingested"] == 1
    assert result["tabular_df"]["_source_member"].tolist() == ["good.csv"]


def test_tar_records_parse_failures_and_keeps_good_siblings(tmp_path: Path) -> None:
    csv = b"precinct,office,votes\n001,Mayor,10\n"
    corrupt = {
        "ragged.csv": csv + b"002,Mayor,2,extra,columns\n",
        "bad.xlsx": b"PK\x03\x04xl/workbook.xml",
        "missing.xlsx": _zip(tmp_path / "missing.zip", {"xl/workbook.xml": b""}).read_bytes(),
        "broken.xlsx": _zip(
            tmp_path / "broken.zip", {"xl/workbook.xml": b"", "[Content_Types].xml": b"bad"}
        ).read_bytes(),
        "bad.xls": b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1bad",
        "bad.parquet": b"PAR1broken",
        "bad.csv.gz": gzip.compress(csv)[:-6],
    }
    path = _tar(tmp_path / "mixed.tar.gz", {**corrupt, "good.csv": csv})
    result = unpack_openelections_tar_bundle(path, source_r2_key=path.name)
    assert result["members_ingested"] == 1
    assert result["tabular_df"]["_source_member"].tolist() == ["good.csv"]
    assert result["tabular_df"]["precinct"].tolist() == ["001"]
    assert not result["pii_blocked_members"]
    reasons = {s["member"]: s["reason"] for s in result["skipped_members"]}
    assert set(reasons) == set(corrupt)
    assert all(r.startswith("parse_error:") for r in reasons.values())


def test_tar_uses_signatures_for_shortened_names_and_mislabeled_text(tmp_path: Path) -> None:
    csv = "precinct,office,votes\n001,José Peña – Mayor,10\n".encode("cp1252")
    parquet = pd.DataFrame({"precinct": ["003"], "votes": [19]}).to_parquet(index=False)
    book = _workbook()
    members = {
        "a" * 98 + ".c": csv,
        "b" * 94 + ".csv.g": gzip.compress(csv),
        "c" * 94 + ".csv.b": bz2.compress(csv),
        "d" * 95 + ".parq": parquet,
        "e" * 96 + ".xls": book,
        "f" * 100: book,
        "data.xlsm": book,
        "misnamed.xlsx": csv,
    }
    path = _tar(tmp_path / "partial.tar.gz", members)
    result = unpack_openelections_tar_bundle(path, source_r2_key=path.name)
    df = result["tabular_df"]
    assert df["_source_member"].tolist() == list(members)
    assert df["precinct"].tolist() == ["001"] * 3 + ["003"] + ["007"] * 3 + ["001"]
    assert df.loc[df["precinct"] == "001", "office"].tolist() == ["José Peña – Mayor"] * 4


def test_tar_ignored_documents_charge_only_the_stream_budget(tmp_path: Path) -> None:
    csv = b"precinct,office,votes\n001,Mayor,10\n"
    docs = {"notes.pdf": b"x" * 256, "p" * 100: b"%PDF" + b"x" * 256}
    path = _tar(tmp_path / "budget.tar.gz", {**docs, "good.csv": csv})
    cap = sum(map(len, docs.values())) + len(csv)
    result = unpack_openelections_tar_bundle(
        path, source_r2_key=path.name, max_member_bytes=len(csv), max_total_bytes=cap
    )
    assert result["tabular_df"]["precinct"].tolist() == ["001"]
    for member_limit, total_limit in ((len(csv) - 1, cap), (len(csv), cap - 1)):
        with pytest.raises(ValueError, match="decompression_limit_exceeded"):
            unpack_openelections_tar_bundle(
                path,
                source_r2_key=path.name,
                max_member_bytes=member_limit,
                max_total_bytes=total_limit,
            )


def test_failed_tar_parse_still_charges_inner_expansion(tmp_path: Path) -> None:
    raw = b"precinct,office,votes\n" + b"001,Mayor,10\n" * 100 + b"002,Mayor,2,extra,columns\n"
    path = _tar(
        tmp_path / "budget.tar.gz",
        {"bad.csv.gz": gzip.compress(raw), "next.csv": b"county,votes\nAda,7\n"},
    )
    with pytest.raises(ValueError, match="decompression_limit_exceeded"):
        unpack_openelections_tar_bundle(path, source_r2_key=path.name, max_total_bytes=len(raw))


@pytest.mark.parametrize("kind", ["tar", "zip"])
def test_parquet_checks_parent_keys_and_removes_audit_fields(tmp_path: Path, kind: str) -> None:
    good = pd.DataFrame(
        {
            "precinct": ["007"],
            "created_user": ["private"],
            "info": [{"code": "AA", "editor": "private"}],
        }
    )
    private = pd.DataFrame({"detail": [{"voter_id": {"code": "synthetic"}}]})
    dotted = pd.DataFrame({"detail": [{"voter.id": "synthetic"}]})
    members = {
        "good.parquet": good.to_parquet(index=False),
        "private.parquet": private.to_parquet(index=False),
        "dotted.parquet": dotted.to_parquet(index=False),
    }
    if kind == "tar":
        path = _tar(tmp_path / "tables.tar.gz", members)
        result = unpack_openelections_tar_bundle(path, source_r2_key=path.name)
    else:
        path = _zip(tmp_path / "tables.zip", members)
        result = unpack_tabular_zip(path, source_r2_key=path.name)
    assert result["pii_blocked_members"] == ["private.parquet", "dotted.parquet"]
    df = result["tabular_df"]
    assert df["_source_member"].tolist() == ["good.parquet"]
    assert df["precinct"].tolist() == ["007"]
    assert "created_user" not in df
    assert json.loads(df.loc[0, "info"]) == {"code": "AA"}


def test_embedded_workbook_and_parquet_keep_codes_and_block_private_rows(tmp_path: Path) -> None:
    good = pd.DataFrame({"precinct": ["003"], "office": ["Judge"], "votes": [7]})
    files = {
        "data/part.parquet": good.to_parquet(index=False),
        "data/wb.xlsx": _workbook(),
        "private.parquet": good.assign(ssn="synthetic").to_parquet(index=False),
        "ballots.parquet": good.assign(cvr_number=1).to_parquet(index=False),
    }
    path = _tar(tmp_path / "tarrant_cvr_2026_repo.tar.gz", files)
    result = unpack_openelections_tar_bundle(path, source_r2_key=path.name)
    assert result["members_ingested"] == 2
    assert result["tabular_df"]["precinct"].tolist() == ["003", "007"]
    assert set(result["pii_blocked_members"]) == {"private.parquet"}
    assert any("cvr" in s["reason"] for s in result["skipped_members"])
    assert classify_catalog_row_kind({"r2_key": path.name, "route": "unmapped"}) == "tar"
    assert classify_catalog_row_kind({"r2_key": path.name, "route": "tar_bundle"}) is None


def test_zip_and_tar_reject_traversal_and_nested_workbook_bombs(tmp_path: Path) -> None:
    evil = {"../evil.csv": b"a,b,c\n1,2,3\n"}
    with pytest.raises(ValueError, match="Unsafe archive member path"):
        unpack_openelections_tar_bundle(_tar(tmp_path / "evil.tar", evil), source_r2_key="evil")
    with pytest.raises(ValueError, match="Unsafe archive member path"):
        unpack_tabular_zip(_zip(tmp_path / "evil.zip", evil), source_r2_key="evil")
    path = _tar(tmp_path / "book.tar.gz", {"book.xlsx": _workbook()})
    with pytest.raises(ValueError, match="decompression_limit_exceeded"):
        unpack_openelections_tar_bundle(path, source_r2_key="book", max_total_bytes=6000)


def _feature(coords: list[float]) -> dict:
    return {
        "type": "Feature",
        "properties": {"COUNTYFP20": "083", "GEOID": "01083"},
        "geometry": {"type": "Point", "coordinates": coords},
    }


@pytest.mark.parametrize("parse", [parse_geojson_features, parse_esri_json_to_geojson_df])
def test_crs_precedence_wgs84_passthrough_and_coordinate_guards(parse) -> None:
    dc = [-77.0369123456789, 38.9072123456789, 14.25]
    features = [_feature([417498, 40648]), _feature(dc)]
    features[1]["geometry"]["spatialReference"] = {"wkid": 4326}
    fc = {"type": "FeatureCollection", "crs": "EPSG:2264", "features": features}
    df = parse(fc, source_r2_key="raw/nc/precincts.json")
    assert df["coords_valid"].tolist() == [True, True]
    assert df.loc[0, "lon_min"] == pytest.approx(-84.2070027, abs=1e-5)
    assert df.loc[0, "lat_min"] == pytest.approx(33.7476238, abs=1e-5)
    assert json.loads(df.loc[1, "geometry_json"])["coordinates"] == dc
    assert json.loads(df.loc[0, "properties_json"]) == features[0]["properties"]

    fc = {
        "type": "FeatureCollection",
        "features": [
            _feature([417498, 40648]),
            _feature([106.506, 5.084]),
            _feature([-77.0369, 38.9072]),
        ],
    }
    df = parse(fc, source_r2_key="raw/nm/points.json")
    assert df["coords_valid"].tolist() == [False, True, True]
    assert json.loads(df.loc[0, "geometry_json"])["coordinates"] == [417498, 40648]
    assert validate_state_bbox(df)["reason"] == "out_of_us_bbox"


@pytest.mark.parametrize("ext", ["geojson", "kml"])
def test_one_out_of_us_typo_stays_visible_without_failing_wgs84(tmp_path: Path, ext: str) -> None:
    points = [[-104.99, 39.74]] * 9 + [[104.99, 39.74]]
    path = tmp_path / f"points.{ext}"
    if ext == "geojson":
        payload = json.dumps(
            {"type": "FeatureCollection", "features": [_feature(p) for p in points]}
        )
    else:
        placemarks = "".join(
            f"<Placemark><Point><coordinates>{x},{y}</coordinates></Point></Placemark>"
            for x, y in points
        )
        payload = (
            f'<kml xmlns="http://www.opengis.net/kml/2.2"><Document>{placemarks}</Document></kml>'
        )
    path.write_text(payload, encoding="utf-8")
    df = convert_gis_to_geojson_silver(path, source_r2_key="raw/co/" + path.name)
    assert len(df) == 10 and df["coords_valid"].all()
    check = validate_state_bbox(df, state_abbr="CO")
    assert check["valid"] and check["out_of_us_rows"] == 1
    assert check["sample_out_of_us"][0]["lon_min"] == pytest.approx(104.99)
    assert not validate_state_bbox(df.tail(4), state_abbr="CO")["valid"]


@pytest.mark.parametrize(
    "declaration", [{"spatialReference": {"wkid": 2264}}, {"crs": "EPSG:2264"}]
)
def test_socrata_geometry_overrides_row_crs_and_ignores_list_sidecar(
    tmp_path: Path, declaration: dict
) -> None:
    point = {"type": "Point", "coordinates": [417498, 40648]}
    rows = [
        {"id": "1", "the_geom": {**point, **declaration}, "crs": "EPSG:4326"},
        {"id": "2", "the_geom": point},
    ]
    path = tmp_path / "sites.json"
    path.write_text(json.dumps(rows), encoding="utf-8")
    path.with_suffix(".prj").write_bytes(b"EPSG:2264")
    for df in (
        parse_esri_json_to_geojson_df(rows, source_r2_key=path.name),
        convert_gis_to_geojson_silver(path, source_r2_key=path.name),
    ):
        assert df["coords_valid"].tolist() == [True, False]
        assert df.loc[0, "centroid_lon"] == pytest.approx(-84.2070027, abs=1e-5)
        assert json.loads(df.loc[1, "geometry_json"]) == point


def test_prj_wkt_sidecar_is_bounded_and_scoped_to_same_stem(tmp_path: Path) -> None:
    fc = {"type": "FeatureCollection", "features": [_feature([417498, 40648])]}
    path = tmp_path / "precincts.geojson"
    path.write_text(json.dumps(fc), encoding="utf-8")
    wkt = (
        'PROJCS["NAD83 / North Carolina (ftUS)",GEOGCS["NAD83",DATUM["North_American_Datum_1983",'
        'SPHEROID["GRS 1980",6378137,298.257222101]],PRIMEM["Greenwich",0],'
        'UNIT["degree",0.0174532925199433]],PROJECTION["Lambert_Conformal_Conic_2SP"],'
        'PARAMETER["latitude_of_origin",33.75],PARAMETER["central_meridian",-79],'
        'PARAMETER["standard_parallel_1",36.1666666666667],'
        'PARAMETER["standard_parallel_2",34.3333333333333],'
        'PARAMETER["false_easting",2000000.00261667],PARAMETER["false_northing",0],'
        'UNIT["US survey foot",0.304800609601219],AUTHORITY["EPSG","2264"]]'
    )
    path.with_suffix(".prj").write_bytes(wkt.replace(" / ", " – ").encode("cp1252"))
    df = convert_gis_to_geojson_silver(path, source_r2_key=path.name)
    assert df.loc[0, "lon_min"] == pytest.approx(-84.2070027, abs=1e-5)
    assert df.loc[0, "coords_valid"]
    path.with_suffix(".prj").write_bytes(gzip.compress(b"x" * 65537))
    with pytest.raises(ValueError, match="prj"):
        convert_gis_to_geojson_silver(path, source_r2_key=path.name)
    path.with_suffix(".prj").write_bytes(b"x" * 65537)
    with pytest.raises(ValueError, match="prj"):
        convert_gis_to_geojson_silver(path, source_r2_key=path.name)


def test_truncated_arcgis_survives_zip_concat_and_receipt(tmp_path: Path) -> None:
    esri = {
        "spatialReference": {"wkid": 4326, "latestWkid": 6428},
        "features": [
            {
                "attributes": {"GEOID": "01083", "COUNTYFP20": "083"},
                "geometry": {"x": 3143422.53689316, "y": 1694827.343775924},
            }
        ],
        "exceededTransferLimit": True,
    }
    normal = {"type": "FeatureCollection", "features": [_feature([-77.0369, 38.9072])]}
    path = _zip(
        tmp_path / "gis.zip",
        {"esri.json": json.dumps(esri).encode(), "dc.geojson": json.dumps(normal).encode()},
    )
    df = unpack_json_zip(path, source_r2_key="raw/gis.zip")["geojson_df"]
    assert len(df) == 2
    assert df.loc[0, "centroid_lon"] == pytest.approx(-104.99, abs=1e-5)
    assert df.loc[0, "centroid_lat"] == pytest.approx(39.74, abs=1e-5)
    assert json.loads(df.loc[0, "properties_json"])["COUNTYFP20"] == "083"
    assert df.attrs["truncated_upstream"] is True
    assert df.attrs["source_gaps"][0]["observed_count"] == 1
    _emit_gis_parquet(
        df,
        stage_dir=tmp_path,
        slug="test",
        r2_key="raw/gis.zip",
        sha256="a" * 64,
        source_group="gis",
        client=None,
        upload=False,
        keep_local=True,
        bucket="test",
    )
    receipt = verify_parquet_receipt(next(tmp_path.rglob("*.parquet")))
    assert receipt["extra_meta"]["truncated_upstream"] is True
    assert receipt["extra_meta"]["exceeded_transfer_limit"] is True
    assert receipt["extra_meta"]["source_gaps"][0]["observed_status"] == "incomplete_acquisition"


@pytest.mark.parametrize(
    "parse", [parse_geojson_features, parse_esri_json_to_geojson_df, parse_structured_json_table]
)
def test_truncated_empty_feed_still_reports_gap(parse) -> None:
    fc = {"type": "FeatureCollection", "features": [], "exceededTransferLimit": True}
    df = parse(fc, source_r2_key="raw/empty.json")
    assert df.empty
    assert df.attrs["truncated_upstream"] is True
    assert df.attrs["source_gaps"][0]["observed_count"] == 0


@pytest.mark.parametrize("key", ["results", "items", "records", "history", "data", "features"])
def test_largest_named_record_list_beats_small_metadata(key: str) -> None:
    rows = [{"id": str(i).zfill(4), "value": i} for i in range(300)]
    payload = {"referencedYears": [{"year": 2020}], "results": [{"meta": "a"}], key: rows}
    df = parse_structured_json_table(payload, source_r2_key="raw/test.json")
    assert df["id"].tolist() == [r["id"] for r in rows]
    assert "referenced_years" not in df.columns


def test_nested_tables_beat_competing_wrappers_and_zip_blobs(tmp_path: Path) -> None:
    bea = {
        "BEAAPI": {
            "Results": {
                "Data": [{"id": "meta"}],
                "ParamValue": [{"Key": str(i)} for i in range(105)],
            }
        }
    }
    fvap = {
        "results": [{"meta": 1}],
        "referencedYears": [{"year": i} for i in range(34)],
        "reportsData": {"data": [{"id": str(i)} for i in range(332)]},
    }
    assert len(parse_structured_json_table(bea, source_r2_key="bea.json")) == 105
    assert len(parse_structured_json_table(fvap, source_r2_key="fvap.json")) == 332
    path = _zip(tmp_path / "catalog.zip", {"catalog.json": json.dumps(fvap).encode()})
    df = unpack_json_zip(path, source_r2_key=path.name)["tabular_df"]
    assert df["id"].tolist() == [str(i) for i in range(332)]
    assert df["_source_member"].unique().tolist() == ["catalog.json"]


def test_scalar_config_and_real_empty_results_stay_distinct() -> None:
    config = {"version": "1.0", "name": "appConfig", "flags": {"a": True}}
    df = parse_structured_json_table(config, source_r2_key="appConfig.json")
    assert len(df) == 1 and df.loc[0, "version"] == "1.0"
    assert json.loads(df.loc[0, "flags"]) == {"a": True}
    for key in ("referencedYears", "metadata"):
        empty = {"results": [], key: [{"year": 2024}]}
        assert parse_structured_json_table(empty, source_r2_key="raw/query.json").empty


@pytest.mark.parametrize("gap", [None, {}])
def test_sparse_wrapper_still_beats_two_metadata_rows(gap) -> None:
    rows = [{"county": str(i)} for i in range(500)]
    payload = {"items": [{"year": 2022}, {"year": 2024}], "results": [gap, *rows]}
    df = parse_structured_json_table(payload, source_r2_key="raw/query.json")
    assert df["county"].tolist() == [row["county"] for row in rows]


@pytest.mark.parametrize("nested", [False, True])
def test_empty_named_table_does_not_hide_state_partitions(nested: bool) -> None:
    states = {"NC": [{}, {"county": "Wake"}], "VA": [None, {"county": "Fairfax"}]}
    siblings = (
        {"states": {st: {"results": rows} for st, rows in states.items()}} if nested else states
    )
    df = parse_structured_json_table({"results": [], **siblings}, source_r2_key="raw/query.json")
    assert df["county"].tolist() == ["Wake", "Fairfax"]
    assert df["partition_key"].tolist() == ["NC", "VA"]


def test_empty_named_table_allows_unnamed_lists_and_maps() -> None:
    states = {"NC": {"county": "Wake"}, "VA": {"county": "Fairfax"}}
    for siblings in (states, {"filingRows": list(states.values())}):
        df = parse_structured_json_table({"results": [], **siblings}, source_r2_key="query.json")
        assert df["county"].tolist() == ["Wake", "Fairfax"]
        if siblings == states:
            assert df["record_key"].tolist() == list(states)


def test_phase_a_classifies_then_scrubs_wrapped_polling_places(tmp_path: Path) -> None:
    record = {
        "location": "Library",
        "street_address": "1 Public Plaza",
        "phone": "office",
        "email": "clerk@example.org",
        "created_user": "private_account",
        "user_ip": "192.0.2.1",
        "detail": {"editor": "private_editor", "created_user": "private_account", "floor": 2},
    }
    raw = json.dumps({"results": [record]}).encode()
    key = "raw/core-and-tier-a/sites.json"
    (tmp_path / "sites.json").write_bytes(raw)
    first = parse_structured_json_table(raw, source_r2_key=key, source_group="polling_places")
    assert {"street_address", "created_user", "user_ip"} <= set(first)
    row = {
        "r2_key": key,
        "source_group": "polling_places",
        "stored_bytes": len(raw),
        "route": "json_tabular",
        "license_class": "open_academic_civic",
    }
    report = run_phase_a_json_structured(
        [row],
        client=None,
        stage_dir=tmp_path / "stage",
        eavs_data_dir=tmp_path,
        max_bytes=1024,
        upload=False,
        keep_local=True,
        resume=False,
        extra_quarantine={},
    )
    assert report["processed_tabular_files"] == 1, report
    [path] = (tmp_path / "stage/silver/v1/tabular").glob("*.parquet")
    df = pd.read_parquet(path)
    assert set(verify_parquet_receipt(path)["extra_meta"]["pii_dropped_cols"]) == {
        "created_user",
        "user_ip",
    }
    assert {"created_user", "user_ip"}.isdisjoint(df)
    assert json.loads(df.loc[0, "detail"]) == {"floor": 2}
    assert {record[k] for k in ("street_address", "email", "phone")} <= set(df.iloc[0])
    with pytest.raises(ValueError, match="PII|pii"):
        parse_structured_json_table(raw, source_r2_key=key)


@pytest.mark.parametrize("field", ["ssn", "voter_name", "dob"])
@pytest.mark.parametrize("jsonl", [False, True])
def test_flat_json_rejects_personal_fields(field: str, jsonl: bool) -> None:
    rows = [{"county": "Ada"}, {"county": "Wake", field: "synthetic"}]
    raw = "\n".join(map(json.dumps, rows)).encode() if jsonl else rows
    with pytest.raises(ValueError, match=field):
        parse_structured_json_table(
            raw, source_r2_key="raw/test.jsonl" if jsonl else "raw/test.json"
        )


def test_nested_only_audit_key_cannot_escape_in_a_serialized_cell() -> None:
    record = {"id": "007", "item": {"unit": 5, "editor": "private_editor"}}
    df = parse_structured_json_table([record], source_r2_key="raw/file.json")
    assert json.loads(df.loc[0, "item"]) == {"unit": 5}
    record["item"]["ssn"] = "synthetic"
    with pytest.raises(ValueError, match="ssn"):
        parse_structured_json_table([record], source_r2_key="raw/file.json", drop_cols=["editor"])


@pytest.mark.parametrize("field", ["voter_name", "dob", "ssn"])
def test_recursive_pii_refuses_late_keys_in_exploded_and_archived_rows(
    field: str, tmp_path: Path
) -> None:
    rows = [{"id": i} for i in range(60)]
    rows[45]["detail"] = {field: "synthetic"}
    payload = {"results": rows}
    with pytest.raises(ValueError, match="PII|pii"):
        parse_structured_json_table(payload, source_r2_key="raw/test.json")
    path = _zip(tmp_path / "records.zip", {"records.json": json.dumps(payload).encode()})
    result = unpack_json_zip(path, source_r2_key=path.name)
    assert result["tabular_df"].empty
    assert result["pii_blocked_members"] == ["records.json"]


def test_zip_dispatch_excludes_docs_and_ffmpeg_lists(tmp_path: Path) -> None:
    csv = b"precinct,office,votes\n007,Clerk,42\n"
    files = b"file 'video,one,1.mov'\nfile 'video,two,2.mov'\n"
    path = _zip(
        tmp_path / "records.zip",
        {
            "data.csv": csv,
            "README.md": csv,
            "LICENSE.txt": csv,
            "harvest_summary.json": b'{"count":99}',
            "paths.txt": files,
            "clips.csv": files,
            "part.parquet": pd.DataFrame(
                {"precinct": ["003"], "office": ["Judge"], "votes": [2]}
            ).to_parquet(index=False),
            "workbook.xlsx": _workbook(),
        },
    )
    result = unpack_tabular_zip(path, source_r2_key=path.name)
    assert result["tabular_df"]["precinct"].tolist() == ["007", "003", "007"]
    assert result["conservation"]["archive_members_ingested"] == 3
    assert unpack_json_zip(path, source_r2_key=path.name)["tabular_df"].empty


def test_nested_xlsx_cannot_escape_or_bypass_archive_budget(tmp_path: Path) -> None:
    book = io.BytesIO()
    with zipfile.ZipFile(book, "w") as zf:
        zf.writestr("../invalid.xml", "<sheet/>")
    path = _tar(tmp_path / "evil.tar.gz", {"book.xlsx": book.getvalue()})
    with pytest.raises(ValueError, match="Unsafe archive member path"):
        unpack_openelections_tar_bundle(path, source_r2_key=path.name)

    member = gzip.compress(json.dumps({"note": "a" * 700}).encode())
    path = _zip(tmp_path / "nested.zip", {"a.json.gz": member, "b.json.gz": member})
    with pytest.raises(ValueError, match="decompression_limit_exceeded"):
        unpack_json_zip(path, source_r2_key=path.name, max_total_bytes=1024)


def _archive_report(path: Path) -> dict:
    stage = path.parent / "stage"
    row = {
        "r2_key": f"raw/core-and-tier-a/{path.name}",
        "stored_bytes": path.stat().st_size,
        "source_group": "fixture",
        "source_trust": "official_or_primary",
        "license_class": "open_academic_civic",
        "route": "unmapped",
    }
    return run_archive_normalization(
        [row],
        client=None,
        stage_dir=stage,
        eavs_data_dir=path.parent,
        min_free_gib=0.1,
    )


def _run_local_archive(path: Path) -> tuple[pd.DataFrame, dict]:
    report = _archive_report(path)
    stage = path.parent / "stage"
    assert report["summary"]["total_silver_parquets"] == 1, report
    [parquet] = (stage / "silver/v1/tabular").glob("*.parquet")
    return pd.read_parquet(parquet), verify_parquet_receipt(parquet)["extra_meta"]


@pytest.mark.parametrize(
    "name,reason", [("notes.pdf", "empty_tar"), ("results.csv", "pii_col_gate")]
)
def test_empty_tar_report_preserves_counts_and_refusals(
    tmp_path: Path, name: str, reason: str
) -> None:
    path = _tar(tmp_path / "county.tar.gz", {name: b"precinct,ssn,votes\n001,synthetic,7\n"})
    report = _archive_report(path)
    assert report["summary"]["total_silver_parquets"] == 0
    [skip] = report["skipped_sample"]
    assert skip["kind"] == "tar" and skip["reason"] == reason
    assert skip["archive_members_ingested"] == 0
    assert skip["archive_members_skipped"] == 1


def test_unmapped_tar_reaches_silver_receipt_once(tmp_path: Path) -> None:
    path = _tar(
        tmp_path / "ma_pd43_2026_precinct_csvs.tar.gz",
        {
            "p" * 98 + ".c": b"precinct,office,votes\n001,Mayor,2\n",
            "wb.xlsx": _workbook(),
            "README.md": b"# results",
        },
    )
    df, meta = _run_local_archive(path)
    assert df["precinct"].tolist() == ["001", "007"]
    assert df["_source_sheet"].iloc[1] == "Results"
    assert meta["archive_members_ingested"] == 2
    assert meta["archive_members_skipped"] == 1


def test_arcgis_attribute_only_transfer_warning_on_tabular_receipt(tmp_path: Path) -> None:
    payload = {
        "features": [{"attributes": {"GEOID": "01083", "COUNTYFP20": "083"}}],
        "exceededTransferLimit": True,
    }
    path = _zip(tmp_path / "query.zip", {"query.json": json.dumps(payload).encode()})
    df, meta = _run_local_archive(path)
    assert df.loc[0, "geoid"] == "01083"
    assert meta["truncated_upstream"] is True
    assert meta["source_gaps"][0]["observed_count"] == 1


def test_inline_wgs84_wins_over_matching_prj_and_preserves_coordinates(tmp_path: Path) -> None:
    coords = [-77.0369123456789, 38.9072123456789]
    payload = {
        "type": "FeatureCollection",
        "crs": {"type": "name", "properties": {"name": "urn:ogc:def:crs:EPSG::4326"}},
        "features": [_feature(coords)],
    }
    path = _zip(
        tmp_path / "dc.zip", {"dc.geojson": json.dumps(payload).encode(), "dc.prj": b"EPSG:2264"}
    )
    df = unpack_json_zip(path, source_r2_key=path.name)["geojson_df"]
    assert df.loc[0, "coords_valid"]
    assert json.loads(df.loc[0, "geometry_json"])["coordinates"] == coords


def test_consistent_record_keys_beat_larger_unrelated_metadata_list() -> None:
    payload = {
        "items": [{"year": 2020}, {"link": "url"}, {"version": "1"}],
        "results": [{"bill_id": "001"}, {"bill_id": "002", "title": "Act"}],
    }
    df = parse_structured_json_table(payload, source_r2_key="bills.json")
    assert df["bill_id"].tolist() == ["001", "002"]


def test_singleton_metadata_does_not_replace_a_real_table_with_nested_keys() -> None:
    payload = {
        "results": [{"info": [{"code": i} for i in range(3)]}],
        "records": [{"id": "a"}, {"id": "b"}],
    }
    df = parse_structured_json_table(payload, source_r2_key="catalog.json")
    assert df["id"].tolist() == ["a", "b"]


@pytest.mark.parametrize("name", ["many.csv", "many.csv.gz", "many.xlsx"])
def test_tabular_zip_refuses_expansion_before_parsing(tmp_path: Path, name: str) -> None:
    csv = b"precinct,office,votes\n" + b"001,Mayor,9\n" * 1500
    member = (
        _workbook()
        if name.endswith(".xlsx")
        else gzip.compress(csv)
        if name.endswith(".gz")
        else csv
    )
    path = _zip(tmp_path / "large.zip", {name: member})
    with pytest.raises(ValueError, match="decompression_limit_exceeded"):
        unpack_tabular_zip(path, source_r2_key=path.name, max_member_bytes=6000)


def test_sparse_json_is_refused_before_materializing_the_rectangular_table() -> None:
    rows = [{"id": i, f"extra_{i}": "value"} for i in range(4000)]
    with pytest.raises(ValueError, match="cell_limit"):
        parse_structured_json_table({"results": rows}, source_r2_key="raw/results.json")


def test_private_enclave_json_retains_pii_and_audit_keys_while_public_default_refuses() -> None:
    payload = {
        "results": [
            {
                "flng_ent_first_name": "Alex",
                "voter_id": "V123",
                "meta": {"editor": "clerk_user", "note": "keep"},
            }
        ]
    }
    key = "raw/ny/ny_socrata_contributions.json"
    with pytest.raises(ValueError, match="PII policy"):
        parse_structured_json_table(payload, source_r2_key=key)
    enclave_df = parse_structured_json_table(payload, source_r2_key=key, enforce_pii_gate=False)
    assert enclave_df.loc[0, "flng_ent_first_name"] == "Alex"
    assert enclave_df.loc[0, "voter_id"] == "V123"
    assert json.loads(enclave_df.loc[0, "meta"])["editor"] == "clerk_user"
