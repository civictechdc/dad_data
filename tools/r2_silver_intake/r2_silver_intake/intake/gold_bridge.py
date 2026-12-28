"""Canonical Silver-to-Gold bridge facade re-exporting trust, geo, and CVR dedup APIs.

Delegates to cohesive sibling modules with zero R2 network calls.
"""

from __future__ import annotations

from r2_silver_intake.intake.gold_bridge_dedup import (
    VALID_RESIDUAL_MODES,
    CvrDedupDecision,
    CvrKeyCandidate,
    classify_residual_reporting_mode,
    is_partial_cvr_coverage,
    select_canonical_cvr_keys,
)
from r2_silver_intake.intake.gold_bridge_dedup import _split_guard_token as _split_guard_token
from r2_silver_intake.intake.gold_bridge_geo import SilverGeoResolution, resolve_silver_geo
from r2_silver_intake.intake.gold_bridge_geo_tables import (
    CURATED_GEO_PATH_OVERRIDES,
    load_default_county_crosswalk,
    normalize_county_key,
)
from r2_silver_intake.intake.gold_bridge_trust import (
    LEGACY_SOURCE_TRUST_MAP,
    VALID_SOURCE_TRUST_VALUES,
    enforce_trust_reconciliation,
    infer_source_trust,
    normalize_trust_columns,
)

__all__ = [
    "CURATED_GEO_PATH_OVERRIDES",
    "CvrDedupDecision",
    "CvrKeyCandidate",
    "LEGACY_SOURCE_TRUST_MAP",
    "SilverGeoResolution",
    "VALID_RESIDUAL_MODES",
    "VALID_SOURCE_TRUST_VALUES",
    "classify_residual_reporting_mode",
    "enforce_trust_reconciliation",
    "infer_source_trust",
    "is_partial_cvr_coverage",
    "load_default_county_crosswalk",
    "normalize_county_key",
    "normalize_trust_columns",
    "resolve_silver_geo",
    "select_canonical_cvr_keys",
]
