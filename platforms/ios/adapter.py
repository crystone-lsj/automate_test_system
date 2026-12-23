"""Synchronous M0 device contract; Web Inspector never owns the WDA session."""
from dataclasses import replace
from importlib.metadata import version, PackageNotFoundError
import re
import math
import json
from threading import RLock
import time
from uuid import uuid4

from device.contract import (ActionReceipt, AdapterError, Capability, DeviceContext,
                             Element, ErrorCode, Snapshot)
from .host import APP, WDA, DeviceLease, discover, installed
from .native import Tapwright
from .course import highlighted_mode, project
from .geometry import course_back, service_back, service_title, target_point


def identify(screen):
    if photo_dialog(screen):
        return "camera"
    if screen.alert:
        return "alert"
    labels = {c.label for c in screen.items if c.enabled}
    all_labels = {c.label for c in screen.items}
    if "课程详情" in labels and "返回" in labels:
        return "lessons"
    if "播放速度" in labels:
        return "video"
    if "示例" in labels or "重拍" in labels and labels & {"提交","去提交"}:
        return "camera"
    if labels & {"课后练习","巩固练习","专属探索","进阶挑战"} and not {"我的", "选课"} <= labels:
        return "topic" if labels & {"专属探索","进阶挑战"} else "practice"
    if any(c.label == "全部课程" and c.role in {"text","header"} and c.rect[1] < screen.size[1]*.15
           and abs(c.rect[0]+c.rect[2]/2-screen.size[0]/2) < screen.size[0]*.12 for c in screen.items):
        return "courses"
    if {"我的订单", "已退费", "待付款", "全部", "已付款"} <= {c.label for c in screen.items}:
        return "orders"
    if {"驾车", "公交", "步行"} <= {c.label for c in screen.items if c.role=="button"}:
        return "map"
    if "班级详情" in labels:
        return "detail"
    # The login screen is entirely native (GSLoginView / GSLoginInput).  WDA
    # reports its account and password fields as textField and
    # secureTextField, while the title/button labels identify the surface.
    # Recognize it before falling through to the optional Web Inspector path.
    input_roles = {re.sub(r"[ _-]", "", c.role.lower()) for c in screen.items}
    has_login_input = bool(input_roles & {"textfield", "securetextfield", "input"})
    if has_login_input and (all_labels & {"验证码登录", "密码登录", "登录", "点击登录"}
                            or any("登录" in label for label in all_labels)):
        return "login"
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
    if {"线下面授", "在线网课"} <= {c.label for c in screen.items}:
        return "list"
    for item in screen.items:
        if item.role == "tab" and item.selected and {"我的", "选课"} <= labels:
            return {"我的": "mine", "选课": "home", "学习": "learning"}.get(item.label, "other_tab")
    return "unknown"


def role(item):
    if re.fullmatch(r"(返回|后退|back|backbtn|icon[ _](?:white[ _])?back|pc[ _]back[ _]icon)(\.png)?",
                    item.label, re.I):
        return "返回"
    if item.role == "tab" and item.label in {"选课", "我的", "学习"}:
        return "tab:" + item.label
    if item.label in {"美育", "我的订单", "返回", "上一页", "科学思维"}:
        return item.label
    if item.role == "input" and "搜索" in item.label:
        return "search"
    return item.role


def photo_dialog(screen):
    text = "".join(c.label for c in screen.items).replace(" ", "")
    if "已拍照片将会丢失" in text:
        return "discard"
    if "最多只能拍摄20张" in text:
        return "limit"
    if "确认已拍完全部题目？" in text:
        return "confirm"


