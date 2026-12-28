"""Offline history fixtures. No device or live repository is required."""
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from knowledge.candidate_cases import content_digest
from knowledge.context_builder import build_context
from knowledge.history import search_history
from runner.agent_session import AgentSessionManager
from runner.handoff import build_handoff
from runner.model import TestCase


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def tap(name):
    return {"tool": "tap", "args": {"target": {"text": name}}}


def case(name, *steps):
    return {"id": name, "title": "作业入口", "app": "demo", "final_expect_text": ["作业"],
            "steps": [dict(step, id=f"s{i}") for i, step in enumerate(steps or [tap("自我巩固")])]}


class HistoryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.flows = root / "flows"
        self.candidates = root / "drafts"
        self.reports = root / "reports"
        self.options = dict(flows=self.flows, candidates=self.candidates, reports=self.reports)

    def formal(self, data):
        return write(self.flows / "suite" / (data["id"] + ".json"), data)

    def agent(self, data, **metadata):
        meta = dict(version=1, exploration_result="PASS", run_ids=["run_saved"],
                    generated_revision=content_digest(data), review_status="pending")
        meta.update(metadata)
        return write(self.candidates / "suite/agent_cases/TC001/a.json",
                     dict(data, source="agent", agent_metadata=meta))

    def report(self, data, run, **changes):
        report = dict(suite="suite", case_id=data["id"], case_revision=content_digest(data),
                      source="formal", run_id="run_" + run, result="PASS", status="completed")
        report.update(changes)
        return write(self.reports / report["run_id"] / "run.json", report)

    def recovery(self, data, **changes):
        return self.report(data, "saved", source="candidate", case_revision="old", handoff_id="takeover",
                           host_assertion={"passed": True}, agent_case={"saved": True, "version": 1,
                           "revision": content_digest(data)}, **changes)

    def search(self, query="作业", **kwargs):
        return search_history(query, app="demo", **self.options, **kwargs)

    def test_only_registered_same_app_and_continuous_formal_behaviors(self):
        for name in ("one", "two"):
            self.formal(case(name, tap("学习"), {"tool": "look"},
                             {"tool": "scroll", "args": {"direction": "left"}, "max_scrolls": 6},
                             {"tool": "look", "expect_text": ["全部课程"]}, tap("全部课程"),
                             {"tool": "back"}, tap("自我巩固"),
                             {"tool": "type_text", "args": {"text": "sensitive-fixture-only"}}, tap("专属探索")))
        self.formal(dict(case("other"), app="other"))
        self.formal(case("omitted"))
        write(self.flows / "suite/.suite-order", ["one.json", "two.json", "other.json"])
        write(self.candidates / "suite/cases/draft.json", case("draft"))
        result = self.search()
        self.assertEqual(["one", "two"], [m["id"] for m in result["matches"]])
        common, = result["common_behaviors"]
        self.assertEqual((common["from"], common["to"], common["case_count"]), ("学习", "全部课程", 2))
        steps = common["example"]["steps"]
        self.assertEqual([s["tool"] for s in steps], ["tap", "look", "scroll", "look", "tap"])
        self.assertEqual((steps[2]["direction"], steps[2]["max_scrolls"]), ("left", 6))
        self.assertEqual(steps[2]["find"], ["全部课程"])
        self.assertEqual(self.search("飞行模式")["matches"], [])

    def test_redaction_and_coordinate_swipe(self):
        self.formal(case("entry", tap("面授多作业_配置【1123-1】"), tap("e126"),
                         {"tool": "type_text", "args": {"text": "sensitive-fixture-only"}},
                         {"tool": "swipe", "args": {"x0": 133, "x1": 133, "y0": 555, "y1": 111}},
                         {"tool": "tap", "args": {"target": {"x": 45, "y": 67}}, "screen_size": "390x844",
                          "expect_text": ["账号 123456789", "https://invalid", "作业"]}))
        result = self.search()
        serialized = json.dumps(result, ensure_ascii=False)
        for sensitive in ("1123-1", "e126", "sensitive-fixture-only", "x0", "123456789", "https://", '"x"'):
            self.assertNotIn(sensitive, serialized)
        steps = result["matches"][0]["steps"]
        self.assertEqual(steps[0]["target"], "〈当前课程〉")
        self.assertEqual(steps[1]["finger_direction"], "up")
        self.assertTrue(steps[2]["requires_relocation"])
        self.assertEqual(steps[2]["screen_size"], "390x844")

    def test_rates_refresh_and_do_not_transfer_to_new_content(self):
        a, b = case("a"), case("b")
        self.formal(a)
        self.formal(b)
        self.report(a, "old", case_revision="old")
        self.report(a, "cancel", result="CANCELLED", handoff_id="stop")
        self.report(a, "offline", result="BLOCKED", current_step="s0", independent_replay="failed")
        self.report(a, "unknown", result="UNKNOWN")
        self.report(a, "one")
        self.report(b, "two")
        self.report(a, "fail", result="FAIL")
        best, second = self.search()["matches"]
        self.assertEqual(best["id"], "b")
        self.assertEqual(second["stats"]["success_rate"], .5)
        self.assertEqual(second["stats"]["attempts"], 2)
        for i in range(3):
            self.report(b, f"fail{i}", result="FAIL")
        self.assertEqual(self.search()["matches"][0]["id"], "a")
        self.formal(dict(a, title="作业入口更新"))
        updated = next(m for m in self.search()["matches"] if m["id"] == "a")
        self.assertIsNone(updated["stats"]["success_rate"])
        self.assertEqual(updated["status"], "formal_unverified")

    def test_exploration_requires_evidence_and_excludes_failed_or_edited_versions(self):
        data = case("entry")
        self.agent(data)
        self.assertFalse(self.search()["matches"])
        self.recovery(data)
        self.assertEqual(self.search()["matches"][0]["status"], "exploration_pass")
        self.agent(data, review_status="rejected")
        self.assertFalse(self.search()["matches"])
        self.agent(dict(data, title="作业改稿"), generated_revision=content_digest(data))
        self.assertFalse(self.search()["matches"])
        self.agent(data)
        self.report(data, "attempt", source="agent", agent_version=1, handoff_id="again",
                    independent_replay="failed")
        self.assertFalse(self.search()["matches"])

    def test_promoted_version_combines_sources_and_separates_handoffs(self):
        data = case("entry")
        self.agent(data)
        self.formal(data)
        self.recovery(data)
        self.report(data, "independent", source="agent", agent_version=1, independent_replay="passed")
        self.report(data, "wrong", source="agent", agent_version=2, independent_replay="passed")
        self.report(data, "assisted", handoff_id="takeover")
        match, = self.search()["matches"]
        self.assertEqual([s["source"] for s in match["sources"]], ["formal", "agent"])
        stats = match["stats"]
        self.assertEqual((stats["exploration_passes"], stats["passed"], stats["handoffs"]), (1, 1, 1))
        self.assertEqual(stats["success_rate"], .5)

    def test_goals_require_local_evidence_for_the_same_run(self):
        data = dict(case("entry"), goals=[{"id": "visit", "header": "作业"}])
        self.agent(data)
        self.recovery(data)
        self.assertFalse(self.search()["matches"])
        result = [{"id": "visit", "result": "PASS", "evidence": ["agent-trace.jsonl#1"]}]
        trace = self.recovery(data, goal_results=result).parent / "agent-trace.jsonl"
        row = dict(run_id="run_other", handoff_id="takeover", status="completed",
                   sequence=1, tool="look", arguments={}, text="作业")
        write(trace, row)
        self.assertFalse(self.search()["matches"])
        write(trace, dict(row, run_id="run_saved"))
        self.assertEqual(self.search()["matches"][0]["stats"]["exploration_passes"], 1)

    def test_context_uses_body_and_tolerates_missing_or_broken_history(self):
        def build():
            return build_context(prd_data={"documents": [{"title": "新版布局", "content": "增加专属探索"}]},
                                 git_data={}, app="demo", history_options=self.options).to_dict()["history"]
        self.assertEqual(build(), {"matches": [], "common_behaviors": []})
        self.formal(case("broken")).write_text("{", encoding="utf-8")
        self.formal(case("entry", tap("专属探索")))
        self.assertEqual(build()["matches"][0]["id"], "entry")

    def test_handoff_uses_interrupted_target_and_custom_roots(self):
        current = case("live", tap("学习"), tap("专属探索"))
        self.formal(current)
        self.report(current, "previous")
        self.formal(case("other", tap("学习")))
        path = case("history", tap("专属探索"))
        self.agent(path)
        self.recovery(path)
        directory = self.report(path, "current", source="agent", agent_version=1,
                                independent_replay="passed").parent
        item = replace(TestCase.from_mapping(current), origin={"suite": "suite",
                                                              "case_revision": content_digest(current)})
        handoff = build_handoff(directory, item, item.steps[1], "入口不可见", None, {"text": "课程"}, [],
                                history_root=self.flows, candidate_root=self.candidates, completed_steps=["s0"])
        matches = handoff["history"]["matches"]
        self.assertEqual(handoff["history"]["current_version"]["stats"]["last_pass_run"], "run_previous")
        self.assertEqual([m["id"] for m in matches], ["history", "other"])
        self.assertEqual(matches[0]["stats"]["attempts"], 0)
        self.assertEqual(handoff["related_formal_cases"][0]["id"], "other")
        self.assertIn("history.matches", AgentSessionManager().create(handoff, "agent", {})["prompt"])
        self.assertEqual(json.loads((directory / "handoff.json").read_text())["history"], handoff["history"])
