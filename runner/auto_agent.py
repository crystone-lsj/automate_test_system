from __future__ import annotations

import json
import os
import re
import signal
import shutil
import subprocess
from pathlib import Path
from typing import Any, Protocol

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

    def run(self, *, project_root: Path, run_dir: Path, session: dict[str, Any], handoff: dict[str, Any], timeout_seconds: float) -> dict[str, Any]:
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

只允许使用官方 `tapwright` MCP，工具名通常以 `mcp__tapwright__` 开头。禁止调用 `ios_test`、Appium、WDA 旧封装、`test_orchestrator` 或 shell 操作设备。
先观察当前页面，再使用最新观察结果选择动作。每次动作后重新 look。不能把 action delivered、Toast 或单次点击响应当作业务成功，必须确认后置业务状态。如果官方 Tapwright 返回 phone、WebDriverAgent、usbmuxd、connection refused 或 not connected to the phone 等设备连接错误，立即返回 BLOCKED，不要无限重试。

接管上下文：
{json.dumps(handoff, ensure_ascii=False, indent=2)}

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
        process = subprocess.Popen(
            command,
            cwd=project_root,
            # ``codex exec`` reads its prompt source from stdin when no EOF is
            # present.  The orchestrator is itself running behind a long-lived
            # MCP connection, so inheriting that stdin leaves the nested Agent
            # blocked in ``stdin.read_to_end`` before it can initialize MCP or
            # call Tapwright.  The prompt is already passed as the final CLI
            # argument, therefore this child must receive an explicit EOF.
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=(os.name != "nt"),
        )
        try:
            stdout, stderr = process.communicate(timeout=max(30.0, float(timeout_seconds)))
        except subprocess.TimeoutExpired as exc:
            self._terminate_process_group(process)
            stdout = self._coerce_output(exc.stdout)
            stderr = self._coerce_output(exc.stderr)
            stdout_path.write_text(stdout + ("\n" + stderr if stderr else ""), encoding="utf-8")
            raise AgentDriverError(f"Codex Agent 超时（{timeout_seconds:.0f} 秒），已终止 Agent 进程和 MCP 子进程") from exc
        stdout_path.write_text(stdout + ("\n" + stderr if stderr else ""), encoding="utf-8")
        completed = subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
        if completed.returncode:
            raise AgentDriverError(f"Codex Agent 退出码 {completed.returncode}: {(completed.stderr or completed.stdout)[-1000:]}")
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
        if parsed.outcome == "PASS" and not self._has_tapwright_call(stdout):
            raise AgentDriverError("Agent 返回 PASS，但事件流中没有检测到官方 Tapwright MCP 调用")
        return parsed.as_dict()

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
