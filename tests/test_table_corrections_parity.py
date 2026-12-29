"""Check both correction files offline and match law events to the elections they govern."""

from __future__ import annotations

import csv
from itertools import product
import json
from pathlib import Path
import re
from typing import NamedTuple
from urllib.parse import urlsplit

import pytest

import answers
from answers_io import open_check_duckdb

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "site/src/data/table_corrections.csv"
ELECTIONS = "law_in_force_elections"
EVENTS = "law-in-force-events"
HEADER = ["table", "key", "column", "was", "value", "source", "reason"]
NAME = re.compile(r"[A-Za-z_][A-Za-z_0-9]*")


class Change(NamedTuple):
    was: str
    value: str
    source: str


Cells = dict[tuple[str, str], Change]


def columns(path: str) -> set[str]:
    schema = json.loads((ROOT / path).read_text(encoding="utf-8"))["schema"][0]
    return {prop["name"] for prop in schema["properties"]}


def options(key: str) -> dict[str, list[str]]:
    parts = {}
    for term in key.split(";"):
        name, values = term.split("=")
        assert NAME.fullmatch(name) and name not in parts, key
        choices = values.split("|")
        assert all(v and v == v.strip() for v in choices) and len(set(choices)) == len(choices), key
        if name in {"Year", "year", "tax_year"}:
            assert all(re.fullmatch(r"[0-9]{4}", v) for v in choices), key
        if name == "State_Abbr":
            assert all(re.fullmatch("[A-Z]{2}", v) for v in choices), key
        if name in {"county_fips_2022", "medsl_join_fips"}:
            assert all(re.fullmatch(r"[0-9]{5}", v) for v in choices), key
        parts[name] = choices
    return parts


def law_cells(path: Path, expected: str) -> Cells:
    """Validate every row, retaining each individual law cell, including empty day counts."""
    allowed = columns(f"sources/{expected.replace('-', '_')}.json")
    panel = columns("answers/contracts/law_in_force_master_panel.json")
    cells = {}
    with path.open(encoding="utf-8", newline="") as stream:
        reader = csv.reader(stream, strict=True)
        assert next(reader) == HEADER
        for row in reader:
            where = f"{path}:{reader.line_num}"
            assert len(row) == len(HEADER), where
            table, key, column, was, value, source, reason = row
            assert re.fullmatch(r"[a-z][a-z0-9]*([-_][a-z0-9]+)*", table), where
            url = urlsplit(source)
            assert source.startswith("https://") and url.hostname and "." in url.hostname, where
            assert not re.search(r"\s", source) and reason.strip(), where
            keys = options(key)
            fields = column.split(";")
            assert all(NAME.fullmatch(c) for c in fields) and len(set(fields)) == len(fields), where
            old, new = was.split(";"), value.split(";")
            assert len(fields) == len(new), where
            if was == "(no row)":
                assert expected == EVENTS and all(len(v) == 1 for v in keys.values()), where
            else:
                assert len(fields) == len(old) and all(
                    a != b for a, b in zip(old, new, strict=True)
                ), where
            if not table.replace("-", "_").startswith("law_in_force"):
                continue
            assert table == expected and was != "(no row)", where
            assert (set(keys) | set(fields)) <= allowed, where
            if table == EVENTS:
                assert set(keys) == {"event_id"} and set(fields) <= {"value", "days"}, where
            else:
                assert list(keys) in (["State_Abbr"], ["State_Abbr", "Year"]), where
                assert all(f"tpm_{c}" in panel for c in fields), where
            for combination in product(*keys.values()):
                single = ";".join(f"{k}={v}" for k, v in zip(keys, combination, strict=True))
                for c, before, after in zip(fields, old, new, strict=True):
                    assert (single, c) not in cells, (
                        f"Duplicate correction at {where}: {single} {c}"
                    )
                    cells[single, c] = Change(before, after, source)
    assert cells, path
    return cells


