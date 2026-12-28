from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from typing import Any

from .handoff import RECOVERY_GUIDANCE


AGENT_OUTCOMES = {"PASS", "FAIL", "BLOCKED", "UNKNOWN"}


@dataclass(frozen=True)
class AgentResult:
    outcome: str
    protocol: str = ""
    confidence: str = "unknown"
    summary: str = ""
    observed_goal: str = ""
    actions: list[dict[str, Any]] = field(default_factory=list)
    evidence: list[dict[str, Any]] = field(default_factory=list)
    blocked_reason: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "outcome": self.outcome,
            "protocol": self.protocol,
            "confidence": self.confidence,
            "summary": self.summary,
            "observed_goal": self.observed_goal,
            "actions": self.actions,
            "evidence": self.evidence,
            "blocked_reason": self.blocked_reason,
        }


class AgentResultError(ValueError):
    pass


def parse_agent_result(value: Any) -> AgentResult:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError as exc:
            raise AgentResultError("Agent 结果不是合法 JSON") from exc
    if not isinstance(value, dict):
        raise AgentResultError("Agent 结果必须是 JSON 对象")
    outcome = str(value.get("outcome", "UNKNOWN")).upper()
    if outcome not in AGENT_OUTCOMES:
        raise AgentResultError(f"非法 Agent outcome: {outcome}")
    actions = value.get("actions", [])
    evidence = value.get("evidence", [])
    if not isinstance(actions, list) or not isinstance(evidence, list):
        raise AgentResultError("actions 和 evidence 必须是数组")

    def normalize_items(items: list[Any]) -> list[dict[str, Any]]:
        normalized: list[dict[str, Any]] = []
        for item in items:
            if isinstance(item, dict):
                normalized.append(item)
            elif isinstance(item, str) and item.strip():
                # The Codex CLI schema intentionally uses string arrays to
                # remain compatible with its Structured Outputs validator.
                # Keep those entries instead of silently dropping the trail.
                normalized.append({"description": item})
        return normalized

    return AgentResult(
        outcome=outcome,
        protocol=str(value.get("protocol", "")),
        confidence=str(value.get("confidence", "unknown")),
        summary=str(value.get("summary", "")),
        observed_goal=str(value.get("observed_goal", "")),
        actions=normalize_items(actions),
        evidence=normalize_items(evidence),
        blocked_reason=str(value["blocked_reason"]) if value.get("blocked_reason") is not None else None,
        raw=value,
    )


class AgentSessionManager:
    """Creates a handoff session contract for a Codex Agent.

    The actual Codex desktop conversation owns the official Tapwright MCP
    calls. This manager owns session identity, prompt, result file and state.
    """

    def create(self, handoff: dict[str, Any], owner: str, lease: dict[str, Any]) -> dict[str, Any]:
        session_id = f"agent_{uuid.uuid4().hex[:12]}"
        prompt = (
            "你接管了一条移动端测试用例。设备操作使用官方 Tapwright。\n"
            f"目标：{handoff.get('next_goal', '')}\n"
            f"当前步骤：{handoff.get('current_step')}\n"
            f"接管原因：{handoff.get('reason')}\n"
            f"{RECOVERY_GUIDANCE}\n"
            "请阅读 handoff 的 case_json、business_goal、completed_steps、source_paths 和 history。"
            "history.common_behaviors 提供公共步骤，history.matches 按现场相关性及同版本独立通过率排序。"
            "如有 current_version，可查看当前脚本的过往表现。参考前核对适用条件，不照搬历史数据和坐标。采纳时在 evidence 说明来源和调整。"
            "脚本可能有误，可根据现场纠正步骤，自主选择路径。关键页面请用带截图的 look 取证。"
            "可只读查看源码及历史用例。结合 goal_results 自主决定顺序，记录各目标对应的观察、实际路径及脚本偏差。缺少跳转证据时说明缺口。"
            "规则：先 look，使用最新观察结果选择目标，每次动作后再次 look。不要依赖瞬时 Toast，必须确认业务最终状态。"
            "结束时返回 JSON：{outcome, protocol, confidence, summary, observed_goal, actions, evidence, blocked_reason}，其中 protocol 必须是 official-tapwright-mcp。"
        )
        return {
            "session_id": session_id,
            "case_origin": {key: handoff[key] for key in ("source", "suite", "case_id", "case_revision",
                                                         "suite_revision", "case_snapshot") if key in handoff},
            "owner": owner,
            "lease_id": lease.get("lease_id"),
            "app": handoff.get("app"),
            "protocol": "official-tapwright-mcp",
            "mcp_server": "tapwright",
            "session_binding": "shared-daemon",
            "prompt": prompt,
            "trace_file": "agent-trace.jsonl",
            "device_channel": "tapwright",
            "context_file": "handoff.json",
            "result_schema": {
                "outcome": sorted(AGENT_OUTCOMES),
                "protocol": "official-tapwright-mcp",
                "confidence": "string",
                "summary": "string",
                "observed_goal": "string",
                "actions": "array",
                "evidence": "array",
                "blocked_reason": "string|null",
            },
        }
