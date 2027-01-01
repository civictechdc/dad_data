"""Check the offline RefSpec bundle against the partner schema."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

import export_partner_churn as kit

KIT_DIR = Path(__file__).resolve().parents[1]

# Vendored canonical RefSpec identifier definitions bundle (Formspec Labs LLC, CC BY 4.0).
REFSPEC_BUNDLE_PATH = KIT_DIR.parents[1] / "tests" / "fixtures" / "definitions-bundle.v1.json"
REFSPEC_BUNDLE_SHA256 = "cce56c00320e86a4ba9325e2aa143a3315c3ed9547aaadaf880ff1d6e0c67e39"


def _load_pinned_refspec_definitions(
    bundle_path: Path,
    expected_sha256: str,
) -> dict[str, dict[str, object]]:
    """Load and SHA-256 verify RefSpec definitions-bundle.v1.json using only stdlib."""
    data = bundle_path.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected_sha256.lower():
        raise ValueError(f"{bundle_path} differs from the pinned SHA-256")
    doc = json.loads(data)
    if not isinstance(doc, dict) or "schemaVersion" not in doc:
        raise ValueError("Definitions bundle is missing schemaVersion")
    if (
        not isinstance(doc["schemaVersion"], int)
        or isinstance(doc["schemaVersion"], bool)
        or doc["schemaVersion"] != 1
    ):
        raise ValueError("Unsupported definitions bundle version")
    definitions = doc.get("definitions")
    if not isinstance(definitions, dict):
        raise ValueError("Definitions bundle is missing definitions object")
    return definitions


def _verify_partner_kit_concepts_against_bundle(
    bundle_path: Path,
    expected_sha256: str,
    concept_defs: dict[str, dict[str, object]],
    mapping: dict[str, str],
) -> None:
    """Verify Partner Kit geography concept dicts against the pinned RefSpec bundle."""
    definitions = _load_pinned_refspec_definitions(bundle_path, expected_sha256)
    for col_name, ref_id in mapping.items():
        if ref_id not in definitions:
            raise ValueError(f"Definition {ref_id!r} is missing from the pinned RefSpec bundle")
        if col_name not in concept_defs:
            raise ValueError(f"Partner Kit concept {col_name!r} is missing")
        ref = definitions[ref_id]
        cprops = {
            (str(cp["vendor"]), str(cp["property"])): cp["value"]
            for cp in ref.get("customProperties", ())
            if isinstance(cp, dict)
        }
        local = concept_defs[col_name]
        expected_opts = ref.get("logicalTypeOptions")
        if not isinstance(expected_opts, dict) or not isinstance(expected_opts.get("pattern"), str):
            raise ValueError(f"Definition {ref_id!r} is missing logicalTypeOptions.pattern")
        expected_pattern = expected_opts["pattern"]
        for bad_tok in (r"\d", r"\w", r"\s", "(?=", "(?!", "(?<="):
            if bad_tok in expected_pattern:
                raise ValueError(f"Non-RE2 token {bad_tok!r} in {ref_id}")
        if local["urn"] != cprops[("ddk", "concept")]:
            raise ValueError(f"{col_name} URN drifted from {ref_id}")
        if local["kind"] != cprops[("ddk", "conceptKind")]:
            raise ValueError(f"{col_name} kind drifted from {ref_id}")
        if local["pattern"] != expected_pattern:
            raise ValueError(f"{col_name} pattern drifted from {ref_id}")
        if local["description"] != ref["description"]:
            raise ValueError(f"{col_name} description drifted from {ref_id}")


def test_partner_kit_concept_defs_match_refspec_geo_iris() -> None:
    """Partner kit ODCS concepts match pinned RefSpec definitions-bundle.v1.json via stdlib."""
    if not REFSPEC_BUNDLE_PATH.is_file():
        pytest.skip("Standalone partner-kit checkout outside eavs_clc monorepo")
    _verify_partner_kit_concepts_against_bundle(
        REFSPEC_BUNDLE_PATH,
        REFSPEC_BUNDLE_SHA256,
        kit._CONCEPT_DEFS,
        {
            "State_Abbr": "state-abbr",
            "county_fips_2022": "county-fips-2022",
        },
    )


def test_partner_kit_refspec_bundle_rejects_drift_and_tampering(tmp_path: Path) -> None:
    """Partner Kit RefSpec parity check fails closed on drift, tampering, and missing IDs."""
    if not REFSPEC_BUNDLE_PATH.is_file():
        pytest.skip("Standalone partner-kit checkout outside eavs_clc monorepo")
    drifted = {
        **kit._CONCEPT_DEFS,
        "county_fips_2022": {
            **kit._CONCEPT_DEFS["county_fips_2022"],
            "pattern": r"^[0-9]{4}$",
        },
    }
    with pytest.raises(ValueError, match="county_fips_2022 pattern drifted"):
        _verify_partner_kit_concepts_against_bundle(
            REFSPEC_BUNDLE_PATH,
            REFSPEC_BUNDLE_SHA256,
            drifted,
            {"county_fips_2022": "county-fips-2022"},
        )
    with pytest.raises(ValueError, match="SHA-256"):
        _verify_partner_kit_concepts_against_bundle(
            REFSPEC_BUNDLE_PATH,
            "0" * 64,
            kit._CONCEPT_DEFS,
            {"State_Abbr": "state-abbr"},
        )
    with pytest.raises(ValueError, match="missing from the pinned RefSpec bundle"):
        _verify_partner_kit_concepts_against_bundle(
            REFSPEC_BUNDLE_PATH,
            REFSPEC_BUNDLE_SHA256,
            kit._CONCEPT_DEFS,
            {"State_Abbr": "nonexistent-refspec-id"},
        )
    for bad_payload, expected_msg in (
        ({"definitions": {}}, "schemaVersion"),
        ({"schemaVersion": True, "definitions": {}}, "Unsupported definitions bundle version"),
        ({"schemaVersion": 1.0, "definitions": {}}, "Unsupported definitions bundle version"),
    ):
        bad_bundle = tmp_path / "bad-bundle.json"
        raw = json.dumps(bad_payload).encode()
        bad_bundle.write_bytes(raw)
        with pytest.raises(ValueError, match=expected_msg):
            _load_pinned_refspec_definitions(bad_bundle, hashlib.sha256(raw).hexdigest())
