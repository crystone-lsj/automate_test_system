"""Execute bounded navigation intents; checks never receive a driver."""
import json
from dataclasses import replace
import time
from uuid import uuid4

from assertions.business import check, fact, identity, match_card, need, verify
from assertions import state
from assertions.evidence import cards, combine
from assertions.verifier import guard, verdict, search_step
from device.contract import AdapterError, ErrorCode
from device.queue import Checkpoint, NavigationQueue, Owner
from .schema import ACTIONS
from . import homework, checkout
from pathlib import Path

DOM = {'list','detail','courses','lessons','practice','topic','cart','order'}
from .service import observe_service
from .recovery import Session
from . import runtime
from .tools import locate, resolve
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
        self.before = None
        self.intent = None
        self.verdict = {}
        self.sources = ()
        self.baseline = None
        self.dom_error = None
        self.private_transition = False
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
        if not self.before or self.before["node"] != self.node:
            self.before = runtime.capture(self)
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
        return self.assess(snap)["state"] == "satisfied"

    def assess(self, snap, *, completed=None, preview=False):
        """The queue may call this repeatedly. Never mutate the case or bind evidence here."""
        sent = self.sent if completed is None else completed
        if self.terminal or (not preview and snap is not self.snap) or snap.foreground != snap.context.app_id:
            return verdict("blocked", reason="无有效检查点或前台已切换")
        issue = guard(snap)
        if issue:
            return issue
        name = self.intent
        try:
            if not self.intent:
                need(self.node == "entry", "缺少目标")
            elif not sent:
                binding = self.bindings.get(self.intent)
                need(not self.exploring() and binding and snap.page == binding.page and
                     self.available(self.intent,self.index), "原操作入口未恢复")
                if self.intent in ("enter_customer_service","request_diagnosis"):
                    need(self.original, "缺少原班级")
                    verify(identity(snap) == self.original[:2], "接管期间班级已变化")
                if self.intent == "back_to_original_class":
                    check("service_ready",snap,self.original,self.available)
            else:
                if snap.page != self.destination:
                    return verdict("off_path", expected=self.destination, actual=snap.page)
                if self.intent == "enter_customer_service":
                    need(self.service_via_dialog, "缺少从诊断弹窗进入客服的证据")
                if self.baseline:
                    self.verify_change(snap)
                if search_step(self,snap):
                    pass
                elif self.intent == "course_card" and self.before:
                    rows = [json.loads(v[5:]) for v in self.before["identity"]["source"]
                            if v.startswith("card:")]
                    need(len(rows)==1,"缺少来源课程")
                    mode = next((v[5:] for v in self.before["identity"]["source"]
                                 if v.startswith("mode:")), None)
                    _,title,code,_ = rows[0]
                    if hasattr(self,"grade") and mode in {"在线网课","线下面授"}:
                        match_card(snap,self.grade,mode,title,code)
                    else:
                        full,number = identity(snap)
                        verify(title and title in full and (not code or code==number),"来源课程不匹配")
                elif self.intent == "scroll_short":
                    need("term:短期班" in snap.evidence, "未停在短期班区域")
                else:
                    for name in self.checks:
                        self.verify(name,snap)
            return verdict("satisfied", phase="after" if sent else "before")
        except AdapterError as err:
            return verdict("mismatch" if err.code == ErrorCode.ASSERTION else "missing",
                        check=name, reason=str(err))

    def verify(self, name, snap):
        issue = guard(snap)
        need(not issue, issue["reason"] if issue else "")
        if name == "service_ready" and self.intent == "enter_customer_service":
            need(self.service_via_dialog, "缺少从诊断弹窗进入客服的证据")
        if self.business:
            return self.business.check(name,snap)
        return check(name,snap,self.original,self.available_for_check)

    def available_for_check(self, name):
        return self.available(name) or (name == "enter_customer_service"
                                        and sum(e.actionable and e.role == "web:dialog_consult"
                                                for e in self.snap.elements) == 1)

    def refresh_agent(self, *, query=None):
        self.observe(owner=Owner.AGENT)
        page = self.snap.page
        self.dom_error = None
        # Only this local privacy veto may require WebKit before taking an image.
        self.private_transition = bool(page == "order" or (page == "unknown" and
            (self.private_transition or self.before and self.before["page"] in
             {"order","address","address_form"})))
        if self.private_transition:
            self.inspect_controls()
            if "dom:order" in self.snap.evidence and "address_view" not in self.snap.evidence:
                self.private_transition = False

    def needs_dom(self, result):
        s = self.snap
        if result["state"] in {"conflict","obstructed","blocked"}:
            return False
        if s.page == "list" and self.destination == "list":
            if (self.intent in {"open_art_subject_from_home","mode_online","mode_offline",
                                "next_cards","leave_detail"} and "list_empty" not in s.evidence
                    and not any(v.startswith("card:") for v in s.evidence)):
                return True
        if s.page == "detail" and self.intent in {"enter_customer_service","request_diagnosis",
                                                   "abandon_diagnosis"}:
            if not any(v.startswith("class:") for v in s.evidence) or not self.available_for_check(self.intent):
                if not self.sent or self.intent == "enter_customer_service":
                    return True
        if (self.sent or self.probing) and s.page in {self.destination,"unknown"}:
            return result["state"] in {"missing","off_path","mismatch"} and self.destination in DOM | {"service"}
        return (not self.exploring() and not self.sent and self.intent in self.bindings
                and s.page in {"unknown", self.bindings[self.intent].page}
                and result["state"] == "missing")

    def pin_evidence(self, reading):
        raw = self.snap
        joined = combine(raw,reading)
        if joined is not raw:
            self.snap = self.queue.annotate(self.ticket,raw,joined)
        self.commit_action()

    def inspect_controls(self, *, explicit=False):
        if not explicit and self.snap.page not in DOM | {"unknown", "service"}:
            return
        if any(f.startswith("dom:") for f in self.snap.evidence):
            return
        try:
            # Reconnecting the inspector on a physical iPad can take >10s.
            limit = min(14000,self.timeout) if self.ticket.owner == Owner.AGENT else self.timeout
            self.snap = self.queue.observe_webview(self.ticket, limit)
        except AdapterError as exc:
            if exc.code == ErrorCode.STALE and self.ticket.owner == Owner.AGENT:
                self.observe(owner=Owner.AGENT)
            elif exc.code not in {ErrorCode.MISSING, ErrorCode.TIMEOUT, ErrorCode.PAGE, ErrorCode.TARGET}:
                raise
            self.dom_error = exc.code.value
            self.log("dom_unavailable", error=exc.code, detail=str(exc))
            return exc.code.value

    def recover(self, exc):
        self.resumed = False
        self.record_failure(exc)
        self.recoveries += 1
        if not self.session.recover(self, exc):
            raise exc

    def observe(self, page=None, *, owner=Owner.SCRIPT):
        # Both owners must wait through the native-to-WebView transition.
        # A loading view is not a new navigation decision or a recorded target.
        deadline = time.monotonic() + (30 if page in DOM else 15 if page == "service" else 6)
        reconnects = 0
        for _ in range(24):
            try:
                self.ticket, self.snap = self.queue.observe(owner)
            except AdapterError as exc:
                # A dead WDA/USB session is recoverable before an action is
                # sent. Rebuild the native session and obtain a fresh ticket.
                # Agent recovery remains responsible for unknown action
                # outcomes and for any page that still cannot be observed.
                if owner == Owner.SCRIPT and exc.code == ErrorCode.OFFLINE and reconnects < 2:
                    reconnects += 1
                    old_epoch = self.ticket.context.session_epoch if self.ticket else None
                    try:
                        self.ticket, self.snap = self.queue.reconnect(Owner.SCRIPT)
                    except AdapterError as reconnect_error:
                        self.log("device_reconnect_failed", phase="observe",
                                 retry=reconnects, error=reconnect_error.code,
                                 reason=str(reconnect_error))
                        raise
                    self.log("device_reconnected", phase="observe", retry=reconnects,
                             previous_epoch=old_epoch,
                             session_epoch=self.ticket.context.session_epoch)
                    continue
                raise
            self.sources = ("native",)
            snap = self.snap
            if snap.foreground != snap.context.app_id:
                raise AdapterError(ErrorCode.DENIED, "离开被测应用")
            # Script observation is strict. Agent observation must be broad
            # enough to see and recover an app login form or unknown overlay.
            if owner == Owner.SCRIPT:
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
        if page == "detail" and not self.business and "native_class" in self.snap.evidence and (
                "diagnosis_dialog" in self.snap.evidence or "dialog_absent" in self.snap.evidence):
            return
        if page == "list" and not self.business:
            if "visual_mode" in self.snap.evidence:
                self.sources = ("local_vision","native")
            if not self.checks:
                return
            if (self.flow.document["fixture"]["id"]=="eligible_art_course"
                    and "visual_mode" in self.snap.evidence and any(v.startswith("card:") for v in self.snap.evidence)):
                check("art_course_list", self.snap, None, self.available)
                return
        if page in DOM:
            for retry in range(2):
                try:
                    self.snap = self.queue.observe_webview(self.ticket, self.timeout)
                    self.sources = ("native","dom")
                    break
                except AdapterError as exc:
                    if retry or exc.code != ErrorCode.STALE:
                        raise
                    self.observe(page)
        elif page == "service" and not self.session.strict:
            observe_service(self.queue, self.ticket, self.timeout, lambda: self.observe("service"),
                            lambda **kw: self.log("observation", **kw))
            self.observe(page)
        if page == "list" and self.flow.document["fixture"]["id"] == "eligible_art_course":
            check("art_course_list", self.snap, None, self.available)

    def verify_change(self, snap):
        before = self.baseline
        need(self.sent and self.intent == before.intent, "未确认写入来源")
        before.after(snap)
        if self.intent in homework.WRITES:
            b = self.business
            verify((*b.bound,b.exercise,b.question)==before.identity,"提交前后作业身份不一致")
            b.check(homework.STEPS[self.intent][1],snap)

    def send(self, intent, destination, index=None):
        self.probing = False
        self.intent, self.destination, self.index, self.sent = intent, destination, index, False
        self.before = runtime.capture(self)
        self.baseline = None
        reconnects = 0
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
                if self.baseline:
                    self.verify_change(self.snap)
                return
            except AdapterError as exc:
                # OFFLINE here means the transport failed before NavigationQueue
                # received a sent receipt. The queue consumed the stale ticket,
                # so reconnect and reacquire the page before retrying the same
                # script action. UNKNOWN is deliberately excluded because its
                # business effect cannot be determined safely.
                if not self.sent and exc.code == ErrorCode.OFFLINE and reconnects < 2:
                    reconnects += 1
                    old_epoch = self.ticket.context.session_epoch if self.ticket else None
                    try:
                        self.ticket, self.snap = self.queue.reconnect(Owner.SCRIPT)
                    except AdapterError as reconnect_error:
                        self.log("device_reconnect_failed", phase="send",
                                 intent=intent, retry=reconnects,
                                 error=reconnect_error.code,
                                 reason=str(reconnect_error))
                    else:
                        self.log("device_reconnected", phase="send", intent=intent,
                                 retry=reconnects, previous_epoch=old_epoch,
                                 session_epoch=self.ticket.context.session_epoch)
                        continue
                self.recover(exc)
                if self.sent:
                    return

    def observe_intermediate(self):
        self.observe()
        if self.snap.page in DOM:
            self.inspect_controls()

    def replay_repairs(self):
        while self.trace and self.trace.saved is not None:
            row = self.trace.peek()
            if (row.get("repair") != self.intent or row.get("node") != self.node or
                    row.get("phase") != ("after" if self.sent else "before")):
                return
            spec = row["gesture"]
            if row["before"] != signature(self.snap) or spec.get("source") == "dom":
                self.inspect_controls()
            need(signature(self.snap)==row["before"], "回放起点不匹配")
            command = self.replay_command(spec)
            need(not command.binding.write and (command.primary or not self.ready(self.snap)),
                 "回放的恢复动作与当前页面不符")
            self.navigate(command)
            if row["after"][0] == self.destination:
                self.read(self.destination)
            else:
                self.observe_intermediate()
            self.commit_action()

    def replay_command(self, spec):
        request = {k:spec[k] for k in ("tool","points","duration_ms")}
        element = None
        if spec["anchor"]:
            current = locate(self.snap,spec["anchor"])
            if spec["tool"] == "tap_element":
                element = current
                request["ref"] = str(self.snap.elements.index(current))
            elif spec["tool"] == "tap" and current.rect:
                x,y,w,h = current.rect
                width,height = self.snap.viewport
                request["points"] = [(x+w/2)*1000/width,(y+h/2)*1000/height]
        elif spec["tool"] not in {"swipe","back","hide_keyboard"}:
            raise AdapterError(ErrorCode.DENIED,"缺少可验证的回放目标")
        command = resolve(self,request,element=element)
        need(command.selector == spec["anchor"], "回放坐标与目标不符")
        # Compare the logical recording; the Gesture carries the live point.
        return replace(command,points=tuple(spec["points"]))

    def commit_action(self):
        if (self.probing and not self.sent and self.snap.page == self.destination and
                self.intent not in checkout.WRITES | homework.WRITES and
                self.intent not in {"enter_customer_service", "course_card", "next_cards",
                                    "mode_online", "mode_offline"}):
            # A different, live entry may have reached the same business goal.
            # For same-page steps the original evidence must change too.
            self.sent = self.assess(self.snap,completed=True)["state"] == "satisfied"
            if self.sent and self.before:
                self.before["sent"] = True
        if self.sent:
            self.probing = False
        if (self.pending and self.destination == "service" and self.snap.page in {"service","unknown"}
                and not self.ready(self.snap)):
            return
        if self.pending:
            row, self.pending = self.pending, None
            self.trace.append(row, self.snap)

    def navigate(self, choice):
        if choice.primary and self.intent in {"enter_customer_service", "request_diagnosis"}:
            need(self.original, "缺少原班级")
            verify(identity(self.snap) == self.original[:2], "接管期间班级已变化")
        self.dispatch(choice.intent, None, primary=choice.primary, repair=True, live=choice)
        time.sleep(.5)

    def dispatch(self, intent, index, *, primary, repair=False, live=None):
        if primary and self.intent in checkout.WRITES | homework.WRITES:
            need(not self.sent,"写入已发出，等待复核")
            self.baseline = state.capture(self)
        old = self.ticket
        source = self.snap.page
        offset = len(self.queue.events)
        self.log("dispatch", intent=intent, page=self.snap.page, index=index, snapshot=old.snapshot_id,
                 owner=old.owner, before=signature(self.snap))
        row = self.trace.action(self, intent, index, repair, live) if self.trace else None
        target = (live.binding, live.element) if live else None
        replay_command = None
        if self.trace and self.trace.saved is not None and row and row.get("gesture") and not live:
            spec = row["gesture"]
            need(signature(self.snap)==row["before"], "回放起点不匹配")
            replay_command = self.replay_command(spec)
            target = (replay_command.binding, replay_command.element)
        try:
            self.ticket, self.snap = self.queue.execute(old, self.node, intent, index=index, live=target,
                object_key=self.write_object if primary else None,
                replay=bool(target and old.owner == Owner.SCRIPT and self.trace and self.trace.saved is not None))
        finally:
            for event in self.queue.events[offset:]:
                receipt = event.receipt
                if event.kind == "sent":
                    self.sent |= primary
                    if source in {"order","address","address_form"}:
                        self.private_transition = True
                    if primary and self.before:
                        self.before["sent"] = True
                    if primary and self.intent in {"required_task","optional_task"}:
                        self.business.source_clicked = True
                    if self.intent == "enter_customer_service" and source != "service":
                        # A previous click from the dialog cannot certify a later
                        # visit through a footer or another unrelated entrance.
                        self.service_via_dialog = primary and (not live or live.via_dialog)
                    self.probing = bool(live and not primary)
                    if self.intent in {"required_task","optional_task"} and not primary:
                        self.business.source_clicked = False
                    self.pending = row
                self.path.append(dict(node=self.node, intent=intent, owner=old.owner,
                                      state=event.kind, effect=live.effect if live else None,
                                      error=event.error, page=source))
                self.log("command", intent=intent, state=event.kind, error=event.error,
                         owner=old.owner, session_epoch=old.context.session_epoch,
                         receipt=receipt.action_id if receipt else None,
                         elapsed_ms=receipt.elapsed_ms if receipt else None)

    def candidates(self):
        return cards(self.snap)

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
                    if identity[1] not in codes and (self.available("request_diagnosis") or
                                                      "diagnose_visible" in self.snap.evidence):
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
        self.baseline = None
        self.node, self.intent, self.sent = node["id"], node["action"], False
        self.destination, _ = ACTIONS[self.intent]
        self.index = None
        self.before = runtime.capture(self)
        self.probing = False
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
                     snapshot=self.snap.snapshot_id, sources=self.sources)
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
                if self.exploring():
                    self.recover(AdapterError(ErrorCode.MISSING, "指定节点无脚本路径，按原断言探索"))
                elif isinstance(self.business,homework.Homework):
                    self.business.run(self.intent)
                elif self.intent == "open_eligible_diagnosis_course":
                    self.find_course()
                elif self.intent in {"first_course", "map_course"}:
                    self.science_detail(self.intent == "map_course")
                elif self.intent == "short_all":
                    for _ in range(3):
                        if self.available("short_all") or not self.available("scroll_short"):
                            break
                        self.send("scroll_short", "home")
                    self.send("short_all", "list")
                elif self.business and (self.intent in checkout.STEPS or self.intent=="select_pending"):
                    self.business.run(self.intent)
                elif self.intent == "open_profile" and self.snap.page == "mine":
                    self.sent = True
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
