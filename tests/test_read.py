import datetime
import decimal
import gzip
import io
import json
from pathlib import Path
import tracemalloc
import zipfile

import httpx
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import read


def test_headers_become_plain_names():
    assert read.column_name("% Returned of total ballots") == "percent_returned_of_total_ballots"


def test_missing_codes_become_empty_and_values_stay_as_written():
    table = read.raw_table(
        "a",
        {"format": "csv", "missing": ["-999"], "add": {"year": 2022}},
        b"FIPS,E_HU\n01001,-999\n",
    )
    assert table.to_pylist() == [{"fips": "01001", "e_hu": None, "year": "2022"}]


def test_counts_of_births_in_a_year_are_not_about_voters():
    table = read.raw_table("a", {"format": "csv"}, b"births2020,rbirth2020\n5,1.2\n")
    assert table.column_names == ["births2020", "rbirth2020"]


@pytest.mark.parametrize("header", ["dateofbirth", "DOB", "Voter ID", "last_name", "birthstate"])
def test_files_about_single_voters_are_refused(header):
    with pytest.raises(ValueError, match="single voters"):
        read.raw_table("a", {"format": "csv"}, f"county,{header}\nADAMS,x\n".encode())


def test_socrata_never_asks_for_single_rows():
    with pytest.raises(ValueError, match="group by"):
        read.socrata_query("a", {})
    with pytest.raises(ValueError, match="single voters"):
        read.socrata_query("a", {"group": {"x": "dateofbirth"}})
    with pytest.raises(ValueError, match="single voters"):
        read.socrata_query("a", {"group": {"x": "county"}, "where": "dateofbirth > '2000'"})


def test_only_a_checked_column_name_gets_past_the_privacy_check():
    how = {"format": "csv", "columns": ["Year"], "not_personal": ["voterid_law"]}
    assert read.raw_table("a", how, b"Year,VoterID_Law\n2024,1\n").num_rows == 1
    with pytest.raises(ValueError, match="single voters"):
        read.raw_table("a", how, b"Year,VoterID_Law,Voter ID\n2024,1,2\n")


def test_a_compressed_file_with_no_header():
    how = {"format": "csv", "delimiter": "|", "names": ["zone", "county"]}
    table = read.raw_table("a", how, gzip.compress(b"201|McKinley\n"))
    assert table.to_pylist() == [{"zone": "201", "county": "McKinley"}]
    with pytest.raises(ValueError, match="single voters"):
        read.raw_table("a", {**how, "names": ["zone", "date_of_birth"]}, b"1|2\n")


def test_a_column_for_each_day_becomes_a_row_for_each_day():
    how = {"format": "csv", "names": ["county"], "stack": {"day": ["1", "2"]}, "missing": ["-9"]}
    assert read.raw_table("a", how, b"Lee,5,-9\n").to_pylist() == [
        {"county": "Lee", "day": "1", "value": "5"},
        {"county": "Lee", "day": "2", "value": None},
    ]


def test_a_wide_file_with_no_header_keeps_only_the_columns_named_by_place():
    how = {"format": "csv", "names": {"3": "people", "1": "block"}}
    assert read.raw_table("a", how, b"7,x,20\n").to_pylist() == [{"people": "20", "block": "7"}]


def test_files_with_the_same_rows_are_put_side_by_side():
    def packed(ages):
        file = io.BytesIO()
        with zipfile.ZipFile(file, "w") as inside:
            inside.writestr("places.txt", "1,Lee\n2,Ada\n")
            inside.writestr("ages.txt", ages)
        return file.getvalue()

    parts = [
        {"member": "places.txt", "names": ["record", "place"]},
        {"member": "ages.txt", "names": ["record", "adults"]},
    ]
    how = {"format": "csv", "beside": parts}
    assert read.raw_table("a", how, packed("1,5\n2,6\n")).to_pylist() == [
        {"record": "1", "place": "Lee", "adults": "5"},
        {"record": "2", "place": "Ada", "adults": "6"},
    ]
    with pytest.raises(ValueError, match="rows don't match"):
        read.raw_table("a", how, packed("2,6\n1,5\n"))


def test_uneven_rows_are_refused():
    with pytest.raises(ValueError, match="Expected 2 columns"):
        read.raw_table("a", {"format": "csv"}, b"a,b\n1\n")


def test_socrata_rows_with_an_absent_value():
    content = json.dumps([{"county": "ADAMS", "back": True, "row_count": "3"}]).encode()
    how = {"format": "socrata", "group": {"county": "county", "party": "party", "back": "x"}}
    assert read.raw_table("a", how, content).to_pylist() == [
        {"county": "ADAMS", "party": None, "back": "true", "row_count": "3"}
    ]


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    """Ask the program for a table's files, with each address standing for its own text."""

    def answer(locations: list[str], how: dict, columns: list[str]) -> list[dict]:
        files = [{"table": "t", "server": {"location": name}, "read": how} for name in locations]
        asked = {"downloads": str(tmp_path), "refresh": False, "files": files}
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(asked)))
        properties = [{"name": name} for name in columns]
        (tmp_path / "t.json").write_text(json.dumps({"schema": [{"properties": properties}]}))
        monkeypatch.setattr(read, "CONTRACTS", tmp_path)
        monkeypatch.setattr(read, "download", lambda address, how: f"a\n{address}\n".encode())
        read.main()
        return json.loads(capsys.readouterr().out)["files"]

    return answer


def test_answers_come_back_in_the_order_they_were_asked(run):
    answers = run(["x", "y"], {"format": "csv"}, ["a"])
    assert [pq.read_table(answer["path"]).to_pylist() for answer in answers] == [
        [{"a": "x"}],
        [{"a": "y"}],
    ]


def zipped(text: str) -> bytes:
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("in.csv", text)
    return packed.getvalue()


def test_a_wide_file_inside_a_zip_keeps_the_columns_asked_for():
    how = {"format": "csv", "member": "in.csv", "delimiter": "|", "columns": ["b"]}
    content = zipped("a|b|c\n1| x |3\n")
    assert read.raw_table("a", how, content).to_pylist() == [{"b": "x"}]
    assert read.raw_table("a", how, gzip.compress(content)).to_pylist() == [{"b": "x"}]


def test_files_inside_a_zip_can_be_read_together():
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as archive:
        archive.writestr("b/2.csv", "a\n2\n")
        archive.writestr("b/1.csv", "a\n1\n")
        archive.writestr("b/notes.txt", "x\n")
    how = {"format": "csv", "member": "b/*.csv"}
    assert read.raw_table("a", how, packed.getvalue()).to_pylist() == [{"a": "1"}, {"a": "2"}]
    with pytest.raises(ValueError, match="no file inside it"):
        read.raw_table("a", {**how, "member": "c/*.csv"}, packed.getvalue())


@pytest.mark.parametrize(
    ("name", "ignored"),
    [
        ("", True),
        ("b/", True),
        ("b/fake.csv/", True),
        ("b\\fake.csv\\", True),
        ("__MACOSX/b/1.csv", True),
        ("__macosx/b/4.csv", True),
        ("__MACOSX\\._1.csv", True),
        ("b/._2.csv", True),
        ("b\\._3.csv", True),
        (".DS_Store", True),
        ("b/.DS_Store", True),
        ("b/1.csv", False),
        ("b/my__MACOSX_ok.csv", False),
        ("b/data_._ok.csv", False),
    ],
)
def test_is_ignored_zip_member(name, ignored):
    assert read._is_ignored_zip_member(name) is ignored


def test_zip_wildcards_filter_metadata_and_fail_closed():
    junk = b"\x00\xff\xfe__GARBAGE__"
    mixed = io.BytesIO()
    with zipfile.ZipFile(mixed, "w") as archive:
        for name in ("b/1.csv", "b/2.csv", "b/my__MACOSX_ok.csv", "b/data_._ok.csv"):
            archive.writestr(name, f"a\n{name.split('/')[-1]}\n")
        for name in (
            "__MACOSX/b/1.csv",
            "__MACOSX/b/._1.csv",
            "b/._2.csv",
            "__MACOSX\\._1.csv",
            "b\\._3.csv",
            "__macosx/b/4.csv",
            ".DS_Store",
            "b/",
            "b/fake.csv/",
            "b\\fake.csv\\",
        ):
            archive.writestr(name, junk)
    expected = [{"a": n} for n in ("1.csv", "2.csv", "data_._ok.csv", "my__MACOSX_ok.csv")]
    for pat in ("*.csv", "b/*.csv", "*/*.csv"):
        assert (
            read.raw_table("a", {"format": "csv", "member": pat}, mixed.getvalue()).to_pylist()
            == expected
        )
    only_meta = io.BytesIO()
    with zipfile.ZipFile(only_meta, "w") as archive:
        for name in ("__MACOSX/a.csv", "._a.csv", "__MACOSX\\._a.csv", "dir.csv/", "dir.csv\\"):
            archive.writestr(name, junk)
    for call in (
        lambda: read.files_inside(only_meta.getvalue(), {"format": "csv", "member": "*.csv"}),
        lambda: read.raw_table("a", {"format": "csv", "member": "*.csv"}, only_meta.getvalue()),
    ):
        with pytest.raises(ValueError, match="no file inside it"):
            call()


def test_leaving_out_a_private_column_does_not_make_a_file_allowed():
    with pytest.raises(ValueError, match="date_of_birth"):
        read.raw_table("a", {"format": "csv", "columns": ["n"]}, b"n,date_of_birth\n1,2\n")
    how = {"format": "csv", "columns": ["n"], "member": "in.csv"}
    with pytest.raises(ValueError, match="date_of_birth"):
        read.raw_table("a", how, zipped("n,date_of_birth\n1,2\n"))


def test_a_big_file_inside_a_zip_is_never_held_unzipped():
    rows = 400_000
    content = zipped("n,wide\n" + f"1,{'x' * 200}\n" * rows)
    how = {"format": "csv", "columns": ["n"], "member": "in.csv"}
    # Warm lazy imports before tracing streaming peak memory.
    read.raw_table("a", {"format": "csv", "columns": ["n"]}, b"n,wide\n1,x\n")
    tracemalloc.start()
    table = read.raw_table("a", how, content)
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert table.num_rows == rows
    assert peak < rows * 200 / 2


