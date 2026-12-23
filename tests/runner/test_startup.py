from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from device.contract import AdapterError, DeviceContext, ErrorCode, Capability, Element, Snapshot
from platforms.ios.adapter import IOSAdapter
from platforms.ios.adapter import identify
from platforms.ios.native import actionable
from platforms.ios.bindings import POLICY
from runner.engine import Attempt
from runner.privacy import login_surface, protected
from runner.schema import load
from runner.tools import resolve
from tests.contract.fake import FakeDevice


def control(label, role="button", *, enabled=True, selected=False, rect=(0, 0, 100, 44),
            value="", placeholder="", focused=False, secure=False, raw_enabled=None):
    return SimpleNamespace(label=label, role=role, enabled=enabled, selected=selected, rect=rect,
                           value=value, placeholder=placeholder, focused=focused, secure=secure,
                           raw_enabled=enabled if raw_enabled is None else raw_enabled)


def page(*items, size=(1024, 1366)):
    return SimpleNamespace(items=items, size=size, alert=False, keyboard=False)


class StartupTest(unittest.TestCase):
    def test_secure_native_input_remains_actionable(self):
        element = SimpleNamespace(enabled=True, secure=True, role="secureTextField", center=(0, 0), covered_by=())
        self.assertTrue(actionable(element))

    def test_input_with_edge_overlay_remains_actionable_at_its_focus_point(self):
        # The password field is 30..384 wide; the show-password button covers
        # only its right edge. The field centre is still a valid WDA focus
        # point and must not be filtered out of the login form.
        overlay = SimpleNamespace(rect=(344, 297, 40, 40))
        element = SimpleNamespace(enabled=True, secure=True, role="input",
                                  center=(207, 317), covered_by=(overlay,))
        self.assertTrue(actionable(element))

    def test_input_whose_focus_point_is_covered_is_not_actionable(self):
        overlay = SimpleNamespace(rect=(180, 290, 60, 60))
        element = SimpleNamespace(enabled=True, secure=False, role="input",
                                  center=(207, 317), covered_by=(overlay,))
        self.assertFalse(actionable(element))

    def test_login_page_is_identified_as_native(self):
        screen = page(control("密码登录", "header"),
                      control("", "textField"), control("", "secureTextField"),
                      control("登录", "button"))
        self.assertEqual(identify(screen), "login")

    def test_password_step_inputs_both_native_fields_and_taps_login(self):
        adapter = IOSAdapter("iPad")
        adapter.native = Mock()
        adapter.context = object()
        screen = page(control("", "textField"), control("", "secureTextField"),
                      control("登录", "button"))
        adapter.native.screen.return_value = screen
        adapter.native.session.dismiss_keyboard.return_value = object()
        adapter._password_login_step(screen, {
            "id": "password_login", "kind": "password_login_if_present",
            "input_roles": ["textField", "secureTextField"],
            "submit_labels": ["登录"], "submit_roles": ["button"]
        }, "test-phone", "test-password")
        self.assertEqual(adapter.native.send.call_count, 3)
        self.assertEqual(adapter.native.send.call_args_list[0].args[0], "input")
        self.assertEqual(adapter.native.send.call_args_list[1].args[0], "input")
        self.assertEqual(adapter.native.send.call_args_list[1].args[2], "test-password")
        self.assertEqual(adapter.native.send.call_args_list[2].args[0], "tap")

    def test_agent_can_use_configured_credentials_on_protected_login_surface(self):
        root = Path(__file__).resolve().parents[2] / "学什么测试用例仓库"
        flow = load(root, "ios", {"ios": POLICY})["ios-login"]
        device = FakeDevice()
        device.context = replace(device.context, app_id=POLICY[0],
                                 capabilities=frozenset(Capability))
        attempt = Attempt(flow, device, device.context, "run", None, lambda *a, **k: None)
        attempt.session.set_credentials("test-phone", "test-password")
        attempt.snap = Snapshot(
            device.context, "login-1", POLICY[0], "login",
            frozenset({"native", "login_required"}),
            (Element("login-1", "phone", "login:phone", True, "手机号", "textField", (0, 0, 180, 50)),
             Element("login-1", "password", "login:password", True, "请输入密码", "password", (0, 60, 180, 50))),
            (390, 844), "portrait", 3, 0)
        self.assertTrue(login_surface(attempt.snap))
        self.assertFalse(protected(attempt.snap))
        command = resolve(attempt, {"tool": "input", "points": [100, 100],
                                    "text": "test-password"})
        self.assertEqual(command.tool, "input")

    def test_open_retries_transient_wda_disconnect_before_failing(self):
        adapter = IOSAdapter("iPad")
        adapter.serial = "udid"
        adapter.build = "1"
        context = DeviceContext("ios", "alias", "com.student.learnwhat", "1", 1,
                                frozenset({Capability.UI_TREE}))
        lease = Mock()
        lease.__enter__ = Mock(return_value=lease)
        lease.__exit__ = Mock(return_value=None)
        with patch("platforms.ios.adapter.DeviceLease", return_value=lease), \
             patch.object(adapter, "_connect", side_effect=[AdapterError(ErrorCode.OFFLINE), context]), \
             patch("platforms.ios.adapter.time.sleep"):
            self.assertIs(adapter.open("alias"), context)
        adapter.close()

    def test_case_privacy_step_prefers_button_over_duplicate_text(self):
        adapter = IOSAdapter("iPad")
        adapter.native = Mock()
        adapter.context = object()
        adapter.native.send = Mock()
        screen = page(control("同意并进入", "button"), control("同意并进入", "text"))
        self.assertTrue(adapter._tap_startup_control(screen, {
            "id": "privacy", "kind": "tap_if_present",
            "labels": ["同意并进入"], "roles": ["button", "text"]}))
        adapter.native.send.assert_called_once()

    def test_grade_step_uses_unique_right_hand_arrow(self):
        adapter = IOSAdapter("iPad")
        adapter.native = Mock()
        adapter.context = object()
        adapter.native.send = Mock()
        screen = page(control("设置年级", "text", rect=(100, 80, 120, 44)),
                      control("", "button", rect=(974, 80, 44, 44)))
        self.assertTrue(adapter._dismiss_startup_row_arrow(screen, {
            "id": "grade", "kind": "dismiss_row_arrow_if_present",
            "title": "设置年级", "arrow_role": "button", "arrow_size": [36, 52],
            "right_margin": 4}))
        adapter.native.send.assert_called_once()

    def test_password_step_requires_local_credentials(self):
        adapter = IOSAdapter("iPad")
        adapter.native = Mock()
        adapter.context = object()
        screen = page(control("手机号", "textField"), control("密码", "secureTextField"))
        with self.assertRaises(AdapterError) as caught:
            adapter._password_login_step(screen, {
                "id": "login", "kind": "password_login_if_present",
                "input_roles": ["textField", "secureTextField"],
                "submit_labels": ["登录"]}, None, None)
        self.assertEqual(caught.exception.code, ErrorCode.MISSING)

    def test_password_step_retries_a_refused_native_input_after_reobserve(self):
        adapter = IOSAdapter("iPhone")
        adapter.context = object()
        first = page(control("账号", "input", rect=(10, 100, 300, 48)),
                     control("密码", "input", rect=(10, 180, 300, 48)),
                     control("登录", "button", rect=(10, 260, 300, 48)))
        adapter.native = Mock()
        adapter.native.screen.side_effect = [first] * 12
        adapter.native.send.side_effect = [
            AdapterError(ErrorCode.DENIED, "tapwright_refused:not_actionable"),
            None, None, None,
        ]
        adapter.native.session.dismiss_keyboard.return_value = object()
        self.assertTrue(adapter._password_login_step(first, {
            "id": "password_login", "kind": "password_login_if_present",
            "input_roles": ["input"], "submit_labels": ["登录"],
            "submit_roles": ["button"]}, "test-phone", "test-password"))
        self.assertEqual(adapter.native.send.call_count, 4)

    def test_password_step_waits_for_password_form_after_tab_transition(self):
        adapter = IOSAdapter("iPhone")
        adapter.context = object()
        transitional = page(control("账号", "input", rect=(10, 100, 300, 48)))
        ready = page(control("账号", "input", rect=(10, 100, 300, 48)),
                     control("密码", "input", rect=(10, 180, 300, 48)),
                     control("登录", "button", rect=(10, 260, 300, 48)))
        adapter.native = Mock()
        adapter.native.screen.side_effect = [ready] * 12
        adapter.native.session.dismiss_keyboard.return_value = object()
        self.assertTrue(adapter._password_login_step(transitional, {
            "id": "password_login", "kind": "password_login_if_present",
            "input_roles": ["input"], "submit_labels": ["登录"],
            "submit_roles": ["button"]}, "test-phone", "test-password"))
        self.assertEqual(adapter.native.send.call_count, 3)

    def test_password_step_reobserves_after_account_auto_focus_switch(self):
        before = page(control("", "input", rect=(10, 100, 300, 48)),
                      control("", "input", enabled=False, rect=(10, 180, 300, 48)),
                      control("登录", "button", rect=(10, 260, 300, 48)))
        after = page(control("", "input", rect=(10, 100, 300, 48)),
                     control("", "input", rect=(10, 180, 300, 48)),
                     control("登录", "button", rect=(10, 260, 300, 48)))
        adapter = IOSAdapter("iPhone")
        adapter.context = object()
        adapter.native = Mock()
        # Initial read, fresh account target, then the app's post-account
        # focus transition and fresh password target.
        adapter.native.screen.side_effect = [before, before] + [after] * 12
        adapter.native.session.dismiss_keyboard.return_value = object()
        self.assertTrue(adapter._password_login_step(before, {
            "id": "password_login", "kind": "password_login_if_present",
            "input_roles": ["input"], "submit_labels": ["登录"],
            "submit_roles": ["button"]}, "test-phone", "test-password"))
        self.assertEqual(adapter.native.send.call_args_list[0].args[0], "input")
        self.assertEqual(adapter.native.send.call_args_list[1].args[2], "test-password")

    def test_password_step_skips_prefilled_account_under_autofill_overlay(self):
        # This is the real failure shape: iOS has restored the account and its
        # AutoFill bubble covers the account's focus point, while the password
        # field is still empty. The runner must not append the phone again or
        # wait for an account transition that already happened.
        screen = page(
            control("", "textField", enabled=False, raw_enabled=True,
                    value="13800138000", rect=(10, 100, 300, 48)),
            control("请输入密码", "secureTextField", secure=True,
                    rect=(10, 180, 300, 48)),
            control("登录", "button", rect=(10, 260, 300, 48)),
        )
        adapter = IOSAdapter("iPhone")
        adapter.context = object()
        adapter.native = Mock()
        adapter.native.screen.return_value = screen
        adapter.native.session.dismiss_keyboard.return_value = object()

        self.assertTrue(adapter._password_login_step(screen, {
            "id": "password_login", "kind": "password_login_if_present",
            "input_roles": ["textField", "secureTextField"],
            "submit_labels": ["登录"], "submit_roles": ["button"]
        }, "13800138000", "test-password"))

        calls = adapter.native.send.call_args_list
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0].args[0], "input")
        self.assertEqual(calls[0].args[2], "test-password")
        self.assertTrue(calls[0].kwargs["replace"])
        self.assertEqual(calls[1].args[0], "tap")

    def test_password_step_replaces_prefilled_wrong_account(self):
        screen = page(
            control("", "textField", value="13900139000", rect=(10, 100, 300, 48)),
            control("请输入密码", "secureTextField", secure=True,
                    rect=(10, 180, 300, 48)),
            control("登录", "button", rect=(10, 260, 300, 48)),
        )
        adapter = IOSAdapter("iPhone")
        adapter.context = object()
        adapter.native = Mock()
        adapter.native.screen.return_value = screen
        adapter.native.session.dismiss_keyboard.return_value = object()

        self.assertTrue(adapter._password_login_step(screen, {
            "id": "password_login", "kind": "password_login_if_present",
            "input_roles": ["textField", "secureTextField"],
            "submit_labels": ["登录"], "submit_roles": ["button"]
        }, "13800138000", "test-password"))

        calls = adapter.native.send.call_args_list
        self.assertEqual(calls[0].args[2], "13800138000")
        self.assertTrue(calls[0].kwargs["replace"])
        self.assertEqual(calls[1].args[2], "test-password")

    def test_check_login_accepts_already_open_password_form(self):
        screen = page(
            control("", "textField", value="13800138000", rect=(10, 100, 300, 48)),
            control("请输入密码", "secureTextField", secure=True,
                    rect=(10, 180, 300, 48)),
            control("登录", "button", rect=(10, 260, 300, 48)),
        )
        adapter = IOSAdapter("iPhone")
        adapter.context = object()
        adapter.native = Mock()
        adapter.native.front.return_value = "com.student.learnwhat"
        adapter.native.screen.return_value = screen

        self.assertFalse(adapter.check_login())
        adapter.native.send.assert_not_called()

    def test_startup_login_steps_skip_entry_when_form_is_already_open(self):
        screen = page(
            control("", "textField", value="13800138000", rect=(10, 100, 300, 48)),
            control("请输入密码", "secureTextField", secure=True,
                    rect=(10, 180, 300, 48)),
            control("登录", "button", rect=(10, 260, 300, 48)),
        )
        adapter = IOSAdapter("iPhone")
        adapter.context = object()
        adapter.native = Mock()
        adapter.native.front.return_value = "com.student.learnwhat"
        adapter.native.screen.return_value = screen
        alert_snapshot = SimpleNamespace(tree=SimpleNamespace(alert=None, items=[]))
        adapter.native.session.snapshot.return_value = alert_snapshot
        adapter.native.call.return_value = alert_snapshot

        adapter.execute_case_setup([
            {"id": "open_login_entry", "kind": "tap_if_present",
             "labels": ["点击登录"], "roles": ["button"], "required": True},
            {"id": "switch_to_password_login", "kind": "tap_if_present",
             "labels": ["密码登录"], "roles": ["button"], "required": True},
        ])
        adapter.native.send.assert_not_called()

    def test_first_card_step_selects_widest_visible_card(self):
        adapter = IOSAdapter("iPad")
        adapter.native = Mock()
        adapter.context = object()
        adapter.native.send = Mock()
        screen = page(control("选择学员", "header", rect=(0, 0, 200, 44)),
                      control("A", "cell", rect=(0, 120, 800, 200)),
                      control("B", "cell", rect=(0, 360, 600, 200)))
        self.assertTrue(adapter._tap_first_card_if_present(screen, {
            "id": "student", "kind": "tap_first_card_if_present",
            "headers": ["选择学员"], "min_width_ratio": .55}))
        adapter.native.send.assert_called_once()

    def test_system_alert_handler_does_not_touch_app_content(self):
        adapter = IOSAdapter("iPad")
        adapter.native = SimpleNamespace(front=Mock(return_value="com.student.learnwhat"),
                                         session=SimpleNamespace(snapshot=Mock()),
                                         call=Mock())
        adapter.context = object()
        tree = SimpleNamespace(tree=SimpleNamespace(alert=None))
        adapter.native.session.snapshot.return_value = tree
        adapter.native.call.return_value = tree
        adapter.handle_system_alerts(timeout=.5)
        adapter.native.front.assert_called()


if __name__ == "__main__":
    unittest.main()
