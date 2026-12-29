"""Synthetic vendor exports through the public CVR and ENR adapters and Silver readback."""

from __future__ import annotations

from collections.abc import Iterable
import csv
import gzip
import io
from pathlib import Path
import struct
import zipfile

import duckdb
import pandas as pd
import pytest

from r2_silver_intake.compression_utils import DEFAULT_MAX_DECOMPRESSED_BYTES
from r2_silver_intake.intake.adapters.archive_unpacker import parse_cvr_zip
from r2_silver_intake.intake.adapters.cvr_canonical import (
    aggregate_cvr_delimited_lines,
    aggregate_cvr_zip_bytes,
    aggregate_ess_flat_csv,
    aggregate_nist_or_hart_xml,
    sniff_cvr_vendor_and_delimiter,
)
from r2_silver_intake.intake.adapters.cvr_vendor_fixes import (
    ess_contest_columns,
    read_election_member,
    standard_dominion_header,
)
from r2_silver_intake.intake.adapters.enr import (
    ELECTION_RESULTS_ARROW_SCHEMA,
    ELECTION_RESULTS_COLUMNS,
    finalize_enr_frame,
    parse_clarity_detail_xml,
    parse_clarity_summary_csv,
    parse_enhancedvoting_json,
    reconcile_vote_type_totals,
    reporting_view,
)
from r2_silver_intake.intake.writers import write_silver_parquet


