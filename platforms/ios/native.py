"""Only this module talks to Tapwright. One runner per physical device."""
import asyncio
import os
import time
from dataclasses import dataclass

from device.contract import AdapterError, ErrorCode
from .host import APP, CACHE, WDA, devicectl


@dataclass(frozen=True)
class Control:
    ref: str
    role: str
    label: str
    rect: tuple[float, float, float, float]
    selected: bool
    enabled: bool
    covers: tuple = ()


@dataclass(frozen=True)
class Screen:
    app: str
    size: tuple[int, int]
    scale: float
    items: tuple[Control, ...]
    alert: bool
    keyboard: bool
    insets: tuple[float, float]


def actionable(element):
    if not element.enabled or element.secure:
        return False
    if element.role != "tab":
        return not element.covered_by
    # Floating iPad tabs overlap adjacent tabs and card edges. Test the
    # actual centre used by Session.tap, not intersection of bounding boxes.
    x, y = element.center
    return not any(left <= x <= left+w and top <= y <= top+h
                   for left, top, w, h in (bar.rect for bar in element.covered_by))


class Tapwright:
    def __init__(self, serial):
        self.serial = serial
        os.environ["TAPWRIGHT_HOME"] = str(CACHE / "tapwright")
        os.environ["TAPWRIGHT_HANDS"] = "runner"
        from tapwright import store, ui
        from tapwright.device import Device
        from tapwright.session import Session

        self.target = ui.Target
        store.save_state(runner_id=WDA + ".xctrunner")
        self.loop = asyncio.Runner()
        self.session = Session(Device(udid=serial, log=lambda *_: None))

    def call(self, coro, timeout=12, *, sending=False):
        try:
            return self.loop.run(asyncio.wait_for(coro, timeout))
        except Exception as exc:
            if not sending and type(exc).__name__ == "PasscodeNeeded":
                raise AdapterError(ErrorCode.DENIED, "请在设备上用锁屏密码解锁后重试") from None
            code = ErrorCode.TIMEOUT if isinstance(exc, TimeoutError) else ErrorCode.OFFLINE
            raise AdapterError(ErrorCode.UNKNOWN if sending else code, type(exc).__name__) from None

    def start(self):
        self.call(self.session.ensure(), 80)
        if self.call(self.session.locked()):
            raise AdapterError(ErrorCode.DENIED, "请先解锁设备")

    def front(self):
        bundle = self.call(self.session.foreground_bundle_id())
        if bundle not in {"", "com.apple.springboard"}:
            return bundle
        # On newer iPadOS builds WDA can keep reporting SpringBoard while the
        # app process is the actual foreground application. Tapwright already
        # exposes the device process list, which is the reliable fallback.
        try:
            apps = self.call(self.session.device.foreground_apps(), 8)
        except AdapterError:
            return bundle
        return apps[0] if len(apps) == 1 else bundle

    def launch(self, app):
        if self.front() != app:
            # WDA's launch endpoint can wait on a stale accessibility tree on
            # a physical iPad. Tapwright's process-control launch path brings
            # the same app forward without waiting for that tree.
            self.call(self.session.device.launch_app(app), 25, sending=True)
        # A freshly installed iPad build can take several seconds to activate
        # while WDA is already ready.  A single one second check turns a slow
        # but valid launch into a false wrong-page block.
        deadline = time.monotonic() + 12
        fallback_sent = False
        while True:
            if self.front() == app:
                return
            if not fallback_sent and time.monotonic() + 8 < deadline:
                # Some iPadOS builds accept the process-control request but
                # leave SpringBoard visible. Xcode's device launch service is
                # the lifecycle fallback, while all later interaction stays
                # on Tapwright + WDA.
                try:
                    devicectl("device", "process", "launch", "--device", self.serial, app,
                              timeout=30)
                except AdapterError:
                    pass
                fallback_sent = True
            if time.monotonic() >= deadline:
                raise AdapterError(ErrorCode.PAGE, "应用未进入前台")
            time.sleep(.5)

    def screen(self, app):
        if self.front() != app:
            raise AdapterError(ErrorCode.DENIED, "已离开被测应用")
        snap = None
        for _ in range(3):
            snap = self.call(self.session.snapshot(timeout=10), 14)
            if snap.app and snap.app[1] == app and not snap.tree.truncated:
                break
            time.sleep(.5)
        if not snap or not snap.app or snap.app[1] != app or snap.tree.truncated:
            raise AdapterError(ErrorCode.STALE, "前台变化或树不完整")
        scale = snap.scale or self.call(self.session.read_scale())
        if not scale:
            raise AdapterError(ErrorCode.MISSING, "屏幕缩放不可用")
        items = tuple(Control(e.ref, e.role, "" if e.secure else e.label, tuple(e.rect), e.selected,
                              actionable(e),
                              tuple((b.kind, b.rect) for b in e.covered_by)) for e in snap.tree.items)
        return Screen(app, tuple(map(round, self.session.screen)), scale, items,
                      bool(snap.tree.alert), snap.tree.keyboard,
                      (snap.tree.top_inset or 0, snap.tree.bottom_inset or 0))

    def capture(self):
        return self.call(self.session.screenshot_png())

    def camera_prompt(self):
        """Only the OS prompt naming this app, immediately after a camera intent."""
        front = self.front()
        if front not in {"com.apple.springboard", "com.apple.tccd", APP}:
            return False
        snap = self.call(self.session.snapshot(timeout=10),14)
        if not snap.tree.alert or snap.tree.truncated:
            return False
        titles = [e for e in snap.tree.items if e.role == "text" and e.label in
                  {"“学什么”想访问相机。","“学什么”想访问相机","“学什么”想访问您的相机"}]
        matches = [e for e in snap.tree.items if e.role == "button" and e.label == "允许" and actionable(e)]
        if len(titles) != 1 or len(matches) != 1 or self.front() != front:
            return False
        self.call(self.session.tap(self.target(ref=matches[0].ref)),18,sending=True)
        time.sleep(1)
        return self.front() == APP

    def navigate(self, point):
        if self.front() != APP:
            raise AdapterError(ErrorCode.DENIED)
        self.call(self.session.tap(self.target(x=point[0], y=point[1])), 18, sending=True)

    def gesture(self, command):
        tool, p = command.tool, command.points
        if tool == "back":
            back = self.call(self.session.back_point())
            if not back.point or back.hosted:
                raise AdapterError(ErrorCode.TARGET, "未识别系统返回键，可根据截图定位返回入口")
            p = back.point
        if self.front() != APP:
            raise AdapterError(ErrorCode.DENIED)
        if tool == "swipe":
            operation = self.session.swipe(*p, duration_ms=command.duration_ms)
        elif tool == "hide_keyboard":
            operation = self.session.dismiss_keyboard()
        elif tool == "input":
            operation = self.session.type_text(command.text, target=self.target(x=p[0], y=p[1]),
                                               submit=False)
        else:
            target = self.target(x=p[0], y=p[1])
            operation = (self.session.tap(target, hold_ms=command.duration_ms)
                         if tool == "long_press" else self.session.tap(target))
        self.call(operation, 18, sending=True)
        if tool == "double_tap":
            try:
                if self.front() != APP:
                    raise AdapterError(ErrorCode.UNKNOWN)
                self.call(self.session.tap(target), 18, sending=True)
            except AdapterError:
                raise AdapterError(ErrorCode.UNKNOWN, "双击部分发送") from None

    def scroll_list(self, bounds, direction):
        if self.front() != APP:
            raise AdapterError(ErrorCode.DENIED)
        x, y, span = bounds
        dy = span * (0.28 if direction == "down" else -0.28)
        self.call(self.session.scroll(x, y+dy, x, y-dy), 18, sending=True)

    def send(self, action, item, value):
        if self.front() != APP:
            raise AdapterError(ErrorCode.DENIED)
        target = self.target(ref=item.ref)
        if action == "input":
            command = self.session.type_text(value, target=target, submit=False)
        elif action == "scroll":
            x, y, w, h = item.rect
            start, end = (0.75, 0.25) if value == "down" else (0.25, 0.75)
            command = self.session.scroll(x+w/2, y+h*start, x+w/2, y+h*end)
        else:
            command = self.session.tap(target)
        self.call(command, 18, sending=True)

    def close(self):
        try:
            self.call(self.session.close(), 12)
        finally:
            self.loop.close()
