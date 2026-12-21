"""Synchronous M0 device contract; Web Inspector never owns the WDA session."""
from dataclasses import replace
from importlib.metadata import version, PackageNotFoundError
import re
import json
from threading import RLock
import time
from uuid import uuid4

from device.contract import (ActionReceipt, AdapterError, Capability, DeviceContext,
                             Element, ErrorCode, Snapshot)
from .host import APP, WDA, DeviceLease, discover, installed
from .native import Tapwright
from .geometry import service_back, service_title, target_point


def identify(screen):
    if screen.alert:
        return "alert"
    labels = {c.label for c in screen.items if c.enabled}
    if {"我的订单", "已退费", "待付款", "全部", "已付款"} <= {c.label for c in screen.items}:
        return "orders"
    if "班级详情" in labels:
        return "detail"
    # A title is read-only evidence. Overlap in the accessibility tree must
    # not make it actionable, but the independent DOM can confirm its page.
    titles = [c for c in screen.items if c.role in {"text", "header"} and c.label == "确认订单"
              and c.rect[1] < screen.size[1]*.2
              and abs(c.rect[0] + c.rect[2]/2 - screen.size[0]/2) < screen.size[0]*.15]
    if len(titles) == 1:
        return "order"
    if labels & {"在线客服", "客服中心"} and any(c.role == "input" for c in screen.items):
        return "service"
    # After scrolling, course cards can overlap the mode switches in the AX
    # tree. Their labels still describe the page, but cannot authorize a tap.
    if "美育" in labels and {"线下面授", "在线网课"} <= {c.label for c in screen.items}:
        return "list"
    for item in screen.items:
        if item.role == "tab" and item.selected and {"我的", "选课"} <= labels:
            return {"我的": "mine", "选课": "home"}.get(item.label, "other_tab")
    return "unknown"


def role(item):
    if re.fullmatch(r"(返回|后退|back|backbtn|icon[ _](?:white[ _])?back|pc[ _]back[ _]icon)(\.png)?",
                    item.label, re.I):
        return "返回"
    if item.role == "tab" and item.label in {"选课", "我的"}:
        return "tab:" + item.label
    if item.label in {"美育", "我的订单", "返回", "上一页", "科学思维"}:
        return item.label
    if item.role == "input" and "搜索" in item.label:
        return "search"
    return item.role


def screen_role(item, screen):
    if (item.role == "button" and item.label in {"关闭", "暂不查看", "稍后再说"}
            and any(c.label in {"活动公告", "活动推荐", "新功能引导"} for c in screen.items)):
        return "notice:close"
    if item.role == "button" and item.label == "全部" and identify(screen) == "mine":
        x, y, _, h = item.rect
        titles = [c for c in screen.items if c.label == "我的订单" and c.enabled
                  and c.rect[0]+c.rect[2] < x and abs(c.rect[1]+c.rect[3]/2-y-h/2) < h/2]
        if len(titles) == 1:
            return "orders:all"
    if item.label in {"在线网课", "线下面授"} and identify(screen) == "list":
        return "mode:" + item.label
    # A subject name also occurs in course cards. Bind only a row of peer icons.
    if item.label == "美育" and identify(screen) == "home":
        peers = {"科学思维", "思维", "演说家", "数学", "语文", "英语", "环球", "科学", "编程"}
        row = {p.label for p in screen.items if p.enabled and p.label in peers
               and p.role == item.role and abs(p.rect[1] - item.rect[1]) < item.rect[3]/2
               and abs(p.rect[2] - item.rect[2]) < 2 and abs(p.rect[3] - item.rect[3]) < 2
               and abs(p.rect[0] - item.rect[0]) >= item.rect[2]/2}
        if "科学思维" in row and len(row) >= 2:
            return "subject:美育"
    return role(item)