def _archive(**members: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return buf.getvalue()


def _votes(df: pd.DataFrame) -> dict[tuple[str, str], int]:
    return df.groupby(["contest_name", "selection_name"])["votes"].sum().to_dict()


def test_hart_direct_nested_and_prefixed_options_and_write_ins() -> None:
    xml = b"""<h:Cvr xmlns:h="urn:hart">
      <h:PrecinctSplit><h:Name>P1</h:Name></h:PrecinctSplit>
      <h:Contests>
        <h:Contest><h:Name>Measure D</h:Name>
          <h:Option><h:Name>No</h:Name><h:Value>1</h:Value></h:Option>
          <h:Option><h:Name>Yes</h:Name><h:Value>0</h:Value></h:Option>
        </h:Contest>
        <h:Contest><h:Id>Board</h:Id><h:Options>
          <h:Option><h:Id>A</h:Id><h:Mark>1</h:Mark></h:Option>
          <h:Option><h:Name>B</h:Name><h:Mark>0</h:Mark></h:Option>
          <h:Option><h:Value>1</h:Value>
            <h:WriteInData><h:Text>private transcription</h:Text></h:WriteInData>
          </h:Option>
        </h:Options></h:Contest>
        <h:Contest><h:Name>Clerk</h:Name>
          <h:Selection><h:Name>C</h:Name><h:Mark>true</h:Mark></h:Selection>
        </h:Contest>
      </h:Contests>
    </h:Cvr>"""
    df = aggregate_cvr_zip_bytes(
        _archive(**{"ballot.xml": xml}),
        source_r2_key="raw/ca/sanjoaquin.zip",
        vendor_format="hart_or_nist_xml",
    )
    assert _votes(df) == {
        ("Measure D", "No"): 1,
        ("Board", "A"): 1,
        ("Board", "WRITE-IN"): 1,
        ("Clerk", "C"): 1,
    }
    assert set(df["precinct_name"]) == {"P1"}
    assert df.loc[df["is_writein"], "selection_name"].tolist() == ["WRITE-IN"]
    assert not df["is_undervote"].any()


@pytest.mark.parametrize(
    "body, expected",
    [
        ("<Options/>", "UNDERVOTE"),
        ("<Undervote>1</Undervote>", "UNDERVOTE"),
        ('<Option Name="A" Value="0"/><Option Name="B" Value="0"/>', "UNDERVOTE"),
        ('<Option Name="A" Value="0"/><Undervotes>1</Undervotes>', "UNDERVOTE"),
        ('<Overvote>1</Overvote><Option Name="A" Value="1"/>', "OVERVOTE"),
        ("<Status>overvoted</Status>", "OVERVOTE"),
        ("<Status>not-indicated</Status>", "UNDERVOTE"),
    ],
)
def test_blank_and_invalid_contests_are_counted_once(body: str, expected: str) -> None:
    xml = f"<Cvr><Contest><Name>Mayor</Name>{body}</Contest></Cvr>".encode()
    df = aggregate_nist_or_hart_xml(xml, source_r2_key="raw/tx/test.xml")
    assert _votes(df) == {("Mayor", expected): 1}
    assert bool(df.iloc[0].is_undervote) == (expected == "UNDERVOTE")
    assert bool(df.iloc[0].is_overvote) == (expected == "OVERVOTE")


@pytest.mark.parametrize(
    "body, expected",
    [
        ('<Option Name="Alice"><Mark Density="98.5"> 1 </Mark></Option>', "Alice"),
        ("<Option><Id>OPT-1</Id><Mark><Id>M1</Id><Value>1</Value></Mark></Option>", "OPT-1"),
        ('<Option Name="Alice"><Mark Name="mark label" IsVote="yes"/></Option>', "Alice"),
        ('<Option Status="invalid" Name="A"><Mark Status="ok" Value="1"/></Option>', None),
        ('<Option Status="ok" Name="A"><Mark Status="invalid" Value="1"/></Option>', None),
        ('<Option Name="Alice"><Mark Density="98.5">0</Mark></Option>', "UNDERVOTE"),
    ],
)
def test_hart_mark_cannot_replace_option_identity_or_status(
    body: str, expected: str | None
) -> None:
    xml = f"<Cvr><Contest><Name>Mayor</Name>{body}</Contest></Cvr>".encode()
    df = aggregate_nist_or_hart_xml(xml, source_r2_key="raw/hart.xml")
    assert _votes(df) == ({("Mayor", expected): 1} if expected else {})


@pytest.mark.parametrize(
    "flags",
    [
        '<Overvote Value="0"/><Undervote Value="0"/>',
        "<Overvote><Value>0</Value></Overvote><Undervote><Value>0</Value></Undervote>",
        '<Overvote IsVote="false"/><Undervote><IsVote>no</IsVote></Undervote>',
        '<Overvote><IsVote>0</IsVote></Overvote><Undervote IsVote="0"/>',
    ],
)
def test_zero_contest_flags_do_not_erase_votes_or_add_blanks(flags: str) -> None:
    xml = f"""<Cvr><Contest><Name>Mayor</Name>{flags}
      <Option Name="Alice" Value="1"/></Contest></Cvr>""".encode()
    assert _votes(aggregate_nist_or_hart_xml(xml, source_r2_key="raw/hart.xml")) == {
        ("Mayor", "Alice"): 1
    }


def test_bare_write_in_text_counts_once_without_retaining_transcriptions() -> None:
    xml = b"""<Cvr><Contest Name="Board">
      <WriteIn>John Doe</WriteIn><WriteIn><Text>Jane Doe</Text></WriteIn>
      <WriteIn>0</WriteIn><WriteIn>false</WriteIn><WriteIn>  </WriteIn>
      <WriteIn><Text>  </Text></WriteIn>
      <WriteIn Value="0">John Doe</WriteIn>
      <WriteIn><Text>Jane Doe</Text><Mark>0</Mark></WriteIn>
      <WriteIn><Text>Jane Doe</Text><Mark Density="0"/></WriteIn>
      <WriteIn Status="invalid">John Doe</WriteIn>
    </Contest></Cvr>"""
    df = aggregate_nist_or_hart_xml(xml, source_r2_key="raw/hart.xml")
    assert _votes(df) == {("Board", "WRITE-IN"): 2}
    assert df.is_writein.all() and "Doe" not in df.to_json()


@pytest.mark.parametrize(
    "parent, indication, expected",
    [
        ("", "unknown", None),
        ("", "yes", "A"),
        ('Status="invalidated-rules"', "yes", None),
        ('Status="overvoted"', "yes", None),
        ('Status="not-indicated"', "yes", "UNDERVOTE"),
        ('HasIndication="no"', "yes", "UNDERVOTE"),
        ('IsVote="false"', "yes", "UNDERVOTE"),
        ('IsAllocable="unknown"', "yes", None),
    ],
)
def test_nist_positions_override_zero_total_but_respect_explicit_vetoes(
    parent: str, indication: str, expected: str | None
) -> None:
    xml = f"""<CVR><CVRContest ContestId="Clerk">
      <CVRContestSelection ContestSelectionId="A" {parent}>
        <TotalNumberVotes>0</TotalNumberVotes>
        <SelectionPosition HasIndication="{indication}" IsAllocable="{indication}" NumberVotes="1"/>
      </CVRContestSelection>
    </CVRContest></CVR>""".encode()
    df = aggregate_nist_or_hart_xml(xml, source_r2_key="raw/nist.xml")
    assert _votes(df) == ({("Clerk", expected): 1} if expected else {})


def test_nist_allocable_positions_only_and_no_invented_blank_for_unresolved_marks() -> None:
    xml = b"""<CVR xmlns="urn:nist"><CVRSnapshot>
      <CVRContest><ContestId>Board</ContestId>
        <ContestSelections>
          <ContestSelection><ContestSelectionId>A</ContestSelectionId>
            <SelectionPosition HasIndication="yes" IsAllocable="yes" NumberVotes="2"/>
            <SelectionPosition HasIndication="yes" IsAllocable="no" NumberVotes="1"/>
          </ContestSelection>
        </ContestSelections>
        <CVRContestSelection ContestSelectionId="B">
          <SelectionPosition><HasIndication>yes</HasIndication><IsAllocable>yes</IsAllocable>
            <NumberVotes>1</NumberVotes><Status>adjudicated</Status>
          </SelectionPosition>
        </CVRContestSelection>
        <CVRContestSelection ContestSelectionId="C">
          <SelectionPosition HasIndication="yes" IsAllocable="unknown" NumberVotes="1"/>
        </CVRContestSelection>
        <CVRContestSelection ContestSelectionId="D">
          <SelectionPosition HasIndication="yes" NumberVotes="1" Status="invalidated-rules"/>
        </CVRContestSelection>
        <SelectionPosition SelectionId="E" HasIndication="yes" IsAllocable="yes"/>
        <Undervotes>1</Undervotes>
      </CVRContest>
      <CVRContest><ContestId>Pending</ContestId>
        <CVRContestSelection ContestSelectionId="F">
          <SelectionPosition HasIndication="unknown" NumberVotes="1"/>
        </CVRContestSelection>
      </CVRContest>
      <CVRContest><ContestId>Blank</ContestId>
        <CVRContestSelection ContestSelectionId="G">
          <SelectionPosition HasIndication="no" NumberVotes="1"/>
        </CVRContestSelection>
      </CVRContest>
    </CVRSnapshot></CVR>"""
    df = aggregate_nist_or_hart_xml(xml, source_r2_key="raw/il/nist.xml")
    assert _votes(df) == {
        ("Board", "A"): 2,
        ("Board", "B"): 1,
        ("Board", "E"): 1,
        ("Board", "UNDERVOTE"): 1,
        ("Blank", "UNDERVOTE"): 1,
    }


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16", "utf-16-be"])
@pytest.mark.parametrize("declaration", ["<!DOCTYPE Cvr>", '<!ENTITY x "value">'])
def test_forbidden_xml_rejected_before_parsing(encoding: str, declaration: str) -> None:
    xml = (declaration + "<Cvr/>").encode(encoding)
    for parser in (aggregate_nist_or_hart_xml, parse_clarity_detail_xml):
        with pytest.raises(ValueError, match="unsafe_xml_entity_or_doctype_blocked"):
            parser(xml, source_r2_key="raw/test.xml")


def test_nested_zip_cannot_silently_skip_forbidden_xml(tmp_path: Path) -> None:
    xml = b'<!DOCTYPE Cvr [<!ENTITY name "injected">]><Cvr>&name;</Cvr>'
    good = b'<Cvr><Contest Name="Mayor"><Option Name="Alice" Value="1"/></Contest></Cvr>'
    nested = _archive(**{"good.xml": good, "inner.zip": _archive(**{"ballot.xml": xml})})
    with pytest.raises(ValueError, match="unsafe_xml_entity_or_doctype_blocked"):
        aggregate_cvr_zip_bytes(
            nested, source_r2_key="raw/cvr.zip", vendor_format="hart_or_nist_xml"
        )
    path = tmp_path / "cvr.zip"
    path.write_bytes(nested)
    with pytest.raises(ValueError, match="unsafe_xml_entity_or_doctype_blocked"):
        parse_cvr_zip(
            path, source_r2_key="raw/cvr.zip", source_sha256="9" * 64, state_abbr="TX", cycle=2024
        )


@pytest.mark.parametrize(
    "member",
    [
        "detail.xml",
        "summary.csv",
        "ballot.xml",
        "ballot.xml.gz",
        "cast.csv",
        "cast.pdf",
        "cast.xlsx",
        "CvrExport.json",
        "ContestManifest.json",
        "CandidacyIDToName.csv",
        "nested.zip",
    ],
)
def test_oversized_declared_zip_member_is_refused_before_parsing(member: str) -> None:
    data = _oversized_member(member)
    with pytest.raises(ValueError, match="zip_member_size_exceeded"):
        if member == "detail.xml":
            parse_clarity_detail_xml(data, source_r2_key="raw/detail.zip")
        elif member == "summary.csv":
            parse_clarity_summary_csv(data, source_r2_key="raw/summary.zip")
        else:
            vendor = "dominion_json_cvr" if member.endswith(".json") else "hart_or_nist_xml"
            aggregate_cvr_zip_bytes(data, source_r2_key="raw/cvr.zip", vendor_format=vendor)


def _oversized_member(name: str) -> bytes:
    # Change only the central directory's uncompressed size. Keep the actual payload tiny.
    data = bytearray(_archive(**{name: b"<Cvr/>"}))
    directory = data.index(b"PK\x01\x02")
    struct.pack_into("<I", data, directory + 24, DEFAULT_MAX_DECOMPRESSED_BYTES + 1)
    return bytes(data)


def test_zip_stream_cannot_exceed_limit_even_if_size_is_understated() -> None:
    class BoundedStream(io.BytesIO):
        def read(self, size: int = -1) -> bytes:
            assert 0 < size <= 5, "ZIP member read must be bounded"
            return super().read(size)

    class LongerStream(zipfile.ZipFile):
        def open(self, *args, **kwargs) -> BoundedStream:
            assert self.getinfo("sample.csv").file_size <= 4, "opened an oversized ZIP member"
            return BoundedStream(b"excess")

    data = _archive(**{"sample.csv": b"okay"})
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert read_election_member(archive, "sample.csv", limit=4) == b"okay"
    with LongerStream(io.BytesIO(data)) as archive:
        with pytest.raises(ValueError, match="zip_member_size_exceeded"):
            read_election_member(archive, "sample.csv", limit=4)
    with LongerStream(io.BytesIO(_oversized_member("sample.csv"))) as archive:
        with pytest.raises(ValueError, match="zip_member_size_exceeded"):
            read_election_member(archive, "sample.csv", limit=4)


def test_nested_compression_and_nested_zip_propagate_size_refusals() -> None:
    data = _archive(**{"sample.csv.gz": gzip.compress(b"x" * 65)})
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert archive.getinfo("sample.csv.gz").file_size < 64
        with pytest.raises(ValueError, match="zip_member_size_exceeded"):
            read_election_member(archive, "sample.csv.gz", limit=64, decompress=True)
    with pytest.raises(ValueError, match="zip_member_size_exceeded"):
        aggregate_cvr_zip_bytes(
            _archive(**{"inner.zip": _oversized_member("ballot.xml")}),
            source_r2_key="raw/cvr.zip",
            vendor_format="hart_or_nist_xml",
        )


def _dominion(version: str, *, meta: bool = True) -> list[str]:
    buf = io.StringIO()
    writer = csv.writer(buf)
    prefix = [""] * 8
    writer.writerow(["", "Salem General 2020", f'="{version}"' if version else ""])
    writer.writerow([*prefix, "Question 1", ""])
    writer.writerow([*prefix, "Yes", "No"])
    metadata = [
        "",
        "CvrNumber",
        "TabulatorNum",
        "BatchId",
        "RecordId",
        "CountingGroup",
        "PrecinctPortion",
        "BallotType",
    ]
    if not meta:
        metadata = ["", "ID", "Scanner", "Batch", "Record", "Mode", "Precinct", "Style"]
    writer.writerow([*(f'="{v}"' if v else "" for v in metadata), "", ""])
    for index, marks in enumerate(((1, 0), (0, 1), (0, 1)), 1):
        writer.writerow(
            [
                "",
                index,
                '="17"',
                3,
                index,
                '="Mail"',
                '="001"',
                "BS1",
                *(f'="{mark}"' for mark in marks),
            ]
        )
    return ("\ufeff" + buf.getvalue()).splitlines(keepends=True)


@pytest.mark.parametrize(
    "version, meta",
    [("5.7.17.9", True), ("5.15.16.1", True), ("5.20.2.6", False), ("", True)],
)
def test_dominion_yes_no_csv_list_stream_and_direct_fallback(version: str, meta: bool) -> None:
    lines = _dominion(version, meta=meta)
    assert sniff_cvr_vendor_and_delimiter(lines) == ("dominion_csv_4row", ",")
    for parser, source in (
        (aggregate_cvr_delimited_lines, lines),
        (aggregate_cvr_delimited_lines, iter(lines)),
        (aggregate_ess_flat_csv, iter(lines)),
    ):
        df = parser(source, source_r2_key="raw/salem.csv")
        assert set(df["vendor_format"]) == {"dominion_csv_4row"}
        assert _votes(df) == {("Question 1", "Yes"): 1, ("Question 1", "No"): 2}
        assert set(df["precinct_name"]) == {"001"}
        assert set(df["election_label"]) == {"Salem General 2020"}


def test_disguised_dominion_inside_zip_and_real_pdf_ignored() -> None:
    data = "".join(_dominion("5.19.7.5")).encode()
    archive = _archive(**{"cast.pdf": data, "document.pdf": b"%PDF-1.7\nPrecinct,Mayor\nP1,Alice"})
    df = aggregate_cvr_zip_bytes(
        archive, source_r2_key="raw/export.zip", vendor_format="ess_cvr_csv"
    )
    assert _votes(df) == {("Question 1", "Yes"): 1, ("Question 1", "No"): 2}


def test_ess_names_and_literal_expressions_survive_and_binary_has_no_fake_votes() -> None:
    lines = [
        "Cast Vote Record,Precinct,Ballot Style,Mayor,Measure",
        "1,P01,A,Alice,Yes",
        "2,P01,A,Bob,No",
        '3,P01,A,="A"&"B",No',
    ]
    assert sniff_cvr_vendor_and_delimiter(lines) == ("ess_cvr_csv", ",")
    df = aggregate_cvr_delimited_lines(lines, source_r2_key="raw/ess.csv")
    assert set(df["vendor_format"]) == {"ess_cvr_csv"}
    assert _votes(df) == {
        ("Mayor", "Alice"): 1,
        ("Mayor", "Bob"): 1,
        ("Mayor", '="A"&"B"'): 1,
        ("Measure", "Yes"): 1,
        ("Measure", "No"): 2,
    }
    for unlabeled in (["0,1,0", "1,0,0"], ["0,1,0,1,0,1", "1,0,0,0,1,0"]):
        with pytest.raises(ValueError, match="headerless_unlabeled_binary_cvr"):
            aggregate_cvr_delimited_lines(iter(unlabeled), source_r2_key="raw/binary.csv")


@pytest.mark.parametrize("repeated", [False, True])
def test_blank_prefix_ess_titles_and_paginated_ballots_are_not_dominion(repeated: bool) -> None:
    header = ",Cast Vote Record,Precinct,Ballot Type,Mayor"
    first = ",1,P01,Mail,Alice"
    if repeated:
        lines = [header, first, ",2,P02,Early,Bob", header, ",3,P01,Mail,Alice"]
        expected = {("Mayor", "Alice"): 2, ("Mayor", "Bob"): 1}
    else:
        lines = [",General Election,,,", ",Test County,,,", ",Official CVR,,,", header, first]
        expected = {("Mayor", "Alice"): 1}
    assert sniff_cvr_vendor_and_delimiter(lines) == ("ess_cvr_csv", ",")
    for source in (lines, iter(lines)):
        df = aggregate_cvr_delimited_lines(source, source_r2_key="raw/ess.csv")
        assert set(df.vendor_format) == {"ess_cvr_csv"}
        assert _votes(df) == expected


@pytest.mark.parametrize("row", [1, 2])
def test_versionless_dominion_rejects_ballots_in_either_label_row(row: int) -> None:
    block = list(csv.reader(_dominion("")))[:4]
    block[row] = [""] * 8 + ["1", "0", "Alice"]
    assert standard_dominion_header(block, 0) is None


def test_ess_title_with_date_does_not_become_the_contest_header() -> None:
    lines = [
        ",General Election,Nov 5,,,",
        ",County Results,,,",
        ",Official CVR,,,",
        ",Cast Vote Record,Precinct,Ballot Type,Mayor",
        ",1,P01,Mail,Alice",
    ]
    df = aggregate_cvr_delimited_lines(lines, source_r2_key="raw/ess.csv")
    assert _votes(df) == {("Mayor", "Alice"): 1}


@pytest.mark.parametrize(
    "seats", ["Vote for: 3", "Vote for no more than 3", "Vote for not more than 3"]
)
def test_ess_seat_limits_stop_at_zero_totals_and_metadata(seats: str) -> None:
    contest = f"Board ({seats})"
    header = ["Void (Vote for 0)", "", contest, "", "Unnamed: 4", "", "Clerk", "Precinct", ""]
    for total in ("Total Ballots", "Total Cast", "Total Votes Cast", "Row Total", "Column Total"):
        header.extend(["Mayor", f"  {total}  ", ""])
    assert list(ess_contest_columns(header, lambda name: name == "Precinct")) == [
        (2, contest),
        (3, contest),
        (4, contest),
        (6, "Clerk"),
        *((i, "Mayor") for i in range(9, len(header), 3)),
    ]


def test_wood_multi_seat_conserves_exact_continuation_votes_and_stops_at_metadata() -> None:
    def ballots() -> Iterable[str]:
        yield (
            ",Precinct,,BallotStyle,Board (Vote for 3),,Unnamed: 6,,"
            "Total Votes,,Mayor (Vote For=1),\n"
        )
        for _ in range(11_561):
            yield "pre,P1,meta,A,Alice,Bob,Carol,extra,3,hidden,Dan,tail\n"
        yield "pre,P1,meta,A,Alice,Bob,,extra,2,hidden,Dan,tail\n"

    df = aggregate_cvr_delimited_lines(ballots(), source_r2_key="raw/wv/wood.csv")
    assert _votes(df) == {
        ("Board (Vote for 3)", "Alice"): 11_562,
        ("Board (Vote for 3)", "Bob"): 11_562,
        ("Board (Vote for 3)", "Carol"): 11_561,
        ("Mayor (Vote For=1)", "Dan"): 11_562,
    }
    assert df.loc[df["selection_name"].isin(["Bob", "Carol"]), "votes"].sum() == 23_123
    assert not df["is_undervote"].any()


def _section(name: str, votes: int) -> dict:
    return {
        "name": name,
        "ballotItems": [
            {
                "id": "1",
                "name": "Governor",
                "ballotOptions": [{"name": "Alice", "voteCount": votes}],
            }
        ],
    }


def test_enhancedvoting_summary_filter_parquet_readback(tmp_path: Path) -> None:
    payload = {
        "results": _section("Georgia", 500),
        "localResults": [_section("Fulton", 300), _section("DeKalb", 200)],
    }
    df = parse_enhancedvoting_json(payload, source_r2_key="raw/ga.json", state_abbr="GA")
    assert df[["jurisdiction_name", "jurisdiction_level", "is_summary"]].values.tolist() == [
        ["Georgia", "statewide", True],
        ["Fulton", "county", False],
        ["DeKalb", "county", False],
    ]
    assert reporting_view(df)["jurisdiction_level"].tolist() == ["state", "county", "county"]
    assert df.choice_id.nunique() == 1
    path, _ = write_silver_parquet(
        df,
        tmp_path / "enr.parquet",
        expected_columns=ELECTION_RESULTS_COLUMNS,
        arrow_schema=ELECTION_RESULTS_ARROW_SCHEMA,
        source_urls=["https://example.org/results"],
    )
    with duckdb.connect() as con:
        assert con.execute(
            "SELECT SUM(votes), SUM(votes) FILTER (WHERE NOT is_summary) FROM read_parquet(?)",
            [str(path)],
        ).fetchone() == (1_000, 500)


def test_county_and_parent_only_choices_survive_partial_local_results() -> None:
    county = _section("Fulton", 300)
    single = parse_enhancedvoting_json({"results": county}, source_r2_key="raw/county.json")
    assert single["is_summary"].tolist() == [False]
    state = _section("Georgia", 300)
    state["ballotItems"][0]["ballotOptions"].append({"name": "Bob", "voteCount": 45})
    state["ballotItems"].append(
        {"id": "2", "name": "Judge", "ballotOptions": [{"name": "Alice", "voteCount": 100}]}
    )
    df = parse_enhancedvoting_json(
        {"results": state, "localResults": county}, source_r2_key="raw/ga.json", state_abbr="GA"
    )
    assert df.loc[~df.is_summary, "votes"].sum() == 445
    assert df.loc[df.is_summary, "votes"].tolist() == [300]
    assert df.loc[df.choice_name == "Alice", "choice_id"].nunique() == 2


@pytest.mark.parametrize(
    "state_id, county_id, county_title, state_party, county_party",
    [
        ("100", "100-121", "STATE  SENATOR", "Dem", ""),
        ("100", None, "State Senator", "", "DEM"),
        (None, "100-121", "State Senator", "DEM", "dem"),
        ("Race  1", "RACE 1", "Senate", "D", "d"),
    ],
)
def test_enhancedvoting_matches_drifting_labels_without_changing_filed_values(
    state_id: str | None,
    county_id: str | None,
    county_title: str,
    state_party: str,
    county_party: str,
) -> None:
    state, county = _section("Georgia", 42), _section("Fulton", 42)
    for section, cid, title, label, party in (
        (state, state_id, "State Senator", "Alice  Jones", state_party),
        (county, county_id, county_title, "ALICE Jones", county_party),
    ):
        item = section["ballotItems"][0]
        item.update(id=cid, name=title)
        item["ballotOptions"][0].update(name=label, politicalParty=party)
    df = parse_enhancedvoting_json(
        {"results": state, "localResults": county}, source_r2_key="raw/ga.json", state_abbr="GA"
    )
    assert df.is_summary.tolist() == [True, False]
    assert df.loc[~df.is_summary, "votes"].sum() == 42
    assert df.choice_name.tolist() == ["Alice  Jones", "ALICE Jones"]
    assert df.party.tolist() == [state_party, county_party]


def test_enhancedvoting_does_not_cross_fusion_parties_or_match_blank_contest_ids() -> None:
    state, county = _section("New York", 40), _section("Albany", 40)
    for section, party in ((state, "DEM"), (county, "dem")):
        item = section["ballotItems"][0]
        item["id"] = None
        item["ballotOptions"][0]["politicalParty"] = party
    state["ballotItems"][0]["ballotOptions"].append(
        {"name": "Alice", "politicalParty": "WFP", "voteCount": 9}
    )
    state["ballotItems"].append(
        {"name": "Mayor", "ballotOptions": [{"name": "Alice", "voteCount": 2}]}
    )
    df = parse_enhancedvoting_json(
        {"results": [state, county]}, source_r2_key="raw/ny.json", state_abbr="NY"
    )
    assert df.is_summary.tolist() == [True, False, False, False]
    assert df.loc[~df.is_summary, "votes"].sum() == 51


@pytest.mark.parametrize(
    "abbr, name",
    [
        ("NY", "New York"),
        ("ID", "Idaho"),
        ("UT", "Utah"),
        ("IA", "Iowa"),
        ("OK", "Oklahoma"),
        ("HI", "Hawaii"),
        ("AR", "Arkansas"),
    ],
)
def test_namesake_county_survives_flat_state_rollup(abbr: str, name: str) -> None:
    state, county = _section(name, 100), _section(name, 70)
    other = _section("Albany" if abbr == "NY" else "Other County", 30)
    state["ballotItems"][0]["ballotOptions"][0]["groupResults"] = [
        {"groupName": "Mail", "voteCount": 45},
        {"groupName": "Early", "voteCount": 55},
    ]
    for sections in ([state, other, county], [county, other, state]):
        df = parse_enhancedvoting_json(
            {"results": sections}, source_r2_key="raw/flat.json", state_abbr=abbr
        )
        assert df.loc[df.is_summary, "jurisdiction_level"].tolist() == ["statewide"] * 2
        detail = df.loc[~df.is_summary]
        assert detail.jurisdiction_level.tolist() == ["county", "county"]
        assert detail.set_index("jurisdiction_name").votes.to_dict() == {
            other["name"]: 30,
            name: 70,
        }


def test_tied_namesakes_use_first_section_and_respect_supplied_state() -> None:
    df = parse_enhancedvoting_json(
        {
            "results": [
                _section("New York", 10),
                _section("Washington", 0),
                _section("NEW  YORK", 10),
            ]
        },
        source_r2_key="raw/ny.json",
        state_abbr="NY",
    )
    assert df.jurisdiction_level.tolist() == ["statewide", "county", "county"]
    assert df.is_summary.tolist() == [True, False, False]


@pytest.mark.parametrize(
    "parents",
    [
        ["Fulton County"],
        ["Town of Union"],
        ["Georgia", "Fulton County", "Town of Union"],
    ],
)
def test_flat_county_and_local_rollups_cover_only_lower_levels(parents: list[str]) -> None:
    sections = [_section(name, 90) for name in parents]
    sections += [_section("Precinct 1", 30), _section("Precinct 2", 60)]
    df = parse_enhancedvoting_json(
        {"results": sections}, source_r2_key="raw/ga.json", state_abbr="GA"
    )
    assert df.is_summary.tolist() == [True] * len(parents) + [False, False]
    assert df.loc[~df.is_summary, "jurisdiction_level"].tolist() == ["precinct"] * 2
    assert df.loc[~df.is_summary, "votes"].sum() == 90


def test_town_results_cannot_displace_an_unrelated_county() -> None:
    counties = [_section("County A", 60), _section("County B", 40)]
    town = dict(_section("Town A1", 60), countyName="County A")
    df = parse_enhancedvoting_json(
        {"results": counties, "localResults": [town]}, source_r2_key="raw/counties.json"
    )
    assert df.jurisdiction_level.tolist() == ["county", "county", "local"]
    assert df.is_summary.tolist() == [True, False, False]
    assert df.loc[~df.is_summary, "votes"].sum() == 100
    del town["countyName"]
    ambiguous = parse_enhancedvoting_json(
        {"results": counties, "localResults": [town]}, source_r2_key="raw/counties.json"
    )
    assert not ambiguous.loc[ambiguous.jurisdiction_name == "County B", "is_summary"].item()


def test_repeated_local_section_matches_only_its_own_jurisdiction() -> None:
    df = parse_enhancedvoting_json(
        {
            "results": [_section("County A", 60), _section("County B", 40)],
            "localResults": [_section("COUNTY  A", 60)],
        },
        source_r2_key="raw/counties.json",
    )
    assert df.is_summary.tolist() == [True, False, False]
    assert df.loc[~df.is_summary, "votes"].sum() == 100


def test_unlinked_local_results_do_not_imply_coverage_of_a_single_listed_county() -> None:
    df = parse_enhancedvoting_json(
        {
            "results": [_section("Georgia", 100), _section("County B", 40)],
            "localResults": [_section("Town A1", 60)],
        },
        source_r2_key="raw/ga.json",
        state_abbr="GA",
    )
    assert df.is_summary.tolist() == [True, False, False]
    assert df.loc[~df.is_summary, "votes"].sum() == 100


def test_precinct_prefix_identifies_only_the_most_specific_parent() -> None:
    df = parse_enhancedvoting_json(
        {
            "results": [
                _section("Lake", 7),
                _section("Lake View", 5),
                _section("Lake View Precinct 1", 5),
            ]
        },
        source_r2_key="raw/counties.json",
    )
    assert df.is_summary.tolist() == [False, True, False]
    assert df.loc[~df.is_summary, "votes"].sum() == 12


def test_choice_collisions_are_stable_across_counties_modes_and_input_order() -> None:
    rows = [
        dict(
            vendor="enhancedvoting",
            source_r2_key="raw/ga.json",
            contest_id="8",
            contest_name="Council",
            choice_name=name,
            party=party,
            choice_id=choice_id,
            jurisdiction_name=county,
            vote_type=mode,
            votes=votes,
            vendor_total_votes=5,
        )
        for county in ("Fulton", "DeKalb")
        for mode, votes in (("Early", 2), ("Mail", 3))
        for choice_id, name, party in (
            ("Write-in-8", "Write-in A", "D"),
            ("Write-in-8", "Write-in B", "D"),
            ("Write-in-8", "Write-in B", "R"),
            ("", "Write-in C", ""),
            ("real-id", "Other", ""),
        )
    ]
    mappings = []
    for source in (rows, list(reversed(rows))):
        df = finalize_enr_frame(source)
        assert len(df) == 20 and df["choice_id"].str.strip().ne("").all()
        assert df["choice_id"].nunique() == 5
        assert set(df.loc[df.choice_name == "Other", "choice_id"]) == {"real-id"}
        assert reconcile_vote_type_totals(df) == []
        mappings.append(df.set_index(["choice_name", "party"])["choice_id"].to_dict())
    assert mappings[0] == mappings[1]


def test_flat_results_and_reader_labels_preserve_the_stored_odcs_values() -> None:
    ri = parse_enhancedvoting_json(
        {"results": [_section("Rhode Island", 500), _section("Providence", 500)]},
        source_r2_key="raw/ri.json",
        state_abbr="RI",
    )
    frame = reporting_view(ri)
    assert frame["jurisdiction_level"].tolist() == ["state", "municipality"]
    assert ri["jurisdiction_level"].tolist() == ["statewide", "local"]
    assert frame.loc[~frame.is_summary, "votes"].sum() == 500
    pd.testing.assert_frame_equal(finalize_enr_frame(frame), ri)


def test_hart_writein_redaction_and_explicit_vote_counts() -> None:
    xml = b"""<Cvr><Contests>
      <Contest><Name>Board</Name>
        <WriteIn><Text>private transcription</Text><Value>1</Value></WriteIn>
        <WriteIn>
          <SelectionPosition HasIndication="yes" IsAllocable="yes"/>
        </WriteIn>
        <Option><Name>A</Name><Mark><Value>1</Value></Mark></Option>
        <Option><Name>B</Name><Value>0</Value></Option>
        <Undervote>2</Undervote>
      </Contest>
      <Contest><Name>Mayor</Name><Overvote/></Contest>
      <Contest><Name>Judge</Name><PrimaryNoVote/></Contest>
      <Contest><Name>Budget</Name><Option Name="Undervote" Value="1"/></Contest>
    </Contests></Cvr>"""
    df = aggregate_nist_or_hart_xml(xml, source_r2_key="raw/hart.xml")
    assert _votes(df) == {
        ("Board", "A"): 1,
        ("Board", "WRITE-IN"): 2,
        ("Board", "UNDERVOTE"): 2,
        ("Mayor", "OVERVOTE"): 1,
        ("Budget", "UNDERVOTE"): 1,
    }
    assert df.loc[df.is_undervote, "votes"].sum() == 3
    assert df.loc[df.is_overvote, "votes"].sum() == 1


def test_repeated_dominion_headers_do_not_add_yes_votes() -> None:
    rows = _dominion("5.7.17.9")
    rows[0] = '\ufeff"Salem, NJ",5.7.17.9\n'
    df = aggregate_cvr_delimited_lines(rows + rows, source_r2_key="raw/combined.csv")
    assert _votes(df) == {("Question 1", "Yes"): 2, ("Question 1", "No"): 4}
    assert set(df.election_label) == {"Salem, NJ"}


@pytest.mark.parametrize("missing", ["row", "one_label"])
def test_dominion_missing_candidate_header_refuses_ballot_numbers(missing: str) -> None:
    rows = _dominion("5.7.17.9")
    if missing == "row":
        del rows[2]
    else:
        rows[2] = rows[2].replace("Yes", "")
    with pytest.raises(ValueError, match="missing_dominion_candidate_headers"):
        aggregate_cvr_delimited_lines(rows, source_r2_key="raw/malformed.csv")


def test_repeated_choice_suffix_cannot_shadow_a_vendor_id() -> None:
    rows = [
        {"choice_id": cid, "choice_name": name, "votes": 1}
        for cid, name in (("wi", "Write-In"), ("wi", "Write-In"), ("wi#dup2", "Other"))
    ]
    df = finalize_enr_frame(rows)
    assert df.choice_id.nunique() == 3
    assert df.loc[df.choice_name == "Other", "choice_id"].item() == "wi#dup2"


def test_finalize_duplicate_indices_preserve_all_identical_choices_and_input_frame() -> None:
    batch = pd.DataFrame([{"choice_name": "Alice", "choice_id": "a", "votes": 2}])
    source = pd.concat([batch, batch, batch])
    df = finalize_enr_frame(source)
    assert df.index.tolist() == [0, 1, 2]
    assert df.choice_id.tolist() == ["a", "a#dup2", "a#dup3"]
    assert df.votes.sum() == 6
    assert source.index.tolist() == [0, 0, 0] and source.choice_id.tolist() == ["a"] * 3


def test_textual_flags_are_strict_and_missing_summary_uses_vendor_default() -> None:
    rows = [
        dict(
            vendor="clarity_summary_json",
            choice_name="Alice",
            votes=1,
            is_summary=flag,
            is_virtual_precinct=flag,
        )
        for flag in ("false", "0", " True ", "1", None)
    ]
    df = finalize_enr_frame(rows)
    assert df.is_summary.tolist() == [False, False, True, True, True]
    assert df.is_virtual_precinct.tolist() == [False, False, True, True, False]
    section = _section("Fulton", 42)
    section["ballotItems"][0]["ballotOptions"][0]["groupResults"] = [
        {"groupName": "Mail", "voteCount": 42, "isFromVirtualPrecinct": "false"}
    ]
    parsed = parse_enhancedvoting_json({"results": section}, source_r2_key="raw/group.json")
    assert not parsed.is_virtual_precinct.item()
    for column in ("is_summary", "is_virtual_precinct"):
        with pytest.raises(ValueError, match=column):
            finalize_enr_frame([dict(rows[0], **{column: "maybe"})])


def test_missing_numeric_flags_do_not_invalidate_zero_and_one() -> None:
    source = pd.DataFrame(
        {
            "choice_name": ["A", "B", "C"],
            "is_summary": [0, 1, None],
            "is_virtual_precinct": [1, None, 0],
        }
    )
    df = finalize_enr_frame(source)
    assert df.is_summary.tolist() == [False, True, False]
    assert df.is_virtual_precinct.tolist() == [True, False, False]


def test_underscore_write_in_ids_and_reporting_view_export() -> None:
    df = finalize_enr_frame(
        [
            dict(choice_name=name, jurisdiction_level="local", votes=1)
            for name in ("Write_In", "Ballot_WRITE_IN_A", "Overwrite_In", "Write_Inner")
        ]
    )
    assert df.choice_id.str.startswith("writein:").tolist() == [True, True, False, False]
    assert reporting_view(df).jurisdiction_level.tolist() == ["municipality"] * 4
    assert df.jurisdiction_level.tolist() == ["local"] * 4


def test_single_results_parent_covers_unnamed_same_level_and_local_parents() -> None:
    unnamed_parent = _section("", 500)
    del unnamed_parent["name"]
    unnamed = parse_enhancedvoting_json(
        {
            "results": unnamed_parent,
            "localResults": [_section("Fulton", 300), _section("DeKalb", 200)],
        },
        state_abbr="GA",
        source_r2_key="raw/ga_unnamed.json",
    )
    assert unnamed.loc[~unnamed.is_summary, "votes"].sum() == 500
    assert unnamed.loc[unnamed.jurisdiction_name == "", "is_summary"].all()

    same_level = parse_enhancedvoting_json(
        {
            "results": _section("Fulton County", 500),
            "localResults": [_section("Atlanta", 300), _section("Roswell", 200)],
        },
        state_abbr="GA",
        source_r2_key="raw/ga_same_level.json",
    )
    assert same_level.loc[~same_level.is_summary, "votes"].sum() == 500
    assert same_level.loc[same_level.jurisdiction_name == "Fulton County", "is_summary"].all()

    local_parent = parse_enhancedvoting_json(
        {
            "results": _section("City of Detroit", 500),
            "localResults": [_section("Absentee Counting Board", 500)],
        },
        state_abbr="MI",
        source_r2_key="raw/mi_detroit.json",
    )
    assert local_parent.loc[local_parent.jurisdiction_name == "City of Detroit", "is_summary"].all()
    assert not local_parent.loc[
        local_parent.jurisdiction_name == "Absentee Counting Board", "is_summary"
    ].any()


def test_consolidated_city_counties_stay_county_and_blank_flags_default() -> None:
    for label, st in (
        ("City and County of San Francisco", "CA"),
        ("City and County of Denver", "CO"),
        ("City and County of Honolulu", "HI"),
        ("City and County of Broomfield", "CO"),
    ):
        parsed = parse_enhancedvoting_json(
            {"results": _section(label, 120)}, state_abbr=st, source_r2_key=f"raw/{st}.json"
        )
        assert parsed.jurisdiction_level.item() == "county", label

    df = finalize_enr_frame(
        [
            dict(
                vendor="clarity_summary_json",
                choice_name="Alice",
                votes=1,
                is_summary="",
                is_virtual_precinct="   ",
            )
        ]
    )
    assert df.is_summary.item() is True
    assert df.is_virtual_precinct.item() is False
