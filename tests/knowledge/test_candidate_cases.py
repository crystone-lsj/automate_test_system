import json
import tempfile
import unittest
from pathlib import Path

from knowledge.candidate_cases import CandidateCaseError, main, promote_draft, review_suite, validate_command, validate_draft


def draft(status="pending"):
    return {
        "schema_version": "phase5.candidate-case.v1",
        "context_file": "/tmp/analysis-context.json",
        "review": {"status": status, "reviewer": "", "notes": ""},
        "cases": [
            {
                "id": "candidate-checkout",
                "title": "候选购课流程",
                "app": "com.student.learnwhat",
                "description_file": "candidate-checkout.md",
                "steps": [
                    {"id": "open-app", "tool": "open_app", "args": {}, "expect_text": ["学什么"]}
                ],
                "final_expect_text": ["学什么"],
                "evidence": [{"type": "prd", "title": "购课 PRD"}],
            }
        ],
    }


class CandidateCaseTests(unittest.TestCase):
    def test_validates_candidate_schema(self):
        self.assertEqual(validate_draft(draft()), [])

    def test_requires_approval_and_strips_review_metadata_on_promotion(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "candidate.json"
            flows = root / "flows"
            source.write_text(json.dumps(draft("approved")), encoding="utf-8")
            (root / "candidate-checkout.md").write_text(
                "# 候选购课流程\n\n人工审核说明。\n", encoding="utf-8"
            )
            promoted = promote_draft(source, flows)
            self.assertEqual(len(promoted), 2)
            formal = json.loads((flows / "candidate-checkout.json").read_text(encoding="utf-8"))
            self.assertNotIn("evidence", formal)
            self.assertEqual(formal["id"], "candidate-checkout")
            self.assertEqual(
                (flows / "candidate-checkout.md").read_text(encoding="utf-8"),
                "# 候选购课流程\n\n人工审核说明。\n",
            )

    def test_cli_rejects_pending_promotion(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "candidate.json"
            flows = Path(tmp) / "flows"
            source.write_text(json.dumps(draft("pending")), encoding="utf-8")
            (Path(tmp) / "candidate-checkout.md").write_text("# 说明\n", encoding="utf-8")
            self.assertEqual(main(["promote", "--input", str(source), "--flows-dir", str(flows)]), 2)

    def test_rejects_missing_description_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "candidate.json"
            source.write_text(json.dumps(draft()), encoding="utf-8")
            valid, errors = validate_command(source)
            self.assertFalse(valid)
            self.assertTrue(any("不存在" in error for error in errors))

    def test_rejects_empty_description_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "candidate.json"
            source.write_text(json.dumps(draft()), encoding="utf-8")
            (Path(tmp) / "candidate-checkout.md").write_text("\n", encoding="utf-8")
            valid, errors = validate_command(source)
            self.assertFalse(valid)
            self.assertTrue(any("不能为空" in error for error in errors))

    def test_rejects_description_path_escape(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "candidate.json"
            value = draft()
            value["cases"][0]["description_file"] = "../outside.md"
            source.write_text(json.dumps(value), encoding="utf-8")
            valid, errors = validate_command(source)
            self.assertFalse(valid)
            self.assertTrue(any("目录内的相对路径" in error for error in errors))

    def test_validates_and_promotes_requirement_suite_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            suite = root / "家长端购课需求"
            suite.mkdir()
            manifest = {
                "schema_version": "phase5.candidate-suite.v1",
                "requirement": {
                    "title": "家长端购课需求",
                    "directory_name": "家长端购课需求",
                },
                "review": {"status": "approved", "reviewer": "tester", "notes": ""},
                "overview_file": "test-plan.md",
                "cases": [
                    {"file": "01-course-list.json", "id": "course-list"},
                    {"file": "02-cart-add.json", "id": "cart-add"},
                ],
            }
            case_template = {
                "title": "测试用例",
                "app": "com.student.learnwhat",
                "steps": [{"id": "open-app", "tool": "open_app", "args": {}}],
                "final_expect_text": ["学什么"],
            }
            for filename, case_id in (("01-course-list.json", "course-list"), ("02-cart-add.json", "cart-add")):
                case = dict(case_template)
                case["id"] = case_id
                (suite / filename).write_text(json.dumps(case), encoding="utf-8")
            (suite / "candidate.json").write_text(json.dumps(manifest), encoding="utf-8")
            (suite / "test-plan.md").write_text(
                "# 家长端购课需求\n\n## 1. 课程列表\n## 2. 加入选课单\n",
                encoding="utf-8",
            )

            valid, errors = validate_command(suite)
            self.assertTrue(valid, errors)
            flows = root / "flows"
            with self.assertRaises(CandidateCaseError):
                promote_draft(suite, flows)
            review_suite(suite, "approved")
            self.assertFalse(flows.exists())
            promoted = promote_draft(suite, flows)
            self.assertEqual(len(promoted), 3)
            self.assertTrue((flows / "家长端购课需求" / "01-course-list.json").exists())
            self.assertTrue((flows / "家长端购课需求" / "02-cart-add.json").exists())
            self.assertTrue((flows / "家长端购课需求" / "test-plan.md").exists())
            self.assertFalse((flows / "家长端购课需求" / "candidate.json").exists())


if __name__ == "__main__":
    unittest.main()
