from __future__ import annotations

import hashlib
import json
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from device.tapwright_mcp import OfficialTapwrightClient, TapwrightConfig, TapwrightError

from .handoff import sanitize
from .goal_evidence import case_goals, evaluate, incomplete
from .agent_trace import as_actions, collect
from .events import EventLog
from .exploration_builder import UnconfirmedAction, interrupted_search
from .ocr import VisualReader
from .observation import missing_text, poll_look, response_text as _text, transition_needed
from .model import RunState, TestCase, utc_now


PATH_SCHEMA_VERSION = 1
PATH_ID_PATTERN = re.compile(r"^path_[A-Za-z0-9T_.-]+$")
REPLAY_ID_PATTERN = re.compile(r"^replay_[A-Za-z0-9T_.-]+$")


def _hash_text(value: str) -> str:
    normalized = "\n".join(line.strip() for line in value.splitlines() if line.strip())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _snapshot(text: str, source: str, at: str | None = None) -> dict[str, Any]:
    screen_match = re.search(r"Screen\s+([^\n]+)", text)
    app_match = re.search(r"App:\s*([^\n]+)", text)
    layout = screen_match.group(1).split("·", 1)[0].strip() if screen_match else None
    return {
        "source": source,
        "captured_at": at or utc_now(),
        "text": text,
        "text_hash": _hash_text(text),
        "app_identity": app_match.group(1).strip() if app_match else None,
        "device_layout": layout,
    }


def _safe_json(path: Path) -> dict[str, Any] | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _bind_list_entry(case, handoff, actions, host):
    """Keep raw gestures, but bind the Agent's first list tap to the verified destination."""
    split = next((i for i, s in enumerate(case.steps) if s.id == handoff.get("current_step")), None)
    if split is None or handoff.get("action_receipt"):
        return
    previous = None
    for i, action in enumerate(actions):
        if action.get("status") != "completed":
            continue
        if action["tool"] == "look":
            previous = action
            continue
        if action["tool"] in {"scroll", "swipe"}:
            previous = None
            continue
        if action["tool"] in {"wait", "wait_for"}:
            continue
        if action["tool"] != "tap":
            return
        after = host or ""
        for following in actions[i+1:]:
            if following.get("status") != "completed":
                continue
            if following["tool"] == "look":
                after = following["response_text"]
                break
            if following["tool"] not in {"wait", "wait_for"}:
                after = ""
                break
        frames = [(None, previous["response_text"] if previous else ""), (action, after)]
        try:
            match = interrupted_search(case.steps, split, frames)
        except UnconfirmedAction:
            action["replayable"] = False
            return
        if match:
            visit = case.steps[match[0] - 1]
            action.update(arguments=sanitize(visit.args), expect_text=list(visit.expect_text),
                          expect_change=True, list_entry=True, match_mode=visit.match_mode, timeout=visit.timeout)
            if previous:
                previous["arguments"] = {k: v for k, v in previous["arguments"].items() if k != "ocr"}
                previous["expect_text"] = list(case.steps[match[0] - 2].expect_text)
        return


