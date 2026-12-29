from __future__ import annotations

import json
import os
import re
import signal
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Protocol

from .agent_trace import codex_call, collect, record
from .handoff import sanitize
from .agent_session import AgentResultError, parse_agent_result


class AgentDriver(Protocol):
    def run(self, *, project_root: Path, run_dir: Path, session: dict[str, Any], handoff: dict[str, Any], timeout_seconds: float) -> dict[str, Any]:
        ...


class AgentDriverError(RuntimeError):
    pass


class CodexCliAgentDriver:
    """Run a fresh Codex Agent with the official Tapwright MCP only."""

    def __init__(self, codex_bin: str | None = None):
        self.codex_bin = codex_bin or os.environ.get("CODEX_BIN") or shutil.which("codex")

    def run(self, *, project_root: Path, run_dir: Path, session: dict[str, Any], handoff: dict[str, Any],
            timeout_seconds: float, cancel_event: threading.Event | None = None) -> dict[str, Any]:
        if not self.codex_bin:
            raise AgentDriverError("找不到 codex 可执行文件")
        schema_path = run_dir / "agent-result.schema.json"
        output_path = run_dir / "agent-final.json"
        stdout_path = run_dir / "agent-codex-events.jsonl"
        # Codex CLI validates the output schema before starting the model. Keep
        # the action/evidence arrays structurally valid for current CLI
        # versions by declaring their item type explicitly.
        schema_path.write_text(json.dumps({
            "type": "object",
            "additionalProperties": False,
            "required": ["outcome", "protocol", "confidence", "summary", "observed_goal", "actions", "evidence", "blocked_reason"],
            "properties": {
                "outcome": {"type": "string", "enum": ["PASS", "FAIL", "BLOCKED", "UNKNOWN"]},
                "protocol": {"type": "string", "enum": ["official-tapwright-mcp"]},
                "confidence": {"type": "string"},
                "summary": {"type": "string"},
                "observed_goal": {"type": "string"},
                # Structured Outputs requires every nested object to opt out
                # of additional properties. Strings keep the protocol stable
                # while still recording a concise action/evidence trail.
                "actions": {"type": "array", "items": {"type": "string"}},
                "evidence": {"type": "array", "items": {"type": "string"}},
                "blocked_reason": {"type": ["string", "null"]},
            },
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        prompt = f"""你是移动端测试接管 Agent。你拥有当前用例的设备控制权，必须完成 handoff 中的目标。

先查看 history.common_behaviors 和 history.matches，结合当前页面选择可用步骤。如有 history.current_version，可查看当前脚本的过往表现。历史记录仅供参考，不照搬历史数据和坐标。采纳时在 evidence 说明来源和调整。
可只读检索 handoff 指定的 iOS、H5 源码和历史用例。脚本是参考，按实际业务目标自主修正错误步骤。使用带截图的 look 保存关键页面。设备操作只使用官方 `tapwright` MCP，工具名通常以 `mcp__tapwright__` 开头。禁止调用其他设备工具、`test_orchestrator` 或 shell 操作设备。
结合 goal_results 自主决定顺序，在 evidence 中分目标写明观察依据、脚本偏差和修复建议。按 Session 中的恢复提示处理异常，恢复后根据最新观察继续。每次动作后重新 look，默认显式传 screenshot=true, ocr=false，必要时自主启用 OCR。不能把 action delivered、Toast 或单次点击响应当作业务成功，必须确认后置业务状态。

接管上下文：
请读取完整接管文件 {run_dir / "handoff.json"}。其中包含完整测试 JSON、源码路径、已完成步骤、目标及相关历史用例。\n{json.dumps({key: handoff.get(key) for key in ("title", "current_step", "reason", "next_goal", "completed_steps", "source_paths")}, ensure_ascii=False)}

Session：
{json.dumps(session, ensure_ascii=False, indent=2)}

完成或无法继续时，只返回符合 JSON Schema 的 JSON。protocol 必须填写 `official-tapwright-mcp`。actions 和 evidence 必须是字符串数组。不要输出 Markdown，不要输出解释文字。
"""
        command = [
            self.codex_bin,
            "exec",
            "--cd", str(project_root),
            # The takeover Agent must be able to request approval for
            # side-effecting official Tapwright MCP calls. In a non-interactive
            # ``codex exec`` process there is no person to answer prompts, so
            # route eligible requests through Codex's automatic reviewer.
            "--approve-for-me",
            "--skip-git-repo-check",
            "--ephemeral",
            "--color", "never",
            "--json",
            "--output-schema", str(schema_path),
            "--output-last-message", str(output_path),
            # The Agent's only device channel is the official Tapwright MCP.
            # Disable recursive/legacy servers while explicitly enabling the
            # registered Tapwright server from Codex configuration.
            "-c", "mcp_servers.tapwright.enabled=true",
            "-c", "mcp_servers.ios_test.enabled=false",
            "-c", "mcp_servers.test_orchestrator.enabled=false",
            prompt,
        ]
        # Use a process group so a timed-out Codex process cannot leave its
        # MCP child process and device overlay behind. ``subprocess.run`` only
        # terminates the direct child, which is insufficient for this flow.
        # Drain stdout as events arrive, including a partial run that times out.
        # Keep stderr off the JSONL stream. No parent MCP stdin is inherited.
        with tempfile.TemporaryFile(mode="w+t", encoding="utf-8") as errors:
            if cancel_event is not None and cancel_event.is_set():
                raise AgentDriverError("接管已取消")
            process = subprocess.Popen(command, cwd=project_root, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.PIPE, stderr=errors, text=True, errors="replace",
                                       start_new_session=(os.name != "nt"))
            capture_errors = []

            def capture():
                try:
                    with process.stdout as stream, stdout_path.open("w", encoding="utf-8") as log:
                        pending = {}
                        for line in stream:
                            self._store_event(run_dir, log, line, pending)
                        for call in pending.values():
                            record(run_dir, **{**call, "status": "interrupted", "result": {}})
                except Exception as exc:
                    capture_errors.append(str(exc))

            reader = threading.Thread(target=capture, daemon=True)
            reader.start()
            try:
                deadline = time.monotonic() + max(30.0, float(timeout_seconds))
                while process.poll() is None:
                    if cancel_event is not None and cancel_event.is_set():
                        self._terminate_process_group(process)
                        raise AgentDriverError("接管已取消")
                    remaining = deadline - time.monotonic()
                    try:
                        process.wait(timeout=min(0.25, max(0, remaining)))
                    except subprocess.TimeoutExpired:
                        if time.monotonic() >= deadline:
                            raise
            except subprocess.TimeoutExpired as exc:
                self._terminate_process_group(process)
                raise AgentDriverError(f"Codex Agent 超时（{timeout_seconds:.0f} 秒），已终止 Agent 进程和 MCP 子进程") from exc
            finally:
                reader.join(timeout=5)
            if reader.is_alive() or capture_errors:
                raise AgentDriverError(f"Agent 事件流未完整写入: {capture_errors}")
            if process.returncode:
                errors.seek(0)
                raise AgentDriverError(f"Codex Agent 退出码 {process.returncode}: {errors.read()[-1000:]}")

        raw = output_path.read_text(encoding="utf-8").strip() if output_path.exists() else ""
        if not raw:
            raise AgentDriverError("Codex Agent 没有返回结构化结果")
        value = self._decode_json(raw)
        try:
            parsed = parse_agent_result(value)
        except AgentResultError as exc:
            raise AgentDriverError(str(exc)) from exc
        # A model can accidentally claim success without invoking any tool.
        # Accept PASS only when the Codex event stream proves that the
        # registered official Tapwright MCP was actually called.
        if parsed.outcome == "PASS" and not any(row["source"] == "codex" and row["status"] == "completed"
                                                for row in collect(run_dir)):
            raise AgentDriverError("Agent 返回 PASS，但事件流中没有检测到官方 Tapwright MCP 调用")
        return parsed.as_dict()

    @staticmethod
    def _store_event(run_dir: Path, log, line: str, pending=None) -> None:
        try:
            event = json.loads(line)
        except ValueError:
            return
        if not isinstance(event, dict):
            return
        if pending is not None and event.get("type") == "item.started":
            started = codex_call({**event, "type": "item.completed"})
            if started and started["call_id"]:
                pending[started["call_id"]] = started
        call = codex_call(event)
        if call:
            if pending is not None:
                pending.pop(call["call_id"], None)
            row = record(run_dir, **call)
            # Keep the native event envelope but store image bytes only once.
            item = event.get("item", event)
            item["arguments"] = row["arguments"]
            item["result"] = {"text": row["text"], "screenshot": row["screenshot"]}
        log.write(json.dumps(sanitize(event), ensure_ascii=False) + "\n")
        log.flush()

    @staticmethod
    def _coerce_output(value: str | bytes | None) -> str:
        if value is None:
            return ""
        if isinstance(value, bytes):
            return value.decode("utf-8", errors="replace")
        return value

    @staticmethod
    def _terminate_process_group(process: subprocess.Popen[str]) -> None:
        if process.poll() is not None:
            return
        try:
            if os.name != "nt":
                os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
        finally:
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass

    @staticmethod
    def _has_tapwright_call(event_stream: str) -> bool:
        normalized = event_stream.lower()
        if "mcp_tool_call" not in normalized and "tool_call" not in normalized:
            return False
        server_match = re.search(r"(?:server|mcp_server)[=:]\s*[\"']?tapwright\b", normalized)
        json_server_match = re.search(r"[\"'](?:server|mcp_server)[\"']\s*:\s*[\"']tapwright[\"']", normalized)
        return bool(server_match or json_server_match)

    @staticmethod
    def _decode_json(raw: str) -> dict[str, Any]:
        candidates = [raw]
        fenced = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", raw, flags=re.S | re.I)
        candidates.extend(fenced)
        decoder = json.JSONDecoder()
        for candidate in candidates:
            try:
                value = json.loads(candidate)
                if isinstance(value, dict):
                    return value
            except json.JSONDecodeError:
                pass
            for match in re.finditer(r"\{", candidate):
                try:
                    value, _ = decoder.raw_decode(candidate[match.start():])
                    if isinstance(value, dict):
                        return value
                except json.JSONDecodeError:
                    continue
        raise AgentDriverError("无法从 Codex Agent 输出中解析 JSON")
