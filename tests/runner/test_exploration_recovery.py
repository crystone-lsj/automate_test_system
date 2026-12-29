"""Offline coverage for action evidence when converting an Agent trace."""
import json
import tempfile
import unittest
from pathlib import Path

from runner.exploration_builder import UnconfirmedAction, build_exploration
from runner.model import TestCase
from runner.orchestrator import OrchestratorService
from runner.paths import PathStore


def trace(tool, text="", **args):
    return {"source": "interactive", "status": "completed", "tool": tool, "text": text,
            "arguments": args, "run_id": "run_1", "handoff_id": "handoff"}


def case(final, *steps):
    return TestCase.from_mapping({
        "id": "entry", "title": "示例", "app": "demo", "final_expect_text": final,
        "steps": [{"id": "open", "tool": "open_app"}, {"id": "stop", "tool": "look"}, *steps],
    })


def generate(original, rows):
    return build_exploration(original, {"current_step": "stop"}, rows, rows[-1]["text"])["steps"]


def grid(count, first="已选择", second="已选择"):
    return ('Screen 414x896 pt\nApp: 示例\ne1 text "最近项目"\n'
            f'e2 button "{first}" @386,228 24x24\ne3 button "{second}" @74,332 25x24\n'
            f'e4 button "去提交（{count}）" @107,817 295x44')


def point(x, y, receipt="Tapped"):
    return trace("tap", receipt, target={"x": x, "y": y})