def test_cast_votes_are_counted_and_no_ballot_is_kept():
    text = """2026 General,5.20,,,,,
,,,MAYOR (Vote For=1),MAYOR (Vote For=1),"PARKS, SEAT 1 (Vote For=2)","PARKS, SEAT 1 (Vote For=2)"
,,,A,B,C,D
CvrNumber,CountingGroup,PrecinctPortion,,,NP,NP
="1",Mail,1,1,0,1,1
="2",Mail,1,0,1,,
="3",Mail,2,0,0,="1",="0"
="4",Early,2,0,1,="",=""
="5",Early,3,*,*,,
"""
    how = {"format": "cast_votes", "member": "in.csv", "columns": ["CountingGroup"]}
    with pytest.raises(ValueError, match="not 0 or 1"):
        read.raw_table("a", how, zipped(text))
    how["missing"] = ["*"]
    table = read.raw_table("a", how, zipped(text))
    assert sorted(tuple(str(v) for v in row.values()) for row in table.to_pylist()) == [
        ("Early", "MAYOR (Vote For=1)", "1", "1"),
        ("Early", "MAYOR (Vote For=1)", "None", "1"),
        ("Mail", "MAYOR (Vote For=1)", "0", "1"),
        ("Mail", "MAYOR (Vote For=1)", "1", "2"),
        ("Mail", "PARKS, SEAT 1 (Vote For=2)", "1", "1"),
        ("Mail", "PARKS, SEAT 1 (Vote For=2)", "2", "1"),
    ]
    assert table.column_names == ["countinggroup", "contest", "marks", "ballots"]
    with pytest.raises(ValueError, match="single voters: voterid"):
        read.raw_table("a", how, zipped(text.replace("CvrNumber", "VoterId")))


def test_the_other_voting_system_gives_the_same_counts():
    text = """Cast Vote Record,Batch,Ballot Style,MAYOR (1),"PARKS (2)",
1,x,9,A (3),B (4),C (5)
2,x,9,undervote,B (4),undervote
3,x,9,overvote,overvote,overvote
4,x,9,A (3),,
"""
    table = read.raw_table("a", {"format": "cast_choices"}, text.encode())
    assert sorted(tuple(row.values()) for row in table.to_pylist()) == [
        ("MAYOR (1) (Vote For=1)", "0", "1"),
        ("MAYOR (1) (Vote For=1)", "1", "2"),
        ("MAYOR (1) (Vote For=1)", "2", "1"),
        ("PARKS (2) (Vote For=2)", "1", "1"),
        ("PARKS (2) (Vote For=2)", "2", "1"),
        ("PARKS (2) (Vote For=2)", "3", "1"),
    ]
    with pytest.raises(ValueError, match="single voters: voterid"):
        read.raw_table("a", {"format": "cast_choices"}, text.replace("Batch", "VoterId").encode())


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("Voter ID", "voter_id"),
        ("First Name", "first_name"),
        ("Last Name", "last_name"),
        ("Voter Name", "voter_name"),
        ("Voter-ID", "voter_id"),
        ("Date of Birth", "date_of_birth"),
    ],
)
def test_cast_vote_readers_normalize_private_headers_and_honor_not_personal(header, expected):
    dominion = """2026 General,5.20,,,,,
,,,MAYOR (Vote For=1),MAYOR (Vote For=1),"PARKS, SEAT 1 (Vote For=2)","PARKS, SEAT 1 (Vote For=2)"
,,,A,B,C,D
CvrNumber,CountingGroup,PrecinctPortion,,,NP,NP
="1",Mail,1,1,0,1,1
"""
    how_d = {"format": "cast_votes", "member": "in.csv", "columns": ["CountingGroup"]}
    for place in ("CvrNumber", "MAYOR (Vote For=1)"):  # a ballot's own column, then a contest
        tainted_d = zipped(dominion.replace(place, header))
        with pytest.raises(ValueError, match=f"single voters: {expected}"):
            read.raw_table("a", how_d, tainted_d)
        assert read.raw_table("a", {**how_d, "not_personal": [expected]}, tainted_d).num_rows > 0

    ess = """Cast Vote Record,Batch,Ballot Style,MAYOR (1)
1,x,9,A (3)
"""
    how_e = {"format": "cast_choices"}
    for place in ("Batch", "MAYOR (1)"):  # before and after Ballot Style
        tainted_e = ess.replace(place, header).encode()
        with pytest.raises(ValueError, match=f"single voters: {expected}"):
            read.raw_table("a", how_e, tainted_e)
        assert read.raw_table("a", {**how_e, "not_personal": [expected]}, tainted_e).num_rows > 0


def workbook(sheet, **how):
    """Read rows as if they came from a workbook."""

    class Book:
        def get_sheet_by_name(self, _):
            return self

        def to_python(self, skip_empty_area):
            assert not skip_empty_area
            return sheet

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(read.python_calamine.CalamineWorkbook, "from_filelike", lambda _: Book())
        return read.raw_table("a", {"format": "excel", "sheet": "s", **how}, b"").to_pylist()


def test_a_header_can_span_rows_and_unnamed_columns_are_left_out():
    sheet = [["Title", "", ""], ["County", "Reasons", ""], ["", "Late", ""], ["Yolo", 3.0, "x"]]
    assert workbook(sheet, header=[2, 3]) == [{"county": "Yolo", "late": "3"}]


def test_a_workbook_opens_only_when_its_voter_id_column_was_checked():
    sheet = [["State", "NoVoterID"], ["AL", 1.0]]
    how = {"columns": ["State"]}
    with pytest.raises(ValueError, match="single voters: novoterid"):
        workbook(sheet, **how)
    assert workbook(sheet, **how, not_personal=["novoterid"]) == [{"state": "AL"}]
    with pytest.raises(ValueError, match="single voters: voter_id"):
        workbook([[*sheet[0], "Voter ID"], ["AL", 1.0, 2.0]], **how, not_personal=["novoterid"])


def test_a_name_can_stand_over_two_columns_that_hold_the_same():
    sheet = [["Code", "Votes", "Code"], ["01", 5, "01"]]
    assert workbook(sheet) == [{"code": "01", "votes": "5"}]
    with pytest.raises(ValueError, match="more than one column is named Code"):
        workbook([*sheet, ["02", 6, "03"]])


def test_group_headings_can_be_part_of_a_column_name():
    sheet = [["", "Active", "", "Inactive"], ["", "Black", "White", "Black"], ["Lee", 1, 2, 3]]
    with pytest.raises(ValueError, match="more than one column is named Black"):
        workbook(sheet, header=[1, 2])
    how = {"header": [1, 2], "join_header": True}
    assert workbook(sheet, **how, names={"1": "county"}) == [
        {"county": "Lee", "active_black": "1", "active_white": "2", "inactive_black": "3"}
    ]
    with pytest.raises(ValueError, match="already named"):
        workbook(sheet, **how, names={"2": "county"})


def test_a_different_filter_is_a_different_download():
    how = {"group": {"x": "x"}}
    assert read.request("a", how) != read.request("a", {**how, "where": "y = 1"})


def test_a_publisher_that_refuses_programs_needs_a_file_saved_by_hand(tmp_path):
    # Unpinned, synthesized multi-page, and refresh=True must all fail closed.
    with pytest.raises(ValueError, match="sha256"):
        read.fetch("https://a.test/x.zip", {"by_hand": True}, tmp_path)
    with pytest.raises(ValueError, match="multi-page"):
        read.fetch(
            "https://a.test/layer",
            {"by_hand": True, "format": "arcgis", "sha256": "a" * 64},
            tmp_path,
        )
    with pytest.raises(ValueError, match="multi-page"):
        read.fetch(
            "https://a.test/list",
            {"by_hand": True, "format": "json", "next": "next", "sha256": "a" * 64},
            tmp_path,
        )
    with pytest.raises(ValueError, match="multi-page"):
        read.fetch(
            "https://a.test/socrata",
            {"by_hand": True, "format": "socrata", "group": {"x": "x"}, "sha256": "a" * 64},
            tmp_path,
        )
    # Pages that a build of ours merged before are read from that copy only.
    with pytest.raises(FileNotFoundError, match="from the last release"):
        read.fetch(
            "https://a.test/layer",
            {
                "by_hand": True,
                "merged_copy": True,
                "format": "arcgis",
                "columns": ["OBJECTID"],
                "sha256": "a" * 64,
            },
            tmp_path,
        )
    with pytest.raises(ValueError, match="cannot refresh"):
        read.fetch(
            "https://a.test/x.zip",
            {"by_hand": True, "sha256": "a" * 64},
            tmp_path,
            refresh=True,
        )
    import hashlib

    digest = hashlib.sha256(b"1").hexdigest()
    how = {"by_hand": True, "sha256": digest}
    with pytest.raises(FileNotFoundError, match="in a browser") as stopped:
        read.fetch("https://a.test/x.zip", how, tmp_path)
    Path(str(stopped.value).split("save it as ")[1]).write_bytes(b"1")
    raw, record = read.fetch("https://a.test/x.zip", how, tmp_path)
    assert (raw.read_bytes(), record["bytes"]) == (b"1", 1)
    with pytest.raises(ValueError, match="sha256"):
        read.fetch("https://a.test/x.zip", {**how, "sha256": "0" * 64}, tmp_path)
    same = read.fetch("https://a.test/x.zip", how, tmp_path)
    assert same == (raw, record)


def test_site_rules_fail_closed_and_hook_checks_redirects_and_pagination(monkeypatch):
    read.site_rules.cache_clear()
    seen_ua = []
    answers = {
        "https://closed.test/robots.txt": httpx.Response(
            200, text="User-agent: *\nDisallow: /data/*.zip\nDisallow: /query\nDisallow: /p2"
        ),
        "https://none.test/robots.txt": httpx.Response(404, text="User-agent: *\nDisallow: /"),
        "https://s3cdn.test/robots.txt": httpx.Response(
            403,
            headers={"server": "AmazonS3", "content-type": "application/xml"},
            text='<?xml version="1.0" encoding="UTF-8"?><Error><Code>AccessDenied</Code><Message>Access Denied</Message></Error>',
        ),
        "https://s3other.test/robots.txt": httpx.Response(
            403,
            headers={"server": "AmazonS3", "content-type": "application/xml"},
            text="<Error><Code>AccountProblem</Code></Error>",
        ),
        "https://xmlwaf.test/robots.txt": httpx.Response(
            403,
            headers={"server": "cloudflare", "content-type": "application/xml"},
            text="<Error><Code>AccessDenied</Code></Error>",
        ),
        "https://waf.test/robots.txt": httpx.Response(403, text="Forbidden"),
        "https://busy.test/robots.txt": httpx.Response(429, headers={"Retry-After": "1"}),
        "https://err.test/robots.txt": httpx.Response(503, text="Unavailable"),
        "https://open.test/robots.txt": httpx.Response(200, text="User-agent: *\nAllow: /"),
    }

    def fake_get(address, **kwargs):
        seen_ua.append(kwargs.get("headers", {}).get("User-Agent"))
        resp = answers[address]
        return httpx.Response(
            resp.status_code,
            headers=resp.headers,
            content=resp.content,
            request=httpx.Request("GET", address),
        )

    monkeypatch.setattr(read.httpx, "get", fake_get)
    try:
        read.refuse_closed("https://closed.test/other/x.zip")
        read.refuse_closed("https://none.test/data/x.zip")
        read.refuse_closed("https://s3cdn.test/ror/county.xlsx")
        assert all(ua == read.USER_AGENT for ua in seen_ua)
        with pytest.raises(PermissionError, match="by_hand"):
            read.download("https://closed.test/data/x.zip", {"format": "csv"})
        with pytest.raises(PermissionError, match="403"):
            read.refuse_closed("https://waf.test/data/x.zip")
        with pytest.raises(PermissionError, match="403"):
            read.refuse_closed("https://s3other.test/data/x.zip")
        with pytest.raises(PermissionError, match="403"):
            read.refuse_closed("https://xmlwaf.test/data/x.zip")
        with pytest.raises(httpx.HTTPStatusError) as busy_err:
            read.refuse_closed("https://busy.test/data/x.zip")
        assert busy_err.value.response.status_code == 429
        with pytest.raises(httpx.HTTPStatusError) as srv_err:
            read.refuse_closed("https://err.test/data/x.zip")
        assert srv_err.value.response.status_code == 503

        # Redirect, ArcGIS /query, and linked pagination must all be checked by event_hooks.
        def handler(request: httpx.Request) -> httpx.Response:
            if str(request.url) == "https://open.test/redirect":
                return httpx.Response(302, headers={"Location": "https://closed.test/data/x.zip"})
            if str(request.url) == "https://open.test/page1":
                return httpx.Response(
                    200, json={"results": [{"id": 1}], "next": "https://closed.test/p2"}
                )
            return httpx.Response(200, text="ok")

        transport = httpx.MockTransport(handler)
        orig_client = read._http_client
        monkeypatch.setattr(
            read,
            "_http_client",
            lambda: httpx.Client(
                headers={"User-Agent": read.USER_AGENT},
                follow_redirects=True,
                timeout=30,
                event_hooks={"request": [read._check_request_robots]},
                transport=transport,
            ),
        )
        with pytest.raises(PermissionError, match="by_hand"):
            read.download("https://open.test/redirect", {"format": "csv"})
        with pytest.raises(PermissionError, match="by_hand"):
            read.download(
                "https://open.test/page1",
                {"format": "json", "rows": "results", "next": "next", "columns": ["id"]},
            )
        with pytest.raises(PermissionError, match="by_hand"):
            read.download(
                "https://closed.test",
                {"format": "arcgis", "where": "1=1", "columns": ["id"]},
            )
        monkeypatch.setattr(read, "_http_client", orig_client)
    finally:
        read.site_rules.cache_clear()


