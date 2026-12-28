from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path

from runner.orchestrator import OrchestratorService


HOME = ('Screen 414x896 pt\nApp: 学什么 (com.student.learnwhat)\n'
        'e1 tab "选课" value="1" selected @2,814 134x48\n'
        'e2 tab "学习" @140,814 134x48\ne3 tab "我的" @278,814 134x48')


class FakeTapwright:
    just_opened = False

    def start(self, keep_alive: bool = False):
        return None

    def call(self, tool: str, arguments=None):
        arguments = arguments or {}
        if tool == "open_app":
            self.just_opened = True
            return {"text": "学什么 秋季课 科学思维"}
        if tool == "look" and self.just_opened:
            self.just_opened = False
            return {"text": HOME}
        if tool == "look":
            return {"text": "学什么 秋季课 【科学思维】三年级-秋季 三年级秋季科学思维 秋季S 班级详情 【线下】三年级秋季S 科学思维 添加选课单 选课单 合计"}
        target = arguments.get("target", {})
        if target.get("text") == "【科学思维】三年级-秋季":
            return {"text": "三年级秋季科学思维 秋季S"}
        if target.get("text") == "秋季S":
            return {"text": "班级详情 【线下】三年级秋季S 科学思维 添加选课单"}
        if target.get("label") == "选课单":
            return {"text": "选课单 科学思维 合计"}
        return {"text": "班级详情 科学思维 已添加选课单"}

    def stop(self):
        return None


class SlowFakeTapwright(FakeTapwright):
    def call(self, tool: str, arguments=None):
        time.sleep(0.03)
        return super().call(tool, arguments)


class HandoffFakeTapwright(FakeTapwright):
    def __init__(self):
        self.calls = []
        self.allow_host_assertion = False

    def start(self, keep_alive: bool = False):
        self.calls.append(("serve", {"keep_alive": keep_alive}))

    def call(self, tool: str, arguments=None):
        arguments = arguments or {}
        self.calls.append((tool, arguments))
        if tool == "look" and self.calls[-2][0] == "open_app":
            return {"text": HOME}
        if self.allow_host_assertion and tool == "look":
            return {"text": "选课单 科学思维 合计"}
        if tool == "open_app":
            return {"text": "学什么"}
        if tool == "look":
            return {"text": "学什么 秋季课 科学思维"}
        return {"text": "学什么 秋季课 科学思维"}

    def stop(self):
        self.calls.append(("stop", {}))


class FakeAgentDriver:
    def __init__(self, result=None):
        self.result = result or {
            "outcome": "PASS",
            "protocol": "official-tapwright-mcp",
            "confidence": "confirmed",
            "summary": "自动 Agent 已完成",
            "observed_goal": "学什么",
            "actions": [{"tool": "look"}],
            "evidence": [{"kind": "look"}],
            "blocked_reason": None,
        }
        self.calls = []

    def run(self, **kwargs):
        self.calls.append(kwargs)
        return self.result


