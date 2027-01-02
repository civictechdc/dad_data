"""Exact-integer 2D Dinic max-flow disclosure auditor (Cox 1980 / Gusfield 1988).

Pure Python stdlib (zero I/O, zero float drift). Computes exact integer feasibility and tight
``[L_ij, U_ij]`` bounds for suppressed cells under ``x_ij >= 1`` or ``x_ij >= 0`` with min-cut
certificates. Entrypoints: ``solve_2d_suppression_bounds``, ``audit_2d_maxflow_disclosure``,
``audit_2d_table_maxflow_disclosure``.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

DEFAULT_K11_THRESHOLD = 11
DEFAULT_MAX_COMPONENT_CELLS = 5_000
DEFAULT_TOTAL_LABELS = frozenset({"all", "total", "overall", "grand total"})

__all__ = [
    "CellBoundCertificate",
    "DEFAULT_K11_THRESHOLD",
    "DEFAULT_MAX_COMPONENT_CELLS",
    "DEFAULT_TOTAL_LABELS",
    "MaxFlow2DAuditResult",
    "audit_2d_maxflow_disclosure",
    "audit_2d_table_maxflow_disclosure",
    "solve_2d_suppression_bounds",
]


@dataclass(frozen=True)
class CellBoundCertificate:
    """Exact integer ``[L_ij, U_ij]`` interval and min-cut certificate for one suppressed cell."""

    row_key: Any
    col_key: Any
    lower_bound: int
    upper_bound: int
    min_cut_rows: tuple[Any, ...]
    min_cut_cols: tuple[Any, ...]
    row_margin_sum: int
    col_margin_sum: int
    cut_hidden_count: int
    lower_cut_rows: tuple[Any, ...] = ()
    lower_cut_cols: tuple[Any, ...] = ()
    violation_reason: str = ""


@dataclass(frozen=True)
class MaxFlow2DAuditResult:
    """Summary and certificates produced by a 2D exact-integer Dinic max-flow audit."""

    ok: bool
    reason: str
    k_min: int
    positive_hidden: bool
    feasible: bool
    checked_cells: int
    component_count: int
    violations: tuple[CellBoundCertificate, ...]
    bounds: tuple[CellBoundCertificate, ...]
    detail: dict[str, int]


def _require_int(value: Any, name: str, *, min_value: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be a strict integer, got {value!r}")
    if value < min_value:
        raise ValueError(f"{name} must be >= {min_value}, got {value}")
    return value


class _Dinic:
    """Arbitrary-precision integer Dinic max-flow with iterative current-arc blocking DFS."""

    def __init__(self, n: int) -> None:
        self.n = n
        self.adj: list[list[list[int]]] = [[] for _ in range(n)]

    def add_edge(self, u: int, v: int, fwd: int, bwd: int = 0) -> tuple[int, int]:
        ui, vi = len(self.adj[u]), len(self.adj[v])
        self.adj[u].append([v, fwd, vi])
        self.adj[v].append([u, bwd, ui])
        return u, ui

    def _bfs(self, source: int, sink: int) -> list[int] | None:
        level = [-1] * self.n
        level[source] = 0
        q = deque([source])
        while q:
            u = q.popleft()
            nl = level[u] + 1
            for v, cap, _ in self.adj[u]:
                if cap > 0 and level[v] == -1:
                    level[v] = nl
                    q.append(v)
        return level if level[sink] != -1 else None

    def max_flow(self, source: int, sink: int, *, limit: int | None = None) -> int:
        if source == sink or (limit is not None and limit <= 0):
            return 0
        total, rem = 0, limit
        while rem is None or rem > 0:
            level = self._bfs(source, sink)
            if level is None:
                break
            it = [0] * self.n
            stack = [source]
            path_e: list[int] = []
            while stack and (rem is None or rem > 0):
                u = stack[-1]
                if u == sink:
                    push = rem
                    for idx, e_i in enumerate(path_e):
                        cap = self.adj[stack[idx]][e_i][1]
                        if push is None or cap < push:
                            push = cap
                    if push is None or push <= 0:
                        raise RuntimeError("Dinic blocking path had non-positive bottleneck")
                    first_sat = len(path_e)
                    for idx, e_i in enumerate(path_e):
                        node = stack[idx]
                        edge = self.adj[node][e_i]
                        edge[1] -= push
                        self.adj[stack[idx + 1]][edge[2]][1] += push
                        if edge[1] == 0 and idx < first_sat:
                            first_sat = idx
                    total += push
                    if rem is not None:
                        rem -= push
                        if rem == 0:
                            return total
                    if first_sat < len(path_e):
                        it[stack[first_sat]] += 1
                        del stack[first_sat + 1 :]
                        del path_e[first_sat:]
                    continue
                edges, nl, adv = self.adj[u], level[u] + 1, False
                while it[u] < len(edges):
                    v, cap, _ = edges[it[u]]
                    if cap > 0 and level[v] == nl:
                        path_e.append(it[u])
                        stack.append(v)
                        adv = True
                        break
                    it[u] += 1
                if not adv:
                    level[u] = -1
                    stack.pop()
                    if path_e:
                        path_e.pop()
        return total

    def reachable_from(self, source: int) -> list[bool]:
        seen = [False] * self.n
        seen[source] = True
        q = deque([source])
        while q:
            u = q.popleft()
            for v, cap, _ in self.adj[u]:
                if cap > 0 and not seen[v]:
                    seen[v] = True
                    q.append(v)
        return seen


def _residual(
    nr: int,
    nc: int,
    edges: Sequence[tuple[int, int]],
    flows: Sequence[int],
    caps: Sequence[int],
    skip: int,
) -> _Dinic:
    net = _Dinic(nr + nc)
    for i, (r, c) in enumerate(edges):
        if i != skip:
            net.add_edge(r, nr + c, caps[i] - flows[i], flows[i])
    return net


def _cell_reason(lower: int, upper: int, k_min: int) -> str:
    if upper <= 0 or upper > k_min:
        return ""
    if lower == upper:
        return "k11_2d_exact_pin_disclosure"
    return (
        "k11_2d_maxflow_upper_bound_below_k11"
        if upper < k_min
        else "k11_2d_maxflow_exact_pin_boundary"
    )


def _sort_key(key: Any) -> tuple[str, str]:
    return (type(key).__name__, repr(key))


def _fail(
    reason: str,
    k: int,
    pos: bool,
    cells: int = 0,
    comps: int = 0,
    detail: dict[str, int] | None = None,
) -> MaxFlow2DAuditResult:
    return MaxFlow2DAuditResult(False, reason, k, pos, False, cells, comps, (), (), detail or {})


def _solve_component(
    rkeys: list[Any],
    ckeys: list[Any],
    r_orig: list[int],
    c_orig: list[int],
    rp: list[int],
    cp: list[int],
    edges: list[tuple[int, int]],
    *,
    lb: int,
    k_min: int,
    all_bounds: bool,
) -> tuple[bool, str, list[CellBoundCertificate], list[CellBoundCertificate]]:
    nr, nc, r_sum = len(rkeys), len(ckeys), sum(rp)
    if r_sum != sum(cp):
        return False, "k11_2d_marginal_sum_mismatch", [], []
    src, snk = nr + nc, nr + nc + 1
    feas = _Dinic(snk + 1)
    for i, rv in enumerate(rp):
        if rv > 0:
            feas.add_edge(src, i, rv)
    for j, cv in enumerate(cp):
        if cv > 0:
            feas.add_edge(nr + j, snk, cv)
    caps = [r_sum + 1] * len(edges)
    handles = [feas.add_edge(r, nr + c, caps[i]) for i, (r, c) in enumerate(edges)]
    if feas.max_flow(src, snk) != r_sum:
        return False, "k11_2d_infeasible_marginals", [], []

    flows = [caps[i] - feas.adj[u][ei][1] for i, (u, ei) in enumerate(handles)]
    bounds: list[CellBoundCertificate] = []
    viols: list[CellBoundCertificate] = []
    for i, (r, c) in enumerate(edges):
        fc = flows[i]
        if not all_bounds and fc + lb > k_min:
            continue
        up_net = _residual(nr, nc, edges, flows, caps, i)
        u_prime = fc + up_net.max_flow(nr + c, r)
        ru = up_net.reachable_from(nr + c)
        ib = [a for a in range(nr) if not ru[a]]
        ja = [b for b in range(nc) if ru[nr + b]]
        jb = [b for b in range(nc) if not ru[nr + b]]
        if sum(rp[a] for a in ib) - sum(cp[b] for b in jb) != u_prime:
            raise RuntimeError("Upper min-cut certificate failed exact marginal identity")
        ib_s, ja_s = set(ib), set(ja)
        cut_hid = sum(1 for er, ec in edges if er in ib_s and ec in ja_s)
        r_ms, c_ms, upper = sum(r_orig[a] for a in ib), sum(c_orig[b] for b in jb), u_prime + lb
        if r_ms - c_ms - lb * (cut_hid - 1) != upper:
            raise RuntimeError("Unshifted upper min-cut certificate failed exact identity")

        dn_net = _residual(nr, nc, edges, flows, caps, i)
        l_prime = fc - dn_net.max_flow(r, nr + c, limit=fc)
        lower, lcr, lcc = l_prime + lb, (), ()
        if l_prime > 0:
            rl = dn_net.reachable_from(r)
            ial, jal = [a for a in range(nr) if rl[a]], [b for b in range(nc) if rl[nr + b]]
            if sum(rp[a] for a in ial) - sum(cp[b] for b in jal) != l_prime:
                raise RuntimeError("Lower min-cut certificate failed exact marginal identity")
            lcr, lcc = tuple(rkeys[a] for a in ial), tuple(ckeys[b] for b in jal)

        vr = _cell_reason(lower, upper, k_min)
        cert = CellBoundCertificate(
            rkeys[r],
            ckeys[c],
            lower,
            upper,
            tuple(rkeys[a] for a in ib),
            tuple(ckeys[b] for b in ja),
            r_ms,
            c_ms,
            cut_hid,
            lcr,
            lcc,
            vr,
        )
        bounds.append(cert)
        if vr:
            viols.append(cert)
    return True, "", bounds, viols


def solve_2d_suppression_bounds(
    row_totals: Mapping[Hashable, int],
    col_totals: Mapping[Hashable, int],
    suppressed_cells: Iterable[tuple[Hashable, Hashable]],
    *,
    k_min: int = DEFAULT_K11_THRESHOLD,
    positive_hidden: bool = True,
    max_component_cells: int = DEFAULT_MAX_COMPONENT_CELLS,
    compute_all_bounds: bool = True,
) -> MaxFlow2DAuditResult:
    """Solve exact integer ``[L_ij, U_ij]`` bounds for a 2D residual suppression table."""
    k = _require_int(k_min, "k_min", min_value=DEFAULT_K11_THRESHOLD)
    max_cells = _require_int(max_component_cells, "max_component_cells", min_value=1)
    if not isinstance(positive_hidden, bool):
        raise ValueError(f"positive_hidden must be a boolean, got {positive_hidden!r}")
    r_clean = {rk: _require_int(rv, f"row_totals[{rk!r}]") for rk, rv in row_totals.items()}
    c_clean = {ck: _require_int(cv, f"col_totals[{ck!r}]") for ck, cv in col_totals.items()}

    cells: list[tuple[Hashable, Hashable]] = []
    seen: set[tuple[Hashable, Hashable]] = set()
    r_deg, c_deg = dict.fromkeys(r_clean, 0), dict.fromkeys(c_clean, 0)
    for rk, ck in suppressed_cells:
        if rk not in r_clean or ck not in c_clean:
            raise ValueError(f"Suppressed cell ({rk!r}, {ck!r}) references unknown row or column")
        if (rk, ck) in seen:
            raise ValueError(f"Duplicate suppressed cell ({rk!r}, {ck!r})")
        seen.add((rk, ck))
        cells.append((rk, ck))
        r_deg[rk] += 1
        c_deg[ck] += 1

    lb = 1 if positive_hidden else 0
    rp = {rk: rv - lb * r_deg[rk] for rk, rv in r_clean.items()}
    cp = {ck: cv - lb * c_deg[ck] for ck, cv in c_clean.items()}
    if any(v < 0 for v in rp.values()) or any(v < 0 for v in cp.values()):
        return _fail("k11_2d_infeasible_marginals", k, positive_hidden, len(cells))
    if sum(rp.values()) != sum(cp.values()):
        return _fail(
            "k11_2d_marginal_sum_mismatch",
            k,
            positive_hidden,
            len(cells),
            detail={"row_sum": sum(r_clean.values()), "col_sum": sum(c_clean.values())},
        )
    if not cells:
        if any(r_clean.values()) or any(c_clean.values()):
            return _fail("k11_2d_infeasible_marginals", k, positive_hidden)
        return MaxFlow2DAuditResult(
            True, "", k, positive_hidden, True, 0, 0, (), (), {"checked_cells": 0}
        )
    if any(r_deg[rk] == 0 and r_clean[rk] != 0 for rk in r_clean) or any(
        c_deg[ck] == 0 and c_clean[ck] != 0 for ck in c_clean
    ):
        return _fail("k11_2d_infeasible_marginals", k, positive_hidden, len(cells))

    r_adj: dict[Hashable, list[Hashable]] = {rk: [] for rk in r_clean}
    c_adj: dict[Hashable, list[Hashable]] = {ck: [] for ck in c_clean}
    for rk, ck in cells:
        r_adj[rk].append(ck)
        c_adj[ck].append(rk)

    vis_r, vis_c = set(), set()
    all_bounds: list[CellBoundCertificate] = []
    all_viols: list[CellBoundCertificate] = []
    comps = 0
    for start_r in sorted((rk for rk in r_clean if r_deg[rk] > 0), key=_sort_key):
        if start_r in vis_r:
            continue
        comps += 1
        cr_s, cc_s = {start_r}, set()
        vis_r.add(start_r)
        q: deque[tuple[bool, Hashable]] = deque([(True, start_r)])
        while q:
            is_r, node = q.popleft()
            if is_r:
                for ck in r_adj[node]:
                    if ck not in vis_c:
                        vis_c.add(ck)
                        cc_s.add(ck)
                        q.append((False, ck))
            else:
                for rk in c_adj[node]:
                    if rk not in vis_r:
                        vis_r.add(rk)
                        cr_s.add(rk)
                        q.append((True, rk))
        cr, cc = sorted(cr_s, key=_sort_key), sorted(cc_s, key=_sort_key)
        ri, ci = {rk: i for i, rk in enumerate(cr)}, {ck: j for j, ck in enumerate(cc)}
        c_edges = sorted((ri[rk], ci[ck]) for rk in cr for ck in r_adj[rk])
        if len(c_edges) > max_cells:
            return _fail(
                "k11_2d_maxflow_limit_exceeded",
                k,
                positive_hidden,
                len(cells),
                comps,
                {"component_cells": len(c_edges), "max_component_cells": max_cells},
            )
        ok_c, err_c, cb, cv = _solve_component(
            cr,
            cc,
            [r_clean[rk] for rk in cr],
            [c_clean[ck] for ck in cc],
            [rp[rk] for rk in cr],
            [cp[ck] for ck in cc],
            c_edges,
            lb=lb,
            k_min=k,
            all_bounds=compute_all_bounds,
        )
        if not ok_c:
            return _fail(
                err_c, k, positive_hidden, len(cells), comps, {"component_cells": len(c_edges)}
            )
        all_bounds.extend(cb)
        all_viols.extend(cv)

    all_bounds.sort(key=lambda b: (_sort_key(b.row_key), _sort_key(b.col_key)))
    all_viols.sort(key=lambda b: (_sort_key(b.row_key), _sort_key(b.col_key)))
    if all_viols:
        return MaxFlow2DAuditResult(
            False,
            all_viols[0].violation_reason,
            k,
            positive_hidden,
            True,
            len(cells),
            comps,
            tuple(all_viols),
            tuple(all_bounds),
            {"violating_cells": len(all_viols), "checked_cells": len(cells)},
        )
    return MaxFlow2DAuditResult(
        True,
        "",
        k,
        positive_hidden,
        True,
        len(cells),
        comps,
        (),
        tuple(all_bounds),
        {"violating_cells": 0, "checked_cells": len(cells), "components": comps},
    )


def audit_2d_maxflow_disclosure(
    row_totals: Mapping[Hashable, int],
    col_totals: Mapping[Hashable, int],
    suppressed_cells: Iterable[tuple[Hashable, Hashable]],
    *,
    k_min: int = DEFAULT_K11_THRESHOLD,
    positive_hidden: bool = True,
    max_component_cells: int = DEFAULT_MAX_COMPONENT_CELLS,
) -> MaxFlow2DAuditResult:
    """Audit residual 2D suppression marginals; skips bounds already proven ``> k_min``."""
    return solve_2d_suppression_bounds(
        row_totals,
        col_totals,
        suppressed_cells,
        k_min=k_min,
        positive_hidden=positive_hidden,
        max_component_cells=max_component_cells,
        compute_all_bounds=False,
    )


def audit_2d_table_maxflow_disclosure(
    table_or_pf: Any,
    *,
    row_col: str,
    col_col: str,
    value_col: str,
    flag_cols: Sequence[str] = (),
    row_totals: Mapping[Hashable, int] | None = None,
    col_totals: Mapping[Hashable, int] | None = None,
    total_labels: frozenset[str] = DEFAULT_TOTAL_LABELS,
    k_min: int = DEFAULT_K11_THRESHOLD,
    positive_hidden: bool = True,
    require_marginals: bool = False,
) -> MaxFlow2DAuditResult:
    """Extract residual marginals from a PyArrow Table/ParquetFile and run 2D Dinic audit."""
    k = _require_int(k_min, "k_min", min_value=DEFAULT_K11_THRESHOLD)
    ext_r: dict[Hashable, int] = (
        {rk: _require_int(rv, f"row_totals[{rk!r}]") for rk, rv in row_totals.items()}
        if row_totals is not None
        else {}
    )
    ext_c: dict[Hashable, int] = (
        {ck: _require_int(cv, f"col_totals[{ck!r}]") for ck, cv in col_totals.items()}
        if col_totals is not None
        else {}
    )
    norm_labels = frozenset(lbl.strip().casefold() for lbl in total_labels)
    cols = list(dict.fromkeys([row_col, col_col, value_col, *flag_cols]))
    tbl = (
        table_or_pf.read(columns=cols)
        if hasattr(table_or_pf, "read") and hasattr(table_or_pf, "schema_arrow")
        else table_or_pf
    )
    data = tbl.select(cols).to_pydict()
    vis_r: dict[Hashable, int] = {}
    vis_c: dict[Hashable, int] = {}
    suppressed: list[tuple[Hashable, Hashable]] = []
    seen_int: set[tuple[Hashable, Hashable]] = set()
    grand_total: int | None = None

    for i in range(tbl.num_rows):
        rk, ck, raw_v = data[row_col][i], data[col_col][i], data[value_col][i]
        rt = isinstance(rk, str) and rk.strip().casefold() in norm_labels
        ct = isinstance(ck, str) and ck.strip().casefold() in norm_labels
        flag_vals = [data[fc][i] for fc in flag_cols]
        if any(not isinstance(fv, bool) for fv in flag_vals):
            return _fail("k11_2d_invalid_flag_value", k, positive_hidden)
        flagged = any(flag_vals)
        if flagged and raw_v is not None:
            return _fail("k11_2d_suppressed_non_null_value", k, positive_hidden)
        is_sup = flagged or (raw_v is None)
        if rt and ct:
            if not is_sup and raw_v is not None:
                val = _require_int(raw_v, f"grand_total[{rk!r},{ck!r}]")
                if grand_total is not None and grand_total != val:
                    return _fail("k11_2d_marginal_conflict", k, positive_hidden)
                grand_total = val
            continue
        if ct or rt:
            if not is_sup and raw_v is not None:
                val = _require_int(raw_v, f"marginal[{rk!r},{ck!r}]")
                target, key = (ext_r, rk) if ct else (ext_c, ck)
                if key in target and target[key] != val:
                    return _fail("k11_2d_marginal_conflict", k, positive_hidden)
                target[key] = val
            continue
        if (rk, ck) in seen_int:
            return _fail("k11_2d_duplicate_cell", k, positive_hidden)
        seen_int.add((rk, ck))
        if is_sup:
            suppressed.append((rk, ck))
        else:
            val = _require_int(raw_v, f"cell[{rk!r},{ck!r}]")
            if 0 < val < k:
                return _fail(
                    "k11_2d_visible_small_cell",
                    k,
                    positive_hidden,
                    detail={"small_visible_value": val},
                )
            vis_r[rk] = vis_r.get(rk, 0) + val
            vis_c[ck] = vis_c.get(ck, 0) + val

    if not ext_r or not ext_c:
        if require_marginals:
            return _fail("k11_2d_missing_marginals", k, positive_hidden)
        return MaxFlow2DAuditResult(
            True, "", k, positive_hidden, True, 0, 0, (), (), {"skipped_missing_marginals": 1}
        )
    if grand_total is not None and (
        sum(ext_r.values()) != grand_total or sum(ext_c.values()) != grand_total
    ):
        return _fail(
            "k11_2d_marginal_sum_mismatch",
            k,
            positive_hidden,
            detail={
                "grand_total": grand_total,
                "row_sum": sum(ext_r.values()),
                "col_sum": sum(ext_c.values()),
            },
        )
    missing = [(rk, ck) for rk, ck in suppressed if rk not in ext_r or ck not in ext_c]
    if missing:
        return _fail(
            "k11_2d_missing_marginals",
            k,
            positive_hidden,
            detail={"missing_marginal_cells": len(missing)},
        )
    res_r = {rk: tot - vis_r.get(rk, 0) for rk, tot in ext_r.items()}
    res_c = {ck: tot - vis_c.get(ck, 0) for ck, tot in ext_c.items()}
    if any(v < 0 for v in res_r.values()) or any(v < 0 for v in res_c.values()):
        return _fail("k11_2d_infeasible_marginals", k, positive_hidden)
    return audit_2d_maxflow_disclosure(
        res_r, res_c, suppressed, k_min=k, positive_hidden=positive_hidden
    )
