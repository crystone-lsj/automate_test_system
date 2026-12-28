import json
import tempfile
import unittest
from pathlib import Path

from knowledge.context_builder import build_context, main


class ContextBuilderTests(unittest.TestCase):
    def test_build_context_keeps_provenance_and_analysis_contract(self):
        context = build_context(
            prd_data={
                "space_name": "产研知识库",
                "resolved_path": ["业务产品部", "324_家长端"],
                "documents": [{"title": "购课 PRD", "content": "需求目标"}],
            },
            git_data={
                "repository": "/tmp/app",
                "scope": "apps/parent",
                "base_ref": "master",
                "head_ref": "feature/checkout",
                "commits": [{"commit": "abc"}],
                "changed_files": [
                    {"path": "Checkout.swift", "is_source_candidate": True, "content": "code"},
                    {"path": "README.md", "is_source_candidate": False, "content": None},
                ],
            },
        ).to_dict()
        self.assertEqual(context["prd"]["document_count"], 1)
        self.assertEqual(context["git"]["commit_count"], 1)
        self.assertEqual(context["git"]["source_file_with_content_count"], 1)
        self.assertEqual(context["analysis_contract"]["next_output"]["format"], "candidate-suite.v1")
        self.assertEqual(
            context["analysis_contract"]["next_output"]["required_files"],
            ["candidate.json", "cases/<case_number>_<title>.json", "test-plan.md"],
        )

    def test_main_can_combine_saved_reader_outputs_without_network(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prd = root / "prd.json"
            git = root / "git.json"
            out = root / "context.json"
            prd.write_text(json.dumps({"ok": True, "data": {"documents": []}}), encoding="utf-8")
            git.write_text(json.dumps({"ok": True, "data": {"changed_files": []}}), encoding="utf-8")
            self.assertEqual(main(["--prd-json", str(prd), "--git-json", str(git), "--output", str(out)]), 0)
            value = json.loads(out.read_text(encoding="utf-8"))
            self.assertTrue(value["ok"])
            self.assertEqual(value["data"]["schema_version"], "phase5.analysis-context.v1")


if __name__ == "__main__":
    unittest.main()
