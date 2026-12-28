from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from runner.cases import CaseCatalog
from runner.engine import TestRun
from runner.model import TestCase


class FakeTapwright:
    def __init__(self):
        self.calls: list[tuple[str, dict]] = []

    def start(self, keep_alive: bool = False):
        self.calls.append(("serve", {"keep_alive": keep_alive}))

    def call(self, tool: str, arguments=None):
        arguments = arguments or {}
        self.calls.append((tool, arguments))
        if tool == "open_app":
            return {"text": "学什么 秋季课 科学思维"}
        if tool == "look" and len(self.calls) > 1 and self.calls[-2][0] == "open_app":
            return {"text": 'App: 学什么 (com.student.learnwhat)\ne1 tab "选课" selected\ne2 tab "学习"\ne3 tab "我的"'}
        if tool == "look":
            return {"text": "学什么 秋季课 【科学思维】三年级-秋季 三年级秋季科学思维 秋季S 班级详情 【线下】三年级秋季S 科学思维 添加选课单 已添加选课单 选课单 合计"}
        target = arguments.get("target", {})
        if target.get("text") == "【科学思维】三年级-秋季":
            return {"text": "三年级秋季科学思维 秋季S"}
        if target.get("text") == "秋季S":
            return {"text": "班级详情 【线下】三年级秋季S 科学思维 添加选课单"}
        if target.get("text") == "添加选课单":
            return {"text": "班级详情 科学思维 已添加选课单"}
        if target.get("label") == "选课单":
            return {"text": "选课单 科学思维 合计"}
        return {"text": "学什么 秋季课 科学思维"}

    def stop(self):
        self.calls.append(("stop", {}))


class LoadingThenReadyTapwright(FakeTapwright):
    def __init__(self):
        super().__init__()
        self.course_list_looks = 0
        self.loading_course_list = False

    def call(self, tool: str, arguments=None):
        arguments = arguments or {}
        target = arguments.get("target", {})
        if tool == "tap" and target.get("text") == "【科学思维】三年级-秋季":
            self.loading_course_list = True
            return {"text": "三年级秋季科学思维 秋季S"}
        if tool == "look":
            if self.loading_course_list:
                self.course_list_looks += 1
                if self.course_list_looks < 3:
                    return {"text": "三年级秋季科学思维 加载中"}
                self.loading_course_list = False
        return super().call(tool, arguments)


class PhaseOneRunnerTests(unittest.TestCase):
    def test_initialization_without_open_step_waits_for_real_tabs_only_once(self):
        class Device(FakeTapwright):
            frames = iter([
                'e1 text "选课 学习 我的"',
                'e1 tab "选课"\ne2 tab "学习" selected\ne3 tab "我的"',
                'e1 tab "选课" selected\ne2 tab "学习"\ne3 tab "我的" @0,950 40x30',
                'e1 tab "选课" selected\ne2 tab "学习"\ne3 tab "我的"\ne4 alert "弹窗"',
            ])

            def call(self, tool, arguments):
                self.calls.append((tool, arguments))
                if tool == "look":
                    rows = next(self.frames, 'e1 tab "选课" selected\ne2 tab "学习"\ne3 tab "我的"')
                    return {"text": "Screen 414x896 pt\nApp: 学什么 (com.student.learnwhat)\n" + rows}
                return {"text": "OK"}

        app = "com.student.learnwhat"
        case = TestCase.from_mapping({"id": "home", "app": app, "steps": [
            {"id": "check", "tool": "look", "expect_text": ["学习"]},
            {"id": "open-again", "tool": "open_app", "args": {"app": app}},
        ]})
        device = Device()
        with tempfile.TemporaryDirectory() as directory:
            run = TestRun(case, Path(directory), Path(directory), device)
            run._pause = lambda _: None
            self.assertEqual(run.run(manage_daemon=False).result, "PASS")
            self.assertEqual(device.calls[:2], [("close_app", {"app": app}), ("open_app", {"app": app})])
            self.assertEqual([tool for tool, _ in device.calls],
                             ["close_app", "open_app"] + ["look"] * 6 + ["open_app", "look"])
            self.assertEqual(run.completed_steps, ["check", "open-again"])

    def test_close_failure_does_not_continue_on_stale_screen(self):
        class RefusingDevice(FakeTapwright):
            def call(self, tool, arguments):
                self.calls.append((tool, arguments))
                return {"isError": True, "text": "Error busy: cannot close"}

        case = TestCase.from_mapping({"id": "blocked", "app": "com.student.learnwhat",
                                      "steps": [{"id": "open", "tool": "open_app"}]})
        device = RefusingDevice()
        with tempfile.TemporaryDirectory() as directory:
            run = TestRun(case, Path(directory), Path(directory), device)
            self.assertEqual(run.run(manage_daemon=False).status, "handoff_required")
            self.assertEqual(device.calls, [("close_app", {"app": case.app})])
            self.assertEqual(run.handoff["last_action"]["tool"], "close_app")
            self.assertIn("cannot close", run.handoff["reason"])

    def test_catalog_loads_declarative_case(self):
        root = Path(__file__).resolve().parents[2] / "学什么测试用例仓库" / "flows"
        case = CaseCatalog(root).find("course-cart-add")
        self.assertEqual(case.app, "com.student.learnwhat")
        self.assertEqual(case.steps[0].tool, "open_app")

    def test_catalog_loads_cases_inside_requirement_suite_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "flows"
            suite = root / "家长端购课需求"
            suite.mkdir(parents=True)
            case = {
                "id": "course-list",
                "title": "课程列表",
                "app": "com.student.learnwhat",
                "steps": [{"id": "open-app", "tool": "open_app", "args": {}}],
                "final_expect_text": ["学什么"],
            }
            (suite / "01-course-list.json").write_text(json.dumps(case), encoding="utf-8")
            self.assertEqual(CaseCatalog(root).find("course-list").title, "课程列表")
            self.assertEqual(len(CaseCatalog(root).list_cases()), 1)

    def test_run_writes_state_and_events_without_device_adapter(self):
        root = Path(__file__).resolve().parents[2]
        case = CaseCatalog(root / "学什么测试用例仓库" / "flows").find("course-cart-add")
        fake = FakeTapwright()
        with tempfile.TemporaryDirectory() as directory:
            state = TestRun(case, Path(directory), root, fake).run(manage_daemon=True)
            self.assertEqual(state.result, "PASS")
            run_dir = Path(state.evidence_dir)
            self.assertTrue((run_dir / "run.json").exists())
            events = (run_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()
            names = [json.loads(line)["event"] for line in events]
            self.assertIn("run_started", names)
            self.assertIn("run_completed", names)
            self.assertEqual(fake.calls[0][0], "serve")
            self.assertEqual(fake.calls[-1][0], "stop")

    def test_look_retries_loading_page_until_expected_text(self):
        root = Path(__file__).resolve().parents[2]
        case = CaseCatalog(root / "学什么测试用例仓库" / "flows").find("course-cart-add")
        fake = LoadingThenReadyTapwright()
        with tempfile.TemporaryDirectory() as directory:
            state = TestRun(case, Path(directory), root, fake).run(manage_daemon=True)
            self.assertEqual(state.result, "PASS")
            events = (Path(state.evidence_dir) / "events.jsonl").read_text(encoding="utf-8").splitlines()
            names = [json.loads(line)["event"] for line in events]
            self.assertIn("step_retry", names)


if __name__ == "__main__":
    unittest.main()
