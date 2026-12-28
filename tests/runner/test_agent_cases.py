"""Offline integration of directory migration, capture, replay and selected promotion."""
import json
import runpy
import tempfile
import unittest
from pathlib import Path

from knowledge.candidate_cases import CandidateCaseError, migrate_suite, read_suite, review_suite
from runner.agent_trace import record
from runner.cases import CaseCatalog
from runner.exploration_builder import build_exploration
from runner.model import TestCase
from runner.orchestrator import OrchestratorService

SUITE = "作业"
SCOPE = dict(suite=SUITE, case_id="entry", version=1)
HOME = 'Screen 414x896 pt @2x · 2 elements\nApp: 示例\ne1 button "详情 +24 去挑战" @0,55 220x30'
DETAIL = 'Screen 414x896 pt @2x · 2 elements\nApp: 示例\ne1 header "第5讲 详情" @0,55 220x30\ne2 text "题目" @0,145 220x30'


def sample():
    return {"id": "entry", "title": "查看详情", "app": "demo",
            "steps": [{"id": "open", "tool": "open_app", "args": {"app": "demo"}},
                      {"id": "missing", "tool": "look", "expect_text": ["错误文案"], "timeout": .01},
                      {"id": "go", "tool": "tap", "args": {"target": {"text": "详情"}},
                       "expect_text": ["详情"]}],
            "final_expect_text": ["详情"]}


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


class Device:
    def __init__(self):
        self.current = HOME
        self.calls = []

    def start(self, **kwargs):
        pass

    def stop(self):
        pass

    def call(self, tool, args):
        self.calls.append(tool)
        if tool == "open_app":
            self.current = HOME
        if tool == "tap":
            self.current = DETAIL
            return {"text": 'Tapped e1 button "详情".'}
        return {"text": self.current}


class Driver:
    def __init__(self, device):
        self.device = device

    def run(self, *, run_dir, **kwargs):
        record(run_dir, "look", {}, {"text": HOME}, source="codex")
        args = {"target": {"ref": "e1"}}
        record(run_dir, "tap", args, self.device.call("tap", args), source="codex")
        record(run_dir, "look", {}, {"text": DETAIL}, source="codex")
        return {"outcome": "PASS", "protocol": "official-tapwright-mcp"}


class AgentCasesTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.flows = self.root / "flows"
        self.draft = self.root / "candidate_cases" / SUITE
        self.draft.mkdir(parents=True)
        self.manifest = {"schema_version": "phase5.candidate-suite.v1", "review": {"status": "pending"},
                         "requirement": {"title": SUITE, "directory_name": SUITE}, "overview_file": "test-plan.md",
                         "cases": [{"id": "entry", "file": "entry.json"}, {"id": "other", "file": "other.json"}]}
        write(self.draft / "candidate.json", self.manifest)
        write(self.draft / "entry.json", sample())
        write(self.draft / "other.json", dict(sample(), id="other", title="第二条"))
        (self.draft / "test-plan.md").write_text("entry.json other.json")
        self.device = Device()
        self.service = OrchestratorService(self.root, case_root=self.flows,
                                           client_factory=lambda _: self.device, agent_driver=Driver(self.device))
        self.store = self.service.explorations

    def seed(self, n=0, run=0):
        data = sample()
        data["steps"] = [data["steps"][0], {"id": "a", "tool": "tap", "args": {"target": {"text": str(n)}}}]
        state = {"run_id": f"run_{n}_{run}"}
        return self.store.save(SUITE, data, state, self.root)

    def explore(self):
        return self.service.run_case("entry", source="candidate", suite=SUITE)["agent_case"]

    def test_migration_keeps_ids_order_and_independent_review(self):
        self.assertEqual(len(migrate_suite(self.draft, dry_run=True)["moves"]), 2)
        self.assertFalse((self.draft / "cases").exists())
        migrate_suite(self.draft)
        self.assertEqual(migrate_suite(self.draft)["moves"], {})
        suite = read_suite(self.draft)
        self.assertTrue((self.draft / "cases/TC001_查看详情.json").is_file())
        self.assertIn("TC002", (self.draft / "test-plan.md").read_text())
        suite.manifest["cases"].reverse()
        write(suite.source, suite.manifest)
        suite = read_suite(self.draft)
        review_suite(self.draft, "approved", revision=suite.revision)
        self.assertEqual(self.seed()["case_number"], "TC001")
        self.assertEqual(read_suite(self.draft).status, "approved")
        self.assertEqual([c.id for c in self.service.candidates.list_cases(SUITE)], ["other", "entry"])

    def test_manifest_cannot_publish_agent_file(self):
        path = self.seed()["path"]
        self.manifest["cases"][0]["file"] = str(Path(path).relative_to(self.draft.resolve()))
        write(self.draft / "candidate.json", self.manifest)
        with self.assertRaises(CandidateCaseError):
            read_suite(self.draft)

    def test_rotation_dedup_and_protection(self):
        self.seed(1)
        self.assertEqual(self.seed(1)["success_count"], 1)
        self.assertEqual(self.seed(1, 2)["success_count"], 2)
        self.service.agent_cases("pin", **SCOPE)
        for n in range(2, 7):
            self.seed(n)
        items = self.store.list(SUITE)
        self.assertEqual([i["version"] for i in items], [1, 3, 4, 5, 6])
        for item in items:
            self.service.agent_cases("pin", suite=SUITE, case_id="entry", version=item["version"])
        pending = self.seed(7)
        self.assertFalse(pending["saved"])
        self.assertTrue(Path(pending["pending"]).is_file())
        self.assertEqual(len(self.store.list(SUITE)), 5)
        self.service.agent_cases("unpin", **SCOPE)
        self.assertEqual(self.seed(7)["version"], 7)

    def test_automatic_capture_and_idempotent_import(self):
        migrate_suite(self.draft)
        info = self.explore()
        self.assertTrue(info["saved"], info)
        self.assertEqual(info["replay_status"], "pending")
        self.assertEqual(info["review_status"], "pending")
        data = json.loads(Path(info["path"]).read_text())
        self.assertEqual(data["steps"][0], sample()["steps"][0])
        self.assertEqual(next(s for s in data["steps"] if s["tool"] == "tap")["args"], {"target": {"text": "详情"}})
        self.assertNotIn('"ref"', json.dumps(data))
        self.assertNotIn("错误文案", str(data["steps"]))
        self.assertEqual(self.service.import_exploration(info["source_run_id"])["operation"], "existing")
        self.assertFalse(self.flows.exists())

    def test_rebuild_versions_a_changed_path_without_rewriting_history(self):
        first = self.explore()
        path = Path(first["path"])
        data = json.loads(path.read_text())
        data["steps"][1]["timeout"] = 19
        write(path, data)
        old = path.read_bytes()
        run_id = first["source_run_id"]
        self.assertEqual(self.service.import_exploration(run_id)["version"], 1)
        rebuilt = self.service.agent_cases("rebuild", run_id=run_id)
        self.assertEqual(rebuilt["version"], 2)
        self.assertEqual(rebuilt["replay_status"], "pending")
        self.assertEqual(self.service.agent_cases("rebuild", run_id=run_id)["operation"], "existing")
        self.assertEqual(len(self.store.list(SUITE)), 2)
        self.assertEqual(path.read_bytes(), old)
        self.assertFalse(self.flows.exists())

    def test_promotion_requires_independent_pass_and_approval_and_preserves_others(self):
        info = self.explore()
        target = self.flows / SUITE
        target.mkdir(parents=True)
        write(target / "original.json", sample())
        write(target / "other.json", dict(sample(), id="other"))
        write(target / ".suite-order", ["other.json", "original.json"])
        other = (target / "other.json").read_bytes()
        kwargs = dict(**SCOPE, revision=info["revision"])
        self.assertTrue(self.service.agent_cases("promote", dry_run=True, **kwargs)["overwrite_required"])
        self.service.agent_cases("approved", **kwargs)
        with self.assertRaises(ValueError):
            self.service.agent_cases("promote", overwrite=True, **kwargs)
        replay = self.service.agent_cases("replay", **SCOPE)
        self.assertEqual(replay["independent_replay"], "passed")
        self.assertFalse(replay["run"]["handoff_id"])
        with self.assertRaises(ValueError):
            self.service.agent_cases("promote", **kwargs)
        result = self.service.agent_cases("promote", overwrite=True, **kwargs)
        self.assertTrue(result["promoted"])
        self.assertEqual((target / "other.json").read_bytes(), other)
        self.assertEqual(json.loads((Path(result["backup"]) / "original.json").read_text()), sample())
        self.assertEqual([c.id for c in CaseCatalog(self.flows).list_cases(SUITE)], ["other", "entry"])
        self.assertNotIn("agent_metadata", json.loads((target / "original.json").read_text()))

    def test_edits_invalidate_both_statuses(self):
        info = self.explore()
        self.service.agent_cases("approved", **SCOPE, revision=info["revision"])
        self.service.agent_cases("replay", **SCOPE)
        path, data = self.store.get(SUITE, "entry", 1)
        data["title"] += "改"
        write(path, data)
        item = self.store.list(SUITE)[0]
        self.assertEqual((item["review_status"], item["replay_status"]), ("pending", "pending"))
        with self.assertRaises(ValueError):
            self.service.agent_cases("promote", **SCOPE, revision=info["revision"])

    def test_takeover_during_replay_is_not_independent_pass(self):
        self.explore()
        path, data = self.store.get(SUITE, "entry", 1)
        data["steps"][1].update(expect_text=["找不到"], timeout=.01)
        write(path, data)
        outcome = self.service.agent_cases("replay", **SCOPE)
        self.assertEqual(outcome["run"]["result"], "PASS")
        self.assertEqual(outcome["independent_replay"], "failed")
        self.assertEqual(self.store.list(SUITE)[0]["replay_status"], "failed")
        self.assertEqual(len(self.store.list(SUITE)), 2)

    def test_no_replay_or_publish_on_missing_evidence(self):
        data = TestCase.from_mapping(sample())
        for rows in ([], [{"source": "reported", "status": "completed", "tool": "tap"}]):
            with self.assertRaises((ValueError, KeyError)):
                build_exploration(data, {"current_step": "missing"}, rows, DETAIL)
        self.assertEqual(self.store.list(SUITE), [])
        self.assertFalse(self.flows.exists())

    def test_mcp_list_does_not_operate_device_and_rejects_escape(self):
        dispatch = runpy.run_path(str(Path(__file__).resolve().parents[2] / "test_orchestrator_mcp.py"))["dispatch"]
        self.seed()
        result = dispatch(self.service, "agent_cases", {"action": "list", "suite": SUITE})
        self.assertEqual(result["count"], 1)
        with self.assertRaises(ValueError):
            self.store.list("../flows")
        with self.assertRaises(ValueError):
            self.service.agent_cases("replay", suite=SUITE, case_id="entry", version=2)
        self.assertFalse(self.device.calls)


    def test_screen_guard_stops_before_tap(self):
        from runner.engine import TestRun
        data = sample()
        data["steps"][1:] = [{"id": "go", "tool": "tap", "args": {"target": {"x": 20, "y": 73}},
                             "screen_size": "390x844"}]
        test = TestRun(TestCase.from_mapping(data), self.root, self.root, self.device)
        state = test.run(manage_daemon=False)
        self.assertEqual(state.status, "handoff_required")
        self.assertNotIn("tap", self.device.calls)

    def test_missing_goals_block_capture_even_when_final_page_matches(self):
        data = sample()
        data["goals"] = [{"id": "g1", "via": "详情", "header": "详情"},
                         {"id": "g2", "header": "详情", "button": "拍照提交"}]
        write(self.draft / "entry.json", data)
        result = self.service.run_case("entry", source="candidate", suite=SUITE)
        self.assertEqual(result["run"]["result"], "UNKNOWN")
        self.assertEqual([g["result"] for g in result["run"]["goal_results"]], ["PASS", "UNKNOWN"])
        self.assertIsNone(result["agent_case"])
        self.assertFalse(self.store.list(SUITE))
        self.assertFalse(self.service.ownership.read())

    def test_goal_evidence_allows_reverse_order_and_rejects_entry_only(self):
        from runner.goal_evidence import evaluate, incomplete, trace_observations, finish_expectation
        course = ('e1 header "课程"\ne2 button "练 · 巩固练习 必做"\ne3 button "自我巩固 +24 去提交"\n'
                  'e4 button "拓 · 进阶挑战"\ne5 button "专属探索 +24 去挑战"')
        required = 'e1 header "第5讲 巩固练习"\ne2 header "提交注意事项"\ne3 button "拍照提交 +33"'
        optional = 'e1 header "第5讲 专属探索"\ne2 button "播放视频讲解"'
        goals = [{"id": "G1", "header": "课程", "group": ["练·巩固练习 必做", "自我巩固"]},
                 {"id": "G2", "header": "课程", "group": ["拓·进阶挑战", "专属探索"]},
                 {"id": "G3", "via": "自我巩固", "from_goal": "G1", "header": "巩固练习",
                  "button": "拍照提交", "can_finish": True},
                 {"id": "G4", "via": "专属探索", "from_goal": "G2", "header": "专属探索",
                  "expect_text": ["播放视频讲解"]}]
        events = [("1", "look", {}, course), ("2", "tap", {"target": {"ref": "e5"}}, ""),
                  ("3", "look", {}, optional), ("4", "back", {}, course),
                  ("5", "tap", {"target": {"text": "自我巩固"}}, ""), ("6", "look", {}, required)]
        self.assertEqual(incomplete(evaluate(goals, events[:1])), ["G3", "G4"])
        self.assertEqual(incomplete(evaluate(goals, events)), [])
        self.assertEqual(finish_expectation(goals, required), ["巩固练习", "拍照提交"])
        goals[-1]["same_prefix_as"] = "G3"
        self.assertEqual(incomplete(evaluate(goals, events)), [])
        events[-1] = ("6", "look", {}, required.replace("第5讲", "第3讲"))
        self.assertEqual(incomplete(evaluate(goals, events)), ["G4"])
        events[-1] = ("6", "look", {}, required.split("e3")[0])
        self.assertEqual(incomplete(evaluate(goals, events)), ["G3"])
        events[1] = ("2", "open_url", {}, "")
        self.assertEqual(incomplete(evaluate(goals, events)), ["G3", "G4"])
        foreign = [{"run_id": "other", "handoff_id": "same", "source": "codex",
                    "status": "completed", "text": required, "tool": "look", "arguments": {}, "sequence": 6}]
        self.assertEqual(list(trace_observations(foreign, "local", "same")), [])

    def test_bad_report_cannot_create_version(self):
        info = self.explore()
        run_id = info["source_run_id"]
        trace = self.service.reports_root / run_id / "agent-trace.jsonl"
        rows = [json.loads(line) for line in trace.read_text().splitlines()]
        for row in rows:
            row["run_id"] = "other"
        trace.write_text("".join(json.dumps(r) + "\n" for r in rows))
        self.assertFalse(self.service.import_exploration(run_id)["saved"])
        self.assertEqual(self.store.list(SUITE)[0]["success_count"], 1)
