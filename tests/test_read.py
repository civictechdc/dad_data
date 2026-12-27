import gzip
import io
import json
from pathlib import Path
import tracemalloc
import zipfile

import httpx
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
    with pytest.raises(ValueError, match="VoterId"):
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
    with pytest.raises(ValueError, match="VoterId"):
        read.raw_table("a", {"format": "cast_choices"}, text.replace("Batch", "VoterId").encode())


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
        assert all(ua == read.USER_AGENT for ua in seen_ua)
        with pytest.raises(PermissionError, match="by_hand"):
            read.download("https://closed.test/data/x.zip", {"format": "csv"})
        with pytest.raises(PermissionError, match="403"):
            read.refuse_closed("https://waf.test/data/x.zip")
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
    raw, _ = read.fetch("https://example.org/a.csv", {"format": "csv"}, tmp_path)
    assert raw.read_bytes() == b"a\n1\n"
    assert len(waits) == 1 and 5.0 <= waits[0] <= 5.0 * (1.0 + read.RETRY_JITTER_FRACTION)


def test_a_json_name_that_no_record_has_stops_the_build():
    records = b'[{"county": "Ada", "votes": 5}, {"county": "Elmore"}]'
    assert read.read_json(records, {"columns": ["county", "votes"]}).num_rows == 2
    with pytest.raises(ValueError, match="no record has ballots"):
        read.read_json(records, {"columns": ["county", "ballots"]})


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
