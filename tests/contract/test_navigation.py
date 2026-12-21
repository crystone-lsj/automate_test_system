from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor
import unittest

from device.contract import AdapterError, Binding, Capability, ErrorCode, TraceKey
from device.queue import Checkpoint, NavigationQueue, Owner
from device.registry import Registry
from fake import FakeDevice


def service_ready(snap):
    return snap.page == "service" and {"service_title", "input_visible"} <= snap.evidence


def returned(snap):
    return snap.page == "detail" and {"course:art", "class:123", "dialog_absent"} <= snap.evidence


class NavigationTest(unittest.TestCase):
    def setUp(self):
        self.device = FakeDevice()
        bindings = {
            "request": Binding("ios", "test.app", "1", "detail", "diagnose", Capability.TAP),
            "enter": Binding("ios", "test.app", "1", "dialog", "dialog_service", Capability.TAP),
            "return": Binding("ios", "test.app", "1", "service", "back", Capability.BACK, "detail"),
        }
        self.queue = NavigationQueue(self.device, self.device.context, "run", "case", bindings)

    def refused(self, ticket, intent, code):
        count = len(self.device.commands)
        with self.assertRaises(AdapterError) as caught:
            self.queue.execute(ticket, "node", intent)
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(len(self.device.commands), count)

    def test_missing_two_steps_and_late_commands(self):
        script, _ = self.queue.observe(Owner.SCRIPT)
        self.refused(script, "return", ErrorCode.PAGE)
        self.queue.takeover(Checkpoint("returned", "end", False, service_ready), ErrorCode.PAGE)
        self.refused(script, "request", ErrorCode.STALE)
        agent, _ = self.queue.observe(Owner.AGENT)
        self.assertEqual(agent.owner, Owner.AGENT)
        self.refused(agent, "footer_service", ErrorCode.DENIED)
        self.queue.execute(agent, "dialog", "request")
        self.assertIsNone(self.queue.resume_if_ready())
        agent, _ = self.queue.observe(Owner.AGENT)
        self.assertEqual(agent.owner, Owner.AGENT)
        late, _ = self.queue.execute(agent, "service", "enter")
        self.assertEqual(self.queue.resume_if_ready(), "returned")
        self.refused(late, "return", ErrorCode.STALE)
        script, _ = self.queue.observe(Owner.SCRIPT)
        self.assertEqual(script.owner, Owner.SCRIPT)
        _, result = self.queue.execute(script, "returned", "return")
        self.assertTrue(returned(result))
        self.assertEqual(self.device.commands, ["diagnose", "dialog_service", "back"])
        self.assertEqual([e.kind for e in self.queue.events].count("resume"), 1)

    def test_already_arrived_after_timeout_needs_no_click(self):
        self.device.page = "service"
        self.queue.takeover(Checkpoint("service", "returned", True, service_ready), ErrorCode.TIMEOUT)
        self.device.evidence["service"] = frozenset({"service_title"})
        self.assertIsNone(self.queue.resume_if_ready())
        self.device.evidence["service"] |= {"input_visible"}
        self.assertEqual(self.queue.resume_if_ready(), "returned")
        self.assertEqual(self.device.commands, [])

    def test_only_current_owner_can_refresh_and_ready_agent_cannot_leave(self):
        self.device.page = "service"
        self.queue.takeover(Checkpoint("service", "returned", True, service_ready),
                            ErrorCode.ASSERTION)
        for operation in (self.queue.observe, self.queue.reconnect):
            with self.assertRaises(AdapterError) as denied:
                operation(Owner.SCRIPT)
            self.assertEqual(denied.exception.code, ErrorCode.DENIED)
        agent, _ = self.queue.observe(Owner.AGENT)
        self.refused(agent, "return", ErrorCode.DENIED)
        self.assertEqual(self.queue.resume_if_ready(), "returned")
        with self.assertRaises(AdapterError):
            self.queue.observe(Owner.AGENT)

    def test_concurrent_commands_consume_one_snapshot_only_once(self):
        ticket, _ = self.queue.observe(Owner.SCRIPT)
        with ThreadPoolExecutor(max_workers=2) as pool:
            pending = [pool.submit(self.queue.execute, ticket, "dialog", "request")
                       for _ in range(2)]
        errors = [f.exception() for f in pending if f.exception()]
        self.assertEqual([e.code for e in errors], [ErrorCode.STALE])
        self.assertEqual(self.device.commands, ["diagnose"])

    def test_wrong_class_or_overlay_cannot_pass(self):
        self.queue.takeover(Checkpoint("returned", "end", True, returned), ErrorCode.PAGE)
        for evidence in ({"course:art", "class:456", "dialog_absent"},
                         {"course:art", "class:123"}, {"course:other", "class:123", "dialog_absent"}):
            self.device.evidence["detail"] = frozenset(evidence)
            self.assertIsNone(self.queue.resume_if_ready())

    def test_back_only_hid_keyboard(self):
        self.device.page = self.device.return_page = "service"
        ticket, _ = self.queue.observe(Owner.SCRIPT)
        with self.assertRaises(AdapterError) as caught:
            self.queue.execute(ticket, "returned", "return")
        self.assertEqual(caught.exception.code, ErrorCode.PAGE)
        self.assertTrue(self.queue.events[-1].receipt.sent)
        self.assertEqual(self.device.commands, ["back"])

    def test_stale_observation_and_device_disconnect(self):
        first, _ = self.queue.observe(Owner.SCRIPT)
        second, _ = self.queue.observe(Owner.SCRIPT)
        self.refused(first, "request", ErrorCode.STALE)
        self.device.close()
        with self.assertRaises(AdapterError) as caught:
            self.queue.observe(Owner.SCRIPT)
        self.assertEqual(caught.exception.code, ErrorCode.OFFLINE)
        fresh, _ = self.queue.reconnect(Owner.SCRIPT)
        self.refused(second, "request", ErrorCode.STALE)
        self.refused(replace(fresh, context=second.context), "request", ErrorCode.STALE)
        self.refused(replace(fresh, attempt_id="other"), "request", ErrorCode.STALE)
        self.queue.execute(fresh, "dialog", "request")

    def test_external_app_and_ambiguous_target(self):
        self.device.foreground = "external.payment"
        ticket, _ = self.queue.observe(Owner.SCRIPT)
        self.refused(ticket, "request", ErrorCode.DENIED)
        self.device.foreground = "test.app"
        self.device.extra_roles = ("diagnose",)
        ticket, _ = self.queue.observe(Owner.SCRIPT)
        self.refused(ticket, "request", ErrorCode.TARGET)

    def test_unknown_receipt_remains_blocked_after_reconnect(self):
        self.device.known = False
        ticket, _ = self.queue.observe(Owner.SCRIPT)
        with self.assertRaises(AdapterError) as caught:
            self.queue.execute(ticket, "dialog", "request")
        self.assertEqual(caught.exception.code, ErrorCode.UNKNOWN)
        self.device.page = "detail"
        fresh, _ = self.queue.reconnect(Owner.SCRIPT)
        self.refused(fresh, "request", ErrorCode.DENIED)
        self.assertEqual(self.device.commands, ["diagnose"])

    def test_platform_and_binding_isolation(self):
        registry = Registry()
        registry.register("ios", lambda: self.device)
        with self.assertRaises(AdapterError):
            registry.prepare("android", "test.app", "1", frozenset())
        with self.assertRaises(AdapterError):
            registry.prepare("ios", "test.app", "1", frozenset({Capability.DOM}))
        ios = TraceKey("ios", "test.app", "case", "1", "home", "1", "phone")
        index = {ios: "candidate"}
        for mismatch in [dict(platform="android"), dict(binding_revision="2"),
                         dict(rule_revision="2"), dict(layout="tablet")]:
            self.assertNotIn(replace(ios, **mismatch), index)