# The site corrects published events. Native builds correct the publisher's live elections.
# The years identify elections governed by each event. ND registration applies statewide
# without a Year key. The events file records cure windows as "days" alongside "value".
EVENT_ELECTIONS = {
    "nc-db-2024-sl-2023-140": ("drop_boxes", (2024, 2026)),
    "id-db-baseline": ("drop_boxes", (2016, 2018, 2020, 2022, 2024, 2026)),
    "wy-db-baseline": ("drop_boxes", (2016, 2018, 2020, 2022, 2024, 2026)),
    "sd-db-baseline": ("drop_boxes", (2016, 2018, 2020, 2022)),
    "ne-db-baseline": ("drop_boxes", (2016, 2018, 2020)),
    "nj-db-baseline": ("drop_boxes", (2016, 2018)),
    "nm-db-baseline": ("drop_boxes", (2016, 2018)),
    "va-db-baseline": ("drop_boxes", (2016, 2018)),
    "ga-db-baseline": ("drop_boxes", (2016, 2018)),
    "me-db-baseline": ("drop_boxes", (2016, 2018)),
    "in-db-baseline": ("drop_boxes", (2016, 2018, 2020)),
    "sc-db-2020-act-143": ("drop_boxes", (2020,)),
    "sc-db-2022-act150": ("drop_boxes", (2022, 2024, 2026)),
    "nc-db-baseline": ("drop_boxes", (2016, 2018)),
    "la-db-2022-act539": ("drop_boxes", (2022, 2024, 2026)),
    "nd-sdr-baseline": ("same_day_registration", (None,)),
    "ky-cure-2021-hb574": ("mail_cure", (2022, 2024, 2026)),
    "nd-cure-2020-sas-v-jaeger": ("mail_cure", (2020,)),
    "nd-cure-2021-hb1253": ("mail_cure", (2022,)),
    "nd-cure-2023-hb1192": ("mail_cure", (2024, 2026)),
    "ms-cure-2020-sos-rule": ("mail_cure", (2020, 2022, 2024)),
    "ut-cure-2017-hb230": ("mail_cure", (2018, 2020)),
    "ut-cure-2022-hb411": ("mail_cure", (2022,)),
    "ut-cure-2023-hb37": ("mail_cure", (2024,)),
    "ne-vid-2024-lb287": ("voter_identification", (2024, 2026)),
}


class ElectionOnly(NamedTuple):
    state: str
    years: tuple[int, ...]
    column: str
    change: Change
    reason: str


NC_MEMO = (
    "https://www.ncsbe.gov/blog/2020/09/22/numbered-memo-2020-23-person-return-absentee-ballots"
)
RI_ACT = "https://webserver.rilegislature.gov/PublicLaws/law20/law20064.htm"
RI_REASON = "The only RI early voting events are the 2016 baseline and a law effective in 2022."
ELECTION_ONLY = (
    ElectionOnly(
        "LA",
        (2024,),
        "early_voting_days",
        Change("7", "10", "https://www.legis.la.gov/legis/Law.aspx?d=81347"),
        "la-ev-2021-act381 also covers the seven-day 2022 and 2026 midterms.",
    ),
    ElectionOnly(
        "LA",
        (2020,),
        "mail_eligibility",
        Change(
            "excuse_required",
            "excuse_covid_accepted",
            "https://www.govinfo.gov/content/pkg/USCOURTS-lamd-3_20-cv-00495/pdf/USCOURTS-lamd-3_20-cv-00495-1.pdf",
        ),
        "la-ev-2020-harding-order covers early voting. Only la-mail-baseline covers eligibility.",
    ),
    ElectionOnly("RI", (2020,), "early_voting", Change("none", "available", RI_ACT), RI_REASON),
    ElectionOnly("RI", (2020,), "early_voting_days", Change("", "20", RI_ACT), RI_REASON),
    ElectionOnly(
        "HI",
        (2022, 2024),
        "mail_cure_days",
        Change(
            "7", "8", "https://elections.hawaii.gov/wp-content/uploads/Election-Calendar-2024.pdf"
        ),
        "Veterans Day extended five business days to eight calendar days only in these elections. "
        "hi-cure-2019-act136 also covers 2020 and 2026.",
    ),
    ElectionOnly(
        "NC",
        (2020, 2022),
        "drop_boxes",
        Change("local_option", "prohibited", NC_MEMO),
        "No memo event separates these elections from the 2016 and 2018 nc-db-baseline. "
        "The next drop-box event took effect in 2024.",
    ),
)


class EventOnly(NamedTuple):
    event_id: str
    reason: str


EVENT_ONLY = (
    EventOnly("ne-vid-2024-lb514", "LB 287 took effect before the November 2024 election."),
    EventOnly(
        "ne-vid-2027-lb1075", "Effective in 2027, after the last published election in 2026."
    ),
)


