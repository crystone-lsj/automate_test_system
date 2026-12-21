"""Execute bounded navigation intents; checks never receive a driver."""
import json
import time
from uuid import uuid4

from assertions.business import check, fact, identity, match_card, need, verify
from device.contract import AdapterError, ErrorCode
from device.queue import Checkpoint, NavigationQueue, Owner
from .schema import ACTIONS
from . import homework, checkout
from pathlib import Path

DOM = {'list','detail','courses','lessons','practice','topic','cart','order'}
from .service import observe_service
from .recovery import Session
from .targets import choices
from .traces import signature


class Attempt:
    def __init__(self, flow, adapter, context, run_id, ledger, events, timeout=25000, session=None, root=None):
        self.flow, self.events, self.timeout = flow, events, timeout
        self.attempt_id = uuid4().hex
        self.session = session or Session()
        self.trace = self.session.trace
        self.bindings = flow.bindings
        root = root or Path("学什么测试用例仓库")
        self.write_object = self.handoff = None
        self.business = (homework.Homework(self,root) if flow.id in homework.PATHS else
                         checkout.Checkout(self,root) if flow.id in checkout.PATHS else None)
        self.path = []
        self.probing = False
        self.service_via_dialog = False
        self.queue = NavigationQueue(adapter, context, run_id, self.attempt_id, self.bindings,
                                     ledger=ledger, case_id=flow.id)
        self.node = "entry"
        self.original = self.snap = self.ticket = None
        self.sent = False
        self.confirmed = []
        self.checkpoint = None
        self.failed = self.resumed = False
        self.terminal = False
        self.pending = None
        self.index = self.destination = None
        self.checks = ()
        self.recoveries = 0

    def log(self, kind, **details):
        self.events(kind, case=self.flow.id, attempt=self.attempt_id, node=self.node, **details)

    def record_failure(self, exc):
        nodes = {n["id"]: n for n in self.flow.nodes}
        order = ["entry", *nodes, *self.flow.finish, "end"]
        checks = nodes.get(self.node, {}).get("expect", [])
        checks = (checks,) if isinstance(checks, str) else tuple(checks)
        target = order[order.index(self.node) + 1]
        if self.node == "entry" or self.intent in ("course_card", "mode_online", "mode_offline",
                                                   "next_cards") or self.node == "detail" and not self.original:
            target = self.node
        self.checkpoint = Checkpoint(self.node, target, self.sent, self.ready)
        self.log("checkpoint", confirmed=self.confirmed, intent=self.intent, next_node=target,
                 checks=checks, sent=None if exc.code == ErrorCode.UNKNOWN else self.sent,
                 error=exc.code, reason=str(exc), snapshot=self.snap.snapshot_id if self.snap else None)

    def available(self, intent, index=None):
        if intent not in self.bindings:
            return False
        role = self.bindings[intent].role.replace("{index}", str(index))
        return sum(e.role == role and e.actionable for e in self.snap.elements) == 1

    def ready(self, snap):
        if (self.failed or self.terminal or snap is not self.snap or snap.foreground != snap.context.app_id
                or snap.page == "alert" or "login_required" in snap.evidence
                or any(e.role in ("notice:close", "web:notice_close") for e in snap.elements)):
            return False
        try:
            if not self.intent:
                return self.node == "entry"
            if not self.sent:
                if self.exploring():
                    return False
                binding = self.bindings.get(self.intent)
                if not binding:
                    return False
                if snap.page != binding.page or not self.available(self.intent, self.index):
                    return False
                if self.intent in ("enter_customer_service", "request_diagnosis"):
                    return identity(snap) == self.original
                if self.intent == "back_to_original_class":
                    check("service_ready", snap, self.original, self.available)
                return True
            if snap.page != self.destination:
                return False
            if self.intent == "enter_customer_service" and not self.service_via_dialog:
                return False
            if self.node == "detail" and self.original is None:
                return "dom:" + snap.page in snap.evidence
            for name in self.checks:
                self.verify(name,snap)
            return True
        except AdapterError as err:
            if err.code == ErrorCode.ASSERTION:
                self.failed = True
            return False

    def verify(self, name, snap):
        if self.business:
            return self.business.check(name,snap)
        return check(name,snap,self.original,self.available_for_check)

    def available_for_check(self, name):
        return self.available(name) or (name == "enter_customer_service"
                                        and sum(e.actionable and e.role == "web:dialog_consult"
                                                for e in self.snap.elements) == 1)

    def refresh_agent(self):
        self.observe(self.destination if self.sent or self.probing else None, owner=Owner.AGENT)
        self.inspect_controls()
        self.commit_action()

    def inspect_controls(self):
        if self.snap.page not in DOM | {"unknown", "service"}:
            return
        if any(f.startswith("dom:") for f in self.snap.evidence):
            return
        if self.snap.page == "service" and self.sent and self.destination == "service":
            return
        try:
            limit = min(8000, self.timeout) if self.snap.page in {"unknown", "service"} else self.timeout
            self.snap = self.queue.observe_webview(self.ticket, limit)
        except AdapterError as exc:
            if exc.code not in {ErrorCode.MISSING, ErrorCode.TIMEOUT, ErrorCode.PAGE, ErrorCode.TARGET}:
                raise
            self.log("dom_unavailable", error=exc.code)

    def recover(self, exc):
        self.failed |= exc.code == ErrorCode.ASSERTION
        self.resumed = False
        self.record_failure(exc)
        self.recoveries += 1
        if self.recoveries > 4 or not self.session.recover(self, exc):
            raise exc

    def observe(self, page=None, *, owner=Owner.SCRIPT):
        # Both owners must wait through the native-to-WebView transition.
        # A loading view is not a new navigation decision or a recorded target.
        deadline = time.monotonic() + (30 if page in DOM else 15 if page == "service" else 6)
        for _ in range(24):
            self.ticket, self.snap = self.queue.observe(owner)
            snap = self.snap
            if snap.foreground != snap.context.app_id:
                raise AdapterError(ErrorCode.DENIED, "离开被测应用")
            need(snap.page != "alert" and "login_required" not in snap.evidence, "请完成授权或登录")
            ready = page is None or snap.page == page
            if page == "orders" and self.intent == "select_pending":
                ready &= ("pending_empty" in snap.evidence or
                          {"pending_selected", "pay_entry", "order_row"} <= snap.evidence)
            elif page == "orders":
                ready &= bool({"orders_empty", "order_row"} & snap.evidence)
            if page == "service":
                ready &= (self.available("back_to_original_class")
                          and {"service_title", "service_input"} <= snap.evidence)
            if ready:
                return self.ticket, snap
            if owner == Owner.AGENT and (snap.page not in ("unknown", page)
                                         or any(e.role == "notice:close" for e in snap.elements)):
                return self.ticket, snap
            if time.monotonic() >= deadline:
                break
            time.sleep(.4)
        if owner == Owner.AGENT:
            return self.ticket, self.snap
        if self.snap.page != page:
            raise AdapterError(ErrorCode.PAGE, f"预期 {page}，实际 {self.snap.page}")
        raise AdapterError(ErrorCode.MISSING, f"{page} 页面证据不完整")

    def read(self, page):
        self.observe(page)
        if page in DOM:
            for retry in range(2):
                try:
                    self.snap = self.queue.observe_webview(self.ticket, self.timeout)
                    break
                except AdapterError as exc:
                    if retry or exc.code != ErrorCode.STALE:
                        raise
                    self.observe(page)
        elif page == "service":
            observe_service(self.queue, self.ticket, self.timeout, lambda: self.observe("service"),
                            lambda **kw: self.log("observation", **kw))
            self.observe(page)
        if page == "list" and self.flow.document["fixture"]["id"] == "eligible_art_course":
            check("art_course_list", self.snap, None, self.available)

    def send(self, intent, destination, index=None):
        self.probing = False
        self.intent, self.destination, self.index, self.sent = intent, destination, index, False
        while True:
            try:
                self.replay_repairs()
                if self.sent:
                    return
                need(not any(e.role in {"notice:close", "web:notice_close"} for e in self.snap.elements),
                     "存在遮挡页面")
                self.dispatch(intent, index, primary=True)
                if destination in DOM or self.business:
                    time.sleep(.8)
                # Replay intermediate pages too, not just the eventual goal.
                if self.trace and self.trace.saved is not None and self.trace.peek()["after"][0] != destination:
                    self.observe_intermediate()
                else:
                    self.read(destination)
                self.commit_action()
                self.replay_repairs()
                need(self.snap.page == destination, "未到达目标页面")
                return
            except AdapterError as exc:
                self.recover(exc)
                if self.sent:
                    return

    def observe_intermediate(self):
        self.observe()
        if self.snap.page in {"detail", "list"}:
            self.snap = self.queue.observe_webview(self.ticket, self.timeout)

    def replay_repairs(self):
        while self.trace and self.trace.saved is not None:
            row = self.trace.peek()
            if (row.get("repair") != self.intent or row.get("node") != self.node or
                    row.get("phase") != ("after" if self.sent else "before")):
                return
            self.inspect_controls()
            matches = [t for t in choices(self).values() if t.selector == row.get("selector")]
            need(len(matches) == 1 and not matches[0].binding.write and
                 (matches[0].primary or not self.ready(self.snap)), "回放的恢复动作与当前页面不符")
            self.navigate(matches[0])
            if row["after"][0] == self.destination:
                self.read(self.destination)
            else:
                self.observe_intermediate()
            self.commit_action()

    def commit_action(self):
        if (self.probing and not self.sent and self.snap.page == self.destination and
                self.intent not in {"enter_customer_service", "course_card", "next_cards",
                                    "mode_online", "mode_offline"}):
            # A different, live entry may have reached the same business goal.
            # For same-page steps the original evidence must change too.
            self.sent = True
            self.sent = self.ready(self.snap)
        self.probing = False
        if self.pending:
            row, self.pending = self.pending, None
            self.trace.append(row, self.snap)

    def navigate(self, choice):
        if choice.intent == "request_diagnosis" or (
                choice.primary and self.intent in {"enter_customer_service", "request_diagnosis"}):
            verify(identity(self.snap) == self.original, "接管期间班级已变化")
        self.dispatch(choice.intent, None, primary=choice.primary, repair=True, live=choice)
        time.sleep(.5)

    def dispatch(self, intent, index, *, primary, repair=False, live=None):
        old = self.ticket
        source = self.snap.page
        offset = len(self.queue.events)
        self.log("dispatch", intent=intent, page=self.snap.page, index=index, snapshot=old.snapshot_id,
                 owner=old.owner, before=signature(self.snap))
        row = self.trace.action(self, intent, index, repair, live) if self.trace else None
        target = (live.binding, live.element) if live else None
        try:
            self.ticket, self.snap = self.queue.execute(old, self.node, intent, index=index, live=target)
        finally:
            for event in self.queue.events[offset:]:
                receipt = event.receipt
                if event.kind == "sent":
                    self.sent |= primary
                    if self.intent == "enter_customer_service" and source != "service":
                        # A previous click from the dialog cannot certify a later
                        # visit through a footer or another unrelated entrance.
                        self.service_via_dialog = primary
                    self.probing = bool(live and not primary)
                    self.pending = row
                self.path.append(dict(node=self.node, intent=intent, owner=old.owner,
                                      state=event.kind, effect=live.effect if live else None,
                                      error=event.error, page=source))
                self.log("command", intent=intent, state=event.kind, error=event.error,
                         owner=old.owner, session_epoch=old.context.session_epoch,
                         receipt=receipt.action_id if receipt else None,
                         elapsed_ms=receipt.elapsed_ms if receipt else None)

    def candidates(self):
        try:
            rows = [json.loads(e[5:]) for e in self.snap.evidence if e.startswith("card:")]
            count = int(fact(self.snap, "cards"))
        except ValueError:
            raise AdapterError(ErrorCode.MISSING, "列表证据格式无效") from None
        need(all(isinstance(r, list) and len(r) == 4 and type(r[0]) is int
                 and isinstance(r[1], str) and (r[2] is None or isinstance(r[2], str))
                 and type(r[3]) is int for r in rows), "课程卡片证据格式无效")
        need(len(rows) == count and len({r[0] for r in rows}) == len(rows),
             "无法唯一识别候选课程")
        return sorted(rows)

    def find_course(self):
        visited, codes = set(), set()
        first_ineligible = False
        first = fact(self.snap, "mode")
        other = "在线网课" if first == "线下面授" else "线下面授"
        for mode in (first, other):
            if mode != first:
                intent = "mode_online" if mode == "在线网课" else "mode_offline"
                need(self.available(intent), "另一授课模式不可用")
                self.send(intent, "list")
                verify(fact(self.snap, "mode") == mode, "授课模式未切换")
            for _ in range(self.flow.max_pages):
                rows = self.candidates()
                if not rows:
                    need("list_empty" in self.snap.evidence, "课程尚未加载")
                    break
                for rank, name, code, position in rows:
                    key = (mode, position)
                    if key in visited or not name or not self.available("course_card", rank):
                        continue
                    need(position >= 0, "课程位置不明")
                    visited.add(key)
                    if code and code in codes:
                        continue
                    self.send("course_card", "detail", rank)
                    identity = match_card(self.snap, self.grade, mode, name, code)
                    if identity[1] not in codes and self.available("request_diagnosis"):
                        self.original = identity
                        self.log("fixture", matched="eligible_art_course",
                                 alternate_mode=mode != first, first_ineligible=first_ineligible)
                        return
                    if mode == first and position == 0 and not self.available("request_diagnosis"):
                        first_ineligible = True
                    codes.add(identity[1])
                    self.send("leave_detail", "list")
                    need(fact(self.snap, "mode") == mode and rows == self.candidates(), "列表内容已变化")
                if not self.available("next_cards"):
                    break
                previous = fact(self.snap, "first_y")
                self.send("next_cards", "list")
                if fact(self.snap, "first_y") == previous:
                    break
        self.log("fixture", missing="eligible_art_course")
        raise AdapterError(ErrorCode.MISSING, "已检查候选，未找到可诊断课程")

    def science_detail(self, find_map):
        mode = fact(self.snap,"mode")
        visited = set()
        for _ in range(6):
            rows = self.candidates()
            for rank, name, code, pos in sorted(rows, key=lambda r: r[3]):
                if pos in visited or (not find_map and pos != 0):
                    continue
                visited.add(pos)
                self.send("course_card", "detail", rank)
                original = match_card(self.snap, self.grade, mode, name, code)
                if not find_map or self.available("open_map"):
                    self.original = (*original, name, code)
                    return
                self.send("leave_detail", "list")
                need(fact(self.snap, "mode") == "线下面授" and rows == self.candidates(), "列表内容已变化")
            if not find_map or not self.available("next_cards"):
                break
            before = fact(self.snap, "first_y")
            self.send("next_cards", "list")
            if fact(self.snap, "first_y") == before:
                break
        raise AdapterError(ErrorCode.MISSING, "没有可核对的地图课程或指定首课")

    def exploring(self, node=None):
        return f"{self.flow.id}:{node or self.node}" in self.session.explore

    def begin_node(self, node):
        self.node, self.intent, self.sent = node["id"], node["action"], False
        self.destination, _ = ACTIONS[self.intent]
        self.index = None
        self.recoveries = 0
        self.checks = node["expect"] if isinstance(node["expect"], list) else [node["expect"]]
        if self.intent in {"open_art_subject_from_home", "autumn_science"}:
            self.grade = fact(self.snap, "grade")

    def confirm(self):
        for name in self.checks:
            need(not any(e.role in {"notice:close", "web:notice_close"} for e in self.snap.elements),
                 "页面仍有遮挡")
            result = self.verify(name,self.snap)
            self.log("assertion", check=name, result=result, page=self.snap.page,
                     via_dialog=self.service_via_dialog if name == "service_ready" else None,
                     snapshot=self.snap.snapshot_id)
        self.confirmed.append(self.node)
        if self.trace:
            self.trace.append(dict(case=self.flow.id, node=self.node, checks=self.checks), self.snap)

    def advance_exploration(self):
        if not (self.sent and self.exploring() and self.exploring(self.checkpoint.next_id)
                and self.ready(self.snap)):
            return False
        self.confirm()
        nodes = self.flow.nodes
        index = next(i for i, n in enumerate(nodes) if n["id"] == self.checkpoint.next_id)
        following = nodes[index+1]["id"] if index+1 < len(nodes) else next(iter(self.flow.finish), "end")
        self.checkpoint = Checkpoint(nodes[index]["id"], following, False, self.ready)
        self.queue.advance(self.ticket, self.checkpoint)
        self.begin_node(nodes[index])
        self.log("advance", owner=Owner.AGENT, intent=self.intent)
        return True

    def run(self):
        self.intent = None
        self.log("start", rules=self.flow.rules, suite=self.flow.suite,
                 revision=self.flow.revision, bindings=self.flow.binding_revision)
        try:
            try:
                self.observe()
            except AdapterError as exc:
                self.recover(exc)
            if self.trace:
                self.trace.start(self.snap)
            if self.snap.page in self.flow.entry:
                intent = self.flow.entry[self.snap.page]
                self.send(intent, self.flow.bindings[intent].expected_parent or "home")
            for node in self.flow.nodes:
                if node["id"] in self.confirmed:
                    continue
                self.begin_node(node)
                if isinstance(self.business,homework.Homework):
                    self.business.run(self.intent)
                elif self.intent == "open_eligible_diagnosis_course":
                    self.find_course()
                elif self.intent in {"first_course", "map_course"}:
                    self.science_detail(self.intent == "map_course")
                elif self.intent == "short_all" and not self.exploring():
                    for _ in range(3):
                        if self.available("short_all") or not self.available("scroll_short"):
                            break
                        self.send("scroll_short", "home")
                    self.send("short_all", "list")
                elif self.business and (self.intent in checkout.STEPS or self.intent=="select_pending"):
                    self.business.run(self.intent)
                elif self.intent == "open_profile" and self.snap.page == "mine":
                    self.sent = True
                elif self.exploring():
                    self.recover(AdapterError(ErrorCode.MISSING, "指定节点无脚本路径，按原断言探索"))
                else:
                    self.send(self.intent, self.destination)
                try:
                    self.confirm()
                except AdapterError as exc:
                    self.recover(exc)
                    self.confirm()
            for intent in self.flow.finish:
                self.node = intent
                self.checks, self.recoveries = (), 0
                self.send(intent, self.flow.bindings[intent].expected_parent or "home")
                self.confirmed.append(intent)
        except AdapterError as exc:
            if self.checkpoint is None or self.checkpoint.node_id != self.node or self.resumed:
                # Search exhaustion and broken fixture invariants have no
                # resumable inner cursor. Keep the observation, never fake a resume.
                self.terminal = True
                try:
                    self.recover(exc)
                except AdapterError:
                    pass
            status = "FAIL" if self.failed or exc.code == ErrorCode.ASSERTION else "BLOCKED"
        else:
            status = "PASS"
        self.log("result", status=status, confirmed=self.confirmed, recovered=self.resumed and status == "PASS")
        return status
