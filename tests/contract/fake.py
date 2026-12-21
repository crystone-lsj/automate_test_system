"""Offline pages with a deliberately ambiguous back arrow on the wrong page."""

from dataclasses import replace

from device.contract import (ActionReceipt, AdapterError, Capability, DeviceContext,
                             Element, ErrorCode, Snapshot)


class FakeDevice:
    def __init__(self):
        self.context = DeviceContext("ios", "phone", "test.app", "1", 1,
                                     frozenset({Capability.UI_TREE, Capability.TAP,
                                                Capability.BACK, Capability.SCREENSHOT}))
        self.page = "detail"
        self.foreground = self.context.app_id
        self.extra_roles = ()
        self.commands = []
        self.sequence = 0
        self.known = True
        self.online = True
        self.return_page = "detail"
        self.evidence = {
            "detail": frozenset({"course:art", "class:123", "dialog_absent"}),
            "dialog": frozenset({"diagnosis_dialog"}),
            "service": frozenset({"service_title", "input_visible"}),
        }

    def capabilities(self):
        return self.context.capabilities

    def preflight(self, app_id, build):
        if (app_id, build) != (self.context.app_id, self.context.build):
            raise AdapterError(ErrorCode.MISSING)

    def open(self, device_key):
        if device_key != self.context.device_key:
            raise AdapterError(ErrorCode.OFFLINE)
        return self.context

    def launch(self):
        self.online = True

    def close(self):
        self.online = False

    def health(self):
        return self.online

    def reconnect(self):
        self.context = replace(self.context, session_epoch=self.context.session_epoch + 1)
        self.online = True
        return self.context

    def screenshot(self, snapshot):
        return b"fake"

    def observe_webview(self, snapshot, timeout_ms):
        raise AdapterError(ErrorCode.TIMEOUT)

    def observe(self):
        if not self.online:
            raise AdapterError(ErrorCode.OFFLINE)
        self.sequence += 1
        sid = str(self.sequence)
        roles = {"detail": ("back", "diagnose", "footer_service"),
                 "dialog": ("dialog_service",), "service": ("back",)}[self.page]
        elements = tuple(Element(sid, str(i), role, True)
                         for i, role in enumerate(roles + self.extra_roles))
        return Snapshot(self.context, sid, self.foreground, self.page,
                        self.evidence[self.page], elements, (390, 844), "portrait", 3, 0)

    def _send(self, target, page):
        self.commands.append(target.role)
        self.page = page
        return ActionReceipt(str(len(self.commands)), True, self.known,
                             target.snapshot_id, None, 10)

    def tap(self, target):
        return self._send(target, {"diagnose": "dialog", "dialog_service": "service"}[target.role])

    def back(self, target, expected_page):
        return self._send(target, self.return_page)

    def scroll(self, target, direction):
        raise AdapterError(ErrorCode.MISSING)

    def input(self, target, value):
        raise AdapterError(ErrorCode.MISSING)
