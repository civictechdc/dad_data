"""Independent zero-shared-code cross-snapshot and pairwise-cutoff k>=11 attacker for NC mail.

Tests three attack surfaces without sharing code with ``suppression.py``:
1. Schema structure: confirms published NC mail tables carry no ``snapshot_date`` / ``daily`` /
   ``arrival_date`` axis (one finalized row per election year and county/race/channel).
2. Multi-snapshot fail-closed guard: confirms concatenating two snapshots of the same election
   year into ``suppress_nc_mail_race_k11`` raises ``ValueError`` instead of silently mixing
   cumulative snapshots where ``t_2 - t_1 in [1, 10]``.
3. Exact rational (``fractions.Fraction``) Gaussian elimination + integer denominator-intersection
   + pairwise ``(t_i, t_j)`` cumulative arrival-cutoff and county-marginal daily-vs-cumulative
   differencing attacks across planted adversarial fixtures (including ``delta in 1..10``,
   ``n_suppressed == 1``, residual slack ``R - (|S| - 1) < 11``, and 300 seeded random strata
   across 2024 and 2026).
"""

from __future__ import annotations

from fractions import Fraction
import random
from typing import Any

import pandas as pd
import pytest

import reingest_nc_mail_dates as nc_mod
from suppression import suppress_nc_mail_race_k11

# Independent atomic disjoint counts per race row:
# 0: unreturned (sent - returned)
# 1: cured
# 2: accepted_uncured
# 3: rej_late
# 4: rej_swe
# 5: rej_other
# 6: d_t7 (arrived <= T-7)
# 7: d_t3 (T-6..T-3)
# 8: d_t1 (T-2..T-1)
# 9: d_t0 (T-0)
# 10: post_eday (> T-0)
# 11: undated (returned - dated)
ATOMS = (
    "unret",
    "cured",
    "acc_uncured",
    "late",
    "swe",
    "oth",
    "d_t7",
    "d_t3",
    "d_t1",
    "d_t0",
    "post",
    "undated",
)
# Linear definitions of observable cumulative/partition totals as sums of atoms:
LIN_DEFS: dict[str, tuple[str, ...]] = {
    "sent": ("unret", "cured", "acc_uncured", "late", "swe", "oth"),
    "ret": ("cured", "acc_uncured", "late", "swe", "oth"),
    "acc": ("cured", "acc_uncured"),
    "rej": ("late", "swe", "oth"),
    "cured": ("cured",),
    "late": ("late",),
    "swe": ("swe",),
    "oth": ("oth",),
    "dated": ("d_t7", "d_t3", "d_t1", "d_t0", "post"),
    "by_t7": ("d_t7",),
    "by_t3": ("d_t7", "d_t3"),
    "by_t1": ("d_t7", "d_t3", "d_t1"),
    "by_t0": ("d_t7", "d_t3", "d_t1", "d_t0"),
    "post": ("post",),
    "undated": ("undated",),
}
# All pairwise cumulative arrival-cutoff differences (t_j - t_i) plus outcome partitions:
TARGET_EXPRS: dict[str, tuple[str, ...]] = {
    **LIN_DEFS,
    "unret": ("unret",),
    "acc_uncured": ("acc_uncured",),
    "not_late": ("swe", "oth"),
    "not_swe": ("late", "oth"),
    "gap_t7_t3": ("d_t3",),
    "gap_t7_t1": ("d_t3", "d_t1"),
    "gap_t7_t0": ("d_t3", "d_t1", "d_t0"),
    "gap_t3_t1": ("d_t1",),
    "gap_t3_t0": ("d_t1", "d_t0"),
    "gap_t1_t0": ("d_t0",),
    "after_t7": ("d_t3", "d_t1", "d_t0", "post"),
    "after_t3": ("d_t1", "d_t0", "post"),
    "after_t1": ("d_t0", "post"),
    "post_plus_undated": ("post", "undated"),
}
PUB_COUNT_COLS = {
    "sent": "ballots_sent",
    "ret": "ballots_returned",
    "acc": "ballots_accepted",
    "cured": "ballots_cured",
    "rej": "ballots_rejected_total",
    "late": "rej_postal_late",
    "swe": "rej_signature_witness_envelope",
}
PUB_SHARE_COLS = {
    "by_t7": "share_arrived_by_t7",
    "by_t3": "share_arrived_by_t3",
    "by_t1": "share_arrived_by_t1",
    "by_t0": "share_arrived_by_t0",
}
PUB_RATE_COLS = {
    "late": "late_rejection_rate",
    "swe": "signature_witness_defect_rate",
}


