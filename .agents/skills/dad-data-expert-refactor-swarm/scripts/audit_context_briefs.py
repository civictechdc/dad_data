#!/usr/bin/env python3
"""Pure-stdlib structural audit for dad_data guides and `docs/context/` briefs.

Zero third-party dependencies (`python3 -S -B` safe). Verifies:
  1. `docs/CODE_STYLE.md`, `docs/TEST_PLANNING.md`, `docs/DOC_STANDARD.md`,
     `docs/DATA_GUIDELINES.md`, and `docs/DESIGN_GUIDELINES.md` exist, stay
     <= 220 lines, and are referenced in `CLAUDE.md` and `AGENTS.md`.
  2. `AGENTS.md` (<= 200 lines), `CLAUDE.md` (<= 60 lines),
     `docs/context/INDEX.md` (<= 80 lines), `docs/context/TRADEOFFS.md`
     (<= 250 lines), `docs/context/SWARM_MISSION.md` (<= 180 lines), and every
     `docs/context/<area>.md` brief (<= 250 lines; all 7 required domain briefs
     present and every brief linked in `INDEX.md`) conform to the brief contract.
  3. Every domain or specialist brief includes a non-empty commit SHA after
     `Last verified commit:` (>= 7 hex chars), the exact 6 `##` headings in
     `DOC_STANDARD.md` order (no missing or extra `##` sections), and a
     `## Mental Model` body of 1..15 non-empty lines (including subheadings).
  4. All local Markdown links (outside fenced/inline code) stay inside
     `--repo-root` and resolve on disk (including `#anchor` headings). Every
     backticked `file:symbol` or `file:line-range` anchor (`.py`, `.ts`, `.tsx`,
     `.sql`, `.json`, `.csv`) resolves on disk with valid line ranges; `.py`,
     `.ts`, and `.tsx` anchors also verify well-formed symbols (stripping
     trailing `(...)` call suffixes; external `$HOME/` / `eavs_clc/` refs skipped).
  5. Zero literal local home-path or tilde-home leaks.

Exit codes:
  0: PASS (zero violations)
  1: AUDIT_VIOLATIONS
  2: USAGE_OR_MISSING_ROOT
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import re
import sys

__all__ = [
    "DOMAIN_BRIEFS",
    "EXIT_PASS",
    "EXIT_USAGE_ERROR",
    "EXIT_VIOLATIONS",
    "PINNED_GUIDES",
    "REQUIRED_HEADINGS",
    "Violation",
    "audit_repo",
    "main",
]

EXIT_PASS = 0
EXIT_VIOLATIONS = 1
EXIT_USAGE_ERROR = 2

REPO_ROOT = Path(__file__).resolve().parents[4]

PINNED_GUIDES: tuple[str, ...] = (
    "docs/CODE_STYLE.md",
    "docs/TEST_PLANNING.md",
    "docs/DOC_STANDARD.md",
    "docs/DATA_GUIDELINES.md",
    "docs/DESIGN_GUIDELINES.md",
)

ROOT_DOC_LIMITS: tuple[tuple[str, int], ...] = (
    ("AGENTS.md", 200),
    ("CLAUDE.md", 60),
)

CONTEXT_DOC_LIMITS: tuple[tuple[str, int], ...] = (
    ("docs/context/INDEX.md", 80),
    ("docs/context/TRADEOFFS.md", 250),
    ("docs/context/SWARM_MISSION.md", 180),
)

DOMAIN_BRIEFS: tuple[str, ...] = (
    "docs/context/ingestion.md",
    "docs/context/answers.md",
    "docs/context/tools.md",
    "docs/context/site.md",
    "docs/context/quality-publish.md",
    "docs/context/eavs-upstream.md",
    "docs/context/devops-infra.md",
)

REQUIRED_HEADINGS: tuple[str, ...] = (
    "Mental Model",
    "Architecture & Key Anchors",
    "Invariants & Gotchas",
    "DI Seams & Test Surface",
    "Prior Decisions & Tradeoffs",
    "Refactor Backlog",
)

GUIDE_LINE_LIMIT = 220
BRIEF_LINE_LIMIT = 250
MENTAL_MODEL_LINE_LIMIT = 15

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
_BACKTICK_RE = re.compile(r"`([^`\n]+)`")
_CODE_EXTS = ("py", "ts", "tsx", "sql", "json", "csv")
_SYM_EXTS = frozenset({"py", "ts", "tsx"})
_ANCHOR_RE = re.compile(
    r"^(?P<path>[A-Za-z0-9_./-]+\.(?:" + "|".join(_CODE_EXTS) + r")):(?P<sym>.+)$"
)
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_DOTTED_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+$")
_CALL_SUFFIX_RE = re.compile(r"\([^()]*\)$")
_LINE_RANGE_RE = re.compile(r"^L?(\d+)(?:-L?(\d+))?$")
_LINE_LIST_RE = re.compile(r"^L?\d+(?:-L?\d+)?(?:,L?\d+(?:-L?\d+)?)*$")
_COMMIT_STAMP_RE = re.compile(
    r"last[ \t]+verified[ \t]+commit[ \t]*:[* \t`]*([0-9a-f]{7,40})\b",
    re.IGNORECASE,
)

# Build home-path regexes dynamically so this file contains zero literal leaks.
_LEAK_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("abs-users-path", re.compile("/" + "users" + r"/[A-Za-z0-9._-]+", re.IGNORECASE)),
    ("abs-home-path", re.compile("/" + "home" + r"/[A-Za-z0-9._-]+", re.IGNORECASE)),
    ("tilde-home-path", re.compile(r"(?<![A-Za-z0-9._-])" + "~" + "/")),
)

_SKIP_LINK_PREFIXES = ("http://", "https://", "mailto:", "sidecar://", "conversation://")
_SKIP_ANCHOR_PREFIXES = ("$HOME/", "eavs_clc/", "external:", "out/", "scratch/", "urn:")


@dataclass(frozen=True)
class Violation:
    code: str
    path: str
    message: str


def _rel_label(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def _iter_fence_states(text: str) -> list[tuple[str, bool]]:
    """Return `(line, inside_fence)` for each line, tracking ``` and ~~~ blocks."""
    out: list[tuple[str, bool]] = []
    fence_char = ""
    fence_len = 0
    for line in text.splitlines():
        match = _FENCE_RE.match(line)
        if not fence_char:
            if match is not None:
                marker = match.group(1)
                fence_char = marker[0]
                fence_len = len(marker)
                out.append((line, True))
                continue
            out.append((line, False))
        else:
            out.append((line, True))
            stripped = line.strip()
            if len(stripped) >= fence_len and set(stripped) == {fence_char}:
                fence_char = ""
                fence_len = 0
    return out


def _gh_slugs(text: str) -> set[str]:
    slugs: set[str] = set()
    counts: dict[str, int] = {}
    for line, in_fence in _iter_fence_states(text):
        if in_fence:
            continue
        match = _HEADING_RE.match(line)
        if match is None:
            continue
        title = re.sub(r"`([^`]*)`", r"\1", match.group(2)).strip().lower()
        title = re.sub(r"[^\w\s-]", "", title)
        base = title.replace(" ", "-")
        seen = counts.get(base, 0)
        counts[base] = seen + 1
        slugs.add(base if seen == 0 else f"{base}-{seen}")
    return slugs


def _check_leaks(rel: str, text: str) -> list[Violation]:
    issues: list[Violation] = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        for label, pat in _LEAK_PATTERNS:
            if pat.search(line):
                issues.append(
                    Violation(
                        code="leak-pattern",
                        path=rel,
                        message=f"line {line_no} matched forbidden {label}",
                    )
                )
    return issues


def _skip_backtick_span(line: str, pos: int) -> int:
    """If `line[pos]` starts a balanced inline code span, return index after it; else pos + 1."""
    end = pos
    while end < len(line) and line[end] == "`":
        end += 1
    delim = line[pos:end]
    close = line.find(delim, end)
    return close + len(delim) if close != -1 else end


def _iter_markdown_links(text: str) -> list[str]:
    """Extract Markdown link targets from unfenced lines in linear O(N) time."""
    targets: list[str] = []
    for line, in_fence in _iter_fence_states(text):
        if in_fence:
            continue
        i = 0
        n = len(line)
        while i < n:
            ch = line[i]
            if ch == "`":
                i = _skip_backtick_span(line, i)
                continue
            if ch == "[":
                j = i + 1
                while j < n and line[j] != "]":
                    if line[j] == "`":
                        j = _skip_backtick_span(line, j)
                    else:
                        j += 1
                if j < n and j > i + 1 and j + 1 < n and line[j + 1] == "(":
                    close_paren = line.find(")", j + 2)
                    if close_paren != -1:
                        targets.append(line[j + 2 : close_paren])
                        i = close_paren + 1
                        continue
            i += 1
    return targets


def _check_links(
    doc_path: Path,
    rel: str,
    text: str,
    root: Path,
    slug_cache: dict[Path, set[str]],
) -> list[Violation]:
    issues: list[Violation] = []
    for raw_target in _iter_markdown_links(text):
        target = raw_target.strip()
        if target.startswith(_SKIP_LINK_PREFIXES):
            continue
        path_part, _, frag = target.partition("#")
        dest = (doc_path.parent / path_part).resolve() if path_part else doc_path.resolve()
        if not dest.is_relative_to(root):
            issues.append(
                Violation("link-outside-repo", rel, f"link escapes repo root: {target!r}")
            )
            continue
        if not dest.exists():
            issues.append(Violation("broken-link", rel, f"target not found: {target!r}"))
            continue
        if frag and dest.is_file():
            slugs = slug_cache.get(dest)
            if slugs is None:
                slugs = _gh_slugs(dest.read_text(encoding="utf-8", errors="replace"))
                slug_cache[dest] = slugs
            if frag not in slugs:
                issues.append(Violation("broken-anchor", rel, f"heading not found: {target!r}"))
    return issues


def _is_skipped_anchor(token: str) -> bool:
    if token.startswith(_SKIP_ANCHOR_PREFIXES):
        return True
    if any(ch in token for ch in ("<", ">", "*", "?", "{", "}")):
        return True
    if "://" in token:
        return True
    stripped = _CALL_SUFFIX_RE.sub("", token)
    if any(ch in stripped for ch in (" ", "\t")):
        return True
    return "..." in stripped


def _check_code_anchors(
    rel: str,
    text: str,
    root: Path,
    file_cache: dict[Path, str],
) -> list[Violation]:
    issues: list[Violation] = []
    unfenced = "\n".join(line for line, in_fence in _iter_fence_states(text) if not in_fence)
    for token in _BACKTICK_RE.findall(unfenced):
        if _is_skipped_anchor(token):
            continue
        match = _ANCHOR_RE.match(token)
        if match is None:
            continue
        anchor_path = match.group("path")
        raw_symbol = match.group("sym").strip()
        symbol = _CALL_SUFFIX_RE.sub("", raw_symbol).strip()
        dest = (root / anchor_path).resolve()
        if not dest.is_relative_to(root) or not dest.is_file():
            issues.append(
                Violation(
                    "missing-anchor-file",
                    rel,
                    f"backticked anchor file not found: {token!r}",
                )
            )
            continue
        ext = dest.suffix.lstrip(".").lower()
        if _LINE_LIST_RE.match(raw_symbol):
            body = file_cache.get(dest)
            if body is None:
                body = dest.read_text(encoding="utf-8", errors="replace")
                file_cache[dest] = body
            total_lines = len(body.splitlines())
            for part in raw_symbol.split(","):
                line_match = _LINE_RANGE_RE.match(part)
                assert line_match is not None
                start_line = int(line_match.group(1))
                end_line = int(line_match.group(2) or line_match.group(1))
                if start_line < 1 or end_line < start_line or end_line > total_lines:
                    issues.append(
                        Violation(
                            "missing-anchor-line",
                            rel,
                            f"anchor line range {start_line}..{end_line} out of range "
                            f"(1..{total_lines}): {token!r}",
                        )
                    )
            continue
        if ext not in _SYM_EXTS:
            continue
        if not (_IDENT_RE.match(symbol) or _DOTTED_IDENT_RE.match(symbol)):
            issues.append(
                Violation(
                    "invalid-anchor-symbol",
                    rel,
                    f"malformed code anchor symbol {raw_symbol!r} in {token!r}",
                )
            )
            continue
        body = file_cache.get(dest)
        if body is None:
            body = dest.read_text(encoding="utf-8", errors="replace")
            file_cache[dest] = body
        leaf = symbol.rsplit(".", maxsplit=1)[-1]
        if not re.search(rf"\b{re.escape(leaf)}\b", body):
            issues.append(
                Violation(
                    "missing-anchor-symbol",
                    rel,
                    f"symbol {symbol!r} not found in {anchor_path}",
                )
            )
    return issues


def _mental_model_line_count(text: str) -> int | None:
    in_section = False
    section_level = 0
    count = 0
    for line, in_fence in _iter_fence_states(text):
        match = None if in_fence else _HEADING_RE.match(line)
        if match is not None:
            level = len(match.group(1))
            heading = match.group(2).strip()
            if in_section and level <= section_level:
                break
            if level == 2 and heading.lower() == "mental model":
                in_section = True
                section_level = level
                continue
        if in_section and line.strip():
            count += 1
    return count if in_section else None


def _audit_doc_common(
    path: Path,
    rel: str,
    limit: int,
    too_long_code: str,
    root: Path,
    slug_cache: dict[Path, set[str]],
    file_cache: dict[Path, str],
) -> tuple[str, list[Violation]]:
    text = path.read_text(encoding="utf-8")
    issues: list[Violation] = []
    n_lines = len(text.splitlines())
    if n_lines > limit:
        issues.append(Violation(too_long_code, rel, f"{n_lines} lines exceeds limit {limit}"))
    issues.extend(_check_links(path, rel, text, root, slug_cache))
    issues.extend(_check_code_anchors(rel, text, root, file_cache))
    issues.extend(_check_leaks(rel, text))
    return text, issues


def _collect_brief_paths(root: Path) -> list[str]:
    seen = set(DOMAIN_BRIEFS)
    paths = list(DOMAIN_BRIEFS)
    ctx_dir = root / "docs" / "context"
    reserved = {Path(rel).name for rel, _ in CONTEXT_DOC_LIMITS}
    if ctx_dir.is_dir():
        for entry in sorted(ctx_dir.glob("*.md")):
            if entry.name in reserved:
                continue
            rel = _rel_label(entry, root)
            if rel not in seen:
                paths.append(rel)
                seen.add(rel)
    return paths


def _audit_brief(
    path: Path,
    rel: str,
    root: Path,
    slug_cache: dict[Path, set[str]],
    file_cache: dict[Path, str],
) -> list[Violation]:
    text, issues = _audit_doc_common(
        path, rel, BRIEF_LINE_LIMIT, "brief-too-long", root, slug_cache, file_cache
    )
    if not _COMMIT_STAMP_RE.search(text):
        issues.append(
            Violation(
                "missing-commit-stamp",
                rel,
                "missing 'Last verified commit:' header with >= 7-char hex SHA",
            )
        )
    h2_list = [
        match.group(2).strip().lower()
        for line, in_fence in _iter_fence_states(text)
        if not in_fence
        and (match := _HEADING_RE.match(line)) is not None
        and len(match.group(1)) == 2
    ]
    h2_set = set(h2_list)
    required_lower = [req.lower() for req in REQUIRED_HEADINGS]
    required_set = set(required_lower)
    for required in REQUIRED_HEADINGS:
        if required.lower() not in h2_set:
            issues.append(
                Violation("missing-section", rel, f"missing required heading '## {required}'")
            )
    for extra in h2_list:
        if extra not in required_set:
            issues.append(
                Violation("unexpected-section", rel, f"unexpected ## heading '## {extra}'")
            )
    present_expected = [req for req in required_lower if req in h2_set]
    present_actual = [h for h in h2_list if h in required_set]
    if present_actual != present_expected:
        issues.append(
            Violation(
                "section-order",
                rel,
                "required ## headings must appear in exact DOC_STANDARD.md order: "
                + " -> ".join(REQUIRED_HEADINGS),
            )
        )
    mm_lines = _mental_model_line_count(text)
    if mm_lines is not None and mm_lines < 1:
        issues.append(
            Violation(
                "mental-model-empty",
                rel,
                "## Mental Model must have at least 1 non-empty line",
            )
        )
    elif mm_lines is not None and mm_lines > MENTAL_MODEL_LINE_LIMIT:
        issues.append(
            Violation(
                "mental-model-too-long",
                rel,
                f"## Mental Model has {mm_lines} non-empty lines (limit {MENTAL_MODEL_LINE_LIMIT})",
            )
        )
    return issues


def audit_repo(repo_root: Path = REPO_ROOT) -> tuple[list[str], list[Violation]]:
    """Audit guides and `docs/context/` briefs; return (checked_files, violations)."""
    root = repo_root.resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"Repository root directory not found: {root}")

    checked: list[str] = []
    violations: list[Violation] = []
    slug_cache: dict[Path, set[str]] = {}
    file_cache: dict[Path, str] = {}

    root_texts: dict[str, str | None] = {}
    for rel, limit in ROOT_DOC_LIMITS:
        path = root / rel
        if not path.is_file():
            violations.append(Violation("missing-root-doc", rel, f"{rel} not found"))
            root_texts[rel] = None
            continue
        checked.append(rel)
        text, doc_issues = _audit_doc_common(
            path, rel, limit, "root-doc-too-long", root, slug_cache, file_cache
        )
        root_texts[rel] = text
        violations.extend(doc_issues)
    agents_text = root_texts["AGENTS.md"]
    claude_text = root_texts["CLAUDE.md"]

    for rel in PINNED_GUIDES:
        path = root / rel
        if not path.is_file():
            violations.append(Violation("missing-guide", rel, f"{rel} not found"))
            continue
        checked.append(rel)
        _, doc_issues = _audit_doc_common(
            path, rel, GUIDE_LINE_LIMIT, "guide-too-long", root, slug_cache, file_cache
        )
        violations.extend(doc_issues)
        if claude_text is not None and f"@{rel}" not in claude_text:
            violations.append(Violation("unpinned-in-claude", "CLAUDE.md", f"missing @{rel} pin"))
        if agents_text is not None and rel not in agents_text:
            violations.append(
                Violation("unlinked-in-agents", "AGENTS.md", f"missing link to {rel}")
            )

    context_texts: dict[str, str | None] = {}
    for rel, limit in CONTEXT_DOC_LIMITS:
        path = root / rel
        if not path.is_file():
            violations.append(Violation("missing-context-doc", rel, f"{rel} not found"))
            context_texts[rel] = None
            continue
        checked.append(rel)
        text, doc_issues = _audit_doc_common(
            path, rel, limit, "context-doc-too-long", root, slug_cache, file_cache
        )
        context_texts[rel] = text
        violations.extend(doc_issues)
    index_text = context_texts.get("docs/context/INDEX.md")

    if claude_text is not None and "docs/context/INDEX.md" not in claude_text:
        violations.append(
            Violation("unlinked-in-claude", "CLAUDE.md", "missing docs/context/INDEX.md")
        )
    if agents_text is not None and "docs/context/INDEX.md" not in agents_text:
        violations.append(
            Violation("unlinked-in-agents", "AGENTS.md", "missing docs/context/INDEX.md")
        )

    brief_rels = _collect_brief_paths(root)
    for rel in brief_rels:
        path = root / rel
        if not path.is_file():
            violations.append(Violation("missing-domain-brief", rel, f"{rel} not found"))
            continue
        checked.append(rel)
        violations.extend(_audit_brief(path, rel, root, slug_cache, file_cache))
        if index_text is not None and f"({path.name})" not in index_text:
            violations.append(
                Violation(
                    "unindexed-brief",
                    "docs/context/INDEX.md",
                    f"missing link to {path.name}",
                )
            )

    return checked, violations


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Audit dad_data pinned guides and docs/context/ shared actor briefs."
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=REPO_ROOT,
        help="Repository root to audit (default: dad_data root).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        help="Emit machine-readable JSON output.",
    )
    args = parser.parse_args(argv)
    try:
        checked, violations = audit_repo(args.repo_root)
    except (OSError, ValueError) as exc:
        if args.json_output:
            sys.stdout.write(
                json.dumps({"status": "error", "error": str(exc), "violations": []}, indent=2)
                + "\n"
            )
        else:
            sys.stderr.write(f"audit-context-briefs: USAGE_OR_MISSING_ROOT: {exc}\n")
        return EXIT_USAGE_ERROR

    if args.json_output:
        payload = {
            "status": "fail" if violations else "pass",
            "repo_root": str(args.repo_root.resolve()),
            "checked_files": checked,
            "violations": [asdict(v) for v in violations],
        }
        sys.stdout.write(json.dumps(payload, indent=2) + "\n")
        return EXIT_VIOLATIONS if violations else EXIT_PASS

    if violations:
        for item in violations:
            sys.stderr.write(f"audit-context-briefs: [{item.code}] {item.path}: {item.message}\n")
        sys.stderr.write(f"audit-context-briefs: FAILED ({len(violations)} violation(s))\n")
        return EXIT_VIOLATIONS

    sys.stdout.write(f"audit-context-briefs: PASS ({len(checked)} files verified, 0 violations)\n")
    return EXIT_PASS


if __name__ == "__main__":
    raise SystemExit(main())