class RecoveryTests(unittest.TestCase):
    def test_sheet_requires_new_buttons_and_observed_dismissal(self):
        before = 'e1 button "去提交"\ne2 text "20"'
        sheet = before + '\ne3 button "继续拍"\ne4 button "已拍全，直接提交"'
        rows = [trace("look", before), trace("tap", target={"text": "去提交"}),
                trace("look", sheet), trace("tap", target={"text": "继续拍"}), trace("look", before)]
        original = case(["去提交", "20"])
        taps = [s for s in generate(original, rows) if s["tool"] == "tap"]
        self.assertEqual([s["args"]["target"]["text"] for s in taps], ["去提交", "继续拍"])
        self.assertEqual(taps[0]["expect_text"], ["继续拍", "已拍全，直接提交"])
        self.assertTrue(taps[0]["expect_change"])
        for invalid in (rows[:3], rows[:-1] + [trace("look", sheet)],
                        rows[:2] + [trace("look", before + '\ne3 text "时间变化"')] + rows[3:]):
            with self.assertRaisesRegex(UnconfirmedAction, "同名点击"):
                generate(original, invalid)

    def test_selection_misses_removed_only_with_later_badges_and_totals(self):
        original = case(["最近项目", "去提交（9）"], *[
            {"id": f"pick-{n}", "tool": "tap", "args": {"target": {"x": 10, "y": 20}},
             "expect_text": ["最近项目", f"去提交（{n}）"]} for n in (8, 9)])
        rows = [trace("look", grid(7)), point(398, 240, "No visible change."), trace("look", grid(7)),
                point(86, 344, "No visible change."), trace("look", grid(7)),
                point(407, 249), trace("look", grid(8, "8")), point(86, 344), trace("look", grid(9, "8", "9"))]
        taps = [s for s in generate(original, rows) if s["tool"] == "tap"]
        self.assertEqual([s["args"]["target"] for s in taps], [{"x": 407, "y": 249}, {"x": 86, "y": 344}])
        self.assertEqual([s["expect_text"][-1] for s in taps], ["去提交（8）", "去提交（9）"])
        self.assertTrue(all(s["screen_size"] == "414x896" and s["expect_change"] for s in taps))
        for index, replacement in [(1, point(398, 240)), (1, point(200, 820, "No visible change.")),
                                   (6, trace("look", grid(8))), (6, trace("look", grid(7, "8"))),
                                   (5, trace("scroll", direction="down"))]:
            with self.subTest(index=index), self.assertRaises(UnconfirmedAction):
                generate(original, rows[:index] + [replacement] + rows[index + 1:])

    def test_no_effect_submission_is_review_only(self):
        page = grid(7)
        rows = [trace("look", page), point(150, 832, "No visible change."), trace("look", page)]
        rows[1]["sequence"] = 41
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            service = OrchestratorService(root)
            directory = service.reports_root / "run_1"
            directory.mkdir(parents=True, exist_ok=True)
            state = {"run_id": "run_1", "result": "PASS", "handoff_id": "handoff",
                     "host_assertion": {"passed": True, "observed_text": page}}
            result = service._save_exploration(case(["最近项目"]), state, {"current_step": "stop"}, rows)
            self.assertFalse(result["saved"])
            draft = json.loads(Path(result["review_draft"]).read_text())
            self.assertEqual(draft["unconfirmed_sequence"], 41)
            self.assertFalse(draft["replayable"])
            self.assertNotIn("steps", draft)
            self.assertNotIn("arguments", json.dumps(draft))
            self.assertFalse(service.candidates.root.exists())

    def test_interrupted_search_retains_search_instead_of_stale_coordinate(self):
        original = case(["课程详情"], {"id": "move", "tool": "scroll", "args": {"direction": "down"},
                                     "max_scrolls": 8, "timeout": 50},
                        {"id": "inspect", "tool": "look", "expect_text": ["目标课程"]},
                        {"id": "open-course", "tool": "tap", "args": {"target": {"text": "目标课程"}},
                         "expect_text": ["目标课程", "课程详情"]})
        page = 'Screen 414x896 pt\ne1 header "目标课程"\ne2 text "课程详情"'
        rows = [trace("look", 'Screen 414x896 pt\ne1 text "全部课程"'), point(202, 416), trace("look", page)]
        for marker in ("move", "inspect", "open-course"):
            for gestures in ([], [trace("scroll", direction="down"), rows[0]]):
                recorded = [rows[0], *gestures, *rows[1:]]
                steps = build_exploration(original, {"current_step": marker}, recorded, page)["steps"]
                self.assertEqual(steps[2:4], original.snapshot["steps"][2:4])
                self.assertEqual(steps[4]["args"], original.snapshot["steps"][4]["args"])
                self.assertTrue(steps[4]["expect_change"])
                self.assertEqual(steps[4]["evidence"]["strategy"], "visual_list_entry")
                self.assertEqual(steps[4]["evidence"]["extra_gestures"], len(gestures) // 2)
                self.assertNotIn("416", json.dumps(steps))
        other = page.replace("目标课程", "其他课程")
        with self.assertRaisesRegex(ValueError, "缺少跳转证据"):
            build_exploration(original, {"current_step": "move"}, rows, other)

    def test_edge_gesture_does_not_become_a_skippable_search(self):
        rows = [trace("look", grid(7)), trace("scroll", direction="up", to="start"), trace("look", grid(7))]
        steps = generate(case(["最近项目"]), rows)
        self.assertEqual(steps[-3]["args"]["to"], "start")
        self.assertNotIn("expect_text", steps[-2])
        self.assertEqual(steps[-1]["expect_text"], ["最近项目"])

    def test_raw_trace_keeps_actual_point_but_candidate_uses_verified_entry(self):
        original = case(["详情"], {"id": "move", "tool": "scroll", "args": {"direction": "down"}},
                        {"id": "check", "tool": "look", "expect_text": ["课程甲"]},
                        {"id": "open-course", "tool": "tap", "args": {"target": {"text": "课程甲"}},
                         "expect_change": True, "expect_text": ["课程甲", "详情"]})
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = PathStore(root)
            (root/"handoff.json").write_text(json.dumps({"current_step": "check"}))
            for label in ("课程甲", "课程乙"):
                rows = [trace("look", "Screen 414x896 pt · 0 elements", ocr=False), point(202, 416),
                        trace("look", f'e1 header "{label}"\ne2 text "详情"')]
                log = root/"agent-trace.jsonl"
                log.write_text("".join(json.dumps(dict(r, sequence=n, at="now", screenshot=None, step_id="check")) + "\n"
                                       for n, r in enumerate(rows, 1)))
                artifact = store.save_candidate(run_dir=root, case=original, run_state={})
                click = artifact["actions"][-2]
                self.assertIn("416", log.read_text())
                if label == "课程甲":
                    self.assertEqual(click["arguments"], {"target": {"text": label}})
                    self.assertTrue(click["list_entry"])
                else:
                    self.assertFalse(click["replayable"])
