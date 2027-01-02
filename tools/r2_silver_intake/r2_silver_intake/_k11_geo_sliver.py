"""Exact-rational cross-table geographic-sliver incidence disclosure auditor.

Pure Python stdlib using ``fractions.Fraction`` (zero float drift, zero I/O). Checks published
geography totals ``b = A x`` over shared atomic slivers (County + CD-119 + CD-120 + ZCTA) via
exact RREF Gaussian elimination over ``[A | I_m]`` (recovering ``A^T y = e_i``) plus conservative
non-negative bound propagation. Entrypoints: ``audit_cross_table_geo_slivers``,
``format_sliver_witness``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from fractions import Fraction
import math

DEFAULT_K11_THRESHOLD = 11
DEFAULT_MAX_GEOS = 512
DEFAULT_MAX_SLIVERS = 1_024
DEFAULT_MAX_DERIVED_ROWS = 256
DEFAULT_MAX_PROP_ITERS = 64

__all__ = [
    "DEFAULT_K11_THRESHOLD",
    "GeoSliverAuditResult",
    "GeoSliverWitness",
    "audit_cross_table_geo_slivers",
    "format_sliver_witness",
]

EqRow = tuple[dict[int, Fraction], Fraction, dict[int, Fraction]]


@dataclass(frozen=True)
class GeoSliverWitness:
    """Exact rational witness certificate proving a sliver disclosure or inconsistency."""

    sliver_id: str
    kind: str
    reconstructed_count: Fraction | None
    lower_bound: int
    upper_bound: int | None
    weights: dict[str, Fraction]
    union_sliver_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class GeoSliverAuditResult:
    """Result of an exact-rational cross-table geographic-sliver audit."""

    ok: bool
    reason: str
    k_min: int
    geos_checked: int
    slivers_checked: int
    witnesses: tuple[GeoSliverWitness, ...]
    detail: dict[str, int]


def _to_frac(value: object, name: str) -> Fraction:
    if isinstance(value, bool) or not isinstance(value, (int, Fraction)):
        raise ValueError(f"{name} must be a strict int or Fraction, got {value!r}")
    return value if isinstance(value, Fraction) else Fraction(value)


def _inconsistent(k: int, n_g: int, n_s: int, w: GeoSliverWitness) -> GeoSliverAuditResult:
    return GeoSliverAuditResult(
        False, "geo_sliver_inconsistent_totals", k, n_g, n_s, (w,), {"witness_count": 1}
    )


def _rref_augmented(
    matrix: list[list[Fraction]], n_cols: int
) -> tuple[list[list[Fraction]], list[list[Fraction]]]:
    """Compute exact Fraction RREF of ``[A | I_m]``, returning ``(R_A, Q)`` with ``Q A = R_A``."""
    m = len(matrix)
    aug = [
        [matrix[r][c] for c in range(n_cols)] + [Fraction(1 if c == r else 0) for c in range(m)]
        for r in range(m)
    ]
    total_cols, piv_r = n_cols + m, 0
    for col in range(n_cols):
        if piv_r >= m:
            break
        found = next((r for r in range(piv_r, m) if aug[r][col] != 0), -1)
        if found == -1:
            continue
        if found != piv_r:
            aug[piv_r], aug[found] = aug[found], aug[piv_r]
        piv = aug[piv_r][col]
        if piv != 1:
            aug[piv_r] = [val / piv for val in aug[piv_r]]
        prow = aug[piv_r]
        for r in range(m):
            if r != piv_r and aug[r][col] != 0:
                f = aug[r][col]
                aug[r] = [aug[r][c] - f * prow[c] for c in range(total_cols)]
        piv_r += 1
    return [row[:n_cols] for row in aug], [row[n_cols:] for row in aug]


def _dict_add(
    left: dict[int, Fraction], right: dict[int, Fraction], scale: Fraction
) -> dict[int, Fraction]:
    out = dict(left)
    for k, v in right.items():
        nv = out.get(k, Fraction(0)) + scale * v
        if nv == 0:
            out.pop(k, None)
        else:
            out[k] = nv
    return out


def format_sliver_witness(witness: GeoSliverWitness) -> str:
    """Format a witness certificate deterministically for failure messages."""
    terms = ", ".join(f"{gid}:{coef}" for gid, coef in sorted(witness.weights.items()))
    if witness.reconstructed_count is not None:
        return (
            f"sliver={witness.sliver_id} kind={witness.kind} "
            f"count={witness.reconstructed_count} y={{{terms}}}"
        )
    return (
        f"sliver={witness.sliver_id} kind={witness.kind} "
        f"bounds=[{witness.lower_bound},{witness.upper_bound}] y={{{terms}}}"
    )


def _derive_nonnegative_rows(eqs: list[EqRow], *, max_derived_rows: int) -> list[EqRow]:
    """Generate subset-difference and bounded sign-eliminated non-negative equations."""
    derived: list[EqRow] = []
    seen = {tuple(sorted(c.items())) for c, _, _ in eqs}

    def _add(c: dict[int, Fraction], rhs: Fraction, y: dict[int, Fraction]) -> None:
        if c and len(derived) < max_derived_rows:
            sig = tuple(sorted(c.items()))
            if sig not in seen:
                seen.add(sig)
                derived.append((c, rhs, y))

    nonneg = [(c, r, y) for c, r, y in eqs if c and all(v > 0 for v in c.values())]
    for ui, (cu, ru, yu) in enumerate(nonneg):
        for vi, (cv, rv, yv) in enumerate(nonneg):
            if (
                ui != vi
                and len(cv) < len(cu)
                and all(k in cu and cu[k] >= v for k, v in cv.items())
            ):
                dc = _dict_add(cu, cv, Fraction(-1))
                if dc and all(val > 0 for val in dc.values()):
                    _add(dc, ru - rv, _dict_add(yu, yv, Fraction(-1)))
            if len(derived) >= max_derived_rows:
                return derived

    for cp, rp, yp in [*eqs, *derived]:
        if len(derived) >= max_derived_rows:
            break
        negs = [k for k, v in cp.items() if v < 0]
        poss = [k for k, v in cp.items() if v > 0]
        if not negs or not poss:
            continue
        for cq, rq, yq in nonneg:
            if len(derived) >= max_derived_rows:
                break
            sn = [k for k in negs if k in cq]
            if sn:
                sc = max(-cp[k] / cq[k] for k in sn)
                cc = _dict_add(cp, cq, sc)
                if cc and all(val > 0 for val in cc.values()):
                    _add(cc, rp + sc * rq, _dict_add(yp, yq, sc))
            sp = [k for k in poss if k in cq]
            if sp:
                scn = max(cp[k] / cq[k] for k in sp)
                cn = _dict_add({k: -v for k, v in cp.items()}, cq, scn)
                if cn and all(val > 0 for val in cn.values()):
                    _add(cn, -rp + scn * rq, _dict_add({k: -v for k, v in yp.items()}, yq, scn))
    return derived


def audit_cross_table_geo_slivers(
    published_totals: Mapping[str, int | Fraction],
    incidence: Mapping[str, Mapping[str, int | Fraction]],
    *,
    k_min: int = DEFAULT_K11_THRESHOLD,
    max_geos: int = DEFAULT_MAX_GEOS,
    max_slivers: int = DEFAULT_MAX_SLIVERS,
    max_derived_rows: int = DEFAULT_MAX_DERIVED_ROWS,
    max_prop_iters: int = DEFAULT_MAX_PROP_ITERS,
) -> GeoSliverAuditResult:
    """Audit published geographic totals for exposed atomic slivers via exact Fraction algebra."""
    if isinstance(k_min, bool) or not isinstance(k_min, int) or k_min < DEFAULT_K11_THRESHOLD:
        raise ValueError(f"k_min must be an integer >= {DEFAULT_K11_THRESHOLD}, got {k_min!r}")
    geo_ids = sorted(published_totals)
    if len(geo_ids) > max_geos:
        return GeoSliverAuditResult(
            False, "geo_sliver_limit_exceeded", k_min, len(geo_ids), 0, (), {"geos": len(geo_ids)}
        )
    if set(incidence) != set(geo_ids):
        missing, extra = (
            sorted(set(geo_ids) - set(incidence)),
            sorted(set(incidence) - set(geo_ids)),
        )
        raise ValueError(
            f"incidence keys mismatch published_totals: missing={missing}, extra={extra}"
        )

    b_vec: list[Fraction] = []
    clean_inc: dict[str, dict[str, Fraction]] = {}
    sliver_set: set[str] = set()
    for gid in geo_ids:
        bv = _to_frac(published_totals[gid], f"published_totals[{gid!r}]")
        if bv < 0:
            raise ValueError(f"published_totals[{gid!r}] must be >= 0, got {bv}")
        b_vec.append(bv)
        rmap: dict[str, Fraction] = {}
        for sid, raw_w in incidence[gid].items():
            w = _to_frac(raw_w, f"incidence[{gid!r}][{sid!r}]")
            if w < 0:
                raise ValueError(f"incidence[{gid!r}][{sid!r}] must be >= 0, got {w}")
            if w != 0:
                rmap[sid] = w
                sliver_set.add(sid)
        clean_inc[gid] = rmap

    sliver_ids = sorted(sliver_set)
    n_g, n_s = len(geo_ids), len(sliver_ids)
    if n_s > max_slivers:
        return GeoSliverAuditResult(
            False, "geo_sliver_limit_exceeded", k_min, n_g, n_s, (), {"slivers": n_s}
        )
    if not n_g or not n_s:
        return GeoSliverAuditResult(True, "", k_min, n_g, n_s, (), {"witness_count": 0})

    s_idx = {sid: j for j, sid in enumerate(sliver_ids)}
    a_mat = [[clean_inc[gid].get(sid, Fraction(0)) for sid in sliver_ids] for gid in geo_ids]
    r_a, q_mat = _rref_augmented(a_mat, n_s)
    sparse_w = lambda yv: {geo_ids[i]: v for i, v in enumerate(yv) if v != 0}  # noqa: E731

    exact: dict[str, GeoSliverWitness] = {}
    unions: list[GeoSliverWitness] = []
    eqs: list[EqRow] = [
        ({s_idx[sid]: w for sid, w in clean_inc[gid].items()}, b_vec[gi], {gi: Fraction(1)})
        for gi, gid in enumerate(geo_ids)
        if clean_inc[gid]
    ]

    for ri, r_row in enumerate(r_a):
        yv = q_mat[ri]
        rhs = sum((yv[i] * b_vec[i] for i in range(n_g)), Fraction(0))
        nz = [(j, v) for j, v in enumerate(r_row) if v != 0]
        if not nz:
            if rhs != 0:
                return _inconsistent(
                    k_min,
                    n_g,
                    n_s,
                    GeoSliverWitness("*inconsistent*", "inconsistent", rhs, 0, None, sparse_w(yv)),
                )
            continue
        eqs.append((dict(nz), rhs, {i: v for i, v in enumerate(yv) if v != 0}))
        if len(nz) == 1:
            j, coef = nz[0]
            sid, c_val, sy = sliver_ids[j], rhs / coef, [v / coef for v in yv]
            if c_val < 0 or c_val.denominator != 1:
                return _inconsistent(
                    k_min,
                    n_g,
                    n_s,
                    GeoSliverWitness(sid, "inconsistent", c_val, 0, None, sparse_w(sy)),
                )
            ci = int(c_val)
            if 0 < ci < k_min:
                exact[sid] = GeoSliverWitness(sid, "exact_rowspace", c_val, ci, ci, sparse_w(sy))
        elif all(v > 0 for _, v in nz):
            u_sids = tuple(sliver_ids[j] for j, _ in nz)
            if rhs < 0:
                return _inconsistent(
                    k_min,
                    n_g,
                    n_s,
                    GeoSliverWitness(u_sids[0], "inconsistent", rhs, 0, None, sparse_w(yv), u_sids),
                )
            if 0 < rhs < k_min:
                unions.append(
                    GeoSliverWitness(
                        u_sids[0],
                        "positive_union",
                        rhs,
                        0,
                        math.floor(min(rhs / v for _, v in nz)),
                        sparse_w(yv),
                        u_sids,
                    )
                )

    all_eqs = [*eqs, *_derive_nonnegative_rows(eqs, max_derived_rows=max_derived_rows)]
    lowers, uppers = [0] * n_s, [None] * n_s
    upper_y: list[dict[int, Fraction] | None] = [None] * n_s
    y_to_dict = lambda yd: {geo_ids[gi]: v for gi, v in yd.items()}  # noqa: E731

    for coeffs, rhs, yd in all_eqs:
        if all(v > 0 for v in coeffs.values()):
            if rhs < 0:
                return _inconsistent(
                    k_min,
                    n_g,
                    n_s,
                    GeoSliverWitness(
                        sliver_ids[min(coeffs)], "inconsistent", rhs, 0, None, y_to_dict(yd)
                    ),
                )
            for j, coef in coeffs.items():
                ub = math.floor(rhs / coef)
                if uppers[j] is None or ub < uppers[j]:
                    uppers[j], upper_y[j] = ub, yd

    for _ in range(max_prop_iters):
        changed = False
        for coeffs, rhs, yd in all_eqs:
            for j, aj in coeffs.items():
                lo_r, hi_r, lo_ok, hi_ok = Fraction(0), Fraction(0), True, True
                for t, at in coeffs.items():
                    if t == j:
                        continue
                    lt, ut = lowers[t], uppers[t]
                    if at > 0:
                        lo_r += at * lt
                        hi_ok, hi_r = (False, hi_r) if ut is None else (hi_ok, hi_r + at * ut)
                    else:
                        hi_r += at * lt
                        lo_ok, lo_r = (False, lo_r) if ut is None else (lo_ok, lo_r + at * ut)
                if aj > 0:
                    cu = math.floor((rhs - lo_r) / aj) if lo_ok else None
                    cl = math.ceil((rhs - hi_r) / aj) if hi_ok else None
                else:
                    cu = math.floor((rhs - hi_r) / aj) if hi_ok else None
                    cl = math.ceil((rhs - lo_r) / aj) if lo_ok else None
                if cu is not None and (uppers[j] is None or cu < uppers[j]):
                    uppers[j], upper_y[j], changed = cu, yd, True
                if cl is not None and cl > lowers[j]:
                    lowers[j], changed = cl, True
                if uppers[j] is not None and lowers[j] > uppers[j]:
                    return _inconsistent(
                        k_min,
                        n_g,
                        n_s,
                        GeoSliverWitness(
                            sliver_ids[j], "inconsistent", None, lowers[j], uppers[j], y_to_dict(yd)
                        ),
                    )
        if not changed:
            break

    bounds = [
        GeoSliverWitness(
            sid,
            "nonnegative_bound",
            Fraction(uppers[j]) if lowers[j] == uppers[j] else None,
            lowers[j],
            uppers[j],
            y_to_dict(upper_y[j] or {}),
        )
        for j, sid in enumerate(sliver_ids)
        if sid not in exact and uppers[j] is not None and 0 < uppers[j] < k_min
    ]
    covered = set(exact) | {w.sliver_id for w in bounds}
    rem_unions = [w for w in unions if not all(s in covered for s in w.union_sliver_ids)]
    witnesses = (*sorted(exact.values(), key=lambda w: w.sliver_id), *bounds, *rem_unions)
    if not witnesses:
        return GeoSliverAuditResult(True, "", k_min, n_g, n_s, (), {"witness_count": 0})
    reason_map = {
        "exact_rowspace": "geo_sliver_exact_disclosure",
        "nonnegative_bound": "geo_sliver_bounded_disclosure",
    }
    return GeoSliverAuditResult(
        False,
        reason_map.get(witnesses[0].kind, "geo_sliver_union_disclosure"),
        k_min,
        n_g,
        n_s,
        witnesses,
        {
            "witness_count": len(witnesses),
            "exact_witnesses": len(exact),
            "bound_witnesses": len(bounds),
            "union_witnesses": len(rem_unions),
        },
    )
