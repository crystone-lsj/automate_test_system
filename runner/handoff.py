from __future__ import annotations

import json
import os
import re
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any

from .goal_evidence import case_goals
from .model import CaseStep, TestCase, utc_now


_SENSITIVE = re.compile(r"password|^pass$|token|secret|authorization|cookie|api[_-]?key|credential|account", re.I)


def sanitize(value: Any, key: str | None = None) -> Any:
    if key and _SENSITIVE.search(key):
        return "[redacted]"
    if isinstance(value, dict):
        result = {str(k): sanitize(v, str(k)) for k, v in value.items()}
        if str(value.get("tool", "")).removeprefix("mcp__tapwright__") == "type_text":
            for name in ("text", "response_text", "error", "result"):
                if name in result:
                    result[name] = "[redacted]"
            for name in ("args", "arguments"):
                if isinstance(result.get(name), dict):
                    result[name] = {k: "[redacted]" for k in result[name]}
                elif name in result:
                    result[name] = "[redacted]"
        return result
    if isinstance(value, list):
        return [sanitize(item) for item in value]
    if isinstance(value, tuple):
        return [sanitize(item) for item in value]
    return value


def source_paths(case: TestCase) -> dict[str, Any]:
    configured = {
        "ios": os.environ.get("IOS_SOURCE_ROOT") or case.requirement.get("source_repository")
               or "~/develop/ios/newIos/ios-assets/apps/gslearnwhat/GSLearnwhat",
        "h5": os.environ.get("H5_SOURCE_ROOT") or case.requirement.get("h5_repository")
              or "~/develop/h5/app_inner_h5/gs-vue",
    }
    result = {}
    for key, raw in configured.items():
        path = Path(str(raw))
        try:
            path = path.expanduser()
            available = path.is_dir()
        except (OSError, RuntimeError, ValueError):
            available = False
        result[key] = {"path": str(path), "available": available}
    return result


def related_cases(case: TestCase, root: Path | None) -> list[dict[str, Any]]:
    """Find a few same-app examples without making unavailable history a blocker."""
    from .cases import CaseCatalog

    if not root or not root.is_dir():
        return []

    def targets(item):
        return {str(t.get("label") or t.get("text")) for step in item.steps
                for t in [step.args.get("target")] if isinstance(t, dict) and (t.get("label") or t.get("text"))}

    current = targets(case)
    matches = []
    catalog = CaseCatalog(root)
    try:
        dirs = [catalog.root] + sorted(p for p in catalog.root.iterdir() if p.is_dir() and not p.is_symlink() and not p.name.startswith("."))
    except OSError:
        return []
    for directory in dirs:
        try:
            examples = catalog._load_suite(directory, recursive=directory != catalog.root)
        except (OSError, ValueError, TypeError, KeyError):
            continue
        for item in examples:
            if item.app != case.app or item.origin.get("case_revision") == case.origin.get("case_revision"):
                continue
            overlap = current & targets(item)
            score = 10 * (item.id == case.id) + 3 * (item.origin["suite"] == case.origin.get("suite")) + len(overlap)
            if score:
                matches.append((score, {"id": item.id, "title": item.title, **item.origin,
                                        "shared_targets": sorted(overlap),
                                        "path": str(root / item.origin["suite"] / item.origin["case_file"]),
                                        "steps": [{"id": s.id, "tool": s.tool, "args": s.args,
                                                   "expect_text": list(s.expect_text)} for s in item.steps
                                                  if s.tool in {"tap", "back", "scroll", "swipe"}][:12]}))
    return sanitize([v for _, v in sorted(matches, key=lambda pair: -pair[0])[:3]])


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
    completed_steps: list[str] | None = None,
    history_root: Path | None = None,
    goal_results: list | None = None,
) -> dict[str, Any]:
    snapshot = case.snapshot or {"id": case.id, "title": case.title, "app": case.app,
                                 "steps": [asdict(s) for s in case.steps],
                                 "final_expect_text": list(case.final_expect_text)}
    done = completed_steps or []
    handoff = {
        "case_json": sanitize(snapshot),
        "source_paths": source_paths(case),
        "business_goal": sanitize({"title": case.title, "goals": case_goals(case),
                                   "guidance": snapshot.get("guidance", ""),
                                   "checkpoints": [{"step_id": s.id, "expected": list(s.expect_text)}
                                                   for s in case.steps if s.expect_text],
                                   "final": list(case.final_expect_text)}),
        "goal_results": goal_results or [],
        "completed_steps": done,
        "interruption": "final_assertion" if len(done) == len(case.steps) else "step",
        "action_receipt": (f"{current_step.id}.action.json" if current_step
                           and (run_dir / f"{current_step.id}.action.json").exists() else None),
        "remaining_steps": [s.id for s in case.steps if s.id not in done],
        "interrupted_step": sanitize(asdict(current_step)) if current_step else None,
        "related_formal_cases": related_cases(case, history_root),
        "trace_file": "agent-trace.jsonl",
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
            "历史用例和脚本仅供参考，可以按业务目标纠正错误步骤，自主选择定位、等待、滚动和返回方式",
            "可只读查询源码和历史用例。设备操作使用官方 Tapwright，写入结果不明时先核查现场",
            "以实际详情页和控件验证跳转，入口同名文字不足以证明跳转成功。关键页面保留截图",
            "每次动作后重新 look，不能把 action delivered 当成业务成功",
            "完成后提交结构化 outcome 和证据，由宿主再次断言",
        ],
    }
    (run_dir / "handoff.json").write_text(json.dumps(handoff, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return handoff
