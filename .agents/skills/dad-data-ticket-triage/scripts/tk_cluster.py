"""Pure-stdlib ticket clustering, seam, blast-radius, and hygiene CLI for dad_data.

Dependency tier: Python 3.12+ stdlib only (deterministic BM25 + smoothed TF-IDF +
character trigram Jaccard + disk-verified seams). Out-of-repo cache; zero network.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict, deque
from dataclasses import asdict, dataclass, field
import hashlib
import json
import math
from pathlib import Path
import re
import sys
from typing import Any

__all__ = ["CANONICAL_TAGS", "Ticket", "build_parser", "main", "parse_ticket_text"]

CACHE_SCHEMA_VERSION = 1
CANONICAL_TAGS = frozenset(
    [
        "ingestion",
        "answers",
        "publish",
        "site",
        "silver-intake",
        "tools",
        "survey-quality",
        "privacy",
        "contracts",
        "eavs-migration",
        "eavs-upstream",
        "docs",
        "ci",
        "etl",
        "refactor",
        "graph-insights",
        "r2-corpora",
    ]
)
FORK_PIN_PREFIXES = ("functions/", "pyproject.toml")
CROSS_POD_RULES = (
    ("site <-> wait_time_poller", ("site/",), ("tools/wait_time_poller/",)),
    ("dad_data <-> eavs_clc", ("functions/", "pyproject.toml"), ("eavs_clc:",)),
)
STRICT_BARE_EXTS = (".py", ".ts", ".tsx", ".sql", ".toml", ".jsonc")
STOPWORDS = frozenset(
    re.findall(
        r"[a-z]+",
        "the and for with that this from into when then than have has had are was were will not "
        "but its our your their out all any can may use using used add fix run via per also only "
        "must should check tests test pass passes file files ticket open closed done todo user "
        "outcome acceptance criteria scope seams note notes",
    )
)
_TOK_RE = re.compile(r"[a-z0-9][a-z0-9_/-]*")
_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_/@:])(?:eavs_clc:[A-Za-z0-9._/-]+|\$HOME/Work/eavs_clc/[A-Za-z0-9._/-]+"
    r"|(?:\./)?[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*\.(?:py|tsx?|sql|jsonc?|toml|csv|ya?ml|md))"
    r"(?::\d+|#L\d+(?:-L?\d+)?)?"
)
_HD_RE = re.compile(r"^\s*(#{1,6})\s+(.*?)\s*$")
_LEAK_PATS = (
    re.compile(r"(?<![A-Za-z0-9_])" + "/" + "Users" + r"/[A-Za-z0-9._-]+"),
    re.compile(r"(?<![A-Za-z0-9_])" + "/" + "home" + r"/[A-Za-z0-9._-]+"),
    re.compile(r"(?:^|[\s\"'`(=:,])" + "~" + r"/[A-Za-z0-9._-]*"),
)


@dataclass
class Ticket:
    id: str
    path: str
    mtime_ns: int
    size: int
    status: str = "open"
    priority: int | None = None
    deps: list[str] = field(default_factory=list)
    links: list[str] = field(default_factory=list)
    parent: str = ""
    tags: list[str] = field(default_factory=list)
    title: str = ""
    body: str = ""
    acceptance: str = ""
    raw_text: str = ""
    seams: list[str] = field(default_factory=list)
    broken_paths: list[str] = field(default_factory=list)


def _unq(v: str) -> str:
    s = v.strip()
    return s[1:-1].strip() if len(s) >= 2 and s[0] == s[-1] in ("'", '"') else s


def _as_list(val: Any) -> list[str]:
    if isinstance(val, list):
        return [str(x).strip() for x in val if str(x).strip()]
    if not isinstance(val, str) or not val.strip():
        return []
    return [x for p in val.strip().strip("[]").split(",") if (x := _unq(p))]


def _extract_seams(text: str, root: Path) -> tuple[list[str], list[str]]:
    ok, bad, root_res = set[str](), set[str](), root.resolve()
    for m in _PATH_RE.finditer(text):
        pfx, tok = text[max(0, m.start() - 10) : m.start()], m.group(0)
        is_eavs = tok.startswith("eavs_clc:")
        if "://" in pfx or "$HOME/" in pfx or (pfx.endswith("/") and not is_eavs):
            continue
        raw = re.sub(r"(?::\d+|#L\d+(?:-L?\d+)?)$", "", tok).rstrip(".,;:")
        if raw.startswith(("$HOME/Work/eavs_clc/", "eavs_clc:")):
            sub = raw.removeprefix("$HOME/Work/eavs_clc/").removeprefix("eavs_clc:")
            if sub and ".." not in sub.split("/"):
                ok.add("eavs_clc:" + sub)
            continue
        norm = "" if raw.startswith("/") else raw.removeprefix("./").strip("/")
        if not norm or ".." in norm.split("/") or any(c in norm for c in "<>*{}"):
            continue
        target = root_res / norm
        try:
            if not target.resolve().is_relative_to(root_res):
                continue
        except (OSError, ValueError):
            continue
        if target.exists():
            ok.add(norm)
        elif "/" in norm or norm.endswith(STRICT_BARE_EXTS):
            bad.add(norm)
    return sorted(ok), sorted(bad)


def parse_ticket_text(text: str, rel: str, mtime_ns: int, size: int, root: Path) -> Ticket:
    """Parse a ticket markdown file into a Ticket dataclass with verified seams."""
    lines, meta, body = text.splitlines(), {}, text
    if (
        lines
        and lines[0].strip() == "---"
        and (end := next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), -1)) != -1
    ):
        key: str | None = None
        for raw in lines[1:end]:
            st = raw.strip()
            if st.startswith("- ") and key and isinstance(meta.setdefault(key, []), list):
                meta[key].append(_unq(st[2:]))
            elif st and not st.startswith("#") and ":" in raw:
                k, v = raw.split(":", 1)
                key, val = k.strip(), v.strip()
                meta[key] = (
                    _as_list(val)
                    if val.startswith("[") and val.endswith("]")
                    else ([] if not val else _unq(val))
                )
        body = "\n".join(lines[end + 1 :])
    tid, status, rp = (
        str(meta.get("id") or Path(rel).stem).strip(),
        str(meta.get("status") or "open").strip().lower(),
        meta.get("priority"),
    )
    sp = str(rp).strip()
    prio = int(sp) if not isinstance(rp, bool) and sp.isdigit() and 0 <= int(sp) <= 4 else None
    title, acc, in_acc = "", [], False
    for line in body.splitlines():
        if m := _HD_RE.match(line):
            lvl, hd = len(m.group(1)), m.group(2).strip()
            title = title or (hd if lvl == 1 else "")
            in_acc = (
                True if hd.lower().startswith("acceptance") else (False if lvl <= 2 else in_acc)
            )
        elif in_acc:
            acc.append(line)
    seams, broken = _extract_seams(body, root)
    par = meta.get("parent")
    st_ok = status if status in ("open", "in_progress", "closed") else "open"
    fields = (tid, rel, mtime_ns, size, st_ok, prio, _as_list(meta.get("deps")))
    rest = (_as_list(meta.get("links")), par.strip() if isinstance(par, str) else "")
    tail = (_as_list(meta.get("tags")), title or tid, body, "\n".join(acc).strip())
    return Ticket(*fields, *rest, *tail, text, seams, broken)


def _load_cached_ticket(
    old: Any, mtime_ns: int, size: int, rel: str, root: Path
) -> tuple[Ticket | None, bool]:
    if old is None:
        return None, False
    if not isinstance(old, dict):
        return None, True
    if any(type(old.get(k)) is not int for k in ("mtime_ns", "size")):
        return None, True
    if (old["mtime_ns"], old["size"]) != (mtime_ns, size):
        return None, False
    try:
        t = Ticket(**{k: old[k] for k in Ticket.__dataclass_fields__ if k in old})
        strs = (t.id, t.path, t.status, t.parent, t.title, t.body, t.acceptance, t.raw_text)
        lists = (t.deps, t.links, t.tags, t.seams, t.broken_paths)
        bad_s = any(not isinstance(v, str) for v in (*strs, old.get("body"), old.get("raw_text")))
        bad_l = any(not isinstance(xs, list) or any(type(x) is not str for x in xs) for xs in lists)
        bad_p = t.priority is not None and type(t.priority) is not int
        if not (t.id and t.path == rel) or bad_s or bad_l or bad_p:
            raise ValueError("malformed cached ticket fields")
    except (TypeError, KeyError, ValueError):
        return None, True
    t.seams, t.broken_paths = _extract_seams(t.body, root)
    return t, False


def sync_tickets(
    repo_root: Path, cache_dir: Path | None = None
) -> tuple[dict[str, Ticket], dict[str, Any]]:
    """Incrementally sync .tickets/*.md into the out-of-repo cache."""
    root, tdir = repo_root.resolve(), repo_root.resolve() / ".tickets"
    digest = hashlib.sha256(str(root).encode("utf-8")).hexdigest()[:12]
    cfile = (
        cache_dir / "index.json"
        if cache_dir
        else Path.home() / ".cache/dad-data-ticket-search" / digest / "index.json"
    )
    cached, recovered = {}, False
    if cfile.exists():
        try:
            pl = json.loads(cfile.read_text(encoding="utf-8"))
            ok = pl.get("schema_version") == CACHE_SCHEMA_VERSION and isinstance(
                pl.get("tickets"), dict
            )
            cached, recovered = (pl["tickets"], False) if ok else ({}, True)
        except (OSError, json.JSONDecodeError, ValueError, AttributeError):
            recovered = True
    reused = parsed = 0
    seen, new_cache, tickets = set(), {}, {}
    for fp in sorted(tdir.glob("*.md")) if tdir.is_dir() else []:
        rel, st = fp.relative_to(root).as_posix(), fp.stat()
        seen.add(rel)
        t_c, bad = _load_cached_ticket(cached.get(rel), st.st_mtime_ns, st.st_size, rel, root)
        recovered = recovered or bad
        if t_c is not None:
            t, reused = t_c, reused + 1
        else:
            raw = fp.read_text(encoding="utf-8")
            t, parsed = parse_ticket_text(raw, rel, st.st_mtime_ns, st.st_size, root), parsed + 1
        new_cache[rel], tickets[t.id] = asdict(t), t
    cfile.parent.mkdir(parents=True, exist_ok=True)
    blob = {"schema_version": CACHE_SCHEMA_VERSION, "repo_root": str(root), "tickets": new_cache}
    cfile.write_text(json.dumps(blob, sort_keys=True), encoding="utf-8")
    op = sum(t.status != "closed" for t in tickets.values())
    return tickets, {
        "repo_root": str(root),
        "tickets_dir_exists": tdir.is_dir(),
        "cache_file": str(cfile),
        "ticket_count": len(tickets),
        "open_count": op,
        "closed_count": len(tickets) - op,
        "reused": reused,
        "parsed": parsed,
        "removed": len(set(cached) - seen),
        "cache_recovered": recovered,
    }


def _tokens(text: str) -> list[str]:
    return [
        p
        for r in _TOK_RE.findall(text.lower())
        for p in (r, *re.split(r"[_/-]+", r))
        if len(p) >= 2 and p not in STOPWORDS
    ]


def _tri(text: str) -> set[str]:
    s = f" {re.sub(r'[^a-z0-9]+', ' ', text.lower()).strip()} "
    return (
        ({s} if s.strip() else set()) if len(s) < 3 else {s[i : i + 3] for i in range(len(s) - 2)}
    )


def _corpus(
    tickets: dict[str, Ticket],
) -> tuple[dict[str, list[str]], Counter[str], dict[str, set[str]]]:
    docs = {
        k: _tokens(t.title) * 2
        + _tokens(" ".join(t.tags)) * 2
        + _tokens(" ".join(t.seams) + " " + t.body)
        for k, t in tickets.items()
    }
    df: Counter[str] = Counter()
    for toks in docs.values():
        df.update(set(toks))
    tris = {k: _tri(f"{t.title} {' '.join(t.tags)} {t.body[:240]}") for k, t in tickets.items()}
    return docs, df, tris


def _seam_map(tickets: dict[str, Ticket], only_open: bool = True) -> dict[str, list[str]]:
    by_s: dict[str, list[str]] = defaultdict(list)
    for t in tickets.values():
        if not only_open or t.status != "closed":
            for s in t.seams:
                by_s[s].append(t.id)
    return {k: sorted(v) for k, v in by_s.items()}


def _walk(start: str, adj: dict[str, list[str]]) -> list[str]:
    vis, q, out = {start}, deque([start]), []
    while q:
        for nxt in sorted(adj.get(q.popleft(), [])):
            if nxt not in vis:
                vis.add(nxt)
                out.append(nxt)
                q.append(nxt)
    return sorted(out)


def _has_pfx(seams: set[str], pfxs: tuple[str, ...]) -> bool:
    return any(s == p.rstrip("/") or s.startswith(p) for s in seams for p in pfxs)


def cmd_search(tickets: dict[str, Ticket], query: str, status: str, top: int) -> dict[str, Any]:
    pool = {
        k: t
        for k, t in tickets.items()
        if status == "all" or (status == "open") == (t.status != "closed")
    }
    docs, df, tris = _corpus(pool)
    qset, qtri, n = set(_tokens(query)), _tri(query), len(docs)
    avgdl = (sum(len(d) for d in docs.values()) / n) if n else 1.0
    bm = (
        {
            tid: sum(
                math.log((n - df[k] + 0.5) / (df[k] + 0.5) + 1.0)
                * (tf[k] * 2.5)
                / (tf[k] + 1.5 * (0.25 + 0.75 * len(toks) / avgdl))
                for k in qset
                if k in (tf := Counter(toks))
            )
            for tid, toks in docs.items()
        }
        if n and qset
        else {}
    )
    max_bm, hits = max(bm.values(), default=0.0) or 1.0, []
    for tid, t in pool.items():
        rec = (
            len(qset & set(_tokens(f"{t.title} {' '.join(t.tags)} {' '.join(t.seams)}")))
            / len(qset)
            if qset
            else 0.0
        )
        tri = len(qtri & tris[tid]) / len(qtri | tris[tid]) if qtri and tris[tid] else 0.0
        sc = round(0.60 * max(bm.get(tid, 0.0), 0.0) / max_bm + 0.25 * rec + 0.15 * tri, 4)
        if sc > 0 or not query.strip():
            hits.append(
                {
                    "id": tid,
                    "score": sc,
                    "status": t.status,
                    "priority": t.priority,
                    "tags": t.tags,
                    "title": t.title,
                    "seams": t.seams,
                }
            )
    hits.sort(key=lambda r: (-r["score"], r["id"]))
    return {"query": query, "status": status, "count": len(hits[:top]), "results": hits[:top]}


def cmd_cluster(
    tickets: dict[str, Ticket], threshold: float, closed_threshold: float
) -> dict[str, Any]:
    docs, df, tris = _corpus(tickets)
    n, vecs = max(len(docs), 1), {}
    for tid, toks in docs.items():
        raw = {
            k: (1.0 + math.log(c)) * (math.log((n + 1.0) / (df[k] + 1.0)) + 1.0)
            for k, c in Counter(toks).items()
        }
        norm = math.sqrt(sum(v * v for v in raw.values())) or 1.0
        vecs[tid] = {k: v / norm for k, v in raw.items()}

    def _sim(a: str, b: str) -> float:
        va, vb = (vecs[a], vecs[b]) if len(vecs[a]) <= len(vecs[b]) else (vecs[b], vecs[a])
        jac = len(tris[a] & tris[b]) / len(tris[a] | tris[b]) if tris[a] and tris[b] else 0.0
        return round(0.65 * sum(v * vb[k] for k, v in va.items() if k in vb) + 0.35 * jac, 4)

    open_ids = sorted(k for k, t in tickets.items() if t.status != "closed")
    closed_ids = sorted(k for k, t in tickets.items() if t.status == "closed")
    pairs, adj = [], defaultdict(set)
    for i, a in enumerate(open_ids):
        for b in open_ids[i + 1 :]:
            if (s := _sim(a, b)) >= threshold:
                pairs.append({"a": a, "b": b, "score": s})
                adj[a].add(b)
                adj[b].add(a)
    pairs.sort(key=lambda r: (-r["score"], r["a"], r["b"]))
    seen, clusters, adj_l = set(), [], {k: list(v) for k, v in adj.items()}
    for a in open_ids:
        if a not in seen and a in adj:
            mems = sorted([a, *_walk(a, adj_l)])
            seen.update(mems)
            clusters.append({"members": mems, "titles": {m: tickets[m].title for m in mems}})
    closed = sorted(
        (
            {"open_id": o, "closed_id": c, "score": s, "closed_title": tickets[c].title}
            for o in open_ids
            for c in closed_ids
            if (s := _sim(o, c)) >= closed_threshold
        ),
        key=lambda r: (-r["score"], r["open_id"], r["closed_id"]),
    )
    seams = {k: v for k, v in sorted(_seam_map(tickets).items()) if len(v) >= 2}
    return {
        "threshold": threshold,
        "closed_threshold": closed_threshold,
        "open_count": len(open_ids),
        "closed_count": len(closed_ids),
        "duplicate_clusters": clusters,
        "duplicate_pairs": pairs,
        "closed_matches": closed,
        "seam_clusters": seams,
    }


def cmd_seams(tickets: dict[str, Ticket], min_tickets: int, limit: int) -> dict[str, Any]:
    rows = sorted(
        (
            {"seam": s, "count": len(ids), "tickets": ids}
            for s, ids in _seam_map(tickets).items()
            if len(ids) >= min_tickets
        ),
        key=lambda r: (-r["count"], r["seam"]),
    )
    return {"min_tickets": min_tickets, "count": len(rows[:limit]), "seams": rows[:limit]}


def cmd_impact(tickets: dict[str, Ticket], tid: str) -> tuple[dict[str, Any], int]:
    t = tickets.get(tid)
    if t is None:
        return {"error": f"ticket not found: {tid}"}, 1
    rev: dict[str, list[str]] = defaultdict(list)
    for k, tk in tickets.items():
        for dep in tk.deps:
            rev[dep].append(k)
    t_deps, t_rev = _walk(tid, {k: list(v.deps) for k, v in tickets.items()}), _walk(tid, rev)
    by_s = _seam_map(tickets, only_open=False)
    snb = sorted({o for s in t.seams for o in by_s.get(s, []) if o != tid})
    union = {
        s
        for r in {tid, *t.deps, *rev.get(tid, []), *t.links, *snb}
        if r in tickets
        for s in tickets[r].seams
    }
    alerts = [
        {"boundary": lb, "left": list(lf), "right": list(rt)}
        for lb, lf, rt in CROSS_POD_RULES
        if _has_pfx(union, lf) and _has_pfx(union, rt)
    ]
    prios = [
        tk.priority
        for r in t_rev
        if (tk := tickets.get(r)) and tk.status != "closed" and tk.priority is not None
    ]
    return {
        "id": tid,
        "status": t.status,
        "priority": t.priority,
        "direct_deps": sorted(t.deps),
        "transitive_deps": t_deps,
        "direct_dependents": sorted(rev.get(tid, [])),
        "transitive_dependents": t_rev,
        "links": sorted(t.links),
        "parent": t.parent,
        "children": sorted(k for k, tk in tickets.items() if tk.parent == tid),
        "seams": t.seams,
        "seam_neighbors": snb,
        "cross_pod_alerts": alerts,
        "highest_open_dependent_priority": min(prios) if prios else None,
    }, 0


def cmd_hygiene(tickets: dict[str, Ticket]) -> dict[str, Any]:
    viol: list[dict[str, Any]] = []
    rem: list[dict[str, Any]] = []

    def _add(lst: list[dict[str, Any]], tid: str, kind: str, detail: str, **kw: Any) -> None:
        lst.append({"ticket": tid, "kind": kind, "detail": detail, **kw})

    open_t = sorted((t for t in tickets.values() if t.status != "closed"), key=lambda x: x.id)
    for t in open_t:
        if not t.tags:
            _add(viol, t.id, "missing_tags", "no tags declared")
        elif bad := sorted(tag for tag in t.tags if tag not in CANONICAL_TAGS):
            _add(viol, t.id, "non_canonical_tags", f"unknown tags: {bad}")
        if t.priority is None:
            _add(viol, t.id, "missing_priority", "priority must be 0..4")
        if not t.acceptance.strip():
            _add(viol, t.id, "missing_acceptance", "empty or missing acceptance criteria")
        for p in t.broken_paths:
            _add(viol, t.id, "broken_file_ref", f"missing in repo: {p}")
        for pat in _LEAK_PATS:
            for m in pat.finditer(t.raw_text):
                _add(viol, t.id, "home_path_leak", f"personal path: {m.group(0).strip()}")
        if _has_pfx(set(t.seams), FORK_PIN_PREFIXES):
            msg = (
                "touches functions/ or pyproject.toml — check eavs_clc fork-pin drift (b670ddbd07)"
            )
            _add(rem, t.id, "eavs_fork_pin_reminder", msg)
        if t.priority in (0, 1):
            q, seen = deque([[t.id]]), {t.id}
            while q:
                ch = q.popleft()
                for did in sorted(tickets[ch[-1]].deps) if ch[-1] in tickets else ():
                    if did in seen or (dep := tickets.get(did)) is None or dep.status == "closed":
                        continue
                    seen.add(did)
                    nxt = [*ch, did]
                    if dep.priority is not None and dep.priority >= 2:
                        _add(
                            viol,
                            t.id,
                            "priority_inversion",
                            f"P{t.priority} depends on P{dep.priority} blocker {did} via {' -> '.join(nxt)}",
                            chain=nxt,
                        )
                    q.append(nxt)
    viol.sort(key=lambda r: (r["ticket"], r["kind"], r["detail"]))
    rem.sort(key=lambda r: (r["ticket"], r["kind"], r["detail"]))
    return {
        "open_count": len(open_t),
        "violation_count": len(viol),
        "reminder_count": len(rem),
        "violations": viol,
        "reminders": rem,
    }


def build_parser() -> argparse.ArgumentParser:
    def _c(p: argparse.ArgumentParser, sup: bool) -> argparse.ArgumentParser:
        d: Any = argparse.SUPPRESS if sup else None
        for flag, kw in (
            ("--repo-root", {"type": Path, "default": d}),
            ("--cache-dir", {"type": Path, "default": d}),
            ("--json", {"action": "store_true", "default": d if sup else False}),
        ):
            p.add_argument(flag, **kw)
        return p

    parser = _c(argparse.ArgumentParser(description="dad_data ticket triage CLI"), False)
    sub = parser.add_subparsers(dest="command", required=True)
    for n in ("sync", "hygiene"):
        _c(sub.add_parser(n), True)
    sp = _c(sub.add_parser("search"), True)
    sp.add_argument("query")
    sp.add_argument("--status", choices=("open", "closed", "all"), default="all")
    sp.add_argument("--top", type=int, default=10)
    cp = _c(sub.add_parser("cluster"), True)
    cp.add_argument("--threshold", type=float, default=0.35)
    cp.add_argument("--closed-threshold", type=float, default=0.35)
    sm = _c(sub.add_parser("seams"), True)
    sm.add_argument("--min-tickets", type=int, default=2)
    sm.add_argument("--limit", type=int, default=30)
    _c(sub.add_parser("impact"), True).add_argument("ticket_id")
    return parser


def _fmt(cmd: str, d: dict[str, Any]) -> str:
    if cmd == "sync":
        return f"sync: {d['ticket_count']} ({d['open_count']} open, {d['closed_count']} closed) [reused={d['reused']} parsed={d['parsed']} removed={d['removed']} recovered={d['cache_recovered']}]"
    if cmd == "cluster":
        return f"cluster: {len(d['duplicate_clusters'])} dup(s), {len(d['closed_matches'])} closed, {len(d['seam_clusters'])} seam(s)"
    if cmd == "impact":
        al = ", ".join(a["boundary"] for a in d.get("cross_pod_alerts", ())) or "none"
        return (
            f"error: {d['error']}"
            if "error" in d
            else f"impact {d['id']}: deps={len(d['transitive_deps'])} dep_by={len(d['transitive_dependents'])} seams={len(d['seams'])} cross_pod={al}"
        )
    if cmd == "search":
        hdr = f"search ({d['status']}): {d['count']} hit(s) for {d['query']!r}"
        body = [
            f"  {r['score']:.4f} {r['id']} [{r['status']}] P{r['priority']} {r['title']}"
            for r in d["results"]
        ]
    elif cmd == "seams":
        hdr = f"seams (>={d['min_tickets']}): {d['count']}"
        body = [f"  {r['count']:>2} {r['seam']} {','.join(r['tickets'])}" for r in d["seams"]]
    else:
        hdr = f"hygiene: {d['open_count']} open, {d['violation_count']} violation(s), {d['reminder_count']} reminder(s)"
        body = [f"  [violation] {v['ticket']} {v['kind']}: {v['detail']}" for v in d["violations"]]
        body += [f"  [reminder]  {r['ticket']} {r['kind']}: {r['detail']}" for r in d["reminders"]]
    return "\n".join([hdr, *body])


def main(argv: list[str] | None = None) -> int:
    a = build_parser().parse_args(argv)
    tks, stats = sync_tickets((a.repo_root or Path.cwd()).resolve(), a.cache_dir)
    rc = 0
    if a.command == "sync":
        pl: dict[str, Any] = stats
    elif a.command == "search":
        pl = cmd_search(tks, a.query, a.status, a.top)
    elif a.command == "cluster":
        pl = cmd_cluster(tks, a.threshold, a.closed_threshold)
    elif a.command == "seams":
        pl = cmd_seams(tks, a.min_tickets, a.limit)
    elif a.command == "impact":
        pl, rc = cmd_impact(tks, a.ticket_id)
    else:
        pl = cmd_hygiene(tks)
    print(json.dumps(pl, indent=2, sort_keys=True) if a.json else _fmt(a.command, pl))
    return rc


if __name__ == "__main__":
    sys.exit(main())
