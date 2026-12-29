"""Standalone 2D k>=11 disclosure-controlled Ring-1 voter-panel rollup exporter.

Stdlib + DuckDB + PyArrow + Pandas/NumPy only; zero R2/network side effects and zero
voter-level PII output. Produces zero-double-count incremental panel-only rollups for
Washoe County NV, Maine absentee, and Utah NVRA local Ring-1 panels.
"""

from __future__ import annotations

from tools.panel_k11_rollups.exporters import (
    DEFAULT_CACHE_DIR,
    DEFAULT_PANEL_DIR,
    PanelExportArtifact,
    PanelExportSummary,
    export_all_local_panels,
    export_me_absentee_incremental_rollups,
    export_nv_washoe_rollups,
    export_ut_nvra_incremental_rollups,
)
from tools.panel_k11_rollups.suppression import (
    K_SUPPRESSION_THRESHOLD,
    OPAQUE_SUPPRESSION_TOKEN,
    ROLLOVER_LABEL,
    assert_zero_pii_columns,
    suppress_2d_k11,
    validate_k_threshold,
)

__all__ = [
    "DEFAULT_CACHE_DIR",
    "DEFAULT_PANEL_DIR",
    "K_SUPPRESSION_THRESHOLD",
    "OPAQUE_SUPPRESSION_TOKEN",
    "ROLLOVER_LABEL",
    "PanelExportArtifact",
    "PanelExportSummary",
    "assert_zero_pii_columns",
    "export_all_local_panels",
    "export_me_absentee_incremental_rollups",
    "export_nv_washoe_rollups",
    "export_ut_nvra_incremental_rollups",
    "suppress_2d_k11",
    "validate_k_threshold",
]
