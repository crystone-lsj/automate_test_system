from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from runner.model import CaseStep, TestCase
from runner.paths import PathStore, _text


class ReplayFakeTapwright:
    def __init__(self):
        self.started = False
        self.stopped = False
        self.calls = []

    def start(self, keep_alive: bool = False):
        self.started = True

    def call(self, tool: str, arguments=None):
        self.calls.append((tool, arguments or {}))
        if tool == "open_app":
            return {"text": "App: com.example.demo\nHome"}
        return {"text": "Screen 414x896 pt @2x\nApp: com.example.demo\nReady"}

    def stop(self):
        self.stopped = True


class PathStoreTests(unittest.TestCase):
    def test_extracts_text_from_tapwright_mcp_content(self):
        self.assertEqual(_text({"content": [{"type": "text", "text": "Screen 414x896"}]}), "Screen 414x896")

    def test_candidate_replay_and_promotion(self):
        case = TestCase(
            id="demo",
            title="演示路径",
            app="com.example.demo",
            steps=(
                CaseStep("open", "open_app", {"app": "com.example.demo"}, ("Home",)),
                CaseStep("ready", "look", {}, ("Ready",)),
            ),
            final_expect_text=("Ready",),
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            run_dir = root / "run_demo"
            run_dir.mkdir()
            (run_dir / "open.response.json").write_text(json.dumps({"text": "App: com.example.demo\nHome"}), encoding="utf-8")
            (run_dir / "ready.response.json").write_text(json.dumps({"text": "Screen 414x896 pt @2x\nApp: com.example.demo\nReady"}), encoding="utf-8")
            (run_dir / "final.look.json").write_text(json.dumps({"text": "Screen 414x896 pt @2x\nApp: com.example.demo\nReady"}), encoding="utf-8")
            store = PathStore(root)
            candidate = store.save_candidate(
                run_dir=run_dir,
                case=case,
                run_state={"run_id": "run_demo", "status": "completed", "result": "PASS"},
            )
            self.assertEqual(candidate["status"], "candidate")
            self.assertEqual(candidate["device_layout"], "414x896 pt @2x")
            self.assertGreaterEqual(len(candidate["snapshots"]), 2)

            client = ReplayFakeTapwright()
            replay = store.replay(candidate["path_id"], project_root=root, client_factory=lambda _app: client)
            self.assertEqual(replay["result"], "PASS")
            self.assertTrue(client.started)
            self.assertTrue(client.stopped)
            promoted = store.promote(candidate["path_id"], replay["replay_id"])
            self.assertEqual(promoted["status"], "formal")
            self.assertEqual(store.list(status="formal")["count"], 1)

    def test_collects_official_tapwright_agent_events(self):
        case = TestCase(id="agent-demo", title="Agent 演示", app="com.example.demo", steps=(), final_expect_text=("Ready",))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            run_dir = root / "run_agent"
            run_dir.mkdir()
            event = {
                "type": "item.completed",
                "item": {
                    "type": "mcp_tool_call",
                    "server": "tapwright",
                    "tool": "look",
                    "arguments": {"screenshot": False},
                    "status": "completed",
                    "result": {"content": [{"type": "text", "text": "Screen 414x896 pt @2x\nApp: com.example.demo\nReady"}]},
                },
            }
            (run_dir / "agent-codex-events.jsonl").write_text(json.dumps(event) + "\n", encoding="utf-8")
            artifact = PathStore(root).save_candidate(
                run_dir=run_dir,
                case=case,
                run_state={"run_id": "run_agent", "status": "completed", "result": "PASS"},
                agent_result={"actions": [{"description": "look"}]},
            )
            self.assertTrue(any(item["source"] == "agent" for item in artifact["actions"]))
            self.assertTrue(any(item["device_layout"] == "414x896 pt @2x" for item in artifact["snapshots"]))

    def test_failed_replay_cannot_be_promoted(self):
        case = TestCase(id="demo", title="演示", app="com.example.demo", steps=(), final_expect_text=("Ready",))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            run_dir = root / "run_demo"
            run_dir.mkdir()
            store = PathStore(root)
            candidate = store.save_candidate(
                run_dir=run_dir,
                case=case,
                run_state={"run_id": "run_demo", "status": "completed", "result": "PASS"},
            )
            class FailingClient(ReplayFakeTapwright):
                def call(self, tool: str, arguments=None):
                    return {"text": "Screen 414x896 pt @2x\nApp: com.example.demo\nWrong"}

            replay = store.replay(candidate["path_id"], project_root=root, client_factory=lambda _app: FailingClient())
            self.assertEqual(replay["result"], "FAIL")
            with self.assertRaises(ValueError):
                store.promote(candidate["path_id"], replay["replay_id"])


if __name__ == "__main__":
    unittest.main()