class IOSAdapter:
    def __init__(self, kind="iPhone"):
        self.kind = kind
        self.lock = RLock()
        self.native = self.lease = self.context = self.latest = None
        self.epoch = 0
        self.serial = None
        self.launched = False
        self.uncertain = False
        self.points = {}

    def capabilities(self):
        return frozenset({Capability.UI_TREE, Capability.SCREENSHOT, Capability.DOM,
                          Capability.TAP, Capability.INPUT, Capability.SCROLL, Capability.BACK})

    def preflight(self, app_id, build):
        if app_id != APP or not build or self.lease:
            raise AdapterError(ErrorCode.DENIED, "应用或构建参数无效")
        try:
            for name, expected in (("tapwright", "2.2.0"), ("pymobiledevice3", "11.80.0")):
                if version(name) != expected:
                    raise AdapterError(ErrorCode.MISSING, f"{name}=={expected}")
        except PackageNotFoundError as exc:
            raise AdapterError(ErrorCode.MISSING, exc.name) from None
        self.serial = discover(self.kind)
        self.build = build
        self._check_apps()

    def _check_apps(self):
        apps = installed(self.serial)
        if apps.get(APP) != self.build:
            raise AdapterError(ErrorCode.MISSING, "学什么未安装或构建号不符")
        if WDA + ".xctrunner" not in apps:
            raise AdapterError(ErrorCode.MISSING, "未安装签名 WDA")

    def _connect(self, device_key):
        self.latest = None
        self._check_apps()
        self.native = Tapwright(self.serial)
        self.native.start()
        self.epoch += 1
        self.context = DeviceContext("ios", device_key, APP, self.build, self.epoch, self.capabilities())
        return self.context

    def open(self, device_key):
        with self.lock:
            if not self.serial or self.lease or not device_key or device_key == self.serial:
                raise AdapterError(ErrorCode.DENIED, "需要先预检并指定设备别名")
            lease = DeviceLease(self.serial)
            self.lease = lease.__enter__()
            try:
                return self._connect(device_key)
            except BaseException:
                self.close()
                raise

    def _active(self):
        if not self.native or not self.context:
            raise AdapterError(ErrorCode.OFFLINE)
        return self.native

    def launch(self):
        with self.lock:
            native = self._active()
            if self.launched:
                raise AdapterError(ErrorCode.DENIED, "同一会话禁止重新启动应用")
            self.launched = True
            self.latest = None
            native.launch(APP)

    def health(self):
        with self.lock:
            try:
                return self._active().front() == APP
            except AdapterError:
                return False

    def reconnect(self):
        with self.lock:
            if not self.lease or not self.context:
                raise AdapterError(ErrorCode.OFFLINE)
            key = self.context.device_key
            self.latest = None
            self._disconnect()
            return self._connect(key)

    def _disconnect(self):
        native, self.native = self.native, None
        if native:
            native.close()

    def close(self):
        with self.lock:
            try:
                self._disconnect()
            finally:
                if self.lease:
                    self.lease.__exit__(None, None, None)
                self.lease = self.context = self.latest = self.serial = None
                self.launched = False

    def observe(self):
        with self.lock:
            self.latest = None
            self.points.clear()
            screen = self._active().screen(APP)
            sid = uuid4().hex
            width, height = screen.size
            items = tuple(Element(sid, c.ref, screen_role(c, screen), c.enabled and not screen.alert,
                                  c.label, c.role, c.rect, selected=c.selected)
                          for c in screen.items)
            evidence = {"native"}
            if screen.keyboard:
                evidence.add("keyboard")
            if any(c.label == "我的订单" and c.enabled for c in screen.items):
                evidence.add("my_orders")
            labels = {c.label.strip() for c in screen.items}
            if identify(screen) == "home":
                for c in screen.items:
                    if c.role == "button" and re.fullmatch(
                            r"(?:[一二三四五六七八九十\d]+年级|[初高][一二三]|幼儿园|幼小衔接|学前班|[大中小]班)", c.label):
                        evidence.add("grade:" + c.label)
            if labels & {"点击登录", "验证码登录", "密码登录", "选择学员", "同意并进入"}:
                evidence.add("login_required")
            if identify(screen) == "orders":
                if "您还没有任何订单" in labels:
                    evidence.add("orders_empty")
                if any(re.match(r"^(订单(号|编号)[:：]\S+|(?:共\d+个?课程)?"
                                r"(?:(?:应|实)付(?:金额|款)|(?:转班退款|退费|退款)金额)[:：]?[¥￥]?[\d.]+)",
                                re.sub(r"\s", "", label)) for label in labels):
                    evidence.add("order_row")
                if any(c.selected and c.label in {"待付款", "已退费", "已付款"} for c in screen.items):
                    evidence.add("wrong_order_tab")
            self.screen = screen
            snap = Snapshot(self.context, sid, screen.app, identify(screen),
                                   frozenset(evidence), items, screen.size,
                                   "portrait" if height >= width else "landscape",
                                   screen.scale, time.time_ns() // 1_000_000)
            if snap.page == "service":
                try:
                    service_title(screen)
                    snap = replace(snap, evidence=snap.evidence | {"service_title", "service_input"})
                    point = service_back(snap, screen, self.native.capture())
                except AdapterError as exc:
                    if exc.code != ErrorCode.TARGET:
                        raise
                else:
                    back = Element(sid, "visual:back", "visual:back", True, "返回", "button",
                                   (*point, 1, 1), "visual", "header")
                    self.points[back] = point
                    snap = replace(snap, elements=items + (back,))
            self.latest = snap
            return snap

    def _check(self, sid):
        if not self.latest or self.latest.snapshot_id != sid:
            raise AdapterError(ErrorCode.STALE)

    def _refresh(self, sid, target=None):
        self._check(sid)
        try:
            fresh = self._active().screen(APP)
        except BaseException:
            self.latest = None
            raise
        if fresh == self.screen:
            return
        # A new chat message changes the AX tree. Only the local back arrow
        # can be rebound: same app, geometry and unique title/input, then
        # _send independently re-detects the arrow against fresh pixels.
        if (target and target.role == "visual:back"
                and self.latest.page == identify(fresh) == "service"
                and replace(fresh, items=()) == replace(self.screen, items=())
                and service_title(fresh) == service_title(self.screen)):
            self.screen = fresh
            return
        # The home carousel can change unrelated refs between two reads. Only
        # rebind a unique home shortcut with identical role, label and frame.
        if (target and target.role in {"subject:美育", "tab:我的"} and
                self.latest.page == identify(fresh) == "home" and
                replace(fresh, items=()) == replace(self.screen, items=())):
            old = [c for c in self.screen.items if c.ref == target.ref]
            now = [c for c in fresh.items if c.enabled and screen_role(c, fresh) == target.role]
            if len(old) == len(now) == 1 and replace(now[0], ref=old[0].ref) == old[0]:
                return now[0]
        if fresh != self.screen:
            self.latest = None
            raise AdapterError(ErrorCode.STALE, "页面或控件变化")

    def screenshot(self, snapshot):
        with self.lock:
            self._refresh(snapshot.snapshot_id)
            image = self.native.capture()
            self._refresh(snapshot.snapshot_id)
            return image

    def observe_webview(self, snapshot, timeout_ms):
        from .web import inspect_web
        with self.lock:
            self._check(snapshot.snapshot_id)
            if (snapshot is not self.latest or any(f.startswith("dom:") for f in snapshot.evidence)
                    or not self.health()):
                raise AdapterError(ErrorCode.STALE)
            serial = self.serial
        # Never wait on Web Inspector while holding the native lock.
        evidence = inspect_web(serial, APP, snapshot.page, timeout_ms)
        with self.lock:
            self._refresh(snapshot.snapshot_id)
            if self.latest is not snapshot:
                raise AdapterError(ErrorCode.STALE)
            visual = {e: p for e, p in self.points.items() if e.role == "visual:back"}
            self.points = visual | web_targets(snapshot, evidence, self.screen)
            facts = frozenset(f for f in evidence if not f.startswith(("control:", "caption:")))
            self.latest = replace(snapshot, evidence=snapshot.evidence | facts,
                                  elements=snapshot.elements + tuple(e for e in self.points if e not in visual))
            self.web_at = time.monotonic()
            return self.latest

    def _send(self, target, action, value=None):
        with self.lock:
            self._check(target.snapshot_id)
            if self.uncertain or not target.actionable or target not in self.latest.elements:
                raise AdapterError(ErrorCode.DENIED)
            rebound = self._refresh(target.snapshot_id, target)
            if target in self.points:
                if target.role == "visual:back":
                    if (value != "detail" or service_back(self.latest, self.screen, self.native.capture())
                            != self.points[target]):
                        raise AdapterError(ErrorCode.STALE)
                elif time.monotonic() - self.web_at > 2:
                    raise AdapterError(ErrorCode.STALE, "DOM 已过期")
                required = {"web:back": "back", "visual:back": "back", "web:scroll": "scroll"}
                if action != required.get(target.role, "tap") or (
                        action == "scroll" and value not in {"up", "down"}):
                    raise AdapterError(ErrorCode.DENIED)
                self.latest = None
                start = time.monotonic()
                try:
                    if action == "scroll":
                        self.native.scroll_list(self.points[target], value)
                    else:
                        self.native.navigate(self.points[target])
                except AdapterError as exc:
                    self.uncertain = exc.code == ErrorCode.UNKNOWN
                    raise
                return ActionReceipt(uuid4().hex, True, True, target.snapshot_id, None,
                                     round((time.monotonic()-start)*1000))
            matches = [i for i in self.screen.items if i.ref == target.ref]
            if len(matches) != 1:
                raise AdapterError(ErrorCode.TARGET)
            item = rebound or matches[0]
            if action == "input" and (role(item) != "search" or not value or not value.isprintable()):
                raise AdapterError(ErrorCode.DENIED)
            if action == "back" and (not value or role(item) not in {"返回", "上一页"}):
                raise AdapterError(ErrorCode.DENIED)
            if action == "scroll" and (item.role not in {"scroll", "list"} or value not in {"up", "down"}):
                raise AdapterError(ErrorCode.DENIED)
            self.latest = None
            start = time.monotonic()
            try:
                self.native.send(action, item, value)
            except AdapterError as exc:
                self.uncertain = exc.code == ErrorCode.UNKNOWN
                raise
            return ActionReceipt(uuid4().hex, True, True, target.snapshot_id, None,
                                 round((time.monotonic()-start)*1000))

    def tap(self, target):
        return self._send(target, "tap")

    def input(self, target, value):
        return self._send(target, "input", value)

    def scroll(self, target, direction):
        return self._send(target, "scroll", direction)

    def back(self, target, expected_page):
        # The queue checks expected_page against its next independent observation.
        return self._send(target, "back", expected_page)


def web_targets(snapshot, evidence, screen):
    allowed = {"list": {"back", "scroll"},
               "detail": {"back", "diagnose", "dialog_service", "dialog_consult", "notice_close"},
               "service": {"back"}}
    if screen.alert or screen.keyboard:
        return {}
    viewports = [fact[9:] for fact in evidence if fact.startswith("viewport:")]
    if len(viewports) != 1:
        return {}
    w, h, zoom = map(float, viewports[0].split(","))
    sw, sh = snapshot.viewport
    # Only a measured full-screen WKWebView has a known origin in M1.
    if abs(w*zoom-sw) > 1 or abs(h*zoom-sh) > 1:
        return {}
    points = {}
    seen = set()
    captions = dict(json.loads(f[8:]) for f in evidence if f.startswith("caption:"))
    for position, fact in enumerate(sorted(evidence)):
        if fact.startswith("anchor:"):
            name, rect = json.loads(fact[7:])
            if name not in allowed.get(snapshot.page, ()) and not (
                    snapshot.page == "list" and re.fullmatch(r"candidate_\d+", name)):
                continue
            label, kind, region = captions.get(name, ""), "button", ""
            if name.startswith("dialog_"):
                region = "dialog"
        elif fact.startswith("control:"):
            label, kind, region, rect = json.loads(fact[8:])
            name = "control"
        else:
            continue
        box = tuple(v*zoom for v in rect)
        ref = "web:" + name
        if name == "control":
            ref += ":" + str(position)
        if ref in seen:
            raise AdapterError(ErrorCode.TARGET)
        seen.add(ref)
        element = Element(snapshot.snapshot_id, ref, "web:"+name, True, label, kind, box,
                          "dom", region)
        try:
            points[element] = target_point(snapshot, snapshot.snapshot_id, (w, h), rect,
                                           webview=(0, 0, sw, sh),
                                           insets=(0, screen.insets[0], 0, screen.insets[1]))
        except AdapterError as exc:
            if exc.code not in {ErrorCode.STALE, ErrorCode.DENIED}:
                raise
            continue  # A clipped card must not disable the other visible targets.
        if name == "scroll":
            points[element] += (rect[3]*zoom,)
    return points