def _make_race_spec(
    *,
    sent: int,
    ret: int,
    cured: int = 0,
    late: int = 0,
    swe: int = 0,
    oth: int = 0,
    d_t7: int = 0,
    d_t3: int = 0,
    d_t1: int = 0,
    d_t0: int = 0,
    post: int = 0,
) -> dict[str, int]:
    acc = ret - late - swe - oth
    dated = d_t7 + d_t3 + d_t1 + d_t0 + post
    undated = ret - dated
    assert sent >= ret >= 0 and acc >= cured >= 0 and undated >= 0
    return {
        "unret": sent - ret,
        "cured": cured,
        "acc_uncured": acc - cured,
        "late": late,
        "swe": swe,
        "oth": oth,
        "d_t7": d_t7,
        "d_t3": d_t3,
        "d_t1": d_t1,
        "d_t0": d_t0,
        "post": post,
        "undated": undated,
    }


def _eval_expr(spec: dict[str, int], atoms: tuple[str, ...]) -> int:
    return sum(spec[a] for a in atoms)


def _to_raw_df(
    strata: list[tuple[int, str, str, list[dict[str, int]]]],
) -> pd.DataFrame:
    def _ratio(num: int, den: int) -> float | None:
        return round(num / den, 6) if den else None

    rows: list[dict[str, Any]] = []
    for year, fips, chan, specs in strata:
        for idx, sp in enumerate(specs):
            sent = _eval_expr(sp, LIN_DEFS["sent"])
            ret = _eval_expr(sp, LIN_DEFS["ret"])
            acc = _eval_expr(sp, LIN_DEFS["acc"])
            rej = _eval_expr(sp, LIN_DEFS["rej"])
            dated = _eval_expr(sp, LIN_DEFS["dated"])
            rows.append(
                {
                    "Year": year,
                    "election_date": f"{year}-11-05" if year == 2024 else f"{year}-11-03",
                    "State_Abbr": "NC",
                    "county_fips_2022": fips,
                    "county_name": f"COUNTY_{fips}",
                    "mail_channel": chan,
                    "race": f"R{idx}",
                    "ethnicity": "E",
                    "race_taxonomy_vintage": "state_voter_file_legacy",
                    "ballots_sent": sent,
                    "ballots_returned": ret,
                    "ballots_accepted": acc,
                    "ballots_cured": sp["cured"],
                    "ballots_rejected_total": rej,
                    "rej_postal_late": sp["late"],
                    "rej_signature_witness_envelope": sp["swe"],
                    "arrived_post_eday": sp["post"],
                    "returned_with_dates": dated,
                    "share_arrived_by_t7": _ratio(_eval_expr(sp, LIN_DEFS["by_t7"]), dated),
                    "share_arrived_by_t3": _ratio(_eval_expr(sp, LIN_DEFS["by_t3"]), dated),
                    "share_arrived_by_t1": _ratio(_eval_expr(sp, LIN_DEFS["by_t1"]), dated),
                    "share_arrived_by_t0": _ratio(_eval_expr(sp, LIN_DEFS["by_t0"]), dated),
                    "late_rejection_rate": _ratio(sp["late"], ret),
                    "signature_witness_defect_rate": _ratio(sp["swe"], ret),
                }
            )
    return pd.DataFrame(rows)


