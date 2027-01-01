"""Check source versions and compare staged Parquet tables against a published release."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import replace
import json
from pathlib import Path
import tempfile

from ddk.documents import DocumentError
from ddk.platform import ObjectStoragePort
from ddk.table_compare import compare_tables, comparison_diagnostics
import pyarrow.compute as pc
import pyarrow.parquet as pq

from answers import CONTRACTS, ROOT, contract_columns
from answers_io import file_sha256
from publish_catalog import SITE
from publish_gates import validate_acceptance_caps

EXPECTED = ROOT / "expected_changes.json"
GROUPS = ("state_abbr", "state_po", "year")  # every value of these must survive, in any case


def unexpected_changes(
    storage: ObjectStoragePort,
    live: dict[str, list],
    files: Iterable[Path],
    live_keys: dict[str, list[str]],
    *,
    expected_path: Path | None = None,
    digests: dict[Path, str] | None = None,
) -> list[str]:
    """Compare with live tables and record each staged file's streamed SHA-256 in `digests`."""
    expected_file = expected_path if expected_path is not None else EXPECTED
    expected = json.loads(expected_file.read_text(encoding="utf-8"))
    if not isinstance(expected, dict):
        return [f"{expected_file.name}: must be a JSON object"]
    file_list = list(files)
    file_stems = {file.stem for file in file_list}
    lines = [
        f"{name}: orphan entry in {expected_file.name} (table is not being updated or is not live)"
        for name in sorted(set(expected) - (file_stems & set(live)))
    ]
    with tempfile.TemporaryDirectory() as folder:
        for file in file_list:
            if file.stem not in live:
                if digests is not None and file not in digests:
                    digests[file] = file_sha256(file)
                print(f"{file.stem} is a new table with {pq.read_metadata(file).num_rows:,} rows.")
                continue
            old = Path(folder) / file.name
            old.write_bytes(storage.get_bytes(live[file.stem][0]["remote_key"]))
            old_names, new_names = pq.read_schema(old).names, pq.read_schema(file).names
            names = [n for n in old_names if n in new_names]
            groups = [name for name in names if name.lower() in GROUPS]
            # Without a key, a table gets only the group checks.
            keys = (
                [c["name"] for c in contract_columns(file.stem) if c.get("primaryKey")]
                if file.stem in CONTRACTS
                else live_keys.get(file.stem, [])
            )
            new = file
            if not set(keys) <= set(names):
                # Compare surviving keyed rows separately from the original, unfiltered groups.
                keys = live_keys.get(file.stem, [])
                missing_old_keys = [name for name in keys if name not in new_names]
                if missing_old_keys:
                    lines.append(
                        f"{file.stem}: removed old key columns {missing_old_keys}; cannot migrate comparison"
                    )
                    keys = []
                else:
                    rows = pq.read_table(file)
                    for name in keys:
                        rows = rows.filter(pc.is_valid(rows[name]))
                    new = Path(folder) / f"new-{file.name}"
                    pq.write_table(rows, new)
            reasons, accepted_digest, caps = None, None, []
            if file.stem in expected:
                if not isinstance(raw_reasons := expected[file.stem], dict):
                    lines.append(f"{file.stem}: expected_changes entry must be a JSON object")
                    continue
                reasons = dict(raw_reasons)
                accepted_digest = reasons.pop("file", None)
                try:
                    reasons, caps = validate_acceptance_caps(file.stem, reasons)
                except (TypeError, ValueError) as error:
                    lines.append(str(error))
                    continue
            try:
                found = compare_tables(old, new, groups=groups, keys=keys, acceptances=reasons)
            except DocumentError as error:
                if reasons is not None and error.code == "IMPACT-DATA-ACCEPT":
                    lines.append(f"{file.stem}: {error}")
                    continue
                raise
            # DDK streams both SHA-256s itself. Keep the digest of the original file,
            # never that of a filtered copy made to compare a migrated key.
            digest = found.candidate_sha256
            if new != file:
                unfiltered = compare_tables(old, file, groups=groups, keys=(), acceptances=reasons)
                digest = unfiltered.candidate_sha256
                if unfiltered.findings or unfiltered.acceptances_expired:
                    lines.append(
                        f"{file.stem}, unfiltered group changes against {unfiltered.base_sha256}:"
                    )
                    lines += [
                        f"  {line['code']}: {line['message']}"
                        for line in comparison_diagnostics(replace(unfiltered, unused=()), file)
                    ]

                def _accept_key(item: object) -> tuple:
                    return (
                        item.rule,
                        item.column,
                        tuple(sorted((item.group or {}).items())),
                        item.reason,
                    )

                seen_pairs = {
                    (
                        finding.rule,
                        finding.column,
                        tuple(sorted((finding.group or {}).items())),
                        _accept_key(matched),
                    )
                    for finding, matched in found.accepted
                }
                merged_accepted = list(found.accepted)
                for pair in unfiltered.accepted:
                    finding, matched = pair
                    key_pair = (
                        finding.rule,
                        finding.column,
                        tuple(sorted((finding.group or {}).items())),
                        _accept_key(matched),
                    )
                    if key_pair not in seen_pairs:
                        seen_pairs.add(key_pair)
                        merged_accepted.append(pair)
                if found.acceptances_expired or unfiltered.acceptances_expired:
                    merged_unused = found.unused
                else:
                    remaining = Counter(_accept_key(item) for item in found.unused) & Counter(
                        _accept_key(item) for item in unfiltered.unused
                    )
                    kept_unused = []
                    for item in found.unused:
                        k = _accept_key(item)
                        if remaining[k] > 0:
                            kept_unused.append(item)
                            remaining[k] -= 1
                    merged_unused = tuple(kept_unused)
                found = replace(
                    found,
                    accepted=tuple(merged_accepted),
                    unused=merged_unused,
                )
            if digests is not None and digests.setdefault(file, digest) != digest:
                lines.append(f"{file.stem}: staged file changed during comparison")
            if reasons is not None and accepted_digest != digest:
                lines.append(f"{file.stem}: its reasons are not for this new file, {digest}")
            if found.accepted:
                # A reason covers a column and a state, not a number, so say how much it covers.
                covered = Counter(reason.reason for _, reason in found.accepted)
                print(f"{file.stem}, changes that have a reason:")
                print(*(f"  {n}: {reason}" for reason, n in covered.most_common()), sep="\n")
                if reasons is not None:
                    raw_accept = reasons.get("accept", [])
                    for idx, cap in enumerate(caps):
                        if cap is not None and idx < len(raw_accept):
                            spec = raw_accept[idx]
                            hits = sum(
                                1
                                for _, matched in found.accepted
                                if matched.rule == spec.get("rule")
                                and matched.reason == spec.get("reason")
                                and matched.column == spec.get("column")
                                and dict(matched.group) == dict(spec.get("group", {}))
                            )
                            if hits > cap:
                                lines.append(
                                    f"{file.stem}: acceptance ({spec.get('reason')}) covered "
                                    f"{hits} findings, exceeding max_affected={cap}"
                                )
            diagnostics = comparison_diagnostics(found, file)
            if found.findings or found.acceptances_expired or found.unused:
                lines.append(f"{file.stem}, against the live file {found.base_sha256}:")
                lines += [f"  {line['code']}: {line['message']}" for line in diagnostics]
    return lines


