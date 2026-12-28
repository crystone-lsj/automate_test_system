from __future__ import annotations

import json
import re
import uuid
from pathlib import Path
from typing import Any

from .model import CaseStep, TestCase, utc_now


_SENSITIVE = re.compile(r"pass(word)?|token|secret|authorization|cookie|api[_-]?key|credential|account", re.I)


def sanitize(value: Any, key: str | None = None) -> Any:
    if key and _SENSITIVE.search(key):
        return "[redacted]"
    if isinstance(value, dict):
        return {str(k): sanitize(v, str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [sanitize(item) for item in value]
    if isinstance(value, tuple):
        return [sanitize(item) for item in value]
    return value


def build_handoff(
    run_dir: Path,
    case: TestCase,
    current_step: CaseStep | None,
    reason: str,
    last_action: dict[str, Any] | None,
    last_response: dict[str, Any] | None,
    recent_events: list[dict[str, Any]],
    owner: str = "runner",
    lease: dict[str, Any] | None = None,
) -> dict[str, Any]:
    handoff = {
        "handoff_id": f"handoff_{uuid.uuid4().hex[:12]}",
        "created_at": utc_now(),
        "run_id": run_dir.name,
        "case_id": case.id,
        **case.origin,
        "case_snapshot": "case.snapshot.json" if case.snapshot else None,
        "title": case.title,
        "app": case.app,
        "failed_step": current_step.id if current_step else None,
        "current_step": current_step.id if current_step else None,
        "reason": reason,
        "expected_text": list(current_step.expect_text if current_step else case.final_expect_text),
        "final_expect_text": list(case.final_expect_text),
        "last_action": sanitize(last_action or {}),
        "last_response": sanitize(last_response or {}),
        "recent_events": sanitize(recent_events[-12:]),
        "evidence_dir": str(run_dir),
        "next_goal": f"继续完成用例“{case.title}”，并独立核对最终结果。",
        "ownership": {"owner": owner, "lease": sanitize(lease or {})},
        "instructions": [
            "只能使用官方 Tapwright MCP 观察和操作当前 App",
            "每次动作后重新 look，不能把 action delivered 当成业务成功",
            "完成后提交结构化 outcome 和证据，由宿主再次断言",
        ],
    }
    (run_dir / "handoff.json").write_text(json.dumps(handoff, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return handoff