# Release 3de84c1f still reports local_option for Kentucky's HB 574 event.
# https://timesplacesandmanner.org/api/v1/elections.csv already reports required
# for 2022, 2024 and 2026. A native drop_boxes correction would fail the unused
# check. Retire this site overlay when the published event catches up.
UPSTREAM_FIXED_SITE_OVERLAY_EXCEPTIONS = {
    "ky-db-2021-hb574": Change(
        "local_option",
        "required",
        "https://apps.legislature.ky.gov/law/acts/21RS/documents/0197.pdf",
    ),
}


class OriginalValues(NamedTuple):
    published_event: str
    live_election: str


# Both inputs still need the same correction, but each must match its own original.
ORIGINAL_VALUE_DIFFERENCES = {
    ("ga-db-baseline", "value"): OriginalValues("prohibited", "local_option"),
    ("ms-cure-2020-sos-rule", "value"): OriginalValues("no_notice", "notice_only"),
}


class CitationDifference(NamedTuple):
    event_source: str
    election_source: str
    reason: str


CITATION_DIFFERENCES = {
    ("ut-cure-2017-hb230", 2020): CitationDifference(
        "https://le.utah.gov/xcode/Title20A/Chapter3/20A-3-S308.html",
        "https://le.utah.gov/xcode/Title20A/Chapter3A/20A-3A-S401.html",
        "The published 2017 event spans Utah's move from chapter 3 to chapter 3A.",
    ),
}


def check_crosswalk(elections: Cells, events: Cells) -> None:
    expected: Cells = {}
    remaining = events.copy()
    for event_id, (policy, years) in EVENT_ELECTIONS.items():
        state = event_id.split("-", 1)[0].upper()
        fields = {"value": policy}
        if policy == "mail_cure" and state in {"ND", "MS"}:
            fields["days"] = "mail_cure_days"
        for event_field, column in fields.items():
            key = (f"event_id={event_id}", event_field)
            assert key in remaining, f"Missing law event correction: {key}"
            change = remaining.pop(key)
            if originals := ORIGINAL_VALUE_DIFFERENCES.get((event_id, event_field)):
                assert change.was == originals.published_event, key
                change = change._replace(was=originals.live_election)
            for year in years:
                row = f"State_Abbr={state}" + (f";Year={year}" if year else "")
                assert (row, column) not in expected, (row, column, event_id)
                if citation := CITATION_DIFFERENCES.get((event_id, year)):
                    assert change.source == citation.event_source, citation.reason
                    expected[row, column] = change._replace(source=citation.election_source)
                else:
                    expected[row, column] = change
    for only in ELECTION_ONLY:
        for year in only.years:
            key = (f"State_Abbr={only.state};Year={year}", only.column)
            assert key not in expected, only.reason
            expected[key] = only.change
    for extra in EVENT_ONLY:
        key = (f"event_id={extra.event_id}", "value")
        assert remaining.pop(key, None) == events["event_id=ne-vid-2024-lb287", "value"], (
            extra.reason
        )
    for event_id, change in UPSTREAM_FIXED_SITE_OVERLAY_EXCEPTIONS.items():
        assert remaining.pop((f"event_id={event_id}", "value"), None) == change, event_id
    assert not remaining, f"Unbridged law event: {remaining}"
    assert elections == expected, "Unbridged or inconsistent election correction"


def test_law_corrections_cover_both_files() -> None:
    events = law_cells(SITE, EVENTS)
    assert events["event_id=nc-db-2024-sl-2023-140", "value"].source == (
        "https://www.ncleg.gov/EnactedLegislation/Statutes/HTML/BySection/Chapter_163/GS_163-231.html"
    )
    check_crosswalk(law_cells(answers.TABLE_CORRECTIONS, ELECTIONS), events)


def test_unbridged_changes_fail_even_with_an_existing_citation() -> None:
    elections = law_cells(answers.TABLE_CORRECTIONS, ELECTIONS)
    events = law_cells(SITE, EVENTS)
    change = events["event_id=ky-db-2021-hb574", "value"]
    with pytest.raises(AssertionError, match="Unbridged law event"):
        check_crosswalk(elections, events | {("event_id=ky-db-2021-hb574", "days"): change})
    with pytest.raises(AssertionError, match="Unbridged or inconsistent election"):
        check_crosswalk(elections | {("State_Abbr=KY;Year=2022", "drop_boxes"): change}, events)


