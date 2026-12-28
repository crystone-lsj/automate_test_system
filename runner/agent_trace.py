"""One observation format for Codex CLI, interactive and legacy takeovers."""
from __future__ import annotations

import base64
import json
import re
import tempfile
import threading
from pathlib import Path
from typing import Any

from .handoff import sanitize
from .model import utc_now
from .observation import response_text

TRACE = "agent-trace.jsonl"
_LOCK = threading.RLock()


def _read_lines(file: Path):
    if file.is_file():
        with file.open(encoding="utf-8", errors="replace") as stream:
            for line in stream:
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                if isinstance(item, dict):
                    yield item


def save_image(run_dir: Path, stem: str, result: dict, *, local: bool = False) -> str | None:
    """Persist MCP image bytes or a trusted Tapwright CLI temporary image."""
    data = None
    try:
        for part in result.get("content") or []:
            if isinstance(part, dict) and part.get("type") == "image" and part.get("data"):
                data = base64.b64decode(part["data"], validate=True)
                break
        if local and not data and result.get("image_path"):
            path = Path(result["image_path"])
            if (not path.is_symlink() and path.resolve().parent == Path(tempfile.gettempdir()).resolve()
                    and path.name.startswith("tapwright-") and path.is_file()):
                data = path.read_bytes()
        if not data:
            return None
        ext = ".jpg" if data.startswith(b"\xff\xd8") else ".png" if data.startswith(b"\x89PNG") else None
        if ext:
            target = run_dir / f"{Path(stem).name}{ext}"
            target.write_bytes(data)
            return target.name
    except (TypeError, OSError, ValueError):
        pass
    return None


def record(run_dir: Path, tool: str, arguments: dict, result: dict, *, source="interactive",
           status="completed", local=False, screenshot=None, at=None, call_id=None) -> dict:
    with _LOCK:
        trace = run_dir / TRACE
        sequence = 1
        if trace.exists():
            with trace.open("rb") as stream:
                sequence += sum(1 for _ in stream)
        context = run_dir / "handoff.json"
        handoff = json.loads(context.read_text(encoding="utf-8")) if context.is_file() else {}
        text = response_text(result)
        if result.get("isError") or result.get("is_error") or text.startswith("Error "):
            status = "failed"
        if tool == "type_text":
            text = "[redacted]"
            screenshot = None
        else:
            screenshot = save_image(run_dir, f"agent-screen-{sequence:04d}", result, local=local) or screenshot
        row = sanitize({
            "schema_version": 1, "sequence": sequence, "at": at or utc_now(),
            "run_id": run_dir.name, "handoff_id": handoff.get("handoff_id"),
            "step_id": handoff.get("current_step"), "source": source, "call_id": call_id,
            "tool": tool, "arguments": arguments, "status": status, "text": text,
            "screenshot": screenshot,
        })
        with trace.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
        return row


def codex_call(event: dict) -> dict | None:
    item = event.get("item", event)
    if not isinstance(item, dict) or item.get("type") not in {"mcp_tool_call", "tool_call"}:
        return None
    if event.get("type") in {"item.started", "item.updated"}:
        return None
    tool = str(item.get("tool") or item.get("name") or "")
    server = item.get("server") or item.get("mcp_server")
    if server != "tapwright" and not (not server and tool.startswith("mcp__tapwright__")):
        return None
    args = item.get("arguments", {})
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            args = {}
    result = item.get("result") or {"text": str(item.get("error") or "")}
    if isinstance(result, list):
        result = {"content": result}
    return {"tool": tool.removeprefix("mcp__tapwright__"),
            "arguments": args if isinstance(args, dict) else {},
            "result": result if isinstance(result, dict) else {"text": str(result)},
            "source": "codex", "call_id": item.get("id"), "at": event.get("timestamp"),
            "status": "failed" if item.get("error") else item.get("status", "completed")}


def collect(run_dir: Path, result: dict | None = None) -> list[dict[str, Any]]:
    """Import uninstrumented sessions once. Never guess device calls from prose."""
    with _LOCK:
        rows = list(_read_lines(run_dir / TRACE))
        calls = [r for r in rows if r.get("source") not in {"handoff", "host"}]
        if calls:
            return calls
        for event in _read_lines(run_dir / "agent-codex-events.jsonl"):
            call = codex_call(event)
            if call:
                calls.append(record(run_dir, **call))
        if calls:
            return calls
        legacy = run_dir / "takeover-observations.json"
        items = []
        if legacy.is_file():
            try:
                items = json.loads(legacy.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
        if not isinstance(items, list) or not items:
            items = (result or {}).get("actions", [])
        for item in items:
            if not isinstance(item, dict) or not item.get("tool"):
                continue
            args = item.get("args", item.get("arguments", {}))
            file = item.get("file")
            if not isinstance(file, str) or Path(file).name != file or not (run_dir / file).is_file():
                file = None
            calls.append(record(run_dir, str(item["tool"]), args if isinstance(args, dict) else {},
                                {"text": item.get("text", item.get("response_text", ""))},
                                source="legacy" if legacy.is_file() else "reported",
                                status=item.get("status", "completed"), screenshot=file, at=item.get("at")))
        return calls


def as_actions(rows: list[dict]) -> list[dict]:
    actions = []
    for row in rows:
        tool, args = row["tool"], row["arguments"]
        # Preserve failed calls, stale references and sensitive input for diagnosis only.
        replayable = (row["status"] == "completed" and row["source"] != "reported"
                      and tool in {"look", "tap", "back", "scroll", "swipe", "wait", "wait_for", "open_app", "open_url"}
                      and not (tool == "tap" and not args.get("target"))
                      and not re.search(r'"ref"\s*:|\[redacted\]', json.dumps(args)))
        actions.append({"source": "agent", "tool": tool, "arguments": args,
                        "step_id": row["step_id"], "trace_sequence": row["sequence"],
                        "replayable": replayable, "status": row["status"], "response_text": row["text"],
                        "screenshot": row["screenshot"]})
    return actions
