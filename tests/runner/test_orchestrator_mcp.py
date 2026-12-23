from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path

from runner.orchestrator import OrchestratorService


class FakeTapwright:
    def start(self, keep_alive: bool = False):
        return None

    def call(self, tool: str, arguments=None):
        arguments = arguments or {}
        if tool == "open_app":
            return {"text": "学什么 秋季课 科学思维"}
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


class OrchestratorServiceTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()

