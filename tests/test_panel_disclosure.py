"""Check the public rows against small hidden groups, using no suppression helpers."""

from __future__ import annotations

from datetime import date
from pathlib import Path
import shutil

from conftest import duck, source
import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from test_answer_guards import _run_docspec
from test_answer_tables import _duck_answer_sql
from test_mail_answers import _mail_sources
from test_tick11_sql_and_links import _sql_rule

import answers
from tools.panel_k11_rollups.exporters import export_ut_nvra_incremental_rollups

UT = "ut_nvra_panel_cohorts"
FUNNEL = "mail_lifecycle_funnel_7state"


@pytest.mark.parametrize("engine", ["docspec", "duckdb"])
def test_county_month_hides_enough_positive_mass(engine: str, tmp_path: Path) -> None:
    # A total of 64 must not distinguish the two tied companions. For raw
    # counts, even 5 + 6 bounds each hidden positive cell above by ten.
    cases = [
        ([2, 3, 11, 40], [40]),
        ([5, 6, 16, 40], [40]),
        ([2, 11, 11, 40], [40]),
        ([None, None, 11, 40], [11, 40]),  # Already protected across both axes.
        ([None, 11, 40], []),  # Lone mask hides 11; (1, 11) exact-pin slack hides 40 too.
        ([None, 12, 40], [40]),  # Lone mask hides 12; (1, 12) slack 12 > 11 keeps 40 visible.
        ([None, 11, 15, 40], [40]),  # Exact-pin: None=1 with hidden 11 hides 15 too.
        ([None, 1, 11, 15, 40], [40]),  # Exact-pin: None=1 + 1 + 11 hides 15 too.
        ([None, 2, 11, 40], [40]),
        ([1, 10, 0, 11], []),
        ([5, 7, 11, 40], [40]),  # A visible 11 rules out a hidden companion of 11.
        ([5, 7, 15, 40], [40]),  # Exact-pin: 5 + 7 = 12 leaves slack 11 <= 11.
        ([1, 11, 15, 40], [40]),  # Exact-pin: pass1 hides 11, pass2 hides 15 (slack 11 <= 11).
        ([1, 1, 11, 15, 40], [40]),  # Exact-pin: pass1 hides 11, pass2 hides 15 (slack 11 <= 11).
        ([2, 11, 15, 40], [15, 40]),  # Safe: 2 + 11 = 13 leaves slack 12 > 11.
        ([11, 40], [11, 40]),
    ]
    rows = [
        {
            "Year": 2026,
            "State_Abbr": "UT",
            "county_fips_2022": f"49{i:03}",
            "snapshot_date": "2026-01-01",
            "removal_reason": str(j),
            "panel_removal_records": value,
            "k_suppressed": value is None,
            "suppression_kind": "k11_suppressed" if value is None else "none",
            "panel_only_dimension": "cohort",
            "gold_overlap_guard": "do_not_union_with_ut_nvra_monthly",
        }
        for i, (counts, _) in enumerate(cases)
        for j, value in enumerate(counts)
    ]
    name = "ut_nvra_panel_k11_rollup"
    given = {name: source(name, rows)}
    cols = answers.contract_columns(UT)
    if engine == "docspec":
        if not shutil.which(answers.DOCSPEC):
            pytest.skip("docspec binary not available")
        output = (UT, [c["name"] for c in cols], [c["name"] for c in cols if c.get("primaryKey")])
        result = _run_docspec(tmp_path, given, [answers.table_step(UT)[0]], [output])[UT]
    else:
        with duck(given) as con:
            result = con.sql(_duck_answer_sql(UT)).to_arrow_table().to_pylist()
    for i, (counts, expected) in enumerate(cases):
        group = [r for r in result if r["county_fips_2022"] == f"49{i:03}"]
        assert len(group) == len(counts) - counts.count(0)
        visible = [r["panel_removal_records"] for r in group if not r["k_suppressed"]]
        assert sorted(visible) == expected
        hidden = [r for r in group if r["k_suppressed"]]
        assert all(
            r["panel_removal_records"] is None and r["suppression_kind"] == "k11_suppressed"
            for r in hidden
        )
        if visible and hidden:
            assert len(hidden) >= 2
            if None not in counts:
                residual = sum(counts) - sum(visible)
                assert residual - len(hidden) + 1 > 11


