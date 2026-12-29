"""Regression drafts are generated offline, separately from executable suite review."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from knowledge.candidate_cases import SUITE_SCHEMA_VERSION, main, read_suite
from knowledge.context_builder import build_context
from knowledge.regression import build_plan

PLAYER = "ios/VideoPlayer.m"


def risk(name, path=PLAYER, state="existing", role="changed"):
    return dict(name=name, path=path, state=state, line=5, snapshot="head", reason=role,
                in_changed_method_or_line=role == "changed")


def source(*risks):
    return dict(risks=list(risks), affected_files=[
        dict(path=PLAYER, kind="page", role="changed", source="git.changed_files"),
        dict(path="h5:Lesson.vue", kind="page", role="caller", via=PLAYER, source="impact.sources"),
    ])


class RegressionTests(unittest.TestCase):
    def test_implementation_dedup_and_order_with_camera_return(self):
        impact = source(risk("播放与暂停", "ios/VideoPlayer.h", "introduced"), risk("播放与暂停"),
                        risk("拍照与相机", state="introduced"), risk("锁定与解锁"), risk("控件文案 锁"),
                        risk("交互事件 lockButtonAction"), risk("进度条拖动"), risk("倍速播放"))
        history = {"risks": [{"risk_index": 7, "status": "partial", "matches": [{"ref": "H4"}]}]}
        plan = build_plan(impact, history, "demo")
        self.assertEqual(plan["summary"]["by_scope"], {"change": 1, "regression": 4})
        self.assertEqual(plan["cases"][0]["priority"], "P0")
        items = {item["feature"]: item for item in plan["cases"]}
        self.assertEqual(items["锁定与解锁"]["risk_indices"], [3, 4, 5])
        self.assertEqual(items["播放与暂停"]["source"]["path"], PLAYER)
        self.assertIn("拖动滑块", items["进度条拖动"]["steps"][0]["action"])
        rate = items["倍速播放"]
        self.assertEqual((rate["strategy"], rate["history_refs"]), ("extend", ["H4"]))
        self.assertEqual(rate["interaction_with"], ["拍照与相机"])
        self.assertIn("非默认", rate["steps"][0]["action"])
        self.assertIn("相机", rate["steps"][1]["action"])
        self.assertIn("切回", rate["steps"][2]["action"])
        other = build_plan(source(*reversed(impact["risks"])), {}, "demo")
        self.assertEqual({item["id"] for item in plan["cases"]}, {item["id"] for item in other["cases"]})

    def test_unknown_controls_callers_and_unconfirmed_relationships(self):
        impact = source(risk("控件文案 字幕切换"), risk("控件文案 字幕切换", "h5:Lesson.vue", "related", "caller"),
                        risk("交互事件 didFinish"), risk("控件文案 已下线", state="removed"),
                        dict(path=PLAYER, reason="bridge_candidate", target="h5:Lesson.vue"),
                        dict(path=PLAYER, reason="shared_dependency"),
                        risk("提交与上传", "Store.swift", "related", "dependency"))
        plan = build_plan(impact, {}, "demo")
        direct, related = plan["cases"]
        self.assertNotEqual(direct["id"], related["id"])
        self.assertIn("字幕切换", direct["steps"][0]["action"])
        self.assertEqual((related["scope"], related["priority"], related["via"]), ("related", "P2", PLAYER))
        self.assertTrue(related["requires_confirmation"])
        all_indices = [i for group in plan["cases"] + plan["review"] for i in group["risk_indices"]]
        self.assertEqual(sorted(all_indices), list(range(len(impact["risks"]))))
        self.assertEqual({g["reason"] for g in plan["review"]},
                         {"event", "removed", "bridge_candidate", "shared_dependency", "dependency"})

    def test_empty_or_incomplete_sources_remain_explicit(self):
        history = {"gaps": ["formal_unavailable"]}
        plan = build_plan(dict(gaps=[{"reason": "head_already_in_base"}]), history, "demo")
        self.assertEqual(plan["cases"], [])
        self.assertEqual(plan["source_gaps"], ["head_already_in_base"])
        self.assertEqual(plan["history_gaps"], ["formal_unavailable"])
        plan = build_plan(source(risk("锁定与解锁", state="unknown")), history, "demo")
        self.assertTrue(plan["cases"][0]["requires_confirmation"])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def suite(self, steps, links=None):
        case = dict(id="video", app="demo", title="视频", case_number="TC001",
                    steps=[dict(s, id=f"s{i}") for i, s in enumerate(steps)], final_expect_text=["视频"])
        record = dict(id="video", file="cases/TC001_视频.json", case_number="TC001")
        if links:
            record["regression_ids"] = links
        manifest = dict(schema_version=SUITE_SCHEMA_VERSION, layout_version=2, cases=[record],
                        review={"status": "pending"}, overview_file="test-plan.md",
                        requirement=dict(title="视频", directory_name=self.root.name))
        (self.root / "cases").mkdir(exist_ok=True)
        (self.root / "test-plan.md").write_text("# 视频\n")
        (self.root / record["file"]).write_text(json.dumps(case))
        (self.root / "candidate.json").write_text(json.dumps(manifest))

    def audit(self, data, expected=0):
        path = self.root / "analysis.json"
        path.write_text(json.dumps({"ok": True, "data": data}))
        before = read_suite(self.root).revision
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(main(["validate", "--input", str(self.root), "--context", str(path)]), expected)
        self.assertEqual(read_suite(self.root).revision, before)
        return json.loads(out.getvalue())

    def test_advisory_audit_uses_current_actions_and_never_marks_manual_claim_as_pass(self):
        impact = source(risk("锁定与解锁"), risk("进度条拖动"), risk("播放与暂停"))
        data = build_context(prd_data={}, git_data={"impact": impact}, app="demo",
                             history_options={"flows": self.root / "empty", "reports": self.root / "no-runs",
                                              "candidates": self.root / "no-drafts"}).to_dict()
        scenarios = data["regression_plan"]["cases"]
        data["regression_plan"]["cases"][1]["history_status"] = "action_asserted"
        steps = [{"tool": "tap", "args": {"target": {"text": "视频"}}},
                 {"tool": "tap", "args": {"target": {"text": "锁定"}}, "expect_text": ["解锁"]},
                 {"tool": "swipe", "args": {"direction": "left"}},
                 {"tool": "look", "expect_text": ["播放"]}]
        self.suite(steps)
        result = self.audit(data)
        self.assertTrue(result["valid"])
        rows = result["regression"]["cases"]
        self.assertEqual([r["status"] for r in rows], ["action_asserted", "missing", "partial"])
        self.suite(steps, [scenarios[1]["id"], "old-id"])
        report = self.audit(data)["regression"]
        self.assertEqual(report["cases"][1]["status"], "review")
        self.assertEqual(report["warnings"][0]["unknown_regression_id"], "old-id")

    def test_camera_return_warning_only_uses_current_draft(self):
        plan = build_plan(source(risk("倍速播放"), risk("拍照与相机", state="introduced")), {}, "demo")
        steps = [{"tool": "tap", "args": {"target": {"text": "视频"}}},
                 {"tool": "tap", "args": {"target": {"text": "1.5X"}}, "expect_text": ["1.5X"]},
                 {"tool": "tap", "args": {"target": {"text": "去拍照"}}},
                 {"tool": "back", "expect_text": ["播放"]}]
        self.suite(steps)
        result = self.audit({"regression_plan": plan})["regression"]
        self.assertEqual(result["warnings"][0]["reason"], "no_related_assertion_after_back")
        steps[-1]["expect_text"].append("1.5X")
        self.suite(steps)
        result = self.audit({"regression_plan": plan})["regression"]
        self.assertFalse(result["warnings"])
        self.assertEqual(result["cases"][1]["status"], "partial")

    def test_invalid_context_or_app_cannot_silently_remove_gaps(self):
        self.suite([{"tool": "look"}])
        self.assertFalse(self.audit({}, expected=1)["valid"])
        data = {"regression_plan": build_plan(source(risk("倍速播放")), {}, "other")}
        self.assertFalse(self.audit(data, expected=1)["valid"])
        data["regression_plan"]["cases"] = [None]
        self.assertFalse(self.audit(data, expected=1)["valid"])