def test_request_cache_key_includes_format_rows_and_next():
    base = {"format": "json", "rows": "a", "next": "n1"}
    assert read.request("https://a.test", base) != read.request(
        "https://a.test", {**base, "format": "csv"}
    )
    assert read.request("https://a.test", base) != read.request(
        "https://a.test", {**base, "rows": "b"}
    )
    assert read.request("https://a.test", base) != read.request(
        "https://a.test", {**base, "next": "n2"}
    )


def test_retry_after_header_and_xml_dtd_guard_and_pii_across_formats():
    req = httpx.Request("GET", "https://a.test")
    err = httpx.HTTPStatusError(
        "429", request=req, response=httpx.Response(429, headers={"Retry-After": "12"})
    )
    assert read.retry_delay(5, err) >= 12.0
    # XML DOCTYPE/ENTITY rejected (UTF-8 and UTF-16).
    with pytest.raises(ValueError, match="DOCTYPE or ENTITY"):
        read.read_xml(
            b'<!DOCTYPE foo [<!ENTITY xxe "bad">]><r/>', {"rows": "Grant", "columns": ["a"]}
        )
    with pytest.raises(ValueError, match="DOCTYPE or ENTITY"):
        read.read_xml("<!DOCTYPE foo><r/>".encode("utf-16"), {"rows": "Grant", "columns": ["a"]})
    # Unkept private keys refused in JSON, XML, HTML, fixed, PDF.
    with pytest.raises(ValueError, match="single voters"):
        read.read_json(b'[{"id": 1, "ssn": "000"}]', {"columns": ["id"]})
    with pytest.raises(ValueError, match="single voters"):
        read.read_xml(
            b"<r><G><id>1</id><first_name>A</first_name></G></r>", {"rows": "G", "columns": ["id"]}
        )
    with pytest.raises(ValueError, match="single voters"):
        read.read_html(
            b"<table><tr><th>id</th><th>dob</th></tr><tr><td>1</td><td>2</td></tr></table>",
            {"table": "id"},
        )
    with pytest.raises(ValueError, match="single voters"):
        read.read_fixed(b"12\n", {"columns": {"id": [1, 1], "ssn": [2, 2]}})
    # HTML5 omitted end tags + malformed colspan.
    html = b'<table><tr><th>State</th><th colspan="bad">A</th><th colspan="2">B<th>C</tr><tr><td>OH<td>1<td>2<td><td>3</tr></table>'
    assert read.read_html(html, {"table": "State"}).to_pylist() == [
        {"State": "OH", "A": "1", "B": "2", "": None, "C": "3"}
    ]


def test_a_site_that_asks_programs_to_stay_out_is_not_read(monkeypatch):
    read.site_rules.cache_clear()
    answers = {
        "https://closed.test/robots.txt": httpx.Response(
            200, text="User-agent: *\nDisallow: /data/*.zip"
        ),
        "https://none.test/robots.txt": httpx.Response(404, text="User-agent: *\nDisallow: /"),
    }
    monkeypatch.setattr(read.httpx, "get", lambda address, **_: answers[address])
    read.refuse_closed("https://closed.test/other/x.zip")
    read.refuse_closed("https://none.test/data/x.zip")
    with pytest.raises(PermissionError, match="by_hand"):
        read.download("https://closed.test/data/x.zip", {"format": "csv"})


def test_federal_awards_are_read_page_by_page():
    how = {"format": "usaspending", "filters": {"program_numbers": ["90.401"]}, "columns": ["ID"]}
    pages = {1: ("A1", True), 2: ("B2", False)}

    def answer(asked):
        name, more = pages[json.loads(asked.content)["page"]]
        body = {"results": [{"ID": name, "other": 1}], "page_metadata": {"hasNext": more}}
        return httpx.Response(200, json=body)

    with httpx.Client(transport=httpx.MockTransport(answer)) as client:
        rows = read.usaspending_rows(client, "https://a.test", how)
    table = read.raw_table("a", how, json.dumps(rows).encode())
    assert table.to_pylist() == [{"id": "A1"}, {"id": "B2"}]
    assert read.request("a", how) != read.request("a", {**how, "columns": ["Amount"]})


def test_a_map_table_is_read_until_the_server_says_it_is_done():
    how = {"format": "arcgis", "where": "Account='262'", "columns": ["ID", "Amount"]}

    def answer(asked):
        start = int(asked.url.params["resultOffset"])
        found = [{"attributes": {"ID": start + i, "Amount": "5.00"}} for i in range(2)]
        return httpx.Response(200, json={"features": found, "exceededTransferLimit": start < 2})

    with httpx.Client(transport=httpx.MockTransport(answer)) as client:
        rows = read.arcgis_rows(client, "https://a.test/0", how)
    table = read.raw_table("a", how, json.dumps(rows).encode())
    assert table["id"].to_pylist() == ["0", "1", "2", "3"]


def test_json_records_inside_an_answer():
    how = {"format": "json", "rows": "value", "columns": ["mcag", "countyCodes"]}
    content = json.dumps({"value": [{"mcag": "0144", "countyCodes": [23, 24], "x": 1}]}).encode()
    assert read.raw_table("a", how, content).to_pylist() == [
        {"mcag": "0144", "countycodes": "23;24"}
    ]


def test_json_records_can_stand_on_a_line_each():
    table = read.read_json(b'{"votes": 1}\n{"votes": 2}\n', {"lines": True, "columns": ["votes"]})
    assert table["votes"].to_pylist() == ["1", "2"]


def test_json_records_can_hold_records():
    record = {"state": "OH", "law": json.dumps({"audit": {"code": "yes"}})}
    how = {"format": "json", "rows": "area.features", "columns": ["state", "law.audit.code"]}
    content = json.dumps({"area": {"features": [record, {"state": "ND"}]}}).encode()
    assert read.raw_table("a", how, content).to_pylist() == [
        {"state": "OH", "law_audit_code": "yes"},
        {"state": "ND", "law_audit_code": None},
    ]