def _rref_fraction(
    equations: list[tuple[dict[int, Fraction], Fraction]],
) -> list[tuple[dict[int, Fraction], Fraction]]:
    """Compute exact Reduced Row Echelon Form over Q (fractions.Fraction)."""
    cols = sorted({c for row, _ in equations for c in row})
    col_pos = {c: j for j, c in enumerate(cols)}
    mat = [[Fraction(0) for _ in range(len(cols) + 1)] for _ in range(len(equations))]
    for r_idx, (coeffs, rhs) in enumerate(equations):
        for c, val in coeffs.items():
            mat[r_idx][col_pos[c]] = val
        mat[r_idx][-1] = rhs

    pivot_row = 0
    for j in range(len(cols)):
        found = None
        for r_idx in range(pivot_row, len(mat)):
            if mat[r_idx][j] != 0:
                found = r_idx
                break
        if found is None:
            continue
        mat[pivot_row], mat[found] = mat[found], mat[pivot_row]
        piv = mat[pivot_row][j]
        mat[pivot_row] = [v / piv for v in mat[pivot_row]]
        for r_idx in range(len(mat)):
            if r_idx != pivot_row and mat[r_idx][j] != 0:
                factor = mat[r_idx][j]
                mat[r_idx] = [
                    mat[r_idx][k] - factor * mat[pivot_row][k] for k in range(len(cols) + 1)
                ]
        pivot_row += 1

    reduced: list[tuple[dict[int, Fraction], Fraction]] = []
    for row in mat:
        coeffs = {cols[j]: row[j] for j in range(len(cols)) if row[j] != 0}
        if coeffs:
            reduced.append((coeffs, row[-1]))
        else:
            assert row[-1] == 0, "Inconsistent linear system in attacker!"
    return reduced


