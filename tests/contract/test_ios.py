from dataclasses import replace
from pathlib import Path
import plistlib
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
import zipfile

from device.contract import AdapterError, DeviceContext, ErrorCode
from device.queue import Checkpoint, NavigationQueue, Owner
from platforms.ios.__main__ import check_order, observe_service
from platforms.ios.adapter import IOSAdapter
from platforms.ios.geometry import target_point
from platforms.ios.host import APP
from platforms.ios import host
from platforms.ios.native import Control, Screen, actionable
from platforms.ios.provision import ipa_build
from platforms.ios.web import evidence


def control(ref, label, x=50, y=200):
    return Control(ref, "text", label, (x, y, 70, 20), False, True)


class IOSContract(unittest.TestCase):
    def setUp(self):
        adapter = self.adapter = IOSAdapter()
        adapter.context = DeviceContext("ios", "phone", APP, "1", 1, adapter.capabilities())
        adapter.build = "1"
        self.items = (control("1", "美育"), control("2", "在线网课"), control("3", "线下面授"))
        self.screen = Screen(APP, (400, 800), 2, self.items, False, False, (40, 20))
        self.driver = adapter.native = Mock()
        self.driver.front.return_value = APP
        self.driver.screen.return_value = self.screen

    def test_ipad_floating_tab_accepts_edge_overlap_but_not_covered_center(self):
        tab = Mock(enabled=True, secure=False, role="tab", center=(331, 1071),
                   covered_by=[Mock(rect=(24, 752, 389, 304)), Mock(rect=(370, 1044, 94, 54))])
        self.assertTrue(actionable(tab))
        tab.covered_by.append(Mock(rect=(300, 1050, 80, 50)))
        self.assertFalse(actionable(tab))

    def test_foreground_overlay_or_changed_control_invalidates_action(self):
        snap = self.adapter.observe()
        self.driver.screen.return_value = replace(self.screen, alert=True)
        with self.assertRaises(AdapterError) as error:
            self.adapter.tap(snap.elements[1])
        self.assertEqual(error.exception.code, ErrorCode.STALE)
        self.driver.send.assert_not_called()

    def test_order_heading_is_read_only_and_incomplete_channels_block(self):
        title = replace(control("1", "确认订单", 165, 75), enabled=False)
        self.driver.screen.return_value = replace(self.screen, items=(title,))
        snap = self.adapter.observe()
        self.assertEqual(snap.page, "order")
        self.assertFalse(snap.elements[0].actionable)
        facts = {"dom:order", "total:¥242.00", "course:0:测试课", "methods_ready",
                 "method_count:2", "method:支付方式一:false"}
        with self.assertRaises(AdapterError):
            check_order(replace(snap, evidence=frozenset(facts)))
        facts.add("method:支付方式二:true")
        with patch("platforms.ios.__main__.emit") as emit:
            check_order(replace(snap, evidence=frozenset(facts)))
        self.assertEqual(emit.call_args.kwargs["available"], {"支付方式一": False, "支付方式二": True})

    def test_unknown_send_freezes_after_reconnect(self):
        self.driver.send.side_effect = AdapterError(ErrorCode.UNKNOWN)
        with self.assertRaises(AdapterError):
            self.adapter.tap(self.adapter.observe().elements[1])
        with patch("platforms.ios.adapter.Tapwright", return_value=self.driver), \
                patch.object(self.adapter, "_check_apps"):
            self.adapter.lease = Mock()
            self.adapter.epoch = 1
            self.adapter.reconnect()
        with self.assertRaises(AdapterError) as caught:
            self.adapter.tap(self.adapter.observe().elements[1])
        self.assertEqual(caught.exception.code, ErrorCode.DENIED)
        self.driver.send.assert_called_once()

    @patch("platforms.ios.host.devicectl")
    def test_wired_device_discovery_does_not_require_pairing_state(self, devicectl):
        devicectl.return_value = {"devices": [{
            "hardwareProperties": {"udid": "iphone-udid", "deviceType": "iPhone"},
            "connectionProperties": {"transportType": "wired"},
        }]}
        self.assertEqual(host.discover_devices()[0]["hardwareProperties"]["deviceType"], "iPhone")
        self.assertEqual(host.discover("iPhone"), "iphone-udid")

    @patch("platforms.ios.host.subprocess.check_output")
    def test_devicectl_reads_json_written_to_a_file(self, check_output):
        def write_json(command, **_):
            output = Path(command[command.index("--json-output") + 1])
            output.write_text('{"result":{"devices":[{"identifier":"iphone"}]}}', encoding="utf-8")
            return b""

        check_output.side_effect = write_json
        self.assertEqual(host.devicectl("list", "devices"), {"devices": [{"identifier": "iphone"}]})
        command = check_output.call_args.args[0]
        self.assertNotEqual(command[command.index("--json-output") + 1], "-")

    @patch("platforms.ios.host.devicectl")
    def test_new_coredevice_properties_schema_is_normalized(self, devicectl):
        devicectl.return_value = {"devices": [{
            "identifier": "iphone-coredevice-id",
            "properties": {
                "deviceType": "iPhone 16 Pro",
                "transportType": "USB",
            },
        }]}
        devices = host.discover_devices()
        self.assertEqual(devices[0]["hardwareProperties"]["deviceType"], "iPhone")
        self.assertEqual(devices[0]["hardwareProperties"]["udid"], "iphone-coredevice-id")
        self.assertEqual(devices[0]["connectionProperties"]["transportType"], "wired")

    @patch("platforms.ios.host.devicectl")
    def test_available_local_network_device_is_selected_but_unavailable_is_ignored(self, devicectl):
        devicectl.return_value = {"devices": [
            {
                "identifier": "available-phone",
                "hardwareProperties": {"deviceType": "iPhone", "udid": "phone-udid"},
                "connectionProperties": {
                    "transportType": "localNetwork",
                    "pairingState": "paired",
                    "tunnelState": "disconnected",
                },
            },
            {
                "identifier": "old-ipad",
                "hardwareProperties": {"deviceType": "iPad", "udid": "ipad-udid"},
                "connectionProperties": {
                    "pairingState": "paired",
                    "tunnelState": "unavailable",
                },
            },
        ]}
        self.assertEqual(host.discover("iPhone"), "phone-udid")
        self.assertEqual(host.discover_devices()[0]["hardwareProperties"]["deviceType"], "iPhone")

    def test_late_dom_does_not_block_or_modify_new_native_page(self):
        snap = self.adapter.observe()
        started, release = threading.Event(), threading.Event()
        errors = []

        def blocked(*args):
            started.set()
            release.wait(2)
            return {"dom:list"}

        def read():
            try:
                self.adapter.observe_webview(snap, 5000)
            except AdapterError as exc:
                errors.append(exc.code)

        with patch("platforms.ios.web.inspect_web", blocked):
            worker = threading.Thread(target=read)
            worker.start()
            self.assertTrue(started.wait(1))
            self.adapter.tap(snap.elements[1])
            self.driver.screen.return_value = replace(self.screen, items=(control("4", "班级详情"),))
            changed = self.adapter.observe()
            release.set()
            worker.join(2)
        self.assertEqual(errors, [ErrorCode.STALE])
        self.assertEqual(changed.page, "detail")
        self.assertNotIn("dom:list", changed.evidence)

    def test_service_refresh_uses_new_ticket_and_distinguishes_native_title(self):
        queue = Mock()
        queue.observe.return_value = ("fresh", Mock(page="service", elements=[Mock(role="visual:back")]))
        queue.observe_webview.side_effect = [
            AdapterError(ErrorCode.STALE),
            Mock(evidence={"dom:service", "service_root", "service_title", "frame:0:inner_unavailable"}),
        ]
        with patch("platforms.ios.__main__.emit") as emit:
            observe_service(queue, "old", 1000)
        self.assertEqual([c.args[0] for c in queue.observe_webview.call_args_list], ["old", "fresh"])
        result = emit.call_args.kwargs
        self.assertTrue(result["root"])
        self.assertFalse(result["title"])
        self.assertEqual(result["frame"], ["frame:0:inner_unavailable"])
        queue.execute.assert_not_called()

    def test_service_missing_or_timed_out_is_blocked_but_ambiguity_stops_navigation(self):
        queue = Mock()
        for code in (ErrorCode.MISSING, ErrorCode.TIMEOUT):
            queue.observe_webview.side_effect = AdapterError(code)
            with patch("platforms.ios.__main__.emit") as emit:
                observe_service(queue, "current", 1000)
            self.assertEqual(emit.call_args.kwargs["service_dom"], "blocked")
        queue.observe_webview.side_effect = AdapterError(ErrorCode.TARGET)
        with self.assertRaises(AdapterError):
            observe_service(queue, "current", 1000)
        queue.execute.assert_not_called()

    def test_only_unique_visible_webview_of_expected_page(self):
        doc = dict(visible=True, ready=True, page="list", facts=["cards:4"])
        hidden = dict(doc, visible=False)
        self.assertIn("cards:4", evidence([doc, hidden], "list"))
        for docs, code in [([doc, doc], ErrorCode.TARGET), ([hidden], ErrorCode.MISSING),
                           ([dict(doc, page="detail")], ErrorCode.PAGE),
                           ([dict(doc, ready=False)], ErrorCode.STALE)]:
            with self.assertRaises(AdapterError) as caught:
                evidence(docs, "list")
            self.assertEqual(caught.exception.code, code)

    def test_web_observation_cannot_cross_control_handoff(self):
        q = NavigationQueue(self.adapter, self.adapter.context, "run", "case", {})
        ticket, _ = q.observe(Owner.SCRIPT)

        def handoff(*args):
            q.takeover(Checkpoint("current", "next", False, lambda _: False), ErrorCode.TIMEOUT)
            return {"dom:list"}

        with patch("platforms.ios.web.inspect_web", handoff):
            with self.assertRaises(AdapterError) as error:
                q.observe_webview(ticket, 1000)
        self.assertEqual(error.exception.code, ErrorCode.STALE)
        _, snap = q.observe(Owner.AGENT)
        self.assertNotIn("dom:list", snap.evidence)

    def test_dom_anchors_cannot_expose_arbitrary_actions(self):
        snap = self.adapter.observe()
        facts = {"dom:list", "viewport:400,800,1", 'anchor:["back",[5,50,30,40]]',
                 'anchor:["buy",[10,60,20,20]]', 'anchor:["dialog_service",[10,60,20,20]]'}
        with patch("platforms.ios.web.inspect_web", return_value=facts):
            enriched = self.adapter.observe_webview(snap, 1000)
        controls = [e for e in enriched.elements if e.ref.startswith("web:")]
        self.assertEqual([e.role for e in controls], ["web:back"])
        self.adapter.observe()
        with self.assertRaises(AdapterError):
            self.adapter.back(controls[0], "home")
        self.driver.navigate.assert_not_called()

    def test_clipped_card_excluded_and_new_dom_requires_new_observation(self):
        snap = self.adapter.observe()
        facts = {"dom:list", "viewport:400,800,1", 'anchor:["candidate_0",[5,-5,70,20]]',
                 'anchor:["candidate_1",[5,200,70,20]]'}
        with patch("platforms.ios.web.inspect_web", return_value=facts):
            result = self.adapter.observe_webview(snap, 1000)
            with self.assertRaises(AdapterError) as caught:
                self.adapter.observe_webview(result, 1000)
        self.assertEqual(caught.exception.code, ErrorCode.STALE)
        self.assertEqual([e.role for e in result.elements if e.role.startswith("web:")],
                         ["web:candidate_1"])

    def test_visual_coordinates_reject_rotation_occlusion_and_wrong_scale(self):
        snap = self.adapter.observe()
        rect = (100, 180, 40, 40)
        self.assertEqual(target_point(snap, snap.snapshot_id, (800, 1600), rect), (60, 100))
        self.assertEqual(target_point(snap, snap.snapshot_id, (200, 350), rect,
                                      webview=(0, 50, 400, 700)), (240, 450))
        for sid, size, kwargs in [("old", (800, 1600), {}), (snap.snapshot_id, (1600, 800), {}),
                                  (snap.snapshot_id, (400, 800), {}),
                                  (snap.snapshot_id, (800, 1600), {"covered": True}),
                                  (snap.snapshot_id, (800, 1600), {"insets": (0, 110, 0, 0)})]:
            with self.assertRaises(AdapterError):
                target_point(snap, sid, size, rect, **kwargs)

    def test_reject_simulator_or_foreign_ipa(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.ipa"
            for bundle, platform in [(APP, "iPhoneSimulator"), ("other", "iPhoneOS")]:
                with zipfile.ZipFile(path, "w") as ipa:
                    ipa.writestr("Payload/Test.app/Info.plist", plistlib.dumps({
                        "CFBundleIdentifier": bundle, "CFBundleSupportedPlatforms": [platform],
                        "CFBundleVersion": "1"}))
                with self.assertRaises(AdapterError):
                    ipa_build(path)
