"""Run-scoped memory and incident loop. Only the host owns the device queue."""
from dataclasses import dataclass
from base64 import b64encode
import json
from queue import Empty, Queue
from threading import Thread
import time

from assertions.business import identity
from assertions.evidence import combine
from assertions.verifier import visual_check
from assertions.visual import parse
from device.contract import AdapterError, ErrorCode
from device.queue import Owner
from .traces import digest, signature
from . import runtime
from .tools import READS, anchor, controls, locate, pixels, resolve, same_pixels, validate
from .privacy import clean, frame, login_surface, protected


def safe_document(flow):
    return json.loads(clean(json.dumps(flow.document, ensure_ascii=False)))


def business_context(a, private):
    snap = a.snap
    matches = None
    if a.original and snap.page == "detail":
        try:
            matches = identity(snap) == a.original[:2]
        except AdapterError:
            pass
    return dict(
        destination=a.destination, checks=a.checks, suite=a.flow.suite, card_index=a.index,
        before=runtime.projection(a.before,private), verification=a.verdict,
        checkpoint_sent=a.checkpoint.action_sent, original_class_matches=matches,
        original_object=dict(title=clean(a.original[0]) if not private else "[已隐藏]",
                             class_code="本轮原班号，由宿主精确比对") if a.original else None,
        steps=a.path.copy(), page=snap.page, viewport=snap.viewport, scale=snap.scale,
        orientation=snap.orientation, platform=snap.context.platform, build=snap.context.build,
        facts=runtime.facts(snap) if not private else [])


def fingerprint(snap):
    return digest([signature(snap),snap.viewport,snap.orientation,
                   [(e.label,e.role,e.rect,e.selected) for e in snap.elements]])[:16]


@dataclass
class Observation:
    image: bytes | None
    elements: bool
    private: bool
    key: str


def bounded(client, context, limit, method="choose"):
    result = Queue(maxsize=1)

    def run():
        try:
            result.put(getattr(client,method)(context, limit))
        except AdapterError as exc:
            result.put(exc)
        except Exception:
            result.put(AdapterError(ErrorCode.MISSING, "决策失败"))

    # The worker receives values only, never an adapter or callback.
    Thread(target=run, daemon=True).start()
    try:
        answer = result.get(timeout=limit)
    except Empty:
        raise AdapterError(ErrorCode.TIMEOUT, "模型回复超时，已作废") from None
    if isinstance(answer, AdapterError):
        raise answer
    return answer