class PathStore:
    """Stores candidate and promoted paths outside the test-case repository.

    A path is evidence produced by a real run. The store keeps candidate paths
    immutable until promotion and writes replay runs separately so a failed
    replay never changes the candidate artifact.
    """

    def __init__(self, project_root: Path, paths_root: Path | None = None):
        self.project_root = project_root.resolve()
        self.root = (paths_root or self.project_root / "reports" / "paths").resolve()
        self.candidates = self.root / "candidates"
        self.formal = self.root / "formal"
        self.replays = self.root / "replays"
        for directory in (self.candidates, self.formal, self.replays):
            directory.mkdir(parents=True, exist_ok=True)

    def _path_file(self, path_id: str) -> Path:
        self._validate_path_id(path_id)
        candidate = self.candidates / f"{path_id}.json"
        if candidate.exists():
            return candidate
        formal = self.formal / f"{path_id}.json"
        if formal.exists():
            return formal
        raise FileNotFoundError(f"path not found: {path_id}")

    def load(self, path_id: str) -> dict[str, Any]:
        value = _safe_json(self._path_file(path_id))
        if value is None:
            raise ValueError(f"invalid path artifact: {path_id}")
        return value

    def list(self, status: str | None = None, limit: int = 100) -> dict[str, Any]:
        limit = max(1, min(int(limit), 500))
        values: list[dict[str, Any]] = []
        files = sorted(
            [*self.candidates.glob("path_*.json"), *self.formal.glob("path_*.json")],
            key=lambda item: item.stat().st_mtime,
            reverse=True,
        )
        seen: set[str] = set()
        for path in files:
            value = _safe_json(path)
            if not value:
                continue
            path_id = str(value.get("path_id", ""))
            if path_id in seen:
                continue
            seen.add(path_id)
            if status and value.get("status") != status:
                continue
            values.append(value)
            if len(values) >= limit:
                break
        return {"paths": values, "count": len(values), "paths_root": str(self.root)}

    def find_by_source_run(self, run_id: str) -> dict[str, Any] | None:
        for value in self.list(limit=500)["paths"]:
            if value.get("source_run_id") == run_id:
                return value
        return None

    def save_candidate(self, *, run_dir: Path, case: TestCase, run_state: dict[str, Any], agent_result: dict[str, Any] | None = None) -> dict[str, Any]:
        path_id = f"path_{utc_now().replace(':', '').replace('-', '').replace('.', '')}_{uuid.uuid4().hex[:8]}"
        handoff = _safe_json(run_dir / "handoff.json") or {}
        actions, snapshots = self._collect_script_trace(run_dir, case, run_state)
        agent_actions, agent_snapshots = self._collect_agent_trace(run_dir, agent_result or {})
        _bind_list_entry(case, handoff, agent_actions, (run_state.get("host_assertion") or {}).get("observed_text", ""))
        actions.extend(agent_actions)
        snapshots.extend(agent_snapshots)
        layout = next((item.get("device_layout") for item in snapshots if item.get("device_layout")), None)
        app_identity = next((item.get("app_identity") for item in snapshots if item.get("app_identity")), None)
        business_objects = [case.id, case.title]
        for step in case.steps:
            target = step.args.get("target") if isinstance(step.args, dict) else None
            if isinstance(target, dict):
                for key in ("label", "text", "id"):
                    value = target.get(key)
                    if value and str(value) not in business_objects:
                        business_objects.append(str(value))
        artifact = {
            "schema_version": PATH_SCHEMA_VERSION,
            "path_id": path_id,
            "status": "candidate",
            "created_at": utc_now(),
            "case_origin": case.origin,
            "source_run_id": run_state.get("run_id", run_dir.name),
            "source_agent_session_id": run_state.get("agent_session_id"),
            "case_id": case.id,
            "title": case.title,
            "app": case.app,
            "app_identity": app_identity or case.app,
            "app_version": os.environ.get("IOS_APP_VERSION", "unknown"),
            "device_layout": layout or "unknown",
            "target_description": handoff.get("next_goal") or case.title,
            "business_objects": business_objects,
            "preconditions": list(case.steps[0].expect_text if case.steps else ()),
            "postconditions": list(case.final_expect_text),
            "goals": sanitize(case_goals(case)),
            "assertions": sorted({text for step in case.steps for text in step.expect_text} | set(case.final_expect_text)),
            "actions": actions,
            "agent_trace": "agent-trace.jsonl" if (run_dir / "agent-trace.jsonl").exists() else None,
            "handoff_step": handoff.get("current_step"),
            "snapshots": snapshots,
            "evidence_dir": str(run_dir),
            "replay": {
                "required_new_process": True,
                "strict_device_layout": True,
                "strict_app_identity": True,
                "promotion_requires_pass": True,
            },
        }
        output = self.candidates / f"{path_id}.json"
        output.write_text(json.dumps(artifact, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return artifact

    def _collect_script_trace(self, run_dir: Path, case: TestCase, run_state: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        handoff_step = run_state.get("current_step") if (run_state.get("status") == "handoff_required" or run_state.get("handoff_id")) else None
        actions: list[dict[str, Any]] = []
        snapshots: list[dict[str, Any]] = []
        searches = {}
        receipts = {}
        events = run_dir / "events.jsonl"
        if events.exists():
            for line in events.read_text(encoding="utf-8").splitlines():
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if event.get("event") == "action_returned":
                    receipts[event["step_id"]] = event["arguments"]
                elif event.get("event") == "search_started":
                    searches[event["step_id"]] = []
                elif event.get("event") == "search_scroll":
                    searches.setdefault(event["step_id"], []).append(event)
        for index, step in enumerate(case.steps):
            for gesture in searches.get(step.id, []):
                actions.append({"source": "runner", "tool": gesture["tool"], "arguments": gesture["arguments"],
                                "step_id": gesture["gesture_id"], "replayable": True,
                                "expect_text": [], "response_text": ""})
            if handoff_step and step.id == handoff_step and not (run_dir / "final.look.json").exists():
                if step.id in receipts:
                    actions.append({"source": "runner", "tool": step.tool, "arguments": receipts[step.id],
                                    "step_id": step.id, "status": "unverified", "replayable": False,
                                    "response_text": _text(_safe_json(run_dir / f"{step.id}.action.json") or {})})
                break
            if step.tool in {"scroll", "swipe"} and step.id in searches and not step.expect_text:
                continue
            response_file = run_dir / f"{step.id}.response.json"
            response = _safe_json(response_file) or {}
            response_text = _text(response)
            arguments = receipts.get(step.id, sanitize({"tool": step.tool, "args": step.args})["args"])
            if step.tool == "tap" and isinstance(step.args.get("target"), dict) and (
                    "text" in step.args["target"] or "label" in step.args["target"]):
                # Neither an OCR reference nor a live bounding box survives replay.
                arguments = sanitize({"tool": step.tool, "args": step.args})["args"]
            actions.append({
                "source": "runner",
                "tool": "look" if step.id in searches else step.tool,
                "arguments": {} if step.id in searches and step.tool != "look" else arguments,
                "screen_size": step.screen_size,
                "list_entry": case.is_list_entry(index),
                "match_mode": step.match_mode, "expect_change": step.expect_change, "timeout": step.timeout,
                "step_id": step.id,
                "replayable": step.tool != "type_text",
                "expect_text": list(step.expect_text),
                "response_text": response_text,
            })
            if response_text and (step.tool in {"look", "open_app"} or step.expect_text):
                snapshots.append(_snapshot(response_text, f"runner:{step.id}"))
        final = _safe_json(run_dir / "final.look.json")
        if final:
            final_text = _text(final)
            snapshots.append(_snapshot(final_text, "runner:final"))
        return actions, snapshots

    def _collect_agent_trace(self, run_dir: Path, agent_result: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        rows = collect(run_dir, agent_result)
        snapshots = [{**_snapshot(row["text"], "agent:look", row["at"]),
                      "trace_sequence": row["sequence"], "screenshot": row["screenshot"]}
                     for row in rows if row["tool"] == "look" and row["text"]]
        return as_actions(rows), snapshots

    def replay(self, path_id: str, *, project_root: Path, client_factory: Callable[[str], Any] | None = None) -> dict[str, Any]:
        artifact = self.load(path_id)
        replay_id = f"replay_{utc_now().replace(':', '').replace('-', '').replace('.', '')}_{uuid.uuid4().hex[:8]}"
        replay_dir = self.replays / replay_id
        replay_dir.mkdir(parents=True, exist_ok=True)
        result: dict[str, Any] = {
            "replay_id": replay_id,
            "path_id": path_id,
            "status": "running",
            "result": None,
            "started_at": utc_now(),
            "finished_at": None,
            "error": None,
            "evidence_dir": str(replay_dir),
            "new_process": True,
            "checks": [],
        }
        replay_file = replay_dir / "replay.json"
        replay_file.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        client = client_factory(artifact["app"]) if client_factory else OfficialTapwrightClient(TapwrightConfig.from_environment(project_root, artifact["app"]))
        try:
            if (artifact.get("source_agent_session_id") and
                    not any(a.get("source") == "agent" for a in artifact.get("actions", []))):
                raise ValueError("缺少 Agent 操作轨迹，无法完整回放")
            if any(not a.get("replayable", True) and a.get("status") != "failed"
                   for a in artifact.get("actions", [])):
                raise ValueError("路径含有临时定位、脱敏或未验证的动作，无法完整回放")
            client.start(keep_alive=False)
            expected_layout = artifact.get("device_layout")
            expected_app = artifact.get("app") or artifact.get("app_identity")
            expected_version = artifact.get("app_version")
            current_version = os.environ.get("IOS_APP_VERSION", "unknown")
            if expected_version and expected_version != "unknown" and current_version != expected_version:
                raise AssertionError(f"app version mismatch: expected {expected_version}, got {current_version}")
            last_look = ""
            observations = []
            state = RunState(replay_id, artifact["case_id"], artifact["title"], origin=result)
            visual = VisualReader(replay_dir, state, EventLog(replay_dir / "events.jsonl", replay_id))

            def look(args):
                page = client.call("look", args)
                if page.get("isError") or page.get("is_error") or _text(page).startswith("Error "):
                    raise AssertionError(_text(page)[:250] or "replay look failed")
                return page

            def tap(args):
                result = client.call("tap", args)
                if result.get("isError") or result.get("is_error") or _text(result).startswith("Error "):
                    raise TapwrightError(_text(result)[:500] or "replay tap failed")
                return result

            for index, action in enumerate(item for item in artifact.get("actions", []) if item.get("replayable", True)):
                tool = str(action.get("tool", ""))
                original = action.get("arguments") if isinstance(action.get("arguments"), dict) else {}
                arguments = original
                state.current_step = action.get("step_id") or str(index)
                mode = action.get("match_mode", "normalized")
                required = [str(value) for value in action.get("expect_text", [])]
                if index == 0:
                    required = [*map(str, artifact.get("preconditions", [])), *required]
                if action.get("screen_size"):
                    last_look = _text(visual.read(look, {"screenshot": False}))
                    if f"Screen {action['screen_size']} pt" not in last_look:
                        raise AssertionError("坐标操作屏幕尺寸不匹配")
                if tool == "tap":
                    target = arguments.get("target")
                    name = (target.get("text") or target.get("label")) if isinstance(target, dict) else None
                    if name and missing_text(last_look, [name], mode):
                        last_look = _text(visual.read(look, {}, [name], mode))
                    navigation = (action.get("list_entry") and action.get("expect_change")
                                  and name in required and missing_text(last_look, required, mode))
                    response, arguments, last_look = visual.tap(
                        look, tap, arguments, last_look, mode, navigation=bool(navigation),
                        deadline=time.monotonic() + (action.get("timeout") or 3))
                else:
                    response = visual.read(look, arguments, required, mode) if tool == "look" else client.call(tool, arguments)
                if response.get("isError") or _text(response).startswith("Error "):
                    raise AssertionError(f"replay action {index} {tool} failed: {_text(response)[:250]}")
                (replay_dir / f"{index:03d}-{tool}.response.json").write_text(json.dumps(response, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                need_change = transition_needed(last_look, tool, original, required, action.get("expect_change"))
                reference = f"{index:03d}-{tool}"
                observations.append((reference + ".response.json", tool, original, ""))
                if required or need_change or tool == "look":
                    observed, reason = poll_look(
                        lambda: visual.read(look, arguments if tool == "look" else {"screenshot": False}, required, mode),
                        required, mode=mode, timeout=action.get("timeout") or 3,
                        before=last_look if need_change else "",
                        initial=None if tool in {"tap", "back", "open_url"} else response)
                    if reason:
                        raise AssertionError(f"replay action {index} {tool} {reason}")
                    observed_text = last_look = _text(observed)
                    if artifact.get("goals"):
                        evidence = reference + ".look.json"
                        (replay_dir / evidence).write_text(json.dumps(observed, ensure_ascii=False), encoding="utf-8")
                        observations.append((evidence, "look", {}, observed_text))
                    if observed_text:
                        screen = _snapshot(observed_text, f"replay:{index}:{tool}")
                        if expected_layout and expected_layout != "unknown" and screen.get("device_layout") and screen["device_layout"] != expected_layout:
                            raise AssertionError(f"device layout mismatch: expected {expected_layout}, got {screen['device_layout']}")
                        if expected_app and screen.get("app_identity") and str(expected_app) not in str(screen["app_identity"]):
                            raise AssertionError(f"app identity mismatch: expected {expected_app}, got {screen['app_identity']}")
                        result["checks"].append({"index": index, "tool": tool, "passed": True, "snapshot": screen})
                else:
                    # No observation after a gesture or tap. Never reuse its previous OCR refs.
                    last_look = ""
            state.current_step = "final"
            expected = artifact.get("postconditions", [])
            final, reason = poll_look(lambda: visual.read(look, {}, expected), expected)
            final_text = _text(final)
            if reason:
                raise AssertionError(f"replay final assertion {reason}")
            result["checks"].append({"final": True, "passed": True, "snapshot": _snapshot(final_text, "replay:final")})
            if artifact.get("goals"):
                (replay_dir / "final.look.json").write_text(json.dumps(final, ensure_ascii=False), encoding="utf-8")
                observations.append(("final.look.json", "look", {}, final_text))
                goals = evaluate(artifact["goals"], observations)
                result["goal_results"] = goals
                if incomplete(goals):
                    result.update(status="unknown", result="UNKNOWN", error=f"缺少业务目标证据 {incomplete(goals)}")
                    return result
            result["status"] = "completed"
            result["result"] = "PASS"
        except AssertionError as exc:
            result["status"] = "failed"
            result["result"] = "FAIL"
            result["error"] = str(exc)
        except Exception as exc:
            result["status"] = "blocked"
            result["result"] = "BLOCKED"
            result["error"] = str(exc)
        finally:
            result["finished_at"] = utc_now()
            try:
                client.stop()
            finally:
                replay_file.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return result

    def promote(self, path_id: str, replay_id: str) -> dict[str, Any]:
        artifact = self.load(path_id)
        self._validate_replay_id(replay_id)
        replay_file = self.replays / replay_id / "replay.json"
        replay = _safe_json(replay_file)
        if replay is None or replay.get("path_id") != path_id:
            raise ValueError(f"replay not found for path: {path_id} / {replay_id}")
        if replay.get("result") != "PASS":
            raise ValueError("only a passing replay can promote a path")
        artifact = {**artifact, "status": "formal", "promoted_at": utc_now(), "promotion_replay_id": replay_id}
        output = self.formal / f"{path_id}.json"
        output.write_text(json.dumps(artifact, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        candidate = self.candidates / f"{path_id}.json"
        if candidate.exists():
            candidate.unlink()
        return artifact

    @staticmethod
    def _validate_path_id(path_id: str) -> None:
        if not isinstance(path_id, str) or not PATH_ID_PATTERN.fullmatch(path_id):
            raise ValueError("invalid path_id")

    @staticmethod
    def _validate_replay_id(replay_id: str) -> None:
        if not isinstance(replay_id, str) or not REPLAY_ID_PATTERN.fullmatch(replay_id):
            raise ValueError("invalid replay_id")