def test_a_list_kept_here_is_read_again_every_time(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    server = {"type": "local", "path": "answers.csv", "format": "csv"}
    for text in (b"a\n1\n", b"a\n2\n"):
        (tmp_path / "answers.csv").write_bytes(text)
        raw, _ = read.fetch(read.place(server), {"format": "csv"}, tmp_path / "downloads")
        assert raw.read_bytes() == text


def test_a_related_record_is_read_as_its_title():
    how = {"format": "jsonapi", "columns": ["title", "maker"]}

    def answer(asked):
        last = "page" in asked.url.params
        maker = {"type": "company", "id": "7"}
        body = {
            "data": [
                {
                    "attributes": {"title": "B" if last else "A"},
                    "relationships": {"maker": {"data": None if last else maker}},
                }
            ],
            "included": [{**maker, "attributes": {"title": "Acme"}}],
            "links": {} if last else {"next": {"href": "https://a.test/?page=2"}},
        }
        return httpx.Response(200, json=body)

    with httpx.Client(transport=httpx.MockTransport(answer)) as client:
        rows = read.jsonapi_rows(client, "https://a.test/", how)
    assert rows == [{"title": "A", "maker": "Acme"}, {"title": "B", "maker": None}]


def test_a_json_api_answer_can_hold_null_but_not_lack_a_part():
    maker = {"type": "company", "id": "7"}

    def rows(first, second=None):
        def answer(asked):
            return httpx.Response(200, json=second if "page" in asked.url.params else first)

        with httpx.Client(transport=httpx.MockTransport(answer)) as client:
            how = {"format": "jsonapi", "columns": ["title", "maker"]}
            return read.jsonapi_rows(client, "https://a.test/", how)

    def record(title, links):
        return {"attributes": {"title": title}, "relationships": links}

    linked = record("C", {"maker": {"data": maker}})
    first = {
        "data": [record("A", None), record("B", {"maker": None}), linked],
        "included": [{**maker, "attributes": {"name": "Acme"}}],
        "links": {"next": "https://a.test/?page=2"},
    }
    last = {"data": [record("D", {})], "included": None, "links": {"next": None}}
    assert [tuple(row.values()) for row in rows(first, last)] == [
        ("A", None),
        ("B", None),
        ("C", "Acme"),
        ("D", None),
    ]
    # Each of these would otherwise lose rows or a value without a word.
    for broken in (
        {"errors": [{"title": "Service is down"}]},
        {**last, "data": [linked]},
        {**last, "links": {"next": {"meta": {}}}},
    ):
        with pytest.raises(KeyError):
            rows(broken)
    # Nothing about single voters may be sent, even in a part that is not kept.
    for private in (
        {**last, "data": [{"attributes": {"title": "E", "ssn": "x"}}]},
        {**last, "included": [{**maker, "attributes": {"first_name": "x"}}]},
    ):
        with pytest.raises(ValueError, match="single voters"):
            rows(private)


def test_a_file_with_no_separators():
    how = {"format": "fixed", "columns": {"id": [1, 3], "dollars": [4, 8]}, "encoding": "latin1"}
    content = "001   12\r\n002  345\r\n".encode("latin1")
    assert read.raw_table("a", how, content).to_pylist() == [
        {"id": "001", "dollars": "12"},
        {"id": "002", "dollars": "345"},
    ]


def test_json_pages_are_read_until_there_is_no_next_one():
    how = {"format": "json", "rows": "results", "next": "next", "columns": ["id"]}

    def answer(asked):
        last = "page" in asked.url.params
        body = {"next": None if last else "https://a.test/?page=2", "results": [{"id": int(last)}]}
        return httpx.Response(200, json=body)

    with httpx.Client(transport=httpx.MockTransport(answer)) as client:
        content = read.linked_rows(client, "https://a.test/", how)
    assert read.raw_table("a", how, content).to_pylist() == [{"id": "0"}, {"id": "1"}]


def test_sums_are_asked_of_the_publisher():
    how = {"group": {"year": "year"}, "totals": {"dollars": "sum(amount)"}}
    asked = read.socrata_query("a", how)["$select"]
    assert asked == "year AS year, sum(amount) AS dollars, count(*) AS row_count"
    with pytest.raises(ValueError, match="single voters"):
        read.socrata_query("a", {**how, "totals": {"x": "max(date_of_birth)"}})


def test_rows_can_be_searched_for_the_words_on_a_list(tmp_path, monkeypatch):
    monkeypatch.setattr(read, "CONTRACTS", tmp_path)
    (tmp_path / "companies.csv").write_text("words,company\nKNOW INK,KNOWiNK\nRUNBECK,Runbeck\n")
    how = {"group": {"vendor": "vendor"}, "search": {"vendor": "companies.csv"}, "where": "x=1"}
    assert read.socrata_query("a", how)["$where"] == (
        "(x=1) AND (upper(vendor) like '%KNOW%INK%' OR upper(vendor) like '%RUNBECK%')"
    )
    before = read.request("a", how)
    (tmp_path / "companies.csv").write_text("words,company\nRUNBECK,Runbeck\n")
    assert read.request("a", how) != before


def test_quote_marks_can_be_part_of_the_text():
    content = b'a\tb\n1\t"so\n2\t"yes" and no\n'
    how = {"format": "csv", "delimiter": "\t", "quote": False}
    rows = [{"a": "1", "b": '"so'}, {"a": "2", "b": '"yes" and no'}]
    assert read.raw_table("a", how, content).to_pylist() == rows


def test_a_checked_birth_year_is_never_read():
    how = {"format": "csv", "columns": ["wait"], "not_personal": ["birthyr"]}
    assert read.raw_table("a", how, b"wait,birthyr\n1,1970\n").to_pylist() == [{"wait": "1"}]


def test_only_so_many_broken_rows_may_be_left_out():
    content = b"a,b\n1,2\n3\n4,5\n"
    how = {"format": "csv", "bad_rows": 1}
    assert read.raw_table("a", how, content)["a"].to_pylist() == ["1", "4"]
    with pytest.raises(ValueError, match="Expected 2 columns"):
        read.raw_table("a", how, content + b"6\n")
    with pytest.raises(ValueError, match="Expected 2 columns"):
        read.raw_table("a", {"format": "csv"}, content)


def test_donor_names_are_never_kept():
    content = b"LastName,Amount\nx,1\n"
    how = {"format": "csv", "not_personal": ["lastname"], "columns": ["Amount"]}
    assert read.raw_table("a", how, content).column_names == ["amount"]
    with pytest.raises(ValueError, match="single voters"):
        read.raw_table("a", {**how, "columns": ["LastName"]}, content)


def drawn_pdf(*pages: list[tuple[int, int, str]], place: str = "{x} {y} Td") -> bytes:
    """Each page is a list of words and where they stand."""
    kids = " ".join(f"{i} 0 R" for i in range(3, 3 + 2 * len(pages), 2))
    parts = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>",
    ]
    for words in pages:
        drawn = " ".join(
            f"BT /F1 10 Tf {place.format(x=x, y=y, right=300 - y)} ({word}) Tj ET"
            for x, y, word in words
        )
        parts += [
            (
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 300] /Contents {len(parts) + 2} 0 R"
                " /Resources << /Font << /F1 << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> >> >> >>"
            ),
            f"<< /Length {len(drawn)} >>\nstream\n{drawn}\nendstream",
        ]
    body = "".join(f"{i} 0 obj\n{part}\nendobj\n" for i, part in enumerate(parts, 1))
    trailer = f"trailer\n<< /Root 1 0 R /Size {len(parts) + 1} >>"
    return f"%PDF-1.4\n{body}{trailer}\n%%EOF\n".encode()


def test_a_pdf_table_is_read_by_where_its_columns_are():
    content = drawn_pdf(
        [(10, 200, "Cape"), (40, 200, "May"), (120, 200, "5,558"), (10, 180, "Warren")],
        [(10, 200, "Essex"), (120, 200, "12")],
    )
    how = {"format": "pdf", "columns": {"county": [0, 100], "votes": [100, 200]}}
    first = [{"county": "Cape May", "votes": "5,558"}, {"county": "Warren", "votes": None}]
    second = [{"county": "Essex", "votes": "12"}]
    assert read.raw_table("a", how, content).to_pylist() == first
    assert read.raw_table("a", {**how, "page": 2}, content).to_pylist() == second
    assert read.raw_table("a", {**how, "page": "all"}, content).to_pylist() == first + second
    assert read.raw_table("a", {**how, "page": [1, 2]}, content).to_pylist() == first + second
    numbered = read.raw_table("a", {**how, "page": [2, 2], "line": True}, content).to_pylist()
    assert numbered == [{"county": "Essex", "votes": "12", "line": "1"}]


def test_a_pdf_page_printed_sideways_is_turned():
    words = [(10, 200, "East"), (40, 200, "Haven"), (120, 200, "5,558"), (10, 180, "Warren")]
    content = drawn_pdf(words, place="0 1 -1 0 {right} {x} Tm")
    how = {"format": "pdf", "turned": True, "columns": {"town": [0, 100], "votes": [100, 200]}}
    rows = [{"town": "East Haven", "votes": "5,558"}, {"town": "Warren", "votes": None}]
    assert read.raw_table("a", how, content).to_pylist() == rows


def test_a_web_page_is_read_by_its_headings():
    page = b"""<style>h2 {}</style><h1>Ohio</h1><h2><b>Who</b> can ask</h2><p>Candidate<br/>
        A &amp; B</p><script>x</script><p>Notes.</p><h2>Cost</h2><p>None</p>"""
    how = {"format": "html", "columns": {"who": "Who can ask", "cost": "Cost"}}
    assert read.raw_table("a", how, page).to_pylist() == [
        {"who": "Candidate\nA & B\nNotes.", "cost": "None"}
    ]
    with pytest.raises(ValueError, match="0 headings say 'Costs'"):
        read.raw_table("a", {**how, "columns": {"cost": "Costs"}}, page)
    with pytest.raises(ValueError, match="2 headings say 'Cost'"):
        read.raw_table("a", {**how, "columns": {"cost": "Cost"}}, page + b"<h2>Cost</h2>")


def test_a_dropped_connection_is_tried_again(tmp_path, monkeypatch) -> None:
    waits, answers = [], [httpx.RemoteProtocolError("dropped"), b"a\n1\n"]

    def download(address, how):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(read, "download", download)
    monkeypatch.setattr(read.time, "sleep", waits.append)
    monkeypatch.setattr(read.random, "uniform", lambda low, high: high / 2)
    raw, _ = read.fetch("https://example.org/a.csv", {"format": "csv"}, tmp_path)
    assert raw.read_bytes() == b"a\n1\n"
    assert waits == [5.625]


def test_a_json_name_that_no_record_has_stops_the_build():
    records = b'[{"county": "Ada", "votes": 5}, {"county": "Elmore"}]'
    assert read.read_json(records, {"columns": ["county", "votes"]}).num_rows == 2
    with pytest.raises(ValueError, match="no record has ballots"):
        read.read_json(records, {"columns": ["county", "ballots"]})


def test_no_depth_hides_a_column_about_single_voters():
    deep = {"Voter ID": "x"}
    for _ in range(50):
        deep = {"in": [deep]}
    with pytest.raises(ValueError, match="single voters: voter_id"):
        read.read_json(json.dumps([{"id": 1, **deep}]).encode(), {"columns": ["id"]})
    with pytest.raises(ValueError, match="single voters: voter_id"):
        read.raw_table("a", {"format": "ranked_votes"}, _ranked_zip([], doc_extra=deep))
    # Deeper than Python can follow stops too. It must never pass unseen.
    text = '[{"id": 1, "in": ' + "[" * 5000 + '{"Voter ID": "x"}' + "]" * 5000 + "}]"
    with pytest.raises(RecursionError):
        read.read_json(text.encode(), {"columns": ["id"]})


def test_each_part_of_an_xml_file_with_one_name_is_a_row():
    file = b"""<Return xmlns="http://www.irs.gov/efile"><Schedule>
      <Grant><Name>ADA COUNTY</Name><Address><City>BOISE</City></Address><Cash>5</Cash></Grant>
      <Grant><Name>ELMORE COUNTY</Name></Grant></Schedule></Return>"""
    settings = {"rows": "Grant", "columns": ["Name", "Address.City", "Cash"]}
    assert read.read_xml(file, settings).to_pylist() == [
        {"Name": "ADA COUNTY", "Address.City": "BOISE", "Cash": "5"},
        {"Name": "ELMORE COUNTY", "Address.City": None, "Cash": None},
    ]
    with pytest.raises(ValueError, match="two parts with one name"):
        read.read_xml(b"<a><Grant><Name>X</Name><Name>Y</Name></Grant></a>", settings)


@pytest.mark.parametrize(
    ("file", "expected"),
    [
        (b'<a voter_id="x"><row><n>1</n></row></a>', "voter_id"),
        (b'<a><other dob="x"/><row><n>1</n></row></a>', "dob"),
        (b'<a><row last_name="x"><n>1</n></row></a>', "last_name"),
        (b'<a xmlns:p="urn:p"><row><n p:DateOfBirth="x">1</n></row></a>', "dateofbirth"),
    ],
)
def test_an_xml_attribute_about_single_voters_is_refused_anywhere(file, expected):
    how = {"format": "xml", "rows": "row", "columns": ["n"]}
    with pytest.raises(ValueError, match=f"single voters: {expected}"):
        read.raw_table("a", how, file)
    checked = read.raw_table("a", {**how, "not_personal": [expected]}, file)
    assert checked.to_pylist() == [{"n": "1"}]


