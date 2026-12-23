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
        assert "actions" not in context and "controls" not in context
        # Emulate the model using the raw fallback tree, never a ranked list.
        for e in context["business"].get("elements",[]):
            if e["kind"] in {"notice:close","orders:all","web:diagnose",
                             "web:dialog_service","web:dialog_consult"}:
                return {"tool":"tap_element","ref":e["ref"]},42
        return {"tool":"stop"},42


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
        self.assertEqual(sum(e["kind"] == "assertion" for e in self.events), 10)

    def test_terminal_reuses_session_and_isolates_attempts(self):
        device = Drift(notice=True, renamed=True)
        registry = Registry()
        registry.register("ios", lambda: device)
        args = SimpleNamespace(reports=self.base, platform="ios", device="phone", build="1",
                               interactive=True)
        with patch("builtins.input", side_effect=["1", "1", "0"]), patch("builtins.print"), \
                patch("runner.model.Planner", return_value=self.planner) as init:
            self.assertEqual(execute(self.plan, registry, POLICY[0], args), 0)
            init.assert_called_once()
        rows = [json.loads(s) for s in next(self.base.glob("ios/*/events.jsonl")).read_text().splitlines()]
        self.assertEqual(len({r["attempt"] for r in rows if r["kind"] == "start"}), 1)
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
        self.assertEqual(self.planner.contexts[-1]["business"]["verification"]["state"], "missing")

    def test_orders_visual_swipe_and_tap_relocate_in_new_process(self):
        from io import BytesIO
        from PIL import Image
        from runner.privacy import frame

        class Orders(Journey):
            def __init__(self, offset):
                super().__init__()
                self.offset, self.visible = offset, False

            def observe(self):
                snap = super().observe()
                if self.page == "mine":
                    elements = tuple(replace(e,label="我的订单",rect=(self.offset,380,90,84))
                                     if e.role=="orders:all" else e for e in snap.elements
                                     if self.visible or e.role!="orders:all")
                    return replace(snap,elements=elements)
                return snap

            def screenshot(self,snap):
                buf = BytesIO()
                Image.new("RGB",(1170,2532),"white" if self.visible else "gray").save(buf,"PNG")
                return buf.getvalue()

            def gesture(self, cmd):
                if cmd.tool == "swipe":
                    self.visible = True
                    return self._send(replace(self.observe().elements[0],snapshot_id=cmd.snapshot_id),"mine")
                assert self.visible and self.offset < cmd.points[0] < self.offset+90
                assert 380 < cmd.points[1] < 464
                return self._send(Element(cmd.snapshot_id,"orders","orders:all",True),"orders")

        self.plan = self.plan[:2]
        requests = iter([{"tool":"swipe","points":[500,820,500,340]},
                         {"tool":"tap","points":[500,500]}])

        def choose(context, timeout):
            self.assertNotIn("actions",context)
            self.assertNotIn("controls",context)
            self.assertNotIn("elements",context["business"])
            self.assertTrue(context["image"])
            if context["recent"]:
                self.assertTrue(context["recent"][-1]["changed"])
            return next(requests),1

        with patch("runner.recovery.frame",frame), patch.object(self.planner,"choose",side_effect=choose):
            self.assertEqual(self.journey(Orders(150),explore=["open-orders:orders"]),"PASS")
            token = self.events[-1]["digest"]
            with patch("runner.traces.os.getpid",return_value=-1):
                self.assertEqual(self.journey(Orders(230),token),"PASS")

    def test_address_page_requests_full_screenshot_and_context(self):
        calls = []
        class Address(Journey):
            def observe(self):
                snap = super().observe()
                return replace(snap, page="address_form", elements=(
                    Element(snap.snapshot_id,"field","input",True,"测试收货人","input"),))

            def screenshot(self,snap):
                calls.append(snap.page)
                return super().screenshot(snap)

        self.assertIn(self.journey(Address()), {"PASS", "BLOCKED"})
        contexts = self.planner.contexts
        context = next(item for item in contexts if not item.get("masked"))
        self.assertIn("测试收货人",json.dumps(context,ensure_ascii=False))
        self.assertTrue(calls)

    def test_screenshot_failure_falls_back_to_current_controls(self):
        from device.contract import AdapterError, ErrorCode
        device = Drift(notice=True)
        with patch.object(device,"screenshot",side_effect=AdapterError(ErrorCode.TIMEOUT)):
            self.assertEqual(self.journey(device),"PASS")
        context = self.planner.contexts[0]
        self.assertNotIn("image",context)
        self.assertIn("elements",context["business"])
        self.assertNotIn("actions",context)

    def test_hw04_recheck_before_binding_requires_origin_and_matching_lesson(self):
        flow = load(ROOT,"ios",{"ios":POLICY})["hw-04"]
        d = Journey()
        a = Attempt(flow,d,d.context,"run",None,self.log)
        a.snap = replace(d.observe(),page="lessons",evidence=frozenset({
            "homework_course:一年级寒假C+", 'work:[0,"巩固练习","温故知新","去提交","第一讲"]',
            'work_identity:[0,"C","L1"]'}))
        a.begin_node(next(n for n in flow.nodes if n["id"]=="required_task"))
        a.sent = True
        b = a.business
        b.exercise,b.lesson = "温故知新","第一讲"
        b.source_ids = ("C","L1")
        a.snap = replace(a.snap,page="practice",elements=(
            Element(a.snap.snapshot_id,"capture","web:capture",True),),
            evidence=frozenset({"pending:温故知新"}))
        self.assertEqual(a.assess(a.snap)["state"],"missing")
        a.snap = replace(a.snap,evidence=a.snap.evidence | {'assignment:["C","L2"]'})
        self.assertEqual(a.assess(a.snap)["state"],"mismatch")
        self.assertIsNone(b.bound)
        self.assertFalse(a.failed)
        a.snap = replace(a.snap,evidence=frozenset({"pending:温故知新",'assignment:["C","L1"]'}))
        self.assertTrue(a.ready(a.snap))
        b.source_ids = (None,None)
        self.assertFalse(a.ready(a.snap))
        b.source_clicked = True
        self.assertTrue(a.ready(a.snap))

    def test_visually_open_orders_without_any_registered_control(self):
        from io import BytesIO
        from PIL import Image
        from policy.ledger import Ledger
        from runner.privacy import frame

        class NoOrdersRef(Journey):
            def observe(self):
                snap = super().observe()
                if self.page == "mine":
                    return replace(snap,elements=tuple(e for e in snap.elements if e.role!="orders:all"))
                return snap

            def gesture(self, cmd):
                self.point = cmd.points
                return self._send(Element(cmd.snapshot_id,"","orders",True),"orders")

        d = NoOrdersRef()
        flow = self.plan[1]
        image = BytesIO()
        Image.new("RGB",(1170,2532),"white").save(image,"PNG")
        ledger = Ledger(self.base/"orders.sqlite")
        self.addCleanup(ledger.close)
        trace = Trace(self.base,[flow],d.context,None,self.log)
        session = Session(trace,self.planner)
        with patch("runner.recovery.frame",frame), patch.object(d,"screenshot",return_value=image.getvalue()), \
                patch.object(self.planner,"choose",return_value=({"tool":"tap","points":[500,500]},1)):
            self.assertEqual(Attempt(flow,d,d.context,"run",ledger,self.log,session=session).run(),"PASS")
        self.assertEqual(d.point,(195,422))
        self.assertFalse(trace.safe,"无可信锚点的点击不能盲目晋级")
