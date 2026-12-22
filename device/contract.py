from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol


class Capability(StrEnum):
    UI_TREE = "ui_tree"
    SCREENSHOT = "screenshot"
    DOM = "dom"
    TAP = "tap"
    INPUT = "input"
    SCROLL = "scroll"
    BACK = "back"


class ErrorCode(StrEnum):
    TARGET = "target_not_unique"
    STALE = "stale_command"
    PAGE = "wrong_page"
    TIMEOUT = "observation_timeout"
    OFFLINE = "device_offline"
    UNKNOWN = "outcome_unknown"
    MISSING = "capability_missing"
    DENIED = "not_authorized"
    ASSERTION = "business_assertion_failed"


class AdapterError(Exception):
    def __init__(self, code: ErrorCode, detail: str = ""):
        self.code = code
        super().__init__(f"{code}: {detail}")


@dataclass(frozen=True)
class DeviceContext:
    platform: str
    device_key: str
    app_id: str
    build: str
    session_epoch: int
    capabilities: frozenset[Capability]


@dataclass(frozen=True)
class Element:
    snapshot_id: str
    ref: str
    role: str
    actionable: bool
    label: str = ""
    kind: str = ""
    rect: tuple[float, ...] = ()
    source: str = "native"
    region: str = ""
    selected: bool = False


@dataclass(frozen=True)
class Snapshot:
    context: DeviceContext
    snapshot_id: str
    foreground: str
    page: str
    evidence: frozenset[str]
    elements: tuple[Element, ...]
    viewport: tuple[int, int]
    orientation: str
    scale: float
    captured_at_ms: int


@dataclass(frozen=True)
class Gesture:
    """Screen points in the current device orientation, never screenshot pixels."""
    snapshot_id: str
    tool: str
    points: tuple[float, ...] = ()
    text: str = ""
    duration_ms: int = 0


@dataclass(frozen=True)
class ActionReceipt:
    action_id: str
    sent: bool
    outcome_known: bool
    before_id: str
    after_id: str | None
    elapsed_ms: int


@dataclass(frozen=True)
class WriteGrant:
    object_key: str
    occurrence: int
    limit: int
    script_only: bool = False


@dataclass(frozen=True)
class Binding:
    platform: str
    app_id: str
    revision: str
    page: str
    role: str
    action: Capability
    expected_parent: str | None = None
    direction: str | None = None
    write: WriteGrant | None = None


@dataclass(frozen=True)
class TraceKey:
    platform: str
    app_id: str
    case_id: str
    rule_revision: str
    entry_signature: str
    binding_revision: str
    layout: str


class DeviceAdapter(Protocol):
    """Snapshot IDs are unique within a session. Revalidate foreground and
    element freshness before dispatch; ambiguous sends raise UNKNOWN.
    """

    def preflight(self, app_id: str, build: str) -> None: ...
    def capabilities(self) -> frozenset[Capability]: ...
    def open(self, device_key: str) -> DeviceContext: ...
    def launch(self) -> None: ...
    def close(self) -> None: ...
    def observe(self) -> Snapshot: ...
    def screenshot(self, snapshot: Snapshot) -> bytes: ...
    def observe_webview(self, snapshot: Snapshot, timeout_ms: int) -> Snapshot: ...
    def gesture(self, command: Gesture) -> ActionReceipt: ...
    def tap(self, target: Element) -> ActionReceipt: ...
    def input(self, target: Element, value: str) -> ActionReceipt: ...
    def scroll(self, target: Element, direction: str) -> ActionReceipt: ...
    def back(self, target: Element, expected_page: str) -> ActionReceipt: ...
    def health(self) -> bool: ...
    def reconnect(self) -> DeviceContext: ...
