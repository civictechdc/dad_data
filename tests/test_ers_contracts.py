"""Tests for OS-trust TLS verification (`read_http.py`) and the 3 native ERS ODCS contracts."""

from __future__ import annotations

import io
import json
from pathlib import Path
import shutil
import ssl
import subprocess
import zipfile

from ddk.contract_run import plan_tables, write_job
from ddk.core import load_project
import httpx
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import truststore

import read
import read_http

HERE = Path(__file__).resolve().parents[1]
ERS_TABLES = ("ers_county_typology_2025", "ers_ruca_2020_zip", "ers_far_2020_zip")
TYPOLOGY_ATTRIBUTES = (
    "High_Farming_2025",
    "High_Mining_2025",
    "High_Manufacturing_2025",
    "High_Government_2025",
    "High_Recreation_2025",
    "Nonspecialized_2025",
    "Industry_Dependence_2025",
    "Low_PostSecondary_Ed_2025",
    "Low_Employment_2025",
    "Population_Loss_2025",
    "Housing_Stress_2025",
    "Retirement_Destination_2025",
    "Persistent_Poverty_1721",
)
PUB_DATE = "Data as of April 2025"
SRC_NOTE = "Source: USDA, Economic Research Service, County Typology Codes data product"


def _docspec_bin() -> str | None:
    found = shutil.which("docspec")
    if found:
        return found
    candidate = Path.home() / ".cargo" / "bin" / "docspec"
    return str(candidate) if candidate.is_file() else None


def _write_string_parquet(path: Path, rows: list[dict[str, str | None]]) -> Path:
    cols = list(rows[0].keys())
    schema = pa.schema([(c, pa.string()) for c in cols])
    pq.write_table(pa.table({c: [r[c] for r in rows] for c in cols}, schema=schema), path)
    return path


def _typology_county_rows(
    fipstxt: str,
    state: str,
    county_name: str,
    metro2023: str,
    overrides: dict[str, str] | None = None,
) -> list[dict[str, str]]:
    values = overrides or {}
    return [
        {
            "fipstxt": fipstxt,
            "state": state,
            "county_name": county_name,
            "metro2023": metro2023,
            "attribute": attr,
            "value": values.get(attr, "0"),
            "publicationdate": PUB_DATE,
            "source": SRC_NOTE,
        }
        for attr in TYPOLOGY_ATTRIBUTES
    ]


