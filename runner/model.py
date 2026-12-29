from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True)
class CaseStep:
    id: str
    tool: str
    args: dict[str, Any] = field(default_factory=dict)
    expect_text: tuple[str, ...] = ()
    timeout: float | None = None
    match_mode: str = "normalized"
    expect_change: bool | None = None
    max_scrolls: int = 4
    screen_size: str | None = None

    def argument_error(self) -> str | None:
        if self.tool == "tap" and not self.args.get("target"):
            return f"tap step has no target: {self.id}"
        if self.tool == "open_app" and "app" in self.args and not self.args["app"]:
            return f"open_app has no app: {self.id}"
        return None

    @classmethod
    def from_mapping(cls, value: dict[str, Any]) -> "CaseStep":
        expected = value.get("expect_text", ())
        if isinstance(expected, str):
            expected = (expected,)
        return cls(
            id=str(value["id"]),
            tool=str(value["tool"]),
            args=dict(value.get("args", {})),
            expect_text=tuple(str(item) for item in expected),
            match_mode=value.get("match_mode", "normalized"),
            expect_change=value.get("expect_change"),
            screen_size=value.get("screen_size"),
            max_scrolls=value.get("max_scrolls", 4),
            timeout=float(value["timeout"]) if value.get("timeout") is not None else None,
        )


@dataclass(frozen=True)
class TestCase:
    id: str
    title: str
    app: str
    steps: tuple[CaseStep, ...]
    final_expect_text: tuple[str, ...] = ()
    origin: dict[str, Any] = field(default_factory=dict)
    snapshot: dict[str, Any] = field(default_factory=dict, repr=False)
    requirement: dict[str, Any] = field(default_factory=dict, repr=False)

    def is_list_entry(self, index: int) -> bool:
        """A bounded search, a label check, then a tap with a distinct destination."""
        if index < 2:
            return False
        gesture, check, tap = self.steps[index-2:index+1]
        target = tap.args.get("target")
        if not isinstance(target, dict) or tap.tool != "tap" or not tap.expect_change:
            return False
        name = target.get("text") or target.get("label")
        return (gesture.tool in {"scroll", "swipe"} and check.tool == "look"
                and name in check.expect_text and name in tap.expect_text and len(tap.expect_text) > 1)

    @classmethod
    def from_mapping(cls, value: dict[str, Any]) -> "TestCase":
        expected = value.get("final_expect_text", ())
        if isinstance(expected, str):
            expected = (expected,)
        return cls(
            id=str(value["id"]),
            title=str(value.get("title", value["id"])),
            app=str(value["app"]),
            steps=tuple(CaseStep.from_mapping(step) for step in value.get("steps", [])),
            snapshot=value,
            final_expect_text=tuple(str(item) for item in expected),
        )


@dataclass
class RunState:
    run_id: str
    case_id: str
    title: str
    status: str = "pending"
    current_step: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    result: str | None = None
    error: str | None = None
    evidence_dir: str | None = None
    owner: str = "runner"
    events_file: str | None = None
    handoff_id: str | None = None
    lease_id: str | None = None
    agent_session_id: str | None = None
    candidate_path_id: str | None = None
    host_assertion: dict[str, Any] | None = None

    origin: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result.update(result.pop("origin"))
        return result


class RunCancelled(RuntimeError):
    """Raised when a cooperative run cancellation was requested."""
