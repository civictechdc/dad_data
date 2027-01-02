"""Offline D36 acceptance against the D3_CLEAR_430_D36_REVIEWS discovery and grant pins."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import re
import warnings

import pytest

from publish_catalog import ROOT, SETTINGS, add_sources
from publisher_discovery import (
    ASSEMBLY,
    DISCOVERY,
    EARLIER_NOTES,
    LONG_NOTE,
    MAX_DISCOVERY_BYTES,
    WARNING_RATIO,
    _check_size,
    apply_review,
    check_disclosure,
    check_size_budget,
    discovery_size_bytes,
    reviewed_discovery,
)

PROJECT = {"id": "urn:eavs-clc:project", "version": "1.0.0"}
UCS = "urn:eavs-clc:dataset:ucs-7county-precinct-rejections"


def review(root=ROOT):
    return reviewed_discovery(root, PROJECT, SETTINGS["discovery_sha256"])


def stage(data):
    return apply_review(data, review(), {r["target"]["datasetId"]: r for r in data["records"]})


def test_exact_review_and_grant_are_public_only():
    for filename, digest in (
        (
            "eavs-clc.discovery.json",
            "8eae89b487d81691d1301c992d153bf707ec8073078e327da3133b4d434dd8ed",
        ),
        (
            "eavs-clc.policy_grant.json",
            "35dcdf39b579996ff07be82e413f22f2dbdfb561d5857ef8ececfe3d7be67c1d",
        ),
    ):
        path = ROOT / filename
        raw = path.read_bytes()
        assert not path.is_symlink() and sha256(raw).hexdigest() == digest
        assert str(Path.home()).encode() + b"/" not in raw
        assert not re.search(
            rb"(?i)file://|https?://[^/\s]+@|[?&](?:api[_-]?key|token|signature)=", raw
        )


def test_review_restores_all_exceptions_and_holds_without_overwriting_catalog_fields():
    expected = review()
    before = deepcopy(expected)
    del before["defaults"]
    for record in before["records"]:
        record.pop("terms", None)
        record.pop("unknowns", None)
    after = stage(before)
    assert after == expected
    assert stage(after) == after
    assert "No open license" in after["defaults"]["terms"][0]["label"]
    held = {
        r["target"]["datasetId"]: r
        for r in after["records"]
        if any(u["fact"] == "Redistribution clearance" for u in r.get("unknowns", []))
    }
    assert len(after["records"]) == 94
    assert sum("terms" in r for r in after["records"]) == 84
    assert len(held) == 53
    assert "CC BY-NC 4.0" in held[UCS]["terms"][0]["label"]
    assert held[UCS]["terms"][0]["url"] == "https://creativecommons.org/licenses/by-nc/4.0/"


def test_licenses_survive_a_refresh_without_duplicating_legacy_credits():
    data = review()
    name = "dim_state"
    current = next(r for r in data["records"] if r["target"]["definition"]["object"] == name)
    key = current["target"]["datasetId"]
    previous = {r["target"]["datasetId"]: deepcopy(r) for r in data["records"]}
    sources = json.loads((ROOT / "publishers.json").read_text())
    own = sources["licenses"][sources["own"]]
    previous[key]["cautions"].append({"summary": "Earlier notice."})
    table = {
        "contract_object": name,
        "catalog_id": key,
        "title": "States",
        "contract": {"description": {}},
    }
    descriptor = {"tables": [table], "extensions": {DISCOVERY: data}}
    words = json.loads((ROOT / "wording.json").read_text())
    add_sources(descriptor, words, sources)
    result = apply_review(data, review(), previous)
    record = next(r for r in result["records"] if r["target"]["datasetId"] == key)
    assert "license" not in record
    assert {"summary": EARLIER_NOTES, "details": "Earlier notice."} in record["cautions"]
    assert record["publishers"] == previous[key]["publishers"]
    assert all(set(p) <= {"name", "url"} for p in record["publishers"])
    assert record["terms"] == previous[key]["terms"]
    assert any(t["scope"] == "derivedView" and t["url"] == own["url"] for t in record["terms"])
    assert own["name"] in record["citation"]["text"] and own["url"] in record["citation"]["text"]
    for source in current["publishers"]:
        license = source["license"]
        line = f"{source['name']} — {license['name']} {license.get('url', '')}".rstrip()
        notes = [c for c in record["cautions"] if line in c.get("details", "").splitlines()]
        assert len(notes) == 1
        assert {"label": source["name"], "url": source["url"]} in notes[0]["evidence"]
    assert stage(result) == result


def test_new_compilation_keeps_default_data_restrictions_and_refuses_changed_terms():
    data = review()
    sources = json.loads((ROOT / "publishers.json").read_text())
    own = sources["licenses"][sources["own"]]
    record = {"target": {"kind": "dataset", "datasetId": "new"}, "license": own}
    data["records"].append(record)
    public = stage(data)["records"][-1]
    assert "license" not in public
    assert public["terms"][:-1] == data["defaults"]["terms"]
    assert public["terms"][-1]["scope"] == "derivedView"
    assert public["terms"][-1]["url"] == own["url"]
    # The next refresh reattaches the compilation credit before review.
    record["terms"] = public["terms"]
    assert stage(data)["records"][-1] == public
    record["terms"] = public["terms"][-1:]
    with pytest.raises(ValueError, match="Review new election terms"):
        stage(data)
    record["license"] = {"url": "https://example.org/unreviewed"}
    with pytest.raises(ValueError, match="Review the compilation license"):
        stage(data)


@pytest.mark.parametrize(
    ("name", "facts"),
    [
        ("ucs_7county_precinct_rejections", ["60 of 6,680", "2024", "exceeds 100%", "Exclude"]),
        ("ri_2018_ds200_scanner_calibration", ["555", "2 to 49", "no-error"]),
    ],
)
def test_carried_contract_and_discovery_explain_impossible_sums(name, facts):
    record = {"target": {"datasetId": name}}
    table = {
        "contract_object": name,
        "catalog_id": name,
        "title": name,
        "contract": {"description": {}},
    }
    descriptor = {"tables": [table], "extensions": {DISCOVERY: {"records": [record]}}}
    add_sources(
        descriptor,
        json.loads((ROOT / "wording.json").read_text()),
        json.loads((ROOT / "publishers.json").read_text()),
    )
    limits = table["contract"]["description"]["limitations"]
    assert all(fact in limits for fact in facts)
    assert limits.splitlines() == [c["summary"] for c in record["cautions"]]


def test_legacy_credits_and_long_notes_survive_the_viewer_limits():
    data = review()
    record = data["records"][0]
    record["technicalNotes"] = "t" * 4200
    sources = [
        {"name": f"Source {i}", "url": f"https://example.org/{i}", "license": {"name": "Ask"}}
        for i in range(23)
    ]
    record["publishers"] = sources
    record["cautions"] = [{"summary": "w" * 300}]
    out = stage(data)["records"][0]
    assert out["publishers"] == [{"name": p["name"], "url": p["url"]} for p in sources[:20]]
    assert out["cautions"][0]["details"] == "w" * 300
    assert [e["url"] for c in out["cautions"] for e in c.get("evidence", [])] == [
        p["url"] for p in sources
    ]
    notes = "\n".join(c["details"] for c in out["cautions"])
    assert all(p["name"] + " — Ask" in notes for p in sources)
    assert "".join(c["details"] for c in out["cautions"][-2:]) == "t" * 4200


@pytest.mark.parametrize("damage", ["drop", "default", "grant"])
def test_a_changed_review_stops_the_publisher(tmp_path, damage):
    data = review()
    ucs = next(r for r in data["records"] if r["target"]["datasetId"] == UCS)
    grant = json.loads((ROOT / "eavs-clc.policy_grant.json").read_bytes())
    if damage == "grant":
        grant["projectExtensions"].clear()
    elif damage == "drop":
        del ucs["terms"]
    else:
        ucs["terms"] = data["defaults"]["terms"]
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    (tmp_path / "eavs-clc.discovery.json").write_text(raw, encoding="utf-8")
    (tmp_path / "eavs-clc.policy_grant.json").write_text(json.dumps(grant), encoding="utf-8")
    with pytest.raises(
        ValueError, match="discovery grant" if damage == "grant" else "terms or holds"
    ):
        review(tmp_path)


def test_missing_exception_on_a_repeat_publish_and_missing_target_both_stop():
    data = review()
    ucs = next(r for r in data["records"] if r["target"]["datasetId"] == UCS)
    del ucs["terms"]
    with pytest.raises(ValueError, match="Missing or changed election terms"):
        stage(data)
    data["records"].remove(ucs)
    with pytest.raises(ValueError, match="Missing reviewed election datasets"):
        stage(data)


@pytest.fixture
def assembled_discovery(tmp_path):
    data = review()
    descriptor = {
        "project_id": PROJECT["id"],
        "version": PROJECT["version"],
        "extensions": {DISCOVERY: data},
    }
    row = {
        "namespace": "",
        "project": PROJECT,
        "extensions": {DISCOVERY: deepcopy(data), "other": []},
    }
    datasets = []
    for record in data["records"]:
        target = record["target"]
        definition = target["definition"].copy()
        definition["source"] = {"sha256": definition.pop("sourceSha256")}
        datasets.append({"id": target["datasetId"], "definition": definition})
    catalog = {
        "project": PROJECT,
        "datasets": datasets,
        "extensions": {ASSEMBLY: {"projectExtensions": [row]}},
    }

    # DDK supplies missing bindings and refreshes guide links after adding concept links.
    del data["records"][0]["target"]["definition"]
    data["guides"][0]["links"][0]["target"]["definition"]["sourceSha256"] = "1" * 64

    def check():
        (tmp_path / "catalog.ddk.json").write_text(json.dumps(catalog), encoding="utf-8")
        check_disclosure(tmp_path, descriptor)

    check()
    return data, row["extensions"], check


def test_disclosure_is_checked_after_ddk_assembly(assembled_discovery):
    _, extensions, check = assembled_discovery
    records = extensions[DISCOVERY]["records"]
    ucs = next(r for r in records if r["target"]["datasetId"] == UCS)
    del ucs["terms"]
    with pytest.raises(ValueError, match="discovery notices"):
        check()
    del extensions[DISCOVERY]
    with pytest.raises(ValueError, match="discovery grant"):
        check()


@pytest.mark.parametrize(
    "damage", ["drop_guides", "link_digest", "extra_key", "version", "boolean"]
)
def test_changed_discovery_stops_upload(assembled_discovery, damage):
    _, extensions, check = assembled_discovery
    emitted = extensions[DISCOVERY]
    if damage == "drop_guides":
        emitted["guides"] = []
    elif damage == "link_digest":
        emitted["guides"][0]["links"][0]["target"]["definition"]["sourceSha256"] = "0" * 64
    elif damage == "extra_key":
        emitted["unsupported"] = True
    else:
        emitted["schemaVersion"] = True if damage == "boolean" else 2
    with pytest.raises(ValueError, match="discovery notices"):
        check()


def test_final_utf8_size_includes_late_dataset_bindings(assembled_discovery):
    staged, extensions, check = assembled_discovery
    emitted = extensions[DISCOVERY]
    limit = 512 * 1024

    def size(value):
        return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())

    # Keep each notice within its own limit. Only the final binding crosses the byte cap.
    for before, after in zip(staged["records"], emitted["records"], strict=True):
        notice = {"summary": "Source note", "details": ""}
        before["cautions"].append(notice)
        after["cautions"].append(notice)
        gap = limit - size(emitted)
        notice["details"] = "é" * min(gap // 2, 2000) + "a" * (gap % 2)
        if gap <= 4000:
            break
    assert size(emitted) == limit
    check()
    notice["details"] += "a"
    assert size(staged) < limit < size(emitted)
    with pytest.raises(ValueError, match="metadata limit"):
        check()


def test_changed_definition_and_open_default_are_refused():
    data = review()
    data["records"][0]["target"]["definition"]["object"] = "unreviewed"
    with pytest.raises(ValueError, match="changed election definition"):
        stage(data)
    data["defaults"]["terms"][0]["label"] = "Unrestricted"
    with pytest.raises(ValueError, match="default terms changed"):
        stage(data)


def test_pre_d36_catalog_with_rebound_contract_sha256_applies_review():
    expected = review()
    before = deepcopy(expected)
    del before["defaults"]
    for record in before["records"]:
        record.pop("terms", None)
        record.pop("unknowns", None)
    new_sha = "a" * 64
    before["records"][0]["target"]["definition"]["sourceSha256"] = new_sha
    after = stage(before)
    assert after["records"][0]["target"]["definition"]["sourceSha256"] == new_sha
    assert after["records"][0]["terms"] == expected["records"][0]["terms"]
    before["records"][0]["target"]["definition"]["sourceSha256"] = "short"
    with pytest.raises(ValueError, match="changed election definition"):
        stage(before)
    before["records"][0]["target"]["definition"]["sourceSha256"] = "z" * 64
    with pytest.raises(ValueError, match="changed election definition"):
        stage(before)
    before["records"][0]["target"]["definition"] = None
    with pytest.raises(ValueError, match="changed election definition"):
        stage(before)


def _payload_of_size(target_bytes: int) -> dict:
    payload = {"p": ""}
    overhead = discovery_size_bytes(payload)
    assert target_bytes >= overhead
    payload["p"] = "a" * (target_bytes - overhead)
    assert discovery_size_bytes(payload) == target_bytes
    return payload


def test_size_budget_silent_below_85pct_warns_at_or_above_85pct_and_raises_over_cap():
    assert MAX_DISCOVERY_BYTES == 512 * 1024
    assert WARNING_RATIO == 0.85
    assert discovery_size_bytes({"text": "é"}) == len('{"text":"é"}'.encode())

    # 445,644 / 524,288 = 0.849998... (< 85%, silent); 445,645 / 524,288 = 0.8500003... (>= 85%, warns).
    below = _payload_of_size(445_644)
    below_report = check_size_budget(below)
    assert below_report["bytes"] == 445_644
    assert below_report["ratio"] < WARNING_RATIO
    assert below_report["warning"] is False and below_report["exceeded"] is False
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        assert _check_size(below) == below_report
    assert caught == []

    for size in (445_645, MAX_DISCOVERY_BYTES):
        at_warn = _payload_of_size(size)
        warn_report = check_size_budget(at_warn)
        assert warn_report["ratio"] >= WARNING_RATIO
        assert warn_report["warning"] is True and warn_report["exceeded"] is False
        with pytest.warns(UserWarning, match=r"approaching the 512 KiB viewer metadata limit"):
            assert _check_size(at_warn) == warn_report

    over = _payload_of_size(MAX_DISCOVERY_BYTES + 1)
    over_report = check_size_budget(over)
    assert over_report["warning"] is False and over_report["exceeded"] is True
    with pytest.raises(ValueError, match="metadata limit"):
        _check_size(over)


def test_superseded_technical_notes_are_replaced_while_preserving_other_cautions():
    data = review()
    name = "dim_state"
    current = next(r for r in data["records"] if r["target"]["definition"]["object"] == name)
    key = current["target"]["datasetId"]
    previous = {r["target"]["datasetId"]: deepcopy(r) for r in data["records"]}
    previous[key]["cautions"] = [
        {"summary": "Earlier notice."},
        {"summary": "Publisher technical notes, part 1.", "details": "Old technical notes."},
        {
            "summary": "Earlier Publisher technical notes, part 1.",
            "details": "Ancient technical notes.",
        },
    ]
    current["technicalNotes"] = "Updated technical notes."
    result = apply_review(data, review(), previous)
    record = next(r for r in result["records"] if r["target"]["datasetId"] == key)
    summaries = [c["summary"] for c in record["cautions"]]
    assert {"summary": EARLIER_NOTES, "details": "Earlier notice."} in record["cautions"]
    assert {
        "summary": "Publisher technical notes, part 1.",
        "details": "Updated technical notes.",
    } in record["cautions"]
    assert not any(s.startswith("Earlier Publisher technical notes, part ") for s in summaries)
    assert not any(c.get("details") == "Old technical notes." for c in record["cautions"])

    # 2-pass idempotency: running apply_review a second time leaves the record identical.
    second_prev = {r["target"]["datasetId"]: deepcopy(r) for r in result["records"]}
    second = apply_review(deepcopy(result), review(), second_prev)
    second_record = next(r for r in second["records"] if r["target"]["datasetId"] == key)
    assert second_record == record

    # Negative control: when current has no technicalNotes, prior technical notes are preserved.
    empty_data = review()
    empty_cur = next(r for r in empty_data["records"] if r["target"]["datasetId"] == key)
    empty_cur.pop("technicalNotes", None)
    empty_res = apply_review(empty_data, review(), previous)
    empty_rec = next(r for r in empty_res["records"] if r["target"]["datasetId"] == key)
    assert {
        "summary": "Publisher technical notes, part 1.",
        "details": "Old technical notes.",
    } in empty_rec["cautions"]


def test_unreplaced_survey_table_keeps_prior_technical_notes_instead_of_duplicating_wording():
    words = json.loads((ROOT / "wording.json").read_text())
    sources = json.loads((ROOT / "publishers.json").read_text())
    key = "urn:eavs-clc:dataset:timeseries"

    def make_case(
        limitations: str,
        *,
        wording_override: dict[str, dict] | None = None,
        prior_plain_cautions: list[dict] | None = None,
    ):
        data = review()
        record = next(r for r in data["records"] if r["target"]["datasetId"] == key)
        record["cautions"] = [
            *(prior_plain_cautions or []),
            {"summary": "Publisher technical notes, part 1.", "details": "Real survey notes."},
        ]
        table = {
            "contract_object": "timeseries",
            "catalog_id": key,
            "title": "Federal election survey",
            "contract": {"description": {"limitations": limitations}},
        }
        descriptor = {"tables": [table], "extensions": {DISCOVERY: data}}
        return descriptor, record, wording_override or words

    # 1. Unchanged wording.json on unreplaced survey table preserves real technical notes.
    plain = "\n".join(words["timeseries"]["limitations"])
    descriptor, record, w = make_case(plain)
    add_sources(descriptor, w, sources, replaced=set())
    assert record["technicalNotes"] == "Real survey notes."

    # 2. Planted negative control: wording.json changed (old_plain != new_plain) on unreplaced
    # survey table must still keep "Real survey notes." both with replaced=set() and fallback.
    edited_words = deepcopy(words)
    edited_words["timeseries"]["limitations"] = [
        *words["timeseries"]["limitations"],
        "New plain wording warning added in a later release.",
    ]
    prior_cautions = [{"summary": line} for line in words["timeseries"]["limitations"]]
    for replaced_arg in (set(), None):
        d2, r2, w2 = make_case(
            plain, wording_override=edited_words, prior_plain_cautions=prior_cautions
        )
        prev2 = {
            r["target"]["datasetId"]: deepcopy(r) for r in d2["extensions"][DISCOVERY]["records"]
        }
        add_sources(d2, w2, sources, replaced=replaced_arg)
        assert r2["technicalNotes"] == "Real survey notes."
        applied = apply_review(d2["extensions"][DISCOVERY], review(), prev2)
        final_rec = next(r for r in applied["records"] if r["target"]["datasetId"] == key)
        assert {
            "summary": "Publisher technical notes, part 1.",
            "details": "Real survey notes.",
        } in final_rec["cautions"]
        assert not any(
            c.get("summary") == "Publisher technical notes, part 1." and c.get("details") == plain
            for c in final_rec["cautions"]
        )

    # 3. Positive control: replaced survey table updates technicalNotes from its fresh contract.
    d3, r3, w3 = make_case("Updated survey notes.", prior_plain_cautions=prior_cautions)
    add_sources(d3, w3, sources, replaced={"timeseries"})
    assert r3["technicalNotes"] == "Updated survey notes."
    d4, r4, w4 = make_case("Updated survey notes.", prior_plain_cautions=prior_cautions)
    add_sources(d4, w4, sources)
    assert r4["technicalNotes"] == "Updated survey notes."


def test_replaced_notes_stand_apart_from_current_ones():
    data = review()
    current = data["records"][0]
    key = current["target"]["datasetId"]
    previous = {r["target"]["datasetId"]: deepcopy(r) for r in data["records"]}
    terms = {"summary": "Source terms.", "details": "CC BY 4.0"}
    previous[key]["cautions"] = [
        {"summary": "Covers 42 states."},
        {"summary": "Connecticut is missing."},
        {"summary": LONG_NOTE, "details": "An old long note."},
        terms,
        {"summary": EARLIER_NOTES, "details": "Covers 41 states.\nCovers 39 states."},
    ]
    current["cautions"] = [
        {"summary": "Covers 41 states."},
        {"summary": "Connecticut is missing. So is Alaska."},
    ]
    result = apply_review(data, review(), previous)
    cautions = next(r for r in result["records"] if r["target"]["datasetId"] == key)["cautions"]
    # A note that still stands, alone or within a longer one, isn't an earlier one.
    earlier = "Covers 42 states.\nAn old long note.\nCovers 39 states."
    assert cautions == [
        *current["cautions"],
        terms,
        {"summary": EARLIER_NOTES, "details": earlier},
    ]

    previous[key]["cautions"] = [{"summary": f"{n} " + "x" * 200} for n in range(30)]
    result = apply_review(data, review(), previous)
    cautions = next(r for r in result["records"] if r["target"]["datasetId"] == key)["cautions"]
    assert cautions[-1]["details"].startswith("0 x") and 3600 < len(cautions[-1]["details"]) <= 3900


def test_replaced_plain_note_matching_technical_notes_still_lands_in_earlier_notes():
    data = review()
    current = data["records"][0]
    key = current["target"]["datasetId"]
    previous = {r["target"]["datasetId"]: deepcopy(r) for r in data["records"]}
    previous[key]["cautions"] = [
        {"summary": "Covers 42 states."},
        {"summary": "Old source caveat."},
    ]
    source_terms = {
        "summary": "Source terms for publishers 1–1. Check each source before reuse.",
        "details": "Old source caveat.",
    }
    current["cautions"] = [
        {"summary": "Covers 50 states."},
        source_terms,
    ]
    current["technicalNotes"] = "Background: Covers 42 states. Expanded in later release."
    result = apply_review(data, review(), previous)
    cautions = next(r for r in result["records"] if r["target"]["datasetId"] == key)["cautions"]
    assert {
        "summary": "Publisher technical notes, part 1.",
        "details": "Background: Covers 42 states. Expanded in later release.",
    } in cautions
    assert {
        "summary": EARLIER_NOTES,
        "details": "Covers 42 states.\nOld source caveat.",
    } in cautions


def test_split_long_note_covered_by_adjacent_current_cautions_is_omitted_from_earlier_notes():
    data = review()
    current = data["records"][0]
    key = current["target"]["datasetId"]
    previous = {r["target"]["datasetId"]: deepcopy(r) for r in data["records"]}
    previous[key]["cautions"] = [
        {
            "summary": LONG_NOTE,
            "details": "First sentence of the old note. Second sentence of the old note.",
        }
    ]
    current["cautions"] = [
        {"summary": "First sentence of the old note."},
        {"summary": "Second sentence of the old note."},
    ]
    result = apply_review(data, review(), previous)
    cautions = next(r for r in result["records"] if r["target"]["datasetId"] == key)["cautions"]
    assert cautions == current["cautions"]
    assert not any(c["summary"] == EARLIER_NOTES for c in cautions)


def test_multi_item_earlier_notes_is_idempotent_across_two_passes():
    data = review()
    current = data["records"][0]
    key = current["target"]["datasetId"]
    previous = {r["target"]["datasetId"]: deepcopy(r) for r in data["records"]}
    previous[key]["cautions"] = [
        {"summary": "First replaced note."},
        {"summary": "Second replaced note."},
        {"summary": EARLIER_NOTES, "details": "Third older note.\nFourth older note."},
    ]
    current["cautions"] = [{"summary": "Current note."}]

    first = apply_review(data, review(), previous)
    first_record = next(r for r in first["records"] if r["target"]["datasetId"] == key)
    expected_earlier = (
        "First replaced note.\nSecond replaced note.\nThird older note.\nFourth older note."
    )
    assert first_record["cautions"] == [
        {"summary": "Current note."},
        {"summary": EARLIER_NOTES, "details": expected_earlier},
    ]

    # Pass 2a: next refresh with fresh current cautions against Pass 1's output.
    second_data = review()
    second_current = next(r for r in second_data["records"] if r["target"]["datasetId"] == key)
    second_current["cautions"] = [{"summary": "Current note."}]
    first_prev = {r["target"]["datasetId"]: deepcopy(r) for r in first["records"]}
    second = apply_review(second_data, review(), first_prev)
    second_record = next(r for r in second["records"] if r["target"]["datasetId"] == key)
    assert second_record == first_record

    # Pass 2b: re-applying review to Pass 1's already-published record is also identical.
    assert stage(deepcopy(first)) == first


def test_catalog_shows_our_notes_in_full():
    """A longer note moves into the details, under "Read the full publisher warning"."""
    words = json.loads((ROOT / "wording.json").read_text(encoding="utf-8"))
    assert not [
        note
        for table in words.values()
        if isinstance(table, dict)
        for note in table.get("limitations", [])
        if len(note) > 256
    ]
