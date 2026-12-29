"""Exercise real orchestration with a local fake phone and Agent, never a live session."""
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from device.tapwright_mcp import TapwrightError
from runner.auto_agent import CodexCliAgentDriver
from runner.orchestrator import OrchestratorService


LOOK = {"id": "before", "tool": "look"}
SUCCESS = {"outcome": "PASS", "protocol": "official-tapwright-mcp"}
FINAL = {"text": "已完成"}
OFFLINE = "Error not_connected: not connected to the phone"


class RuntimeHandoffTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.flows = self.root / "flows" / "demo"
        self.flows.mkdir(parents=True)
        self.phone = Mock()
        self.agent = Mock()
        self.agent.run.return_value = SUCCESS
        self.service = OrchestratorService(self.root, case_root=self.flows.parent,
                                           client_factory=lambda _: self.phone, agent_driver=self.agent)
        self.case(LOOK)

    def case(self, *steps):
        data = {"id": "entry", "title": "入口", "app": "test.app", "steps": steps,
                "final_expect_text": ["已完成"]}
        (self.flows / "case.json").write_text(json.dumps(data), encoding="utf-8")

    def execute(self):
        result = self.service.run_case("entry", timeout_seconds=8)
        self.agent.run.assert_called_once()
        self.assertIsNone(self.service.ownership.read())
        self.assertEqual(result["run"]["owner"], "codex-auto")
        self.assertIn("auto_agent_started", [e["event"] for e in result["report"]["events"]])
        return result, self.agent.run.call_args.kwargs["handoff"]

    def tc017(self, found):
        course = "面授多作业_配置【1123-1】"
        self.case(LOOK, {"id": "s09-scroll", "tool": "scroll", "args": {"direction": "down"},
                         "max_scrolls": 1},
                  {"id": "s10-look", "tool": "look", "args": {"ocr": True, "screenshot": True},
                   "expect_text": [course], "timeout": 0.03})

        def call(tool, args):
            if tool == "scroll":
                return {"text": "Scrolled down"}
            if args.get("ocr"):
                raise TapwrightError("Error unsupported: OCR isn't installed")
            if self.agent.run.called:
                return FINAL
            if not any(c.args[1].get("ocr") for c in self.phone.call.call_args_list):
                return {"text": 'e1 header "全部课程"\ne2 text "其他课程"'}
            text = "全部课程"
            if found and args.get("ocr") is False:
                text += course + " 已完成"
            return {"text": text, "content": [{"type": "image", "data": "/9j/"}]}

        self.phone.call.side_effect = call

    def test_tc017_missing_ocr_recovers_without_agent(self):
        self.tc017(found=True)
        result = self.service.run_case("entry", timeout_seconds=8)
        self.agent.run.assert_not_called()
        self.assertEqual(result["run"]["result"], "PASS")
        self.assertEqual(result["run"]["ocr_fallback"]["category"], "missing")
        calls = [c.args for c in self.phone.call.call_args_list]
        self.assertEqual(sum(bool(args.get("ocr")) for _, args in calls), 1)
        self.assertTrue(all(tool == "look" for tool, _ in calls))

    def test_tc017_missing_ocr_then_target_missing_hands_off(self):
        self.tc017(found=False)
        result, handoff = self.execute()
        self.assertEqual(handoff["current_step"], "s10-look")
        self.assertEqual(handoff["completed_steps"], ["before", "s09-scroll"])
        self.assertFalse(handoff["last_action"]["arguments"]["ocr"])
        self.assertEqual(handoff["last_response"]["text"], "全部课程")
        self.assertIn("面授多作业", handoff["reason"])
        info = handoff["ocr_fallback"]
        self.assertEqual(info["step_id"], "s09-scroll")
        self.assertEqual(info["category"], "missing")
        self.assertTrue((Path(result["run"]["evidence_dir"]) / info["screenshot"]).is_file())
        calls = [c.args for c in self.phone.call.call_args_list]
        self.assertEqual(sum(bool(args.get("ocr")) for _, args in calls), 1)
        self.assertEqual(sum(tool == "scroll" for tool, _ in calls), 1)
        self.assertEqual(calls[-2:], [("look", {"screenshot": True, "ocr": False})] * 2)
        self.assertEqual(result["run"]["result"], "PASS")
        self.assertTrue(result["host_assertion"]["passed"])

    def test_host_checks_agent_result_using_automatic_ocr(self):
        self.phone.call.side_effect = [TapwrightError("interrupted"), {"text": "入口"},
                                       {"text": "e1 header \"结果\""}, {"text": 'o1 text "已完成"'}]
        result, _ = self.execute()
        self.assertTrue(self.phone.call.call_args.args[1]["ocr"])
        self.assertTrue(result["host_assertion"]["passed"])

    def test_implicit_ocr_failure_at_host_verification_uses_plain_look(self):
        self.phone.call.side_effect = [TapwrightError("interrupted"), {"text": "入口"},
                                       TapwrightError("OCR isn't installed"), FINAL]
        result, _ = self.execute()
        self.assertEqual(self.phone.call.call_args.args, ("look", {"screenshot": True, "ocr": False}))
        self.assertTrue(result["host_assertion"]["passed"])
        self.assertEqual(result["run"]["ocr_fallback"]["category"], "missing")
        self.assertEqual(result["run"]["result"], "PASS")

    def test_invalid_argument_response_hands_off_without_repeating_write(self):
        self.case({"id": "submit", "tool": "tap", "args": {"target": {"text": "提交"}}})
        self.phone.call.side_effect = [{"isError": True, "text": "Error bad_params: invalid target"},
                                       FINAL, FINAL]
        result, handoff = self.execute()
        self.assertIn("bad_params", handoff["reason"])
        self.assertEqual(handoff["interrupted_step"]["args"]["target"]["text"], "提交")
        self.assertEqual([c.args[0] for c in self.phone.call.call_args_list], ["tap", "look", "look"])
        self.assertEqual(result["run"]["result"], "PASS")

    def test_missing_target_remains_invalid_but_run_can_correct_it(self):
        self.case({"id": "missing", "tool": "tap", "args": {}})
        self.assertFalse(self.service.validate_case("entry")["valid"])
        self.phone.call.return_value = FINAL
        result, handoff = self.execute()
        self.assertIn("no target", handoff["reason"])
        self.assertEqual(handoff["current_step"], "missing")
        self.assertTrue(all(c.args[0] == "look" for c in self.phone.call.call_args_list))
        self.assertEqual(result["run"]["result"], "PASS")

    def test_daemon_start_and_boundary_read_fail_agent_can_still_recover(self):
        self.phone.start.side_effect = ConnectionRefusedError("connection refused")
        self.phone.call.side_effect = [TapwrightError(OFFLINE), FINAL]
        result, handoff = self.execute()
        self.assertEqual(handoff["interruption"], "startup")
        self.assertIsNone(handoff["current_step"])
        self.assertEqual(handoff["remaining_steps"], ["before"])
        self.assertEqual(handoff["error_type"], "ConnectionRefusedError")
        self.assertIn("有限重试", self.agent.run.call_args.kwargs["session"]["prompt"])
        self.assertEqual(result["run"]["result"], "PASS")

    def test_persistent_disconnect_only_blocks_after_agent_attempt(self):
        self.phone.call.side_effect = TapwrightError(OFFLINE)
        self.agent.run.return_value = {"outcome": "BLOCKED", "blocked_reason": "重试后仍离线"}
        result, handoff = self.execute()
        self.assertIn("not_connected", handoff["reason"])
        self.assertEqual(result["run"]["result"], "BLOCKED")
        self.assertEqual(result["run"]["error"], "重试后仍离线")
        self.phone.stop.assert_called_once()

    def test_unknown_error_in_final_observation_and_bad_host_response_cannot_pass(self):
        self.phone.call.side_effect = [{"text": "当前页面"}, RuntimeError("unexpected frame"),
                                       FINAL, {"is_error": True, "text": "已完成"}]
        result, handoff = self.execute()
        self.assertEqual(handoff["error_type"], "RuntimeError")
        self.assertEqual(handoff["interruption"], "final_assertion")
        self.assertEqual(handoff["completed_steps"], ["before"])
        self.assertEqual(result["run"]["result"], "BLOCKED")
        self.assertIsNone(result["host_assertion"]["passed"])

    def test_exception_during_input_redacts_error_and_arguments(self):
        self.case({"id": "fill", "tool": "type_text", "args": {"text": "sensitive-fixture"}})
        self.phone.call.side_effect = [ValueError("invalid sensitive-fixture"), FINAL, FINAL]
        result, handoff = self.execute()
        self.assertIn("type_text failed", handoff["reason"])
        directory = Path(result["run"]["evidence_dir"])
        for path in directory.glob("*.json*"):
            self.assertNotIn("sensitive-fixture", path.read_text(), path.name)

    def test_unknown_error_interactive_handoff_and_release(self):
        self.phone.call.side_effect = [RuntimeError("unexpected frame"), TapwrightError(OFFLINE),
                                       TapwrightError(OFFLINE), FINAL, FINAL]
        run_id = self.service.start_run("entry")["run_id"]
        state = self.service.wait_run(run_id, 5)
        self.assertEqual(state["status"], "handoff_required")
        self.assertIsNone(state["result"])
        self.phone.stop.assert_not_called()
        taken = self.service.takeover_run(run_id)
        self.assertIn("未知异常", taken["agent_session"]["prompt"])
        self.assertIn("screenshot=true, ocr=false", taken["agent_session"]["prompt"])
        self.assertEqual(self.phone.call.call_args.args, ("look", {"screenshot": True, "ocr": False}))
        lease = taken["agent_session"]["lease_id"]
        with self.assertRaises(TapwrightError):
            self.service.agent_call(run_id, lease, "look", {})
        self.assertEqual(self.phone.call.call_args.args, ("look", {"screenshot": True, "ocr": False}))
        observed = self.service.agent_call(run_id, lease, "look", {"ocr": True})
        self.assertEqual(self.phone.call.call_args.args, ("look", {"screenshot": True, "ocr": True}))
        self.assertEqual(observed["text"], "已完成")
        result = self.service.submit_agent_result(run_id, SUCCESS, lease)
        self.assertEqual(result["result"], "PASS")
        self.assertEqual(self.service.get_run_status(run_id)["agent_action_count"], 2)
        self.assertIsNone(self.service.ownership.read())

    def test_goal_evaluation_failure_cannot_prevent_handoff_or_produce_pass(self):
        path = self.flows / "case.json"
        data = json.loads(path.read_text())
        data["goals"] = [{"id": "check", "expect_text": ["已完成"]}]
        path.write_text(json.dumps(data), encoding="utf-8")
        self.phone.call.return_value = FINAL
        with patch("runner.engine.evaluate", side_effect=RuntimeError("evaluation failed")), \
                patch("runner.orchestrator.evaluate", side_effect=RuntimeError("evaluation failed")):
            result, handoff = self.execute()
        self.assertIn("evaluation failed", handoff["reason"])
        self.assertEqual(result["run"]["result"], "UNKNOWN")
        self.assertEqual(result["run"]["goal_results"][0]["result"], "UNKNOWN")

    def test_cancellation_beats_in_flight_tool_exception(self):
        entered, resume = threading.Event(), threading.Event()

        def fail(tool, args):
            entered.set()
            resume.wait(3)
            raise TapwrightError(OFFLINE)

        self.phone.call.side_effect = fail
        run_id = self.service.start_run("entry")["run_id"]
        self.assertTrue(entered.wait(2))
        self.service.cancel_run(run_id)
        resume.set()
        self.service._threads[run_id].join(3)
        self.assertEqual(self.service.get_run_status(run_id)["result"], "CANCELLED")
        self.assertFalse(self.service.get_handoff(run_id)["available"])
        self.assertIsNone(self.service.ownership.read())
        self.agent.run.assert_not_called()

    def test_unwritable_handoff_is_terminal_and_releases_lease(self):
        self.phone.call.side_effect = RuntimeError("unexpected frame")
        with patch("runner.engine.build_handoff", side_effect=OSError("write failed")):
            result = self.service.run_case("entry", timeout_seconds=5)
        self.assertEqual(result["run"]["result"], "BLOCKED")
        self.assertIn("无法生成接管上下文", result["run"]["error"])
        self.agent.run.assert_not_called()
        self.assertIsNone(self.service.ownership.read())

    def test_stop_while_waiting_for_interactive_takeover_releases_lease(self):
        self.phone.call.side_effect = TapwrightError(OFFLINE)
        run_id = self.service.start_run("entry")["run_id"]
        self.assertEqual(self.service.wait_run(run_id, 5)["status"], "handoff_required")
        self.assertEqual(self.service.cancel_run(run_id)["run"]["result"], "CANCELLED")
        self.assertFalse(self.service.takeover_run(run_id)["accepted"])
        self.assertIsNone(self.service.ownership.read())
        self.phone.stop.assert_called_once()

    def test_stop_during_automatic_recovery_terminates_local_agent(self):
        # A local stand-in for the CLI blocks until killed. No real Codex or MCP is started.
        program = self.root / "fake-agent"
        program.write_text("#!/bin/sh\ntouch agent-ready\nexec sleep 10\n", encoding="utf-8")
        program.chmod(0o700)
        self.service.agent_driver = CodexCliAgentDriver(str(program))
        self.phone.call.side_effect = [TapwrightError(OFFLINE), FINAL]
        output = {}
        worker = threading.Thread(target=lambda: output.update(self.service.run_case("entry")))
        worker.start()
        for _ in range(100):
            if (self.root / "agent-ready").exists():
                break
            worker.join(0.05)
        self.assertTrue((self.root / "agent-ready").exists())
        run_id = self.service.list_runs()["runs"][0]["run_id"]
        self.assertTrue(self.service.cancel_run(run_id)["requested"])
        worker.join(4)
        self.assertFalse(worker.is_alive())
        self.assertEqual(output["run"]["result"], "CANCELLED")
        self.assertEqual(self.phone.call.call_count, 2)
        self.assertIsNone(self.service.ownership.read())
