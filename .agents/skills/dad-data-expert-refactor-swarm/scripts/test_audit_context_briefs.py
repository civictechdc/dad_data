#!/usr/bin/env python3
"""Unit tests and planted negative controls for `audit_context_briefs.py`."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import audit_context_briefs as acb

REAL_REPO_ROOT = Path(__file__).resolve().parents[4]


def _valid_brief(title: str, symbol_anchor: str = "`sample.py:hello_world`") -> str:
    return "\n".join(
        [
            f"# {title}",
            "",
            "- **Last verified commit:** `8fceea0`",
            "",
            "## Mental Model",
            "Single cohesive component for testing.",
            "",
            "## Architecture & Key Anchors",
            f"- Entry: {symbol_anchor}",
            "- External: `$HOME/Work/eavs_clc/eavs/fips.py:normalize_fips_series`",
            "",
            "## Invariants & Gotchas",
            "- Fail closed on missing inputs.",
            "",
            "## DI Seams & Test Surface",
            "- Pure unit tests via `sample.py`.",
            "",
            "## Prior Decisions & Tradeoffs",
            "- Keep stdlib only.",
            "",
            "## Refactor Backlog",
            "- None currently.",
            "",
        ]
    )


def _seed_valid_repo(root: Path) -> None:
    (root / "docs" / "context").mkdir(parents=True)
    (root / "sample.py").write_text("def hello_world() -> int:\n    return 1\n", encoding="utf-8")
    (root / "sample.ts").write_text("export function readFeed() { return 1; }\n", encoding="utf-8")
    (root / "CLAUDE.md").write_text(
        "@docs/CODE_STYLE.md\n"
        "@docs/TEST_PLANNING.md\n"
        "@docs/DOC_STANDARD.md\n"
        "@docs/DATA_GUIDELINES.md\n"
        "See docs/context/INDEX.md.\n",
        encoding="utf-8",
    )
    (root / "AGENTS.md").write_text(
        "docs/CODE_STYLE.md\n"
        "docs/TEST_PLANNING.md\n"
        "docs/DOC_STANDARD.md\n"
        "docs/DATA_GUIDELINES.md\n"
        "docs/context/INDEX.md\n",
        encoding="utf-8",
    )
    for rel in acb.PINNED_GUIDES:
        (root / rel).write_text(f"# {rel}\n\nConcise guide.\n", encoding="utf-8")
    (root / "docs" / "context" / "INDEX.md").write_text(
        "# Index\n\n- [Ingestion](ingestion.md)\n", encoding="utf-8"
    )
    (root / "docs" / "context" / "TRADEOFFS.md").write_text(
        "# Tradeoffs\n\nCross-pod notes.\n", encoding="utf-8"
    )
    (root / "docs" / "context" / "SWARM_MISSION.md").write_text(
        "# Mission\n\nRoster charter.\n", encoding="utf-8"
    )
    for rel in acb.DOMAIN_BRIEFS:
        name = Path(rel).stem
        (root / rel).write_text(_valid_brief(name), encoding="utf-8")


class AuditContextBriefsTest(unittest.TestCase):
    def test_real_dad_data_repo_passes(self) -> None:
        _, violations = acb.audit_repo(REAL_REPO_ROOT)
        self.assertEqual(violations, [], f"unexpected violations: {violations}")

    def test_synthetic_valid_repo_passes_and_json_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_valid_repo(root)
            checked, violations = acb.audit_repo(root)
            self.assertEqual(violations, [])
            self.assertEqual(len(checked), 15)
            missing_rc = acb.main(["--repo-root", str(root / "does-not-exist")])
            self.assertEqual(missing_rc, acb.EXIT_USAGE_ERROR)

    def test_negative_brief_too_long(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_valid_repo(root)
            brief = root / "docs" / "context" / "ingestion.md"
            brief.write_text(
                brief.read_text(encoding="utf-8") + "\n".join(["line"] * 240) + "\n",
                encoding="utf-8",
            )
            _, violations = acb.audit_repo(root)
            codes = {v.code for v in violations}
            self.assertIn("brief-too-long", codes)

    def test_negative_mental_model_too_long(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_valid_repo(root)
            brief = root / "docs" / "context" / "answers.md"
            body = brief.read_text(encoding="utf-8").replace(
                "Single cohesive component for testing.",
                "\n".join(f"Line {i}" for i in range(1, 17)),
            )
            brief.write_text(body, encoding="utf-8")
            _, violations = acb.audit_repo(root)
            self.assertIn("mental-model-too-long", {v.code for v in violations})

    def test_negative_missing_required_heading(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_valid_repo(root)
            brief = root / "docs" / "context" / "tools.md"
            body = brief.read_text(encoding="utf-8").replace("## Refactor Backlog", "## Notes")
            brief.write_text(body, encoding="utf-8")
            _, violations = acb.audit_repo(root)
            self.assertIn("missing-section", {v.code for v in violations})

    def test_negative_missing_commit_stamp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_valid_repo(root)
            brief = root / "docs" / "context" / "site.md"
            body = brief.read_text(encoding="utf-8").replace(
                "- **Last verified commit:** `8fceea0`\n", ""
            )
            brief.write_text(body, encoding="utf-8")
            _, violations = acb.audit_repo(root)
            self.assertIn("missing-commit-stamp", {v.code for v in violations})

    def test_negative_empty_commit_stamp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_valid_repo(root)
            brief = root / "docs" / "context" / "site.md"
            body = brief.read_text(encoding="utf-8").replace(
                "- **Last verified commit:** `8fceea0`", "- **Last verified commit:**"
            )
            brief.write_text(body, encoding="utf-8")
            _, violations = acb.audit_repo(root)
            self.assertIn("missing-commit-stamp", {v.code for v in violations})

    def test_negative_empty_mental_model(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_valid_repo(root)
            brief = root / "docs" / "context" / "answers.md"
            body = brief.read_text(encoding="utf-8").replace(
                "Single cohesive component for testing.\n", ""
            )
            brief.write_text(body, encoding="utf-8")
            _, violations = acb.audit_repo(root)
            self.assertIn("mental-model-empty", {v.code for v in violations})

    def test_negative_reversed_section_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_valid_repo(root)
            brief = root / "docs" / "context" / "tools.md"
            body = brief.read_text(encoding="utf-8")
            body = body.replace(
                "## Prior Decisions & Tradeoffs\n- Keep stdlib only.\n\n"
                "## Refactor Backlog\n- None currently.\n",
                "## Refactor Backlog\n- None currently.\n\n"
                "## Prior Decisions & Tradeoffs\n- Keep stdlib only.\n",
            )
            brief.write_text(body, encoding="utf-8")
            _, violations = acb.audit_repo(root)
            self.assertIn("section-order", {v.code for v in violations})

    def test_negative_invalid_line_range_and_call_anchor(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_valid_repo(root)
            brief = root / "docs" / "context" / "ingestion.md"
            brief.write_text(
                _valid_brief(
                    "ingestion",
                    "`sample.py:L0-L1` and `sample.py:L2-L1` and `sample.py:nonexistent(a, b)`",
                ),
                encoding="utf-8",
            )
            _, violations = acb.audit_repo(root)
            line_hits = [v for v in violations if v.code == "missing-anchor-line"]
            sym_hits = [v for v in violations if v.code == "missing-anchor-symbol"]
            self.assertEqual(len(line_hits), 2)
            self.assertEqual(len(sym_hits), 1)
            self.assertIn("nonexistent", sym_hits[0].message)

    def test_negative_root_docs_line_limits_and_leaks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_valid_repo(root)
            planted = "/" + "Users" + "/alice/secret"
            agents = root / "AGENTS.md"
            agents.write_text(
                agents.read_text(encoding="utf-8") + "\n".join(["line"] * 200) + f"\n{planted}\n",
                encoding="utf-8",
            )
            claude = root / "CLAUDE.md"
            claude.write_text(
                claude.read_text(encoding="utf-8") + "\n".join(["line"] * 60) + f"\n{planted}\n",
                encoding="utf-8",
            )
            _, violations = acb.audit_repo(root)
            too_long = {v.path for v in violations if v.code == "root-doc-too-long"}
            leaks = {v.path for v in violations if v.code == "leak-pattern"}
            self.assertEqual(too_long, {"AGENTS.md", "CLAUDE.md"})
            self.assertEqual(leaks, {"AGENTS.md", "CLAUDE.md"})

    def test_negative_broken_markdown_link(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_valid_repo(root)
            index = root / "docs" / "context" / "INDEX.md"
            index.write_text("# Index\n\n- [Ghost](nonexistent.md)\n", encoding="utf-8")
            _, violations = acb.audit_repo(root)
            self.assertIn("broken-link", {v.code for v in violations})

    def test_negative_missing_anchor_file_and_symbol(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_valid_repo(root)
            brief = root / "docs" / "context" / "quality-publish.md"
            brief.write_text(
                _valid_brief("quality-publish", "`ghost.py:fn` and `sample.ts:missingExport`"),
                encoding="utf-8",
            )
            _, violations = acb.audit_repo(root)
            codes = {v.code for v in violations}
            self.assertIn("missing-anchor-file", codes)
            self.assertIn("missing-anchor-symbol", codes)

    def test_negative_personal_home_path_leak(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_valid_repo(root)
            planted = "/" + "Users" + "/alice/work/secret"
            planted_tilde = "~" + "/.cargo/bin/docspec"
            brief = root / "docs" / "context" / "eavs-upstream.md"
            brief.write_text(
                brief.read_text(encoding="utf-8") + f"\n{planted}\n{planted_tilde}\n",
                encoding="utf-8",
            )
            _, violations = acb.audit_repo(root)
            leak_hits = [v for v in violations if v.code == "leak-pattern"]
            self.assertEqual(len(leak_hits), 2)

    def test_negative_guide_too_long(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_valid_repo(root)
            guide = root / "docs" / "CODE_STYLE.md"
            guide.write_text("\n".join(["rule"] * 221) + "\n", encoding="utf-8")
            _, violations = acb.audit_repo(root)
            self.assertIn("guide-too-long", {v.code for v in violations})

    def test_json_output_exit_code_on_violation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_valid_repo(root)
            (root / "docs" / "DOC_STANDARD.md").unlink()
            from contextlib import redirect_stdout
            import io

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = acb.main(["--repo-root", str(root), "--json"])
            self.assertEqual(rc, acb.EXIT_VIOLATIONS)
            payload = json.loads(buf.getvalue())
            self.assertEqual(payload["status"], "fail")
            self.assertIn("missing-guide", {v["code"] for v in payload["violations"]})


if __name__ == "__main__":
    unittest.main()
