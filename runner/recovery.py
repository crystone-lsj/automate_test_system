"""Run-scoped memory and incident loop. Only the host owns the device queue."""
from collections import Counter
from base64 import b64encode
import json
from queue import Empty, Queue
from threading import Thread
import time

from assertions.business import identity
from device.contract import AdapterError, ErrorCode
from device.queue import Owner
from .traces import signature
from .targets import choices
from .privacy import clean, frame, label, protected


def safe_document(flow):
    return json.loads(clean(json.dumps(flow.document, ensure_ascii=False)))


def business_context(a, private):
    snap = a.snap
    matches = None
    if a.original and "dom:detail" in snap.evidence:
        try:
            matches = identity(snap) == a.original[:2]
        except AdapterError:
            pass
    return dict(
        destination=a.destination, checks=a.checks, suite=a.flow.suite, card_index=a.index,
        script=[dict(intent=name, page=b.page, action=b.action, role=b.role,
                     direction=b.direction, parent=b.expected_parent)
                for name, b in sorted(a.bindings.items())],
        checkpoint_sent=a.checkpoint.action_sent, original_class_matches=matches,
        original_object=dict(title=clean(a.original[0]) if not private else "[已隐藏]",
                             class_code="本轮原班号，由宿主精确比对") if a.original else None,
        steps=a.path.copy(), page=snap.page, viewport=snap.viewport, scale=snap.scale,
        orientation=snap.orientation, platform=snap.context.platform, build=snap.context.build,
        facts=sorted(clean(f) for f in snap.evidence if ":" not in f or
                     f.startswith(("dom:", "mode:", "cards:", "grade:", "marked:"))),
        elements=[dict(label=label(e, private), kind=e.kind or e.role, source=e.source,
                       rect=e.rect, region=e.region, selected=e.selected, enabled=e.actionable)
                  for e in snap.elements])


def bounded(client, context, limit):
    result = Queue(maxsize=1)

    def run():
        try:
            result.put(client.choose(context, limit))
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
        self.calls = self.tokens = self.incidents = self.operations = self.recovered = 0

    def attach(self, trace):
        self.trace = trace
        self.strict = bool(trace and trace.replay)
        if trace:
            trace.learning = bool(self.explore)

    def decide(self, a, exc, options, recent, remaining):
        if self.strict or self.calls >= 60:
            raise AdapterError(ErrorCode.DENIED, "模型调用预算已用完或严格回放")
        if self.planner is None:
            from .model import Planner
            self.planner = Planner()
        private = protected(a.snap)
        context = dict(case=safe_document(a.flow), rules=a.flow.rules, goal=a.node, intent=a.intent,
                       confirmed=list(a.confirmed), next_node=a.checkpoint.next_id,
                       original_error=exc.code.value, sent=a.sent, current=signature(a.snap),
                       error_detail=clean(str(exc)), business=business_context(a, private),
                       original_bound=bool(a.original), actions=list(options), recent=recent.copy(),
                       controls={k: t.describe(private) for k, t in options.items()},
                       masked=private,
                       session=self.history.copy(), incident=self.incidents)
        if not private:
            image, size = frame(a.snap, a.queue.screenshot(a.ticket))
            context.update(image=b64encode(image).decode("ascii"), image_size=size)
        self.calls += 1
        a.log("model_input", page=a.snap.page, elements=len(a.snap.elements), options=len(options),
              unbound=sum(t.intent == "tap" for t in options.values()), image_size=context.get("image_size"),
              image_included="image" in context,
              masked=private, checkpoints=len(a.flow.nodes), path_length=len(a.path))
        choice, tokens = bounded(self.planner, context, min(self.request_seconds, remaining))
        if choice not in [*options, "stop", "wait"]:
            raise AdapterError(ErrorCode.DENIED, "模型动作超出授权")
        self.tokens += tokens
        target = options.get(choice)
        a.log("decision", action=choice, tokens=tokens, intent=target.intent if target else None,
              source=target.element.source if target else None, effect=target.effect if target else None)
        return choice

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

    def loop(self, a, exc, recent, deadline):
        repeats = Counter()
        reconnected = False
        idle = 0
        while time.monotonic() < deadline:
            try:
                a.refresh_agent()
            except AdapterError as err:
                a.log("observation_error", error=err.code)
                if err.code == ErrorCode.OFFLINE and not reconnected:
                    reconnected = True
                    a.ticket, a.snap = a.queue.reconnect(Owner.AGENT)
                    a.log("reconnected", epoch=a.ticket.context.session_epoch)
                    continue
                if err.code in (ErrorCode.STALE, ErrorCode.MISSING, ErrorCode.TIMEOUT) and idle < 2:
                    idle += 1
                    time.sleep(.35)
                    continue
                raise
            if exc.code == ErrorCode.UNKNOWN or a.failed or a.terminal:
                raise AdapterError(exc.code, "只读取证，保留未决动作或原业务失败")
            if time.monotonic() >= deadline:
                break
            if a.advance_exploration():
                continue
            cursor = a.queue.resume_if_ready(a.ticket, completed=a.sent)
            a.log("recheck", page=a.snap.page, ready=cursor is not None,
                  evidence=signature(a.snap), sent=a.sent)
            if cursor:
                a.ticket, a.snap = a.queue.current(Owner.SCRIPT)
                a.resumed = True
                return cursor
            if (a.sent and a.snap.page == a.destination and a.snap.page in {"list", "detail"}
                    and "dom:" + a.snap.page not in a.snap.evidence and idle < 2):
                idle += 1
                a.log("retry_evidence", page=a.snap.page, reason="目标页已出现，先复读 DOM")
                continue
            options = choices(a)
            if not options:
                if idle >= 2:
                    raise AdapterError(ErrorCode.MISSING, "目标未满足且无可定位入口")
                idle += 1
                time.sleep(.45)
                continue
            if len(recent) >= self.max_actions or self.operations >= 48:
                break
            before = (a.ticket.context, signature(a.snap))
            key = (str(before), tuple(sorted(t.selector for t in options.values())))
            repeats[key] += 1
            if repeats[key] > 3:
                raise AdapterError(ErrorCode.MISSING, "相同路径无进展")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                decision = self.decide(a, exc, options, recent, remaining)
            except AdapterError as err:
                if err.code == ErrorCode.STALE:
                    continue
                raise
            if decision == "stop":
                raise AdapterError(ErrorCode.MISSING, "模型无法安全推进")
            if decision == "wait":
                time.sleep(.5)
                continue
            # DOM targets expire in 2s. Rebind from a new observation after inference.
            selected = options[decision]
            try:
                a.refresh_agent()
            except AdapterError as err:
                if err.code == ErrorCode.STALE:
                    continue
                raise
            if time.monotonic() >= deadline:
                break
            rebound = [t for t in choices(a).values() if t.selector == selected.selector]
            if (before != (a.ticket.context, signature(a.snap)) or a.ready(a.snap)
                    or len(rebound) != 1 or rebound[0].binding != selected.binding):
                a.log("discarded", reason="现场变化，作废决策")
                continue
            self.operations += 1
            recent.append(dict(intent=selected.intent, page=a.snap.page, effect=selected.effect,
                               label=label(selected.element, protected(a.snap)), node=a.node))
            try:
                a.navigate(rebound[0])
            except AdapterError as err:
                if err.code not in (ErrorCode.PAGE, ErrorCode.OFFLINE, ErrorCode.STALE, ErrorCode.TIMEOUT):
                    raise
                a.log("navigation_error", error=err.code)
        raise AdapterError(ErrorCode.TIMEOUT, "接管时间或动作预算耗尽")
