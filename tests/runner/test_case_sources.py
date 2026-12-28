"""Offline exercises for independent candidate and formal runs."""
from __future__ import annotations

import io
import json
import runpy
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from knowledge.candidate_cases import (CandidateCaseError, main as candidates, publish_suite,
                                       read_suite, review_suite)
from runner import cli
from runner.orchestrator import OrchestratorService, OrchestratorError


# The existing runner tests include a module with the same name as the MCP server.
server = runpy.run_path(str(Path(__file__).resolve().parents[2] / "test_orchestrator_mcp.py"))
TOOLS, dispatch = server["TOOLS"], server["dispatch"]


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def sample(case_id, text):
    return {"id": case_id, "title": text, "app": "test.fake",
            "steps": [{"id": "open", "tool": "open_app", "args": {"app": "test.fake"},
                       "note": text, "expect_text": [text]}],
            "final_expect_text": [text]}


class FakeDevice:
    def __init__(self):
        self.text = "candidate formal other"
        self.calls = []

    def start(self, **kwargs):
        pass

    def stop(self):
        pass

    def call(self, tool, arguments=None):
        self.calls.append(tool)
        return {"text": self.text}


class SourceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.flows = self.root / "flows"
        self.formal = self.flows / "同名"
        self.formal.mkdir(parents=True)
        save(self.formal / "a.json", sample("alpha", "formal"))
        self.suite = self.root / "candidate_cases" / "同名"
        self.suite.mkdir(parents=True)
        self.manifest = {
            "schema_version": "phase5.candidate-suite.v1", "review": {"status": "draft"},
            "requirement": {"title": "同名", "directory_name": "同名"},
            "overview_file": "test-plan.md",
            "cases": [{"id": "zulu", "file": "z.json"}, {"id": "alpha", "file": "a.json"}],
        }
        save(self.suite / "candidate.json", self.manifest)
        save(self.suite / "a.json", sample("alpha", "candidate"))
        save(self.suite / "z.json", sample("zulu", "other"))
        (self.suite / "test-plan.md").write_text("# 审核表", encoding="utf-8")
        self.fake = FakeDevice()
        self.service = OrchestratorService(self.root, case_root=self.flows, client_factory=lambda app: self.fake)
        self.scope = {"source": "candidate", "suite": "同名"}

    def test_same_id_sources_and_snapshot(self):
        for name in ("list_cases", "run_case", "start_run", "validate_case", "run_suite"):
            schema = next(t["inputSchema"] for t in TOOLS if t["name"] == name)
            self.assertTrue(self.scope.keys() <= schema["properties"].keys())
        scoped = {**self.scope, "case_id": "alpha"}
        candidate = dispatch(self.service, "validate_case", scoped)
        self.assertTrue(candidate["valid"])
        self.assertEqual(candidate["review_status"], "draft")
        self.assertEqual([c["case_id"] for c in dispatch(self.service, "list_cases", self.scope)["cases"]],
                         ["zulu", "alpha"])
        current = dispatch(self.service, "run_case", scoped)["run"]
        formal = dispatch(self.service, "run_case", {"case_id": "alpha"})["run"]
        self.assertEqual((current["title"], formal["title"]), ("candidate", "formal"))
        self.assertEqual((current["result"], formal["result"]), ("PASS", "PASS"))
        self.assertNotEqual(current["case_revision"], formal["case_revision"])
        self.assertEqual(current["suite_revision"], candidate["suite_revision"])
        self.assertEqual(read_suite(self.suite).status, "draft")
        history = dispatch(self.service, "list_runs", {**self.scope, "case_id": "alpha"})
        self.assertEqual([r["run_id"] for r in history["runs"]], [current["run_id"]])
        save(self.suite / "a.json", sample("alpha", "edited"))
        report = self.service.get_report(current["run_id"])["run"]
        snapshot = Path(report["evidence_dir"]) / "case.snapshot.json"
        self.assertEqual(json.loads(snapshot.read_text())["steps"][0]["note"], "candidate")
        self.assertEqual(report["source"], "candidate")
        self.assertEqual(report["suite"], "同名")
        self.assertNotEqual(dispatch(self.service, "validate_case", scoped)["case_revision"], report["case_revision"])

    def test_suite_frozen_and_only_registered_cases_run(self):
        save(self.suite / "unused.json", sample("unused", "other"))
        original = self.fake.call

        def edit_on_first_call(*args):
            if not self.fake.calls:
                save(self.suite / "a.json", sample("alpha", "edited"))
            return original(*args)

        self.fake.call = edit_on_first_call
        result = dispatch(self.service, "run_suite", self.scope)
        self.assertEqual(result["case_order"], ["zulu", "alpha"])
        self.assertEqual(result["result"], "PASS")
        self.assertEqual(result["source"], "candidate")
        self.assertEqual([r["run"]["title"] for r in result["cases"]], ["other", "candidate"])
        self.assertEqual([p.name for p in self.formal.iterdir()], ["a.json"])

    def test_no_source_fallback_ambiguity_or_escape(self):
        self.assertFalse(self.service.validate_case("zulu")["valid"])
        for suite in ("../flows/同名", "missing", str(self.formal)):
            with self.assertRaises(ValueError):
                self.service.run_suite(suite, source="candidate")
        another = self.flows / "其他"
        another.mkdir()
        save(another / "b.json", sample("alpha", "other"))
        with self.assertRaises(ValueError):
            self.service.start_run("alpha")
        self.assertEqual(self.service.validate_case("alpha", suite="其他")["title"], "other")
        self.assertFalse(self.fake.calls)

    def test_manifest_and_order_cannot_escape_source(self):
        save(self.formal / ".suite-order", ["../../candidate_cases/同名/a.json"])
        self.assertFalse(self.service.validate_case("alpha", suite="同名")["valid"])
        self.manifest["cases"][0]["file"] = "outside.json"
        save(self.suite / "candidate.json", self.manifest)
        (self.suite / "outside.json").symlink_to(self.formal / "a.json")
        self.assertFalse(self.service.validate_case("alpha", **self.scope)["valid"])
        self.assertFalse(self.fake.calls)

    def test_preflight_stops_whole_suite_before_device(self):
        bad = sample("alpha", "candidate")
        bad["steps"][0]["tool"] = "not-a-tool"
        save(self.suite / "a.json", bad)
        with self.assertRaises(OrchestratorError):
            self.service.run_suite(**self.scope)
        self.assertFalse(self.fake.calls)

    def test_handoff_keeps_selected_version(self):
        self.fake.text = "formal"
        run = dispatch(self.service, "start_run", {**self.scope, "case_id": "alpha"})
        self.service.wait_run(run["run_id"], 5)
        handoff = self.service.get_handoff(run["run_id"])["handoff"]
        self.assertEqual(handoff["source"], "candidate")
        self.assertEqual(handoff["case_revision"], run["case_revision"])
        self.assertEqual(handoff["case_snapshot"], "case.snapshot.json")
        session = self.service.takeover_run(run["run_id"])["agent_session"]
        self.assertEqual(session["case_origin"]["source"], "candidate")
        self.service.release_run(run["run_id"])

    def test_cli_dispatch_and_review_only(self):
        args = ["--case-root", str(self.flows), "--reports-root", str(self.root / "reports")]
        with redirect_stdout(io.StringIO()), patch("runner.cli.OrchestratorService", return_value=self.service):
            self.assertEqual(cli.main(args + ["--source", "candidate", "list", "--suite", "同名"]), 0)
            self.assertEqual(cli.main(args + ["validate", "alpha", "--source", "candidate"]), 0)
            self.assertEqual(cli.main(args + ["run", "alpha", "--source", "candidate", "--suite", "同名"]), 0)
            self.assertEqual(cli.main(args + ["suite", "同名", "--source", "candidate"]), 0)
            self.assertEqual(candidates(["review", "--input", str(self.suite), "--status", "approved",
                                         "--revision", read_suite(self.suite).revision]), 0)
        self.assertEqual(read_suite(self.suite).status, "approved")
        self.assertEqual(self.service.run_case("alpha", **self.scope)["run"]["review_status"], "approved")
        self.assertEqual(self.service.validate_case("alpha")["title"], "formal")

    def test_edit_invalidates_review_without_mutating_previous_record(self):
        review_suite(self.suite, "approved")
        approved = read_suite(self.suite)
        manifest = approved.manifest
        manifest["execution"] = {"status": "passed"}
        manifest["review"]["notes"] = "补充说明"
        save(approved.source, manifest)
        self.assertEqual(read_suite(self.suite).status, "approved")
        manifest["cases"].reverse()
        save(approved.source, manifest)
        self.assertEqual(read_suite(self.suite).status, "pending")
        manifest["cases"].reverse()
        save(approved.source, manifest)
        (self.suite / "test-plan.md").write_text("修改审核表", encoding="utf-8")
        self.assertEqual(read_suite(self.suite).status, "pending")
        with self.assertRaises(CandidateCaseError):
            review_suite(self.suite, "approved", revision=approved.revision)
        with self.assertRaises(CandidateCaseError):
            publish_suite(approved, self.flows, overwrite=True)
        review_suite(self.suite, "approved")
        save(self.suite / "a.json", sample("alpha", "edited"))
        self.assertEqual(read_suite(self.suite).status, "pending")
        with self.assertRaises(CandidateCaseError):
            publish_suite(read_suite(self.suite), self.flows, overwrite=True)
        self.assertEqual(self.service.validate_case("alpha")["title"], "formal")

    def test_promotion_preview_backup_order_and_rollback(self):
        save(self.formal / "old.json", sample("old", "formal"))
        review_suite(self.suite, "approved")
        suite = read_suite(self.suite)
        plan = publish_suite(suite, self.flows, dry_run=True)
        self.assertEqual(plan["old_only"], ["old.json"])
        self.assertIn("a.json", plan["changed"])
        with self.assertRaises(CandidateCaseError):
            publish_suite(suite, self.flows)
        original = Path.rename

        def interrupted(path, target):
            if path.parent.name.startswith(".publish-"):
                raise OSError("interrupted")
            return original(path, target)

        with patch.object(Path, "rename", interrupted), self.assertRaises(OSError):
            publish_suite(suite, self.flows, overwrite=True)
        self.assertEqual(self.service.validate_case("alpha")["title"], "formal")
        result = publish_suite(suite, self.flows, overwrite=True)
        self.assertTrue((Path(result["backup"]) / "old.json").exists())
        self.assertFalse((self.formal / "candidate.json").exists())
        self.assertEqual(read_suite(self.suite).revision, suite.revision)
        self.assertEqual(self.service.run_suite("同名")["case_order"], ["zulu", "alpha"])
        self.assertEqual(self.service.list_cases()["count"], 2)
