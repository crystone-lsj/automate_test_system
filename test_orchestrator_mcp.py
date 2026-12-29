#!/usr/bin/env python3
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from runner.orchestrator import OrchestratorError, OrchestratorService


CASE_SCOPE = {
    "source": {"type": "string", "enum": ["formal", "candidate"], "default": "formal",
               "description": "formal 读取 flows，candidate 读取候选清单。执行不改变审核状态或晋级。"},
    "suite": {"type": "string", "minLength": 1, "description": "需求目录，同名用例必须指定"},
}


TOOLS = [
    {
        "name": "agent_cases",
        "description": "管理独立的探索版本。list 列出指定 suite 的版本，import-run 从已成功接管的 run_id 整理用例，rebuild 按当前规则从 run_id 重新生成，路径变化时另存新版。其他操作指定 suite、case_id 和 version。仅 replay 操作设备。approved、rejected 和正式 promote 须提供当前 revision，用户确认后才能审核或晋级。promote 支持 dry_run 和 overwrite。",
        "inputSchema": {"type": "object", "properties": {
            "action": {"type": "string", "enum": ["list", "validate", "replay", "approved", "rejected",
                                                     "pin", "unpin", "promote", "import-run", "rebuild"]},
            "suite": {"type": "string"}, "case_id": {"type": "string"}, "version": {"type": "integer", "minimum": 1},
            "run_id": {"type": "string"}, "revision": {"type": "string"},
            "overwrite": {"type": "boolean"}, "dry_run": {"type": "boolean"}, "reuse_daemon": {"type": "boolean"},
            "timeout_seconds": {"type": "number", "minimum": 1},
            "agent_timeout_seconds": {"type": "number", "minimum": 30}},
            "required": ["action"], "additionalProperties": False},
    },
    {
        "name": "list_cases",
        "description": "列出测试用例仓库中的声明式用例。",
        "inputSchema": {"type": "object", "properties": {**CASE_SCOPE, "include_steps": {"type": "boolean"}}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "start_run",
        "description": "启动一条测试用例。运行在后台执行，返回 run_id，不需要 Codex 运行 shell。",
        "inputSchema": {"type": "object", "properties": {**CASE_SCOPE, "case_id": {"type": "string", "minLength": 1}, "reuse_daemon": {"type": "boolean"}}, "required": ["case_id"], "additionalProperties": False},
    },
    {
        "name": "run_case",
        "description": "一次调用完成测试启动、状态监控、Agent 接管、官方 Tapwright 执行、宿主核验和报告输出。",
        "inputSchema": {"type": "object", "properties": {**CASE_SCOPE, "case_id": {"type": "string", "minLength": 1}, "timeout_seconds": {"type": "number", "minimum": 1, "maximum": 3600}, "agent_timeout_seconds": {"type": "number", "minimum": 30, "maximum": 1800}, "reuse_daemon": {"type": "boolean"}}, "required": ["case_id"], "additionalProperties": False},
    },
    {
        "name": "run_suite",
        "description": "按指定来源和套件顺序执行全部测试用例，并返回整套汇总报告。默认会继续执行后续用例。",
        "inputSchema": {"type": "object", "properties": {**CASE_SCOPE, "timeout_seconds": {"type": "number", "minimum": 1, "maximum": 3600}, "agent_timeout_seconds": {"type": "number", "minimum": 30, "maximum": 1800}, "reuse_daemon": {"type": "boolean"}, "stop_on_failure": {"type": "boolean"}}, "required": ["suite"], "additionalProperties": False},
    },
    {
        "name": "health_check",
        "description": "检查 Tapwright、设备配置及本机 OCR 能力。OCR 不可用时返回警告，允许继续测试。",
        "inputSchema": {"type": "object", "properties": {"run_doctor": {"type": "boolean"}}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "get_run_status",
        "description": "读取测试运行的当前状态、步骤和结果。",
        "inputSchema": {"type": "object", "properties": {"run_id": {"type": "string", "minLength": 1}}, "required": ["run_id"], "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "wait_run",
        "description": "等待测试运行完成或直到超时。",
        "inputSchema": {"type": "object", "properties": {"run_id": {"type": "string", "minLength": 1}, "timeout_seconds": {"type": "number", "minimum": 0, "maximum": 3600}}, "required": ["run_id"], "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "list_runs",
        "description": "读取最近的测试运行记录，可按用例和状态过滤。",
        "inputSchema": {"type": "object", "properties": {"source": {"type": "string", "enum": ["candidate", "formal"]}, "suite": CASE_SCOPE["suite"], "case_id": {"type": "string"}, "status": {"type": "string"}, "limit": {"type": "integer", "minimum": 1, "maximum": 100}}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "validate_case",
        "description": "在启动前校验声明式用例的结构、工具和关键参数。",
        "inputSchema": {"type": "object", "properties": {**CASE_SCOPE, "case_id": {"type": "string", "minLength": 1}}, "required": ["case_id"], "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "cancel_run",
        "description": "请求停止正在执行的测试。取消在当前 Tapwright 调用返回后生效。",
        "inputSchema": {"type": "object", "properties": {"run_id": {"type": "string", "minLength": 1}, "reason": {"type": "string"}}, "required": ["run_id"], "additionalProperties": False},
    },
    {
        "name": "get_run_events",
        "description": "增量读取运行事件，适合 Codex 监控执行进度。",
        "inputSchema": {"type": "object", "properties": {"run_id": {"type": "string", "minLength": 1}, "after": {"type": "integer", "minimum": 0}, "limit": {"type": "integer", "minimum": 1, "maximum": 1000}}, "required": ["run_id"], "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "get_handoff",
        "description": "读取运行器生成的 Agent 接管上下文。",
        "inputSchema": {"type": "object", "properties": {"run_id": {"type": "string", "minLength": 1}}, "required": ["run_id"], "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "takeover_run",
        "description": "让 Codex 获得设备独占租约并创建新的 Agent 接管会话。交互接管时请通过 agent_call 使用官方 Tapwright 并自动留存记录。",
        "inputSchema": {"type": "object", "properties": {"run_id": {"type": "string", "minLength": 1}, "owner": {"type": "string", "minLength": 1}}, "required": ["run_id"], "additionalProperties": False},
    },
    {
        "name": "agent_call",
        "description": "交互接管时通过当前租约调用官方 Tapwright，逐条记录参数、结果和截图。look 默认 screenshot=true、ocr=false，可显式启用 OCR。每次仅转发一次。",
        "inputSchema": {"type": "object", "properties": {
            "run_id": {"type": "string", "minLength": 1}, "lease_id": {"type": "string", "minLength": 1},
            "tool": {"type": "string", "pattern": "^[a-z][a-z0-9_]*$"}, "arguments": {"type": "object"}},
            "required": ["run_id", "lease_id", "tool"], "additionalProperties": False},
    },
    {
        "name": "submit_agent_result",
        "description": "提交 Agent 的结构化结果。宿主会重新 look 并独立断言，最终结果只接受 PASS、FAIL、BLOCKED、UNKNOWN。",
        "inputSchema": {"type": "object", "properties": {"run_id": {"type": "string", "minLength": 1}, "lease_id": {"type": "string"}, "result": {"oneOf": [{"type": "object"}, {"type": "string"}]}}, "required": ["run_id", "result"], "additionalProperties": False},
    },
    {
        "name": "release_run",
        "description": "释放 Agent 的设备租约。没有提交结果时，运行会被记为 UNKNOWN。",
        "inputSchema": {"type": "object", "properties": {"run_id": {"type": "string", "minLength": 1}, "owner": {"type": "string"}}, "required": ["run_id"], "additionalProperties": False},
    },
    {
        "name": "verify_run",
        "description": "读取运行结果并进行宿主侧最终核验。",
        "inputSchema": {"type": "object", "properties": {"run_id": {"type": "string", "minLength": 1}, "expected_result": {"type": "string", "enum": ["PASS", "FAIL", "BLOCKED", "UNKNOWN", "CANCELLED"]}}, "required": ["run_id"], "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "get_report",
        "description": "读取运行状态、事件和证据文件清单。",
        "inputSchema": {"type": "object", "properties": {"run_id": {"type": "string", "minLength": 1}}, "required": ["run_id"], "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "list_paths",
        "description": "列出 Agent 或脚本产生的候选路径和正式路径。",
        "inputSchema": {"type": "object", "properties": {"status": {"type": "string", "enum": ["candidate", "formal"]}, "limit": {"type": "integer", "minimum": 1, "maximum": 500}}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "get_path",
        "description": "读取一条候选路径或正式路径的完整动作、快照和断言。",
        "inputSchema": {"type": "object", "properties": {"path_id": {"type": "string", "minLength": 1}}, "required": ["path_id"], "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "replay_path",
        "description": "在新的官方 Tapwright Session 中严格回放一条路径，并返回 PASS、FAIL 或 BLOCKED。",
        "inputSchema": {"type": "object", "properties": {"path_id": {"type": "string", "minLength": 1}}, "required": ["path_id"], "additionalProperties": False},
    },
    {
        "name": "promote_path",
        "description": "只有关联回放结果为 PASS 时，才将候选路径晋升为正式路径。",
        "inputSchema": {"type": "object", "properties": {"path_id": {"type": "string", "minLength": 1}, "replay_id": {"type": "string", "minLength": 1}}, "required": ["path_id", "replay_id"], "additionalProperties": False},
    },
]


def result(value: Any, is_error: bool = False) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False, indent=2)}], "isError": is_error}


def dispatch(service: OrchestratorService, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    source = arguments.get("source", "formal")
    suite = arguments.get("suite")
    if name == "agent_cases":
        return service.agent_cases(**arguments)
    if name == "list_cases":
        return service.list_cases(bool(arguments.get("include_steps", False)), source=source, suite=suite)
    if name == "start_run":
        return service.start_run(arguments["case_id"], bool(arguments.get("reuse_daemon", False)), source=source, suite=suite)
    if name == "run_case":
        return service.run_case(
            arguments["case_id"],
            float(arguments.get("timeout_seconds", 1800)),
            float(arguments.get("agent_timeout_seconds", 900)),
            bool(arguments.get("reuse_daemon", False)), source=source, suite=suite,
        )
    if name == "run_suite":
        return service.run_suite(
            arguments["suite"],
            float(arguments.get("timeout_seconds", 1800)),
            float(arguments.get("agent_timeout_seconds", 900)),
            bool(arguments.get("reuse_daemon", False)),
            bool(arguments.get("stop_on_failure", False)), source=source,
        )
    if name == "health_check":
        return service.health_check(bool(arguments.get("run_doctor", True)))
    if name == "get_run_status":
        return service.get_run_status(arguments["run_id"])
    if name == "list_runs":
        return service.list_runs(arguments.get("case_id"), arguments.get("status"), int(arguments.get("limit", 20)),
                                 source=arguments.get("source"), suite=suite)
    if name == "validate_case":
        return service.validate_case(arguments["case_id"], source=source, suite=suite)
    if name == "cancel_run":
        return service.cancel_run(arguments["run_id"], str(arguments.get("reason", "user_requested")))
    if name == "wait_run":
        return service.wait_run(arguments["run_id"], float(arguments.get("timeout_seconds", 300)))
    if name == "get_run_events":
        return service.get_run_events(arguments["run_id"], int(arguments.get("after", 0)), int(arguments.get("limit", 100)))
    if name == "get_handoff":
        return service.get_handoff(arguments["run_id"])
    if name == "takeover_run":
        return service.takeover_run(arguments["run_id"], str(arguments.get("owner", "codex")))
    if name == "agent_call":
        return service.agent_call(arguments["run_id"], arguments["lease_id"], arguments["tool"], arguments.get("arguments", {}))
    if name == "submit_agent_result":
        return service.submit_agent_result(arguments["run_id"], arguments["result"], arguments.get("lease_id"))
    if name == "release_run":
        return service.release_run(arguments["run_id"], arguments.get("owner"))
    if name == "verify_run":
        return service.verify_run(arguments["run_id"], arguments.get("expected_result"))
    if name == "get_report":
        return service.get_report(arguments["run_id"])
    if name == "list_paths":
        return service.list_paths(arguments.get("status"), int(arguments.get("limit", 100)))
    if name == "get_path":
        return service.get_path(arguments["path_id"])
    if name == "replay_path":
        return service.replay_path(arguments["path_id"])
    if name == "promote_path":
        return service.promote_path(arguments["path_id"], arguments["replay_id"])
    raise OrchestratorError(f"未知工具: {name}")


def main() -> int:
    service = OrchestratorService(ROOT)
    for line in sys.stdin:
        try:
            request = json.loads(line)
            if "id" not in request:
                continue
            method = request.get("method")
            if method == "initialize":
                response = {"protocolVersion": request.get("params", {}).get("protocolVersion", "2025-06-18"), "capabilities": {"tools": {}}, "serverInfo": {"name": "test_orchestrator", "version": "0.6.0"}}
                print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": response}, ensure_ascii=False), flush=True)
            elif method == "ping":
                print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": {}}, ensure_ascii=False), flush=True)
            elif method == "tools/list":
                print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": {"tools": TOOLS}}, ensure_ascii=False), flush=True)
            elif method == "tools/call":
                name = request.get("params", {}).get("name")
                arguments = request.get("params", {}).get("arguments") or {}
                if not any(tool["name"] == name for tool in TOOLS):
                    print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "error": {"code": -32601, "message": f"未知工具: {name}"}}, ensure_ascii=False), flush=True)
                    continue
                try:
                    value = dispatch(service, name, arguments)
                    print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result(value)}, ensure_ascii=False), flush=True)
                except Exception as error:
                    print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result({"error": str(error)}, True)}, ensure_ascii=False), flush=True)
            else:
                print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "error": {"code": -32601, "message": "Unsupported method"}}, ensure_ascii=False), flush=True)
        except Exception as error:
            print(json.dumps({"jsonrpc": "2.0", "id": request.get("id") if isinstance(request, dict) else None, "error": {"code": -32603, "message": str(error)}}, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

