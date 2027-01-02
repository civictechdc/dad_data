"""Exact-rational cross-table geographic-sliver incidence disclosure auditor.

Pure Python stdlib using ``fractions.Fraction`` (zero float drift, zero I/O). Splits into
connected sliver components, checks exact RREF Gaussian elimination over ``[A | I_m]``
(recovering ``A^T y = e_i``), and runs conservative non-negative bound propagation with
verified dual certificates. Entrypoints: ``audit_cross_table_geo_slivers``,
``format_sliver_witness``.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from fractions import Fraction
import math

DEFAULT_K11_THRESHOLD = 11
DEFAULT_MAX_GEOS = 512
DEFAULT_MAX_COMPONENT_GEOS = 64
DEFAULT_MAX_SLIVERS = 1_024
DEFAULT_MAX_DERIVED_ROWS = 256
DEFAULT_MAX_PROP_ITERS = 64
DEFAULT_MAX_FRACTION_BITS = 4_096

__all__ = [
    "DEFAULT_K11_THRESHOLD",
    "GeoSliverAuditResult",
    "GeoSliverWitness",
    "audit_cross_table_geo_slivers",
    "format_sliver_witness",
]

EqRow = tuple[dict[int, Fraction], Fraction, dict[int, Fraction]]


class _PrecisionLimitError(Exception):
    """Raised when exact Fraction numerator or denominator exceeds safe bit budget."""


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


def _check_bits(val: Fraction, max_bits: int) -> Fraction:
    if val.numerator.bit_length() > max_bits or val.denominator.bit_length() > max_bits:
        raise _PrecisionLimitError()
    return val


def _inconsistent(k: int, n_g: int, n_s: int, w: GeoSliverWitness) -> GeoSliverAuditResult:
    return GeoSliverAuditResult(
        False, "geo_sliver_inconsistent_totals", k, n_g, n_s, (w,), {"witness_count": 1}
    )


def _dict_add(
    left: dict[int, Fraction], right: dict[int, Fraction], scale: Fraction, max_bits: int
) -> dict[int, Fraction]:
    out = dict(left)
    for k, v in right.items():
        nv = _check_bits(out.get(k, Fraction(0)) + scale * v, max_bits)
        if nv == 0:
            out.pop(k, None)
        else:
            out[k] = nv
    return out


def _verify_upper_dual(
    y_dict: dict[int, Fraction],
    target_j: int,
    expected_ub: int,
    inc_rows: list[dict[int, Fraction]],
    b_vec: list[Fraction],
    n_s: int,
    max_bits: int,
) -> bool:
    """Return True iff ``A^T y >= e_{target_j}``, ``A^T y >= 0``, and ``floor(y^T b) == ub``."""
    if not y_dict:
        return False
    w = [Fraction(0)] * n_s
    for gi, coef in y_dict.items():
        for j, a_ij in inc_rows[gi].items():
            w[j] = _check_bits(w[j] + coef * a_ij, max_bits)
    if w[target_j] < 1 or any(val < 0 for val in w):
        return False
    yb = sum((coef * b_vec[gi] for gi, coef in y_dict.items()), Fraction(0))
    return _check_bits(yb, max_bits) >= 0 and math.floor(yb) == expected_ub


def _rref_augmented(
    matrix: list[list[Fraction]], n_cols: int, max_bits: int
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
            aug[piv_r] = [_check_bits(val / piv, max_bits) for val in aug[piv_r]]
        prow = aug[piv_r]
        for r in range(m):
            if r != piv_r and aug[r][col] != 0:
                f = aug[r][col]
                aug[r] = [_check_bits(aug[r][c] - f * prow[c], max_bits) for c in range(total_cols)]
        piv_r += 1
    return [row[:n_cols] for row in aug], [row[n_cols:] for row in aug]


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


def _derive_nonnegative_rows(
    eqs: list[EqRow], *, max_derived_rows: int, max_bits: int
) -> list[EqRow]:
    """Generate subset-difference and bounded sign-eliminated non-negative equations."""
    derived: list[EqRow] = []
    seen = {tuple(sorted(c.items())) for c, _, _ in eqs}

    def _add(c: dict[int, Fraction], rhs: Fraction, y: dict[int, Fraction]) -> None:
        if c and len(derived) < max_derived_rows:
            sig = tuple(sorted(c.items()))
            if sig not in seen:
                seen.add(sig)
                derived.append((c, _check_bits(rhs, max_bits), y))

    nonneg = [(c, r, y) for c, r, y in eqs if c and all(v > 0 for v in c.values())]
    for ui, (cu, ru, yu) in enumerate(nonneg):
        for vi, (cv, rv, yv) in enumerate(nonneg):
            if (
                ui != vi
                and len(cv) < len(cu)
                and all(k in cu and cu[k] >= v for k, v in cv.items())
            ):
                dc = _dict_add(cu, cv, Fraction(-1), max_bits)
                if dc and all(val > 0 for val in dc.values()):
                    _add(dc, ru - rv, _dict_add(yu, yv, Fraction(-1), max_bits))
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
                sc = max(_check_bits(-cp[k] / cq[k], max_bits) for k in sn)
                cc = _dict_add(cp, cq, sc, max_bits)
                if cc and all(val > 0 for val in cc.values()):
                    _add(cc, rp + sc * rq, _dict_add(yp, yq, sc, max_bits))
            sp = [k for k in poss if k in cq]
            if sp:
                scn = max(_check_bits(cp[k] / cq[k], max_bits) for k in sp)
                neg_cp = {k: -v for k, v in cp.items()}
                cn = _dict_add(neg_cp, cq, scn, max_bits)
                if cn and all(val > 0 for val in cn.values()):
                    neg_yp = {k: -v for k, v in yp.items()}
                    _add(cn, -rp + scn * rq, _dict_add(neg_yp, yq, scn, max_bits))
    return derived


def _audit_component(
    geo_ids: list[str],
    sliver_ids: list[str],
    clean_inc: dict[str, dict[str, Fraction]],
    b_vec: list[Fraction],
    *,
    k_min: int,
    max_derived_rows: int,
    max_prop_iters: int,
    max_bits: int,
) -> tuple[GeoSliverWitness | None, list[GeoSliverWitness]]:
    """Audit one connected geo-sliver component; returns ``(inconsistent_witness, disclosures)``."""
    n_g, n_s = len(geo_ids), len(sliver_ids)
    s_idx = {sid: j for j, sid in enumerate(sliver_ids)}
    inc_rows = [{s_idx[sid]: w for sid, w in clean_inc[gid].items()} for gid in geo_ids]
    a_mat = [[clean_inc[gid].get(sid, Fraction(0)) for sid in sliver_ids] for gid in geo_ids]
    r_a, q_mat = _rref_augmented(a_mat, n_s, max_bits)
    sparse_w = lambda yv: {geo_ids[i]: v for i, v in enumerate(yv) if v != 0}  # noqa: E731
    y_to_dict = lambda yd: {geo_ids[gi]: v for gi, v in yd.items()}  # noqa: E731

    exact: dict[str, GeoSliverWitness] = {}
    unions: list[GeoSliverWitness] = []
    eqs: list[EqRow] = [(inc_rows[gi], b_vec[gi], {gi: Fraction(1)}) for gi in range(n_g)]

    for ri, r_row in enumerate(r_a):
        yv = q_mat[ri]
        rhs = _check_bits(sum((yv[i] * b_vec[i] for i in range(n_g)), Fraction(0)), max_bits)
        nz = [(j, v) for j, v in enumerate(r_row) if v != 0]
        if not nz:
            if rhs != 0:
                return GeoSliverWitness(
                    "*inconsistent*", "inconsistent", rhs, 0, None, sparse_w(yv)
                ), []
            continue
        eqs.append((dict(nz), rhs, {i: v for i, v in enumerate(yv) if v != 0}))
        if len(nz) == 1:
            j, coef = nz[0]
            sid, c_val = sliver_ids[j], _check_bits(rhs / coef, max_bits)
            sy = [_check_bits(v / coef, max_bits) for v in yv]
            if c_val < 0 or c_val.denominator != 1:
                return GeoSliverWitness(sid, "inconsistent", c_val, 0, None, sparse_w(sy)), []
            ci = int(c_val)
            if 0 < ci < k_min:
                exact[sid] = GeoSliverWitness(sid, "exact_rowspace", c_val, ci, ci, sparse_w(sy))
        elif all(v > 0 for _, v in nz):
            u_sids = tuple(sliver_ids[j] for j, _ in nz)
            if rhs < 0:
                return GeoSliverWitness(
                    u_sids[0], "inconsistent", rhs, 0, None, sparse_w(yv), u_sids
                ), []
            min_v = min(v for _, v in nz)
            union_upper = _check_bits(rhs / min_v, max_bits)
            if 0 < union_upper < k_min:
                unions.append(
                    GeoSliverWitness(
                        u_sids[0],
                        "positive_union",
                        union_upper,
                        0,
                        math.floor(union_upper),
                        sparse_w([_check_bits(v / min_v, max_bits) for v in yv]),
                        u_sids,
                    )
                )

    all_eqs = [
        *eqs,
        *_derive_nonnegative_rows(eqs, max_derived_rows=max_derived_rows, max_bits=max_bits),
    ]
    lowers: list[int] = [0] * n_s
    uppers: list[int | None] = [None] * n_s
    upper_dual: list[dict[int, Fraction] | None] = [None] * n_s
    lower_dual: list[dict[int, Fraction] | None] = [None] * n_s

    for coeffs, rhs, yd in all_eqs:
        if all(v > 0 for v in coeffs.values()):
            if rhs < 0:
                return (
                    GeoSliverWitness(
                        sliver_ids[min(coeffs)], "inconsistent", rhs, 0, None, y_to_dict(yd)
                    ),
                    [],
                )
            for j, coef in coeffs.items():
                ub = math.floor(_check_bits(rhs / coef, max_bits))
                if uppers[j] is None or ub < uppers[j]:
                    uppers[j] = ub
                    upper_dual[j] = {gi: _check_bits(v / coef, max_bits) for gi, v in yd.items()}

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
                        lo_r = _check_bits(lo_r + at * lt, max_bits)
                        hi_ok, hi_r = (
                            (False, hi_r)
                            if ut is None
                            else (hi_ok, _check_bits(hi_r + at * ut, max_bits))
                        )
                    else:
                        hi_r = _check_bits(hi_r + at * lt, max_bits)
                        lo_ok, lo_r = (
                            (False, lo_r)
                            if ut is None
                            else (lo_ok, _check_bits(lo_r + at * ut, max_bits))
                        )
                cu = (
                    math.floor(_check_bits((rhs - lo_r) / aj, max_bits))
                    if (aj > 0 and lo_ok)
                    else (
                        math.floor(_check_bits((rhs - hi_r) / aj, max_bits))
                        if (aj < 0 and hi_ok)
                        else None
                    )
                )
                cl = (
                    math.ceil(_check_bits((rhs - hi_r) / aj, max_bits))
                    if (aj > 0 and hi_ok)
                    else (
                        math.ceil(_check_bits((rhs - lo_r) / aj, max_bits))
                        if (aj < 0 and lo_ok)
                        else None
                    )
                )
                if cu is not None and (uppers[j] is None or cu < uppers[j]):
                    uppers[j], upper_dual[j], changed = cu, None, True
                    # Compose linear dual strictly when every active bound carries one.
                    comp_y: dict[int, Fraction] | None = {
                        gi: _check_bits(v / aj, max_bits) for gi, v in yd.items()
                    }
                    for t, at in coeffs.items():
                        if t == j or comp_y is None:
                            continue
                        use_lo = (aj > 0 and at > 0) or (aj < 0 and at < 0)
                        td = (lower_dual[t] if lowers[t] > 0 else {}) if use_lo else upper_dual[t]
                        if td is None:
                            comp_y = None
                            break
                        if td:
                            comp_y = _dict_add(
                                comp_y, td, _check_bits(-at / aj, max_bits), max_bits
                            )
                    if comp_y is not None and _verify_upper_dual(
                        comp_y, j, cu, inc_rows, b_vec, n_s, max_bits
                    ):
                        upper_dual[j] = comp_y
                if cl is not None and cl > lowers[j]:
                    lowers[j], lower_dual[j], changed = cl, None, True
                if uppers[j] is not None and lowers[j] > uppers[j]:
                    return (
                        GeoSliverWitness(
                            sliver_ids[j], "inconsistent", None, lowers[j], uppers[j], {}
                        ),
                        [],
                    )
        if not changed:
            break

    bounds: list[GeoSliverWitness] = []
    for j, sid in enumerate(sliver_ids):
        ub = uppers[j]
        if sid in exact or ub is None or not (0 < ub < k_min):
            continue
        rec = Fraction(ub) if lowers[j] == ub else None
        dy = upper_dual[j]
        if dy is not None and _verify_upper_dual(dy, j, ub, inc_rows, b_vec, n_s, max_bits):
            bounds.append(
                GeoSliverWitness(sid, "nonnegative_bound", rec, lowers[j], ub, y_to_dict(dy))
            )
        else:
            bounds.append(GeoSliverWitness(sid, "propagated_integer_bound", rec, lowers[j], ub, {}))

    covered = set(exact) | {w.sliver_id for w in bounds}
    rem_unions = [w for w in unions if not all(s in covered for s in w.union_sliver_ids)]
    return None, [*sorted(exact.values(), key=lambda w: w.sliver_id), *bounds, *rem_unions]


def audit_cross_table_geo_slivers(
    published_totals: Mapping[str, int | Fraction],
    incidence: Mapping[str, Mapping[str, int | Fraction]],
    *,
    k_min: int = DEFAULT_K11_THRESHOLD,
    max_geos: int = DEFAULT_MAX_GEOS,
    max_component_geos: int = DEFAULT_MAX_COMPONENT_GEOS,
    max_slivers: int = DEFAULT_MAX_SLIVERS,
    max_derived_rows: int = DEFAULT_MAX_DERIVED_ROWS,
    max_prop_iters: int = DEFAULT_MAX_PROP_ITERS,
    max_fraction_bits: int = DEFAULT_MAX_FRACTION_BITS,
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

    b_map: dict[str, Fraction] = {}
    clean_inc: dict[str, dict[str, Fraction]] = {}
    sliver_adj: dict[str, list[str]] = {}
    for gid in geo_ids:
        bv = _to_frac(published_totals[gid], f"published_totals[{gid!r}]")
        if bv < 0:
            raise ValueError(f"published_totals[{gid!r}] must be >= 0, got {bv}")
        b_map[gid] = bv
        rmap: dict[str, Fraction] = {}
        for sid, raw_w in incidence[gid].items():
            w = _to_frac(raw_w, f"incidence[{gid!r}][{sid!r}]")
            if w < 0:
                raise ValueError(f"incidence[{gid!r}][{sid!r}] must be >= 0, got {w}")
            if w != 0:
                rmap[sid] = w
                sliver_adj.setdefault(sid, []).append(gid)
        clean_inc[gid] = rmap

    n_g, n_s = len(geo_ids), len(sliver_adj)
    if n_s > max_slivers:
        return GeoSliverAuditResult(
            False, "geo_sliver_limit_exceeded", k_min, n_g, n_s, (), {"slivers": n_s}
        )
    # Fail closed on any non-zero published total with empty incidence (including n_s == 0).
    for gid in geo_ids:
        if not clean_inc[gid] and b_map[gid] != 0:
            return _inconsistent(
                k_min,
                n_g,
                n_s,
                GeoSliverWitness(gid, "inconsistent", b_map[gid], 0, None, {gid: Fraction(1)}),
            )
    if not n_g or not n_s:
        return GeoSliverAuditResult(True, "", k_min, n_g, n_s, (), {"witness_count": 0})

    vis_g: set[str] = set()
    vis_s: set[str] = set()
    all_witnesses: list[GeoSliverWitness] = []
    try:
        for start_g in geo_ids:
            if start_g in vis_g or not clean_inc[start_g]:
                continue
            cg_set, cs_set = {start_g}, set()
            vis_g.add(start_g)
            q: deque[tuple[bool, str]] = deque([(True, start_g)])
            while q:
                is_g, node = q.popleft()
                if is_g:
                    for sid in clean_inc[node]:
                        if sid not in vis_s:
                            vis_s.add(sid)
                            cs_set.add(sid)
                            q.append((False, sid))
                else:
                    for gid in sliver_adj[node]:
                        if gid not in vis_g:
                            vis_g.add(gid)
                            cg_set.add(gid)
                            q.append((True, gid))
            cg, cs = sorted(cg_set), sorted(cs_set)
            if len(cg) > max_component_geos:
                return GeoSliverAuditResult(
                    False,
                    "k11_geo_sliver_component_limit_exceeded",
                    k_min,
                    n_g,
                    n_s,
                    (),
                    {"component_geos": len(cg), "max_component_geos": max_component_geos},
                )
            inc_w, comp_w = _audit_component(
                cg,
                cs,
                clean_inc,
                [b_map[g] for g in cg],
                k_min=k_min,
                max_derived_rows=max_derived_rows,
                max_prop_iters=max_prop_iters,
                max_bits=max_fraction_bits,
            )
            if inc_w is not None:
                return _inconsistent(k_min, n_g, n_s, inc_w)
            all_witnesses.extend(comp_w)
    except _PrecisionLimitError:
        return GeoSliverAuditResult(
            False,
            "geo_sliver_precision_limit_exceeded",
            k_min,
            n_g,
            n_s,
            (),
            {"max_bits": max_fraction_bits},
        )

    if not all_witnesses:
        return GeoSliverAuditResult(True, "", k_min, n_g, n_s, (), {"witness_count": 0})
    order = {
        "exact_rowspace": 0,
        "nonnegative_bound": 1,
        "propagated_integer_bound": 2,
        "positive_union": 3,
    }
    all_witnesses.sort(key=lambda w: (order.get(w.kind, 9), w.sliver_id))
    reason_map = {
        "exact_rowspace": "geo_sliver_exact_disclosure",
        "nonnegative_bound": "geo_sliver_bounded_disclosure",
        "propagated_integer_bound": "geo_sliver_bounded_disclosure",
    }
    return GeoSliverAuditResult(
        False,
        reason_map.get(all_witnesses[0].kind, "geo_sliver_union_disclosure"),
        k_min,
        n_g,
        n_s,
        tuple(all_witnesses),
        {
            "witness_count": len(all_witnesses),
            "exact_witnesses": sum(w.kind == "exact_rowspace" for w in all_witnesses),
            "bound_witnesses": sum(
                w.kind in {"nonnegative_bound", "propagated_integer_bound"} for w in all_witnesses
            ),
            "union_witnesses": sum(w.kind == "positive_union" for w in all_witnesses),
        },
    )