class Session:
    def __init__(self, trace=None, planner=None, *, seconds=180, request_seconds=35, max_actions=16,
                 explore=()):
        self.planner = planner
        self.explore = frozenset(explore)
        self.attach(trace)
        self.seconds, self.request_seconds, self.max_actions = seconds, request_seconds, max_actions
        self.history = []
        self.vision_calls = 0
        self.calls = self.tokens = self.incidents = self.operations = self.recovered = 0
        # Kept in memory for the current run only. It is added to model input
        # only while the app's own login form is visible and never to events,
        # traces, checkpoints or replay files.
        self.credentials = None

    def set_credentials(self, phone, password):
        if isinstance(phone, str) and isinstance(password, str) and phone and password:
            self.credentials = (phone, password)

    def attach(self, trace):
        self.trace = trace
        self.strict = bool(trace and trace.replay)
        if trace:
            trace.learning = bool(self.explore)

    def recover(self, a, exc):
        if self.strict:
            a.log("replay_failed", error=exc.code)
            return False
        if self.trace and self.trace.saved is not None:
            self.trace.invalidate()
        self.incidents += 1
        a.queue.takeover(a.checkpoint, exc.code)
        start = time.monotonic()
        a.log("takeover", error=exc.code, incident=self.incidents, owner=Owner.AGENT)
        recent, outcome = [], "未恢复"
        try:
            outcome = self.loop(a, exc, recent, start + self.seconds)
            if outcome:
                self.recovered += 1
                a.log("resume", resume_at=outcome, owner=Owner.SCRIPT, actions=len(recent))
                return True
        except AdapterError as stop:
            outcome = str(stop)
            if stop.code == ErrorCode.ASSERTION:
                a.failed = True
        finally:
            if not a.resumed:
                a.queue.halt()
            self.history.append(dict(case=a.flow.id, node=a.node, error=exc.code.value,
                                     actions=list(recent), restored=a.resumed))
            a.log("handoff_end", restored=a.resumed, reason=outcome, actions=len(recent),
                  elapsed_ms=round((time.monotonic()-start)*1000))
        return False

    def observe_goal(self, a, query, deadline):
        """Capture once for both readers. No device calls from the model worker."""
        private = protected(a.snap) or a.private_transition
        image = size = reading = None
        source = []
        if not private:
            try:
                image,size = frame(a.snap,a.queue.screenshot(a.ticket))
            except AdapterError as err:
                if err.code not in {ErrorCode.MISSING,ErrorCode.TIMEOUT,ErrorCode.TARGET}:
                    raise
                a.log("screenshot_unavailable",error=err.code)
        if image and self.calls < 60:
            try:
                if self.planner is None:
                    from .model import Planner
                    self.planner = Planner()
                if hasattr(self.planner,"extract"):
                    remaining = deadline-time.monotonic()
                    if remaining <= 0:
                        raise AdapterError(ErrorCode.TIMEOUT)
                    self.calls += 1
                    self.vision_calls += 1
                    payload = dict(masked=False,image=b64encode(image).decode("ascii"),image_size=size)
                    result,tokens = bounded(self.planner,payload,min(self.request_seconds,remaining),"extract")
                    self.tokens += tokens
                    reading = parse(result)
                    current,_ = frame(a.snap,a.queue.screenshot(a.ticket))
                    if not same_pixels(pixels(image,()),pixels(current,())):
                        a.refresh_agent()
                        image = size = None
                        if not (protected(a.snap) or a.private_transition):
                            image,size = frame(a.snap,a.queue.screenshot(a.ticket))
                        raise AdapterError(ErrorCode.MISSING,"视觉取证期间画面变化，已重新观察")
                    source.append("vision")
            except AdapterError as err:
                if err.code not in {ErrorCode.MISSING, ErrorCode.TIMEOUT}:
                    raise
                reading = None
                a.log("vision_unavailable",error=err.code,reason=clean(str(err)))
        visual = visual_check(a,a.snap,reading)
        raw = a.snap
        preview = combine(raw,reading)
        result = a.assess(preview,preview=True,completed=a.sent or a.probing)
        if visual["status"] != "PASS" or result["status"] != "PASS":
            source.append("native")
        if query == "inspect_dom" or (visual["status"] != "PASS" and query not in {"screenshot","inspect_native","list_webviews"}
                and a.needs_dom(result) and not a.dom_error):
            if time.monotonic() < deadline:
                a.inspect_controls(explicit=query=="inspect_dom")
                if a.snap.snapshot_id != raw.snapshot_id:
                    raise AdapterError(ErrorCode.STALE)
        if any(v.startswith("dom:") for v in a.snap.evidence):
            source.append("dom")
        a.sources = tuple(source)
        a.pin_evidence(reading)
        a.log("verification",sources=source,visual=visual["status"] if image else "PROTECTED" if private else "UNAVAILABLE",
              page=a.snap.page,snapshot=a.snap.snapshot_id,dom_error=a.dom_error,
              status=a.assess(a.snap)["status"])
        return image,size

    def decide(self, a, exc, recent, deadline, query, feedback, capture):
        if self.calls >= 60:
            raise AdapterError(ErrorCode.TIMEOUT, "本轮模型预算已用完")
        if self.planner is None:
            from .model import Planner
            self.planner = Planner()
        private = protected(a.snap) or a.private_transition
        context = dict(case=safe_document(a.flow), rules=a.flow.rules, goal=a.node, intent=a.intent,
                       confirmed=list(a.confirmed), next_node=a.checkpoint.next_id,
                       original_error=exc.code.value, sent=a.sent, current=signature(a.snap),
                       error_detail=clean(str(exc)), business=business_context(a, private),
                       original_bound=bool(a.original), recent=[dict(r) for r in recent],
                       masked=private, session=self.history.copy(), incident=self.incidents,
                       observation=query, feedback=feedback)
        if login_surface(a.snap) and self.credentials:
            context["login_credentials"] = {
                "phone": self.credentials[0], "password": self.credentials[1],
                "scope": "仅用于被测 App 当前登录表单"
            }
        image,size = capture if not private else (None,None)
        if image:
            context.update(image=b64encode(image).decode("ascii"), image_size=size)
        fallback = not image or query in {"inspect_native","inspect_dom"}
        if fallback:
            context["business"]["elements"] = controls(a.snap,private)
        key = fingerprint(a.snap)
        if image:
            key = digest([key,pixels(image,()).hex()])[:16]
        if recent:
            recent[-1].update(after=a.snap.page, changed=recent[-1]["before"] != key)
            context["recent"][-1] = dict(recent[-1])
        context["screen_key"] = key
        context["visits"] = 1+sum(r["before"] == key for r in recent)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise AdapterError(ErrorCode.TIMEOUT)
        self.calls += 1
        a.log("model_input", page=a.snap.page, mode="controls" if fallback else "vision",
              image_size=context.get("image_size"), image_included=bool(image), masked=private,
              observation=query, checkpoints=len(a.flow.nodes), path_length=len(a.path))
        request, tokens = bounded(self.planner, context, min(self.request_seconds, remaining))
        self.tokens += tokens
        tool = validate(request)
        a.log("decision",action=tool, page=a.snap.page, screen=key)
        return request, Observation(image,fallback,private,key)

    def command(self, a, request, view, deadline):
        snap = a.snap
        element = None
        tool = request["tool"]
        if tool == "tap_element":
            ref = request["ref"]
            if not view.elements or not ref.isdecimal() or int(ref) >= len(snap.elements):
                raise AdapterError(ErrorCode.TARGET,"需读取当前元素")
            element = snap.elements[int(ref)]
        if not view.image and request.get("points") and tool != "swipe":
            raise AdapterError(ErrorCode.TARGET,"无截图时请用当前元素引用")
        a.refresh_agent()
        if (element and element.source == "dom" or
                any(v.startswith("dom:") for v in snap.evidence) and
                (snap.page == "unknown" or snap.page != a.snap.page or
                 a.intent in {"request_diagnosis","enter_customer_service","abandon_diagnosis","course_card"})):
            a.inspect_controls(explicit=True)
        if (view.image and a.snap.page == "unknown" and snap.page != "unknown"
                and not protected(a.snap) and not a.private_transition
                and a.ticket.context == snap.context and a.snap.viewport == snap.viewport):
            # A visually identified WebView may still have no AX page name.
            # Only carry the surface name after comparing fresh pixels, never its business values.
            current,_ = frame(a.snap,a.queue.screenshot(a.ticket))
            if same_pixels(pixels(view.image,()),pixels(current,())):
                from dataclasses import replace
                a.snap = a.queue.annotate(a.ticket,a.snap,replace(a.snap,page=snap.page))
        if (a.ticket.context != snap.context or snap.page != a.snap.page or
                snap.viewport != a.snap.viewport or snap.orientation != a.snap.orientation or
                (protected(a.snap) or a.private_transition) != view.private or a.ready(a.snap)):
            raise AdapterError(ErrorCode.STALE, "现场变化，重新观察")
        if element:
            element = locate(a.snap,anchor(element))
        elif view.image and request.get("points"):
            current,_ = frame(a.snap,a.queue.screenshot(a.ticket))
            p = request["points"]
            if not same_pixels(pixels(view.image,p),pixels(current,p)):
                raise AdapterError(ErrorCode.STALE,"目标区域发生变化")
        if time.monotonic() >= deadline:
            raise AdapterError(ErrorCode.TIMEOUT)
        return resolve(a,request,element=element)

    def loop(self, a, exc, recent, deadline):
        reconnected = False
        idle = retries = 0
        query, feedback = None, None
        reads = []
        while time.monotonic() < deadline:
            try:
                a.refresh_agent()
                if exc.code != ErrorCode.UNKNOWN and not a.terminal:
                    capture = self.observe_goal(a,query,deadline)
                if query == "inspect_dom":
                    feedback = a.dom_error
                elif query == "list_webviews":
                    try:
                        feedback = a.queue.list_webviews(a.ticket,5000)
                    except AdapterError as err:
                        feedback = err.code.value
            except AdapterError as err:
                a.log("observation_error",error=err.code)
                if err.code == ErrorCode.OFFLINE and not reconnected:
                    reconnected = True
                    a.ticket,a.snap = a.queue.reconnect(Owner.AGENT)
                    a.log("reconnected",epoch=a.ticket.context.session_epoch)
                    continue
                # Agent owns diagnosis of page, assertion and capability
                # failures. Keep observing until the bounded incident budget
                # is exhausted. Device loss is handled separately above.
                if err.code in {ErrorCode.STALE, ErrorCode.MISSING, ErrorCode.TIMEOUT,
                                ErrorCode.TARGET, ErrorCode.PAGE, ErrorCode.DENIED,
                                ErrorCode.ASSERTION} and idle < 5:
                    idle += 1
                    time.sleep(.35)
                    continue
                raise
            if time.monotonic() >= deadline:
                break
            if exc.code == ErrorCode.UNKNOWN or a.terminal:
                raise AdapterError(exc.code,"未决操作或无续跑断点，保留原检查")
            if recent:
                recent[-1].update(after=a.snap.page)
            if a.advance_exploration():
                continue
            a.verdict = a.assess(a.snap)
            if a.verdict["state"] == "conflict":
                a.log("evidence_conflict", reason=a.verdict["reason"])
                if idle >= 2:
                    raise AdapterError(ErrorCode.MISSING,"多次复核证据仍冲突")
                idle += 1
                time.sleep(.35)
                continue
            if a.dom_error:
                a.verdict["dom_error"] = a.dom_error
            if query in READS:
                reads.append(dict(tool=query,page=a.snap.page,result=a.verdict["state"],
                                  dom_error=a.dom_error))
            a.verdict["observations"] = reads[-8:]
            cursor = a.queue.resume_if_ready(a.ticket,completed=a.sent)
            a.log("recheck", page=a.snap.page,ready=cursor is not None,
                  evidence=signature(a.snap),sent=a.sent, verification=a.verdict)
            if cursor:
                a.ticket,a.snap = a.queue.current(Owner.SCRIPT)
                a.resumed = True
                return cursor
            if (a.sent and a.snap.page == a.destination and a.verdict["state"]=="mismatch"
                    and a.intent == "back_to_original_class"):
                raise AdapterError(ErrorCode.ASSERTION,"原班级返回检查未通过")
            if (a.sent and a.snap.page in {"unknown",a.destination} and
                    a.verdict["state"] in {"missing","off_path"} and not a.dom_error and idle < 2):
                idle += 1
                time.sleep(.35)
                continue
            if (a.sent and a.destination == "service" and a.snap.page in {"unknown","service"}
                    and a.verdict["state"] in {"missing","off_path"} and not capture[0] and idle < 7):
                idle += 1
                time.sleep(.35)
                continue
            if len(recent) >= self.max_actions or self.operations >= 48:
                break
            try:
                request,view = self.decide(a,exc,recent,deadline,query,feedback,capture)
            except AdapterError as err:
                if err.code == ErrorCode.STALE:
                    time.sleep(.2)
                    continue
                if retries < 2 and ("模型响应异常" in str(err) or "模型请求 HTTP 5" in str(err)):
                    retries += 1
                    a.log("model_retry",reason=str(err),count=retries)
                    if query == "verify_goal":
                        query = "screenshot"
                    time.sleep(.5)
                    continue
                raise
            retries = 0
            query,feedback = None,None
            tool = request["tool"]
            if tool == "stop":
                raise AdapterError(ErrorCode.MISSING,"模型确认无法继续")
            if tool in READS:
                query = tool
                if tool == "wait":
                    time.sleep(min(max(0,deadline-time.monotonic()),(request.get("duration_ms") or 500)/1000))
                continue
            try:
                command = self.command(a,request,view,deadline)
            except AdapterError as err:
                if err.code not in {ErrorCode.STALE,ErrorCode.TARGET,ErrorCode.DENIED}:
                    raise
                feedback = str(err)
                a.log("discarded",reason=feedback)
                continue
            self.operations += 1
            idle = 0
            recent.append(dict(intent=command.intent,tool=tool,page=a.snap.page,effect=command.effect,
                               before=view.key,points=request.get("points",[]),node=a.node))
            try:
                a.navigate(command)
            except AdapterError as err:
                if err.code == ErrorCode.DENIED and "禁止重发" in str(err):
                    feedback = "不会重复发送已记录的可能写入。请核实结果或改用其他路径"
                    recent[-1]["error"] = err.code.value
                    continue
                if err.code not in {ErrorCode.PAGE,ErrorCode.OFFLINE,ErrorCode.STALE,
                                    ErrorCode.TIMEOUT,ErrorCode.TARGET,ErrorCode.MISSING}:
                    raise
                feedback = str(err)
                recent[-1]["error"] = err.code.value
                a.log("navigation_error",error=err.code)
        raise AdapterError(ErrorCode.TIMEOUT,"接管时间或动作预算耗尽")
