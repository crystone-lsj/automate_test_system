from __future__ import annotations

import json
import os
import re
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any

from knowledge.history import search_history
from .goal_evidence import case_goals
from .observation import labels, response_text
from .model import CaseStep, TestCase, utc_now


_SENSITIVE = re.compile(r"password|^pass$|token|secret|authorization|cookie|api[_-]?key|credential|account", re.I)

RECOVERY_GUIDANCE = (
    "默认使用 look(screenshot=true, ocr=false)，结合原生元素和最新截图观察。"
    "元素树为空时也可根据截图判断，按屏幕点坐标操作。文字难辨时可自主使用 ocr=true 辅助。"
    "临时引用失效时重新观察定位，不复用历史坐标。"
    "工具参数错误时按官方工具定义和最新页面自行修正。设备连接异常时先诊断，短暂等待后用只读 look 有限重试，"
    "恢复后重新确认页面。启动中断时先确认目标 App 和初始页面。未知异常结合中断原因、历史步骤和现场自行选择路径。"
    "提交、拍照、上传等动作可能已生效时，先查证结果，避免重复执行。"
    "确认环境仍不可用才返回 BLOCKED，记录尝试及原因。证据不足时返回 UNKNOWN。用户停止时立即停止操作。"
)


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


def _target(step):
    target = step.args.get("target")
    if not isinstance(target, dict):
        return ""
    return str(target.get("text") or target.get("label") or "")


def _history(case, root, candidates, run_dir, current, done, last_response, reason, goal_results):
    if root is None:
        return {"matches": [], "common_behaviors": []}
    pending = [s for s in case.steps if s.id not in done]
    focus = [_target(current), *current.expect_text] if current and pending else list(case.final_expect_text)
    if not any(focus):
        focus.extend(_target(s) for s in pending[:3])
    query = [case.title, *case.final_expect_text, *(_target(s) for s in pending)]
    passed = {g["id"] for g in goal_results or [] if g.get("result") == "PASS"}
    for goal in case_goals(case):
        if isinstance(goal, dict) and goal.get("id") not in passed:
            query.extend(str(goal.get(k, "")) for k in ("via", "header", "button", "group", "expect_text"))
    visible = labels(response_text(last_response or {}))
    return search_history(" ".join(query), app=case.app, flows=root, candidates=candidates,
                          reports=run_dir.parent, focus=" ".join(focus),
                          context=" ".join([reason, *visible]), case_id=case.id,
                          suite=case.origin.get("suite", ""), exclude_run=run_dir.name,
                          exclude_revision=case.origin.get("case_revision", ""), limit=3)


def _formal_references(history, case):
    # Keep the old handoff field for clients that have not switched to history yet.
    targets = {_target(s) for s in case.steps}
    return [{"id": m["id"], "title": m["title"], "suite": m["suite"],
             "shared_targets": sorted(targets.intersection(m["route"])),
             "case_revision": m["case_revision"], "steps": m["steps"], **source}
            for m in history["matches"] for source in m["sources"] if source["source"] == "formal"]


def related_cases(case: TestCase, root: Path | None) -> list[dict[str, Any]]:
    if not root:
        return []
    return _formal_references(search_history(
        " ".join([case.title, *(_target(s) for s in case.steps)]), app=case.app, flows=root,
        suite=case.origin.get("suite", ""), case_id=case.id,
        exclude_revision=case.origin.get("case_revision", ""), limit=3), case)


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
    candidate_root: Path | None = None,
    error_type: str | None = None,
    ocr_fallback: dict | None = None,
) -> dict[str, Any]:
    snapshot = case.snapshot or {"id": case.id, "title": case.title, "app": case.app,
                                 "steps": [asdict(s) for s in case.steps],
                                 "final_expect_text": list(case.final_expect_text)}
    done = completed_steps or []
    history = _history(case, history_root, candidate_root, run_dir, current_step, set(done),
                       last_response, reason, goal_results)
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
        "interruption": ("final_assertion" if len(done) == len(case.steps) else
                         "startup" if current_step is None else "step"),
        "error_type": error_type,
        "ocr_fallback": ocr_fallback,
        "action_receipt": (f"{current_step.id}.action.json" if current_step
                           and (run_dir / f"{current_step.id}.action.json").exists() else None),
        "remaining_steps": [s.id for s in case.steps if s.id not in done],
        "interrupted_step": sanitize(asdict(current_step)) if current_step else None,
        "history": history,
        "related_formal_cases": _formal_references(history, case),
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
            RECOVERY_GUIDANCE,
            "历史用例和脚本仅供参考，可以按业务目标纠正错误步骤，自主选择定位、等待、滚动和返回方式",
            "可只读查询源码和历史用例。设备操作使用官方 Tapwright，写入结果不明时先核查现场",
            "以实际详情页和控件验证跳转，入口同名文字不足以证明跳转成功。关键页面保留截图",
            "每次动作后重新 look，不能把 action delivered 当成业务成功",
            "完成后提交结构化 outcome 和证据，由宿主再次断言",
        ],
    }
    (run_dir / "handoff.json").write_text(json.dumps(handoff, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return handoff
