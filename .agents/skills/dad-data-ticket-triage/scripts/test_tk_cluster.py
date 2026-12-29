"""Unit tests for the pure-stdlib dad_data tk_cluster.py CLI."""

from __future__ import annotations

from contextlib import redirect_stdout
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

SCRIPT_PATH = Path(__file__).with_name("tk_cluster.py")
_SPEC = importlib.util.spec_from_file_location("tk_cluster", SCRIPT_PATH)
assert _SPEC and _SPEC.loader
tk_cluster = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = tk_cluster
_SPEC.loader.exec_module(tk_cluster)


def _write_ticket(
    repo: Path,
    tid: str,
    *,
    status: str = "open",
    priority: int | str | None = 2,
    tags: list[str] | None = None,
    deps: list[str] | None = None,
    links: list[str] | None = None,
    parent: str = "",
    title: str = "Sample ticket",
    body: str = "Improves data reliability for analysts.",
    acceptance: str = "- [ ] Unit tests pass cleanly.",
) -> Path:
    tdir = repo / ".tickets"
    tdir.mkdir(parents=True, exist_ok=True)
    fm = [f"id: {tid}", f"status: {status}"]
    if priority is not None:
        fm.append(f"priority: {priority}")
    if tags is not None:
        fm.append(f"tags: [{', '.join(tags)}]")
    if deps:
        fm.append(f"deps: [{', '.join(deps)}]")
    if links:
        fm.append(f"links: [{', '.join(links)}]")
    if parent:
        fm.append(f"parent: {parent}")
    acc_block = f"\n## Acceptance Criteria\n\n{acceptance}\n" if acceptance is not None else ""
    content = "---\n" + "\n".join(fm) + f"\n---\n# {title}\n\n{body}\n{acc_block}"
    path = tdir / f"{tid}.md"
    path.write_text(content, encoding="utf-8")
    return path


def _make_repo(tmp: Path) -> Path:
    repo = tmp / "repo"
    for rel in (
        "read.py",
        "answers.py",
        "pyproject.toml",
        "functions/eric_membership/func.sql",
        "sources/survey_numbers.json",
        "site/src/normalize.ts",
        "tools/wait_time_poller/index.ts",
    ):
        fp = repo / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text("placeholder\n", encoding="utf-8")
    return repo


def _run_cli(repo: Path, cache: Path, *args: str) -> tuple[int, dict]:
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = tk_cluster.main(["--repo-root", str(repo), "--cache-dir", str(cache), *args, "--json"])
    return rc, json.loads(buf.getvalue())


class TkClusterTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        self.repo = _make_repo(tmp)
        self.cache = tmp / "cache"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_empty_and_missing_tickets_dir_graceful(self) -> None:
        rc, sync_out = _run_cli(self.repo, self.cache, "sync")
        self.assertEqual(rc, 0)
        self.assertFalse(sync_out["tickets_dir_exists"])
        self.assertEqual(sync_out["ticket_count"], 0)
        rc, hyg = _run_cli(self.repo, self.cache, "hygiene")
        self.assertEqual(rc, 0)
        self.assertEqual(hyg["violation_count"], 0)
        (self.repo / ".tickets").mkdir()
        rc, cl = _run_cli(self.repo, self.cache, "cluster")
        self.assertEqual(rc, 0)
        self.assertEqual(cl["duplicate_clusters"], [])

    def test_incremental_sync_and_corrupt_cache_recovery(self) -> None:
        _write_ticket(self.repo, "dd-1", tags=["ingestion"], body="Check read.py.")
        _, first = _run_cli(self.repo, self.cache, "sync")
        self.assertEqual((first["parsed"], first["reused"]), (1, 0))
        self.assertFalse(first["cache_recovered"])

        _, second = _run_cli(self.repo, self.cache, "sync")
        self.assertEqual((second["parsed"], second["reused"]), (0, 1))
        self.assertFalse(second["cache_recovered"])

        (self.cache / "index.json").write_text("{not-valid-json", encoding="utf-8")
        _, recovered = _run_cli(self.repo, self.cache, "sync")
        self.assertTrue(recovered["cache_recovered"])
        self.assertEqual(recovered["parsed"], 1)

    def test_search_ranking_and_status_filter(self) -> None:
        _write_ticket(
            self.repo,
            "dd-open-exact",
            status="open",
            tags=["privacy"],
            title="Refuse voter PII in read.py",
            body="Fail closed when a voter roll column appears in read.py.",
        )
        _write_ticket(
            self.repo,
            "dd-closed-exact",
            status="closed",
            tags=["privacy"],
            title="Refuse voter PII export",
            body="Closed precedent for voter PII refusal in read.py.",
        )
        _write_ticket(
            self.repo,
            "dd-unrelated",
            status="open",
            tags=["site"],
            title="Polish footer links",
            body="Update spacing on site/src/normalize.ts documentation footer.",
        )
        rc, res_open = _run_cli(
            self.repo, self.cache, "search", "voter PII refusal", "--status", "open"
        )
        self.assertEqual(rc, 0)
        self.assertEqual([r["id"] for r in res_open["results"][:1]], ["dd-open-exact"])
        self.assertNotIn("dd-closed-exact", [r["id"] for r in res_open["results"]])

        _, res_closed = _run_cli(self.repo, self.cache, "search", "voter PII", "--status", "closed")
        self.assertEqual([r["id"] for r in res_closed["results"]], ["dd-closed-exact"])

        _, res_all = _run_cli(
            self.repo, self.cache, "search", "voter", "--status", "all", "--top", "2"
        )
        self.assertEqual(res_all["count"], 2)

    def test_cluster_duplicates_and_closed_precedents(self) -> None:
        _write_ticket(
            self.repo,
            "dd-dup-a",
            status="open",
            tags=["survey-quality"],
            title="Preserve prior rows on 403 refusal",
            body="Keep verified survey_numbers.json rows with warnings on HTTP 403 refusal.",
        )
        _write_ticket(
            self.repo,
            "dd-dup-b",
            status="open",
            tags=["survey-quality"],
            title="Preserve prior rows on HTTP 403 refusal",
            body="Keep verified survey_numbers.json rows with warning annotations on 403.",
        )
        _write_ticket(
            self.repo,
            "dd-old-403",
            status="closed",
            tags=["survey-quality"],
            title="Preserve prior rows on 403 refusal",
            body="Previously handled HTTP 403 refusal on sources/survey_numbers.json.",
        )
        _write_ticket(
            self.repo,
            "dd-other",
            status="open",
            tags=["docs"],
            title="Document release checklist",
            body="Add release publishing steps for contributors.",
        )
        rc, cl = _run_cli(self.repo, self.cache, "cluster", "--threshold", "0.35")
        self.assertEqual(rc, 0)
        self.assertEqual(
            [c["members"] for c in cl["duplicate_clusters"]], [["dd-dup-a", "dd-dup-b"]]
        )
        matched = {(m["open_id"], m["closed_id"]) for m in cl["closed_matches"]}
        self.assertIn(("dd-dup-a", "dd-old-403"), matched)

    def test_seams_across_python_json_ts_and_eavs_clc(self) -> None:
        _write_ticket(
            self.repo,
            "dd-s1",
            tags=["ingestion", "site", "eavs-migration"],
            body=(
                "Touches read.py, sources/survey_numbers.json, site/src/normalize.ts, "
                "and eavs_clc:src/eavs/waittimes.py."
            ),
        )
        _write_ticket(
            self.repo,
            "dd-s2",
            tags=["answers", "site", "eavs-upstream"],
            body=(
                "Also touches read.py, sources/survey_numbers.json, site/src/normalize.ts, "
                "and eavs_clc:src/eavs/waittimes.py."
            ),
        )
        rc, out = _run_cli(self.repo, self.cache, "seams", "--min-tickets", "2")
        self.assertEqual(rc, 0)
        seams = {r["seam"] for r in out["seams"]}
        self.assertTrue(
            {
                "read.py",
                "sources/survey_numbers.json",
                "site/src/normalize.ts",
                "eavs_clc:src/eavs/waittimes.py",
            }.issubset(seams)
        )

    def test_impact_transitive_and_cross_pod_alert(self) -> None:
        _write_ticket(
            self.repo,
            "dd-poller",
            priority=1,
            tags=["tools"],
            body="Adjust response payload in tools/wait_time_poller/index.ts.",
        )
        _write_ticket(
            self.repo,
            "dd-norm",
            priority=1,
            tags=["site"],
            deps=["dd-poller"],
            body="Normalize feed output in site/src/normalize.ts.",
        )
        _write_ticket(
            self.repo,
            "dd-ui",
            priority=0,
            tags=["site"],
            deps=["dd-norm"],
            body="Render wait times cleanly using site/src/normalize.ts.",
        )
        rc, imp = _run_cli(self.repo, self.cache, "impact", "dd-poller")
        self.assertEqual(rc, 0)
        self.assertEqual(imp["transitive_dependents"], ["dd-norm", "dd-ui"])
        self.assertEqual(imp["highest_open_dependent_priority"], 0)
        boundaries = {a["boundary"] for a in imp["cross_pod_alerts"]}
        self.assertIn("site <-> wait_time_poller", boundaries)

        rc_missing, err = _run_cli(self.repo, self.cache, "impact", "dd-does-not-exist")
        self.assertEqual(rc_missing, 1)
        self.assertIn("error", err)

    def test_hygiene_planted_negative_controls_and_clean_ticket(self) -> None:
        leaked_mac = "/" + "Users" + "/alice/secret/notes.txt"
        _write_ticket(
            self.repo,
            "dd-bad-tag",
            priority=2,
            tags=["gpu-kernel"],
            body="Non-canonical tag negative control.",
        )
        _write_ticket(
            self.repo,
            "dd-p0",
            priority=0,
            tags=["privacy"],
            deps=["dd-p1"],
            body="Top priority privacy gate on read.py.",
        )
        _write_ticket(
            self.repo,
            "dd-p1",
            priority=1,
            tags=["answers"],
            deps=["dd-p3"],
            body="Middle blocker on answers.py.",
        )
        _write_ticket(
            self.repo,
            "dd-p3",
            priority=3,
            tags=["answers"],
            body="Low-priority blocker on answers.py.",
        )
        _write_ticket(
            self.repo,
            "dd-broken-path",
            priority=2,
            tags=["site"],
            body="References nonexistent site/src/ghost_panel.ts.",
        )
        _write_ticket(
            self.repo,
            "dd-leak",
            priority=2,
            tags=["docs"],
            body=f"Accidentally pasted {leaked_mac} into ticket prose.",
        )
        _write_ticket(
            self.repo,
            "dd-fork",
            priority=2,
            tags=["eavs-migration"],
            body="Migrate functions/eric_membership/func.sql out of pinned pyproject.toml.",
        )
        _write_ticket(
            self.repo,
            "dd-clean",
            priority=2,
            tags=["answers"],
            title="Clarify answers.py rounding notes",
            body="Ensure answers.py documents rounding cleanly.",
            acceptance="- [ ] Regression test passes.",
        )
        _write_ticket(
            self.repo,
            "dd-graph-insight",
            priority=2,
            tags=["graph-insights"],
            title="Review unusual turnout cycle in answers.py",
            body="Unusual, not proven wrong; witness SQL attached for answers.py.",
            acceptance="- [ ] Owning pod verifies witness query against primary filings.",
        )

        rc, hyg = _run_cli(self.repo, self.cache, "hygiene")
        self.assertEqual(rc, 0)
        by_ticket: dict[str, set[str]] = {}
        for v in hyg["violations"]:
            by_ticket.setdefault(v["ticket"], set()).add(v["kind"])

        self.assertIn("non_canonical_tags", by_ticket.get("dd-bad-tag", set()))
        self.assertIn("priority_inversion", by_ticket.get("dd-p0", set()))
        self.assertIn("priority_inversion", by_ticket.get("dd-p1", set()))
        self.assertIn("broken_file_ref", by_ticket.get("dd-broken-path", set()))
        self.assertIn("home_path_leak", by_ticket.get("dd-leak", set()))
        self.assertNotIn("dd-clean", by_ticket)
        self.assertNotIn("dd-graph-insight", by_ticket)
        self.assertIn("graph-insights", tk_cluster.CANONICAL_TAGS)
        self.assertIn("r2-corpora", tk_cluster.CANONICAL_TAGS)
        self.assertIn("etl", tk_cluster.CANONICAL_TAGS)

        reminders = {(r["ticket"], r["kind"]) for r in hyg["reminders"]}
        self.assertIn(("dd-fork", "eavs_fork_pin_reminder"), reminders)
        self.assertNotIn(("dd-clean", "eavs_fork_pin_reminder"), reminders)

    def test_toml_and_jsonc_seams_and_pyproject_cross_pod(self) -> None:
        _write_ticket(
            self.repo,
            "dd-pin-only",
            priority=1,
            tags=["eavs-migration"],
            body="Unpin eavs_clc:eavs/fips.py from pyproject.toml and wrangler.jsonc.",
        )
        (self.repo / "wrangler.jsonc").write_text("{}\n", encoding="utf-8")
        _, imp = _run_cli(self.repo, self.cache, "impact", "dd-pin-only")
        self.assertIn("pyproject.toml", imp["seams"])
        self.assertIn("wrangler.jsonc", imp["seams"])
        self.assertIn("eavs_clc:eavs/fips.py", imp["seams"])
        self.assertIn("dad_data <-> eavs_clc", {a["boundary"] for a in imp["cross_pod_alerts"]})

        _, hyg = _run_cli(self.repo, self.cache, "hygiene")
        reminders = {(r["ticket"], r["kind"]) for r in hyg["reminders"]}
        self.assertIn(("dd-pin-only", "eavs_fork_pin_reminder"), reminders)

    def test_semantic_flag_removed(self) -> None:
        _write_ticket(self.repo, "dd-1", tags=["docs"], body="Simple search check.")
        for sub in (["search", "simple"], ["cluster"]):
            with redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as ctx:
                tk_cluster.main(
                    [
                        "--repo-root",
                        str(self.repo),
                        "--cache-dir",
                        str(self.cache),
                        *sub,
                        "--semantic",
                    ]
                )
            self.assertEqual(ctx.exception.code, 2)
        _, s_out = _run_cli(self.repo, self.cache, "search", "simple")
        _, c_out = _run_cli(self.repo, self.cache, "cluster")
        self.assertNotIn("semantic_used", s_out)
        self.assertNotIn("semantic_note", s_out)
        self.assertNotIn("semantic_used", c_out)
        self.assertNotIn("semantic_note", c_out)

    def test_stale_seam_cache_reverified_on_sync(self) -> None:
        _write_ticket(
            self.repo,
            "dd-live",
            tags=["ingestion", "site"],
            body="Inspect read.py and future.jsonc.",
        )
        _, first = _run_cli(self.repo, self.cache, "impact", "dd-live")
        self.assertEqual(first["seams"], ["read.py"])

        (self.repo / "read.py").unlink()
        (self.repo / "future.jsonc").write_text("{}\n", encoding="utf-8")

        _, sync_out = _run_cli(self.repo, self.cache, "sync")
        self.assertEqual((sync_out["reused"], sync_out["parsed"]), (1, 0))
        _, imp = _run_cli(self.repo, self.cache, "impact", "dd-live")
        self.assertEqual(imp["seams"], ["future.jsonc"])
        _, hyg = _run_cli(self.repo, self.cache, "hygiene")
        broken = [v["detail"] for v in hyg["violations"] if v["kind"] == "broken_file_ref"]
        self.assertEqual(broken, ["missing in repo: read.py"])

    def test_partial_and_malformed_cache_entry_recovers(self) -> None:
        _write_ticket(self.repo, "dd-part", tags=["docs"], body="Verify read.py behavior.")
        _, first = _run_cli(self.repo, self.cache, "sync")
        self.assertEqual((first["parsed"], first["reused"]), (1, 0))

        cfile = self.cache / "index.json"
        for mutate in (
            lambda e: e.pop("path"),
            lambda e: e.__setitem__("seams", "not-a-list"),
            lambda e: e.pop("body"),
        ):
            payload = json.loads(cfile.read_text(encoding="utf-8"))
            mutate(payload["tickets"][".tickets/dd-part.md"])
            cfile.write_text(json.dumps(payload), encoding="utf-8")
            _, rec = _run_cli(self.repo, self.cache, "sync")
            self.assertTrue(rec["cache_recovered"])
            self.assertEqual((rec["parsed"], rec["reused"]), (1, 0))

    def test_path_traversal_and_symlink_escape_rejected(self) -> None:
        outside = self.repo.parent / "outside.py"
        outside.write_text("secret = True\n", encoding="utf-8")
        escape_link = self.repo / "escape_link.py"
        escape_link.symlink_to(outside)

        _write_ticket(
            self.repo,
            "dd-trav",
            tags=["privacy"],
            body="Check ../outside.py, sub/../read.py, and escape_link.py plus read.py.",
        )
        _, imp = _run_cli(self.repo, self.cache, "impact", "dd-trav")
        self.assertEqual(imp["seams"], ["read.py"])
        _, hyg = _run_cli(self.repo, self.cache, "hygiene")
        broken = [v for v in hyg["violations"] if v["kind"] == "broken_file_ref"]
        self.assertEqual(broken, [])

    def test_two_ticket_near_duplicate_tfidf_smoothing(self) -> None:
        _write_ticket(
            self.repo,
            "dd-a",
            tags=["answers"],
            title="Normalize county turnout column alpha",
            body="Ensure county turnout column preserves sentinel values for alpha.",
        )
        _write_ticket(
            self.repo,
            "dd-b",
            tags=["answers"],
            title="Normalize county turnout column beta",
            body="Ensure county turnout column preserves sentinel values for beta.",
        )
        rc, cl = _run_cli(self.repo, self.cache, "cluster", "--threshold", "0.35")
        self.assertEqual(rc, 0)
        self.assertEqual(len(cl["duplicate_pairs"]), 1)
        self.assertEqual([c["members"] for c in cl["duplicate_clusters"]], [["dd-a", "dd-b"]])


if __name__ == "__main__":
    unittest.main()