def old_sources(
    members: Iterable[list[dict]], read: dict[str, str], *, root: Path = ROOT
) -> list[str]:
    """What was made from another version of a table than the release has.

    `read` holds the checksum of each published file that the answer tables were built from.
    """
    all_members = [member for group in members for member in group]
    by_rel = {
        f"{Path(member['url']).parent.name}/{Path(member['url']).name}": member
        for member in all_members
    }
    name_counts = Counter(Path(member["url"]).name for member in all_members)
    released = {
        Path(member["url"]).name: member
        for member in all_members
        if name_counts[Path(member["url"]).name] == 1
    }
    lines: list[str] = []
    for key, digest in sorted(read.items()):
        if key in by_rel:
            if digest != by_rel[key]["sha256"]:
                lines.append(f"the answer tables: {key} {digest}, not {by_rel[key]['sha256']}")
        elif name_counts[key] > 1:
            lines.append(
                f"the answer tables: {key} matches multiple released tables; qualify with parent folder"
            )
        elif key in released and digest != released[key]["sha256"]:
            lines.append(f"the answer tables: {key} {digest}, not {released[key]['sha256']}")
        elif (
            "/" in key
            and (base := Path(key).name) in released
            and digest != released[base]["sha256"]
        ):
            lines.append(f"the answer tables: {key} {digest}, not {released[base]['sha256']}")
    for path in sorted((root / "sources").glob("*.json")):
        for server in json.loads(path.read_text(encoding="utf-8")).get("servers", []):
            address = server.get("location", "")
            read_cfg = next(
                (
                    prop["value"]
                    for prop in server.get("customProperties", [])
                    if prop.get("vendor") == "ddk" and prop.get("property") == "read"
                ),
                {},
            )
            if (
                Path(address).stem in CONTRACTS
                and "/data/objects/" not in address
                and read_cfg.get("sha256")
            ):
                continue  # an explicitly sha256-pinned pre-correction raw copy of a table built here
            rel_key = f"{Path(address).parent.name}/{Path(address).name}"
            if rel_key in by_rel:
                current = by_rel[rel_key]["url"]
            elif name_counts[Path(address).name] > 1:
                lines.append(f"{path.name}: {address} matches multiple released tables")
                continue
            else:
                current = released.get(Path(address).name, {"url": address})["url"]
            if address.startswith(f"{SITE}/") and current != address:
                lines.append(f"{path.name}: {address}, not {current}")
    return lines