def _find_leaks_exact_rational(
    specs: list[dict[str, int]],
    published: pd.DataFrame,
    *,
    k: int = 11,
) -> list[str]:
    """Attack one stratum using exact Q-RREF, denominator intersection, and slack bounds."""
    if (published["race"] == "ALL_SUPPRESSED").any():
        return []
    n_rows = len(specs)
    atom_idx = {(i, a): i * len(ATOMS) + j for i in range(n_rows) for j, a in enumerate(ATOMS)}
    eqs: list[tuple[dict[int, Fraction], Fraction]] = []

    # 1. Exact within-row identity: returned == dated + undated
    for i in range(n_rows):
        coeffs: dict[int, Fraction] = {}
        for a in LIN_DEFS["ret"]:
            coeffs[atom_idx[(i, a)]] = Fraction(1)
        for a in LIN_DEFS["dated"]:
            coeffs[atom_idx[(i, a)]] = coeffs.get(atom_idx[(i, a)], Fraction(0)) - Fraction(1)
        coeffs[atom_idx[(i, "undated")]] = Fraction(-1)
        eqs.append((coeffs, Fraction(0)))

    # 2. County marginal totals (from unsuppressed nc_mail_arrival_county_agg.parquet)
    for a in ATOMS:
        eqs.append(
            (
                {atom_idx[(i, a)]: Fraction(1) for i in range(n_rows)},
                Fraction(sum(s[a] for s in specs)),
            )
        )

    # 3. Direct published cells and denominator-recovered arrival shares / rates
    by_race = published.set_index("race")
    row_vis_shares: dict[int, list[tuple[str, float]]] = {}
    lo: dict[tuple[int, str], int] = {}
    hi: dict[tuple[int, str], int] = {}
    for name, atoms in TARGET_EXPRS.items():
        tot = sum(_eval_expr(s, atoms) for s in specs)
        for i in range(n_rows):
            lo[(i, name)] = 0
            hi[(i, name)] = tot

    def _tighten(i: int, name: str, l_val: int, h_val: int) -> None:
        lo[(i, name)] = max(lo[(i, name)], l_val)
        hi[(i, name)] = min(hi[(i, name)], h_val)
        truth = _eval_expr(specs[i], TARGET_EXPRS[name])
        assert lo[(i, name)] <= truth <= hi[(i, name)], f"Attacker bound bug {i} {name}"

    for i in range(n_rows):
        row = by_race.loc[f"R{i}"].dropna()
        vis_shares = [(name, float(row[col])) for name, col in PUB_SHARE_COLS.items() if col in row]
        row_vis_shares[i] = vis_shares
        for name, col in PUB_COUNT_COLS.items():
            if col in row:
                val = int(row[col])
                eqs.append(({atom_idx[(i, a)]: Fraction(1) for a in LIN_DEFS[name]}, Fraction(val)))
                _tighten(i, name, val, val)
        if "ballots_returned" in row:
            ret_val = int(row["ballots_returned"])
            for name, col in PUB_RATE_COLS.items():
                if col in row:
                    val = round(float(row[col]) * ret_val)
                    eqs.append(
                        ({atom_idx[(i, a)]: Fraction(1) for a in LIN_DEFS[name]}, Fraction(val))
                    )
                    _tighten(i, name, val, val)
            if vis_shares:
                if ret_val == 0:
                    _tighten(i, "dated", 0, 0)
                    eqs.append(
                        ({atom_idx[(i, a)]: Fraction(1) for a in LIN_DEFS["dated"]}, Fraction(0))
                    )
                else:
                    valid_d = [
                        d
                        for d in range(1, ret_val + 1)
                        if all(round(round(s * d) / d, 6) == round(s, 6) for _, s in vis_shares)
                    ]
                    assert valid_d, f"No valid denominator for row {i}"
                    _tighten(i, "dated", min(valid_d), max(valid_d))
                    if len(valid_d) == 1:
                        eqs.append(
                            (
                                {atom_idx[(i, a)]: Fraction(1) for a in LIN_DEFS["dated"]},
                                Fraction(valid_d[0]),
                            )
                        )
                    for name, s in vis_shares:
                        vals = {round(s * d) for d in valid_d}
                        _tighten(i, name, min(vals), max(vals))
                        if len(vals) == 1:
                            only = next(iter(vals))
                            eqs.append(
                                (
                                    {atom_idx[(i, a)]: Fraction(1) for a in LIN_DEFS[name]},
                                    Fraction(only),
                                )
                            )

    # 4. Exact Gaussian elimination over Q + implied non-negative sum == 0 pinning
    rref = _rref_fraction(eqs)
    pinned: dict[int, int] = {}
    for coeffs, rhs in rref:
        if len(coeffs) == 1:
            col_i, coef = next(iter(coeffs.items()))
            val = rhs / coef
            if val.denominator == 1:
                pinned[col_i] = int(val)
        elif rhs == 0 and all(v > 0 for v in coeffs.values()):
            for col_i in coeffs:
                pinned[col_i] = 0

    for i in range(n_rows):
        for name, atoms in TARGET_EXPRS.items():
            idxs = [atom_idx[(i, a)] for a in atoms]
            if all(idx in pinned for idx in idxs):
                exact = sum(pinned[idx] for idx in idxs)
                _tighten(i, name, exact, exact)

    # 5. Iterative non-negative interval propagation across all pairwise cutoffs & margins
    triples = [
        ("sent", "ret", "unret"),
        ("ret", "acc", "rej"),
        ("acc", "cured", "acc_uncured"),
        ("rej", "late", "not_late"),
        ("rej", "swe", "not_swe"),
        ("not_late", "swe", "oth"),
        ("not_swe", "late", "oth"),
        ("ret", "dated", "undated"),
        ("dated", "by_t7", "after_t7"),
        ("after_t7", "gap_t7_t3", "after_t3"),
        ("after_t3", "gap_t3_t1", "after_t1"),
        ("after_t1", "gap_t1_t0", "post"),
        ("by_t3", "by_t7", "gap_t7_t3"),
        ("by_t1", "by_t7", "gap_t7_t1"),
        ("by_t1", "by_t3", "gap_t3_t1"),
        ("by_t0", "by_t7", "gap_t7_t0"),
        ("by_t0", "by_t3", "gap_t3_t0"),
        ("by_t0", "by_t1", "gap_t1_t0"),
        ("gap_t7_t0", "gap_t7_t3", "gap_t3_t0"),
        ("gap_t7_t1", "gap_t7_t3", "gap_t3_t1"),
        ("gap_t3_t0", "gap_t3_t1", "gap_t1_t0"),
    ]
    prev = None
    while prev != (prev := (sum(lo.values()), sum(hi.values()))):
        for i in range(n_rows):
            if lo[(i, "dated")] == hi[(i, "dated")] and row_vis_shares.get(i):
                d_exact = lo[(i, "dated")]
                for name, s in row_vis_shares[i]:
                    part = round(s * d_exact)
                    _tighten(i, name, part, part)
            for w, p, q in triples:
                _tighten(i, w, lo[(i, p)] + lo[(i, q)], hi[(i, p)] + hi[(i, q)])
                _tighten(i, p, lo[(i, w)] - hi[(i, q)], hi[(i, w)] - lo[(i, q)])
                _tighten(i, q, lo[(i, w)] - hi[(i, p)], hi[(i, w)] - lo[(i, p)])
        for name, atoms in TARGET_EXPRS.items():
            tot = sum(_eval_expr(s, atoms) for s in specs)
            for i in range(n_rows):
                ol = sum(lo[(j, name)] for j in range(n_rows) if j != i)
                oh = sum(hi[(j, name)] for j in range(n_rows) if j != i)
                _tighten(i, name, tot - oh, tot - ol)

    leaks: list[str] = []
    for name, atoms in TARGET_EXPRS.items():
        for i in range(n_rows):
            if lo[(i, name)] >= 1 and hi[(i, name)] <= k - 1:
                leaks.append(f"exact_bound:{name}:R{i}:[{lo[(i, name)]},{hi[(i, name)]}]")
        # Also detect non-negative residual slack < k across hidden positive rows.
        # Full-column masking of a sub-count (len(unsure) == n_rows) only exposes the public
        # county marginal, whereas row totals (sent/ret/unret) must collapse to ALL_SUPPRESSED.
        unsure = [i for i in range(n_rows) if lo[(i, name)] < hi[(i, name)]]
        if 0 < len(unsure) <= n_rows and (len(unsure) < n_rows or name in ("sent", "ret", "unret")):
            pos = [_eval_expr(specs[i], atoms) for i in unsure if _eval_expr(specs[i], atoms) > 0]
            if pos and (sum(pos) - (len(pos) - 1)) <= k - 1:
                leaks.append(f"residual_slack:{name}:rows={unsure}:vals={pos}")
    # De-nested RREF scan: detect exact linear sums of hidden cells pinned in [1, k - 1].
    for coeffs, rhs in rref:
        if len(coeffs) <= 1 or rhs <= 0 or rhs > k - 1:
            continue
        if all(v == 1 for v in coeffs.values()) and rhs.denominator == 1:
            atom_list = [ATOMS[c % len(ATOMS)] for c in coeffs]
            row_list = {c // len(ATOMS) for c in coeffs}
            if len(row_list) == 1 and len(set(atom_list)) == len(atom_list):
                leaks.append(f"rref_sum_1_10:rows={sorted(row_list)}:rhs={int(rhs)}")
    return leaks


def test_published_nc_schemas_are_single_snapshot_per_election() -> None:
    """Confirm no snapshot_date / arrival_date / daily axis exists in published NC schemas."""
    forbidden = {"snapshot_date", "arrival_date", "daily_date", "report_date"}
    for schema, spec in (
        (nc_mod.NC_MAIL_ARRIVAL_COUNTY_SCHEMA, nc_mod.NC_MAIL_COUNTY_SPEC),
        (nc_mod.NC_MAIL_ARRIVAL_COUNTY_RACE_K11_SCHEMA, nc_mod.NC_MAIL_COUNTY_RACE_SPEC),
    ):
        cols = {f.name for f in schema}
        assert not (cols & forbidden), (spec.table_name, cols & forbidden)
        assert "Year" in spec.primary_key
        assert not (set(spec.primary_key) & forbidden)


def test_suppress_nc_mail_race_k11_rejects_duplicate_multi_snapshot_rows() -> None:
    """Concatenating two cumulative snapshots for the same election year must fail closed."""
    snap_t1 = _to_raw_df(
        [(2026, "37001", "domestic_mail", [_make_race_spec(sent=100, ret=50, d_t7=50)])]
    )
    snap_t2 = _to_raw_df(
        [(2026, "37001", "domestic_mail", [_make_race_spec(sent=100, ret=53, d_t7=53)])]
    )
    snap_t1["snapshot_date"] = "2026-10-25"
    snap_t2["snapshot_date"] = "2026-10-26"
    combined = pd.concat([snap_t1, snap_t2], ignore_index=True)
    with pytest.raises(ValueError, match="Duplicate"):
        suppress_nc_mail_race_k11(combined)


@pytest.mark.parametrize("dup_race", ["white", "WHITE ", " White\t"])
def test_suppress_nc_mail_race_k11_rejects_case_whitespace_duplicate_pk(dup_race: str) -> None:
    """Case-insensitive and whitespace-padded PK collisions must fail closed."""
    df = _to_raw_df(
        [
            (
                2026,
                "37001",
                "domestic_mail",
                [
                    _make_race_spec(sent=100, ret=50, d_t7=50),
                    _make_race_spec(sent=100, ret=53, d_t7=53),
                ],
            )
        ]
    )
    df.loc[0, "race"] = "WHITE"
    df.loc[1, "race"] = dup_race
    with pytest.raises(ValueError, match="Duplicate"):
        suppress_nc_mail_race_k11(df)


def test_attacker_negative_control_detects_planted_leaks() -> None:
    """Prove the independent Q-RREF attacker catches delta=3, n_suppressed=1, and slack<11."""
    # Case A: n_suppressed == 1 on gap_t7_t3 (delta = 3)
    specs_a = [
        _make_race_spec(sent=150, ret=100, d_t7=50, d_t3=3, d_t1=20, d_t0=27),
        _make_race_spec(sent=150, ret=100, d_t7=50, d_t3=20, d_t1=20, d_t0=10),
    ]
    raw_a = _to_raw_df([(2024, "37001", "domestic_mail", specs_a)])
    assert _find_leaks_exact_rational(specs_a, raw_a)

    # Case B: n_suppressed == 2 with residual slack (5 + 6) - 1 = 10 < 11
    specs_b = [
        _make_race_spec(sent=150, ret=100, d_t7=50, d_t3=5, d_t1=20, d_t0=25),
        _make_race_spec(sent=150, ret=100, d_t7=50, d_t3=6, d_t1=20, d_t0=24),
        _make_race_spec(sent=150, ret=100, d_t7=50, d_t3=30, d_t1=10, d_t0=10),
    ]
    raw_b = _to_raw_df([(2024, "37003", "domestic_mail", specs_b)]).astype(object)
    for col in ("share_arrived_by_t3", "share_arrived_by_t1", "share_arrived_by_t0"):
        raw_b.loc[0, col] = pd.NA
        raw_b.loc[1, col] = pd.NA
    leaks_b = _find_leaks_exact_rational(specs_b, raw_b)
    assert any("residual_slack:gap_t7_t3" in lk for lk in leaks_b)


def test_adversarial_pairwise_cutoffs_and_daily_vs_cumulative_zero_leaks() -> None:
    """Zero leaks across planted pairwise (t_i, t_j) diffs, slack edges, and multi-year data."""
    strata: list[tuple[int, str, str, list[dict[str, int]]]] = [
        # Pairwise delta=4 on t7->t3 across two races + healthy third
        (
            2024,
            "37001",
            "domestic_mail",
            [
                _make_race_spec(sent=150, ret=100, d_t7=50, d_t3=4, d_t1=16, d_t0=30),
                _make_race_spec(sent=150, ret=100, d_t7=50, d_t3=4, d_t1=16, d_t0=30),
                _make_race_spec(sent=200, ret=120, d_t7=50, d_t3=30, d_t1=20, d_t0=20),
            ],
        ),
        # Non-adjacent gap_t7_t1 with intermediate d_t3=0 and d_t1=4
        (
            2024,
            "37003",
            "domestic_mail",
            [
                _make_race_spec(sent=150, ret=100, d_t7=50, d_t3=0, d_t1=4, d_t0=46),
                _make_race_spec(sent=150, ret=100, d_t7=50, d_t3=0, d_t1=4, d_t0=46),
                _make_race_spec(sent=200, ret=120, d_t7=50, d_t3=0, d_t1=30, d_t0=40),
            ],
        ),
        # Tight slack boundary: 5 + 6 = 11 (slack 10 < 11)
        (
            2024,
            "37005",
            "domestic_mail",
            [
                _make_race_spec(sent=150, ret=100, d_t7=50, d_t3=5, d_t1=25, d_t0=20),
                _make_race_spec(sent=150, ret=100, d_t7=50, d_t3=6, d_t1=24, d_t0=20),
                _make_race_spec(sent=200, ret=120, d_t7=50, d_t3=30, d_t1=20, d_t0=20),
            ],
        ),
        # UOCAVA post_eday > rej_postal_late with small gap_t1_t0 and undated=2
        (
            2026,
            "37007",
            "uocava_mail",
            [
                _make_race_spec(
                    sent=150, ret=100, late=0, d_t7=20, d_t3=20, d_t1=20, d_t0=3, post=35
                ),
                _make_race_spec(
                    sent=150, ret=100, late=0, d_t7=20, d_t3=20, d_t1=20, d_t0=20, post=20
                ),
                _make_race_spec(
                    sent=200, ret=120, late=0, d_t7=30, d_t3=30, d_t1=20, d_t0=20, post=20
                ),
            ],
        ),
        # Same county across disjoint election years 2024 and 2026 (diff=3 across elections ok)
        (
            2026,
            "37001",
            "domestic_mail",
            [
                _make_race_spec(sent=153, ret=103, d_t7=53, d_t3=20, d_t1=15, d_t0=15),
                _make_race_spec(sent=203, ret=123, d_t7=53, d_t3=30, d_t1=20, d_t0=20),
            ],
        ),
    ]
    raw = _to_raw_df(strata)
    sup = suppress_nc_mail_race_k11(raw)
    for year, fips, chan, specs in strata:
        sub = sup[
            (sup["Year"] == year)
            & (sup["county_fips_2022"] == fips)
            & (sup["mail_channel"] == chan)
        ]
        leaks = _find_leaks_exact_rational(specs, sub)
        assert not leaks, f"Leak in ({year}, {fips}, {chan}): {leaks}"


def test_seeded_300_strata_exact_rational_attacker_zero_leaks() -> None:
    """Fuzz 300 adversarial multi-race strata across 2024/2026 with exact Q-RREF attacker."""
    rng = random.Random(20261229)
    strata: list[tuple[int, str, str, list[dict[str, int]]]] = []
    for idx in range(300):
        year = 2024 if idx % 2 == 0 else 2026
        fips = f"37{idx:03d}"
        chan = "uocava_mail" if idx % 3 == 0 else "domestic_mail"
        specs: list[dict[str, int]] = []
        for _ in range(rng.randint(1, 5)):
            sent = rng.choice([0, rng.randint(1, 12), rng.randint(13, 80), rng.randint(81, 250)])
            ret = (
                0
                if sent == 0
                else rng.choice([0, sent, max(0, sent - rng.randint(1, 11)), rng.randint(0, sent)])
            )
            late = (
                0
                if ret == 0
                else rng.choice([0, rng.randint(0, min(ret, 14)), rng.randint(0, ret)])
            )
            rem = ret - late
            swe = (
                0
                if rem == 0
                else rng.choice([0, rng.randint(0, min(rem, 14)), rng.randint(0, rem)])
            )
            rem -= swe
            oth = 0 if rem == 0 else rng.choice([0, 0, rng.randint(0, min(rem, 12))])
            acc = rem - oth
            cured = (
                0
                if acc == 0
                else rng.choice([0, acc, rng.randint(0, min(acc, 12)), rng.randint(0, acc)])
            )
            und = (
                0
                if ret == 0
                else rng.choice([0, 0, min(ret, rng.randint(1, 12)), rng.randint(0, ret)])
            )
            left = ret - und
            cuts = []
            for _ in range(4):
                take = (
                    0
                    if left == 0
                    else rng.choice([0, left, min(left, rng.randint(1, 11)), rng.randint(0, left)])
                )
                cuts.append(take)
                left -= take
            specs.append(
                _make_race_spec(
                    sent=sent,
                    ret=ret,
                    cured=cured,
                    late=late,
                    swe=swe,
                    oth=oth,
                    d_t7=cuts[0],
                    d_t3=cuts[1],
                    d_t1=cuts[2],
                    d_t0=cuts[3],
                    post=left,
                )
            )
        strata.append((year, fips, chan, specs))

    sup = suppress_nc_mail_race_k11(_to_raw_df(strata))
    all_leaks = []
    for year, fips, chan, specs in strata:
        sub = sup[
            (sup["Year"] == year)
            & (sup["county_fips_2022"] == fips)
            & (sup["mail_channel"] == chan)
        ]
        found = _find_leaks_exact_rational(specs, sub)
        if found:
            all_leaks.append(((year, fips, chan), found[:3]))
    assert not all_leaks, f"Exact rational attacker found leaks: {all_leaks[:5]}"
