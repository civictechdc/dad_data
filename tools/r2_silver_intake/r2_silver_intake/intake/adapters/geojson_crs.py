"""Resolve declared GeoJSON, Esri and layer CRS and validate geometries in bounded DuckDB.
Keep missing declarations distinct from explicit WGS84 when inheriting collection metadata.
"""

from __future__ import annotations

from collections.abc import Sequence
import json
import math
from pathlib import Path
import re
from typing import Any

import pandas as pd
import pyarrow as pa

from r2_silver_intake.compression_utils import is_bz2_bytes, is_gzip_bytes
from r2_silver_intake.io_utils import decode_text_bytes, open_bounded_duckdb

_WGS84_CODES: frozenset[tuple[str, str]] = frozenset(
    {
        ("EPSG", "4326"),
        ("OGC", "CRS84"),
        ("CRS", "84"),
    }
)
_LEGACY_WEB_MERCATOR_WKIDS: frozenset[int] = frozenset({3857, 102100, 102113, 900913})
_URN_CRS_RE = re.compile(
    r"(?:urn:ogc:def:crs:)?([A-Za-z]+):(?:[0-9.]*:)?(\d+|CRS84)",
    re.IGNORECASE,
)


def _sql_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def normalize_crs_string(raw: Any) -> str:
    """Normalize an authority/URN/WKID CRS identifier; return ``''`` for WGS84."""
    if raw is None:
        return ""
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        wkid = int(raw)
        if wkid == 4326:
            return ""
        if wkid in _LEGACY_WEB_MERCATOR_WKIDS:
            return "EPSG:3857"
        return f"EPSG:{wkid}"
    text = str(raw).strip()
    if not text:
        return ""
    if text.isdigit():
        return normalize_crs_string(int(text))
    uri = re.fullmatch(r"https?://www[.]opengis[.]net/def/crs/EPSG/[^/]+/(\d+)", text, re.I)
    if uri:
        return normalize_crs_string(uri[1])
    m = _URN_CRS_RE.fullmatch(text)
    if m:
        auth = m.group(1).upper()
        code = m.group(2).upper()
        if (auth, code) in _WGS84_CODES:
            return ""
        if auth in ("EPSG", "ESRI") and code.isdigit():
            wkid = int(code)
            if wkid in _LEGACY_WEB_MERCATOR_WKIDS:
                return "EPSG:3857"
            return f"{auth}:{wkid}"
        return f"{auth}:{code}"
    if "Web_Mercator" in text or "Pseudo_Mercator" in text:
        return "EPSG:3857"
    if 'AUTHORITY["EPSG","4326"]' in text and "PROJCS[" not in text and "PROJCRS[" not in text:
        return ""
    low = text.lower()
    if "+proj=longlat" in low and "+datum=wgs84" in low:
        return ""
    return text


def extract_source_crs_from_meta(layer_meta: dict[str, Any]) -> str:
    """Resolve source CRS string from DuckDB ``ST_Read_Meta`` layer; ``''`` when WGS84."""
    gfields = layer_meta.get("geometry_fields") or []
    if not gfields or not isinstance(gfields[0], dict):
        return ""
    crs = gfields[0].get("crs")
    if not isinstance(crs, dict):
        return ""
    auth_name = str(crs.get("auth_name") or "").strip()
    auth_code = str(crs.get("auth_code") or "").strip()
    if auth_name and auth_code:
        if (auth_name.upper(), auth_code.upper()) in _WGS84_CODES:
            return ""
        return normalize_crs_string(f"{auth_name}:{auth_code}")
    proj4 = str(crs.get("proj4") or "").strip()
    if proj4:
        return normalize_crs_string(proj4)
    wkt = str(crs.get("wkt") or "").strip()
    if wkt:
        return normalize_crs_string(wkt)
    return ""


def _declared_crs(obj: dict[str, Any]) -> str | None:
    sr = obj.get("spatialReference")
    if isinstance(sr, dict):
        for key in ("latestWkid", "wkid"):
            code = str(sr.get(key) or "").strip()
            if code.isdigit():
                return normalize_crs_string(code)
        for key in ("wkt", "wkt2", "name"):
            if sr.get(key):
                return normalize_crs_string(sr[key])
    crs = obj.get("crs")
    if isinstance(crs, dict):
        props = crs.get("properties") or crs
        if isinstance(props, dict):
            crs = props.get("name") or props.get("code") or props.get("wkt")
    if isinstance(crs, (str, int)) and crs:
        return normalize_crs_string(crs)
    return None