def test_a_tax_return_is_still_read_when_its_signer_block_has_an_ssn_part():
    # Most IRS returns in `election_grants_990` have one, far from the grants. It is not kept.
    file = b"""<Return><ReturnHeader><SigningOfficerGrp><SSN>x</SSN></SigningOfficerGrp></ReturnHeader>
      <Grant recipientId="1"><Cash>5</Cash></Grant></Return>"""
    how = {"format": "xml", "rows": "Grant", "columns": ["Cash"]}
    assert read.raw_table("a", how, file).to_pylist() == [{"cash": "5"}]


CONTRACT = {
    "schema": [
        {
            "properties": [
                {"name": "Year"},
                {"name": "mail", "transformLogic": "whole(coalesce(raw.mail, raw.by_mail))"},
                {"name": "early", "transformLogic": "whole(raw.early)"},
            ]
        }
    ]
}


def test_a_column_renamed_in_one_file_stops_the_build():
    first, second = ["year", "mail", "early"], ["year", "by_mail", "early"]
    read.refuse_absent(CONTRACT, [({}, first), ({}, second)])
    renamed = ["year", "mail", "early_voting"]
    with pytest.raises(ValueError, match=r"nothing for \['early'\]"):
        read.refuse_absent(CONTRACT, [({}, first), ({}, renamed)])
    read.refuse_absent(CONTRACT, [({}, first), ({"absent": ["early"]}, renamed)])
    read.refuse_absent(CONTRACT, [({}, first), ({"columns": renamed}, renamed)])


def test_a_note_about_an_absent_column_goes_once_the_column_is_back():
    names = ["year", "mail", "early"]
    # Order-insensitive `absent` equality and SQL string literal ignoring.
    read.refuse_absent(CONTRACT, [({}, names)])
    multi = {
        "schema": [
            {
                "properties": [
                    {"name": "a", "transformLogic": "CASE WHEN x = 'mail' THEN raw.a END"},
                    {"name": "b", "transformLogic": "raw.b"},
                ]
            }
        ]
    }
    read.refuse_absent(multi, [({}, ["a", "b"]), ({"absent": ["b", "a"]}, ["z"])])


def test_read_parquet_vectorized_matches_text_and_checks_not_personal():
    import pyarrow as pa

    buf = io.BytesIO()
    pq.write_table(
        pa.table(
            {
                "i": [1, None, 3],
                "f": [2.0, 2.5, 1e12],
                "b": [True, False, None],
                "s": [" ok ", "  ", None],
                "voterid_flag": ["1", "0", "1"],
            }
        ),
        buf,
    )
    raw = buf.getvalue()
    with pytest.raises(ValueError, match="voterid_flag"):
        read.read_parquet(raw, {"format": "parquet", "columns": ["i"]})
    out = read.read_parquet(
        raw,
        {"format": "parquet", "columns": ["i", "f", "b", "s"], "not_personal": ["voterid_flag"]},
    )
    assert out.to_pylist() == [
        {"i": "1", "f": "2", "b": "true", "s": "ok"},
        {"i": None, "f": "2.5", "b": "false", "s": None},
        {"i": "3", "f": "1000000000000", "b": None, "s": None},
    ]


def test_main_handles_empty_files_list(tmp_path, monkeypatch, capsys):
    asked = {
        "downloads": str(tmp_path),
        "refresh": False,
        "files": [
            {
                "table": "t",
                "server": {"location": "x"},
                "read": {"format": "csv", "file": "{y}.csv", "each": {"y": []}},
            }
        ],
    }
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(asked)))
    monkeypatch.setattr(read, "CONTRACTS", tmp_path)
    read.main()
    assert json.loads(capsys.readouterr().out)["files"] == [
        {"path": str(tmp_path / "t_0.parquet"), "record": {"files": []}}
    ]


