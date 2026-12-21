"""Offline checks against the actual business plans and YAML, without launching a device."""
import json
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
import unittest

from runner.coverage import generate, save
from runner.schema import Invalid, read

ROOT = Path(__file__).resolve().parents[2] / "学什么测试用例仓库"
BUILDS = {"ios": "1", "android": "待指定"}
SERVICE = "parent-payment-checkout-branches"
HOMEWORK = "after-class-homework"


class CoverageTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "cases"
        for pattern in ["*.yaml", "README.md", "flows/*/*.yaml", "bindings/ios/*.yaml",
                        "requirements/*/test-plan.md", "requirements/after-class-homework/goals.json",
                        "rules/*.yaml", "fixtures/coverage.yaml", "cases/after-class-homework.mjs"]:
            for path in ROOT.glob(pattern):
                target = self.root / path.relative_to(ROOT)
                target.parent.mkdir(parents=True, exist_ok=True)
                copyfile(path, target)

    def report(self, previous=None):
        return generate(self.root, self.base, BUILDS, [], previous)

    def test_writes_and_inferences_never_silently_publish(self):
        report = self.report()
        save(report, self.base / "draft")
        candidates = self.base / "draft/candidates"
        for path in candidates.glob("*.yaml"):
            item = read(path)
            self.assertFalse(item["executable"])
            if item["write"] != "none":
                self.assertFalse(item["reviewed"])
        permission = read(candidates / "photo.permission.yaml")
        self.assertFalse(permission["checks"])
        self.assertFalse(permission["expect"])
        self.assertEqual(report["scores"]["全部"]["合计"]["passed"], 0)

    def test_revision_only_affects_linked_branches(self):
        previous = self.base / "previous.json"
        previous.write_text(json.dumps(self.report()))
        plan = self.root / "requirements" / HOMEWORK / "test-plan.md"
        plan.write_text(plan.read_text().replace("第 21 张", "第 21 张（拒绝）")
                        + "\n| HW-09 | P1 | 拍照后取消 | 回到原题 |\n")
        report = self.report(previous)
        self.assertEqual({tuple(d["cases"]) for d in report["changes"]}, {("hw-07",)})
        self.assertEqual(len(report["changes"]), 3)
        self.assertTrue(any(p["case"] == "hw-09" for p in report["sources"][HOMEWORK]["proposals"]))

    def test_mismatches_are_linked_to_the_correct_entry(self):
        rows = self.report()["rows"]
        self.assertEqual({r["id"] for r in rows if r["conflict"]}, {"diagnosis.title", "photo.missing"})
        self.assertEqual({r["id"] for r in rows if r["code"] and not r["code"]["found"]},
                         {"photo.cancel.video", "photo.cancel.topic"})
        plan = self.root / "requirements" / SERVICE / "test-plan.md"
        plan.write_text(plan.read_text().replace("或原生客服标题", "并核对输入框"))
        self.assertFalse(next(r for r in self.report()["rows"] if r["id"] == "diagnosis.title")["conflict"])

    def test_reject_duplicate_and_unknown_proof(self):
        rules = self.root / "rules" / (SERVICE + ".yaml")
        original = rules.read_text()
        for before, after in [("diagnosis.dialog", "diagnosis.footer"), ("proof: dialog", "proof: unknown")]:
            rules.write_text(original.replace(before, after))
            with self.assertRaises(Invalid):
                self.report()
