import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from knowledge.prepare import _needs_confirmation, _title_score, main
from knowledge.prd_reader import PrdDocument


class PrepareHelpersTests(unittest.TestCase):
    def test_title_score_ignores_prd_prefix(self):
        self.assertEqual(_title_score("课程详情页购课交互优化", "【PRD】-课程详情页购课交互优化"), 1.0)

    def test_confirmation_for_multiple_close_candidates(self):
        candidates = [{"score": 0.95}, {"score": 0.92}]
        self.assertTrue(_needs_confirmation(candidates))
        self.assertFalse(_needs_confirmation([{"score": 1.0}]))


class PrepareMainTests(unittest.TestCase):
    def test_main_returns_confirmation_without_reading_git(self):
        documents = [
            PrdDocument("node-1", "obj-1", "课程详情页购课交互优化", "https://example/1", ["产研知识库", "家长端"]),
            PrdDocument("node-2", "obj-2", "课程详情页购课交互优化（旧版）", "https://example/2", ["产研知识库", "历史"]),
        ]
        with tempfile.TemporaryDirectory() as tmp, patch("knowledge.prepare._discover_documents", return_value=documents), patch("knowledge.prepare.GitChangeReader.read") as read_git:
            output = Path(tmp) / "prepare.json"
            code = main(["--prd-title", "课程详情页购课交互优化", "--repo", tmp, "--output", str(output)])
            self.assertEqual(code, 0)
            value = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(value["status"], "needs_confirmation")
            self.assertNotIn("data", value)
            read_git.assert_not_called()

    def test_main_writes_ready_context_after_selected_candidate(self):
        document = PrdDocument(
            "node-1",
            "obj-1",
            "课程详情页购课交互优化",
            "https://example/1",
            ["产研知识库", "家长端"],
            content="# PRD\n验收条件",
        )
        git_value = {
            "repository": "/tmp/app",
            "base_ref": "master",
            "head_ref": "feature/checkout",
            "commits": [],
            "changed_files": [],
        }
        with tempfile.TemporaryDirectory() as tmp, patch("knowledge.prepare._discover_documents", return_value=[document]), patch(
            "knowledge.prepare.GitChangeReader.read",
            return_value=SimpleNamespace(to_dict=lambda: git_value),
        ):
            output = Path(tmp) / "context.json"
            code = main(
                [
                    "--prd-title",
                    "课程详情页购课交互优化",
                    "--repo",
                    tmp,
                    "--head",
                    "feature/checkout",
                    "--output",
                    str(output),
                ]
            )
            self.assertEqual(code, 0)
            value = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(value["status"], "ready")
            self.assertEqual(set(value["data"]["history"]), {"matches", "common_behaviors"})
            self.assertEqual(value["selected_prd"]["node_token"], "node-1")
            self.assertEqual(value["data"]["git"]["head_ref"], "feature/checkout")

