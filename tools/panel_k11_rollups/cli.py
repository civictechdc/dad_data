"""CLI entrypoint for standalone 2D k>=11 Ring-1 panel rollup exports.

Outputs aggregate JSON summary receipts only (zero voter-level rows, zero raw small counts).
Exit codes: 0 (success), 1 (domain/suppression/input failure), 2 (usage error).
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from dataclasses import asdict
import json
from pathlib import Path
import sys

from tools.panel_k11_rollups.exporters import (
    DEFAULT_CACHE_DIR,
    DEFAULT_PANEL_DIR,
    export_all_local_panels,
)
from tools.panel_k11_rollups.suppression import K_SUPPRESSION_THRESHOLD, validate_k_threshold


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="panel-k11-rollups",
        description="Export zero-PII 2D k>=11 rollups for local NV, ME, and UT Ring-1 panels.",
    )
    parser.add_argument(
        "--panel-dir",
        type=Path,
        default=DEFAULT_PANEL_DIR,
        help="Directory holding nv_washoe_mail_panel, me_absentee_panel, and ut_nvra_panel Parquets.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_CACHE_DIR,
        help="Output directory for k>=11 Parquets (defaults to cache directory outside git).",
    )
    parser.add_argument(
        "--threshold",
        type=int,
        default=K_SUPPRESSION_THRESHOLD,
        help="Minimum disclosure-control threshold k (must be >= 11).",
    )
    args = parser.parse_args(argv)
    try:
        threshold = validate_k_threshold(args.threshold)
        summary = export_all_local_panels(args.panel_dir, args.output_dir, threshold=threshold)
    except (FileNotFoundError, TypeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    receipt = {
        "threshold": threshold,
        "artifact_count": len(summary.artifacts),
        "artifacts": [
            {**asdict(art), "output_path": str(art.output_path)} for art in summary.artifacts
        ],
    }
    print(json.dumps(receipt, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
