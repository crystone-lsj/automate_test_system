from dataclasses import replace
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from device.contract import (ActionReceipt, AdapterError, Capability, DeviceContext,
                             Element, ErrorCode, Gesture, Snapshot)
from device.queue import Checkpoint, NavigationQueue, Owner
from runner.startup_recovery import recover_startup_step


class DirectDevice:
    def __init__(self):
        self.context = DeviceContext("ios", "phone", "test.app", "1", 1,
                                     frozenset(Capability))
        self.page = "login"
        self.sent = []
        self.sequence = 0

    def observe_agent(self):
        self.sequence += 1
        return Snapshot(self.context, str(self.sequence), self.context.app_id, self.page,
                        frozenset({"login_required"}),
                        (Element(str(self.sequence), "0", "login:field", True,
                                  "账号", "textField", (10, 10, 100, 40)),),
                        (390, 844), "portrait", 3, 0)

    observe = observe_agent

    def gesture(self, command: Gesture):
        self.sent.append(command)
        return ActionReceipt(str(len(self.sent)), True, True, command.snapshot_id, None, 1)

    def tap(self, element):
        self.sent.append(element)
        return ActionReceipt(str(len(self.sent)), True, True, element.snapshot_id, None, 1)

    def screenshot(self, snapshot):
        return b"image"


class AgentTakeoverTest(unittest.TestCase):
    def test_queue_sends_unbound_agent_gesture_directly(self):
        device = DirectDevice()
        context = device.context
        queue = NavigationQueue(device, context, "run", "attempt", {})
        queue.takeover(Checkpoint("node", "next", False, lambda _: False), ErrorCode.MISSING)
        ticket, _ = queue.observe(Owner.AGENT)
        queue.agent_gesture(ticket, Gesture(ticket.snapshot_id, "input", (10, 10), "anything"))
        self.assertEqual(device.sent[0].text, "anything")

    def test_startup_invalid_coordinates_are_feedback_and_retried(self):
        device = DirectDevice()
        responses = iter([
            ({"tool": "tap", "points": [1200, 100]}, 1),
            ({"tool": "verify_goal"}, 1),
        ])
        events = []
        with patch("runner.startup_recovery.Planner") as planner_type:
            planner_type.return_value.choose.side_effect = lambda *_: next(responses)
            self.assertTrue(recover_startup_step(
                device, {}, [], {"id": "login", "kind": "password_login_if_present"},
                SimpleNamespace(code=ErrorCode.STALE),
                lambda kind, **details: events.append((kind, details)),
                deadline=2, max_actions=2))
        self.assertFalse(device.sent)
        self.assertTrue(any(kind == "startup_agent_invalid_action" for kind, _ in events))

    def test_startup_model_error_is_feedback_and_does_not_release_immediately(self):
        device = DirectDevice()
        responses = iter([
            AdapterError(ErrorCode.MISSING, "模型响应异常"),
            ({"tool": "verify_goal"}, 1),
        ])
        events = []
        with patch("runner.startup_recovery.Planner") as planner_type:
            def choose(*_):
                value = next(responses)
                if isinstance(value, Exception):
                    raise value
                return value
            planner_type.return_value.choose.side_effect = choose
            self.assertTrue(recover_startup_step(
                device, {}, [], {"id": "login", "kind": "password_login_if_present"},
                SimpleNamespace(code=ErrorCode.MISSING),
                lambda kind, **details: events.append((kind, details)),
                deadline=2, max_actions=2))
        self.assertTrue(any(kind == "startup_agent_model_error" for kind, _ in events))


if __name__ == "__main__":
    unittest.main()
