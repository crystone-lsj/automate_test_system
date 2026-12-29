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

    def impact(self, *names, path="VideoPlayer.swift", **fields):
        risks = [dict(path=path, line=i, name=n, state="existing", snapshot="head")
                 for i, n in enumerate(names, 1)]
        return build_context(prd_data={}, git_data={"impact": dict(risks=risks, **fields)},
                             app="demo", history_options=self.options).impact_history

    def test_impact_uses_full_steps_and_all_revisions_in_one_scan(self):
        from unittest.mock import patch
        from knowledge import history
        for i in range(7):
            self.formal(case(f"other-{i}", tap("暑假课程")))
        player = case("z", tap("视频"), tap("锁"), {"tool": "look", "expect_text": ["解锁"]},
                      *[tap("课程") for _ in range(13)])
        self.formal(player)
        with patch.object(history, "_catalog", wraps=history._catalog) as catalog, \
                patch.object(history, "_evidence", wraps=history._evidence) as evidence:
            ctx = build_context(prd_data={"documents": [{"title": "暑假课程"}]},
                                git_data={"changed_files": [{"path": "VideoPlayer.swift", "status": "M",
                                             "content": "func lockButtonAction() { player.seekTo(0) }"}]},
                                app="demo", history_options=dict(self.options, limit=1))
        self.assertEqual((catalog.call_count, evidence.call_count), (1, 1))
        self.assertNotEqual(ctx.history["matches"][0]["id"], "z")
        rows = {r["name"]: r for r in ctx.impact_history["risks"]}
        row = rows["锁定与解锁"]
        self.assertEqual(row["status"], "action_asserted")
        self.assertEqual(ctx.impact["risks"][row["risk_index"]]["line"], row["line"])
        match, = row["matches"]
        self.assertEqual((match["step"], match["check"]), (2, 3))
        info = ctx.impact_history["references"][match["ref"]]
        self.assertEqual((info["id"], info["status"]), ("z", "formal_unverified"))
        self.assertEqual(rows["进度条拖动"]["status"], "no_match")

    def test_menu_and_return_labels_do_not_imply_playback_or_persistence(self):
        self.formal(case("speed", tap("去看讲解"), dict(tap("播放速度"), expect_text=["1.0X", "1.5X"]),
                         dict(tap("1.5X"), expect_text=["1.5X"]), tap("去拍照"),
                         {"tool": "back", "expect_text": ["播放"]},
                         {"tool": "swipe", "args": {"direction": "left"}},
                         {"tool": "look", "expect_text": ["锁"]}))
        rows = self.impact("倍速播放", "锁定与解锁", "进度条拖动", "播放与暂停", "手势交互")["risks"]
        self.assertEqual([r["status"] for r in rows], ["partial", "partial", "no_match", "partial", "no_match"])
        hit, = rows[0]["matches"]
        self.assertEqual((hit["step"], hit["text"]), (3, "1.5X"))
        self.assertEqual(hit["next_back"], {"step": 5, "related_labels": []})
        self.assertEqual(rows[1]["matches"][0]["kind"], "visible")

    def test_assertions_do_not_cross_actions_or_unrelated_pages(self):
        self.formal(case("wrong", tap("密码设置"), dict(tap("锁"), expect_text=["解锁"])))
        self.formal(case("elsewhere", tap("视频"), {"tool": "back"}, tap("设置"),
                         dict(tap("锁"), expect_text=["解锁"])))
        self.formal(dict(case("title", tap("课程")), title="视频锁定与解锁"))
        row, = self.impact("锁定与解锁")["risks"]
        self.assertEqual(row["status"], "review")
        self.formal(case("earlier", tap("视频"), {"tool": "look", "expect_text": ["解锁"]},
                         tap("锁定"), tap("更多"), {"tool": "look", "expect_text": ["解锁"]}))
        self.formal(case("hidden", tap("视频"), tap("锁定"), {"tool": "type_text", "args": {"text": "private"}},
                         {"tool": "look", "expect_text": ["解锁"]}))
        row, = self.impact("锁定与解锁")["risks"]
        self.assertEqual(row["status"], "partial")
        self.assertEqual([m["kind"] for m in row["matches"][:2]], ["action", "action"])

    def test_agent_requires_current_evidence_and_remains_distinct_from_formal(self):
        data = case("lock", tap("视频"), dict(tap("锁定"), expect_text=["已锁定"]))
        write(self.candidates / "suite/cases/candidate.json", dict(data, id="candidate"))
        self.formal(dict(data, id="wrong", app="other"))
        self.agent(data, version=2)
        self.recovery(data)
        self.assertFalse(self.impact("锁定与解锁")["references"])
        self.agent(data)
        ref, = self.impact("锁定与解锁")["references"].values()
        self.assertEqual((ref["status"], ref["stats"]["attempts"]), ("exploration_pass", 0))
        self.report(data, "retry", source="agent", agent_version=1, result="FAIL")
        self.assertFalse(self.impact("锁定与解锁")["references"])
        self.formal(data)
        ref, = self.impact("锁定与解锁")["references"].values()
        self.assertEqual([s["source"] for s in ref["sources"]], ["formal"])
        self.report(data, "pass", source="agent", agent_version=1, independent_replay="passed")
        ref, = self.impact("锁定与解锁")["references"].values()
        self.assertEqual([s["source"] for s in ref["sources"]], ["formal", "agent"])
        self.assertEqual(ref["stats"]["success_rate"], .5)

    def test_final_and_goal_checks_reliability_and_redaction(self):
        a = dict(case("a", tap("视频"), tap("锁定")), final_expect_text=["已锁定"])
        b = dict(case("b", tap("面授多作业_配置【1123-1】"), tap("视频"), tap("锁定")),
                 goals=[{"id": "state", "via": "锁定", "header": "已锁定"}])
        self.formal(a)
        self.formal(b)
        self.report(a, "fail", result="FAIL")
        data = self.impact("锁定与解锁")
        self.assertNotIn("1123-1", json.dumps(data, ensure_ascii=False))
        self.assertEqual([m["check"] for m in data["risks"][0]["matches"]], ["goal:1", "final"])
        self.report(a, "success")
        self.report(a, "success2")
        self.assertEqual(self.impact("锁定与解锁")["risks"][0]["matches"][0]["check"], "final")

    def test_dynamic_control_related_page_and_structural_risk_stay_reviewable(self):
        self.formal(case("example", tap("视频"), tap("字幕切换")))
        data = self.impact("控件文案 字幕切换", path="Panel.vue",
                           affected_files=[{"path": "Player.vue"}],
                           relationships=[{"source": "Player.vue", "target": "Panel.vue"}])
        row, = data["risks"]
        self.assertEqual(row["status"], "review")
        self.assertEqual(row["matches"][0]["scope"], "related")
        self.assertIn(row["matches"][0]["ref"], data["page_hints"]["Player.vue"])

    def test_no_history_bad_inputs_unversioned_reports_and_empty_diff(self):
        data = self.impact("倍速播放")
        self.assertIn("formal_unavailable", data["gaps"])
        self.assertEqual(data["risks"][0]["status"], "no_history")
        self.formal(case("bad")).write_text("{")
        self.assertIn("invalid_formal_case", self.impact("倍速播放")["gaps"])
        item = case("entry", tap("视频"))
        self.formal(item)
        self.report(item, "old", suite=None)
        result = self.impact("倍速播放")
        self.assertIn("unversioned_report", result["gaps"])
        self.assertEqual(result["risks"][0]["status"], "no_match")
        self.assertEqual(self.impact()["risks"], [])
