from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from device.contract import AdapterError, Binding, Capability, Element, ErrorCode, WriteGrant
from device.queue import NavigationQueue, Owner
from tests.contract.fake import FakeDevice
from platforms.ios.bindings import POLICY
from policy.ledger import Ledger
from runner.schema import Invalid, load
from runner.__main__ import execute
from runner.engine import Attempt
from device.registry import Registry
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parents[2] / "学什么测试用例仓库"


class Journey(FakeDevice):
    """Device with same-name buttons, delayed service DOM and a wrong-class variant."""
    def __init__(self, wrong=False):
        super().__init__()
        self.context = replace(self.context, app_id=POLICY[0], capabilities=frozenset(Capability))
        self.foreground = POLICY[0]
        self.page = "home"
        self.wrong, self.returned = wrong, False

    def observe(self):
        page = self.page
        self.page = "service"  # base fake provides the device envelope
        snap = super().observe()
        self.page = page
        roles, facts = {
            "home": (["tab:我的", "subject:美育"], ["grade:三年级"]),
            "mine": (["tab:选课", "orders:all"], ["my_orders"]),
            "orders": (["返回"], ["orders_empty"]),
            "list": (["web:candidate_0", "web:back"], []),
            "detail": (["web:back", "web:diagnose", "footer_service"], []),
            "dialog": (["web:dialog_service", "footer_service"], []),
            "service": (["visual:back"], ["service_title", "service_input"]),
        }[page]
        return replace(snap, page="detail" if page == "dialog" else page, evidence=frozenset(facts),
                       elements=tuple(Element(snap.snapshot_id, str(i), role, True)
                                      for i, role in enumerate(roles)))

    def observe_webview(self, snapshot, timeout_ms):
        if self.page == "service":
            raise AdapterError(ErrorCode.TIMEOUT)
        if self.page == "list":
            facts = {'card:[0,"寒假C+",null,0]', "cards:1", "mode:线下面授"}
        else:
            code = "B" if self.returned and self.wrong else "A"
            facts = {f'class:["【线下】三年级寒假C+","{code}"]'}
            if self.page == "detail":
                facts.add("dialog_absent")
        return replace(snapshot, evidence=frozenset(facts | {"dom:" + snapshot.page}))

    def tap(self, target):
        return self._send(target, {"tab:我的": "mine", "tab:选课": "home", "orders:all": "orders",
                                   "subject:美育": "list", "web:candidate_0": "detail",
                                   "web:diagnose": "dialog", "web:dialog_service": "service"}[target.role])

    def back(self, target, expected_page):
        if self.page == "service":
            self.returned = True
        return self._send(target, {"orders": "mine", "service": "detail", "detail": "list",
                                   "list": "home"}[self.page])


class FlakyJourney(Journey):
    """Lose the WDA line once before a read or before an action is sent."""
    def __init__(self, *, fail_observe=False, fail_tap=False):
        super().__init__()
        self.fail_observe = fail_observe
        self.fail_tap = fail_tap

    def observe(self):
        if self.fail_observe:
            self.fail_observe = False
            self.online = False
            raise AdapterError(ErrorCode.OFFLINE, "transient WDA disconnect")
        return super().observe()

    def tap(self, target):
        if self.fail_tap:
            self.fail_tap = False
            self.online = False
            raise AdapterError(ErrorCode.OFFLINE, "transient WDA disconnect")
        return super().tap(target)


class RunnerTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.flows = load(ROOT, "ios", {"ios": POLICY})
        self.ledger = Ledger(self.base / "test.db")
        self.addCleanup(self.ledger.close)

    def run_plan(self, device):
        args = SimpleNamespace(reports=self.base, platform="ios", device="phone", build="1")
        registry = Registry()
        registry.register("ios", lambda: device)
        with patch("runner.engine.time.sleep"), patch("builtins.print"):
            plan = [self.flows[k] for k in ("ios-startup", "open-orders", "science-diagnosis-service")]
            code = execute(plan, registry, POLICY[0], args)
        lines = next(self.base.glob("ios/*/events.jsonl")).read_text().splitlines()
        return code, [json.loads(line) for line in lines]

    def test_empty_orders_and_service_timeout_can_return(self):
        device = Journey()
        code, events = self.run_plan(device)
        self.assertEqual(code, 0)
        self.assertTrue(any(row.get("result") == "empty" for row in events))
        self.assertTrue(any(row.get("service_dom") == "blocked" for row in events))
        self.assertEqual(device.commands[-3:], ["visual:back", "web:back", "web:back"])
        self.assertEqual(device.page, "home")
        self.assertFalse(device.online)

    def test_script_observation_reconnects_before_agent_recovery(self):
        device = FlakyJourney(fail_observe=True)
        flow = self.flows["open-orders"]
        events = []
        def record(kind, **details):
            events.append({"kind": kind, **details})
        attempt = Attempt(flow, device, device.context, "run", self.ledger,
                          record, root=ROOT)
        ticket, snap = attempt.observe()
        self.assertEqual(snap.page, "home")
        self.assertEqual(ticket.context.session_epoch, 2)
        self.assertTrue(any(row["kind"] == "device_reconnected" and
                            row["phase"] == "observe" for row in events))

    def test_script_action_reconnects_only_before_a_sent_receipt(self):
        device = FlakyJourney(fail_tap=True)
        flow = self.flows["open-orders"]
        events = []
        def record(kind, **details):
            events.append({"kind": kind, **details})
        attempt = Attempt(flow, device, device.context, "run", self.ledger,
                          record, root=ROOT)
        attempt.observe()
        attempt.send("open_profile", "mine")
        self.assertEqual(device.commands, ["tab:我的"])
        self.assertEqual(device.context.session_epoch, 2)
        self.assertTrue(any(row["kind"] == "device_reconnected" and
                            row["phase"] == "send" for row in events))

    def test_wrong_class_fails_after_action_and_preserves_scene(self):
        device = Journey(wrong=True)
        code, events = self.run_plan(device)
        self.assertEqual(code, 1)
        point = next(e for e in events if e["kind"] == "checkpoint")
        self.assertEqual((point["node"], point["sent"]), ("returned", True))
        self.assertEqual(device.commands[-1], "visual:back")
        self.assertEqual(device.page, "detail")

    def test_wrong_page_same_label_is_not_clicked(self):
        device = Journey()
        device.page = "detail"
        binding = Binding("ios", POLICY[0], "1", "service", "web:back", Capability.BACK, "detail")
        queue = NavigationQueue(device, device.context, "run", "1", {"return": binding})
        with self.assertRaises(AdapterError) as error:
            queue.execute(queue.observe(Owner.SCRIPT)[0], "returned", "return")
        self.assertEqual(error.exception.code, ErrorCode.PAGE)
        self.assertFalse(device.commands)

    def test_unresolved_write_is_blocked_in_next_attempt(self):
        device = FakeDevice()
        device.known = False
        binding = Binding("ios", "test.app", "1", "detail", "diagnose", Capability.TAP,
                          write=WriteGrant("class-1", 1, 1))
        for index, code in enumerate([ErrorCode.UNKNOWN, ErrorCode.DENIED]):
            device.page = "detail"
            queue = NavigationQueue(device, device.context, "run", str(index), {"submit": binding},
                                    ledger=self.ledger, case_id="checkout")
            with self.assertRaises(AdapterError) as caught:
                queue.execute(queue.observe(Owner.SCRIPT)[0], "payment", "submit")
            self.assertEqual(caught.exception.code, code)
        self.assertEqual(device.commands, ["diagnose"])

    def test_broken_flow_and_unsafe_binding_rejected_offline(self):
        import shutil
        for folder in ("flows", "bindings"):
            shutil.copytree(ROOT / folder, self.base / folder)
        for name in ("suites.yaml", "migration.yaml"):
            shutil.copy(ROOT / name, self.base)
        shutil.copy(ROOT / "README.md", self.base)
        (self.base / "cases").mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / "cases" / "ios-login.mjs", self.base / "cases")
        for source in (ROOT / "requirements").glob("*/test-plan.md"):
            target = self.base / source.relative_to(ROOT)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(source,target)
        load(self.base, "ios", {"ios": POLICY})
        migration = self.base / "migration.yaml"
        original_migration = migration.read_text()
        for old, new in [
                ("- {id: ios-startup", "- {id: missing-startup"),
                ("target: \"flows/{suite}/{id}.yaml\"", "target: \"legacy/{suite}/{id}.yaml\""),
                ("platform_defaults: {ios: pending_migration, android: pending_review}",
                 "platform_defaults: {ios: pending_migration}")]:
            migration.write_text(original_migration.replace(old, new, 1))
            with self.subTest(new=new), self.assertRaises(Invalid):
                load(self.base, "ios", {"ios": POLICY})
        migration.write_text(original_migration)
        service = next(self.base.glob("flows/*/science-diagnosis-service.yaml"))
        bindings = self.base / "bindings/ios/navigation.yaml"
        for path, old, new in [
                (service, "require: dialog", "require: returned"),
                (service, "class_code", "undefined"),
                (service, "same_course_and_class_as_original", "service_ready"),
                (service, "max_pages_per_mode: 6", "max_pages_per_mode: 0"),
                (service, "send_message", "navigate"),
                (bindings, "web:dialog_service", "footer_service"),
                (bindings, "page: service", "page: detail")]:
            text = path.read_text()
            path.write_text(text.replace(old, new))
            with self.subTest(new=new), self.assertRaises(Invalid):
                load(self.base, "ios", {"ios": POLICY})
            path.write_text(text)
