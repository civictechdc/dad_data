"""Publish the reviewed reuse notices without replacing the catalog's own metadata."""

from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import warnings

DISCOVERY = "urn:ddk:publisher:discovery"
ASSEMBLY = "urn:ddk:catalog:assembly"
TECHNICAL = "Publisher technical notes, part "
EARLIER_TECHNICAL = "Earlier " + TECHNICAL
EARLIER_NOTES = "Notes from earlier releases. They may no longer hold."
LONG_NOTE = "Read the full publisher warning about these figures."
MAX_DISCOVERY_BYTES = 512 * 1024
WARNING_RATIO = 0.85


def reviewed_discovery(root: Path, project: dict, expected_sha256: str) -> dict:
    """The D3 grant authorizes one extension. DDK generates the rest of the public policy."""
    grant = json.loads((root / "eavs-clc.policy_grant.json").read_bytes())
    if grant != {
        "identifiers": [project["id"]],
        "projectExtensions": [{"project": project, "extensions": [DISCOVERY]}],
    }:
        raise ValueError("Missing or changed election discovery grant")
    raw = (root / "eavs-clc.discovery.json").read_bytes()
    if sha256(raw).hexdigest() != expected_sha256:
        raise ValueError("Election terms or holds changed. Restore the reviewed discovery file.")
    return json.loads(raw)


def technical_notes(record: dict) -> str:
    return "".join(
        item["details"]
        for item in record.get("cautions", [])
        if item["summary"].startswith(TECHNICAL)
    )


def _source_notes(publishers: list[dict]) -> list[dict]:
    """Keep source terms readable, including credits beyond the first 20."""
    notes = []
    for start in range(0, len(publishers), 10):
        group = publishers[start : start + 10]
        lines, links = [], []
        for source in group:
            license = source.get("license")
            terms = f" — {license['name']}" if license else ""
            if license and "url" in license:
                terms += " " + license["url"]
            lines.append(source["name"] + terms)
            if "url" in source:
                links.append({"label": source["name"], "url": source["url"]})
        summary = (
            f"Source terms for publishers {start + 1}–{start + len(group)}. "
            "Check each source before reuse."
        )
        if start == 0 and len(publishers) > 20:
            summary += " The remaining publishers are listed in the source notes."
        note = {"summary": summary, "details": "\n".join(lines)}
        if links:
            note["evidence"] = links
        notes.append(note)
    return notes


def _public_record(record: dict) -> dict:
    """Translate legacy election fields into the viewer's bounded v1 cautions (D2)."""
    result = record.copy()
    cautions = []
    for warning in record.get("cautions", []):
        if len(warning["summary"]) > 256:
            if "details" in warning:
                raise ValueError("Review the long election warning before publishing")
            warning = warning | {
                "summary": LONG_NOTE,
                "details": warning["summary"],
            }
        cautions.append(warning)
    publishers = record.get("publishers", [])
    # D36 accepts only names and URLs on a credit. The site reads the licenses
    # and overflow credits from these notes. add_sources also cites our license.
    result.pop("license", None)
    if len(publishers) > 20 or any("license" in p for p in publishers):
        result["publishers"] = [
            {k: v for k, v in p.items() if k != "license"} for p in publishers[:20]
        ]
        cautions.extend(note for note in _source_notes(publishers) if note not in cautions)
    text = result.pop("technicalNotes", "")
    if text.strip():
        for start in range(0, len(text), 3900):
            cautions.append(
                {
                    "summary": f"{TECHNICAL}{1 + start // 3900}.",
                    "details": text[start : start + 3900],
                }
            )
    if cautions:
        result["cautions"] = cautions
    return result