def _run_docspec_job(
    tmp_path: Path,
    raw_by_table: dict[str, list[dict[str, str | None]]],
) -> tuple[dict[str, Path], dict[str, list[dict[str, object]]]]:
    docspec_bin = _docspec_bin()
    if not docspec_bin:
        pytest.skip("docspec binary not available")

    inventory = load_project(HERE / "project.ddk.json")
    tables = [t for t in plan_tables(inventory) if t.name in raw_by_table]
    assert {t.name for t in tables} == set(raw_by_table)

    raw_paths = {
        name: [_write_string_parquet(tmp_path / f"{name}_raw.parquet", rows)]
        for name, rows in raw_by_table.items()
    }
    out_dir = tmp_path / "out"
    out_dir.mkdir(exist_ok=True)
    job, _ = write_job(inventory, tables, raw_paths, out_dir)
    for out_spec in job["outputs"]:
        Path(out_spec["path"]).parent.mkdir(parents=True, exist_ok=True)
    job_path = tmp_path / "job.json"
    job_path.write_text(json.dumps(job), encoding="utf-8")

    res = subprocess.run(
        [docspec_bin, "--limits", str(HERE / "limits.json"), "job", "--spec", str(job_path)],
        cwd=HERE,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"docspec run failed:\nSTDOUT: {res.stdout}\nSTDERR: {res.stderr}"

    payload = json.loads(res.stdout)
    outputs = {o["name"]: Path(o["path"]) for o in job["outputs"]}
    queries = {q["name"]: q["data"] for q in payload["queries"]}
    return outputs, queries


def test_tls_context_uses_truststore_and_rejects_disabled_verification():
    assert read._tls_context is read_http._tls_context
    assert read.site_rules is read_http.site_rules
    assert read._http_client is read_http._http_client
    assert read._r2_http_client is read_http._r2_http_client

    ctx = read_http._tls_context()
    assert isinstance(ctx, truststore.SSLContext)
    assert isinstance(ctx, ssl.SSLContext)
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname is True

    # DI factory seam returns a verifying context without monkey-patching globals.
    seen_protocols: list[int] = []

    def custom_factory(protocol: int) -> ssl.SSLContext:
        seen_protocols.append(protocol)
        return ssl.create_default_context()

    injected = read_http._tls_context(factory=custom_factory)
    assert seen_protocols == [ssl.PROTOCOL_TLS_CLIENT]
    assert isinstance(injected, ssl.SSLContext)
    assert injected.verify_mode == ssl.CERT_REQUIRED

    # Planted negative controls: never allow verify=False or weakened SSL contexts.
    for bad in (False, True, "no-verify"):
        with pytest.raises(ValueError, match="certificate and hostname verification"):
            read_http._tls_context(verify=bad)  # type: ignore[arg-type]

    no_cert = ssl.create_default_context()
    no_cert.check_hostname = False
    no_cert.verify_mode = ssl.CERT_NONE
    with pytest.raises(ValueError, match="certificate and hostname verification"):
        read_http._tls_context(verify=no_cert)

    no_host = ssl.create_default_context()
    no_host.check_hostname = False
    with pytest.raises(ValueError, match="certificate and hostname verification"):
        read_http._tls_context(verify=no_host)

    with pytest.raises(ValueError, match="certificate and hostname verification"):
        read_http._tls_context(factory=lambda _proto: no_cert)


def test_site_rules_and_http_clients_wire_verifying_ssl_context():
    seen_verify: list[object] = []

    def fake_get(address: str, **kwargs: object) -> httpx.Response:
        seen_verify.append(kwargs.get("verify"))
        assert kwargs.get("headers") == {"User-Agent": read.USER_AGENT}
        return httpx.Response(
            200,
            text="User-agent: *\nAllow: /\n",
            request=httpx.Request("GET", address),
        )

    rules = read_http.site_rules("https://www.ers.usda.gov", getter=fake_get)
    assert rules.can_fetch("https://www.ers.usda.gov/media/6174/x.csv", read.USER_AGENT)
    assert len(seen_verify) == 1
    assert isinstance(seen_verify[0], truststore.SSLContext)

    custom_ctx = ssl.create_default_context()
    read_http.site_rules("https://www.ers.usda.gov", getter=fake_get, verify=custom_ctx)
    assert seen_verify[1] is custom_ctx

    # Planted negative control: verify=False fails closed before calling getter.
    calls_before = len(seen_verify)
    with pytest.raises(ValueError, match="certificate and hostname verification"):
        read_http.site_rules("https://www.ers.usda.gov", getter=fake_get, verify=False)  # type: ignore[arg-type]
    assert len(seen_verify) == calls_before

    with read_http._http_client() as client:
        pool_ctx = client._transport._pool._ssl_context  # type: ignore[attr-defined]
        assert isinstance(pool_ctx, truststore.SSLContext)
        assert pool_ctx.verify_mode == ssl.CERT_REQUIRED
        assert pool_ctx.check_hostname is True

    with read_http._http_client(verify=custom_ctx) as custom_client:
        assert custom_client._transport._pool._ssl_context is custom_ctx  # type: ignore[attr-defined]

    with read_http._r2_http_client("token") as r2_client:
        r2_ctx = r2_client._transport._pool._ssl_context  # type: ignore[attr-defined]
        assert isinstance(r2_ctx, truststore.SSLContext)
        assert r2_ctx.verify_mode == ssl.CERT_REQUIRED
        assert r2_ctx.check_hostname is True

    with pytest.raises(ValueError, match="certificate and hostname verification"):
        read_http._http_client(verify=False)  # type: ignore[arg-type]

    with pytest.raises(ValueError, match="certificate and hostname verification"):
        read_http._r2_http_client("token", verify=False)  # type: ignore[arg-type]


def test_ers_contracts_registered_plain_english_and_zip_member_streaming():
    odps = json.loads((HERE / "sources.odps.json").read_text(encoding="utf-8"))
    project = json.loads((HERE / "project.ddk.json").read_text(encoding="utf-8"))
    wording = json.loads((HERE / "wording.json").read_text(encoding="utf-8"))
    publishers = json.loads((HERE / "publishers.json").read_text(encoding="utf-8"))

    ports = {port["name"] for port in odps["outputPorts"]}
    artifacts = project["artifacts"]

    # Zero RMA duplication in dad_data (RMA lives in spicy-regs and links via DDK peers).
    assert not [p.name for p in (HERE / "sources").glob("*rma*")]
    assert not [k for k in artifacts if "rma" in k]

    for table in ERS_TABLES:
        contract = json.loads((HERE / "sources" / f"{table}.json").read_text(encoding="utf-8"))
        assert contract["apiVersion"] == "v3.2.0"
        assert table in ports
        assert table.replace("_", "-") in artifacts
        assert table in wording
        assert wording[table]["title"].strip()
        assert wording[table]["description"].strip()
        assert wording[table]["row_meaning"].strip()
        for note in (
            contract["description"]["limitations"],
            " ".join(wording[table]["limitations"]),
        ):
            if table == "ers_county_typology_2025":
                assert "Retailer Access Map (SRAM)" in note
            else:
                assert all(
                    term in note
                    for term in ("PO Box", "General Delivery", "Indian Country", "frontier")
                )
            if table == "ers_ruca_2020_zip":
                assert "HRSA FORHP" in note and "Medicare" in note and "tract" in note
        for pub in wording[table]["publishers"]:
            assert pub in publishers["publishers"]
            assert publishers["publishers"][pub]["license"] == "us"

    # RUCA and FAR wording explicitly warn about synthetic 000xx non-USPS placeholder codes.
    for zip_table in ("ers_ruca_2020_zip", "ers_far_2020_zip"):
        assert any("000xx" in line for line in wording[zip_table]["limitations"])

    # Verify read.py streams FAR CSV member directly out of ZIP without mutating values.
    far_contract = json.loads(
        (HERE / "sources" / "ers_far_2020_zip.json").read_text(encoding="utf-8")
    )
    far_read = far_contract["servers"][0]["customProperties"][0]["value"]
    assert far_read == {"format": "csv", "member": "FAR-codes-2020-zipcode.csv"}

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("FAR-codes-2020-zipcode-README.md", "# Readme\n")
        zf.writestr(
            "FAR-codes-2020-zipcode.csv",
            "ZIPCode,State,POName,FAR1,FAR2,FAR3,FAR4,GridPop,GridArea,PopDensity,"
            "FAR1Pop,FAR2Pop,FAR3Pop,FAR4Pop,FAR1PopPct,FAR2PopPct,FAR3PopPct,FAR4PopPct\n"
            "00001,AK,N Dillingham,1,1,1,1,212,16018.957,0,212,212,212,212,100,100,100,100\n"
            "00008,AK,Aleutians West,1,1,1,1,0,N/A,N/A,0,0,0,0,0,0,0,0\n",
        )
    raw = read.raw_table("far.zip", far_read, buf.getvalue()).to_pylist()
    assert len(raw) == 2
    assert raw[0]["zipcode"] == "00001"
    assert raw[1]["zipcode"] == "00008"
    assert raw[1]["gridarea"] == "N/A"
    assert raw[1]["popdensity"] == "N/A"


def test_ers_contracts_execute_in_docspec_with_zero_quality_violations(tmp_path: Path):
    typology_rows = [
        *_typology_county_rows(
            "01001", "AL", "Autauga County", "1", {"Industry_Dependence_2025": "3"}
        ),
        *_typology_county_rows(
            "09001",
            "CT",
            "Fairfield County",
            "1",
            {
                "Housing_Stress_2025": "99",
                "Low_Employment_2025": "99",
                "Low_PostSecondary_Ed_2025": "99",
            },
        ),
        *_typology_county_rows(
            "09110",
            "CT",
            "Capitol Planning Region",
            "1",
            {"High_Farming_2025": "99", "Persistent_Poverty_1721": "99"},
        ),
        *_typology_county_rows(
            "02063",
            "AK",
            "Chugach Census Area",
            "0",
            {"Persistent_Poverty_1721": "-1", "Population_Loss_2025": "99"},
        ),
        *_typology_county_rows(
            "35013", "NM", "Doña Ana County", "1", {"Persistent_Poverty_1721": "1"}
        ),
    ]
    ruca_rows = [
        {
            "zipcode": "00001",
            "state": "AK",
            "zipcodetype": "ZIP Code Area",
            "poname": "N Dillingham",
            "primaryruca": "10",
            "secondaryruca": "10",
        },
        {
            "zipcode": "00006",
            "state": "AK",
            "zipcodetype": "ZIP Code Area",
            "poname": "Matanuska-Sustina Borough",
            "primaryruca": "10",
            "secondaryruca": "10.1",
        },
        {
            "zipcode": "00501",
            "state": "NY",
            "zipcodetype": "Post Office or large volume customer",
            "poname": "Holtsville",
            "primaryruca": "1",
            "secondaryruca": "1",
        },
    ]
    far_rows = [
        {
            "zipcode": "00001",
            "state": "AK",
            "poname": "N Dillingham",
            "far1": "1",
            "far2": "1",
            "far3": "1",
            "far4": "1",
            "gridpop": "212",
            "gridarea": "16018.957",
            "popdensity": "0",
            "far1pop": "212",
            "far2pop": "212",
            "far3pop": "212",
            "far4pop": "212",
            "far1poppct": "100",
            "far2poppct": "100",
            "far3poppct": "100",
            "far4poppct": "100",
        },
        {
            "zipcode": "00008",
            "state": "AK",
            "poname": "Aleutians West",
            "far1": "1",
            "far2": "1",
            "far3": "1",
            "far4": "1",
            "gridpop": "0",
            "gridarea": "N/A",
            "popdensity": "N/A",
            "far1pop": "0",
            "far2pop": "0",
            "far3pop": "0",
            "far4pop": "0",
            "far1poppct": "0",
            "far2poppct": "0",
            "far3poppct": "0",
            "far4poppct": "0",
        },
        {
            "zipcode": "00048",
            "state": "CA",
            "poname": "Mendocino Ntl Forest",
            "far1": "1",
            "far2": "0",
            "far3": "0",
            "far4": "0",
            "gridpop": "2",
            "gridarea": "240.743",
            "popdensity": "0",
            "far1pop": "2",
            "far2pop": "1",
            "far3pop": "1",
            "far4pop": "1",
            "far1poppct": "100",
            "far2poppct": "50",
            "far3poppct": "50",
            "far4poppct": "50",
        },
    ]

    outputs, queries = _run_docspec_job(
        tmp_path,
        {
            "ers_county_typology_2025": typology_rows,
            "ers_ruca_2020_zip": ruca_rows,
            "ers_far_2020_zip": far_rows,
        },
    )

    # Assert ZERO violations on every per-row counter, primary key, and SQL rule.
    for table in ERS_TABLES:
        counters = queries[f"{table}.rule.odcs_counters_{table}"][0]
        assert counters and all(v == 0 for v in counters.values()), (table, counters)
        assert queries[f"{table}.rule.odcs_pk_{table}"] == [{"count(*)": 0}]

    for sql_rule in (
        "ers_county_typology_2025.rule.odcs_rows_ers_county_typology_2025_sentinels_stay_null",
        "ers_county_typology_2025.rule.odcs_rows_ers_county_typology_2025_ct_geo_vintage_split",
        "ers_county_typology_2025.rule.odcs_rows_ers_county_typology_2025_binary_attributes_zero_or_one",
        "ers_county_typology_2025.rule.odcs_rows_ers_county_typology_2025_all_thirteen_attributes",
        "ers_ruca_2020_zip.rule.odcs_rows_ers_ruca_2020_zip_secondary_matches_primary",
        "ers_far_2020_zip.rule.odcs_rows_ers_far_2020_zip_far_levels_nested",
        "ers_far_2020_zip.rule.odcs_rows_ers_far_2020_zip_far_pop_within_grid_pop",
    ):
        assert queries[sql_rule] == [{"count(*)": 0}], (sql_rule, queries[sql_rule])

    typ = {
        (r["county_fips"], r["attribute"]): r
        for r in pq.read_table(outputs["ers_county_typology_2025"]).to_pylist()
    }
    assert typ[("01001", "High_Farming_2025")]["geo_vintage"] == "2022_modern"
    assert typ[("01001", "High_Farming_2025")]["value"] == 0
    assert typ[("01001", "High_Farming_2025")]["sentinel_code"] is None
    assert typ[("01001", "Industry_Dependence_2025")]["value"] == 3
    assert typ[("09001", "Housing_Stress_2025")]["geo_vintage"] == "2020_legacy"
    assert typ[("09001", "Housing_Stress_2025")]["value"] is None
    assert typ[("09001", "Housing_Stress_2025")]["sentinel_code"] == "99"
    assert typ[("09110", "High_Farming_2025")]["geo_vintage"] == "2022_modern"
    assert typ[("09110", "High_Farming_2025")]["value"] is None
    assert typ[("09110", "High_Farming_2025")]["sentinel_code"] == "99"
    assert typ[("02063", "Persistent_Poverty_1721")]["value"] is None
    assert typ[("02063", "Persistent_Poverty_1721")]["sentinel_code"] == "-1"
    assert typ[("35013", "Persistent_Poverty_1721")]["county_name"] == "Doña Ana County"
    assert typ[("35013", "Persistent_Poverty_1721")]["is_in_metro_2023"] is True

    ruca = {r["zip5"]: r for r in pq.read_table(outputs["ers_ruca_2020_zip"]).to_pylist()}
    assert (ruca["00001"]["primary_ruca"], ruca["00001"]["secondary_ruca"]) == (10, 10.0)
    assert ruca["00001"]["is_metro_ruca"] is False
    assert ruca["00006"]["secondary_ruca"] == pytest.approx(10.1)
    assert (ruca["00501"]["primary_ruca"], ruca["00501"]["is_metro_ruca"]) == (1, True)

    far = {r["zip5"]: r for r in pq.read_table(outputs["ers_far_2020_zip"]).to_pylist()}
    assert (far["00001"]["far1"], far["00001"]["far4"], far["00001"]["grid_pop"]) == (
        True,
        True,
        212,
    )
    assert far["00008"]["grid_area_sqmi"] is None
    assert far["00008"]["pop_density_sqmi"] is None
    assert (far["00048"]["far1"], far["00048"]["far2"], far["00048"]["far2_pop_pct"]) == (
        True,
        False,
        50.0,
    )


def test_ers_contracts_quality_rules_catch_planted_defects(tmp_path: Path):
    """Planted negative controls prove every ODCS counter and SQL quality rule fails closed."""
    bad_typology = [
        # 1) Unknown CT 09099 code -> trips ct_geo_vintage_split
        {
            "fipstxt": "09099",
            "state": "CT",
            "county_name": "Bogus CT Region",
            "metro2023": "1",
            "attribute": "High_Farming_2025",
            "value": "0",
            "publicationdate": PUB_DATE,
            "source": SRC_NOTE,
        },
        # 2) >5-digit FIPS must NOT be silently right-truncated by lpad -> trips ^[0-9]{5}$
        {
            "fipstxt": "0100100000",
            "state": "AL",
            "county_name": "Truncated County",
            "metro2023": "1",
            "attribute": "High_Farming_2025",
            "value": "0",
            "publicationdate": PUB_DATE,
            "source": SRC_NOTE,
        },
        # 3) Unmapped negative sentinel '-9' -> trips value:minimum
        {
            "fipstxt": "01003",
            "state": "AL",
            "county_name": "Baldwin County",
            "metro2023": "1",
            "attribute": "Persistent_Poverty_1721",
            "value": "-9",
            "publicationdate": PUB_DATE,
            "source": SRC_NOTE,
        },
        # 4) Unmapped positive sentinel '88' -> trips value:maximum & binary_attributes_zero_or_one
        {
            "fipstxt": "01005",
            "state": "AL",
            "county_name": "Barbour County",
            "metro2023": "0",
            "attribute": "High_Mining_2025",
            "value": "88",
            "publicationdate": PUB_DATE,
            "source": SRC_NOTE,
        },
        # 5) Binary typology attribute with value > 1 (but <= 5) -> trips binary_attributes_zero_or_one
        {
            "fipstxt": "01007",
            "state": "AL",
            "county_name": "Bibb County",
            "metro2023": "1",
            "attribute": "High_Farming_2025",
            "value": "3",
            "publicationdate": PUB_DATE,
            "source": SRC_NOTE,
        },
    ]
    bad_ruca = [
        # 6) Mismatched secondary_ruca (floor(2.1) != 1) -> trips secondary_matches_primary
        {
            "zipcode": "10001",
            "state": "NY",
            "zipcodetype": "ZIP Code Area",
            "poname": "New York",
            "primaryruca": "1",
            "secondaryruca": "2.1",
        },
        # 7) >5-digit ZIP + unmapped '99' primary_ruca -> trips zip5:pattern & primary_ruca:maximum
        {
            "zipcode": "0000100",
            "state": "AK",
            "zipcodetype": "ZIP Code Area",
            "poname": "Corrupt ZIP",
            "primaryruca": "99",
            "secondaryruca": "99",
        },
    ]
    bad_far = [
        # 8) Broken FAR nesting (far4=1, far3=0) + far1_pop > grid_pop
        {
            "zipcode": "99501",
            "state": "AK",
            "poname": "Anchorage",
            "far1": "1",
            "far2": "1",
            "far3": "0",
            "far4": "1",
            "gridpop": "200",
            "gridarea": "10.0",
            "popdensity": "20.0",
            "far1pop": "500",
            "far2pop": "100",
            "far3pop": "50",
            "far4pop": "50",
            "far1poppct": "100",
            "far2poppct": "50",
            "far3poppct": "25",
            "far4poppct": "25",
        },
        # 9) >5-digit ZIP must NOT be silently right-truncated by lpad -> trips zip5:pattern
        {
            "zipcode": "0000100",
            "state": "AK",
            "poname": "Corrupt ZIP",
            "far1": "0",
            "far2": "0",
            "far3": "0",
            "far4": "0",
            "gridpop": "10",
            "gridarea": "1.0",
            "popdensity": "10.0",
            "far1pop": "0",
            "far2pop": "0",
            "far3pop": "0",
            "far4pop": "0",
            "far1poppct": "0",
            "far2poppct": "0",
            "far3poppct": "0",
            "far4poppct": "0",
        },
    ]

    _, queries = _run_docspec_job(
        tmp_path,
        {
            "ers_county_typology_2025": bad_typology,
            "ers_ruca_2020_zip": bad_ruca,
            "ers_far_2020_zip": bad_far,
        },
    )

    typ_counters = queries["ers_county_typology_2025.rule.odcs_counters_ers_county_typology_2025"][
        0
    ]
    assert typ_counters["county_fips:pattern"] == 1
    assert typ_counters["ers_fips_code:pattern"] == 1
    assert typ_counters["value:minimum"] == 1
    assert typ_counters["value:maximum"] == 1
    assert queries[
        "ers_county_typology_2025.rule.odcs_rows_ers_county_typology_2025_ct_geo_vintage_split"
    ] == [{"count(*)": 1}]
    assert queries[
        "ers_county_typology_2025.rule.odcs_rows_ers_county_typology_2025_binary_attributes_zero_or_one"
    ] == [{"count(*)": 2}]

    ruca_counters = queries["ers_ruca_2020_zip.rule.odcs_counters_ers_ruca_2020_zip"][0]
    assert ruca_counters["zip5:pattern"] == 1
    assert ruca_counters["primary_ruca:maximum"] == 1
    assert ruca_counters["secondary_ruca:maximum"] == 1
    assert queries[
        "ers_ruca_2020_zip.rule.odcs_rows_ers_ruca_2020_zip_secondary_matches_primary"
    ] == [{"count(*)": 1}]

    far_counters = queries["ers_far_2020_zip.rule.odcs_counters_ers_far_2020_zip"][0]
    assert far_counters["zip5:pattern"] == 1
    assert queries["ers_far_2020_zip.rule.odcs_rows_ers_far_2020_zip_far_levels_nested"] == [
        {"count(*)": 1}
    ]
    assert queries["ers_far_2020_zip.rule.odcs_rows_ers_far_2020_zip_far_pop_within_grid_pop"] == [
        {"count(*)": 1}
    ]


def test_http_client_forwards_injected_verify_to_robots_hook(monkeypatch):
    """Injected verifying SSLContext reaches /robots.txt preflight as well as httpx transport."""
    import ssl

    import httpx

    import read_http

    custom_ctx = ssl.create_default_context()
    seen: list[ssl.SSLContext | None] = []

    def fake_refuse(address: str, *, verify: ssl.SSLContext | None = None) -> None:
        seen.append(verify)

    monkeypatch.setattr(read_http, "refuse_closed", fake_refuse)
    client = read_http._http_client(verify=custom_ctx)
    try:
        req = httpx.Request("GET", "https://example.gov/data.csv")
        for hook in client.event_hooks["request"]:
            hook(req)
    finally:
        client.close()
    assert seen == [custom_ctx]
