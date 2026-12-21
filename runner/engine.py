"""Execute bounded navigation intents; checks never receive a driver."""
import json
import time
from uuid import uuid4

from assertions.business import check, fact, match_card, need, verify
from device.contract import AdapterError, ErrorCode
from device.queue import Checkpoint, NavigationQueue, Owner
from .schema import ACTIONS
from .service import observe_service


class Attempt:
    def __init__(self, flow, adapter, context, run_id, ledger, events, timeout=25000):
        self.flow, self.events, self.timeout = flow, events, timeout
        self.attempt_id = uuid4().hex
        self.queue = NavigationQueue(adapter, context, run_id, self.attempt_id, flow.bindings,
                                     ledger=ledger, case_id=flow.id)
        self.node = "entry"
        self.original = self.snap = self.ticket = None
        self.sent = False
        self.confirmed = []
        self.checkpoint = None

    def log(self, kind, **details):
        self.events(kind, case=self.flow.id, attempt=self.attempt_id, node=self.node, **details)

    def record_failure(self, exc):
        nodes = {n["id"]: n for n in self.flow.nodes}
        order = ["entry", *nodes, *self.flow.finish, "end"]
        checks = nodes.get(self.node, {}).get("expect", [])
        checks = (checks,) if isinstance(checks, str) else tuple(checks)
        original = self.original
        bindings = self.flow.bindings
        # A composite search may have sent a navigation command without ever
        # finding a class. Its intermediate cursor cannot advance the case.
        def recheck(snap):
            def available(intent):
                return sum(e.actionable and e.role == bindings[intent].role for e in snap.elements) == 1

            if not checks or exc.code == ErrorCode.UNKNOWN or "login_required" in snap.evidence:
                return False
            try:
                return all(check(name, snap, original, available) for name in checks)
            except AdapterError:
                return False

        target = order[order.index(self.node) + 1]
        self.checkpoint = Checkpoint(self.node, target, self.sent, recheck)
        self.log("checkpoint", confirmed=self.confirmed, intent=self.intent, next_node=target,
                 checks=checks, sent=None if exc.code == ErrorCode.UNKNOWN else self.sent,
                 error=exc.code, reason=str(exc), snapshot=self.snap.snapshot_id if self.snap else None)

    def available(self, intent, index=None):
        role = self.flow.bindings[intent].role.replace("{index}", str(index))
        return sum(e.role == role and e.actionable for e in self.snap.elements) == 1

    def observe(self, page=None):
        for _ in range(8):
            self.ticket, self.snap = self.queue.observe(Owner.SCRIPT)
            snap = self.snap
            if snap.foreground != snap.context.app_id:
                raise AdapterError(ErrorCode.DENIED, "离开被测应用")
            need(snap.page != "alert" and "login_required" not in snap.evidence, "请完成授权或登录")
            ready = page is None or snap.page == page
            if page == "orders":
                ready &= bool({"orders_empty", "order_row"} & snap.evidence)
            if page == "service":
                ready &= self.available("back_to_original_class")
            if ready:
                return self.ticket, snap
            time.sleep(.4)
        if self.snap.page != page:
            raise AdapterError(ErrorCode.PAGE, f"预期 {page}，实际 {self.snap.page}")
        raise AdapterError(ErrorCode.MISSING, f"{page} 页面证据不完整")

    def read(self, page):
        self.observe(page)
        if page in {"list", "detail"}:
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
        if page == "list":
            check("art_course_list", self.snap, None, self.available)

    def send(self, intent, destination, index=None):
        self.intent, self.sent = intent, False
        old = self.ticket
        offset = len(self.queue.events)
        self.log("dispatch", intent=intent, page=self.snap.page, index=index, snapshot=old.snapshot_id)
        try:
            self.ticket, self.snap = self.queue.execute(old, self.node, intent, index=index)
        finally:
            for event in self.queue.events[offset:]:
                receipt = event.receipt
                self.sent |= event.kind == "sent"
                self.log("command", intent=intent, state=event.kind, error=event.error,
                         owner=old.owner, session_epoch=old.context.session_epoch,
                         receipt=receipt.action_id if receipt else None,
                         elapsed_ms=receipt.elapsed_ms if receipt else None)
        if destination in {"list", "detail"}:
            time.sleep(.8)
        self.read(destination)

    def candidates(self):
        rows = [json.loads(e[5:]) for e in self.snap.evidence if e.startswith("card:")]
        need(len(rows) == int(fact(self.snap, "cards")) and len({r[0] for r in rows}) == len(rows),
             "无法唯一识别候选课程")
        return sorted(rows)

    def find_course(self):
        visited, codes = set(), set()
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
                        return
                    codes.add(identity[1])
                    self.send("leave_detail", "list")
                    need(fact(self.snap, "mode") == mode and rows == self.candidates(), "列表内容已变化")
                if not self.available("next_cards"):
                    break
                previous = fact(self.snap, "first_y")
                self.send("next_cards", "list")
                if fact(self.snap, "first_y") == previous:
                    break
        raise AdapterError(ErrorCode.MISSING, "已检查候选，未找到可诊断课程")

    def run(self):
        self.intent = None
        self.log("start", rules=self.flow.rules, suite=self.flow.suite)
        try:
            self.observe()
            if self.snap.page in self.flow.entry:
                intent = self.flow.entry[self.snap.page]
                self.send(intent, self.flow.bindings[intent].expected_parent)
            for node in self.flow.nodes:
                self.node, self.intent, self.sent = node["id"], node["action"], False
                destination, _ = ACTIONS[self.intent]
                if self.intent == "open_eligible_diagnosis_course":
                    self.find_course()
                elif self.intent == "open_profile" and self.snap.page == "mine":
                    self.observe("mine")
                else:
                    if self.intent == "open_art_subject_from_home":
                        self.grade = fact(self.snap, "grade")
                    self.send(self.intent, destination)
                checks = node["expect"] if isinstance(node["expect"], list) else [node["expect"]]
                for name in checks:
                    result = check(name, self.snap, self.original, self.available)
                    self.log("assertion", check=name, result=result, page=self.snap.page,
                             snapshot=self.snap.snapshot_id)
                self.confirmed.append(self.node)
            for intent in self.flow.finish:
                self.node = intent
                self.send(intent, self.flow.bindings[intent].expected_parent)
                self.confirmed.append(intent)
        except AdapterError as exc:
            self.record_failure(exc)
            status = "FAIL" if exc.code == ErrorCode.ASSERTION else "BLOCKED"
        else:
            status = "PASS"
        self.log("result", status=status)
        return status