@pytest.mark.parametrize(
    ("field", "bad", "diagnostic"),
    [
        ("source", "https://", "bad.csv:2"),
        ("key", "State_Abbr=KY;Year=2022||2026", "State_Abbr=KY"),
        ("column", "tpm_drop_boxes", "bad.csv:2"),
        ("column", "drop_boxes;mail_cure", "bad.csv:2"),
    ],
)
def test_invalid_correction_is_rejected(
    tmp_path: Path, field: str, bad: str, diagnostic: str
) -> None:
    with answers.TABLE_CORRECTIONS.open(encoding="utf-8", newline="") as stream:
        row = next(r for r in csv.DictReader(stream) if r["column"] == "drop_boxes")
    path = tmp_path / "bad.csv"
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=HEADER)
        writer.writeheader()
        writer.writerow(row | {field: bad})
    with pytest.raises(AssertionError, match=diagnostic):
        law_cells(path, ELECTIONS)


def test_native_corrections_match_the_live_election_originals() -> None:
    with open_check_duckdb(ROOT / "answers/limits.json") as con:
        con.execute(f"CREATE TABLE uncorrected_{ELECTIONS} AS {answers.source_sql(ELECTIONS, [])}")
        con.execute("""
            INSERT INTO uncorrected_law_in_force_elections
                ("State_Abbr", "Year", drop_boxes, mail_cure, mail_cure_days)
            VALUES ('GA', 2016, 'local_option', 'notice_and_cure', 0),
                   ('GA', 2018, 'local_option', 'notice_and_cure', 0),
                   ('KY', 2022, 'required', 'no_notice', NULL),
                   ('KY', 2024, 'required', 'no_notice', NULL),
                   ('KY', 2026, 'required', 'no_notice', NULL),
                   ('MS', 2020, 'prohibited', 'notice_only', NULL),
                   ('MS', 2022, 'prohibited', 'notice_only', NULL),
                   ('MS', 2024, 'prohibited', 'notice_only', NULL)
        """)
        actual = con.execute(f"""
            SELECT "State_Abbr", drop_boxes, mail_cure, mail_cure_days, count(*)
            FROM ({answers.corrected(ELECTIONS)}) GROUP BY ALL ORDER BY 1
        """).fetchall()
    assert actual == [
        ("GA", "not_addressed", "notice_and_cure", 0, 2),
        ("KY", "required", "cure_mismatch_only", None, 3),
        ("MS", "prohibited", "cure_mismatch_only", 10, 3),
    ]


def test_washington_budget_exclusions_and_published_site_overlay() -> None:
    """In mart-6 release 3de84c1f, Klickitat (53039) already has NULL for both
    is_headline_comparable and election_spend_total_usd in 2024. Kitsap (53035)
    still has is_headline_comparable = true in 2012 and 2014, so the site needs
    its overlay until the rebuilt mart ships.
    """
    step, inputs = answers.table_step("state_audit_budgets")
    with open_check_duckdb(ROOT / "answers/limits.json") as con:
        for name in inputs:
            con.execute(f"CREATE TABLE {name} AS {answers.source_sql(name, [])}")
        con.execute("""
            INSERT INTO wa_spending ("Year", county_fips_2022, election_spending)
            VALUES (2012, '53035', 100), (2014, '53035', 100), (2024, '53035', 100),
                   (2022, '53039', 100), (2023, '53039', 100), (2024, '53039', 100),
                   (2024, '53037', 100)
        """)
        actual = con.execute(f"""
            SELECT county_fips_2022, "Year", flag FROM ({step["sql"]}) ORDER BY 1, 2
        """).fetchall()
    excluded = "wa_election_fund_left_out"
    assert actual == [
        ("53035", 2012, excluded),
        ("53035", 2014, excluded),
        ("53035", 2024, excluded),
        ("53037", 2024, None),
        ("53039", 2022, None),
        ("53039", 2023, excluded),
        ("53039", 2024, excluded),
    ]
    covered = set()
    with SITE.open(encoding="utf-8", newline="") as stream:
        for row in csv.DictReader(stream):
            if row["table"] != "mart-6-governance-finance-shocks":
                continue
            keys = options(row["key"])
            if (row["column"], row["was"], row["value"]) == (
                "is_headline_comparable",
                "true",
                "false",
            ):
                covered.update(product(keys["county_fips_2022"], keys["Year"]))
    assert {("53035", "2012"), ("53035", "2014")} <= covered
    assert ("53039", "2024") not in covered