def _carry_forward(record: dict, previous: dict) -> None:
    """Keep prior disclosures distinct from the current notes when table wording changes."""
    old = _public_record(previous)
    for publisher in old.get("publishers", []):
        if publisher not in record.setdefault("publishers", []):
            record["publishers"].append(publisher)
    cautions = record.setdefault("cautions", [])
    has_current_notes = bool(technical_notes(record).strip())
    earlier = []
    for item in old.get("cautions", []):
        summary = item.get("summary", "")
        # Replace superseded technical notes instead of stacking prior releases' copies
        # against the 512 KiB D1 viewer metadata cap; earlier releases stay archived in R2.
        if has_current_notes and summary.startswith((TECHNICAL, EARLIER_TECHNICAL)):
            continue
        if item in cautions:
            continue
        # Replaced notes can contradict the current ones, so they stand together and say so.
        if summary == EARLIER_NOTES:
            earlier += item.get("details", "").splitlines()
        elif item.keys() == {"summary"} or (
            summary == LONG_NOTE and item.keys() == {"summary", "details"}
        ):
            earlier.append(item.get("details", summary))
        else:
            cautions.append(item)
    now = " ".join(
        item.get("details", item["summary"])
        for item in cautions
        if item.keys() == {"summary"}
        or (item.get("summary") == LONG_NOTE and item.keys() == {"summary", "details"})
    )
    earlier = [note for note in dict.fromkeys(earlier) if note.strip() and note not in now]
    while len("\n".join(earlier)) > 3900:
        earlier.pop()  # the oldest; each release's own catalog keeps them
    if earlier:
        cautions.append({"summary": EARLIER_NOTES, "details": "\n".join(earlier)})
    if old.get("citation") and old["citation"] != record.get("citation"):
        note = {"summary": "Earlier publisher citation.", "details": old["citation"]["text"]}
        if note not in cautions:
            cautions.append(note)
    if (
        len(record.get("publishers", [])) > 20
        or len(cautions) > 20
        or any(len(item.get("details", "")) > 4096 for item in cautions)
    ):
        raise ValueError(
            f"Review the length of the election notices for {record['target']['datasetId']}"
        )


def apply_review(discovery: dict, review: dict, previous: dict[str, dict]) -> dict:
    """Only the first, pre-D36 catalog may lack the explicit exceptions."""
    defaults = discovery.get("defaults", {})
    terms = review["defaults"]["terms"]
    if "terms" in defaults and defaults["terms"] != terms:
        raise ValueError("Election default terms changed. Review before publishing.")
    remaining = {r["target"]["datasetId"]: r for r in review["records"]}
    compilations = {
        term["url"]: term
        for item in review["records"]
        for term in item.get("terms", [])
        if term["scope"] == "derivedView" and "url" in term
    }
    records = []
    seen = set()
    for current in discovery["records"]:
        record = _public_record(current)
        target = record["target"]
        if target["kind"] != "dataset":
            records.append(record)
            continue
        key = target["datasetId"]
        if key in seen:
            raise ValueError(f"Duplicate discovery record for {key}")
        seen.add(key)
        approved = remaining.pop(key, None)
        if approved is not None:
            expected = approved["target"]
            # DDK rebinds sourceSha256 whenever a contract changes, never the contract identity.
            defn = target.get("definition")
            digest = defn.get("sourceSha256") if isinstance(defn, dict) else None
            if (
                isinstance(digest, str)
                and len(digest) == 64
                and all(ch in "0123456789abcdef" for ch in digest)
            ):
                expected = expected | {
                    "definition": expected["definition"] | {"sourceSha256": digest}
                }
            if target != expected:
                raise ValueError(f"Review the changed election definition for {key}")
            # Even an empty list explicitly blocks inheritance in the viewer.
            if ("terms" in defaults or "terms" in record) and record.get(
                "terms", ()
            ) != approved.get("terms", ()):
                raise ValueError(f"Missing or changed election terms for {key}")
            if "terms" in approved:
                record["terms"] = approved["terms"]
            for notice in approved.get("unknowns", []):
                if notice not in record.setdefault("unknowns", []):
                    record["unknowns"].append(notice)
        elif "license" in current:
            # New compilations inherit the restrictive data default. D36 replaces
            # the entire list on override, so retain it alongside the reviewed license.
            compiled = compilations.get(current["license"].get("url"))
            if compiled is None:
                raise ValueError(f"Review the compilation license for {key}")
            expected_terms = [*terms, compiled]
            if "terms" in current and current["terms"] != expected_terms:
                raise ValueError(f"Review new election terms for {key}")
            record["terms"] = expected_terms
        elif "terms" in current:
            raise ValueError(f"Review new election terms for {key}")
        _carry_forward(record, previous[key])
        records.append(record)
    if remaining:
        raise ValueError(f"Missing reviewed election datasets: {sorted(remaining)}")
    result = discovery | {"defaults": defaults | {"terms": terms}, "records": records}
    _check_size(result)
    return result


