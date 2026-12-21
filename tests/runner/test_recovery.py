import json
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from device.contract import Element
from device.registry import Registry
from platforms.ios.bindings import POLICY
from runner.engine import Attempt
from runner.__main__ import execute
from runner.recovery import Session
from runner.schema import load
from runner.traces import Trace
from tests.runner.test_runner import Journey, ROOT


class Planner:
    def __init__(self):
        self.contexts = []

    def choose(self, context, timeout):
        self.contexts.append(context)
        return context["actions"][0], 42


class Drift(Journey):
    """A changed dialog label, or an unrelated dismissible overlay."""
    def __init__(self, *, notice=False, renamed=False):
        super().__init__()
        self.notice, self.renamed = notice, renamed

    def observe(self):
        snap = super().observe()
        if self.notice and self.page == "home":
            return replace(snap, elements=(Element(snap.snapshot_id, "close", "notice:close", True),))
        if self.renamed and self.page == "dialog":
            return replace(snap, elements=tuple(replace(e, role="web:dialog_consult")
                                               if e.role == "web:dialog_service" else e
                                               for e in snap.elements))
        return snap

    def tap(self, target):
        if target.role == "notice:close":
            self.notice = False
            return self._send(target, "home")
        if target.role == "web:dialog_consult":
            return self._send(target, "service")
        return super().tap(target)


class RecoveryTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        flows = load(ROOT, "ios", {"ios": POLICY})
        self.plan = [flows[k] for k in ("ios-startup", "open-orders", "science-diagnosis-service")]
        self.events = []
        self.planner = Planner()
        sleep = patch("runner.engine.time.sleep")
        sleep.start()
        self.addCleanup(sleep.stop)
        # This suite checks the lease and replay protocol, not PNG encoding.
        encoder = patch("runner.recovery.frame", return_value=(b"", (0, 0)))
        encoder.start()
        self.addCleanup(encoder.stop)

    def log(self, kind, **kw):
        self.events.append(dict(kind=kind, **kw))

    def journey(self, device, replay=None, **options):
        trace = Trace(self.base, self.plan, device.context, replay, self.log)
        session = Session(trace, self.planner, **options)
        for flow in self.plan:
            status = Attempt(flow, device, device.context, "run", None, self.log, session=session).run()
            if status != "PASS":
                return status
        trace.finish(True)
        return status

    def test_consecutive_nodes_and_cross_case_memory(self):
        self.assertEqual(self.journey(Journey(), explore=["open-orders:orders",
                         "science-diagnosis-service:dialog", "science-diagnosis-service:service"]), "PASS")
        history = self.planner.contexts
        self.assertEqual(len(history), 3)
        self.assertEqual(history[1]["session"][0]["case"], "open-orders")
        self.assertIn("dialog", history[2]["confirmed"])
        self.assertEqual(len(history[2]["case"]["checkpoints"]), 5)
        # M3.1 supplies the current course on non-private pages, not in cross-case memory.
        self.assertIn("寒假", history[2]["business"]["original_object"]["title"])
        self.assertNotEqual("A", history[2]["business"]["original_object"]["class_code"])
        self.assertNotIn("寒假", json.dumps([h["session"] for h in history], ensure_ascii=False))
        self.assertEqual([e["actions"] for e in self.events if e["kind"] == "resume"], [1, 2])
        self.assertEqual(sum(e["kind"] == "assertion" for e in self.events), 12)

    def test_terminal_reuses_session_and_isolates_attempts(self):
        device = Drift(notice=True, renamed=True)
        registry = Registry()
        registry.register("ios", lambda: device)
        args = SimpleNamespace(reports=self.base, platform="ios", device="phone", build="1",
                               interactive=True)
        with patch("builtins.input", side_effect=["2", "3", "0"]), patch("builtins.print"), \
                patch("runner.model.Planner", return_value=self.planner) as init:
            self.assertEqual(execute(self.plan, registry, POLICY[0], args), 0)
            init.assert_called_once()
        rows = [json.loads(s) for s in next(self.base.glob("ios/*/events.jsonl")).read_text().splitlines()]
        self.assertEqual(len({r["attempt"] for r in rows if r["kind"] == "start"}), 4)
        self.assertEqual(self.planner.contexts[-1]["session"][0]["case"], "ios-startup")
        self.assertFalse(device.online)

    def test_post_action_loss_can_repair_two_steps_without_exploration_flag(self):
        class Lost(Journey):
            def tap(self, target):
                if target.role == "web:dialog_service" and target.role not in self.commands:
                    return self._send(target, "detail")
                return super().tap(target)

        device = Lost()
        self.assertEqual(self.journey(device), "PASS")
        self.assertEqual([e["actions"] for e in self.events if e["kind"] == "resume"], [2])
        self.assertEqual(device.commands.count("visual:back"), 1)
        token = self.events[-1]["digest"]
        with patch("runner.traces.os.getpid", return_value=-1):
            self.assertEqual(self.journey(Lost(), token), "PASS")
        self.assertEqual(len(self.planner.contexts), 2)

    def test_repaired_selectors_and_overlay_replay_without_model(self):
        device = Drift(notice=True, renamed=True)
        self.assertEqual(self.journey(device), "PASS")
        token = self.events[-1]["digest"]
        self.assertFalse((self.base / "verified").exists())
        self.assertEqual(self.journey(Drift(notice=True, renamed=True), token), "BLOCKED")
        with patch("runner.traces.os.getpid", return_value=-1):
            replay = Drift(notice=True, renamed=True)
            self.assertEqual(self.journey(replay, token), "PASS")
            self.assertEqual(self.events[-1]["state"], "promoted")
            self.assertEqual(device.commands, replay.commands)
            self.assertEqual(self.journey(Drift(notice=True), "verified"), "BLOCKED")
            path = self.base / "candidates" / (token + ".json")
            path.write_text(path.read_text().replace('"platform":"ios"', '"platform":"android"'))
            untouched = Journey()
            self.assertEqual(self.journey(untouched, token), "BLOCKED")
            self.assertFalse(untouched.commands)
        self.assertEqual(len(self.planner.contexts), 2)

    def test_late_reply_and_external_app_never_click(self):
        released = Event()
        self.addCleanup(released.set)
        device = Drift(notice=True)
        with patch.object(self.planner, "choose", side_effect=lambda *_: (released.wait(), 0)):
            self.assertEqual(self.journey(device, request_seconds=.01), "BLOCKED")
        released.set()
        device.foreground = "outside"
        self.assertEqual(self.journey(device), "BLOCKED")
        self.assertFalse(device.commands)

    def test_unknown_and_business_failure_not_promoted(self):
        device = Journey()
        device.known = False
        self.assertEqual(self.journey(device), "BLOCKED")
        self.assertEqual(len(device.commands), 1)
        self.assertEqual(self.journey(Journey(wrong=True)), "FAIL")
        self.assertFalse(self.planner.contexts)
        self.assertFalse((self.base / "candidates").exists())

    def test_disconnect_after_click_reobserves_and_does_not_resend(self):
        class Offline(Journey):
            def tap(self, target):
                result = super().tap(target)
                if target.role == "web:dialog_service":
                    self.online = False
                return result

        device = Offline()
        self.assertEqual(self.journey(device), "PASS")
        self.assertEqual(device.commands.count("web:dialog_service"), 1)
        self.assertEqual(device.context.session_epoch, 2)
        self.assertFalse(self.planner.contexts)

    def test_service_loading_is_not_a_second_navigation_or_final_evidence(self):
        class Loading(Journey):
            reads = 0

            def observe(self):
                snap = super().observe()
                if self.page == "service":
                    self.reads += 1
                    if self.reads < 7:
                        return replace(snap, page="unknown" if self.reads < 3 else "service",
                                       evidence=frozenset({"service_title"}), elements=())
                return snap

        d = Loading()
        self.assertEqual(self.journey(d, explore=["science-diagnosis-service:service"]), "PASS")
        self.assertEqual(d.commands.count("web:dialog_service"), 1)
        self.assertEqual(len(self.planner.contexts), 1)
        saved = json.loads(next(self.base.glob("candidates/*.json")).read_text())
        after = next(r["after"] for r in saved["rows"] if r.get("intent") == "enter_customer_service")
        self.assertIn("service_input", after[1])

    def test_no_progress_and_real_wrong_class_do_not_release(self):
        class Stuck(Drift):
            def tap(self, target):
                return self._send(target, self.page)

        d = Stuck(notice=True)
        self.assertEqual(self.journey(d, max_actions=2), "BLOCKED")
        self.assertEqual(d.commands, ["notice:close"] * 2)
        self.assertFalse(any(e["kind"] == "resume" for e in self.events))

    def test_service_title_alone_cannot_pass_or_trigger_a_back(self):
        class TitleOnly(Journey):
            def observe(self):
                snap = super().observe()
                if self.page == "service":
                    return replace(snap, evidence=frozenset({"service_title"}))
                return snap

        device = TitleOnly()
        self.assertEqual(self.journey(device), "BLOCKED")
        self.assertEqual(device.commands[-1], "web:dialog_service")
        self.assertFalse(self.planner.contexts)