def test_ut_export_and_answer_hide_both_tied_companions(tmp_path: Path) -> None:
    # The other county and month keep the reason totals safe (3 + 10).
    # An isolated county-month would pool the reasons into one rollover row.
    path = tmp_path / "removals.parquet"
    rows = [
        {
            "state_abbr": "UT",
            "election_year": 2026,
            "county_fips_2022": county,
            "snapshot_date": snapshot,
            "removal_reason": reason,
        }
        for i, county in enumerate(("49001", "49003"))
        for j, snapshot in enumerate(("2026-01-01", "2026-02-01"))
        for reason, n in {"a": 11, "b": 11, "c": 3 if i == j else 10, "d": 40}.items()
        for _ in range(n)
    ]
    pq.write_table(pa.Table.from_pylist(rows), path)
    (artifact,) = export_ut_nvra_incremental_rollups(path, tmp_path).artifacts
    with duckdb.connect() as con:
        con.read_parquet(str(artifact.output_path)).create_view("exported")
        con.execute("""
            CREATE VIEW ut_nvra_panel_k11_rollup AS
            SELECT * RENAME (election_year AS "Year", state_abbr AS "State_Abbr") FROM exported
        """)
        con.execute(f"CREATE VIEW cohorts AS {_duck_answer_sql(UT)}")
        for table in ("exported", "cohorts"):
            assert con.sql(f"""
                SELECT removal_reason, panel_removal_records, k_suppressed, suppression_kind
                FROM {table} WHERE county_fips_2022 = '49001' AND snapshot_date = '2026-01-01'
                ORDER BY removal_reason
            """).fetchall() == [
                ("a", None, True, "k11_suppressed"),
                ("b", None, True, "k11_suppressed"),
                ("c", None, True, "k11_suppressed"),
                ("d", 40, False, "none"),
            ]


def test_ut_rollover_is_a_nullable_date_in_the_mirror_and_answer(tmp_path: Path) -> None:
    path = tmp_path / "cohorts.parquet"
    pq.write_table(
        pa.Table.from_pylist(
            [
                {
                    "state_abbr": "UT",
                    "election_year": 2026,
                    "county_fips_2022": "49001",
                    "snapshot_date": "2026-01-01",
                    "removal_reason": "moved",
                }
            ]
        ),
        path,
    )
    (artifact,) = export_ut_nvra_incremental_rollups(path, tmp_path).artifacts
    (mirror,) = pq.read_table(artifact.output_path).to_pylist()
    assert mirror["snapshot_date"] is None and mirror["k_suppressed"]
    with duckdb.connect() as con:
        con.execute("""
            CREATE TABLE ut_nvra_panel_k11_rollup AS SELECT 2026 AS "Year", 'UT' AS "State_Abbr",
              county AS county_fips_2022, snapshot_date, reason AS removal_reason, n AS panel_removal_records,
              n IS NULL AS k_suppressed, 'none' AS suppression_kind, 'cohort' AS panel_only_dimension,
              'do_not_union_with_ut_nvra_monthly' AS gold_overlap_guard
            FROM (VALUES ('49001', NULL, 'ALL_SUPPRESSED', NULL),
                         ('49003', 'ALL_SUPPRESSED', 'ALL_SUPPRESSED', NULL),
                         ('49005', '2026-01-01', 'moved', 17)) t(county, snapshot_date, reason, n)
        """)
        con.execute(f"CREATE TABLE cohorts AS {_duck_answer_sql(UT)}")
        assert con.sql("""SELECT CAST(snapshot_date AS DATE), is_all_suppressed, k_suppressed
            FROM cohorts ORDER BY county_fips_2022""").fetchall() == [
            (None, True, True),
            (None, True, True),
            (date(2026, 1, 1), False, False),
        ]
        key = [c["name"] for c in answers.contract_columns(UT) if c.get("primaryKey")]
        assert "snapshot_date" not in key and key
        assert all(
            all(v is not None for v in row)
            for row in con.sql(f"SELECT {','.join(key)} FROM cohorts").fetchall()
        )


