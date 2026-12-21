"""One serialized navigation queue per open device, scoped to one attempt."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from enum import StrEnum
from threading import Lock
import time

from .contract import (ActionReceipt, AdapterError, Binding, Capability,
                       DeviceAdapter, DeviceContext, ErrorCode, Snapshot)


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
                 run_id: str, attempt_id: str, bindings: Mapping[str, Binding]):
        self._lock = Lock()
        self._adapter = adapter
        self._bindings = dict(bindings)
        self._ticket = Ticket(run_id, attempt_id, context, Owner.SCRIPT, 0, "")
        self._latest: Snapshot | None = None
        self._checkpoint: Checkpoint | None = None
        self._blocked = False
        self.events: list[Event] = []

    def _observe(self) -> tuple[Ticket, Snapshot]:
        self._latest = None
        snap = self._adapter.observe()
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
                    replace(observed, elements=original.elements, evidence=original.evidence) != original):
                raise AdapterError(ErrorCode.STALE)
            self._latest = observed
            return observed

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
            if error == ErrorCode.UNKNOWN:
                self._blocked = True
            self._checkpoint = checkpoint
            self._change_owner(Owner.AGENT)
            self._latest = None

    def resume_if_ready(self) -> str | None:
        with self._lock:
            check = self._checkpoint
            if check is None:
                raise AdapterError(ErrorCode.DENIED)
            _, snap = self._observe()
            if (self._blocked or snap.foreground != snap.context.app_id
                    or not check.original_check(snap)):
                return None
            self._change_owner(Owner.SCRIPT)
            self._checkpoint = None
            self.events.append(Event(self._ticket, check.resume_at, "resume"))
            return check.resume_at

    def _resolve(self, ticket: Ticket, intent: str):
        snap = self._latest
        if snap is None or ticket != self._ticket:
            raise AdapterError(ErrorCode.STALE)
        ctx = ticket.context
        binding = self._bindings.get(intent)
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
        targets = [el for el in snap.elements if el.role == binding.role and el.actionable]
        if len(targets) != 1:
            raise AdapterError(ErrorCode.TARGET)
        if targets[0].snapshot_id != ticket.snapshot_id:
            raise AdapterError(ErrorCode.STALE)
        return binding, targets[0]

    def execute(self, ticket: Ticket, node_id: str, intent: str) -> tuple[Ticket, Snapshot]:
        with self._lock:
            receipt = None
            try:
                binding, target = self._resolve(ticket, intent)
                self._latest = None  # consume even if the transport fails
                if binding.action == Capability.TAP:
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
                self.events.append(Event(ticket, node_id, "sent", intent, receipt))
                current, snap = self._observe()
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
                if exc.code == ErrorCode.UNKNOWN:
                    self._blocked = True
                self.events.append(Event(ticket, node_id, "error", intent, receipt, exc.code))
                raise