def test_stream_download_detects_html_stub_across_chunks(tmp_path, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        class ChunkedStream(httpx.SyncByteStream):
            def __iter__(self):
                yield b"\r\n"
                yield b"<!DOC"
                yield b"TYPE html><html><body>blocked</body></html>"

        return httpx.Response(
            200, headers={"content-type": "application/octet-stream"}, stream=ChunkedStream()
        )

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(read, "refuse_closed", lambda address: None)
    monkeypatch.setattr(
        read,
        "_http_client",
        lambda: httpx.Client(headers={"User-Agent": read.USER_AGENT}, transport=transport),
    )
    dest = tmp_path / "out.csv"
    with pytest.raises(ValueError, match="HTML response stub"):
        read._stream_download_to_file("https://open.test/data.csv", {"format": "csv"}, dest)
    assert not dest.exists()


def test_names_replace_a_header():
    how = {"format": "csv", "header": [2], "names": ["contest", "votes"]}
    assert read.raw_table("a", how, b"Results\nName,Name\nMayor,5\n").to_pylist() == [
        {"contest": "Mayor", "votes": "5"}
    ]
    sheet = [["Name", "Name"], ["Mayor", 5]]
    assert workbook(sheet, names=["contest", "votes"]) == [{"contest": "Mayor", "votes": "5"}]


def test_one_server_can_stand_for_many_files():
    how = {
        "format": "csv",
        "file": "{year}/{type}.csv",
        "each": {"year": [2022, 2024], "type": ["mail", "early"]},
        "member": "{type}*",
        "add": {"state": "PA"},
    }
    files = read.every_file({"server": {"location": "https://example.org/"}, "read": how})
    assert [address for address, _ in files] == [
        "https://example.org/2022/mail.csv",
        "https://example.org/2022/early.csv",
        "https://example.org/2024/mail.csv",
        "https://example.org/2024/early.csv",
    ]
    assert files[1][1] == {
        "format": "csv",
        "member": "early*",
        "add": {"year": 2022, "type": "early", "state": "PA"},
    }


def test_many_files_of_one_server_become_one_table(run):
    how = {"format": "csv", "file": "{year}.csv", "each": {"year": [2022, 2024]}}
    [answer] = run(["x/"], how, ["a", "year"])
    assert pq.read_table(answer["path"]).to_pylist() == [
        {"a": "x/2022.csv", "year": "2022"},
        {"a": "x/2024.csv", "year": "2024"},
    ]
    assert len(answer["record"]["files"]) == 2


def test_ranked_ballots_are_counted_by_their_choices():
    def mark(person, rank, vote=True):
        return {"CandidateId": person, "Rank": rank, "IsVote": vote, "IsAmbiguous": False}

    def ballot(*marks, over=0):
        contest = {"Id": 1, "Marks": list(marks), "Overvotes": over}
        return {"Original": {"Cards": [{"Contests": [contest]}]}}

    first = ballot(mark(7, 1), mark(8, 2))
    corrected = {**ballot(), "Modified": {"IsCurrent": True, **first["Original"]}}
    several = ballot(mark(7, 1, vote=False), mark(8, 1, vote=False), over=1)
    lists = {
        "ContestManifest.json": [{"Id": 1, "Description": "Mayor", "VoteFor": 1, "NumOfRanks": 2}],
        "CandidateManifest.json": [
            {"Id": 7, "Description": "Ann"},
            {"Id": 8, "Description": "Bo"},
        ],
    }
    file = io.BytesIO()
    with zipfile.ZipFile(file, "w") as held:
        for name, items in lists.items():
            held.writestr(name, json.dumps({"List": items}))
        held.writestr("CvrExport_1.json", json.dumps({"Sessions": [first, corrected]}))
        held.writestr("CvrExport_2.json", json.dumps({"Sessions": [several, ballot(mark(8, 2))]}))
    blank = {"contest": "Mayor", "ranks": "2", "choice_1": None, "choice_2": None, "ballots": "1"}
    assert read.raw_table("a", {"format": "ranked_votes"}, file.getvalue()).to_pylist() == [
        {**blank, "choice_1": "Ann", "choice_2": "Bo", "ballots": "2"},
        {**blank, "choice_1": "overvote"},
        {**blank, "choice_2": "Bo"},
    ]


def _ranked_zip(
    sessions: list[dict],
    *,
    doc_extra: dict | None = None,
    candidate_extra: dict | None = None,
    extra: dict[str, bytes] | None = None,
    include_cvr: bool = True,
) -> bytes:
    lists = {
        "ContestManifest.json": [{"Id": 1, "Description": "Mayor", "VoteFor": 1, "NumOfRanks": 1}],
        "CandidateManifest.json": [{"Id": 7, "Description": "Ann", **(candidate_extra or {})}],
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as held:
        for name, items in lists.items():
            held.writestr(name, json.dumps({"List": items}))
        if include_cvr:
            held.writestr(
                "CvrExport_1.json", json.dumps({**(doc_extra or {}), "Sessions": sessions})
            )
        for name, body in (extra or {}).items():
            held.writestr(name, body)
    return buf.getvalue()


def test_ranked_votes_ignores_metadata_and_fails_closed():
    junk = b"\x00\xff\xfe__GARBAGE__"
    meta = dict.fromkeys(
        (
            "__MACOSX/CvrExport_1.json",
            "__MACOSX/._CvrExport_1.json",
            "._CvrExport_1.json",
            "CvrExport_sub/._CvrExport_2.json",
            "CvrExport_sub/__MACOSX/CvrExport_3.json",
            "CvrExport_sub\\._4.json",
            "CvrExport_sub\\__MACOSX\\5.json",
            "CvrExport_dir/",
        ),
        junk,
    )
    mark = {"CandidateId": 7, "Rank": 1, "IsVote": True, "IsAmbiguous": False}
    session = {"Original": {"Cards": [{"Contests": [{"Id": 1, "Marks": [mark], "Overvotes": 0}]}]}}
    assert read.raw_table(
        "a", {"format": "ranked_votes"}, _ranked_zip([session], extra=meta)
    ).to_pylist() == [{"contest": "Mayor", "ranks": "1", "choice_1": "Ann", "ballots": "1"}]
    with pytest.raises(ValueError, match=r"no file inside it is named CvrExport_\*\.json"):
        read.raw_table(
            "a", {"format": "ranked_votes"}, _ranked_zip([], extra=meta, include_cvr=False)
        )


@pytest.mark.parametrize(
    ("where", "expected"),
    [
        ("session", "voter_id"),
        ("inactive_modified", "last_name"),
        ("inactive_original", "date_of_birth"),
        ("card", "first_name"),
        ("contest", "voter_id"),
        ("mark", "voter_id"),
        ("top_level", "voter_id"),
        ("nested_session", "first_name"),
        ("nested_mark", "dob"),
    ],
)
def test_ranked_votes_refuses_private_keys_even_in_inactive_versions(where, expected):
    mark: dict = {"CandidateId": 7, "Rank": 1, "IsVote": True, "IsAmbiguous": False}
    if where == "mark":
        mark["Voter ID"] = "secret"
    elif where == "nested_mark":
        mark["Metadata"] = {"DOB": "1990-01-01"}
    contest: dict = {"Id": 1, "Marks": [mark], "Overvotes": 0}
    if where == "contest":
        contest["Voter ID"] = "secret"
    card: dict = {"Contests": [contest]}
    if where == "card":
        card["First Name"] = "secret"
    orig: dict = {"Cards": [card]}
    modified: dict = {"IsCurrent": False}
    session: dict = {"Original": orig, "Modified": modified}
    doc_extra = {"Voter ID": "secret"} if where == "top_level" else None
    if where == "session":
        session["Voter-ID"] = "secret"
    elif where == "nested_session":
        session["Voter"] = {"First Name": "Jane", "Last Name": "Doe"}
    elif where == "inactive_modified":
        modified["Last Name"] = "secret"
    elif where == "inactive_original":
        orig = {"Cards": [{"Contests": [contest]}], "Date of Birth": "1990-01-01"}
        modified = {
            "IsCurrent": True,
            "Cards": [{"Contests": [{"Id": 1, "Marks": [], "Overvotes": 0}]}],
        }
        session = {"Original": orig, "Modified": modified}

    with pytest.raises(ValueError, match=f"single voters: {expected}"):
        read.raw_table("a", {"format": "ranked_votes"}, _ranked_zip([session], doc_extra=doc_extra))


def test_ranked_votes_allows_public_manifest_null_modified_and_not_personal():
    mark = {"CandidateId": 7, "Rank": 1, "IsVote": True, "IsAmbiguous": False}
    contest = {"Id": 1, "Marks": [mark], "Overvotes": 0}
    sessions = [
        {"Original": {"Cards": [{"Contests": [contest]}]}, "Modified": None},
        {
            "Original": {"Cards": [{"Contests": [contest]}]},
            "Modified": {"IsCurrent": False, "Cards": [None, {"Contests": [None, "str"]}]},
        },
    ]
    archive = _ranked_zip(sessions, candidate_extra={"First Name": "Ann"})
    table = read.raw_table("a", {"format": "ranked_votes"}, archive)
    assert table.to_pylist() == [
        {"contest": "Mayor", "ranks": "1", "choice_1": "Ann", "ballots": "2"}
    ]

    checked = _ranked_zip(
        [{"Original": {"Cards": [{"Contests": [contest]}]}, "Voter ID": "public-flag"}]
    )
    assert (
        read.raw_table(
            "a", {"format": "ranked_votes", "not_personal": ["voter_id"]}, checked
        ).num_rows
        == 1
    )


def test_a_ranked_ballot_can_hold_null_but_not_lack_a_part():
    def counted(cards):
        archive = _ranked_zip([{"Original": {"Cards": cards}}])
        return read.raw_table("a", {"format": "ranked_votes"}, archive).to_pylist()

    contest = {"Id": 1, "Marks": None, "Overvotes": 0}
    blank = {"contest": "Mayor", "ranks": "1", "choice_1": None, "ballots": "1"}
    assert counted([{"Contests": [contest]}, {"Contests": None}]) == [blank]
    assert counted(None) == []
    # A part that is absent, not null, means the file has changed, so a vote could go uncounted.
    vote = {"CandidateId": 7, "Rank": 1, "IsVote": True, "IsAmbiguous": False}
    for name in ("Marks", "IsVote", "IsAmbiguous"):
        lacking = {**contest, "Marks": [{k: v for k, v in vote.items() if k != name}]}
        lacking = {k: v for k, v in lacking.items() if k != name}
        with pytest.raises(KeyError, match=name):
            counted([{"Contests": [lacking]}])
    with pytest.raises(KeyError, match="Contests"):
        counted([{}])


def test_a_checked_column_can_be_kept_only_with_the_values_listed():
    how = {"format": "csv", "only_values": {"voter_id": ["none", "strict_photo"]}}
    rules = b"state,voter_id\nAL,strict_photo\nCA,none\nND,\n"
    assert read.raw_table("a", how, rules)["voter_id"].to_pylist() == ["strict_photo", "none", None]
    with pytest.raises(ValueError, match="voter_id holds a value") as stop:
        read.raw_table("a", how, b"state,voter_id\nAL,strict_photo\nCA,8675309\n")
    assert "8675309" not in str(stop.value)
    with pytest.raises(ValueError, match="single voters: birth_date"):
        read.raw_table("a", how, b"voter_id,birth_date\nnone,x\n")
    with pytest.raises(ValueError, match="single voters: voter_id"):
        read.raw_table("a", {"format": "csv", "not_personal": ["voter_id"]}, rules)


def test_a_table_on_a_web_page_is_found_by_its_first_column():
    page = b"""<table><tr><th>Year</th></tr></table><p>State</p>
        <table><thead><tr><th> State </th><th>Score</th></tr></thead>
        <tr><td><a href="/ny">New
        York</a></td><td>3/5</td></tr></table>"""
    how = {"format": "html", "table": "State"}
    assert read.raw_table("a", how, page).to_pylist() == [{"state": "New York", "score": "3/5"}]
    with pytest.raises(ValueError, match="0 tables start with 'City'"):
        read.raw_table("a", {**how, "table": "City"}, page)


def test_a_table_on_a_web_page_can_lack_a_row_tag_and_have_wide_cells():
    page = b"""<table><th></th><th colspan='2'>Voters</th></tr>
        <tr><th>County</th><th>Registered</th><th>Voted</th></tr>
        <tr><td>Ada</td><td>5</td><td>4</td></tr></table>"""
    how = {"format": "html", "table": "", "names": ["county", "registered", "voted"]}
    rows = read.raw_table("a", how, page).to_pylist()
    assert [list(row.values()) for row in rows] == [
        ["County", "Registered", "Voted"],
        ["Ada", "5", "4"],
    ]


def test_by_hand_r2_mirror_downloads_verifies_and_fails_closed(tmp_path, monkeypatch):
    import hashlib

    payload = b"a,b\n1,2\n"
    digest = hashlib.sha256(payload).hexdigest()
    mirror_key = f"raw/dad_data_mirrors/{digest}/sample.csv"
    how = {"by_hand": True, "format": "csv", "sha256": digest, "mirror_key": mirror_key}

    # Invalid mirror_key format, dot traversal, empty, non-string, or sha256 mismatch fail closed.
    for key in (
        "raw/other/sample.csv",
        f"raw/dad_data_mirrors/{'0' * 64}/sample.csv",
        f"raw/dad_data_mirrors/{digest}/..",
        f"raw/dad_data_mirrors/{digest}/.",
        f"raw/dad_data_mirrors/{digest}/sample.csv\n",
        "",
        123,
    ):
        with pytest.raises(ValueError, match="mirror_key"):
            read.fetch("https://a.test/sample.csv", {**how, "mirror_key": key}, tmp_path)

    # Without R2 env configured, preserve the clear by_hand FileNotFoundError message.
    for var in ("R2_ADMIN_TOKEN", "CLOUDFLARE_ACCOUNT_ID", "DAD_RAW_R2_BUCKET", "R2_BUCKET_NAME"):
        monkeypatch.delenv(var, raising=False)
    with pytest.raises(FileNotFoundError, match="in a browser"):
        read.fetch("https://a.test/sample.csv", how, tmp_path / "noenv")

    # Mock R2 mirror success, verifying URL, Authorization header, and atomic write.
    seen = []

    def ok_handler(request: httpx.Request) -> httpx.Response:
        seen.append((str(request.url), request.headers.get("Authorization")))
        return httpx.Response(200, content=payload)

    monkeypatch.setenv("R2_ADMIN_TOKEN", "secret-token")
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct123")
    monkeypatch.setattr(
        read,
        "_r2_http_client",
        lambda token: httpx.Client(
            headers={"Authorization": f"Bearer {token}", "User-Agent": read.USER_AGENT},
            transport=httpx.MockTransport(ok_handler),
        ),
    )
    ok_dir = tmp_path / "ok"
    raw, record = read.fetch("https://a.test/sample.csv", how, ok_dir)
    assert raw.read_bytes() == payload
    assert record["sha256"] == digest and record["bytes"] == len(payload)
    assert seen == [
        (
            f"https://api.cloudflare.com/client/v4/accounts/acct123/r2/buckets/dad-spicygov-raw/objects/{mirror_key}",
            "Bearer secret-token",
        )
    ]

    # R2_BUCKET_NAME (publish.py's public bucket) must NOT override dad-spicygov-raw.
    monkeypatch.setenv("R2_BUCKET_NAME", "dad-spicygov")
    monkeypatch.delenv("DAD_RAW_R2_BUCKET", raising=False)
    seen.clear()
    read.fetch("https://a.test/sample.csv", how, tmp_path / "pub_env")
    assert "/buckets/dad-spicygov-raw/objects/" in seen[0][0]

    # DAD_RAW_R2_BUCKET explicitly overrides default; account_id is percent-encoded.
    monkeypatch.setenv("DAD_RAW_R2_BUCKET", "custom-raw")
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct/1?x=2")
    seen.clear()
    read.fetch("https://a.test/sample.csv", how, tmp_path / "bucket")
    assert "/accounts/acct%2F1%3Fx%3D2/r2/buckets/custom-raw/objects/" in seen[0][0]

    # Malformed R2_ADMIN_TOKEN fails closed without echoing the secret or retrying.
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct123")
    for bad_token in ("bad\r\nsecret-token", "bad secret-token"):
        monkeypatch.setenv("R2_ADMIN_TOKEN", bad_token)
        bad_tok_dir = tmp_path / f"badtok_{hash(bad_token)}"
        with pytest.raises(ValueError, match="invalid header characters") as tok_exc:
            read.fetch("https://a.test/sample.csv", how, bad_tok_dir)
        assert "secret-token" not in str(tok_exc.value)
        assert not bad_tok_dir.exists() or list(bad_tok_dir.iterdir()) == []
    monkeypatch.setenv("R2_ADMIN_TOKEN", "secret-token")

    # Fail closed on SHA-256 mismatch: never materialize raw or record file, never echo secret.
    monkeypatch.setattr(
        read,
        "_r2_http_client",
        lambda token: httpx.Client(
            headers={"Authorization": f"Bearer {token}", "User-Agent": read.USER_AGENT},
            transport=httpx.MockTransport(lambda req: httpx.Response(200, content=b"tampered")),
        ),
    )
    bad_dir = tmp_path / "bad"
    with pytest.raises(ValueError, match="SHA-256 mismatch") as exc:
        read.fetch("https://a.test/sample.csv", how, bad_dir)
    assert "secret-token" not in str(exc.value)
    assert list(bad_dir.iterdir()) == []

    # Fail closed on non-retryable 404 from R2 without echoing secret.
    monkeypatch.setattr(
        read,
        "_r2_http_client",
        lambda token: httpx.Client(
            headers={"Authorization": f"Bearer {token}", "User-Agent": read.USER_AGENT},
            transport=httpx.MockTransport(lambda req: httpx.Response(404, text="not found")),
        ),
    )
    miss_dir = tmp_path / "miss"
    with pytest.raises(httpx.HTTPStatusError) as http_exc:
        read.fetch("https://a.test/sample.csv", how, miss_dir)
    assert http_exc.value.response.status_code == 404
    assert "secret-token" not in str(http_exc.value)
    assert list(miss_dir.iterdir()) == []


def _parquet_bytes(table: pa.Table) -> bytes:
    buf = io.BytesIO()
    pq.write_table(table, buf)
    return buf.getvalue()


def _legacy_read_parquet(content: bytes, how: dict) -> pa.Table:
    table = pq.read_table(io.BytesIO(content), columns=how.get("columns"))
    return read.rows_table(table.column_names, [list(row.values()) for row in table.to_pylist()])


def test_read_parquet_matches_legacy_text_semantics_across_edge_types():
    table = pa.table(
        {
            "str_col": pa.array(
                ["", "   ", "\t\n\u00a0", "  hi  ", "ok", None, "", "x", "y", "z"],
                pa.string(),
            ),
            "large_str": pa.array(
                ["", "  a ", " ", "b", None, "\u2000", "c", "d", "e", "f"],
                pa.large_string(),
            ),
            "str_view": pa.array(
                ["", " v ", "\r\n", "w", None, "1", "2", "3", "4", "5"],
                pa.string_view(),
            ),
            "bool_col": pa.array(
                [True, False, None, True, False, True, False, None, True, False],
                pa.bool_(),
            ),
            "int_col": pa.array(
                [0, -1, 42, 2**63 - 1, -(2**63), None, 7, -8, 9, 10],
                pa.int64(),
            ),
            "uint_col": pa.array(
                [0, 1, 2**64 - 1, None, 5, 6, 7, 8, 9, 10],
                pa.uint64(),
            ),
            "float64_col": pa.array(
                [
                    0.0,
                    -0.0,
                    3.0,
                    -3.0,
                    float("nan"),
                    float("inf"),
                    float("-inf"),
                    1e20,
                    1e-5,
                    None,
                ],
                pa.float64(),
            ),
            "float64_mid": pa.array(
                [
                    3.5,
                    0.1 + 0.2,
                    1e-4,
                    9.999999999999999e-5,
                    1e10 + 0.5,
                    1e15,
                    1e16,
                    -1e20,
                    9999999999.5,
                    5e-324,
                ],
                pa.float64(),
            ),
            "float32_col": pa.array(
                [0.0, -0.0, 3.0, 0.1, 1.5, float("nan"), float("inf"), float("-inf"), 1e-5, None],
                pa.float32(),
            ),
            "null_col": pa.nulls(10),
            "date32_col": pa.array(
                [datetime.date(2024, 11, 5), datetime.date(1970, 1, 1), None] * 3
                + [datetime.date(2026, 1, 2)],
                pa.date32(),
            ),
            "date64_col": pa.array(
                [datetime.date(2024, 11, 5), None] * 5,
                pa.date64(),
            ),
            "ts_s": pa.array(
                [datetime.datetime(2024, 11, 5, 12, 30, 0), None] * 5,
                pa.timestamp("s"),
            ),
            "ts_ms": pa.array(
                [
                    datetime.datetime(2024, 11, 5, 12, 30, 0),
                    datetime.datetime(2024, 11, 5, 12, 30, 0, 123000),
                ]
                * 5,
                pa.timestamp("ms"),
            ),
            "ts_us_utc": pa.array(
                [
                    datetime.datetime(2024, 11, 5, 12, 30, 0, tzinfo=datetime.UTC),
                    datetime.datetime(2024, 11, 5, 12, 30, 0, 123456, tzinfo=datetime.UTC),
                ]
                * 5,
                pa.timestamp("us", tz="UTC"),
            ),
            "ts_us_ny": pa.array(
                [
                    datetime.datetime(2024, 11, 5, 12, 30, 0, tzinfo=datetime.UTC),
                    datetime.datetime(2024, 7, 5, 12, 30, 0, 500000, tzinfo=datetime.UTC),
                ]
                * 5,
                pa.timestamp("us", tz="America/New_York"),
            ),
            "ts_ns_utc": pa.array(
                [
                    1730809800_123456789,
                    1730809800_123456000,
                    1730809800_000000000,
                    None,
                    1730809800_000000001,
                ]
                * 2,
                pa.timestamp("ns", tz="UTC"),
            ),
            "time32_s": pa.array([datetime.time(8, 15, 0), None] * 5, pa.time32("s")),
            "time64_us": pa.array(
                [datetime.time(8, 15, 0), datetime.time(8, 15, 0, 654321)] * 5,
                pa.time64("us"),
            ),
            "dec128_col": pa.array(
                [
                    decimal.Decimal("12.34"),
                    decimal.Decimal("12.30"),
                    decimal.Decimal("-0.00"),
                    decimal.Decimal("0.00"),
                    None,
                ]
                * 2,
                pa.decimal128(10, 2),
            ),
            "dec128_small": pa.array(
                [decimal.Decimal("0.00000010"), decimal.Decimal("0.00000001")] * 5,
                pa.decimal128(18, 8),
            ),
            "dec256_col": pa.array(
                [decimal.Decimal("123456789012345678901234567890.12345"), None] * 5,
                pa.decimal256(40, 5),
            ),
            "dict_col": pa.DictionaryArray.from_arrays(
                pa.array([0, 1, 2, None, 0, 1, 2, 0, 1, 2], pa.int8()),
                pa.array(["  ", "alpha", "beta"], pa.string()),
            ),
            "binary_col": pa.array([b"abc", b"", None, b"\x00"] + [b"x"] * 6, pa.binary()),
            "list_col": pa.array(
                [[1, 2], [], None, [3]] + [[4, 5]] * 6,
                pa.list_(pa.int64()),
            ),
            "struct_col": pa.array(
                [{"a": 1, "b": "x"}, {"a": None, "b": " "}, None, {"a": 3, "b": ""}]
                + [{"a": 0, "b": "z"}] * 6,
                pa.struct([("a", pa.int64()), ("b", pa.string())]),
            ),
            "map_col": pa.array(
                [[("k", 1)], [], None, [("m", 2)]] + [[("n", 3)]] * 6,
                pa.map_(pa.string(), pa.int64()),
            ),
        }
    )
    content = _parquet_bytes(table)
    actual = read.read_parquet(content, {})
    expected = _legacy_read_parquet(content, {})
    assert actual.schema == expected.schema
    assert actual.to_pylist() == expected.to_pylist()

    # Column subset + privacy check before materializing table.
    subset = read.read_parquet(content, {"columns": ["str_col", "float64_col", "list_col"]})
    assert (
        subset.to_pylist()
        == _legacy_read_parquet(
            content, {"columns": ["str_col", "float64_col", "list_col"]}
        ).to_pylist()
    )
    private_bytes = _parquet_bytes(pa.table({"voter_id": ["1"], "votes": [5]}))
    with pytest.raises(ValueError, match="single voters: voter_id"):
        read.read_parquet(private_bytes, {"columns": ["votes"]})


def test_read_parquet_handles_empty_tables_multi_chunks_and_dense_float_patches():
    empty = pa.table({"a": pa.array([], pa.int64()), "b": pa.array([], pa.float64())})
    empty_bytes = _parquet_bytes(empty)
    actual_empty = read.read_parquet(empty_bytes, {})
    assert actual_empty.num_rows == 0
    assert actual_empty.schema == pa.schema([("a", pa.string()), ("b", pa.string())])

    # Multi-chunk array with > 256 extreme floats exercises the bulk patch path.
    vals = [1e-6 * (i + 1) if i % 2 == 0 else float(i) for i in range(600)]
    vals[0] = -0.0
    vals[1] = 1e20
    col = pa.chunked_array([pa.array(vals[:300]), pa.array(vals[300:])], pa.float64())
    table = pa.table({"x": col})
    assert read.column_to_string(col).to_pylist() == [read.text(v) for v in vals]
    assert (
        read.read_parquet(_parquet_bytes(table), {}).to_pylist()
        == _legacy_read_parquet(_parquet_bytes(table), {}).to_pylist()
    )

    # Zero-chunk column and float16 / all-float (no integer) path.
    assert read.column_to_string(pa.chunked_array([], type=pa.float64())).to_pylist() == []
    non_int = pa.chunked_array([pa.array([0.5, 1.25, float("nan"), None], pa.float64())])
    assert read.column_to_string(non_int).to_pylist() == ["0.5", "1.25", "nan", None]
    f16 = pa.chunked_array([pa.array([0.0, -0.0, 3.0, 0.5, None], pa.float16())])
    assert read.column_to_string(f16).to_pylist() == ["0", "0", "3", "0.5", None]

    # Duplicate-free empty-column table and float/bool all-null column.
    all_null_float = pa.table({"x": pa.array([None, None], pa.float64())})
    assert read.read_parquet(_parquet_bytes(all_null_float), {}).to_pylist() == [
        {"x": None},
        {"x": None},
    ]

    # Dictionary arrays containing null inside the dictionary itself (tested in-memory).
    dict_with_null = pa.chunked_array(
        [
            pa.DictionaryArray.from_arrays(
                pa.array([0, 1, 2, None], pa.int8()),
                pa.array(["  ", "alpha", None], pa.string()),
            )
        ]
    )
    assert read.column_to_string(dict_with_null).to_pylist() == [None, "alpha", None, None]

    # Raw table integration preserves empty/whitespace -> None and column normalization.
    mixed = _parquet_bytes(pa.table({"My Col": ["  ", "  val  "], "Flag": [True, False]}))
    assert read.raw_table("a", {"format": "parquet"}, mixed).to_pylist() == [
        {"my_col": None, "flag": "true"},
        {"my_col": "val", "flag": "false"},
    ]


def test_download_sends_explicit_user_agent(monkeypatch):
    seen: list[str | None] = []
    real_client = httpx.Client

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("user-agent"))
        return httpx.Response(200, content=b"a,b\n1,2\n")

    def fake_client(**kwargs):
        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(read.httpx, "Client", fake_client)
    assert read.download("https://example.org/data.csv", {"format": "csv"}) == b"a,b\n1,2\n"
    assert seen == [read.USER_AGENT]


def test_checked_response_rejects_206_content_length_mismatch_and_html_stubs():
    req = httpx.Request("GET", "https://example.org/data.csv")

    partial = httpx.Response(206, content=b"a,b\n", request=req)
    with pytest.raises(ValueError, match="206"):
        read.checked_response(partial, {"format": "csv"})

    short = httpx.Response(200, content=b"a,b\n", headers={"Content-Length": "100"}, request=req)
    with pytest.raises(httpx.RemoteProtocolError, match="Content-Length"):
        read.checked_response(short, {"format": "csv"})

    bad_cl = httpx.Response(200, content=b"a", headers={"Content-Length": "abc"}, request=req)
    with pytest.raises(ValueError, match="invalid Content-Length"):
        read.checked_response(bad_cl, {"format": "csv"})

    neg_cl = httpx.Response(200, content=b"a", headers={"Content-Length": "-1"}, request=req)
    with pytest.raises(ValueError, match="negative Content-Length"):
        read.checked_response(neg_cl, {"format": "csv"})

    # Gzip responses carry compressed Content-Length against decompressed content.
    gz_body = gzip.compress(b"a,b\n1,2\n" * 50)
    gz_resp = httpx.Response(
        200,
        content=gz_body,
        headers={"Content-Encoding": "gzip", "Content-Length": str(len(gz_body))},
        request=req,
    )
    assert read.checked_response(gz_resp, {"format": "csv"}).content.startswith(b"a,b\n")

    for stub in (
        b"<!DOCTYPE html><html><body>Access denied</body></html>",
        b"\xef\xbb\xbf  <!-- waf -->\n<html><head><title>403</title></head></html>",
        b"<center><h1>403 Forbidden</h1></center>",
    ):
        resp = httpx.Response(200, content=stub, request=req)
        with pytest.raises(ValueError, match="HTML response stub"):
            read.checked_response(resp, {"format": "csv"})

    div_stub = httpx.Response(
        200,
        content=b'<div class="challenge">verify</div>',
        headers={"Content-Type": "text/html; charset=utf-8"},
        request=req,
    )
    with pytest.raises(ValueError, match="HTML response stub"):
        read.checked_response(div_stub, {"format": "json"})

    # Misconfigured text/html header on genuine CSV or XML still passes.
    csv_as_html = httpx.Response(
        200, content=b"a,b\n1,2\n", headers={"Content-Type": "text/html"}, request=req
    )
    assert read.checked_response(csv_as_html, {"format": "csv"}).content == b"a,b\n1,2\n"

    xml_ok = httpx.Response(
        200,
        content=b'<?xml version="1.0"?><Return/>',
        headers={"Content-Type": "text/xml"},
        request=req,
    )
    assert read.checked_response(xml_ok, {"format": "xml"}).content.startswith(b"<?xml")

    # HTML endpoints must never trigger the HTML-stub guard.
    html_ok = httpx.Response(
        200, content=b"<!doctype html><html><body>ok</body></html>", request=req
    )
    assert read.checked_response(html_ok, {"format": "html"}).content.startswith(b"<!doctype")


def test_download_with_retries_honors_retry_after_jitter_and_does_not_retry_403(monkeypatch):
    req = httpx.Request("GET", "https://example.org/data.csv")
    waits: list[float] = []
    monkeypatch.setattr(read.time, "sleep", waits.append)
    monkeypatch.setattr(read.random, "uniform", lambda low, high: high)

    resp_429 = httpx.Response(429, headers={"Retry-After": "12"}, request=req)
    resp_503 = httpx.Response(503, headers={"Retry-After": "999"}, request=req)
    outcomes: list[object] = [
        httpx.HTTPStatusError("busy", request=req, response=resp_429),
        httpx.HTTPStatusError("down", request=req, response=resp_503),
        b"ok",
    ]

    def fake_download(address, how):
        item = outcomes.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(read, "download", fake_download)
    assert read.download_with_retries("https://example.org/data.csv", {"format": "csv"}) == b"ok"
    assert waits == [15.0, 150.0]

    # 403 and non-retryable ValueError (e.g. 206 / HTML stub) fail immediately without sleeping.
    waits.clear()
    resp_403 = httpx.Response(403, request=req)

    def forbidden(address, how):
        raise httpx.HTTPStatusError("forbidden", request=req, response=resp_403)

    monkeypatch.setattr(read, "download", forbidden)
    with pytest.raises(httpx.HTTPStatusError):
        read.download_with_retries("https://example.org/data.csv", {"format": "csv"})
    assert waits == []

    def html_stub(address, how):
        raise ValueError("got an HTML response stub")

    monkeypatch.setattr(read, "download", html_stub)
    with pytest.raises(ValueError, match="HTML response stub"):
        read.download_with_retries("https://example.org/data.csv", {"format": "csv"})
    assert waits == []


def test_retry_delay_handles_malformed_or_non_finite_retry_after(monkeypatch):
    req = httpx.Request("GET", "https://example.org/data.csv")
    monkeypatch.setattr(read.random, "uniform", lambda low, high: 0.0)
    for header in ("not-a-number", "nan", "inf", "-5"):
        err = httpx.HTTPStatusError(
            "busy",
            request=req,
            response=httpx.Response(429, headers={"Retry-After": header}, request=req),
        )
        assert read.retry_delay(5, err) == 5.0


def test_fetch_verifies_sha256_before_committing_and_recovers_missing_raw(tmp_path, monkeypatch):
    import hashlib

    url = "https://example.org/pinned.csv"
    good = b"a,b\n1,2\n"
    bad = b"a,b\n9,9\n"
    good_sha = hashlib.sha256(good).hexdigest()
    how = {"format": "csv", "sha256": good_sha}

    # (a) Direct pinned sha256 mismatch never materializes raw or record_file.
    direct_dir = tmp_path / "direct"
    monkeypatch.setattr(read, "download", lambda address, read_cfg: bad)
    with pytest.raises(ValueError, match="sha256"):
        read.fetch(url, how, direct_dir)
    assert list(direct_dir.iterdir()) == []

    # Verified fetch succeeds, and a mismatched refresh=True preserves prior raw + record_file.
    monkeypatch.setattr(read, "download", lambda address, read_cfg: good)
    raw, record = read.fetch(url, how, direct_dir)
    rec_path = raw.with_suffix(".json")
    rec_bytes = rec_path.read_bytes()
    monkeypatch.setattr(read, "download", lambda address, read_cfg: bad)
    with pytest.raises(ValueError, match="sha256"):
        read.fetch(url, how, direct_dir, refresh=True)
    assert raw.read_bytes() == good
    assert rec_path.read_bytes() == rec_bytes
    assert sorted(p.name for p in direct_dir.iterdir()) == sorted([raw.name, rec_path.name])

    # (c) Missing raw when record_file exists triggers re-download for non-by_hand.
    raw.unlink()
    monkeypatch.setattr(read, "download", lambda address, read_cfg: good)
    raw2, rec2 = read.fetch(url, how, direct_dir)
    assert raw2 == raw and raw2.read_bytes() == good and rec2["sha256"] == record["sha256"]

    # (b) by_hand sha256 mismatch does not write record_file and recovers when raw is replaced.
    bh_dir = tmp_path / "by_hand"
    bh_how = {"by_hand": True, "format": "csv", "sha256": good_sha}
    with pytest.raises(FileNotFoundError, match="in a browser") as stopped:
        read.fetch(url, bh_how, bh_dir)
    bh_raw = Path(str(stopped.value).split("save it as ")[1])
    bh_rec = bh_raw.with_suffix(".json")
    bh_raw.write_bytes(bad)
    with pytest.raises(ValueError, match="sha256"):
        read.fetch(url, bh_how, bh_dir)
    assert bh_raw.read_bytes() == bad
    assert not bh_rec.exists()

    bh_raw.write_bytes(good)
    bh_raw2, bh_record = read.fetch(url, bh_how, bh_dir)
    assert bh_raw2 == bh_raw and bh_record["sha256"] == good_sha and bh_rec.exists()

    # (c) Missing raw when record_file exists prompts (or uses R2 mirror) for by_hand.
    bh_raw.unlink()
    for var in ("R2_ADMIN_TOKEN", "CLOUDFLARE_ACCOUNT_ID", "DAD_RAW_R2_BUCKET"):
        monkeypatch.delenv(var, raising=False)
    with pytest.raises(FileNotFoundError, match="in a browser"):
        read.fetch(url, bh_how, bh_dir)

    mirror_key = f"raw/dad_data_mirrors/{good_sha}/pinned.csv"
    bh_mirror_how = {**bh_how, "mirror_key": mirror_key}
    monkeypatch.setenv("R2_ADMIN_TOKEN", "tok")
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct")
    monkeypatch.setattr(
        read,
        "_r2_http_client",
        lambda token: httpx.Client(
            headers={"Authorization": f"Bearer {token}", "User-Agent": read.USER_AGENT},
            transport=httpx.MockTransport(lambda req: httpx.Response(200, content=good)),
        ),
    )
    bh_raw3, bh_record3 = read.fetch(url, bh_mirror_how, bh_dir)
    assert bh_raw3 == bh_raw and bh_raw3.read_bytes() == good and bh_record3["sha256"] == good_sha


def test_fetch_streaming_local_invalid_pin_and_tampered_raw(tmp_path, monkeypatch):
    import hashlib

    url = "https://example.org/streamed.csv"
    good = b"a,b\n1,2\n"
    bad = b"a,b\n9,9\n"
    good_sha = hashlib.sha256(good).hexdigest()
    how = {"format": "csv", "sha256": good_sha}

    # Explicit null or empty sha256 fails closed before any download or file creation.
    called = []
    monkeypatch.setattr(read, "refuse_closed", called.append)
    monkeypatch.setattr(
        read,
        "_http_client",
        lambda: pytest.fail("HTTP client must not be called for invalid sha256 pin"),
    )
    for bad_pin in (None, "", 123):
        invalid_dir = tmp_path / f"invalid_{type(bad_pin).__name__}_{bad_pin}"
        with pytest.raises(ValueError, match="invalid `sha256` pin"):
            read.fetch(url, {"format": "csv", "sha256": bad_pin}, invalid_dir)
        assert not invalid_dir.exists()
    assert called == []

    # Real streaming path (_stream_download_to_file via _DEFAULT_DOWNLOAD): mismatch leaves empty dir.
    body = [bad]
    monkeypatch.setattr(
        read,
        "_http_client",
        lambda: httpx.Client(
            headers={"User-Agent": read.USER_AGENT},
            transport=httpx.MockTransport(lambda req: httpx.Response(200, content=body[0])),
        ),
    )
    stream_dir = tmp_path / "stream"
    with pytest.raises(ValueError, match="sha256"):
        read.fetch(url, how, stream_dir)
    assert list(stream_dir.iterdir()) == []

    body[0] = good
    raw, _ = read.fetch(url, how, stream_dir)
    rec_path = raw.with_suffix(".json")
    rec_bytes = rec_path.read_bytes()
    body[0] = bad
    with pytest.raises(ValueError, match="sha256"):
        read.fetch(url, how, stream_dir, refresh=True)
    assert raw.read_bytes() == good
    assert rec_path.read_bytes() == rec_bytes
    assert sorted(p.name for p in stream_dir.iterdir()) == sorted([raw.name, rec_path.name])

    # Local-file pinned path (_copy_local_to_file): mismatch commits neither raw nor record_file.
    local_src = tmp_path / "local.csv"
    local_src.write_bytes(bad)
    local_dir = tmp_path / "local_out"
    with pytest.raises(ValueError, match="sha256"):
        read.fetch(str(local_src), how, local_dir)
    assert list(local_dir.iterdir()) == []
    local_src.write_bytes(good)
    local_raw, local_rec = read.fetch(str(local_src), how, local_dir)
    assert local_raw.read_bytes() == good and local_rec["sha256"] == good_sha

    # Tampered raw file on disk fails closed with exact integrity error.
    raw.write_bytes(bad)
    with pytest.raises(ValueError, match="changed after it was downloaded"):
        read.fetch(url, how, stream_dir)