def discovery_size_bytes(discovery: dict) -> int:
    # D1 measures compact JSON in UTF-8. DDK can add bindings after the first check.
    return len(json.dumps(discovery, ensure_ascii=False, separators=(",", ":")).encode())


def check_size_budget(
    discovery: dict, *, limit: int = MAX_DISCOVERY_BYTES, warning_ratio: float = WARNING_RATIO
) -> dict[str, int | float | bool]:
    if limit <= 0:
        raise ValueError(f"Invalid discovery size limit: {limit}")
    size = discovery_size_bytes(discovery)
    ratio = size / limit
    exceeded = size > limit
    return {
        "bytes": size,
        "limit": limit,
        "ratio": ratio,
        "warning": not exceeded and ratio >= warning_ratio,
        "exceeded": exceeded,
    }


def _check_size(discovery: dict) -> dict[str, int | float | bool]:
    report = check_size_budget(discovery)
    if report["exceeded"]:
        raise ValueError("Election discovery exceeds the viewer's metadata limit")
    if report["warning"]:
        warnings.warn(
            f"Election discovery is at {report['bytes']:,} / {report['limit']:,} bytes "
            f"({report['ratio'] * 100:.1f}%); approaching the 512 KiB viewer metadata limit.",
            UserWarning,
            stacklevel=2,
        )
    return report


def check_disclosure(catalog_dir: Path, descriptor: dict) -> None:
    """Check the actual public grant and exceptions before the first upload."""
    catalog = json.loads((catalog_dir / "catalog.ddk.json").read_bytes())
    project = {"id": descriptor["project_id"], "version": descriptor["version"]}
    rows = catalog["extensions"][ASSEMBLY]["projectExtensions"]
    roots = [
        row["extensions"] for row in rows if row["namespace"] == "" and row["project"] == project
    ]
    if catalog["project"] != project or len(roots) != 1 or DISCOVERY not in roots[0]:
        raise ValueError("DDK withheld the election discovery grant")
    actual = roots[0][DISCOVERY]
    _check_size(actual)
    expected = deepcopy(descriptor["extensions"][DISCOVERY])
    definitions = {d["id"]: d["definition"] for d in catalog["datasets"]}
    # DDK binds records and guide links to the same final definitions after adding concepts.
    entries = list(expected["records"])
    for guide in expected.get("guides", []):
        entries.extend(guide.get("links", []))
    for entry in entries:
        target = entry["target"]
        if target["kind"] == "dataset":
            definition = definitions[target["datasetId"]]
            binding = {k: definition[k] for k in ("contractId", "version", "object")}
            binding["sourceSha256"] = definition["source"]["sha256"]
            target["definition"] = binding

    # In Python True equals 1, but the viewer rejects a boolean schemaVersion.
    version = actual.get("schemaVersion")
    if (
        version != 1
        or isinstance(version, bool)
        or actual.keys() - {"schemaVersion", "defaults", "records", "guides", "workflows"}
        or actual != expected
    ):
        raise ValueError("DDK changed the election discovery notices")
