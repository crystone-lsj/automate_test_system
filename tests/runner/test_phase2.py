"""Offline regressions for delayed H5 content, safe search and takeover evidence."""
import base64
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from runner.agent_trace import collect
from runner.auto_agent import CodexCliAgentDriver
from runner.engine import TestRun
from runner.model import TestCase
from runner.observation import changed, missing_text
from runner.orchestrator import OrchestratorError, OrchestratorService
from runner.paths import PathStore


COURSE = ('Screen 414x896 pt @2x · 3 elements (+5 below)\nApp: 学什么\n'
          'e1 header "面授多作业_配置【1123-1】" @10,30 217x22\n'
          'e2 button "练 · 巩固练习 必做" @15,603 234x24\n'
          'e3 button "自我巩固 +24 去提交" @15,735 250x28')
ENTRIES = COURSE + '\ne4 button "拓 • 进阶挑战" @15,760 220x30\ne5 button "专属探索 +24 去挑战" @15,800 220x32'
OPTIONAL = ('Screen 414x896 pt @2x · 2 elements\nApp: 学什么\n'
            'e1 header "第5讲 专属探索" @17,133 132x25\ne2 button "拍照上传 +8" @210,435 126x85')
OPEN = {"id": "open", "tool": "open_app", "args": {"app": "demo"}, "expect_text": ["学什么"]}
CHECK = {"id": "check", "tool": "look", "expect_text": ["专属探索"], "timeout": 0.01}
TAP = {"id": "explore", "tool": "tap", "args": {"target": {"text": "专属探索"}},
       "expect_text": ["专属探索"], "timeout": 0.06}


class Device:
    def __init__(self, start, frames=()):
        self.current = start
        self.frames = iter(frames)
        self.calls = []

    def start(self, **kwargs):
        pass

    def stop(self):
        pass

    def call(self, tool, arguments):
        self.calls.append((tool, arguments))
        if tool == "tap":
            return {"text": 'Tapped e5 button "专属探索 +24 去挑战".'}
        if tool == "look":
            self.current = next(self.frames, self.current)
        return {"text": self.current}


class ScrollDevice(Device):
    """Repeated observations do not advance the list. Only a gesture does."""
    def call(self, tool, arguments):
        self.calls.append((tool, arguments))
        if tool in ("scroll", "swipe"):
            self.current = next(self.frames, self.current)
        return {"text": self.current}


def sample(*steps):
    return {"id": "entry", "title": "作业入口", "app": "demo",
            "steps": [OPEN, *steps], "final_expect_text": ["专属探索"]}


class PhaseTwoTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def execute(self, device, *steps):
        run = TestRun(TestCase.from_mapping(sample(*steps)), self.root, self.root, device)
        run.run(manage_daemon=False)
        return run

    def test_typography_preserves_identity_and_element_boundaries(self):
        self.assertFalse(missing_text(ENTRIES, ["练·巩固练习", "拓·进阶挑战", "必做", "配置[1123-1]"]))
        self.assertFalse(missing_text("练 · 巩固\n练习", ["练·巩固练习"]))
        self.assertTrue(missing_text(ENTRIES, ["练·巩固练习"], "exact"))
        for expected in ("配置【11231】", "配置【1123-2】", "必做自我巩固", "已提交"):
            self.assertTrue(missing_text(ENTRIES, [expected]))
        self.assertTrue(missing_text(COURSE + '\ne4 text "专属探索" @50,910 60x30', ["专属探索"]))
        self.assertFalse(changed(ENTRIES, ENTRIES.replace("e5 ", "e398 "), ["专属探索"]))

    def test_one_tap_loading_then_detail(self):
        device = Device(ENTRIES, [ENTRIES, "加载中", "第5讲 进阶挑战", OPTIONAL])
        with patch.object(TestRun, "_pause"):
            run = self.execute(device, TAP, CHECK)
        self.assertEqual(run.state.result, "PASS")
        self.assertEqual([t for t, _ in device.calls].count("tap"), 1)
        self.assertIn("拍照上传", (run.run_dir / "explore.response.json").read_text())

    def test_receipt_and_unchanged_page_cannot_pass(self):
        device = Device(ENTRIES)
        run = self.execute(device, TAP)
        self.assertEqual(run.state.status, "handoff_required")
        self.assertIn("transition", run.state.error)
        self.assertEqual(run.handoff["completed_steps"], ["open"])
        self.assertEqual(run.handoff["last_response"]["text"], ENTRIES)
        self.assertEqual(run.handoff["case_json"]["steps"][1], TAP)
        self.assertEqual(run.handoff["current_step"], "explore")
        self.assertEqual([t for t, _ in device.calls].count("tap"), 1)

    def test_reuse_direction_for_assertion_above_scroll_chain(self):
        device = ScrollDevice(COURSE, [ENTRIES])
        run = self.execute(device, {"id": "groups", "tool": "look",
                                  "expect_text": ["练·巩固练习", "必做", "拓·进阶挑战"]},
                           {"id": "before", "tool": "look"},
                           {"id": "scroll", "tool": "scroll", "args": {"direction": "down"}}, CHECK)
        self.assertEqual(run.state.result, "PASS")
        self.assertEqual([a for t, a in device.calls if t == "scroll"], [{"direction": "down"}])
        path = PathStore(self.root).save_candidate(run_dir=run.run_dir, case=run.case, run_state=run.state.as_dict())
        self.assertEqual([a["tool"] for a in path["actions"]], ["open_app", "scroll", "look", "look", "look"])

    def test_tab_search_bounded_and_skip_when_visible(self):
        for frames, count, status in [([ENTRIES], 0, "completed"), ([COURSE, "其他", ENTRIES], 2, "completed"),
                                      ([COURSE], 2, "handoff_required")]:
            device = ScrollDevice(frames[0], frames[1:])
            with patch.object(TestRun, "_pause", return_value=None):
                run = self.execute(device, {"id": "before", "tool": "look"},
                                   {"id": "move", "tool": "scroll", "args": {"direction": "left"},
                                    "max_scrolls": 2}, CHECK)
            self.assertEqual(run.state.status, status)
            self.assertEqual([a for t, a in device.calls if t == "scroll"], [{"direction": "left"}] * count)

    def test_codex_events_extract_images_errors_and_redact_input(self):
        log = io.StringIO()
        for tool, args, content in [
            ("look", {}, [{"type": "text", "text": "页面"},
                          {"type": "image", "data": base64.b64encode(b"\xff\xd8jpeg").decode()}]),
            ("type_text", {"text": "private-value"}, [{"type": "text", "text": "private-value"}]),
            ("back", {}, [{"type": "text", "text": "Error not_actionable: no_action"}]),
        ]:
            event = {"type": "item.completed", "item": {"type": "mcp_tool_call", "server": "tapwright",
                     "tool": tool, "arguments": args, "result": {"content": content}}}
            CodexCliAgentDriver._store_event(self.root, log, json.dumps(event))
        rows = collect(self.root)
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[2]["status"], "failed")
        self.assertTrue((self.root / rows[0]["screenshot"]).is_file())
        self.assertNotIn("private-value", log.getvalue() + json.dumps(rows))
        self.assertEqual(len(collect(self.root)), 3)

    def test_import_legacy_without_dropping_stale_or_failed_actions(self):
        items = [{"tool": "look", "text": ENTRIES},
                 {"tool": "tap", "args": {"target": {"ref": "e5"}}, "text": "Tapped e5"},
                 {"tool": "back", "text": "Error not_actionable"},
                 {"tool": "look", "text": OPTIONAL, "file": "optional.jpg"}]
        (self.root / "takeover-observations.json").write_text(json.dumps(items))
        (self.root / "optional.jpg").write_bytes(b"image")
        store = PathStore(self.root)
        actions, snapshots = store._collect_agent_trace(self.root, {})
        self.assertEqual(len(actions), 4)
        self.assertEqual(len(snapshots), 2)
        self.assertEqual(snapshots[-1]["screenshot"], "optional.jpg")
        self.assertFalse(actions[1]["replayable"])
        self.assertFalse(actions[2]["replayable"])
        self.assertEqual(len(collect(self.root)), 4)

    def test_manual_context_lease_and_host(self):
        flows = self.root / "flows"
        flows.mkdir()
        (flows / "entry.json").write_text(json.dumps(sample(dict(TAP, timeout=0.01), CHECK)))
        (flows / "other.json").write_text(json.dumps(dict(sample(TAP), id="example")))
        device = Device(ENTRIES)
        service = OrchestratorService(self.root, case_root=flows, client_factory=lambda app: device)
        with patch.dict("os.environ", IOS_SOURCE_ROOT=str(self.root), H5_SOURCE_ROOT=str(self.root)):
            run_id = service.start_run("entry")["run_id"]
            service.wait_run(run_id, 5)
        takeover = service.takeover_run(run_id)
        handoff = takeover["handoff"]
        self.assertEqual(handoff["related_formal_cases"][0]["id"], "example")
        self.assertTrue(handoff["source_paths"]["h5"]["available"])
        self.assertEqual(handoff["source_paths"]["ios"]["path"], str(self.root))
        lease = takeover["agent_session"]["lease_id"]
        with self.assertRaises(OrchestratorError):
            service.agent_call(run_id, "wrong", "tap", {})
        service.agent_call(run_id, lease, "look", {})
        submitted = service.submit_agent_result(run_id, {"outcome": "PASS", "protocol": "official-tapwright-mcp"}, lease)
        self.assertEqual(submitted["result"], "UNKNOWN")
        self.assertFalse(service.ownership.read())
        self.assertEqual(service.get_run_status(run_id)["agent_action_count"], 1)

    def test_manual_success_preserves_trace_in_path(self):
        flows = self.root / "flows"
        flows.mkdir()
        (flows / "entry.json").write_text(json.dumps(sample(CHECK)))
        device = Device(COURSE)
        service = OrchestratorService(self.root, case_root=flows, client_factory=lambda app: device)
        run_id = service.start_run("entry")["run_id"]
        service.wait_run(run_id, 5)
        lease = service.takeover_run(run_id)["agent_session"]["lease_id"]
        service.agent_call(run_id, lease, "tap", TAP["args"])
        device.current = OPTIONAL
        service.agent_call(run_id, lease, "look", {})
        out = service.submit_agent_result(run_id, {"outcome": "PASS", "protocol": "official-tapwright-mcp"}, lease)
        self.assertEqual(out["result"], "PASS")
        self.assertEqual([a["tool"] for a in out["candidate_path"]["actions"]], ["open_app", "tap", "look"])
        self.assertEqual(out["candidate_path"]["handoff_step"], "check")
        rows = (service.reports_root / run_id / "agent-trace.jsonl").read_text().splitlines()
        self.assertEqual([json.loads(row)["source"] for row in rows], ["handoff", "interactive", "interactive", "host"])


    def test_pre_tap_waits_for_late_child_and_uses_unique_spelling(self):
        detail = OPTIONAL.replace("专属探索", "专 属 探 索")
        device = Device(COURSE, [detail, OPTIONAL])
        run = self.execute(device, dict(TAP, expect_change=False), CHECK)
        self.assertEqual(run.state.result, "PASS")
        taps = [args for tool, args in device.calls if tool == "tap"]
        self.assertEqual(taps, [{"target": {"text": "第5讲 专 属 探 索"}}])

    def test_h5_timeout_preserves_last_frame_without_second_tap(self):
        device = Device(ENTRIES, ["加载中"])
        run = self.execute(device, TAP)
        self.assertEqual(run.state.status, "handoff_required")
        self.assertIn("loading", run.state.error)
        self.assertEqual(run.handoff["last_response"]["text"], "加载中")
        self.assertEqual(run.handoff["action_receipt"], "explore.action.json")
        self.assertEqual([tool for tool, _ in device.calls].count("tap"), 1)

    def test_streaming_cli_and_frozen_handoff(self):
        # Local stub speaks the same NDJSON protocol. No external Agent or device.
        script = self.root / "fake-agent"
        script.write_text("""#!/usr/bin/env python3
import json, pathlib, sys
assert "handoff.json" in sys.argv[-1]
path = pathlib.Path(sys.argv[sys.argv.index("--output-last-message") + 1])
result = {"outcome":"PASS","protocol":"official-tapwright-mcp"}
path.write_text(json.dumps(result))
for kind in ("item.started", "item.completed"):
    print(json.dumps({"type":kind, "item":{"type":"mcp_tool_call","tool":"look","id":"sample",
          "server":"tapwright","arguments":{"screenshot":True},"result":{"text":"visible"}}}), flush=True)
""")
        script.chmod(0o700)
        (self.root / "handoff.json").write_text(json.dumps({"current_step": "check"}))
        result = CodexCliAgentDriver(str(script)).run(project_root=self.root, run_dir=self.root,
                                                      session={}, handoff={}, timeout_seconds=30)
        self.assertEqual(result["outcome"], "PASS")
        rows = collect(self.root)
        self.assertEqual([(r["step_id"], r["text"]) for r in rows], [("check", "visible")])
