"""No file can hide a name about single voters from `read.py`, and a null is not a missing part."""

import json

import httpx
import pytest
from test_read import _ranked_zip

import read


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