class OrchestratorServiceTests(unittest.TestCase):
    def test_suite_restarts_after_handoff_even_when_reusing_daemon(self):
        class Device:
            def __init__(self):
                self.calls = []
                self.launches = 0

            def call(self, tool, arguments):
                self.calls.append(tool)
                if tool == "open_app":
                    self.launches += 1
                    return {"text": HOME}
                if tool == "look" and self.launches == 1:
                    return {"text": 'App: 学什么 (com.student.learnwhat)\ne1 text "完成这节课的学习任务"'}
                return {"text": HOME}

            def stop(self):
                pass

        device = Device()
        driver = FakeAgentDriver({"outcome": "BLOCKED", "summary": "首页未恢复"})
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            suite = root / "flows" / "启动"
            suite.mkdir(parents=True)
            for name in ("first", "second"):
                (suite / f"{name}.json").write_text(json.dumps({
                    "id": name, "title": name, "app": "com.student.learnwhat",
                    "steps": [{"id": "open", "tool": "open_app", "timeout": 0.01},
                              {"id": "study", "tool": "tap", "args": {"target": {"text": "学习"}}}],
                    "final_expect_text": ["学习"],
                }), encoding="utf-8")
            service = OrchestratorService(root, case_root=suite.parent, client_factory=lambda _: device,
                                          agent_driver=driver)
            result = service.run_suite("启动", reuse_daemon=True, timeout_seconds=10)
            first, second = [case["run"] for case in result["cases"]]
            self.assertEqual((first["result"], second["result"]), ("BLOCKED", "PASS"))
            self.assertEqual(len(driver.calls), 1)
            self.assertEqual(first["current_step"], "open")
            self.assertEqual(second["owner"], "runner")
            self.assertIsNone(second["handoff_id"])
            self.assertIsNone(service.ownership.read())
            self.assertEqual([t for t in device.calls if t != "look"],
                             ["close_app", "open_app", "close_app", "open_app", "tap"])

    def test_mcp_lifecycle_tools_read_and_verify_a_run(self):
        root = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as directory:
            service = OrchestratorService(
                root,
                reports_root=Path(directory),
                client_factory=lambda _app: FakeTapwright(),
            )
            catalog = service.list_cases(include_steps=True)
            self.assertTrue(any(item["case_id"] == "course-cart-add" for item in catalog["cases"]))
            started = service.start_run("course-cart-add")
            finished = service.wait_run(started["run_id"], timeout_seconds=10)
            self.assertEqual(finished["result"], "PASS")
            self.assertTrue(service.verify_run(started["run_id"])["verified"])
            report = service.get_report(started["run_id"])
            self.assertIn("run_completed", [event["event"] for event in report["events"]])
            self.assertFalse(service.get_handoff(started["run_id"])["available"])
            self.assertFalse(service.takeover_run(started["run_id"])["accepted"])

    def test_management_methods_cover_preflight_history_validation_and_event_cursor(self):
        root = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as directory:
            service = OrchestratorService(root, reports_root=Path(directory), client_factory=lambda _app: FakeTapwright())
            health = service.health_check(run_doctor=False)
            self.assertTrue(health["ready"])
            self.assertTrue(service.validate_case("course-cart-add")["valid"])
            started = service.start_run("course-cart-add")
            finished = service.wait_run(started["run_id"], timeout_seconds=10)
            listed = service.list_runs(case_id="course-cart-add", status="completed")
            self.assertEqual(listed["count"], 1)
            events = service.get_run_events(started["run_id"], after=0, limit=3)
            self.assertEqual(events["after"], 0)
            self.assertEqual(events["next"], 3)
            self.assertTrue(events["has_more"])
            self.assertEqual(finished["result"], "PASS")

    def test_cancel_run_is_cooperative_and_records_cancelled_result(self):
        root = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as directory:
            service = OrchestratorService(root, reports_root=Path(directory), client_factory=lambda _app: SlowFakeTapwright())
            started = service.start_run("course-cart-add")
            requested = service.cancel_run(started["run_id"], reason="test_cancel")
            self.assertTrue(requested["requested"])
            finished = service.wait_run(started["run_id"], timeout_seconds=10)
            self.assertEqual(finished["result"], "CANCELLED")

    def test_phase3_handoff_takeover_and_host_assertion(self):
        root = Path(__file__).resolve().parents[2]
        fake = HandoffFakeTapwright()
        with tempfile.TemporaryDirectory() as directory:
            service = OrchestratorService(root, reports_root=Path(directory), client_factory=lambda _app: fake)
            started = service.start_run("course-cart-add")
            handoff_state = service.wait_run(started["run_id"], timeout_seconds=10)
            self.assertEqual(handoff_state["status"], "handoff_required")
            handoff = service.get_handoff(started["run_id"])
            self.assertTrue(handoff["available"])
            self.assertNotIn("gs515189", json.dumps(handoff, ensure_ascii=False))
            takeover = service.takeover_run(started["run_id"], owner="codex")
            self.assertTrue(takeover["accepted"])
            self.assertEqual(takeover["status"], "agent_owned")
            fake.allow_host_assertion = True
            submitted = service.submit_agent_result(
                started["run_id"],
                {"outcome": "PASS", "protocol": "official-tapwright-mcp", "confidence": "confirmed", "summary": "已通过官方 Tapwright 观察确认", "evidence": [{"kind": "look"}]},
                lease_id=takeover["agent_session"]["lease_id"],
            )
            self.assertEqual(submitted["result"], "PASS")
            self.assertTrue(submitted["host_assertion"]["passed"])
            self.assertEqual(service.get_run_status(started["run_id"])["result"], "PASS")

    def test_phase3_agent_pass_without_host_evidence_is_not_pass(self):
        root = Path(__file__).resolve().parents[2]
        fake = HandoffFakeTapwright()
        with tempfile.TemporaryDirectory() as directory:
            service = OrchestratorService(root, reports_root=Path(directory), client_factory=lambda _app: fake)
            started = service.start_run("course-cart-add")
            service.wait_run(started["run_id"], timeout_seconds=10)
            takeover = service.takeover_run(started["run_id"])
            submitted = service.submit_agent_result(started["run_id"], {"outcome": "PASS", "summary": "Agent 自称完成"}, takeover["agent_session"]["lease_id"])
            self.assertEqual(submitted["result"], "BLOCKED")

    def test_phase4_run_case_completes_without_manual_lifecycle_calls(self):
        root = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as directory:
            driver = FakeAgentDriver()
            service = OrchestratorService(root, reports_root=Path(directory), client_factory=lambda _app: FakeTapwright(), agent_driver=driver)
            result = service.run_case("course-cart-add", timeout_seconds=10)
            self.assertEqual(result["run"]["result"], "PASS")
            self.assertEqual(result["run"]["status"], "completed")
            self.assertEqual(driver.calls, [])
            self.assertIn("run_completed", [item["event"] for item in result["report"]["events"]])

    def test_phase4_run_case_automatically_takes_over_and_submits_agent_result(self):
        root = Path(__file__).resolve().parents[2]
        fake = HandoffFakeTapwright()
        fake.allow_host_assertion = True
        driver = FakeAgentDriver()
        with tempfile.TemporaryDirectory() as directory:
            service = OrchestratorService(root, reports_root=Path(directory), client_factory=lambda _app: fake, agent_driver=driver)
            result_holder = {}
            result = service.run_case("course-cart-add", timeout_seconds=10, agent_timeout_seconds=30)
            result_holder.update(result)
            self.assertEqual(result_holder["run"]["result"], "PASS")
            self.assertEqual(result_holder["run"]["owner"], "codex-auto")
            self.assertEqual(len(driver.calls), 1)
            events = [item["event"] for item in result_holder["report"]["events"]]
            self.assertIn("auto_agent_started", events)
            self.assertIn("auto_agent_finished", events)
            self.assertIn("auto_run_completed", events)
            self.assertIsNotNone(result["candidate_path"])
            self.assertEqual(result["candidate_path"]["status"], "candidate")
            self.assertEqual([item["step_id"] for item in result["candidate_path"]["actions"] if item.get("source") == "runner"], ["open-app"])
            self.assertEqual(service.list_paths(status="candidate")["count"], 1)

    def test_run_suite_executes_all_cases_and_writes_summary(self):
        root = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as directory:
            case_root = Path(directory) / "flows"
            suite = case_root / "家长端购课需求"
            suite.mkdir(parents=True)
            for case_id, title in (("course-list", "课程列表"), ("cart-add", "加入选课单")):
                (suite / f"{case_id}.json").write_text(
                    json.dumps({
                        "id": case_id,
                        "title": title,
                        "app": "com.student.learnwhat",
                        "steps": [{"id": "open-app", "tool": "open_app", "args": {}}],
                        "final_expect_text": ["学什么"],
                    }),
                    encoding="utf-8",
                )
            service = OrchestratorService(
                root,
                reports_root=Path(directory) / "reports",
                case_root=case_root,
                client_factory=lambda _app: FakeTapwright(),
            )
            result = service.run_suite("家长端购课需求", timeout_seconds=10)
            self.assertEqual(result["result"], "PASS")
            self.assertEqual(result["case_count"], 2)
            self.assertEqual(result["passed_count"], 2)
            self.assertTrue(Path(result["report_file"]).exists())


if __name__ == "__main__":
    unittest.main()

