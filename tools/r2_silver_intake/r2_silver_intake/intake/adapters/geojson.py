"""Canonical GeoJSON/GIS adapter with DuckDB Spatial CRS reprojection & bbox guards.

Provides shared spatial utilities used by ``json_structured`` and ``archive_unpacker``:
- Unified CRS extraction & DuckDB Spatial reprojection (``SET geometry_always_xy = true``
  + ``ST_Transform(..., 'EPSG:4326', true)``) for arbitrary EPSG/ESRI/WKT/PROJ4 CRS.
- US / state bounding-box sanity check (allowing Alaska Aleutian antimeridian crossings,
  Hawaii, DC, territories, and multi-state datasets while flagging typo/swapped coords).
- Deterministic sibling GIS feature deduplication helper.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import gzip
import hashlib
import io
import json
import math
from pathlib import Path
import re
import tempfile
from typing import Any

import pandas as pd
import pyarrow as pa

from r2_silver_intake.intake.pii_policy import normalize_policy_col_name

GEOJSON_FEATURES_COLUMNS: tuple[str, ...] = (
    "source_r2_key",
    "source_sha256",
    "feature_index",
    "feature_id",
    "geometry_type",
    "lon_min",
    "lat_min",
    "lon_max",
    "lat_max",
    "centroid_lon",
    "centroid_lat",
    "coords_valid",
    "properties_json",
    "geometry_json",
)

GEOJSON_FEATURES_ARROW_SCHEMA: pa.Schema = pa.schema(
    [
        ("source_r2_key", pa.string()),
        ("source_sha256", pa.string()),
        ("feature_index", pa.int64()),
        ("feature_id", pa.string()),
        ("geometry_type", pa.string()),
        ("lon_min", pa.float64()),
        ("lat_min", pa.float64()),
        ("lon_max", pa.float64()),
        ("lat_max", pa.float64()),
        ("centroid_lon", pa.float64()),
        ("centroid_lat", pa.float64()),
        ("coords_valid", pa.bool_()),
        ("properties_json", pa.string()),
        ("geometry_json", pa.string()),
    ]
)

_WGS84_CODES: frozenset[tuple[str, str]] = frozenset(
    {
        ("EPSG", "4326"),
        ("OGC", "CRS84"),
        ("CRS", "84"),
    }
)
_LEGACY_WEB_MERCATOR_WKIDS: frozenset[int] = frozenset({3857, 102100, 102113, 900913})
_URN_CRS_RE = re.compile(
    r"(?:urn:ogc:def:crs:)?([A-Za-z]+)::?(\d+|CRS84)",
    re.IGNORECASE,
)

# Generous (~0.5-1.0 deg buffered) WGS84 bounding boxes (lon_min, lat_min, lon_max, lat_max).
# Alaska (AK) is handled separately to permit Aleutian antimeridian crossings (+171..+180).
US_STATE_BBOXES: dict[str, tuple[float, float, float, float]] = {
    "AL": (-89.0, 29.8, -84.4, 35.5),
    "AZ": (-115.3, 30.8, -108.5, 37.5),
    "AR": (-95.1, 32.5, -89.1, 37.0),
    "CA": (-125.0, 32.0, -113.6, 42.5),
    "CO": (-109.6, 36.5, -101.5, 41.5),
    "CT": (-74.2, 40.5, -71.3, 42.6),
    "DE": (-76.3, 38.0, -74.5, 40.3),
    "DC": (-77.35, 38.65, -76.75, 39.15),
    "FL": (-88.1, 24.0, -79.5, 31.5),
    "GA": (-86.1, 29.9, -80.3, 35.5),
    "HI": (-179.0, 18.4, -154.0, 29.0),
    "ID": (-117.8, 41.5, -110.5, 49.5),
    "IL": (-92.0, 36.5, -86.9, 43.0),
    "IN": (-88.6, 37.3, -84.3, 42.3),
    "IA": (-97.2, 39.9, -89.6, 44.0),
    "KS": (-102.6, 36.5, -94.1, 40.5),
    "KY": (-90.1, 36.0, -81.5, 39.7),
    "LA": (-94.6, 28.4, -88.3, 33.5),
    "ME": (-71.6, 42.5, -66.4, 48.0),
    "MD": (-80.0, 37.4, -74.5, 40.2),
    "MA": (-74.0, 40.7, -69.4, 43.4),
    "MI": (-90.9, 41.2, -81.9, 48.8),
    "MN": (-97.7, 43.0, -89.0, 49.9),
    "MS": (-92.2, 29.7, -87.6, 35.5),
    "MO": (-96.3, 35.5, -88.6, 41.1),
    "MT": (-116.6, 43.9, -103.5, 49.5),
    "NE": (-104.6, 39.5, -94.8, 43.5),
    "NV": (-120.5, 34.5, -113.5, 42.5),
    "NH": (-73.1, 42.2, -70.1, 45.8),
    "NJ": (-76.1, 38.4, -73.4, 41.9),
    "NM": (-109.6, 30.8, -102.5, 37.5),
    "NY": (-80.3, 40.0, -71.3, 45.5),
    "NC": (-84.8, 33.3, -75.0, 37.1),
    "ND": (-104.6, 45.4, -96.0, 49.5),
    "OH": (-85.3, 37.9, -80.0, 42.8),
    "OK": (-103.5, 33.1, -93.9, 37.5),
    "OR": (-125.1, 41.5, -116.0, 46.8),
    "PA": (-81.0, 39.2, -74.2, 42.8),
    "RI": (-72.4, 40.7, -70.6, 42.5),
    "SC": (-83.9, 31.5, -78.0, 35.7),
    "SD": (-104.6, 42.0, -95.9, 46.5),
    "TN": (-90.8, 34.5, -81.1, 37.2),
    "TX": (-107.2, 25.3, -93.0, 37.0),
    "UT": (-114.6, 36.5, -108.5, 42.5),
    "VT": (-74.0, 42.2, -71.0, 45.5),
    "VA": (-84.2, 36.0, -74.7, 39.9),
    "WA": (-125.3, 45.0, -116.4, 49.5),
    "WV": (-83.2, 36.7, -77.2, 41.1),
    "WI": (-93.4, 42.0, -86.2, 47.6),
    "WY": (-111.6, 40.5, -103.5, 45.5),
    # US Territories
    "PR": (-68.5, 17.4, -64.7, 19.0),
    "GU": (144.2, 12.9, 145.4, 14.1),
    "VI": (-65.6, 17.3, -64.1, 18.9),
    "AS": (-171.6, -15.0, -167.5, -10.5),
    "MP": (144.4, 13.7, 146.5, 21.1),
}

_AK_LAT_MIN = 50.5
_AK_LAT_MAX = 72.5
_AK_WEST_LON_MAX = -129.0
_AK_EAST_LON_MIN = 171.0

_US_MULTI_STATE_BBOXES: tuple[tuple[float, float, float, float], ...] = (
    # Continental US (CONUS)
    (-125.5, 24.0, -66.4, 49.9),
    # Hawaii
    US_STATE_BBOXES["HI"],
    # PR + VI
    (-68.5, 17.3, -64.1, 19.0),
    # GU + MP
    (144.2, 12.9, 146.5, 21.1),
    # AS
    US_STATE_BBOXES["AS"],
)


def _sql_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _sql_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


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
    m = _URN_CRS_RE.search(text)
    if m and (
        "urn:ogc:def:crs:" in text.lower()
        or text.strip().upper().startswith(("EPSG:", "ESRI:", "OGC:", "CRS:", "NAD"))
    ):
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


def extract_geojson_crs(obj: dict[str, Any]) -> str:
    """Extract non-WGS84 CRS from Esri ``spatialReference`` or GeoJSON ``crs`` member."""
    if not isinstance(obj, dict):
        return ""
    sr = obj.get("spatialReference")
    if isinstance(sr, dict):
        for key in ("latestWkid", "wkid"):
            val = sr.get(key)
            if val is not None:
                try:
                    return normalize_crs_string(int(val))
                except (TypeError, ValueError):
                    pass
        for key in ("wkt", "name"):
            val = sr.get(key)
            if val:
                return normalize_crs_string(str(val))
    crs = obj.get("crs")
    if isinstance(crs, dict):
        props = crs.get("properties")
        name = props.get("name") if isinstance(props, dict) else crs.get("name")
        if name:
            return normalize_crs_string(str(name))
    return ""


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

    import duckdb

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
    con = duckdb.connect(":memory:")
    eff_threads = max(1, int(threads))
    try:
        con.execute(
            f"SET memory_limit = {_sql_quote(memory_limit)};\n"
            f"SET threads = {eff_threads};\n"
            "LOAD spatial;\n"
            "SET geometry_always_xy = true;\n"
        )
        con.register("_geom_repair_in", table)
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
        rows = con.execute(sql).fetchall()
    except Exception as exc:
        label = f"CRS {norm_crs!r}" if norm_crs else "WGS84 validation/repair"
        raise RuntimeError(f"DuckDB spatial geometry processing failed for {label}: {exc}") from exc
    finally:
        con.close()

    for idx, out_geom_str, status in rows:
        if status == "repaired":
            stats["repaired_count"] += 1
        elif status == "unrepairable":
            stats["unrepairable_count"] += 1
        if out_geom_str and out_geom_str != "{}":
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


def compute_antimeridian_safe_centroid(
    lons: Sequence[float],
    lats: Sequence[float],
) -> tuple[float, float]:
    """Compute arithmetic (lon, lat) centroid, unwrapping longitudes across the ±180° meridian.

    When ``max(lons) - min(lons) > 180.0`` (e.g., Alaska Aleutians West spanning +172°..-176°),
    shifts negative longitudes into ``[180, 360)``, averages, and wraps back to ``[-180, 180]``.
    """
    if not lons or not lats:
        raise ValueError("Cannot compute centroid of empty coordinate sequence.")
    if (max(lons) - min(lons)) > 180.0:
        shifted = [lon + 360.0 if lon < 0.0 else lon for lon in lons]
        c_lon = sum(shifted) / len(shifted)
        if c_lon > 180.0:
            c_lon -= 360.0
    else:
        c_lon = sum(lons) / len(lons)
    c_lat = sum(lats) / len(lats)
    return c_lon, c_lat


def _lon_lat_in_alaska(lon: float, lat: float) -> bool:
    return (
        _AK_LAT_MIN <= lat <= _AK_LAT_MAX and (lon <= _AK_WEST_LON_MAX or lon >= _AK_EAST_LON_MIN)
    ) and (-180.0 <= lon <= 180.0)


def _point_in_bbox(lon: float, lat: float, bbox: tuple[float, float, float, float]) -> bool:
    return bbox[0] <= lon <= bbox[2] and bbox[1] <= lat <= bbox[3]


def _bbox_in_state(
    lon_min: float,
    lat_min: float,
    lon_max: float,
    lat_max: float,
    state_abbr: str,
) -> bool:
    if not all(math.isfinite(v) for v in (lon_min, lat_min, lon_max, lat_max)):
        return False
    if not (-180.0 <= lon_min <= 180.0 and -180.0 <= lon_max <= 180.0):
        return False
    if not (-90.0 <= lat_min <= 90.0 and -90.0 <= lat_max <= 90.0):
        return False
    if lon_min > lon_max or lat_min > lat_max:
        return False

    st = state_abbr.upper()
    if st == "AK":
        # Check both bbox corners independently so Aleutian antimeridian crossings pass.
        return _lon_lat_in_alaska(lon_min, lat_min) and _lon_lat_in_alaska(lon_max, lat_max)
    if st in US_STATE_BBOXES:
        bb = US_STATE_BBOXES[st]
        return _point_in_bbox(lon_min, lat_min, bb) and _point_in_bbox(lon_max, lat_max, bb)
    # Multi-state / broad US + territories check.
    if _lon_lat_in_alaska(lon_min, lat_min) and _lon_lat_in_alaska(lon_max, lat_max):
        return True
    return any(
        _point_in_bbox(lon_min, lat_min, bb) and _point_in_bbox(lon_max, lat_max, bb)
        for bb in _US_MULTI_STATE_BBOXES
    )


def _matching_us_states(
    lon_min: float,
    lat_min: float,
    lon_max: float,
    lat_max: float,
) -> list[str]:
    """Return US state/territory codes whose buffered bbox contains the feature bbox."""
    hits: list[str] = []
    if _lon_lat_in_alaska(lon_min, lat_min) and _lon_lat_in_alaska(lon_max, lat_max):
        hits.append("AK")
    for st, bb in US_STATE_BBOXES.items():
        if _point_in_bbox(lon_min, lat_min, bb) and _point_in_bbox(lon_max, lat_max, bb):
            hits.append(st)
    return hits


def validate_state_bbox(
    df: pd.DataFrame,
    *,
    state_abbr: str = "",
    is_multi_state: bool = False,
    min_in_bbox_ratio: float = 0.8,
) -> dict[str, Any]:
    """Two-tier US/state bounding-box check for Silver GIS feature DataFrames.

    Hard-fails (``valid=False``) ONLY when:
    - ``in_us_ratio < min_in_bbox_ratio`` (``reason="out_of_us_bbox"``), OR
    - ``state_abbr`` is specified and ``in_state_rows == 0``
      (``reason="zero_state_match_swap:<ST>"``, e.g., MN dataset tagged as WY).

    When ``state_abbr`` is specified, ``in_state_rows > 0``, ``in_state_ratio < min_in_bbox_ratio``,
    and ``in_us_ratio >= min_in_bbox_ratio`` (e.g., 43-state VTD superset containing CO), returns
    ``valid=True`` with ``multi_state_superset=True`` and ``warning="multi_state_superset:<ST>"``.
    """
    norm_state = "" if is_multi_state else (state_abbr or "").strip().upper()
    if norm_state in ("US", "USA", "MULTI", "ALL", "NATIONAL"):
        norm_state = ""
    scope = norm_state or "US"

    if df.empty:
        return {
            "valid": True,
            "state_abbr": scope,
            "checked_rows": 0,
            "in_bbox_rows": 0,
            "out_of_bbox_rows": 0,
            "in_bbox_ratio": 1.0,
            "in_state_rows": 0,
            "in_state_ratio": 1.0,
            "in_us_rows": 0,
            "in_us_ratio": 1.0,
            "out_of_us_rows": 0,
            "distinct_states_hit": [],
            "multi_state_superset": False,
            "warning": "",
            "reason": "",
            "sample_out_of_bbox": [],
            "sample_out_of_us": [],
        }

    checked = 0
    in_state = 0
    in_us = 0
    states_hit: set[str] = set()
    us_lon_min: float | None = None
    us_lat_min: float | None = None
    us_lon_max: float | None = None
    us_lat_max: float | None = None
    samples: list[dict[str, float]] = []
    samples_out_of_us: list[dict[str, float]] = []
    for rec in df[["lon_min", "lat_min", "lon_max", "lat_max", "geometry_type"]].to_dict("records"):
        gtype = str(rec.get("geometry_type") or "").strip()
        vals = (rec.get("lon_min"), rec.get("lat_min"), rec.get("lon_max"), rec.get("lat_max"))
        if not gtype and all(v is None or pd.isna(v) for v in vals):
            continue
        checked += 1
        if any(v is None or pd.isna(v) for v in vals):
            continue
        lo0, la0, lo1, la1 = float(vals[0]), float(vals[1]), float(vals[2]), float(vals[3])
        us_ok = _bbox_in_state(lo0, la0, lo1, la1, "")
        if us_ok:
            in_us += 1
            states_hit.update(_matching_us_states(lo0, la0, lo1, la1))
            us_lon_min = lo0 if us_lon_min is None else min(us_lon_min, lo0)
            us_lat_min = la0 if us_lat_min is None else min(us_lat_min, la0)
            us_lon_max = lo1 if us_lon_max is None else max(us_lon_max, lo1)
            us_lat_max = la1 if us_lat_max is None else max(us_lat_max, la1)
        elif len(samples_out_of_us) < 5:
            samples_out_of_us.append(
                {"lon_min": lo0, "lat_min": la0, "lon_max": lo1, "lat_max": la1}
            )
        if norm_state:
            st_ok = _bbox_in_state(lo0, la0, lo1, la1, norm_state)
            if st_ok:
                in_state += 1
                states_hit.add(norm_state)
            elif len(samples) < 5:
                samples.append({"lon_min": lo0, "lat_min": la0, "lon_max": lo1, "lat_max": la1})
        else:
            if us_ok:
                in_state += 1
            elif len(samples) < 5:
                samples.append({"lon_min": lo0, "lat_min": la0, "lon_max": lo1, "lat_max": la1})

    if checked == 0:
        return {
            "valid": True,
            "state_abbr": scope,
            "checked_rows": 0,
            "in_bbox_rows": 0,
            "out_of_bbox_rows": 0,
            "in_bbox_ratio": 1.0,
            "in_state_rows": 0,
            "in_state_ratio": 1.0,
            "in_us_rows": 0,
            "in_us_ratio": 1.0,
            "out_of_us_rows": 0,
            "distinct_states_hit": [],
            "multi_state_superset": False,
            "warning": "",
            "reason": "",
            "sample_out_of_bbox": [],
            "sample_out_of_us": [],
        }

    in_state_ratio = in_state / checked
    in_us_ratio = in_us / checked
    multi_state_superset = False
    warning = ""
    reason = ""
    lon_span = (
        (us_lon_max - us_lon_min) if (us_lon_min is not None and us_lon_max is not None) else 0.0
    )
    lat_span = (
        (us_lat_max - us_lat_min) if (us_lat_min is not None and us_lat_max is not None) else 0.0
    )
    is_wide_multistate = len(states_hit) >= 5 and (lon_span >= 8.0 or lat_span >= 6.0)
    if in_us_ratio < min_in_bbox_ratio:
        valid = False
        reason = "out_of_us_bbox"
    elif norm_state and in_state == 0:
        if is_wide_multistate:
            valid = True
            multi_state_superset = True
            warning = f"multi_state_superset:{norm_state}"
        else:
            valid = False
            reason = f"zero_state_match_swap:{norm_state}"
    elif norm_state and in_state_ratio < min_in_bbox_ratio:
        valid = True
        multi_state_superset = True
        warning = f"multi_state_superset:{norm_state}"
    else:
        valid = True

    return {
        "valid": valid,
        "state_abbr": scope,
        "checked_rows": checked,
        "in_bbox_rows": in_state,
        "out_of_bbox_rows": checked - in_state,
        "in_bbox_ratio": round(in_state_ratio, 6),
        "in_state_rows": in_state,
        "in_state_ratio": round(in_state_ratio, 6),
        "in_us_rows": in_us,
        "in_us_ratio": round(in_us_ratio, 6),
        "out_of_us_rows": checked - in_us,
        "distinct_states_hit": sorted(states_hit),
        "multi_state_superset": multi_state_superset,
        "warning": warning,
        "reason": reason,
        "sample_out_of_bbox": samples,
        "sample_out_of_us": samples_out_of_us,
    }


def _canonical_json_digest(raw_json: Any) -> str:
    if raw_json is None or (isinstance(raw_json, float) and math.isnan(raw_json)):
        canon = ""
    elif isinstance(raw_json, str):
        s = raw_json.strip()
        if not s:
            canon = ""
        else:
            try:
                canon = json.dumps(json.loads(s), sort_keys=True, separators=(",", ":"))
            except json.JSONDecodeError:
                canon = s
    else:
        canon = json.dumps(raw_json, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


def deduplicate_gis_features(df: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    """Deterministically deduplicate identical sibling GIS features across concatenated sources.

    Matches features on ``(feature_id, geometry_type, canonical geometry_json,
    canonical properties_json)`` while ignoring provenance fields (``source_r2_key``,
    ``source_sha256``, ``feature_index``), preserving first occurrence order and renumbering
    ``feature_index``. Returns ``(deduped_df, removed_count)``.
    """
    if df.empty or len(df) <= 1:
        return df, 0

    keys: list[str] = []
    for rec in df[["feature_id", "geometry_type", "geometry_json", "properties_json"]].to_dict(
        "records"
    ):
        fid = str(rec.get("feature_id") or "").strip()
        gtype = str(rec.get("geometry_type") or "").strip()
        g_hash = _canonical_json_digest(rec.get("geometry_json"))
        p_hash = _canonical_json_digest(rec.get("properties_json"))
        keys.append(f"{fid}|{gtype}|{g_hash}|{p_hash}")

    keep_mask = ~pd.Series(keys, index=df.index).duplicated(keep="first")
    removed = int((~keep_mask).sum())
    if removed == 0:
        return df, 0
    out = df.loc[keep_mask].copy().reset_index(drop=True)
    out["feature_index"] = range(len(out))
    return out.loc[:, list(GEOJSON_FEATURES_COLUMNS)], removed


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


_ARCGIS_SYSTEM_PROP_KEYS: frozenset[str] = frozenset(
    {
        "objectid",
        "object_id",
        "fid",
        "f_id",
        "globalid",
        "global_id",
        "shape_area",
        "shape_length",
        "created_date",
        "last_edited_date",
        "created_user",
        "last_edited_user",
        "creationdate",
        "creation_date",
        "editdate",
        "edit_date",
        "creator",
        "editor",
    }
)
_ARCGIS_ID_PROP_KEYS: frozenset[str] = frozenset(
    {"objectid", "object_id", "fid", "f_id", "globalid", "global_id"}
)


def _is_empty_arcgis_ghost_feature(feat: Mapping[str, Any], geom: Any) -> bool:
    """Return True when a feature has no coordinates and only empty/ArcGIS-system attributes."""
    if isinstance(geom, dict) and _iter_geom_coords(geom):
        return False
    props = feat.get("properties") if isinstance(feat.get("properties"), Mapping) else {}
    raw_fid = feat.get("id")
    feature_id = "" if raw_fid is None else str(raw_fid).strip()
    if feature_id:
        id_prop_vals = {
            str(v).strip()
            for k, v in props.items()
            if normalize_policy_col_name(str(k)) in _ARCGIS_ID_PROP_KEYS
            and v is not None
            and str(v).strip() != ""
        }
        if feature_id not in id_prop_vals:
            return False
    for k, v in props.items():
        if normalize_policy_col_name(str(k)) in _ARCGIS_SYSTEM_PROP_KEYS:
            continue
        if v is not None and str(v).strip() != "":
            return False
    return True


def parse_geojson_features(
    payload: bytes | dict[str, Any],
    *,
    source_r2_key: str,
    source_sha256: str = "",
) -> pd.DataFrame:
    """Flatten a GeoJSON FeatureCollection into a WGS84 bounding-box + centroid Parquet frame."""
    obj = json.loads(payload) if isinstance(payload, (bytes, bytearray, str)) else payload
    if not isinstance(obj, dict) or obj.get("type") != "FeatureCollection":
        return pd.DataFrame(columns=list(GEOJSON_FEATURES_COLUMNS))

    raw_features = [f for f in (obj.get("features") or []) if isinstance(f, dict)]
    if not raw_features:
        return pd.DataFrame(columns=list(GEOJSON_FEATURES_COLUMNS))

    src_crs = extract_geojson_crs(obj)
    raw_geoms: list[dict[str, Any]] = [
        feat.get("geometry") if isinstance(feat.get("geometry"), dict) else {}
        for feat in raw_features
    ]
    had_non_empty_geom = [
        bool(isinstance(g, dict) and g.get("type") and _iter_geom_coords(g)) for g in raw_geoms
    ]
    geoms, repair_stats = validate_and_repair_geojson_geometries_duckdb(
        raw_geoms,
        source_crs=src_crs,
        repair_invalid=True,
    )

    rows: list[dict[str, Any]] = []
    dropped_empty_null_geoms = 0
    dropped_unrepairable_geoms = 0
    for idx, (feat, geom, was_non_empty) in enumerate(
        zip(raw_features, geoms, had_non_empty_geom, strict=True)
    ):
        if was_non_empty and not geom:
            dropped_unrepairable_geoms += 1
            continue
        if _is_empty_arcgis_ghost_feature(feat, geom):
            dropped_empty_null_geoms += 1
            continue
        gtype = str(geom.get("type") or "") if isinstance(geom, dict) else ""
        coords = _iter_geom_coords(geom) if isinstance(geom, dict) else []
        if coords:
            lons = [p[0] for p in coords]
            lats = [p[1] for p in coords]
            lon_min, lon_max = min(lons), max(lons)
            lat_min, lat_max = min(lats), max(lats)
            c_lon, c_lat = compute_antimeridian_safe_centroid(lons, lats)
            valid = (
                all(math.isfinite(v) for v in (lon_min, lon_max, lat_min, lat_max))
                and (-180.0 <= lon_min <= lon_max <= 180.0)
                and (-90.0 <= lat_min <= lat_max <= 90.0)
            )
        else:
            gtype = ""
            lon_min = lat_min = lon_max = lat_max = c_lon = c_lat = None
            valid = False
        rows.append(
            {
                "source_r2_key": source_r2_key,
                "source_sha256": source_sha256,
                "feature_index": idx,
                "feature_id": "" if feat.get("id") is None else str(feat.get("id")).strip(),
                "geometry_type": gtype,
                "lon_min": lon_min,
                "lat_min": lat_min,
                "lon_max": lon_max,
                "lat_max": lat_max,
                "centroid_lon": c_lon,
                "centroid_lat": c_lat,
                "coords_valid": valid,
                "properties_json": json.dumps(feat.get("properties") or {}),
                "geometry_json": json.dumps(geom),
            }
        )
    if not rows:
        out_df = pd.DataFrame(columns=list(GEOJSON_FEATURES_COLUMNS))
        if dropped_empty_null_geoms > 0:
            out_df.attrs["dropped_empty_null_geometry_features"] = dropped_empty_null_geoms
        if repair_stats["repaired_count"] > 0:
            out_df.attrs["repaired_invalid_geometries"] = repair_stats["repaired_count"]
        if dropped_unrepairable_geoms > 0:
            out_df.attrs["dropped_unrepairable_geometries"] = dropped_unrepairable_geoms
        return out_df
    out_df = pd.DataFrame(rows, columns=list(GEOJSON_FEATURES_COLUMNS))
    if dropped_empty_null_geoms > 0:
        out_df.attrs["dropped_empty_null_geometry_features"] = dropped_empty_null_geoms
    if repair_stats["repaired_count"] > 0:
        out_df.attrs["repaired_invalid_geometries"] = repair_stats["repaired_count"]
    if dropped_unrepairable_geoms > 0:
        out_df.attrs["dropped_unrepairable_geometries"] = dropped_unrepairable_geoms
    truncation_gap = detect_arcgis_truncation(
        obj, source_r2_key=source_r2_key, feature_count=len(raw_features)
    )
    if truncation_gap is not None:
        out_df.attrs["source_gaps"] = [truncation_gap]
        out_df.attrs["exceeded_transfer_limit"] = True
    return out_df


_GPKG_FID_CANDIDATES: tuple[str, ...] = (
    "objectid",
    "fid",
    "globalid",
    "geoid20",
    "geoid",
    "id",
)


def _json_safe_prop_val(val: Any) -> Any:
    if val is None:
        return None
    if isinstance(val, (bool, int, str)):
        return val
    if isinstance(val, float):
        return val if math.isfinite(val) else None
    if isinstance(val, (bytes, bytearray)):
        return val.hex()
    if hasattr(val, "isoformat"):
        return val.isoformat()
    if isinstance(val, (list, tuple)):
        return [_json_safe_prop_val(v) for v in val]
    if isinstance(val, dict):
        return {str(k): _json_safe_prop_val(v) for k, v in val.items()}
    return str(val)


def _build_geojson_feature_row(
    *,
    source_r2_key: str,
    source_sha256: str,
    feature_index: int,
    feature_id: str,
    geom: dict[str, Any],
    properties: dict[str, Any],
) -> dict[str, Any]:
    gtype = str(geom.get("type") or "") if isinstance(geom, dict) else ""
    coords = _iter_geom_coords(geom) if isinstance(geom, dict) else []
    if coords:
        lons = [p[0] for p in coords]
        lats = [p[1] for p in coords]
        lon_min, lon_max = min(lons), max(lons)
        lat_min, lat_max = min(lats), max(lats)
        c_lon, c_lat = compute_antimeridian_safe_centroid(lons, lats)
        valid = (
            all(math.isfinite(v) for v in (lon_min, lon_max, lat_min, lat_max))
            and (-180.0 <= lon_min <= lon_max <= 180.0)
            and (-90.0 <= lat_min <= lat_max <= 90.0)
        )
    else:
        gtype = ""
        lon_min = lat_min = lon_max = lat_max = c_lon = c_lat = None
        valid = False
    return {
        "source_r2_key": source_r2_key,
        "source_sha256": source_sha256,
        "feature_index": feature_index,
        "feature_id": feature_id,
        "geometry_type": gtype,
        "lon_min": lon_min,
        "lat_min": lat_min,
        "lon_max": lon_max,
        "lat_max": lat_max,
        "centroid_lon": c_lon,
        "centroid_lat": c_lat,
        "coords_valid": valid,
        "properties_json": json.dumps(properties, ensure_ascii=False, sort_keys=True),
        "geometry_json": json.dumps(geom, ensure_ascii=False),
    }


MAX_DECOMPRESSED_GPKG_BYTES: int = 2 * 1024 * 1024 * 1024


def _copy_gzip_stream_bounded(
    gzf: Any,
    out_fh: Any,
    *,
    max_bytes: int,
    context: str = "",
) -> int:
    """Copy a gzip stream to ``out_fh`` with a hard byte ceiling (fail-closed on zip bombs)."""
    total = 0
    chunk_size = 1 << 20
    while True:
        remaining = max_bytes - total
        to_read = min(chunk_size, remaining + 1)
        buf = gzf.read(to_read)
        if not buf:
            break
        total += len(buf)
        if total > max_bytes:
            raise ValueError(
                f"decompressed_gpkg_size_exceeded: exceeded {max_bytes} bytes"
                + (f" in {context!r}" if context else "")
            )
        out_fh.write(buf)
    return total


def parse_geopackage_features(
    path_or_bytes: Path | str | bytes | bytearray,
    *,
    source_r2_key: str,
    source_sha256: str = "",
    layer_name: str = "",
    drop_cols: Sequence[str] = (),
    memory_limit: str = "1GB",
    threads: int = 2,
    max_decompressed_bytes: int = MAX_DECOMPRESSED_GPKG_BYTES,
) -> pd.DataFrame:
    """Parse ``.gpkg`` or ``.gpkg.gz`` vector layers via DuckDB Spatial into canonical Silver GIS.

    Streams ``.gpkg.gz`` decompression into a bounded ``TemporaryDirectory`` (cleaned up on exit)
    with a hard size ceiling, filters ``drop_cols`` BEFORE reading/serializing ``properties_json``,
    enumerates spatial layers via ``ST_Read_Meta``, reprojects non-WGS84 layers using
    ``SET geometry_always_xy = true`` + ``ST_Transform(..., 'EPSG:4326', true)``, and emits exact
    ``GEOJSON_FEATURES_COLUMNS`` with ``_gpkg_layer`` provenance inside ``properties_json``.
    """
    import duckdb

    drop_norm = frozenset(normalize_policy_col_name(c) for c in drop_cols if str(c).strip())
    eff_threads = max(1, int(threads))

    with tempfile.TemporaryDirectory(prefix="gpkg_parse_") as td:
        td_root = Path(td)
        if isinstance(path_or_bytes, (bytes, bytearray)):
            raw = bytes(path_or_bytes)
            if not raw:
                return pd.DataFrame(columns=list(GEOJSON_FEATURES_COLUMNS))
            gpkg_path = td_root / "data.gpkg"
            if raw[:2] == b"\x1f\x8b":
                with gzip.GzipFile(fileobj=io.BytesIO(raw)) as gzf, gpkg_path.open("wb") as out_fh:
                    _copy_gzip_stream_bounded(
                        gzf,
                        out_fh,
                        max_bytes=max_decompressed_bytes,
                        context=source_r2_key,
                    )
            else:
                gpkg_path.write_bytes(raw)
        else:
            src_path = Path(path_or_bytes)
            if not src_path.exists():
                raise FileNotFoundError(f"GeoPackage path not found: {src_path}")
            is_gz = src_path.name.lower().endswith(".gz")
            if not is_gz:
                with src_path.open("rb") as fh:
                    is_gz = fh.read(2) == b"\x1f\x8b"
            if is_gz:
                gpkg_path = td_root / "data.gpkg"
                with gzip.open(src_path, "rb") as gzf, gpkg_path.open("wb") as out_fh:
                    _copy_gzip_stream_bounded(
                        gzf,
                        out_fh,
                        max_bytes=max_decompressed_bytes,
                        context=source_r2_key,
                    )
            else:
                gpkg_path = src_path

        src_sql = _sql_quote(str(gpkg_path.resolve()))
        con = duckdb.connect(":memory:")
        rows: list[dict[str, Any]] = []
        repaired_count = 0
        unrepairable_count = 0
        try:
            con.execute(
                f"SET memory_limit = {_sql_quote(memory_limit)};\n"
                f"SET threads = {eff_threads};\n"
                "LOAD spatial;\n"
                "SET geometry_always_xy = true;\n"
            )
            meta_row = con.execute(f"SELECT layers FROM ST_Read_Meta({src_sql})").fetchone()
            raw_layers = (meta_row[0] if meta_row else None) or []
            spatial_layers = [
                ly
                for ly in raw_layers
                if isinstance(ly, dict) and (ly.get("geometry_fields") or [])
            ]
            if not spatial_layers:
                return pd.DataFrame(columns=list(GEOJSON_FEATURES_COLUMNS))
            if layer_name:
                selected_layers = [
                    ly for ly in spatial_layers if str(ly.get("name") or "") == layer_name
                ]
                if not selected_layers:
                    raise ValueError(
                        f"GeoPackage layer {layer_name!r} not found in {source_r2_key}"
                    )
            else:
                selected_layers = spatial_layers

            feat_idx = 0
            for ly in selected_layers:
                ly_name = str(ly.get("name") or "")
                layer_arg = f", layer={_sql_quote(ly_name)}" if ly_name else ""
                read_expr = f"ST_Read({src_sql}{layer_arg})"
                desc_rows = con.execute(f"DESCRIBE SELECT * FROM {read_expr}").fetchall()
                if not desc_rows:
                    continue

                geom_col = ""
                attr_cols: list[str] = []
                for drow in desc_rows:
                    cname = str(drow[0] or "")
                    ctype = str(drow[1] or "").upper()
                    if not geom_col and (
                        ctype.startswith("GEOMETRY") or ctype in ("WKB_BLOB", "GEOMETRY")
                    ):
                        geom_col = cname
                    elif ctype.startswith("GEOMETRY") or ctype in ("BLOB", "WKB_BLOB"):
                        continue
                    elif drop_norm and normalize_policy_col_name(cname) in drop_norm:
                        continue
                    else:
                        attr_cols.append(cname)
                if not geom_col:
                    continue

                src_crs = extract_source_crs_from_meta(ly)
                g_ident = _sql_ident(geom_col)
                raw_g_expr = (
                    f"TRY(ST_Transform(TRY(ST_Force2D({g_ident})), "
                    f"{_sql_quote(src_crs)}, 'EPSG:4326', true))"
                    if src_crs
                    else f"TRY(ST_Force2D({g_ident}))"
                )

                existing_lower = {c.lower() for c in attr_cols}
                geom_alias = "__silver_internal_gpkg_geom"
                while geom_alias.lower() in existing_lower:
                    geom_alias += "_"
                geom_json_alias = "__silver_internal_gpkg_geom_json"
                while geom_json_alias.lower() in existing_lower or geom_json_alias == geom_alias:
                    geom_json_alias += "_"
                status_alias = "__silver_internal_gpkg_status"
                while status_alias.lower() in existing_lower or status_alias in (
                    geom_alias,
                    geom_json_alias,
                ):
                    status_alias += "_"
                raw_g_alias = "__silver_internal_gpkg_raw_g"
                while raw_g_alias.lower() in existing_lower or raw_g_alias in (
                    geom_alias,
                    geom_json_alias,
                    status_alias,
                ):
                    raw_g_alias += "_"
                rep_g_alias = "__silver_internal_gpkg_rep_g"
                while rep_g_alias.lower() in existing_lower or rep_g_alias in (
                    geom_alias,
                    geom_json_alias,
                    status_alias,
                    raw_g_alias,
                ):
                    rep_g_alias += "_"
                geom_json_alias_ident = _sql_ident(geom_json_alias)
                status_alias_ident = _sql_ident(status_alias)
                raw_g_ident = _sql_ident(raw_g_alias)
                rep_g_ident = _sql_ident(rep_g_alias)

                select_attrs = ", ".join(_sql_ident(c) for c in attr_cols)
                select_prefix = f"{select_attrs}, " if select_attrs else ""
                query = (
                    f"WITH raw AS ("
                    f"  SELECT {select_prefix}"
                    f"    ({g_ident} IS NULL OR ST_IsEmpty({g_ident})) AS __orig_empty, "
                    f"    CASE WHEN {g_ident} IS NULL OR ST_IsEmpty({g_ident}) "
                    f"         THEN NULL ELSE {raw_g_expr} END AS {raw_g_ident} "
                    f"  FROM {read_expr}"
                    f"), checked AS ("
                    f"  SELECT {select_prefix}__orig_empty, {raw_g_ident}, "
                    f"    ({raw_g_ident} IS NOT NULL AND NOT ST_IsEmpty({raw_g_ident})) "
                    f"AS __has_g, "
                    f"    CASE WHEN {raw_g_ident} IS NOT NULL AND NOT ST_IsEmpty({raw_g_ident}) "
                    f"         THEN COALESCE(TRY(ST_IsValid({raw_g_ident})), FALSE) "
                    f"         ELSE FALSE END AS __is_val "
                    f"  FROM raw"
                    f"), repaired AS ("
                    f"  SELECT {select_prefix}__orig_empty, {raw_g_ident}, __has_g, __is_val, "
                    f"    CASE WHEN __has_g AND NOT __is_val "
                    f"         THEN TRY(ST_MakeValid({raw_g_ident})) ELSE NULL END "
                    f"         AS {rep_g_ident} "
                    f"  FROM checked"
                    f"), classified AS ("
                    f"  SELECT {select_prefix}__orig_empty, {raw_g_ident}, __is_val, "
                    f"{rep_g_ident}, "
                    f"    ({rep_g_ident} IS NOT NULL AND NOT ST_IsEmpty({rep_g_ident}) "
                    f"     AND COALESCE(TRY(ST_IsValid({rep_g_ident})), FALSE)) AS __rep_ok "
                    f"  FROM repaired"
                    f") "
                    f"SELECT {select_prefix}"
                    f"CASE "
                    f"  WHEN __is_val THEN CAST(ST_AsGeoJSON({raw_g_ident}) AS VARCHAR) "
                    f"  WHEN __rep_ok THEN CAST(ST_AsGeoJSON({rep_g_ident}) AS VARCHAR) "
                    f"  ELSE '{{}}' "
                    f"END AS {geom_json_alias_ident}, "
                    f"CASE "
                    f"  WHEN __orig_empty THEN 'empty' "
                    f"  WHEN __is_val THEN 'valid' "
                    f"  WHEN __rep_ok THEN 'repaired' "
                    f"  ELSE 'unrepairable' "
                    f"END AS {status_alias_ident} "
                    f"FROM classified"
                )
                lower_attr_map = {c.lower(): idx for idx, c in enumerate(attr_cols)}
                fid_pos = next(
                    (
                        lower_attr_map[cand]
                        for cand in _GPKG_FID_CANDIDATES
                        if cand in lower_attr_map
                    ),
                    None,
                )

                cur = con.execute(query)
                while True:
                    chunk = cur.fetchmany(4096)
                    if not chunk:
                        break
                    for rec in chunk:
                        status_val = str(rec[-1] or "")
                        if status_val == "repaired":
                            repaired_count += 1
                        elif status_val == "unrepairable":
                            unrepairable_count += 1
                            continue
                        geom_str = rec[-2]
                        geom_obj: dict[str, Any] = {}
                        if geom_str:
                            try:
                                parsed_g = json.loads(geom_str)
                                if isinstance(parsed_g, dict):
                                    geom_obj = parsed_g
                            except json.JSONDecodeError:
                                geom_obj = {}
                        props: dict[str, Any] = {
                            c: _json_safe_prop_val(rec[i]) for i, c in enumerate(attr_cols)
                        }
                        if ly_name:
                            props["_gpkg_layer"] = ly_name
                        fid_val = ""
                        if fid_pos is not None and rec[fid_pos] is not None:
                            fid_val = str(rec[fid_pos]).strip()
                        rows.append(
                            _build_geojson_feature_row(
                                source_r2_key=source_r2_key,
                                source_sha256=source_sha256,
                                feature_index=feat_idx,
                                feature_id=fid_val,
                                geom=geom_obj,
                                properties=props,
                            )
                        )
                        feat_idx += 1
        except ValueError:
            raise
        except Exception as exc:
            raise RuntimeError(
                f"DuckDB spatial GeoPackage read failed for {source_r2_key!r}: {exc}"
            ) from exc
        finally:
            con.close()

    if not rows:
        out_df = pd.DataFrame(columns=list(GEOJSON_FEATURES_COLUMNS))
    else:
        out_df = pd.DataFrame(rows, columns=list(GEOJSON_FEATURES_COLUMNS))
    if repaired_count > 0:
        out_df.attrs["repaired_invalid_geometries"] = repaired_count
    if unrepairable_count > 0:
        out_df.attrs["dropped_unrepairable_geometries"] = unrepairable_count
    return out_df


__all__ = [
    "GEOJSON_FEATURES_ARROW_SCHEMA",
    "GEOJSON_FEATURES_COLUMNS",
    "US_STATE_BBOXES",
    "_iter_geom_coords",
    "compute_antimeridian_safe_centroid",
    "deduplicate_gis_features",
    "detect_arcgis_truncation",
    "extract_geojson_crs",
    "extract_source_crs_from_meta",
    "normalize_crs_string",
    "parse_geojson_features",
    "parse_geopackage_features",
    "reproject_geojson_geometries_duckdb",
    "validate_and_repair_geojson_geometries_duckdb",
    "validate_state_bbox",
]
