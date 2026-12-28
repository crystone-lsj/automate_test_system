"""Regression tests for list refresh, bounce and bounded gesture retries."""
import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from runner.engine import TestRun
from runner.model import TestCase
from runner.observation import same_viewport
from runner.paths import PathStore


LIST = ('Screen 414x896 pt @2x · 2 elements (+3 below)\n'
        'e1 header "课程详情" @12,102 198x21\ne2 button "第5讲" @25,564 376x48')
MOVED = LIST.replace("564", "431")
TARGET = MOVED + '\ne3 button "专属探索 +24 去挑战" @37,758 340x33'
SWIPE = {"x0": 235, "y0": 786, "x1": 235, "y1": 410, "seconds": 0.56}


class ListPhone:
    """Each gesture starts a new frame sequence. The last frame persists."""
    def __init__(self, *sequences, receipt="ok"):
        self.sequences = iter(sequences)
        self.frames = iter(next(self.sequences))
        self.receipt = receipt
        self.actions = []
        self.looks = 0

    def call(self, tool, args):
        if tool == "look":
            self.looks += 1
            self.page = next(self.frames, getattr(self, "page", LIST))
            result = {"text": self.page}
            if args.get("screenshot"):
                data = base64.b64encode(b"\xff\xd8" + self.page.encode()).decode()
                result["content"] = [{"type": "image", "data": data}]
            return result
        self.actions.append((tool, args, self.looks))
        if tool in ("scroll", "swipe"):
            self.frames = iter(next(self.sequences))
            return {"text": self.receipt}
        raise AssertionError(f"unexpected action {tool}")


class ScrollRecoveryTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)

    def execute(self, phone, limit=4, tool="scroll", check_timeout=0.02, pause=None):
        args = SWIPE if tool == "swipe" else {"direction": "down"}
        case = TestCase.from_mapping({
            "id": "scroll", "app": "demo", "steps": [
                {"id": "before", "tool": "look"},
                {"id": "move", "tool": tool, "args": args, "max_scrolls": limit},
                {"id": "check", "tool": "look", "expect_text": ["专属探索"], "timeout": check_timeout},
            ], "final_expect_text": ["专属探索"],
        })
        self.run_case = TestRun(case, self.root, self.root, phone)
        with patch.object(self.run_case, "_pause", side_effect=pause):
            state = self.run_case.run(manage_daemon=False)
        self.folder = self.run_case.run_dir
        self.events = [json.loads(line) for line in (self.folder / "events.jsonl").read_text().splitlines()]
        self.report = json.loads((self.folder / "run.json").read_text())
        return state.status

    def test_wait_for_refresh_and_skip_if_target_appears(self):
        phone = ListPhone([LIST, "加载中", MOVED, TARGET])
        self.assertEqual(self.execute(phone), "completed")
        self.assertEqual(phone.actions, [])
        self.assertTrue(any(e["event"] == "scroll_skipped" for e in self.events))

    def test_target_flashes_then_disappears_evidence_survives_success(self):
        phone = ListPhone([LIST], [TARGET, LIST], [TARGET])
        self.assertEqual(self.execute(phone, tool="swipe"), "completed")
        self.assertEqual([(tool, args) for tool, args, _ in phone.actions], [("swipe", SWIPE)] * 2)
        self.assertGreaterEqual(phone.actions[0][2], 2)
        warning, = self.report["scroll_warnings"]
        self.assertEqual(warning["reason"], "target_disappeared")
        frames = [json.loads((self.folder / path).read_text()) for path in warning["evidence"]]
        self.assertEqual([frame["text"] for frame in frames], [TARGET, LIST])
        for frame in frames:
            self.assertTrue((self.folder / frame["screenshot"]).is_file())
        self.assertTrue(any(e["event"] == "scroll_rebound" for e in self.events))

    def test_receipt_is_evidence_but_cannot_confirm_a_target(self):
        phone = ListPhone([LIST], [LIST], [TARGET], receipt="Scrolled down.\n" + TARGET)
        self.assertEqual(self.execute(phone), "completed")
        self.assertEqual(len(phone.actions), 2)
        first = self.report["scroll_warnings"][0]["evidence"][0]
        self.assertEqual(json.loads((self.folder / first).read_text())["source"], "gesture")

    def test_rebound_in_following_look_resumes_same_budget_and_path(self):
        phone = ListPhone([LIST], [TARGET, TARGET, LIST], [TARGET])
        self.assertEqual(self.execute(phone, limit=2, check_timeout=2), "completed")
        self.assertEqual([e["attempt"] for e in self.events if e["event"] == "search_scroll"], [1, 2])
        self.assertEqual(self.report["scroll_warnings"][0]["step_id"], "check")
        path = PathStore(self.root).save_candidate(run_dir=self.folder, case=self.run_case.case,
                                                   run_state=self.report)
        self.assertEqual([a["tool"] for a in path["actions"]], ["look", "scroll", "scroll", "look"])

        phone = ListPhone([LIST], [TARGET, TARGET, LIST])
        self.assertEqual(self.execute(phone, limit=1), "handoff_required")
        self.assertEqual(len(phone.actions), 1)

    def test_stalls_are_consecutive_and_real_motion_resets_count(self):
        self.assertTrue(same_viewport(LIST, LIST.replace("564", "565").replace("e2 ", "e31 ")))
        self.assertFalse(same_viewport(LIST, MOVED))
        phone = ListPhone([LIST], [LIST], [MOVED], [MOVED], [TARGET])
        self.assertEqual(self.execute(phone), "completed")
        self.assertEqual([e["consecutive"] for e in self.events if e["event"] == "scroll_no_progress"],
                         [1, 1])
        self.assertEqual(len(phone.actions), 4)

    def test_position_restored_without_target_is_reported(self):
        phone = ListPhone([LIST], [MOVED, LIST], [TARGET])
        self.assertEqual(self.execute(phone), "completed")
        self.assertEqual(self.report["scroll_warnings"][0]["reason"], "position_restored")

    def test_two_stalls_or_max_scrolls_stop_search(self):
        for frames, limit, reason in [(([LIST], [LIST]), 4, "no_progress"),
                                      (([MOVED], [LIST]), 2, "max_scrolls")]:
            with self.subTest(reason=reason):
                phone = ListPhone([LIST], *frames)
                self.assertEqual(self.execute(phone, limit=limit), "handoff_required")
                self.assertEqual(len(phone.actions), 2)
                self.assertEqual(self.report["current_step"], "check")
                self.assertEqual([e["reason"] for e in self.events if e["event"] == "search_stopped"],
                                 [reason])

    def test_cancel_during_stabilization_does_not_scroll(self):
        phone = ListPhone([LIST])
        self.assertEqual(self.execute(phone, pause=lambda _: self.run_case.cancel()), "cancelled")
        self.assertEqual(phone.actions, [])