@pytest.mark.parametrize("domestic,overseas", [(100, 3), (2, 150), (11, 100)])
def test_both_mail_channels_share_the_county_election_mask(domestic: int, overseas: int) -> None:
    with _mail_sources() as con:
        con.execute(f"""
            INSERT INTO georgia_mail_ballots VALUES
              (2024,'13001','Test','ABSENTEE BY MAIL','A','',{domestic}),
              (2024,'13001','Test','ELECTRONIC BALLOT DELIVERY','A','',{overseas});
            INSERT INTO maine_ballots_by_county VALUES
              (2024,'23001','Test','MA','MV','','','ACT','',{domestic}),
              (2024,'23001','Test','EL','EL','','','ACT','',{overseas});
            INSERT INTO nv_washoe_mail_k11_rollup VALUES
              (2022,'NV','32031','2022_general','Mail','Accepted',{domestic},{domestic},false,'none'),
              (2022,'NV','32031','2022_general','Mail_UOCAVA','Accepted',{overseas},{overseas},false,'none');
        """)
        for table in ("mail_ballots_by_status", "mail_ballot_totals", FUNNEL):
            con.execute(f"CREATE TABLE {table} AS {_duck_answer_sql(table)}")
        rows = con.sql(f"""SELECT "State_Abbr", mail_channel, stage_3_mailed, stage_4_returned,
             stage_7_counted, excluded_uocava_returns, return_rate
             FROM {FUNNEL} WHERE county_fips_2022 IN ('13001','23001') OR "Year"=2022""").fetchall()
        assert {(r[0], r[1]) for r in rows} == {
            (st, ch) for st in ("GA", "ME", "NV") for ch in ("domestic_mail", "uocava_mail")
        }
        for state, channel, mailed, returned, counted, excluded, rate in rows:
            if min(domestic, overseas) < 11:
                assert mailed is returned is counted is rate is None, (state, channel)
                assert excluded in (None, 0)
            else:
                assert (
                    mailed
                    == returned
                    == counted
                    == (domestic if channel == "domestic_mail" else overseas)
                )
                assert rate == 1


def test_pa_cancellations_cannot_be_recovered_from_stages_or_rates() -> None:
    with _mail_sources() as con:
        con.execute("""
            DELETE FROM pennsylvania_mail_totals;
            INSERT INTO pennsylvania_mail_totals
            SELECT 2026, CAST(42000 + n AS VARCHAR), 'Test', 'primary','primary',
                   95, 70, 70 - n, n FROM range(12) t(n);
        """)
        for table in ("mail_ballots_by_status", "mail_ballot_totals", FUNNEL):
            con.execute(f"CREATE TABLE {table} AS {_duck_answer_sql(table)}")
        rows = con.sql(f"""SELECT attrition_spoiled_or_cancelled, stage_4_returned,
            stage_7_counted, attrition_unreturned_outstanding, counted_rate_of_returned
            FROM {FUNNEL} WHERE starts_with(source_dataset_id,'pa_dos_') ORDER BY county_fips_2022""").fetchall()
        assert len(rows) == 12
        assert rows[0] == (0, 70, 70, 25, 1)
        assert rows[11] == (11, 70, 59, 25, 0.842857)
        for cancelled, returned, counted, balance, rate in rows[1:11]:
            assert cancelled is balance is rate is None
            assert returned is None or counted is None
        rule = _sql_rule(FUNNEL, "ballot_level_panel_k11_clean")
        for mistake in (
            "5 AS attrition_spoiled_or_cancelled",
            "100 AS stage_4_returned, 95 AS stage_7_counted",
        ):
            bad = f"(SELECT * REPLACE ({mistake}) FROM {FUNNEL} WHERE starts_with(source_dataset_id,'pa_dos_'))"
            assert con.execute(rule.replace("${object}", bad)).fetchone() == (12,)