def screen_role(item, screen, page=None):
    page = page or identify(screen)
    if page == "video" and re.fullmatch(r"去拍照|拍照|after.class.take.photo.button(?:\.png)?",item.label,re.I):
        return "video:camera"
    if page == "camera" and item.role == "button":
        x,y,w,h = item.rect
        sw,sh = screen.size
        dialog = photo_dialog(screen)
        if item.label in {"exampleViewCloseBtn","example view close btn"}:
            return "camera:guide"
        if dialog:
            button = {("discard","确定"):"discard",("limit","我知道了"):"limit",
                      ("confirm","已拍全，直接提交"):"confirm",("confirm","继续拍"):"continue"}
            return "camera:"+button.get((dialog,item.label),"other")
        if (item.label in {"快门","拍照","提交照片"} or (not item.label and
                abs(w-66)<4 and abs(h-66)<4 and abs(x+w/2-sw/2)<8 and y>sh*.65)):
            return "camera:shutter"
        if item.label in {"提交","去提交"}:
            return "camera:submit"
        if item.label == "重拍":
            return "camera:retake"
        if role(item) == "返回" or item.label in {"关闭","back btn"}:
            return "camera:cancel"
    if page == "learning" and item.label == "全部课程" and item.rect[1] < screen.size[1]*.16:
        return "learning:all"
    # GSHomeNavView.shopCartBtn is an unnamed image button on iPad.
    if page == "home" and not item.label and item.role == "button":
        x, y, w, h = item.rect
        if (abs(w-44) <= 1 and abs(h-44) <= 1 and abs(screen.size[0]-6-x-w) <= 1
                and y < screen.size[1]*.15 and any(c.role == "button" and
                    abs(c.rect[1]+c.rect[3]/2-y-h/2) <= 2 and "年级" in c.label for c in screen.items)):
            return "home:cart"
    if page == "home" and item.role == "button" and item.label in {"购物车","选课单","home_shop_icon","home shop icon"}:
        return "home:cart"
    if page == "mine" and item.label == "选课单":
        return "mine:cart"
    if page == "orders" and item.label == "去选课" and item.role == "button":
        return "orders:choose"
    if page == "home" and item.role == "text":
        tabs = [c for c in screen.items if c.label == "秋季课" and c.selected and c.role == "button"]
        if len(tabs) == 1 and item.rect[1] > tabs[0].rect[1]+tabs[0].rect[3]:
            if item.label == "科学思维":
                return "autumn:science"
            if item.label.startswith("最早"):
                cards = [c for c in screen.items if c.label.startswith("最早") and c.enabled
                         and c.rect[1] > tabs[0].rect[1]]
                if cards and item == min(cards, key=lambda c: (c.rect[1], c.rect[0])):
                    return "autumn:first"
    if item.label == "待付款" and page == "orders":
        if any(c.label == "全部" and abs(c.rect[1]-item.rect[1]) < item.rect[3]/2
               and c.rect[0] < item.rect[0] for c in screen.items):
            return "orders:pending"
    if (item.role == "button" and item.label in {"关闭", "暂不查看", "稍后再说"}
            and any(c.label in {"活动公告", "活动推荐", "新功能引导"} for c in screen.items)):
        return "notice:close"
    if item.role == "button" and item.label == "全部" and page == "mine":
        x, y, _, h = item.rect
        titles = [c for c in screen.items if c.label == "我的订单" and c.enabled
                  and c.rect[0]+c.rect[2] < x and abs(c.rect[1]+c.rect[3]/2-y-h/2) < h/2]
        if len(titles) == 1:
            return "orders:all"
    if item.label in {"在线网课", "线下面授"} and page == "list":
        return "mode:" + item.label
    # A subject name also occurs in course cards. Bind only a row of peer icons.
    if item.label in {"秋季课", "短期班"} and item.role == "button" and page == "home":
        return "term:" + item.label
    if item.label in {"查看全部", "全部课程"} and item.role in {"button", "text"} and page == "home":
        if any(c.selected and c.label == "短期班" for c in screen.items):
            return "short:all"
    if item.label in {"美育", "科学思维"} and page == "home":
        peers = {"美育", "科学思维", "思维", "演说家", "数学", "语文", "英语", "环球", "科学", "编程"}
        row = {p.label for p in screen.items if p.enabled and p.label in peers
               and p.role == item.role and abs(p.rect[1] - item.rect[1]) < item.rect[3]/2
               and abs(p.rect[2] - item.rect[2]) < 2 and abs(p.rect[3] - item.rect[3]) < 2
               and abs(p.rect[0] - item.rect[0]) >= item.rect[2]/2}
        if len(row) >= 2:
            return "subject:" + item.label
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
        self.startup_guard_labels = frozenset()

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
            last = None
            for attempt in range(3):
                try:
                    return self._connect(device_key)
                except AdapterError as exc:
                    last = exc
                    if exc.code not in {ErrorCode.OFFLINE, ErrorCode.TIMEOUT,
                                        ErrorCode.STALE} or attempt == 2:
                        break
                    self._disconnect()
                    time.sleep(.8 * (attempt + 1))
                except BaseException:
                    self.close()
                    raise
            self.close()
            raise last or AdapterError(ErrorCode.OFFLINE)

    def _active(self):
        if not self.native or not self.context:
            raise AdapterError(ErrorCode.OFFLINE)
        return self.native

    def launch(self):
        with self.lock:
            native = self._active()
            if self.launched:
                raise AdapterError(ErrorCode.DENIED, "同一会话禁止重新启动应用")
            self.latest = None
            try:
                native.launch(APP)
            except AdapterError:
                # Keep the session retryable when the WDA line drops while
                # bringing the freshly installed app to the foreground.
                self.launched = False
                raise
            self.launched = True

    def _startup_screen(self):
        try:
            return self._active().screen(APP)
        except AdapterError as exc:
            if exc.code in {ErrorCode.STALE, ErrorCode.TIMEOUT, ErrorCode.PAGE, ErrorCode.DENIED}:
                return None
            raise

    def _accept_system_alert(self):
        native = self._active()
        try:
            snap = native.call(native.session.snapshot(timeout=5), 6)
        except AdapterError as exc:
            if exc.code in {ErrorCode.STALE, ErrorCode.TIMEOUT, ErrorCode.OFFLINE}:
                return False
            raise
        alert = snap.tree.alert
        if not alert:
            return False
        labels = [
            "使用App时允许", "使用 App 时允许", "仅在使用期间允许", "仅在使用 App 期间允许",
            "允许完全访问", "允许访问所有照片",
            "允许访问所有联系人", "允许跟踪", "允许粘贴", "无线局域网与蜂窝网络",
            "始终允许", "更改为始终允许", "允许", "允许一次", "好", "确定",
        ]
        for label in labels:
            matches = [e for e in snap.tree.items if e.role == "button" and e.label == label and e.enabled]
            if not matches:
                continue
            native.call(native.session.tap(native.target(ref=matches[0].ref)), 18, sending=True)
            time.sleep(.6)
            return True
        raise AdapterError(ErrorCode.DENIED, f"未识别的系统弹窗：{alert.title}")

    def handle_system_alerts(self, timeout=60):
        """Handle only operating-system permission alerts.

        App content such as privacy agreements, login forms and business
        sheets is intentionally outside this method and belongs to the case
        repository startup plan.
        """
        deadline = time.monotonic() + timeout
        reconnects = 0
        while time.monotonic() < deadline:
            try:
                front = self._active().front()
            except AdapterError as exc:
                if exc.code in {ErrorCode.OFFLINE, ErrorCode.TIMEOUT} and reconnects < 2:
                    reconnects += 1
                    self.reconnect()
                    continue
                front = APP
            if front == APP:
                try:
                    snap = self._active().session.snapshot(timeout=5)
                    snap = self._active().call(snap, 6)
                except AdapterError as exc:
                    if exc.code in {ErrorCode.STALE, ErrorCode.TIMEOUT, ErrorCode.OFFLINE}:
                        if exc.code in {ErrorCode.OFFLINE, ErrorCode.TIMEOUT} and reconnects < 2:
                            reconnects += 1
                            self.reconnect()
                        time.sleep(.4)
                        continue
                    raise
                if not snap.tree.alert:
                    return
                self._accept_system_alert()
                continue
            if self._accept_system_alert():
                continue
            if front in {"", "com.apple.springboard", "com.apple.tccd"}:
                time.sleep(.4)
                continue
            raise AdapterError(ErrorCode.DENIED, f"系统弹窗处理时前台应用异常：{front}")
        raise AdapterError(ErrorCode.TIMEOUT, "系统权限弹窗处理超时")

    @staticmethod
    def _labels(step):
        labels = step.get("labels", [])
        return set(labels if isinstance(labels, list) else [labels])

    @staticmethod
    def _roles(step):
        roles = step.get("roles", [])
        return set(roles if isinstance(roles, list) else [roles])

    @staticmethod
    def _normalize_role(value):
        """Normalize WDA role spelling (textField/secure text field/etc.)."""
        return re.sub(r"[ _-]", "", str(value or "").lower())

    @classmethod
    def _role_matches(cls, actual, expected):
        return cls._normalize_role(actual) == cls._normalize_role(expected)

    def _matching_startup_controls(self, screen, step):
        labels, roles = self._labels(step), self._roles(step)
        return [c for c in screen.items if c.enabled and
                (not labels or c.label.strip() in labels) and
                (not roles or any(self._role_matches(c.role, r) for r in roles))]

    def _tap_startup_control(self, screen, step):
        candidates = self._matching_startup_controls(screen, step)
        if not candidates:
            return False
        buttons = [c for c in candidates if self._role_matches(c.role, "button")]
        candidates = buttons or candidates
        if len(candidates) != 1:
            raise AdapterError(ErrorCode.TARGET, f"启动步骤 {step.get('id', step.get('kind'))} 控件无法唯一确定")
        self._active().send("tap", candidates[0], None)
        return True

    def _dismiss_startup_row_arrow(self, screen, step):
        titles = self._matching_startup_controls(screen, {"labels": step.get("title", "")})
        if not titles:
            return False
        # iPad accessibility trees can expose the same row title more than
        # once. Pick the visible title nearest the top, then de-duplicate
        # arrow controls by geometry before deciding whether the target is
        # unique.
        title = min(titles, key=lambda item: (item.rect[1], item.rect[0]))
        width, _ = screen.size
        min_size, max_size = step.get("arrow_size", [36, 52])
        margin = step.get("right_margin", 4)
        candidates = []
        for item in screen.items:
            x, y, w, h = item.rect
            if not self._role_matches(item.role, step.get("arrow_role", "button")) or not item.enabled:
                continue
            same_row = abs((y + h / 2) - (title.rect[1] + title.rect[3] / 2)) <= step.get("row_tolerance", 12)
            right_edge = abs(width - (x + w) - margin) <= step.get("edge_tolerance", 12)
            arrow_size = min_size <= w <= max_size and min_size <= h <= max_size
            if same_row and right_edge and arrow_size:
                candidates.append(item)
        unique = {}
        for item in candidates:
            key = tuple(round(value, 1) for value in item.rect)
            unique.setdefault(key, item)
        candidates = list(unique.values())
        if len(candidates) != 1:
            raise AdapterError(ErrorCode.TARGET, f"启动步骤 {step.get('id', step.get('kind'))} 箭头无法唯一确定")
        self._active().send("tap", candidates[0], None)
        return True

    def _password_login_step(self, screen, step, phone, password):
        roles = tuple(step.get("input_roles", ["textfield", "securetextfield", "input"]))
        native = self._active()

        def input_controls(current):
            # Use the native enabled state for discovery.  `enabled` on our
            # Control is the stricter tapability flag and can be false while
            # an iOS AutoFill bubble covers an already populated account
            # field.  That field still belongs to the login form and must be
            # considered when choosing the password field.
            controls = [c for c in current.items
                        if getattr(c, "raw_enabled", c.enabled) and
                        any(self._role_matches(c.role, expected) for expected in roles)]
            # Tapwright exposes both TextField and SecureTextField as the
            # generic ``input`` role.  Their vertical order on the native
            # login form is stable: account first, password second.
            return sorted(controls, key=lambda c: (c.rect[1], c.rect[0]))

        inputs = input_controls(screen)
        # The password tab dismisses the SMS form and builds two native fields
        # asynchronously.  Do not hand a normal transition to the Agent as a
        # missing target.  Keep observing this same page for a short bounded
        # window, then let the normal recovery path take over if the fields
        # truly never appear.
        deadline = time.monotonic() + 5
        while len(inputs) < 2 and time.monotonic() < deadline:
            time.sleep(.35)
            try:
                screen = native.screen(APP)
            except AdapterError as exc:
                if exc.code in {ErrorCode.STALE, ErrorCode.TIMEOUT}:
                    continue
                raise
            inputs = input_controls(screen)
        if len(inputs) < 2:
            found = [(c.role, tuple(round(v, 1) for v in c.rect), c.enabled)
                     for c in screen.items if c.role]
            raise AdapterError(ErrorCode.TARGET,
                               f"登录页输入框不足：发现 {found[:12]}")
        if not phone or not password:
            raise AdapterError(ErrorCode.MISSING, "启动步骤需要配置测试账号和密码")

        def is_password_field(item):
            role = self._normalize_role(item.role)
            text = f"{item.label} {getattr(item, 'placeholder', '')}".lower()
            return (getattr(item, "secure", False) or "securetext" in role or
                    "password" in role or "密码" in text)

        def split_fields(current):
            controls = input_controls(current)
            if len(controls) < 2:
                return controls, None, None
            secrets = [c for c in controls if is_password_field(c)]
            if secrets:
                secret = min(secrets, key=lambda c: (c.rect[1], c.rect[0]))
                accounts = [c for c in controls if c is not secret]
                account = min(accounts, key=lambda c: (c.rect[1], c.rect[0])) if accounts else None
                return controls, account, secret
            return controls, controls[0], controls[1]

        def digits(value):
            return re.sub(r"\D", "", str(value or ""))

        def already_has_phone(item):
            current = digits(getattr(item, "value", ""))
            expected = digits(phone)
            if not current or not expected:
                return False
            # Some WDA/iOS versions mask the middle of an autofilled number.
            return current == expected or (len(current) >= 4 and expected.endswith(current[-4:]))

        def send_field(value, choose, replace=False):
            # GSLoginView automatically moves focus from the account field to
            # the password field as soon as the formatted phone number is
            # complete. That redraws the AX tree. Never reuse the snapshot
            # captured before the previous input: bind the target from a fresh
            # observation immediately before every send.
            last_error = None
            for attempt in range(3):
                current = native.screen(APP)
                current_inputs, account, secret = split_fields(current)
                target = choose(account, secret, current_inputs)
                if len(current_inputs) < 2 or target is None:
                    raise AdapterError(ErrorCode.TARGET, "登录页输入框数量不足")
                try:
                    native.send("input", target, value, replace=replace)
                    return
                except AdapterError as exc:
                    last_error = exc
                    # A focus transition or a WDA redraw can invalidate the
                    # just-read target before Tapwright sends keys. Re-read
                    # and retry only errors that prove no stable target was
                    # available; an unknown receipt is never replayed.
                    if exc.code not in {ErrorCode.DENIED, ErrorCode.TARGET,
                                        ErrorCode.STALE} or attempt == 2:
                        raise
                    time.sleep(.25)
            if last_error:
                raise last_error

        controls_now, account_now, secret_now = split_fields(screen)
        if len(controls_now) < 2 or account_now is None or secret_now is None:
            raise AdapterError(ErrorCode.TARGET, "登录页输入框不足或无法区分账号与密码框")

        # iOS may restore the account through AutoFill.  Do not append the
        # configured account to an already correct value: that prevents the
        # app's normal account-complete transition and leaves focus on the
        # account field, which is exactly the state shown in the failure
        # screenshot.
        if not already_has_phone(account_now):
            if not getattr(account_now, "enabled", True):
                # The account is covered by a transient AutoFill bubble. A
                # fresh read is safer than sending keys to an obscured point.
                try:
                    native.call(native.session.dismiss_keyboard(), 8, sending=True)
                except AdapterError:
                    pass
            send_field(phone, lambda account, secret, items: account, replace=True)

            # The app schedules switchKeyboardResponder() asynchronously after
            # the account reaches its full formatted length. Give that
            # transition a fresh read before binding the password field.
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                fresh = native.screen(APP)
                _, _, fresh_secret = split_fields(fresh)
                if fresh_secret is not None:
                    break
                time.sleep(.1)

        # Always bind the password field from a fresh snapshot. Tapwright's
        # type_text will focus it and verify the focus before sending keys.
        send_field(password, lambda account, secret, items: secret, replace=True)
        try:
            native.call(native.session.dismiss_keyboard(), 8, sending=True)
        except AdapterError:
            pass
        screen = native.screen(APP)
        consent_words = tuple(step.get("consent_words", []))
        if consent_words:
            controls = [c for c in screen.items if c.enabled and not c.selected and
                        any(word in c.label for word in consent_words)]
            checkboxes = [c for c in controls if any(self._role_matches(c.role, role)
                                                     for role in {"checkbox", "switch", "toggle"})]
            controls = checkboxes or controls
            if len(controls) == 1:
                native.send("tap", controls[0], None)
                time.sleep(.3)
        submit_labels = set(step.get("submit_labels", []))
        submit_roles = step.get("submit_roles")
        submit = [c for c in screen.items if c.enabled and
                  c.label.strip() in submit_labels and
                  (not submit_roles or any(self._role_matches(c.role, expected)
                                           for expected in submit_roles))]
        if not submit:
            # The keyboard dismissal and the login button can be separated by
            # one native layout pass. Re-observe instead of immediately
            # converting that pass into a target failure.
            deadline = time.monotonic() + 3
            while not submit and time.monotonic() < deadline:
                time.sleep(.3)
                screen = native.screen(APP)
                submit = [c for c in screen.items if c.enabled and
                          c.label.strip() in submit_labels and
                          (not submit_roles or any(self._role_matches(c.role, expected)
                                                   for expected in submit_roles))]
        if len(submit) != 1:
            raise AdapterError(ErrorCode.TARGET, f"启动步骤 {step.get('id', step.get('kind'))} 登录按钮无法唯一确定")
        native.send("tap", submit[0], None)
        return True

    @classmethod
    def _password_form_present(cls, screen):
        def is_input(item):
            return (getattr(item, "raw_enabled", item.enabled) and
                    any(cls._role_matches(item.role, expected)
                        for expected in ("input", "textField", "secureTextField")))

        fields = [c for c in screen.items if is_input(c)]
        if len(fields) < 2:
            return False
        return any(getattr(c, "secure", False) or
                   "securetext" in cls._normalize_role(c.role) or
                   "password" in cls._normalize_role(c.role) or
                   "密码" in f"{c.label} {getattr(c, 'placeholder', '')}"
                   for c in fields)

    def _startup_step_already_satisfied(self, screen, step):
        """Allow a login flow to resume when the app is already on its form."""
        kind = step.get("kind")
        if kind != "tap_if_present":
            if kind == "tap_unique_if_present" and self._password_form_present(screen):
                return True
            return False
        if self._password_form_present(screen) and step.get("id") in {
                "open_login_entry", "switch_to_password_login"}:
            return True
        return False

    def _tap_first_card_if_present(self, screen, step):
        headers = {str(v).strip() for v in step.get("headers", [])}
        if not headers or not any(c.label.strip() in headers for c in screen.items):
            return False
        width, height = screen.size
        ratio = float(step.get("min_width_ratio", .55))
        allowed = {"cell", "button", "text", "statictext"}
        cards = [c for c in screen.items if c.enabled and c.role.lower() in allowed
                 and c.label.strip() not in headers and c.rect[1] > height * .12
                 and c.rect[2] >= width * ratio]
        if not cards:
            raise AdapterError(ErrorCode.TARGET, f"启动步骤 {step.get('id', step.get('kind'))} 没有可点击卡片")
        card = min(cards, key=lambda c: (c.rect[1], c.rect[0], -c.rect[2]))
        self._active().send("tap", card, None)
        return True

    def assert_app_ready(self):
        """Confirm that the app is foregrounded and has a stable native tree."""
        if self._active().front() != APP:
            raise AdapterError(ErrorCode.DENIED, "学什么未在前台")
        screen = self._startup_screen()
        if screen is None or screen.alert:
            raise AdapterError(ErrorCode.TIMEOUT, "App 页面尚未稳定")
        return screen

    def check_login(self):
        """Check login state through the real 我的 page, then return home."""
        screen = self.assert_app_ready()
        # The app can reopen directly on the native password form after a
        # previous interrupted run or an iOS AutoFill restore. In that state
        # there is no 我的 tab to tap; the login case should resume at its own
        # form instead of being blocked by the login-state probe.
        if identify(screen) == "login" or self._password_form_present(screen):
            return False
        if not any(item.label.strip() == "我的" for item in screen.items):
            raise AdapterError(ErrorCode.TARGET, "未找到我的入口，无法检查登录状态")
        self._tap_startup_control(screen, {"id": "check_login_profile", "labels": ["我的"],
                                           "roles": ["tab", "button"]})
        time.sleep(.8)
        profile = self._startup_screen()
        if profile is None:
            raise AdapterError(ErrorCode.TIMEOUT, "我的页面未稳定")
        profile_labels = {item.label.strip() for item in profile.items if item.label}
        logged_in = not bool(self.startup_guard_labels & profile_labels)
        if not logged_in:
            return False
        # Keep the business cases at their common home entry point.
        if any(item.label.strip() == "选课" for item in profile.items):
            self._tap_startup_control(profile, {"id": "check_login_home", "labels": ["选课"],
                                                "roles": ["tab", "button"]})
            time.sleep(.8)
            self.assert_app_ready()
        return True

    def execute_case_setup(self, steps, phone=None, password=None, timeout=180, recover=None):
        """Execute repository-declared, app-specific startup primitives."""
        deadline = time.monotonic() + timeout
        for step in steps:
            kind = step.get("kind")
            while time.monotonic() < deadline:
                try:
                    if self._active().front() != APP:
                        self._accept_system_alert()
                        time.sleep(.4)
                        continue
                except AdapterError as exc:
                    if recover and recover(step, exc):
                        continue
                    if exc.code not in {ErrorCode.STALE, ErrorCode.TIMEOUT, ErrorCode.OFFLINE}:
                        raise
                # Permission prompts can be delivered a moment after the
                # initial startup alert pass. In that window foreground_bundle
                # may still report the app, while the accessibility tree is
                # occupied by SpringBoard's alert. Handle it before treating a
                # missing app page as an observation timeout.
                if self._accept_system_alert():
                    time.sleep(.4)
                    continue
                screen = self._startup_screen()
                if screen is None:
                    time.sleep(.4)
                    continue
                try:
                    if self._startup_step_already_satisfied(screen, step):
                        handled = True
                    elif kind in {"tap_if_present", "tap_unique_if_present"}:
                        handled = self._tap_startup_control(screen, step)
                    elif kind == "dismiss_row_arrow_if_present":
                        handled = self._dismiss_startup_row_arrow(screen, step)
                    elif kind == "password_login_if_present":
                        handled = self._password_login_step(screen, step, phone, password)
                    elif kind == "tap_first_card_if_present":
                        handled = self._tap_first_card_if_present(screen, step)
                    elif kind == "wait_for_labels":
                        labels = {c.label.strip() for c in screen.items if c.label}
                        if set(step.get("labels", [])) <= labels:
                            handled = True
                            break
                        time.sleep(.5)
                        continue
                    else:
                        raise AdapterError(ErrorCode.DENIED, f"未知启动步骤类型：{kind}")
                    if not handled and step.get("required", False):
                        raise AdapterError(ErrorCode.TARGET,
                                           f"启动步骤 {step.get('id', kind)} 未找到目标控件")
                except AdapterError as exc:
                    if recover and recover(step, exc):
                        continue
                    raise
                time.sleep(step.get("settle_seconds", .8))
                break
            else:
                raise AdapterError(ErrorCode.TIMEOUT, f"启动步骤超时：{step.get('id', kind)}")

    def configure_case_setup(self, guards=()):
        """Load repository-declared startup markers used by later guards."""
        self.startup_guard_labels = frozenset(
            str(label).strip() for label in guards if str(label).strip())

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
            self._disconnect()
            last = None
            for attempt in range(3):
                try:
                    # USB enumeration can briefly return no device while the
                    # tunnel is being rebuilt. Refresh the serial before each
                    # attempt instead of reusing a dead tunnel identifier.
                    previous_serial = self.serial
                    if previous_serial:
                        try:
                            self.serial = discover(self.kind)
                        except AdapterError as discovery_error:
                            # Keep one fallback to the last paired UDID. A
                            # short devicectl enumeration gap does not prove
                            # that the USB device disappeared, and the WDA
                            # session may be rebuilt through that tunnel.
                            if discovery_error.code not in {ErrorCode.OFFLINE,
                                                            ErrorCode.TIMEOUT}:
                                raise
                            self.serial = previous_serial
                    return self._connect(key)
                except AdapterError as exc:
                    last = exc
                    if exc.code not in {ErrorCode.OFFLINE, ErrorCode.TIMEOUT,
                                        ErrorCode.TARGET, ErrorCode.STALE} or attempt == 2:
                        raise
                    time.sleep(.8 * (attempt + 1))
            raise last or AdapterError(ErrorCode.OFFLINE)

    def _disconnect(self):
        native, self.native = self.native, None
        if native:
            try:
                native.close()
            except (AdapterError, OSError):
                # A dead USB/WDA line often also makes the close request fail.
                # The old session is already discarded above, so allow the
                # caller to build a fresh tunnel and WDA session.
                pass

    def close(self):
        with self.lock:
            try:
                self._disconnect()
            finally:
                if self.lease:
                    self.lease.__exit__(None, None, None)
                self.lease = self.context = self.latest = self.serial = None
                self.launched = False

    def observe_transition(self):
        return self.observe(visual=True, transition=True)

    def observe_agent(self):
        # Unknown screens are navigable by sight. WebKit is an optional query.
        return self.observe(visual=True)

    def observe(self, *, visual=False, transition=False):
        with self.lock:
            self.latest = None
            self.points.clear()
            screen = self._active().screen(APP)
            sid = uuid4().hex
            width, height = screen.size
            page = identify(screen)
            items = tuple(Element(sid, c.ref, screen_role(c, screen, page), c.enabled and (
                                  not screen.alert or page=="camera" and screen_role(c,screen,page)
                                  in {"camera:discard","camera:limit","camera:continue","camera:confirm"}),
                                  c.label, c.role, c.rect, selected=c.selected)
                          for c in screen.items)
            evidence = {"native"}
            if screen.keyboard:
                evidence.add("keyboard")
            if any(c.label == "我的订单" and c.enabled for c in screen.items):
                evidence.add("my_orders")
            labels = {c.label.strip() for c in screen.items}
            if page == "camera":
                if photo_dialog(screen) == "confirm":
                    evidence.add("photo_confirmation")
                shutters = [e for e in items if e.role=="camera:shutter" and e.actionable]
                if len(shutters)==1:
                    x,y,w,h = shutters[0].rect
                    badges = [c.label for c in screen.items if c.role=="text" and c.label.isdecimal()
                              and c.rect[0]<x and y-15<=c.rect[1]<=y+h/2
                              and all(abs(n-18)<=4 for n in c.rect[2:])]
                    if len(badges)<=1:
                        evidence.add("photos:"+(badges or ["0"])[0])
            if page == "home":
                evidence.update("term:" + c.label for c in screen.items if c.selected
                                and c.label in {"秋季课", "短期班"})
                if "term:短期班" in evidence:
                    items += (Element(sid, "short:scroll", "short:scroll", True, "短期班列表",
                                      "scroll", (0, height*.3, width, height*.55)),)
                for c in screen.items:
                    if c.role == "button" and re.fullmatch(
                            r"(?:[一二三四五六七八九十\d]+年级|[初高][一二三]|幼儿园|幼小衔接|学前班|[大中小]班)", c.label):
                        evidence.add("grade:" + c.label)
            if self.startup_guard_labels & labels:
                evidence.add("login_required")
            if page == "orders":
                if "您还没有待付款订单" in labels:
                    evidence.add("pending_empty")
                if any(c.selected and screen_role(c, screen, page) == "orders:pending" for c in screen.items):
                    evidence.add("pending_selected")
                if "立即支付" in labels:
                    evidence.add("pay_entry")
                if "您还没有任何订单" in labels:
                    evidence.add("orders_empty")
                if any(re.match(r"^(订单(号|编号)[:：]\S+|(?:共\d+个?课程)?"
                                r"(?:(?:应|实)付(?:金额|款)|(?:转班退款|退费|退款)金额)[:：]?[¥￥]?[\d.]+)",
                                re.sub(r"\s", "", label)) for label in labels):
                    evidence.add("order_row")
                if any(c.selected and c.label in {"待付款", "已退费", "已付款"} for c in screen.items):
                    evidence.add("wrong_order_tab")
            self.screen = screen
            snap = Snapshot(self.context, sid, screen.app, page,
                                   frozenset(evidence), items, screen.size,
                                   "portrait" if height >= width else "landscape",
                                   screen.scale, time.time_ns() // 1_000_000)
            snap = project(snap)
            if not transition and snap.page in {"list","detail"} and not screen.alert and not screen.keyboard:
                try:
                    png = self.native.capture()
                    if not visual and page == "list":
                        mode = highlighted_mode(snap,png)
                        if mode:
                            snap = replace(snap,evidence=snap.evidence | {mode,"visual_mode"})
                    point = course_back(snap,png)
                except AdapterError as exc:
                    if exc.code not in {ErrorCode.TARGET,ErrorCode.MISSING,ErrorCode.TIMEOUT,ErrorCode.STALE}:
                        raise
                else:
                    back = Element(sid,"course:back","web:back",True,"返回","button",
                                   (*point,1,1),"visual","header")
                    self.points[back] = point
                    snap = replace(snap,elements=snap.elements+(back,))
            if not transition and snap.page == "service":
                try:
                    service_title(screen)
                    snap = replace(snap, evidence=snap.evidence | {"service_title", "service_input"})
                    point = service_back(snap, screen, self.native.capture())
                except AdapterError as exc:
                    if exc.code not in {ErrorCode.TARGET, ErrorCode.MISSING, ErrorCode.TIMEOUT}:
                        raise
                else:
                    back = Element(sid, "visual:back", "visual:back", True, "返回", "button",
                                   (*point, 1, 1), "visual", "header")
                    self.points[back] = point
                    snap = replace(snap, elements=items + (back,))
            self.latest = snap
            serial = self.serial
        if visual or snap.page != "unknown" or "login_required" in evidence:
            return snap
        # Some H5 lists have no native title. The inspector must not block WDA.
        from .web import inspect_web
        try:
            facts = inspect_web(serial, APP, "unknown", 18000)
        except AdapterError:
            facts = ()
        pages = [f[4:] for f in facts if f.startswith("dom:")]
        with self.lock:
            self._check(sid)
            if len(pages) == 1 and pages[0] != "unknown":
                self._refresh(sid)
                self.latest = replace(snap, page=pages[0])
            return self.latest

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
        # WDA may renumber the same nodes during WebKit inspection.
        if (target is None or target.source=="dom") and replace(fresh,items=()) == replace(self.screen,items=()):
            if tuple(replace(c,ref="") for c in fresh.items) == tuple(replace(c,ref="") for c in self.screen.items):
                self.screen = fresh
                return
        # The H5 list renders its cards as Web Inspector attaches. Discarding a
        # complete document just because its skeleton vanished loses the first
        # usable observation. This exception is read-only: dispatch rechecks
        # against the settled tree and still expires old DOM targets.
        if (target is None and self.latest.page == "list" and identify(fresh) == "list"
                and self._same_surface(self.screen,fresh)
                and self._list_header(self.screen) == self._list_header(fresh)
                and self._list_header(fresh)):
            self.screen = fresh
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
        if (target and target.role.startswith(("subject:", "tab:我的", "term:", "autumn:", "short:")) and
                self.latest.page == identify(fresh) == "home" and
                replace(fresh, items=()) == replace(self.screen, items=())):
            old = [c for c in self.screen.items if c.ref == target.ref]
            now = [c for c in fresh.items if c.enabled and screen_role(c, fresh) == target.role]
            if len(old) == len(now) == 1 and replace(now[0], ref=old[0].ref) == old[0]:
                return now[0]
        if fresh != self.screen:
            self.latest = None
            raise AdapterError(ErrorCode.STALE, "页面或控件变化")

    @staticmethod
    def _list_header(screen):
        return sorted((c.label,c.selected,c.rect) for c in screen.items
                      if c.label in {"线下面授","在线网课"} or
                      (c.role in {"header","text"} and c.rect[1] < screen.size[1]*.12))

    def screenshot(self, snapshot):
        with self.lock:
            self._check(snapshot.snapshot_id)
            before = self.screen
            image = self.native.capture()
            after = self._active().screen(APP)
            # A rotating banner must not discard a screenshot. Recheck visible privacy
            # markers and layout, without pinning the entire AX tree or its refs.
            if not self._same_surface(before, after):
                raise AdapterError(ErrorCode.STALE, "截图期间页面变化")
            return image

    @staticmethod
    def _same_surface(before, after):
        def surface(s):
            markers = frozenset((i.label, i.rect) for i in s.items
                                if i.role in {"header", "password"} or
                                re.search("登录|密码|验证码|地址|收货人|所在地区|选择学员", i.label))
            return (s.app, s.size, s.scale, s.alert, s.keyboard, identify(s), markers)
        return surface(before) == surface(after)

    def gesture(self, command):
        with self.lock:
            self._check(command.snapshot_id)
            snap = self.latest
            tool, points = command.tool, command.points
            arity = {"tap":2, "long_press":2, "double_tap":2, "swipe":4, "input":2,
                     "back":0, "hide_keyboard":0}
            if (self.uncertain or arity.get(tool) != len(points) or
                    any(not math.isfinite(v) or not 0 <= v < snap.viewport[i % 2]
                        for i,v in enumerate(points)) or
                    (tool in {"long_press","swipe"} and not 100 <= command.duration_ms <= 3000) or
                    (tool == "input" and (not command.text or not command.text.isprintable()))):
                raise AdapterError(ErrorCode.DENIED)
            fresh = self._active().screen(APP)
            if not self._same_surface(self.screen, fresh):
                raise AdapterError(ErrorCode.STALE)
            self.latest = None
            start = time.monotonic()
            try:
                self.native.gesture(command)
            except AdapterError as exc:
                self.uncertain = exc.code == ErrorCode.UNKNOWN
                raise
            return ActionReceipt(uuid4().hex, True, True, command.snapshot_id, None,
                                 round((time.monotonic()-start)*1000))

    def list_webviews(self, snapshot, timeout_ms):
        from .web import inspect_web
        with self.lock:
            self._check(snapshot.snapshot_id)
            serial = self.serial
        return inspect_web(serial, APP, "__inventory__", timeout_ms)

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
            previous = self.screen
            self._refresh(snapshot.snapshot_id)
            if self.latest is not snapshot:
                raise AdapterError(ErrorCode.STALE)
            if previous != self.screen:
                # AX refs from the original observation may have been reused.
                native = tuple(Element(snapshot.snapshot_id,c.ref,screen_role(c,self.screen,snapshot.page),
                                       c.enabled and not self.screen.alert,c.label,c.role,c.rect,
                                       selected=c.selected) for c in self.screen.items)
                snapshot = replace(snapshot,elements=native)
            if snapshot.page == "unknown":
                pages = [f[4:] for f in evidence if f.startswith("dom:")]
                if len(pages) == 1:
                    snapshot = replace(snapshot, page=pages[0])
            visual = {e: p for e, p in self.points.items() if e.role == "visual:back"}
            self.points = visual | web_targets(snapshot, evidence, self.screen)
            facts = frozenset(f for f in evidence if not f.startswith(("control:", "caption:")))
            base = snapshot.evidence
            items = snapshot.elements
            if snapshot.page in {"list","detail"}:
                # Do not mix two independent card rankings, or bind the same button twice.
                if snapshot.page == "list" and any(v.startswith("cards:") for v in facts):
                    base = frozenset(v for v in base if not v.startswith(("card:", "cards:", "first_y:")))
                if "native_class" in base and any(v.startswith("class:") for v in facts):
                    native = [json.loads(v[6:]) for v in base if v.startswith("class:")]
                    web = [json.loads(v[6:]) for v in facts if v.startswith("class:")]
                    if native != web:
                        raise AdapterError(ErrorCode.STALE, "原生与 DOM 班级不一致")
                    base = frozenset(v for v in base if not v.startswith("class:"))
                items = tuple(e for e in items if not e.role.startswith("web:"))
            self.latest = replace(snapshot, evidence=base | facts,
                                  elements=items + tuple(e for e in self.points if e not in visual))
            self.web_at = time.monotonic()
            return self.latest

    def _send(self, target, action, value=None):
        with self.lock:
            self._check(target.snapshot_id)
            if self.uncertain or not target.actionable or target not in self.latest.elements:
                raise AdapterError(ErrorCode.DENIED)
            rebound = self._refresh(target.snapshot_id, target)
            if target.role == "short:scroll":
                if action != "scroll" or value != "down" or "term:短期班" not in self.latest.evidence:
                    raise AdapterError(ErrorCode.DENIED)
                width, height = self.latest.viewport
                self.latest = None
                start = time.monotonic()
                self.native.scroll_list((width*.5, height*.57, height*.65), value)
                return ActionReceipt(uuid4().hex, True, True, target.snapshot_id, None,
                                     round((time.monotonic()-start)*1000))
            if target in self.points:
                if target.role == "visual:back":
                    if (value != "detail" or service_back(self.latest, self.screen, self.native.capture())
                            != self.points[target]):
                        raise AdapterError(ErrorCode.STALE)
                elif target.ref == "course:back":
                    if course_back(self.latest,self.native.capture()) != self.points[target]:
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
                        if target.role == "web:capture" or target.role.startswith("web:photo_"):
                            time.sleep(.6)
                            if self.native.front() != APP:
                                self.native.camera_prompt()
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
                if target.role == "video:camera":
                    time.sleep(.6)
                    if self.native.front() != APP:
                        self.native.camera_prompt()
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
               "detail": {"back", "diagnose", "dialog_service", "dialog_consult", "notice_close", "abandon",
                          "footer_service", "map", "cart", "add", "replace"},
               "cart": {"manage","select_all","delete","clear","checkout","choose","back"},
               "order": {"coupon","address","pay","back"},
               "learning": {"courses"}, "courses": {"back"}, "lessons": {"back"},
               "topic": {"back"}, "practice": {"back", "capture"},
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
            indexed = {"list": "candidate", "courses": "course", "lessons": "expand|exercise",
                       "topic": "photo|video", "order": "method", "cart": "check|detail"}.get(snapshot.page)
            if name not in allowed.get(snapshot.page, ()) and not (
                    indexed and re.fullmatch(rf"({indexed})_\d+", name)):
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