def extract_geojson_crs(obj: dict[str, Any]) -> str:
    """Return a DuckDB CRS string, or the identity transform for WGS84/unspecified."""
    return (_declared_crs(obj) or "") if isinstance(obj, dict) else ""


MAX_PRJ_BYTES = 64 * 1024


def with_prj(obj: dict[str, Any], raw: bytes) -> dict[str, Any]:
    """Use only a caller-matched sidecar. An inline CRS, including WGS84, takes precedence."""
    if len(raw) > MAX_PRJ_BYTES:
        raise ValueError("prj_size_exceeds_limit")
    if _declared_crs(obj) is not None:
        return obj
    # A .prj is plain text. Avoid the decoder's automatic, much larger archive budget.
    if is_gzip_bytes(raw) or is_bz2_bytes(raw):
        raise ValueError("compressed_prj_not_supported")
    wkt = decode_text_bytes(raw).strip()
    return {**obj, "crs": wkt} if wkt else obj


def with_local_prj(obj: dict[str, Any] | list[Any], path: Path) -> dict[str, Any] | list[Any]:
    if not isinstance(obj, dict) or _declared_crs(obj) is not None:
        return obj
    if path.suffix.lower() == ".gz":
        path = path.with_suffix("")
    sidecar = path.with_suffix(".prj")
    if not sidecar.is_file() or sidecar.is_symlink():
        return obj
    with sidecar.open("rb") as stream:
        return with_prj(obj, stream.read(MAX_PRJ_BYTES + 1))


