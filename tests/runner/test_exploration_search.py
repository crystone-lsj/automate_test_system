"""Exercise recorded takeover generation and replay using an in-memory phone."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from runner.engine import TestRun
from runner.exploration_builder import build_exploration
from runner.model import TestCase
from runner.observation import target_arguments

PAGE = 'e1 header "课程详情"\ne2 button "拓 · 进阶挑战"'
VISIBLE = PAGE + '\ne3 button "专属探索 +24 去挑战"'
HEADING = 'e1 header "第5讲 专属探索"'
DETAIL = HEADING + '\ne2 button "播放视频讲解"'


def trace(tool, text="", **args):
    return {"source": "interactive", "tool": tool, "text": text,
            "status": "completed", "arguments": args}


def generate(tool="scroll", direction="down", actual=False, declaration=True):
    steps = [{"id": "start", "tool": "open_app", "args": {"app": "demo"}},
             {"id": "return", "tool": "back", "expect_text": ["课程详情"]},
             {"id": "inspect", "tool": "look"}]
    if declaration:
        steps.append({"id": "move", "tool": tool, "args": {"direction": direction}, "max_scrolls": 2})
    steps.extend([{"id": "check", "tool": "look", "expect_text": ["专属探索"], "timeout": 20},
                  {"id": "visit", "tool": "tap", "args": {"target": {"text": "专属探索"}},
                   "expect_text": ["专属探索"]}])
    case = TestCase.from_mapping({"id": "entry", "title": "挑战", "app": "demo", "steps": steps,
                                  "final_expect_text": ["专属探索"],
                                  "goals": [{"id": "detail", "via": "专属探索", "header": "专属探索",
                                             "expect_text": ["播放视频讲解"]}]})
    rows = [trace("look", 'e1 header "巩固练习"'), trace("back")]
    if actual:
        rows.extend([trace("look", PAGE), trace(tool, direction=direction)])
    rows.extend([trace("look", VISIBLE), trace("tap", target={"text": "专属探索 +24 去挑战"}),
                 trace("look", DETAIL)])
    return build_exploration(case, {"current_step": "return"}, rows, DETAIL)


class Phone:
    def __init__(self, hidden):
        self.hidden = hidden
        self.location = "start"
        self.actions = []
        self.delay = 2

    def call(self, tool, args):
        if tool in ("back", "tap", "scroll", "swipe"):
            self.actions.append((tool, args))
            if tool == "back":
                self.location = "list"
            elif tool == "tap":
                self.location = "detail"
            else:
                self.hidden = False
            return {"text": "ok"}
        if self.location == "start":
            return {"text": 'e1 header "巩固练习"'}
        if self.location == "list":
            return {"text": PAGE if self.hidden else VISIBLE.replace("+24", "+88")}
        if self.delay:
            self.delay -= 1
            return {"text": HEADING}
        return {"text": DETAIL}


class SearchTests(unittest.TestCase):
    def test_visible_during_recording_can_be_hidden_on_return(self):
        data = generate()
        steps = data["steps"]
        self.assertEqual([s["tool"] for s in steps[-5:]], ["look", "scroll", "look", "tap", "look"])
        self.assertNotIn("专属探索", steps[-5].get("expect_text", []))
        self.assertEqual(steps[-4]["max_scrolls"], 2)
        self.assertEqual(steps[-3]["timeout"], 20)
        self.assertNotIn("+24", json.dumps(steps))
        self.assertIn("播放视频讲解", steps[-2]["expect_text"])
        for hidden in (False, True):
            with tempfile.TemporaryDirectory() as tmp, patch.object(TestRun, "_pause"):
                phone = Phone(hidden)
                run = TestRun(TestCase.from_mapping(data), Path(tmp), Path(tmp), phone)
                state = run.run(manage_daemon=False)
                self.assertEqual(state.result, "PASS", state.error)
                self.assertEqual(phone.delay, 0)
                self.assertEqual(phone.actions, [("back", {})] +
                                 ([("scroll", {"direction": "down"})] if hidden else []) +
                                 [("tap", {"target": {"text": "专属探索 +88 去挑战"}})])

    def test_horizontal_search_and_observed_gesture_are_not_duplicated(self):
        for actual in (False, True):
            for tool, direction in (("swipe", "right"), ("scroll", "left"), ("scroll", "down")):
                steps = generate(tool, direction, actual)["steps"]
                gestures = [s for s in steps if s["tool"] in {"scroll", "swipe"}]
                self.assertEqual(len(gestures), 1)
                self.assertEqual(gestures[0]["args"], {"direction": direction})
                self.assertEqual(gestures[0]["tool"], tool)
                self.assertEqual(gestures[0]["max_scrolls"], 2)

    def test_no_blind_scroll_or_ambiguous_reward_click(self):
        steps = generate(declaration=False)["steps"]
        self.assertFalse(any(s["tool"] in {"scroll", "swipe"} for s in steps))
        with self.assertRaises(AssertionError):
            target_arguments({"target": {"text": "专属探索"}},
                             VISIBLE + '\ne4 button "专属探索 +88 去挑战"', "normalized")

    def test_only_heading_waits_for_list_before_deciding_to_scroll(self):
        data = generate()
        phone = Phone(False)
        call = phone.call
        frames = iter(['e1 header "课程详情"'] * 3)

        def delayed(tool, args):
            if phone.location == "list" and tool == "look":
                text = next(frames, None)
                if text:
                    return {"text": text}
            return call(tool, args)

        with tempfile.TemporaryDirectory() as tmp, patch.object(TestRun, "_pause"):
            phone.call = delayed
            run = TestRun(TestCase.from_mapping(data), Path(tmp), Path(tmp), phone)
            self.assertEqual(run.run(manage_daemon=False).result, "PASS")
            self.assertEqual([t for t, _ in phone.actions], ["back", "tap"])
