"""One serialized navigation queue per open device, scoped to one attempt."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from enum import StrEnum
from threading import Lock
import time

from .contract import (ActionReceipt, AdapterError, Binding, Capability,
                       DeviceAdapter, DeviceContext, Element, ErrorCode, Gesture, Snapshot)


class Owner(StrEnum):
    SCRIPT = "script"
    AGENT = "agent"


@dataclass(frozen=True)
class Ticket:
    run_id: str
    attempt_id: str
    context: DeviceContext
    owner: Owner
    owner_epoch: int
    snapshot_id: str


@dataclass(frozen=True)
class Event:
    ticket: Ticket
    node_id: str
    kind: str
    intent: str | None = None
    receipt: ActionReceipt | None = None
    error: ErrorCode | None = None


@dataclass(frozen=True)
class Checkpoint:
    node_id: str
    next_id: str
    action_sent: bool
    original_check: Callable[[Snapshot], bool]

    @property
    def resume_at(self) -> str:
        return self.next_id if self.action_sent else self.node_id


class NavigationQueue:
    """Bindings are trusted inputs from the runner. Callers only name an intent."""

    def __init__(self, adapter: DeviceAdapter, context: DeviceContext,
                 run_id: str, attempt_id: str, bindings: Mapping[str, Binding], *,
                 ledger=None, case_id: str = ""):
        self._lock = Lock()
        self._adapter = adapter
        self._bindings = dict(bindings)
        self._ledger = ledger
        self._case_id = case_id
        self._sequence = 0
        self._ticket = Ticket(run_id, attempt_id, context, Owner.SCRIPT, 0, "")
        self._latest: Snapshot | None = None
        self._checkpoint: Checkpoint | None = None
        self._blocked = False
        self.events: list[Event] = []

    def _observe(self, *, transition=False) -> tuple[Ticket, Snapshot]:
        self._latest = None
        observe = self._adapter.observe
        if transition:
            observe = getattr(self._adapter, "observe_transition", observe)
        elif self._ticket.owner == Owner.AGENT:
            observe = getattr(self._adapter, "observe_agent", observe)
        snap = observe()
        if (snap.context != self._ticket.context or not snap.snapshot_id
                or snap.snapshot_id == self._ticket.snapshot_id):
            raise AdapterError(ErrorCode.STALE)
        self._ticket = replace(self._ticket, snapshot_id=snap.snapshot_id)
        self._latest = snap
        return self._ticket, snap

    def _require_owner(self, owner: Owner):
        if self._ticket.owner != owner:
            raise AdapterError(ErrorCode.DENIED)

    def observe(self, owner: Owner) -> tuple[Ticket, Snapshot]:
        with self._lock:
            self._require_owner(owner)
            return self._observe()

    def observe_webview(self, ticket: Ticket, timeout_ms: int) -> Snapshot:
        with self._lock:
            if ticket != self._ticket or self._latest is None:
                raise AdapterError(ErrorCode.STALE)
            original = self._latest
        observed = self._adapter.observe_webview(original, timeout_ms)
        with self._lock:
            if (ticket != self._ticket or self._latest is not original or
                    (observed.page != original.page and (original.page != "unknown" or
                     "dom:" + observed.page not in observed.evidence)) or
                    replace(observed, page=original.page, elements=original.elements, evidence=original.evidence) != original):
                raise AdapterError(ErrorCode.STALE)
            self._latest = observed
            return observed

    def annotate(self, ticket, source, observed):
        """Pin a read-only interpretation; never replace controls or the device identity."""
        with self._lock:
            self._require_owner(Owner.AGENT)
            if (self._blocked or ticket != self._ticket or source is not self._latest
                    or source.foreground != ticket.context.app_id
                    or source.page not in ("unknown", observed.page)
                    or not source.evidence <= observed.evidence
                    or replace(observed, page=source.page, evidence=source.evidence) != source):
                raise AdapterError(ErrorCode.STALE)
            self._latest = observed
            return observed

    def list_webviews(self, ticket, timeout_ms):
        with self._lock:
            self._require_owner(Owner.AGENT)
            if ticket != self._ticket or not self._latest:
                raise AdapterError(ErrorCode.STALE)
            if not hasattr(self._adapter, "list_webviews"):
                raise AdapterError(ErrorCode.MISSING)
            return self._adapter.list_webviews(self._latest, timeout_ms)

    def screenshot(self, ticket: Ticket) -> bytes:
        with self._lock:
            self._require_owner(Owner.AGENT)
            if (ticket != self._ticket or self._latest is None or self._blocked or
                    self._latest.foreground != ticket.context.app_id):
                raise AdapterError(ErrorCode.STALE)
            return self._adapter.screenshot(self._latest)

    def reconnect(self, owner: Owner) -> tuple[Ticket, Snapshot]:
        with self._lock:
            self._require_owner(owner)
            self._latest = None
            old = self._ticket.context
            new = self._adapter.reconnect()
            if (new.session_epoch <= old.session_epoch or
                    replace(new, session_epoch=old.session_epoch,
                            capabilities=old.capabilities) != old):
                raise AdapterError(ErrorCode.STALE)
            self._ticket = replace(self._ticket, context=new, snapshot_id="")
            return self._observe()

    def _change_owner(self, owner: Owner):
        self._ticket = replace(self._ticket, owner=owner,
                               owner_epoch=self._ticket.owner_epoch + 1)

    def takeover(self, checkpoint: Checkpoint, error: ErrorCode):
        with self._lock:
            if self._checkpoint is not None:
                raise AdapterError(ErrorCode.DENIED)
            self.events.append(Event(self._ticket, checkpoint.node_id, "incident", error=error))
            # The Agent owns diagnosis after every script error, including an
            # unknown device receipt. It may observe the page and choose a
            # recovery path; the script remains paused until verification.
            self._blocked = False
            self._checkpoint = checkpoint
            self._change_owner(Owner.AGENT)
            self._latest = None

    def resume_if_ready(self, ticket: Ticket | None = None, *, completed=False) -> str | None:
        """A supplied ticket pins the exact native + DOM observation being checked."""
        with self._lock:
            check = self._checkpoint
            if check is None:
                raise AdapterError(ErrorCode.DENIED)
            if ticket is None:
                _, snap = self._observe()
            elif ticket != self._ticket or self._latest is None:
                raise AdapterError(ErrorCode.STALE)
            else:
                snap = self._latest
            if (self._blocked or snap.foreground != snap.context.app_id
                    or not check.original_check(snap)):
                return None
            self._change_owner(Owner.SCRIPT)
            self._checkpoint = None
            resume = check.next_id if completed else check.resume_at
            self.events.append(Event(self._ticket, resume, "resume"))
            return resume

    def current(self, owner: Owner) -> tuple[Ticket, Snapshot]:
        with self._lock:
            self._require_owner(owner)
            if self._latest is None:
                raise AdapterError(ErrorCode.STALE)
            return self._ticket, self._latest

    def advance(self, ticket: Ticket, checkpoint: Checkpoint):
        """Keep the agent lease only across explicitly delegated, adjacent nodes."""
        with self._lock:
            self._require_owner(Owner.AGENT)
            if (self._blocked or ticket != self._ticket or not self._latest or not self._checkpoint
                    or self._checkpoint.next_id != checkpoint.node_id
                    or not self._checkpoint.original_check(self._latest)):
                raise AdapterError(ErrorCode.DENIED)
            self._checkpoint = checkpoint
            self._latest = None

    def halt(self):
        """Revoke every outstanding ticket, including on failed recovery."""
        with self._lock:
            self._blocked = True
            self._latest = None
            self._change_owner(Owner.SCRIPT)

    def _resolve(self, ticket: Ticket, intent: str, index=None, live=None, replay=False):
        snap = self._latest
        if snap is None or ticket != self._ticket:
            raise AdapterError(ErrorCode.STALE)
        ctx = ticket.context
        binding = self._bindings.get(intent)
        if live is not None:
            binding, element = live
            self._require_owner(Owner.SCRIPT if replay else Owner.AGENT)
            if (index is not None or binding.revision != "live" or (replay and binding.write) or
                    snap.page == "alert"):
                raise AdapterError(ErrorCode.DENIED)
        if (self._blocked or snap.foreground != ctx.app_id or not binding
                or (binding.platform, binding.app_id) != (ctx.platform, ctx.app_id)):
            raise AdapterError(ErrorCode.DENIED)
        # Do not let a model navigate away before the host resumes the script.
        if self._checkpoint and self._checkpoint.original_check(snap):
            raise AdapterError(ErrorCode.DENIED)
        if binding.page != snap.page:
            raise AdapterError(ErrorCode.PAGE)
        if binding.action not in ctx.capabilities:
            raise AdapterError(ErrorCode.MISSING, binding.action)
        if live is not None and isinstance(element, Gesture):
            if element.snapshot_id != ticket.snapshot_id:
                raise AdapterError(ErrorCode.STALE)
            return binding, element
        role = binding.role
        if index is not None:
            if type(index) is not int or index < 0 or "{index}" not in role:
                raise AdapterError(ErrorCode.DENIED)
            role = role.replace("{index}", str(index))
        targets = [el for el in snap.elements if el.role == role and el.actionable
                   and (live is None or el is element)]
        if len(targets) != 1:
            raise AdapterError(ErrorCode.TARGET)
        if targets[0].snapshot_id != ticket.snapshot_id:
            raise AdapterError(ErrorCode.STALE)
        return binding, targets[0]

    def _reserve(self, ticket, intent, binding):
        write = binding.write
        if write:
            if (not self._ledger or not self._case_id or not write.object_key.strip()
                    or not 1 <= write.occurrence <= write.limit
                    or (write.script_only and ticket.owner != Owner.SCRIPT)):
                raise AdapterError(ErrorCode.DENIED, "缺少有效写入授权")
            key, count = "object:" + write.object_key, write.occurrence
        else:
            if not self._ledger:
                return None
            self._sequence += 1
            key, count = "navigation:" + ticket.attempt_id, self._sequence
        return self._ledger.reserve(ticket, self._case_id, intent, key, count)

    def execute(self, ticket: Ticket, node_id: str, intent: str, *, index=None, object_key=None,
                live: tuple[Binding, Element | Gesture] | None = None, replay=False) -> tuple[Ticket, Snapshot]:
        with self._lock:
            receipt = None
            reservation = None
            try:
                binding, target = self._resolve(ticket, intent, index, live, replay)
                if object_key and binding.write:
                    binding = replace(binding, write=replace(binding.write, object_key=object_key))
                reservation = self._reserve(ticket, intent, binding)
                self._latest = None  # consume even if the transport fails
                if isinstance(target, Gesture):
                    receipt = self._adapter.gesture(target)
                elif binding.action == Capability.TAP:
                    receipt = self._adapter.tap(target)
                elif binding.action == Capability.BACK and binding.expected_parent:
                    receipt = self._adapter.back(target, binding.expected_parent)
                elif binding.action == Capability.SCROLL and binding.direction in {"up", "down"}:
                    receipt = self._adapter.scroll(target, binding.direction)
                else:
                    raise AdapterError(ErrorCode.DENIED)
                if not receipt.outcome_known or receipt.before_id != ticket.snapshot_id:
                    raise AdapterError(ErrorCode.UNKNOWN)
                if not receipt.sent:
                    raise AdapterError(ErrorCode.OFFLINE)
                if reservation:
                    self._ledger.finish(reservation, "confirmed", receipt)
                    reservation = None
                self.events.append(Event(ticket, node_id, "sent", intent, receipt))
                # The first frame after a push is often a loading shell. Don't attach a
                # blocking Web Inspector until the runner actually reads the destination.
                current, snap = self._observe(transition=not binding.expected_parent)
                if binding.expected_parent and snap.page != binding.expected_parent:
                    # A push/pop animation can still expose the source page.
                    # Observe only: the back action has already been sent.
                    deadline = time.monotonic() + 3
                    while (snap.foreground == ticket.context.app_id and
                           snap.page in {binding.page, "unknown"} and time.monotonic() < deadline):
                        time.sleep(0.2)
                        current, snap = self._observe()
                        if snap.page == binding.expected_parent:
                            break
                    if snap.page != binding.expected_parent:
                        raise AdapterError(ErrorCode.PAGE, f"预期 {binding.expected_parent}，实际 {snap.page}")
                return current, snap
            except AdapterError as exc:
                if reservation:
                    state = "unknown" if exc.code == ErrorCode.UNKNOWN else "not_sent"
                    self._ledger.finish(reservation, state, receipt)
                if exc.code == ErrorCode.UNKNOWN:
                    self._blocked = True
                self.events.append(Event(ticket, node_id, "error", intent, receipt, exc.code))
                raise

    def agent_gesture(self, ticket: Ticket, gesture: Gesture, *, node_id="agent") -> tuple[Ticket, Snapshot]:
        """Send an Agent gesture straight to the device adapter.

        Agent takeover deliberately bypasses business bindings, candidate
        action checks, and the script write ledger. The queue still owns the
        WDA transport, session ticket, and post-action observation so the
        script cannot race the Agent or continue with a stale snapshot.
        """
        with self._lock:
            self._require_owner(Owner.AGENT)
            if (self._latest is None or ticket != self._ticket or
                    gesture.snapshot_id != ticket.snapshot_id or
                    gesture.tool not in {"tap", "input", "swipe", "back", "long_press",
                                         "double_tap", "hide_keyboard"}):
                raise AdapterError(ErrorCode.STALE)
            self._latest = None
            try:
                receipt = self._adapter.gesture(gesture)
                if (not receipt.outcome_known or receipt.before_id != ticket.snapshot_id):
                    raise AdapterError(ErrorCode.UNKNOWN)
                if not receipt.sent:
                    raise AdapterError(ErrorCode.OFFLINE)
                self.events.append(Event(ticket, node_id, "agent_sent", gesture.tool, receipt))
                return self._observe()
            except AdapterError as exc:
                self.events.append(Event(ticket, node_id, "agent_error", gesture.tool,
                                         receipt if "receipt" in locals() else None, exc.code))
                raise

    def agent_tap_element(self, ticket: Ticket, element: Element, *, node_id="agent") -> tuple[Ticket, Snapshot]:
        """Tap the freshly observed native element without business binding checks."""
        with self._lock:
            self._require_owner(Owner.AGENT)
            if (self._latest is None or ticket != self._ticket or
                    element.snapshot_id != ticket.snapshot_id):
                raise AdapterError(ErrorCode.STALE)
            self._latest = None
            try:
                receipt = self._adapter.tap(element)
                if (not receipt.outcome_known or receipt.before_id != ticket.snapshot_id):
                    raise AdapterError(ErrorCode.UNKNOWN)
                if not receipt.sent:
                    raise AdapterError(ErrorCode.OFFLINE)
                self.events.append(Event(ticket, node_id, "agent_sent", "tap_element", receipt))
                return self._observe()
            except AdapterError as exc:
                self.events.append(Event(ticket, node_id, "agent_error", "tap_element",
                                         receipt if "receipt" in locals() else None, exc.code))
                raise
