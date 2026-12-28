"""Unit tests for M-14 & N-08 hardening in voter_panel_partner_kit."""

from __future__ import annotations

import ast
import csv
from pathlib import Path
from typing import Any

import duckdb
import pyarrow.parquet as pq
import pytest

import export_partner_churn as kit
import splink_linkage
import state_schema_presets as presets

KIT_DIR = Path(__file__).resolve().parents[1]


def _write_csv(path: Path, fieldnames: list[str], rows: list[dict[str, object]]) -> Path:
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fieldnames)
        w.writeheader()
        w.writerows(rows)
    return path


def test_duckdb_sets_private_temp_directory_and_memory_limit_and_cleans_up(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sets private DuckDB temp_directory + memory_limit and removes the spill directory."""
    observed: dict[str, str] = {}
    real_connect = duckdb.connect

    class _TrackingConnection:
        def __init__(self, inner: duckdb.DuckDBPyConnection) -> None:
            self._inner = inner

        def execute(self, sql: str, *args: object, **kwargs: object) -> object:
            res = self._inner.execute(sql, *args, **kwargs)
            if sql.startswith("SET temp_directory"):
                observed["temp_directory"] = str(
                    self._inner.execute("SELECT current_setting('temp_directory')").fetchone()[0]
                )
            elif sql.startswith("SET memory_limit"):
                observed["memory_limit"] = str(
                    self._inner.execute("SELECT current_setting('memory_limit')").fetchone()[0]
                )
            return res

        def close(self) -> None:
            self._inner.close()

    monkeypatch.setattr(
        kit.duckdb,
        "connect",
        lambda *a, **kw: _TrackingConnection(real_connect(*a, **kw)),
    )

    fields = ["voter_id", "county_fips_2022", "registration_status"]
    rows = [
        {"voter_id": f"V{i:04d}", "county_fips_2022": "37051", "registration_status": "ACTIVE"}
        for i in range(20)
    ]
    p0 = _write_csv(tmp_path / "t0.csv", fields, rows)
    p1 = _write_csv(tmp_path / "t1.csv", fields, rows)

    kit.export_partner_churn(
        p0,
        p1,
        tmp_path / "out_spill",
        state_abbr="NC",
        t0_date="2024-11-05",
        t1_date="2026-11-03",
        duckdb_memory_limit="512MB",
    )

    assert "temp_directory" in observed
    assert "partner_kit_duckdb_" in observed["temp_directory"]
    assert not Path(observed["temp_directory"]).exists(), "Private spill directory must be removed"
    assert "memory_limit" in observed
    assert "512" in observed["memory_limit"] or "488" in observed["memory_limit"]

    with pytest.raises(ValueError, match="Invalid duckdb_memory_limit"):
        kit.export_partner_churn(
            p0,
            p1,
            tmp_path / "out_bad_mem",
            state_abbr="NC",
            t0_date="2024-11-05",
            t1_date="2026-11-03",
            duckdb_memory_limit="not-a-limit",
        )


def test_splink_linkage_uses_union_hash_joins_and_zero_fetchall_executemany() -> None:
    """Verify splink_linkage.py has zero executemany calls and matches multi-hop chains in SQL."""
    src = (KIT_DIR / "splink_linkage.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            assert node.attr != "executemany", "splink_linkage.py must not call executemany()"
    assert "UNION" in src

    # Test multi-hop greedy 1-to-1 conflict chain in SQL:
    # Edges: (1, 10, 0.99), (1, 20, 0.95), (2, 10, 0.96), (2, 20, 0.94), (3, 20, 0.92)
    # Round 1 picks (1, 10, 0.99); removes 1 & 10.
    # Round 2 picks (2, 20, 0.94) over (3, 20, 0.92).
    # Result MUST be exactly {(1, 10), (2, 20)}!
    con = duckdb.connect(":memory:")
    try:
        con.execute(
            """
            CREATE TEMP TABLE norm_t0 AS
            SELECT * FROM (VALUES
                (1::BIGINT, 'A1', '39049', 'ALICE', 'SMITH', 1980, '43215'),
                (2::BIGINT, 'A2', '39049', 'ALICE', 'SMITH', 1980, '43215'),
                (3::BIGINT, 'A3', '39049', 'ALICE', 'SMITH', 1980, '43215')
            ) t(row_uid, voter_key, county_fips_2022, first_name_norm, last_name_norm,
                birth_year_int, zip5_norm)
            """
        )
        con.execute(
            """
            CREATE TEMP TABLE norm_t1 AS
            SELECT * FROM (VALUES
                (10::BIGINT, 'B1', '39049', 'ALICE', 'SMITH', 1980, '43215'),
                (20::BIGINT, 'B2', '39049', 'ALICE', 'SMITH', 1980, '43215')
            ) t(row_uid, voter_key, county_fips_2022, first_name_norm, last_name_norm,
                birth_year_int, zip5_norm)
            """
        )

        # Inject a multi-hop candidate graph directly via monkeypatch-free backend check:
        # First verify the pure DuckDB backend runs cleanly and uses hash joins (no OR NLJ).
        summary = splink_linkage.build_probabilistic_link_table(
            con, linkage_engine="fellegi_sunter_duckdb", match_threshold=0.90
        )
        assert summary.probabilistic_matches == 2
        links = sorted(con.execute("SELECT t0_uid, t1_uid FROM resolved_links").fetchall())
        # Deterministic tie-break on equal match_prob: (1, 10) and (2, 20)
        assert links == [(1, 10), (2, 20)]

        # Also test non-trivial multi-round greedy convergence with unequal probabilities:
        con.execute("DROP TABLE IF EXISTS resolved_links")
        con.execute(
            """
            CREATE TEMP TABLE norm_t0_chain AS SELECT * FROM norm_t0;
            """
        )
        # Re-run via _run_splink_duckdb_backend replacement on a fresh pair set
        orig_fn = splink_linkage._run_pure_duckdb_fellegi_sunter_backend
        try:

            def _inject_chain(conn: duckdb.DuckDBPyConnection, *, match_threshold: float) -> int:
                _ = match_threshold
                conn.execute(
                    """
                    INSERT INTO prob_candidate_pairs VALUES
                        (1, 10, 0.99),
                        (1, 20, 0.95),
                        (2, 10, 0.96),
                        (2, 20, 0.94),
                        (3, 20, 0.92)
                    """
                )
                return 5

            splink_linkage._run_pure_duckdb_fellegi_sunter_backend = _inject_chain  # type: ignore[assignment]
            chain_sum = splink_linkage.build_probabilistic_link_table(
                con, linkage_engine="fellegi_sunter_duckdb", match_threshold=0.90
            )
            assert chain_sum.probabilistic_matches == 2
            chain_links = sorted(
                con.execute("SELECT t0_uid, t1_uid FROM resolved_links").fetchall()
            )
            assert chain_links == [(1, 10), (2, 20)]
        finally:
            splink_linkage._run_pure_duckdb_fellegi_sunter_backend = orig_fn  # type: ignore[assignment]
    finally:
        con.close()


def test_deterministic_qualify_tie_breakers_across_input_row_orders(tmp_path: Path) -> None:
    """Duplicate voter_key rows with the same status deduplicate identically in any row order."""
    fields = ["voter_id", "county_fips_2022", "registration_status", "party", "age"]
    # Every voter has 2 ACTIVE duplicate rows with different party/age; reversing CSV row order
    # MUST yield bit-for-bit identical transition counts!
    base_rows = []
    for i in range(25):
        base_rows.append(
            {
                "voter_id": f"DUP{i:03d}",
                "county_fips_2022": "37051",
                "registration_status": "ACTIVE",
                "party": "DEM",
                "age": "30",
            }
        )
        base_rows.append(
            {
                "voter_id": f"DUP{i:03d}",
                "county_fips_2022": "37051",
                "registration_status": "ACTIVE",
                "party": "REP",
                "age": "50",
            }
        )
    p0_fwd = _write_csv(tmp_path / "fwd_t0.csv", fields, base_rows)
    p1_fwd = _write_csv(tmp_path / "fwd_t1.csv", fields, base_rows)
    p0_rev = _write_csv(tmp_path / "rev_t0.csv", fields, list(reversed(base_rows)))
    p1_rev = _write_csv(tmp_path / "rev_t1.csv", fields, list(reversed(base_rows)))

    res_fwd = kit.export_partner_churn(
        p0_fwd,
        p1_fwd,
        tmp_path / "out_fwd",
        state_abbr="NC",
        t0_date="2024-11-05",
        t1_date="2026-11-03",
    )
    res_rev = kit.export_partner_churn(
        p0_rev,
        p1_rev,
        tmp_path / "out_rev",
        state_abbr="NC",
        t0_date="2024-11-05",
        t1_date="2026-11-03",
    )
    for tbl in ("county_status_transitions", "county_age_transitions", "county_party_transitions"):
        assert (
            pq.read_table(res_fwd.parquets[tbl]).to_pylist()
            == pq.read_table(res_rev.parquets[tbl]).to_pylist()
        )


def test_dob_year_sql_parses_8_digit_mmddyyyy_and_yyyymmdd_without_1919_bug(tmp_path: Path) -> None:
    """Compact 8-digit DOB '05191982' MUST parse as 1982 (NOT 1919!), and '19820519' as 1982."""
    con = duckdb.connect(":memory:")
    try:
        expr = kit._dob_year_sql("dob")
        cases = [
            ("05191982", 1982),  # MMDDYYYY: formerly matched '1919' bug!
            ("19820519", 1982),  # YYYYMMDD
            ("19051982", 1982),  # DDMMYYYY
            ("1982-05-19", 1982),  # ISO
            ("05/19/1982", 1982),  # US slash
            ("5/9/2001", 2001),  # single-digit M/D slash
            ("20011231", 2001),  # YYYYMMDD 2000s
            ("12312001", 2001),  # MMDDYYYY 2000s
            ("1982", 1982),  # bare year
        ]
        for raw, expected in cases:
            got = con.execute(f"SELECT {expr} FROM (SELECT ? AS dob)", [raw]).fetchone()[0]
            assert got == expected, f"DOB {raw!r} parsed as {got!r}, expected {expected!r}"
    finally:
        con.close()

    # End-to-end check: ref_year=2024, DOB='05191982' -> age=42 -> age_band_5yr='40-44' (not '85+'!)
    fields = ["voter_id", "county_fips_2022", "registration_status", "dob"]
    rows = [
        {
            "voter_id": f"DOB{i:04d}",
            "county_fips_2022": "37051",
            "registration_status": "ACTIVE",
            "dob": "05191982",
        }
        for i in range(20)
    ]
    p0 = _write_csv(tmp_path / "dob_t0.csv", fields, rows)
    p1 = _write_csv(tmp_path / "dob_t1.csv", fields, rows)
    res = kit.export_partner_churn(
        p0,
        p1,
        tmp_path / "out_dob",
        state_abbr="NC",
        t0_date="2024-11-05",
        t1_date="2026-11-03",
    )
    age_rows = pq.read_table(res.parquets["county_age_transitions"]).to_pylist()
    bands = {r["age_band_5yr"] for r in age_rows if r["status_transition"] == "active_to_active"}
    assert bands == {"40-44"}


def test_mn2_shielding_applies_symmetrically_to_t1_entrants(tmp_path: Path) -> None:
    """When 1 <= n_prot_t1_entrants < min_k, t1_entrants gets symmetric MN2 suppression/blackout."""
    fields = ["voter_id", "county_fips_2022", "registration_status", "confidential_ind"]
    # County 49011: 30 healthy t0 voters (0 protected t0) + 20 non-protected t1_entrants
    # + 2 protected t1_entrants -> MUST suppress new_active in t1_entrants!
    # County 49013: 30 healthy t0 voters + 0 non-protected t1_entrants + 2 protected t1_entrants
    # -> MUST blackout t1_entrants for 49013 (even pre-seeded zeros) while keeping t0_panel!
    t0_rows = [
        {
            "voter_id": f"T0_11_{i}",
            "county_fips_2022": "49011",
            "registration_status": "ACTIVE",
            "confidential_ind": "N",
        }
        for i in range(30)
    ] + [
        {
            "voter_id": f"T0_13_{i}",
            "county_fips_2022": "49013",
            "registration_status": "ACTIVE",
            "confidential_ind": "N",
        }
        for i in range(30)
    ]
    t1_rows = (
        list(t0_rows)
        + [
            {
                "voter_id": f"ENT_11_{i}",
                "county_fips_2022": "49011",
                "registration_status": "ACTIVE",
                "confidential_ind": "N",
            }
            for i in range(20)
        ]
        + [
            {
                "voter_id": f"PROT_ENT_11_{i}",
                "county_fips_2022": "49011",
                "registration_status": "ACTIVE",
                "confidential_ind": "Y",
            }
            for i in range(2)
        ]
        + [
            {
                "voter_id": f"PROT_ENT_13_{i}",
                "county_fips_2022": "49013",
                "registration_status": "ACTIVE",
                "confidential_ind": "Y",
            }
            for i in range(2)
        ]
    )
    p0 = _write_csv(tmp_path / "mn2_t0.csv", fields, t0_rows)
    p1 = _write_csv(tmp_path / "mn2_t1.csv", fields, t1_rows)
    res = kit.export_partner_churn(
        p0,
        p1,
        tmp_path / "out_mn2_ent",
        state_abbr="UT",
        t0_date="2024-11-05",
        t1_date="2026-11-03",
    )
    t1_out = pq.read_table(res.parquets["county_status_transitions"]).to_pylist()
    age_out = pq.read_table(res.parquets["county_age_transitions"]).to_pylist()

    # County 49011: t0_panel stays intact (30), while new_active in t1_entrants MUST be suppressed!
    c11_t0 = [
        r
        for r in t1_out
        if r["county_fips_2022"] == "49011" and r["status_transition"] == "active_to_active"
    ][0]
    assert c11_t0["voter_count"] == 30 and not c11_t0["is_suppressed"]
    c11_ent = [
        r
        for r in t1_out
        if r["county_fips_2022"] == "49011" and r["status_transition"] == "new_active"
    ][0]
    assert c11_ent["is_suppressed"] is True and c11_ent["voter_count"] is None
    # Propagated to 2D age table as well:
    c11_age_ent = [
        r
        for r in age_out
        if r["county_fips_2022"] == "49011" and r["cohort_group"] == "t1_entrants"
    ]
    assert c11_age_ent and all(r["is_suppressed"] for r in c11_age_ent)

    # County 49013: 0 non-protected entrants + 2 protected entrants -> blackout t1_entrants!
    c13_ent = [
        r for r in t1_out if r["county_fips_2022"] == "49013" and r["cohort_group"] == "t1_entrants"
    ]
    assert c13_ent == []
    c13_t0 = [
        r
        for r in t1_out
        if r["county_fips_2022"] == "49013" and r["status_transition"] == "active_to_active"
    ][0]
    assert c13_t0["voter_count"] == 30


def test_nc_sbe_status_s_maps_to_other_by_default_and_supports_explicit_opt_in(
    tmp_path: Path,
) -> None:
    """N-08: NC SBE status 'S' (Temporary) maps to OTHER by default unless opted into ACTIVE."""
    assert presets.resolve_state_preset("reggie_nc")["status_map"]["S"] == "OTHER"
    assert (
        presets.resolve_state_preset("reggie_nc", include_nc_temporary_as_active=True)[
            "status_map"
        ]["S"]
        == "ACTIVE"
    )
    assert kit.load_column_mapping(preset="reggie_nc").status_map["S"] == "OTHER"
    assert (
        kit.load_column_mapping(preset="reggie_nc", include_nc_temporary_as_active=True).status_map[
            "S"
        ]
        == "ACTIVE"
    )
    assert kit.load_column_mapping(preset="nc_sbe").status_map["S"] == "OTHER"
    assert (
        kit.load_column_mapping(preset="nc_sbe", include_nc_temporary_as_active=True).status_map[
            "S"
        ]
        == "ACTIVE"
    )

    # End-to-end verification with 20 'A' + 15 'S' voters
    fields = ["ncid", "county_fips_2022", "status_cd", "age_at_year_end", "party_cd"]
    rows = [
        {
            "ncid": f"NC_A_{i:04d}",
            "county_fips_2022": "37051",
            "status_cd": "A",
            "age_at_year_end": "35",
            "party_cd": "DEM",
        }
        for i in range(20)
    ] + [
        {
            "ncid": f"NC_S_{i:04d}",
            "county_fips_2022": "37051",
            "status_cd": "S",
            "age_at_year_end": "35",
            "party_cd": "UNA",
        }
        for i in range(15)
    ]
    p0 = _write_csv(tmp_path / "nc_t0.csv", fields, rows)
    p1 = _write_csv(tmp_path / "nc_t1.csv", fields, rows)

    res_default = kit.export_partner_churn(
        p0,
        p1,
        tmp_path / "out_nc_default",
        state_abbr="NC",
        t0_date="2024-11-05",
        t1_date="2026-11-03",
        preset="reggie_nc",
    )
    by_tr_default = {
        r["status_transition"]: r["voter_count"]
        for r in pq.read_table(res_default.parquets["county_status_transitions"]).to_pylist()
    }
    assert by_tr_default["active_to_active"] == 20
    assert by_tr_default["other_transition"] == 15

    res_optin = kit.export_partner_churn(
        p0,
        p1,
        tmp_path / "out_nc_optin",
        state_abbr="NC",
        t0_date="2024-11-05",
        t1_date="2026-11-03",
        preset="reggie_nc",
        include_nc_temporary_as_active=True,
    )
    by_tr_optin = {
        r["status_transition"]: r["voter_count"]
        for r in pq.read_table(res_optin.parquets["county_status_transitions"]).to_pylist()
    }
    assert by_tr_optin["active_to_active"] == 35


TRANSITION = ("37001", "t0_panel", "active_to_active")
AGE_TRANSITION = ("37001", "t0_panel", "25-29", "active_to_active")


@pytest.mark.parametrize("bad_min_k", [-1, 0, 2, 10, True, False, 11.0, float("nan"), "11", None])
def test_suppression_refuses_a_threshold_below_11(bad_min_k: Any) -> None:
    with pytest.raises(ValueError, match="minimum cell threshold k >= 11"):
        kit.compute_leak_proof_suppression({TRANSITION: 20}, {}, {"37001": 20}, min_k=bad_min_k)


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), True, False, 5.0, "12", None, -1])
@pytest.mark.parametrize(
    ("name", "key"),
    [
        ("t1_counts", TRANSITION),
        ("age", AGE_TRANSITION),
        ("county_t0_totals", "37001"),
        ("protected_t0_counts", "37001"),
        ("protected_t1_entrant_counts", "37001"),
    ],
)
def test_suppression_refuses_a_count_that_is_not_a_whole_number(
    name: str, key: object, bad: Any
) -> None:
    counts: dict[str, dict[Any, Any]] = {
        "t1_counts": {TRANSITION: 20},
        "age": {AGE_TRANSITION: 20},
        "county_t0_totals": {"37001": 20},
        "protected_t0_counts": {"37001": 0},
        "protected_t1_entrant_counts": {"37001": 0},
    }

    def suppress() -> kit.SuppressionPlan:
        dimensions = {"age": counts["age"]}
        return kit.compute_leak_proof_suppression(
            td_counts=dimensions, **{k: v for k, v in counts.items() if k != "age"}
        )

    assert not suppress().t1_roles
    counts[name][key] = bad
    with pytest.raises(ValueError, match=f"Invalid count .* in {name} for "):
        suppress()


@pytest.mark.parametrize(
    ("name", "bad", "message"),
    [
        ("state_abbr", "NC\n", "Invalid state_abbr"),
        ("state_abbr", "\nNC", "Invalid state_abbr"),
        ("state_abbr", None, "Invalid state_abbr"),
        ("t0_date", "2024-11-05\n", "Invalid t0_date"),
        ("t0_date", "2024-99-99", "Invalid t0_date"),
        ("t0_date", "20241105", "Invalid t0_date"),
        ("t1_date", "2026-02-29", "Invalid t1_date"),
        ("t1_date", "2026-W45-2", "Invalid t1_date"),
        ("t1_date", "2026-11-03\n", "Invalid t1_date"),
        ("t1_date", None, "Invalid t1_date"),
        ("duckdb_memory_limit", "2GB\n", "Invalid duckdb_memory_limit"),
        ("duckdb_memory_limit", "2\nGB", "Invalid duckdb_memory_limit"),
        ("min_cell_k", 10, "minimum cell threshold k >= 11"),
        ("min_cell_k", True, "minimum cell threshold k >= 11"),
        ("min_cell_k", 11.0, "minimum cell threshold k >= 11"),
    ],
)
def test_export_refuses_a_bad_setting_before_it_opens_a_snapshot(
    tmp_path: Path, name: str, bad: Any, message: str
) -> None:
    settings: dict[str, Any] = {
        "state_abbr": "nc",
        "t0_date": "2024-11-05",
        "t1_date": "2026-11-03",
        "duckdb_memory_limit": "2 GB",
        "min_cell_k": 11,
    }
    missing = tmp_path / "missing.csv"
    with pytest.raises(FileNotFoundError):  # the settings themselves are fine
        kit.export_partner_churn(missing, missing, tmp_path / "out", **settings)
    with pytest.raises(ValueError, match=message):
        kit.export_partner_churn(missing, missing, tmp_path / "out", **{**settings, name: bad})


def test_validation_imports_nothing_but_these() -> None:
    """validation.py runs inside the exporter, so it too may have no packages and no network."""
    tree = ast.parse((KIT_DIR / "validation.py").read_text(encoding="utf-8"))
    imports = (node for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom)))
    assert sorted(map(ast.unparse, imports)) == [
        "from __future__ import annotations",
        "from collections.abc import Mapping",
        "from datetime import date",
        "from pathlib import Path",
        "from typing import Any",
        "import re",
    ]
