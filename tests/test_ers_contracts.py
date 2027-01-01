"""Tests for truststore TLS verification in `read.py` and the 3 native ERS ODCS contracts."""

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

HERE = Path(__file__).resolve().parents[1]
ERS_TABLES = ("ers_county_typology_2025", "ers_ruca_2020_zip", "ers_far_2020_zip")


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


def test_tls_context_uses_truststore_and_rejects_disabled_verification():
    ctx = read._tls_context()
    assert isinstance(ctx, truststore.SSLContext)
    assert isinstance(ctx, ssl.SSLContext)
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname is True

    # DI factory seam returns a verifying context without monkey-patching globals.
    seen_protocols: list[int] = []

    def custom_factory(protocol: int) -> ssl.SSLContext:
        seen_protocols.append(protocol)
        return ssl.create_default_context()

    injected = read._tls_context(factory=custom_factory)
    assert seen_protocols == [ssl.PROTOCOL_TLS_CLIENT]
    assert isinstance(injected, ssl.SSLContext)
    assert injected.verify_mode == ssl.CERT_REQUIRED

    # Planted negative controls: never allow verify=False or weakened SSL contexts.
    for bad in (False, True, "no-verify"):
        with pytest.raises(ValueError, match="certificate and hostname verification"):
            read._tls_context(verify=bad)  # type: ignore[arg-type]

    no_cert = ssl.create_default_context()
    no_cert.check_hostname = False
    no_cert.verify_mode = ssl.CERT_NONE
    with pytest.raises(ValueError, match="certificate and hostname verification"):
        read._tls_context(verify=no_cert)

    no_host = ssl.create_default_context()
    no_host.check_hostname = False
    with pytest.raises(ValueError, match="certificate and hostname verification"):
        read._tls_context(verify=no_host)

    with pytest.raises(ValueError, match="certificate and hostname verification"):
        read._tls_context(factory=lambda _proto: no_cert)


def test_site_rules_and_http_client_wire_verifying_ssl_context():
    seen_verify: list[object] = []

    def fake_get(address: str, **kwargs: object) -> httpx.Response:
        seen_verify.append(kwargs.get("verify"))
        assert kwargs.get("headers") == {"User-Agent": read.USER_AGENT}
        return httpx.Response(
            200,
            text="User-agent: *\nAllow: /\n",
            request=httpx.Request("GET", address),
        )

    rules = read.site_rules("https://www.ers.usda.gov", getter=fake_get)
    assert rules.can_fetch("https://www.ers.usda.gov/media/6174/x.csv", read.USER_AGENT)
    assert len(seen_verify) == 1
    assert isinstance(seen_verify[0], truststore.SSLContext)

    custom_ctx = ssl.create_default_context()
    read.site_rules("https://www.ers.usda.gov", getter=fake_get, verify=custom_ctx)
    assert seen_verify[1] is custom_ctx

    # Planted negative control: verify=False fails closed before calling getter.
    calls_before = len(seen_verify)
    with pytest.raises(ValueError, match="certificate and hostname verification"):
        read.site_rules("https://www.ers.usda.gov", getter=fake_get, verify=False)  # type: ignore[arg-type]
    assert len(seen_verify) == calls_before

    with read._http_client() as client:
        pool_ctx = client._transport._pool._ssl_context  # type: ignore[attr-defined]
        assert isinstance(pool_ctx, truststore.SSLContext)
        assert pool_ctx.verify_mode == ssl.CERT_REQUIRED
        assert pool_ctx.check_hostname is True

    with read._http_client(verify=custom_ctx) as custom_client:
        assert custom_client._transport._pool._ssl_context is custom_ctx  # type: ignore[attr-defined]

    with pytest.raises(ValueError, match="certificate and hostname verification"):
        read._http_client(verify=False)  # type: ignore[arg-type]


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
        assert wording[table]["limitations"]
        for pub in wording[table]["publishers"]:
            assert pub in publishers["publishers"]
            assert publishers["publishers"][pub]["license"] == "us"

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


def test_ers_contracts_execute_in_docspec_preserving_sentinels_and_ct_vintage(tmp_path: Path):
    docspec_bin = _docspec_bin()
    if not docspec_bin:
        pytest.skip("docspec binary not available")

    inventory = load_project(HERE / "project.ddk.json")
    tables = [t for t in plan_tables(inventory) if t.name in ERS_TABLES]
    assert {t.name for t in tables} == set(ERS_TABLES)

    pub_date = "Data as of April 2025"
    src_note = "Source: USDA, Economic Research Service, County Typology Codes data product"
    typology_rows = [
        {
            "fipstxt": "01001",
            "state": "AL",
            "county_name": "Autauga County",
            "metro2023": "1",
            "attribute": "High_Farming_2025",
            "value": "0",
            "publicationdate": pub_date,
            "source": src_note,
        },
        {
            "fipstxt": "01001",
            "state": "AL",
            "county_name": "Autauga County",
            "metro2023": "1",
            "attribute": "Industry_Dependence_2025",
            "value": "3",
            "publicationdate": pub_date,
            "source": src_note,
        },
        {
            "fipstxt": "09001",
            "state": "CT",
            "county_name": "Fairfield County",
            "metro2023": "1",
            "attribute": "Housing_Stress_2025",
            "value": "99",
            "publicationdate": pub_date,
            "source": src_note,
        },
        {
            "fipstxt": "09110",
            "state": "CT",
            "county_name": "Capitol Planning Region",
            "metro2023": "1",
            "attribute": "High_Farming_2025",
            "value": "99",
            "publicationdate": pub_date,
            "source": src_note,
        },
        {
            "fipstxt": "02063",
            "state": "AK",
            "county_name": "Chugach Census Area",
            "metro2023": "0",
            "attribute": "Persistent_Poverty_1721",
            "value": "-1",
            "publicationdate": pub_date,
            "source": src_note,
        },
        {
            "fipstxt": "35013",
            "state": "NM",
            "county_name": "Doña Ana County",
            "metro2023": "1",
            "attribute": "Persistent_Poverty_1721",
            "value": "1",
            "publicationdate": pub_date,
            "source": src_note,
        },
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

    raw_paths = {
        "ers_county_typology_2025": [
            _write_string_parquet(tmp_path / "typology_raw.parquet", typology_rows)
        ],
        "ers_ruca_2020_zip": [_write_string_parquet(tmp_path / "ruca_raw.parquet", ruca_rows)],
        "ers_far_2020_zip": [_write_string_parquet(tmp_path / "far_raw.parquet", far_rows)],
    }

    out_dir = tmp_path / "out"
    out_dir.mkdir()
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

    outputs = {o["name"]: Path(o["path"]) for o in job["outputs"]}

    typ = {
        (r["county_fips"], r["attribute"]): r
        for r in pq.read_table(outputs["ers_county_typology_2025"]).to_pylist()
    }
    assert typ[("01001", "High_Farming_2025")]["geo_vintage"] == "2022_modern"
    assert typ[("01001", "High_Farming_2025")]["value"] == 0
    assert typ[("01001", "High_Farming_2025")]["sentinel_code"] is None
    assert typ[("01001", "Industry_Dependence_2025")]["value"] == 3
    # CT vintage tagging and sentinel non-coercion (never coerced to 0!).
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