def validate_and_repair_geojson_geometries_duckdb(
    geometries: Sequence[dict[str, Any]],
    *,
    source_crs: str = "",
    repair_invalid: bool = True,
    memory_limit: str = "1GB",
    threads: int = 2,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Reproject (if needed), validate, and repair GeoJSON geometries via DuckDB Spatial.

    Uses ``SET geometry_always_xy = true``, optional ``ST_Transform(..., 'EPSG:4326', true)``,
    ``ST_IsValid``, and ``ST_MakeValid`` in one vectorized in-memory DuckDB query (zero Shapely
    dependency). Valid non-empty geometries are returned unchanged; invalid geometries are
    repaired via ``ST_MakeValid`` and kept iff the repaired geometry is non-empty and valid.
    Unrepairable non-empty inputs return ``{}`` and increment ``unrepairable_count``.
    """
    norm_crs = normalize_crs_string(source_crs)
    if not geometries:
        return [], {"repaired_count": 0, "unrepairable_count": 0}

    non_empty_idx: list[int] = []
    non_empty_json: list[str] = []
    for idx, geom in enumerate(geometries):
        if isinstance(geom, dict) and geom.get("type") and _iter_geom_coords(geom):
            non_empty_idx.append(idx)
            non_empty_json.append(json.dumps(geom))

    out: list[dict[str, Any]] = [{} for _ in geometries]
    stats = {"repaired_count": 0, "unrepairable_count": 0}
    if not non_empty_idx:
        return out, stats

    table = pa.table(
        {
            "idx": pa.array(non_empty_idx, type=pa.int64()),
            "geom_json": pa.array(non_empty_json, type=pa.string()),
        }
    )
    raw_expr = (
        f"TRY(ST_Transform(TRY(ST_Force2D(TRY(ST_GeomFromGeoJSON(geom_json)))), "
        f"{_sql_quote(norm_crs)}, 'EPSG:4326', true))"
        if norm_crs
        else "TRY(ST_Force2D(TRY(ST_GeomFromGeoJSON(geom_json))))"
    )
    if repair_invalid:
        sql = (
            f"WITH raw AS (SELECT idx, {raw_expr} AS g FROM _geom_repair_in), "
            "checked AS ("
            "  SELECT idx, g, "
            "    (g IS NOT NULL AND NOT ST_IsEmpty(g)) AS has_g, "
            "    CASE WHEN g IS NOT NULL AND NOT ST_IsEmpty(g) "
            "         THEN COALESCE(TRY(ST_IsValid(g)), FALSE) ELSE FALSE END AS is_val "
            "  FROM raw"
            "), "
            "repaired AS ("
            "  SELECT idx, g, has_g, is_val, "
            "    CASE WHEN has_g AND NOT is_val THEN TRY(ST_MakeValid(g)) ELSE NULL END AS rg "
            "  FROM checked"
            "), "
            "classified AS ("
            "  SELECT idx, g, is_val, rg, "
            "    (rg IS NOT NULL AND NOT ST_IsEmpty(rg) "
            "     AND COALESCE(TRY(ST_IsValid(rg)), FALSE)) AS rep_ok "
            "  FROM repaired"
            ") "
            "SELECT idx, "
            "CASE "
            "  WHEN is_val THEN CAST(ST_AsGeoJSON(g) AS VARCHAR) "
            "  WHEN rep_ok THEN CAST(ST_AsGeoJSON(rg) AS VARCHAR) "
            "  ELSE '{}' "
            "END AS out_geom, "
            "CASE "
            "  WHEN is_val THEN 'valid' "
            "  WHEN rep_ok THEN 'repaired' "
            "  ELSE 'unrepairable' "
            "END AS status "
            "FROM classified "
            "ORDER BY idx"
        )
    else:
        sql = (
            f"WITH raw AS (SELECT idx, {raw_expr} AS g FROM _geom_repair_in) "
            "SELECT idx, "
            "CASE WHEN g IS NULL OR ST_IsEmpty(g) THEN '{}' "
            "ELSE CAST(ST_AsGeoJSON(g) AS VARCHAR) END AS out_geom, "
            "CASE WHEN g IS NULL OR ST_IsEmpty(g) THEN 'unrepairable' ELSE 'valid' END "
            "AS status "
            "FROM raw "
            "ORDER BY idx"
        )
    try:
        with open_bounded_duckdb(
            memory_limit=memory_limit,
            threads=threads,
            load_spatial=True,
            spill_prefix="geojson_duckdb_",
        ) as con:
            con.register("_geom_repair_in", table)
            rows = con.execute(sql).fetchall()
    except Exception as exc:
        label = f"CRS {norm_crs!r}" if norm_crs else "WGS84 validation/repair"
        raise RuntimeError(f"DuckDB spatial geometry processing failed for {label}: {exc}") from exc

    for idx, out_geom_str, status in rows:
        if status == "repaired":
            stats["repaired_count"] += 1
        elif status == "unrepairable":
            stats["unrepairable_count"] += 1
        if status == "valid" and not norm_crs:
            # ST_Force2D and ST_AsGeoJSON can drop altitude and round coordinates.
            out[int(idx)] = dict(geometries[int(idx)])
        elif out_geom_str and out_geom_str != "{}":
            parsed = json.loads(out_geom_str)
            out[int(idx)] = parsed if isinstance(parsed, dict) else {}
    return out, stats


def reproject_geojson_geometries_duckdb(
    geometries: Sequence[dict[str, Any]],
    source_crs: str,
    *,
    repair_invalid: bool = True,
    memory_limit: str = "1GB",
    threads: int = 2,
) -> list[dict[str, Any]]:
    """Reproject GeoJSON geometry dicts from ``source_crs`` to WGS84 via DuckDB Spatial.

    Uses ``SET geometry_always_xy = true`` and ``ST_Transform(..., 'EPSG:4326', true)`` in a
    single vectorized in-memory DuckDB query preserving input order, repairing invalid rings via
    ``ST_MakeValid`` when ``repair_invalid`` is True.
    """
    norm_crs = normalize_crs_string(source_crs)
    if not norm_crs or not geometries:
        return [dict(g) if isinstance(g, dict) else {} for g in geometries]

    out, _ = validate_and_repair_geojson_geometries_duckdb(
        geometries,
        source_crs=norm_crs,
        repair_invalid=repair_invalid,
        memory_limit=memory_limit,
        threads=threads,
    )
    return out


def _iter_coords(node: Any) -> list[tuple[float, float]]:
    if not isinstance(node, (list, tuple)):
        return []
    if len(node) >= 2 and isinstance(node[0], (int, float)) and isinstance(node[1], (int, float)):
        x, y = float(node[0]), float(node[1])
        if math.isfinite(x) and math.isfinite(y):
            return [(x, y)]
        return []
    pts: list[tuple[float, float]] = []
    for child in node:
        pts.extend(_iter_coords(child))
    return pts


def _iter_geom_coords(geom: Any) -> list[tuple[float, float]]:
    """Extract all finite (lon, lat) vertices from any GeoJSON geometry (incl. collections)."""
    if not isinstance(geom, dict):
        return []
    if geom.get("type") == "GeometryCollection":
        pts: list[tuple[float, float]] = []
        for sub in geom.get("geometries") or []:
            pts.extend(_iter_geom_coords(sub))
        return pts
    return _iter_coords(geom.get("coordinates"))


def prepare_feature_geometries(
    obj: Any,
    features: Sequence[dict[str, Any]],
    geometries: list[dict[str, Any]],
    *,
    geometry_key: str = "geometry",
) -> tuple[list[dict[str, Any]], list[bool], dict[str, int]]:
    """Transform each declared CRS in one batch, preserving the original feature order."""
    top = extract_geojson_crs(obj)
    buckets: dict[str, list[int]] = {}
    present = []
    for i, (feature, geom) in enumerate(zip(features, geometries, strict=True)):
        present.append(bool(geom.get("type") and _iter_geom_coords(geom)))
        if not present[-1]:
            continue
        raw = feature.get(geometry_key)
        crs = _declared_crs(raw) if isinstance(raw, dict) else None
        if crs is None:
            crs = _declared_crs(feature)
        buckets.setdefault(top if crs is None else crs, []).append(i)

    stats = {"repaired_count": 0, "unrepairable_count": 0}
    out = [{} for _ in geometries]
    for crs, indices in buckets.items():
        subset, counts = validate_and_repair_geojson_geometries_duckdb(
            [geometries[i] for i in indices], source_crs=crs
        )
        for key in stats:
            stats[key] += counts[key]
        for i, geom in zip(indices, subset, strict=True):
            out[i] = geom
    return out, present, stats


def detect_arcgis_truncation(
    obj: Any,
    *,
    source_r2_key: str,
    feature_count: int,
) -> dict[str, Any] | None:
    """Return a ``ddk.source_gaps``-compatible record when ArcGIS sets ``exceededTransferLimit``."""
    if not isinstance(obj, dict) or obj.get("exceededTransferLimit") is not True:
        return None
    return {
        "source_r2_key": source_r2_key,
        "gap_reason": "incomplete_acquisition",
        "observed_status": "incomplete_acquisition",
        "expected_count": None,
        "observed_count": int(feature_count),
        "exceeded_transfer_limit": True,
        "detail": (
            f"ArcGIS response reported exceededTransferLimit=true after {feature_count} features."
        ),
    }


def arcgis_gap_metadata(gaps: list[dict[str, Any]]) -> dict[str, Any]:
    """Use the same warning fields for a frame, an archive and a Silver receipt."""
    if not gaps:
        return {}
    return {"truncated_upstream": True, "exceeded_transfer_limit": True, "source_gaps": gaps}


def annotate_arcgis_truncation(
    df: pd.DataFrame, obj: Any, source_r2_key: str, feature_count: int
) -> pd.DataFrame:
    """Record the upstream count even if filtering left zero Silver rows."""
    gap = detect_arcgis_truncation(obj, source_r2_key=source_r2_key, feature_count=feature_count)
    if gap is not None:
        df.attrs.update(arcgis_gap_metadata([gap]))
    return df


def combine_gis_frames(frames: list[pd.DataFrame], columns: Sequence[str]) -> pd.DataFrame:
    """Collect source warnings separately because concat drops unequal DataFrame attrs."""
    parts = [frame for frame in frames if not frame.empty]
    combined = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=list(columns))
    if not combined.empty:
        combined["feature_index"] = range(len(combined))
    gaps = [gap for frame in frames for gap in frame.attrs.get("source_gaps", [])]
    combined.attrs.update(arcgis_gap_metadata(gaps))
    for key in (
        "dropped_empty_null_geometry_features",
        "repaired_invalid_geometries",
        "dropped_unrepairable_geometries",
    ):
        total = sum(frame.attrs.get(key, 0) for frame in frames)
        if total:
            combined.attrs[key] = total
    return combined
