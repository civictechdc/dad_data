"""Decision A3: <1% EAVS mail-rate tolerance with strict count exclusion (DuckDB + DocSpec parity)."""

from __future__ import annotations

from pathlib import Path
import shutil

import pyarrow as pa
import pytest
from test_answer_guards import _run_docspec
from test_rates import mail_rates

import answers


def _has_docspec() -> bool:
    return shutil.which(answers.DOCSPEC) is not None


def test_a3_mail_small_gap_rates_kept_and_counts_withheld(tmp_path: Path) -> None:
    """Counted + rejected < 1% above returned keeps EAVS rates while withholding derived ballot counts."""
    cases = [
        ("12049", 2024, 1200, 979, 979, 7),  # Hardee FL: counted == returned and rejected > 0
        ("41051", 2022, 1200, 1000, 990, 19),  # OR 2022: 0.9% too many
        ("50007", 2024, 23774, 11858, 11858, 27),  # VT 2024: 0.2% too many
        ("01001", 2024, 1200, 1000, 980, 20),  # Exact boundary: counted + rejected == returned
        ("01003", 2024, 1200, 1000, 990, 20),  # 1.0% too many -> withheld
    ]
    rates = mail_rates(cases)
    assert set(rates["01003"].values()) == {None}
    for place, sent, returned, rejected in (
        ("12049", 1200, 979, 7),
        ("41051", 1200, 1000, 19),
        ("50007", 23774, 11858, 27),
    ):
        assert rates[place]["eavs_mail_rejection_rate"] == pytest.approx(rejected / returned), place
        assert rates[place]["eavs_mail_return_rate"] == pytest.approx(returned / sent), place
        assert rates[place]["eavs_unreturned_mail_rate"] == pytest.approx(1 - returned / sent), (
            place
        )
        # Derived ballot counts stay strictly NULL whenever counted + rejected > returned.
        assert rates[place]["eavs_unreturned_mail_count"] is None, place
        assert rates[place]["estimated_unreturned_plus_rejected_mail"] is None, place

    assert rates["01001"]["eavs_mail_rejection_rate"] == pytest.approx(0.02)
    assert rates["01001"]["eavs_mail_return_rate"] == pytest.approx(1000 / 1200)
    assert rates["01001"]["eavs_unreturned_mail_count"] == pytest.approx(200.0)
    assert rates["01001"]["estimated_unreturned_plus_rejected_mail"] == pytest.approx(220.0)

    if _has_docspec():
        tbl = pa.table(
            {
                "id": ["hardee", "oregon", "vermont", "exact", "one_percent"],
                "sent": [1200.0, 1200.0, 23774.0, 1200.0, 1200.0],
                "ret": [979.0, 1000.0, 11858.0, 1000.0, 1000.0],
                "cnt": [979.0, 990.0, 11858.0, 980.0, 990.0],
                "rej": [7.0, 19.0, 27.0, 20.0, 20.0],
                "tm": [979.0, 990.0, 11791.0, 980.0, 990.0],
            }
        )
        step = {
            "name": "checked",
            "sql": "SELECT id, impossible_mail(sent, ret, cnt, rej, tm) AS bad FROM mail_in",
        }
        out = _run_docspec(tmp_path, {"mail_in": tbl}, [step], [("checked", ["id", "bad"], ["id"])])
        assert {r["id"]: r["bad"] for r in out["checked"]} == {
            "hardee": False,
            "oregon": False,
            "vermont": False,
            "exact": False,
            "one_percent": True,
        }
