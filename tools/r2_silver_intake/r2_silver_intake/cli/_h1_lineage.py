"""Read and reconcile the lineage of pre-normalized Parquet inputs."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import json
from pathlib import Path
from typing import Any

import pandas as pd

from r2_silver_intake.cli import (
    R2Client,
    assert_no_private_leaks,
    extract_receipt_shas,
)
from r2_silver_intake.cli._audit_context import _contains_silver_private
from r2_silver_intake.cli._h1_sources import (
    _SHA256_LOWER_HEX_RE,
    DEFAULT_RECEIPT_MAX_BYTES,
    _extract_r2_key_from_url,
    _is_r2_not_found_error,
)
from r2_silver_intake.common import receipt_path_for


def _parse_catalog_columns(raw: Any) -> list[str]:
    if isinstance(raw, (list, tuple)):
        return [str(x) for x in raw if x is not None and str(x).strip()]
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return [str(x) for x in parsed if x is not None and str(x).strip()]
        except json.JSONDecodeError:
            return []
    return []


def _clean_str(val: Any) -> str:
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return ""
    s = str(val).strip()
    return "" if s.lower() == "nan" else s


def _sanitize_public_url_list(urls: Sequence[Any], *, max_items: int = 200) -> list[str]:
    clean: list[str] = []
    seen: set[str] = set()
    for item in urls:
        s = _clean_str(item)
        if not s or _contains_silver_private(s):
            continue
        try:
            assert_no_private_leaks(s, label="source_url")
        except ValueError:
            continue
        if s not in seen:
            seen.add(s)
            clean.append(s)
            if len(clean) >= max_items:
                break
    return clean


def _load_lineage_index(lineage_json_path: Path | None) -> dict[str, Any]:
    """Build suffix/exact/basename lookup maps from ``parquet_to_raw_lineage.v1.json``."""
    index: dict[str, Any] = {
        "exact": {},
        "suffix": {},
        "ambiguous_suffixes": set(),
        "basename": {},
        "ambiguous_basenames": set(),
    }
    if lineage_json_path is None or not lineage_json_path.is_file():
        return index

    def _register_suffix(suf: str, entry: dict[str, Any]) -> None:
        if not suf:
            return
        existing = index["suffix"].get(suf)
        if existing is not None and existing["dataset_key"] != entry["dataset_key"]:
            index["ambiguous_suffixes"].add(suf)
        else:
            index["suffix"][suf] = entry

    doc = json.loads(lineage_json_path.read_text(encoding="utf-8"))
    raw_datasets = doc.get("datasets") if isinstance(doc, Mapping) else None
    pairs: list[tuple[str, Mapping[str, Any]]] = []
    if isinstance(raw_datasets, Mapping):
        for dk, dv in raw_datasets.items():
            if isinstance(dv, Mapping):
                pairs.append((str(dk).strip(), dv))
    elif isinstance(raw_datasets, list):
        for idx, item in enumerate(raw_datasets):
            if isinstance(item, Mapping):
                dk = _clean_str(
                    item.get("dataset_key")
                    or item.get("r2_key")
                    or item.get("artifact")
                    or f"dataset_{idx}"
                )
                pairs.append((dk, item))

    for dk, rec in pairs:
        entry = {"dataset_key": dk, "record": rec}
        if dk:
            index["exact"][dk] = entry
            if ":" in dk:
                prefix, rest = dk.split(":", 1)
                rest_clean = rest.strip().lstrip("/")
                if rest_clean:
                    _register_suffix(rest_clean, entry)
                    if prefix.strip():
                        _register_suffix(f"{prefix.strip()}/{rest_clean}", entry)
                        _register_suffix(f"companions-cache/{prefix.strip()}/{rest_clean}", entry)
        for field in ("r2_key", "parquet_r2_key", "artifact"):
            val = _clean_str(rec.get(field))
            if val:
                index["exact"][val] = entry
                _register_suffix(val.lstrip("/"), entry)

        basenames: set[str] = set()
        if dk:
            tail = dk.split(":", 1)[-1]
            basenames.add(Path(tail).name)
        for field in ("r2_key", "parquet_r2_key", "artifact"):
            val = _clean_str(rec.get(field))
            if val:
                basenames.add(Path(val).name)
        for bn in basenames:
            if not bn or not bn.endswith(".parquet"):
                continue
            if bn in index["basename"] and index["basename"][bn]["dataset_key"] != dk:
                index["ambiguous_basenames"].add(bn)
            else:
                index["basename"][bn] = entry
    return index


def _match_lineage_entry(
    r2_key: str,
    lineage_index: Mapping[str, Any],
) -> dict[str, Any] | None:
    if not lineage_index or not r2_key:
        return None
    exact: Mapping[str, Any] = lineage_index.get("exact") or {}
    suffix_map: Mapping[str, Any] = lineage_index.get("suffix") or {}
    ambiguous_suffixes: set[str] = lineage_index.get("ambiguous_suffixes") or set()
    basename_map: Mapping[str, Any] = lineage_index.get("basename") or {}
    ambiguous: set[str] = lineage_index.get("ambiguous_basenames") or set()

    if r2_key in exact:
        return dict(exact[r2_key])
    stripped = r2_key.removeprefix("companions-cache/")
    for cand in (
        r2_key,
        stripped,
        stripped.removeprefix("eavs_big_harvests/"),
    ):
        if cand in exact:
            return dict(exact[cand])
        if cand in suffix_map and cand not in ambiguous_suffixes:
            return dict(suffix_map[cand])
    if r2_key.startswith("companions-cache/") and "/" in stripped:
        head, tail = stripped.split("/", 1)
        colon_key = f"{head}:{tail}"
        if colon_key in exact:
            return dict(exact[colon_key])

    best_match: dict[str, Any] | None = None
    best_len = 0
    for suf, entry in suffix_map.items():
        if suf in ambiguous_suffixes:
            continue
        if len(suf) > best_len and (r2_key == suf or r2_key.endswith("/" + suf)):
            best_len = len(suf)
            best_match = dict(entry)
    if best_match is not None:
        return best_match

    bn = Path(r2_key).name
    if bn in basename_map and bn not in ambiguous:
        return dict(basename_map[bn])
    return None


def _extract_lineage_provenance(
    lineage_match: Mapping[str, Any] | None,
    *,
    bucket: str,
) -> dict[str, Any]:
    """Extract clean ``raw_r2_keys``, ``source_urls``, ``trace_status``, and SHA counts."""
    if not isinstance(lineage_match, Mapping):
        return {
            "lineage_dataset_key": "",
            "trace_status": "",
            "raw_r2_keys": [],
            "source_urls": [],
            "raw_sha_count": 0,
        }
    rec = lineage_match.get("record")
    if not isinstance(rec, Mapping):
        rec = {}
    dataset_key = _clean_str(lineage_match.get("dataset_key"))
    trace_status = _clean_str(rec.get("trace_status"))

    raw_keys: set[str] = set()
    urls: list[str] = []
    sha_keys: set[str] = set()

    for u in rec.get("source_urls") or ():
        us = _clean_str(u)
        if us:
            urls.append(us)
            rk_u = _extract_r2_key_from_url(us)
            if rk_u:
                raw_keys.add(rk_u)

    for field in ("raw_sources", "direct_inputs", "raw_inputs"):
        items = rec.get(field)
        if not isinstance(items, list):
            continue
        for item in items:
            if isinstance(item, str):
                s = item.strip()
                if not s or _contains_silver_private(s):
                    continue
                if s.startswith(("http://", "https://", "r2://")):
                    urls.append(s)
                    rk_u = _extract_r2_key_from_url(s)
                    if rk_u:
                        raw_keys.add(rk_u)
                else:
                    try:
                        assert_no_private_leaks(s, label="lineage_raw_source")
                    except ValueError:
                        continue
                    raw_keys.add(s)
            elif isinstance(item, Mapping):
                for kf in ("r2_key", "raw_r2_key", "key"):
                    kv = _clean_str(item.get(kf))
                    if kv and not _contains_silver_private(kv):
                        try:
                            assert_no_private_leaks(kv, label="lineage_r2_key")
                        except ValueError:
                            continue
                        raw_keys.add(kv)
                for uf in ("source_url", "url"):
                    uv = _clean_str(item.get(uf))
                    if uv:
                        urls.append(uv)
                        rk_u = _extract_r2_key_from_url(uv)
                        if rk_u:
                            raw_keys.add(rk_u)
                for sf in ("sha256", "original_sha256"):
                    sv = _clean_str(item.get(sf)).lower()
                    if _SHA256_LOWER_HEX_RE.match(sv):
                        sha_keys.add(sv)

    clean_keys = sorted(raw_keys)
    clean_urls = _sanitize_public_url_list(urls)
    if not clean_urls and clean_keys:
        clean_urls = [f"r2://{bucket}/{rk}" for rk in clean_keys]

    return {
        "lineage_dataset_key": dataset_key,
        "trace_status": trace_status,
        "raw_r2_keys": clean_keys,
        "source_urls": clean_urls,
        "raw_sha_count": len(sha_keys),
    }


def _load_sibling_pre_normalized_receipt(
    *,
    r2_key: str,
    local_path: Path | None,
    client: R2Client | None,
) -> tuple[str | None, dict[str, Any] | None]:
    """Load sibling ``<r2_key>.sha256.json`` from verified ``local_path`` or R2."""
    rec_key = f"{r2_key}.sha256.json"
    if local_path is not None:
        cand = receipt_path_for(local_path)
        if cand.is_file():
            try:
                parsed = json.loads(cand.read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    return rec_key, parsed
            except (OSError, json.JSONDecodeError):
                return None, None

    if client is not None and hasattr(client, "stream_verify_object"):
        try:
            res = client.stream_verify_object(
                rec_key,
                capture_max_bytes=DEFAULT_RECEIPT_MAX_BYTES,
            )
            if res.body is not None:
                parsed = json.loads(res.body.decode("utf-8"))
                if isinstance(parsed, dict):
                    return rec_key, parsed
        except Exception as exc:
            if _is_r2_not_found_error(exc) or isinstance(exc, (KeyError, json.JSONDecodeError)):
                return None, None
            raise
    return None, None


def _extract_pre_normalized_receipt_provenance(
    receipt: Mapping[str, Any] | None,
    *,
    bucket: str,
) -> dict[str, Any]:
    """Extract clean provenance fields from a pre-normalized sibling ``.sha256.json``."""
    if not isinstance(receipt, Mapping):
        return {
            "source_urls": [],
            "raw_r2_keys": [],
            "raw_input_sha256_count": 0,
            "adapter_id": "",
            "parser_version": "",
            "entity_grain": "",
        }
    extra = receipt.get("extra_meta")
    extra_map = extra if isinstance(extra, Mapping) else {}

    raw_keys: set[str] = set()
    raw_shas_all = extract_receipt_shas(dict(receipt))
    for field in ("raw_sha256", "raw_input_sha256"):
        val = receipt.get(field)
        if isinstance(val, Mapping):
            for k, v in val.items():
                ks = _clean_str(k)
                vs = _clean_str(v).lower()
                if ks and not _contains_silver_private(ks):
                    try:
                        assert_no_private_leaks(ks, label="receipt_raw_key")
                    except ValueError:
                        continue
                    raw_keys.add(ks)
                    if _SHA256_LOWER_HEX_RE.match(vs):
                        raw_shas_all[ks] = vs

    single_rk = _clean_str(extra_map.get("source_r2_key"))
    if single_rk and not _contains_silver_private(single_rk):
        try:
            assert_no_private_leaks(single_rk, label="receipt_source_r2_key")
            raw_keys.add(single_rk)
        except ValueError:
            pass
    many_rks = extra_map.get("source_r2_keys")
    if isinstance(many_rks, (list, tuple)):
        for item in many_rks:
            s = _clean_str(item)
            if s and not _contains_silver_private(s):
                try:
                    assert_no_private_leaks(s, label="receipt_source_r2_keys")
                    raw_keys.add(s)
                except ValueError:
                    continue

    raw_urls = receipt.get("source_urls")
    urls = _sanitize_public_url_list(raw_urls if isinstance(raw_urls, list) else [])
    for u in urls:
        rk_u = _extract_r2_key_from_url(u)
        if rk_u:
            raw_keys.add(rk_u)

    clean_keys = sorted(raw_keys)
    if not urls and clean_keys:
        urls = [f"r2://{bucket}/{rk}" for rk in clean_keys if rk.startswith(("raw/", "manifests/"))]

    return {
        "source_urls": urls,
        "raw_r2_keys": clean_keys,
        "raw_input_sha256_count": len(raw_shas_all),
        "adapter_id": _clean_str(receipt.get("adapter_id")),
        "parser_version": _clean_str(receipt.get("parser_version")),
        "entity_grain": _clean_str(receipt.get("entity_grain")),
    }
