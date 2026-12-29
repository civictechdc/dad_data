"""Synthetic vendor exports through the public CVR and ENR adapters and Silver readback."""

from __future__ import annotations

from collections.abc import Iterable
import csv
import io
from pathlib import Path
import zipfile

import duckdb
import pandas as pd
import pytest

from r2_silver_intake.intake.adapters.archive_unpacker import parse_cvr_zip
from r2_silver_intake.intake.adapters.cvr_canonical import (
    aggregate_cvr_delimited_lines,
    aggregate_cvr_zip_bytes,
    aggregate_ess_flat_csv,
    aggregate_nist_or_hart_xml,
    sniff_cvr_vendor_and_delimiter,
)
from r2_silver_intake.intake.adapters.enr import (
    ELECTION_RESULTS_ARROW_SCHEMA,
    ELECTION_RESULTS_COLUMNS,
    finalize_enr_frame,
    parse_clarity_detail_xml,
    parse_enhancedvoting_json,
    reconcile_vote_type_totals,
)
from r2_silver_intake.intake.adapters.enr_grain import reporting_view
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
