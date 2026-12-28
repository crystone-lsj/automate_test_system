from __future__ import annotations

import json
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from device.tapwright_mcp import OfficialTapwrightClient, TapwrightConfig, TapwrightError

from .observation import (elements, loading, missing_text, poll_look, response_text,
                          signature, target_arguments, transition_needed)
from .events import EventLog
from .handoff import build_handoff, sanitize
from .model import CaseStep, RunCancelled, RunState, TestCase, utc_now


class TestRun:
    def __init__(self, case: TestCase, reports_root: Path, project_root: Path, client: OfficialTapwrightClient | None = None,
                 cancel_event: threading.Event | None = None):
        run_id = f"run_{utc_now().replace(':', '').replace('-', '').replace('.', '')}_{uuid.uuid4().hex[:8]}"
        self.case = case
        self.run_dir = reports_root / run_id
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.state = RunState(
            run_id=run_id,
            case_id=case.id,
            origin=case.origin,
            title=case.title,
            evidence_dir=str(self.run_dir),
            events_file=str(self.run_dir / "events.jsonl"),
        )
        if case.snapshot:
            (self.run_dir / "case.snapshot.json").write_text(
                json.dumps(sanitize(case.snapshot), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        self.events = EventLog(self.run_dir / "events.jsonl", run_id)
        self.project_root = project_root
        self.client = client or OfficialTapwrightClient(TapwrightConfig.from_environment(project_root, case.app))
        self.cancel_event = cancel_event or threading.Event()
        self.last_action: dict[str, Any] | None = None
        self.last_response: dict[str, Any] | None = None
        self.handoff: dict[str, Any] | None = None
        self.completed_steps: list[str] = []
        self.history_root = project_root / "学什么测试用例仓库" / "flows"
        self.keep_device = False
        self.lease: dict[str, Any] | None = None
        self._write_state()

    def cancel(self, reason: str = "user_requested") -> None:
        self.cancel_event.set()
        self.state.status = "cancelling"
        self.state.error = f"cancellation requested: {reason}"
        self.events.append("run_cancel_requested", reason=reason)
        self._write_state()

    def _check_cancelled(self) -> None:
        if self.cancel_event.is_set():
            raise RunCancelled(self.state.error or "cancellation requested")

    def _write_state(self) -> None:
        path = self.run_dir / "run.json"
        temp = path.with_name(f"run.json.{threading.get_ident()}.tmp")
        temp.write_text(json.dumps(self.state.as_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temp.replace(path)

    def _save_response(self, step_id: str, suffix: str, response: dict[str, Any]) -> None:
        path = self.run_dir / f"{step_id}.{suffix}.json"
        path.write_text(json.dumps(response, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def run(self, manage_daemon: bool = True) -> RunState:
        self.state.status = "running"
        self.state.started_at = utc_now()
        self.events.append("run_started", case_id=self.case.id, title=self.case.title)
        self._write_state()
        try:
            if manage_daemon:
                self.client.start(keep_alive=False)
            for index, step in enumerate(self.case.steps):
                self._check_cancelled()
                self.state.current_step = step.id
                self.events.append("step_started", step_id=step.id, tool=step.tool)
                response = self._call_step_until_ready(step, index)
                self.completed_steps.append(step.id)
                self.last_response = response
                self.events.append("step_passed", step_id=step.id, tool=step.tool)
                self._write_state()
            self._check_cancelled()
            self.last_action = {"tool": "look", "arguments": {}}
            final, reason = poll_look(self._look, self.case.final_expect_text, pause=self._pause,
                                      final_steps=self.case.steps)
            self._save_response("final", "look", final)
            if reason:
                raise AssertionError(f"final assertion {reason}")
            self.state.status = "completed"
            self.state.result = "PASS"
            self.events.append("run_completed", result="PASS")
        except AssertionError as exc:
            self.state.status = "handoff_required"
            self.state.result = None
            self.state.error = str(exc)
            self.handoff = build_handoff(
                self.run_dir,
                self.case,
                next((step for step in self.case.steps if step.id == self.state.current_step), None),
                str(exc),
                self.last_action,
                self.last_response,
                self._recent_events(),
                lease=self.lease,
                completed_steps=self.completed_steps,
                history_root=self.history_root,
            )
            self.state.handoff_id = self.handoff["handoff_id"]
            self.keep_device = True
            self.events.append("handoff_required", reason=str(exc), step_id=self.state.current_step, handoff_id=self.state.handoff_id)
        except RunCancelled as exc:
            self.state.status = "cancelled"
            self.state.result = "CANCELLED"
            self.state.error = str(exc)
            self.events.append("run_cancelled", result="CANCELLED", error=str(exc), step_id=self.state.current_step)
        except Exception as exc:
            self.state.status = "blocked"
            self.state.result = "BLOCKED"
            self.state.error = str(exc)
            self.events.append("run_blocked", result="BLOCKED", error=str(exc), step_id=self.state.current_step)
        finally:
            if not self.handoff:
                self.state.finished_at = utc_now()
            self._write_state()
            if manage_daemon and not self.keep_device:
                self.client.stop()
        return self.state

    def _recent_events(self) -> list[dict[str, Any]]:
        path = self.run_dir / "events.jsonl"
        if not path.exists():
            return []
        values: list[dict[str, Any]] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                values.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return values[-12:]

    def _pause(self, duration: float) -> None:
        if self.cancel_event.wait(duration):
            self._check_cancelled()

    def _call(self, tool: str, args: dict) -> dict:
        self._check_cancelled()
        self.last_action = {"tool": tool, "arguments": args}
        try:
            response = self.client.call(tool, args)
        except TapwrightError as exc:
            if any(code in str(exc) for code in ("not_found", "ambiguous", "not_actionable", "stale", "expect_failed")):
                raise AssertionError(str(exc)) from exc
            raise
        self.last_response = response
        if response.get("isError") or response_text(response).startswith("Error "):
            error = response_text(response)[:500]
            if tool == "type_text":
                self.last_response = {"text": "[redacted]"}
                error = "type_text failed"
            if any(code in error for code in ("not_connected", "reconnecting", "locked:", "not_answering")):
                raise TapwrightError(error)
            raise AssertionError(error)
        return response

    def _look(self) -> dict:
        return self._call("look", {"screenshot": False})

    def _search(self, step: CaseStep, expected, mode: str, initial: dict,
                deadline: float, *, partial: bool = False) -> dict:
        """Use only a direction or gesture already declared by the test."""
        observed = initial
        previous = set()
        self.events.append("search_started", step_id=self.state.current_step, gesture_id=step.id)
        args = dict(step.args)
        if step.tool == "scroll" and args.get("direction") and args.get("to") == "target":
            args.pop("to")
            args.pop("target", None)
        for n in range(step.max_scrolls):
            text = response_text(observed)
            if not missing_text(text, expected, mode):
                if n == 0:
                    self.events.append("scroll_skipped", step_id=step.id, reason="target visible")
                break
            screen = signature(text)
            if screen in previous or time.monotonic() >= deadline:
                break
            previous.add(screen)
            self._call(step.tool, args)
            self.events.append("search_scroll", step_id=self.state.current_step, gesture_id=step.id,
                               tool=step.tool, attempt=n + 1, arguments=sanitize(args))
            observed, reason = poll_look(self._look, (), timeout=max(0, deadline - time.monotonic()), pause=self._pause)
            self._save_response(self.state.current_step, f"search-{len(previous)}", observed)
            if reason:
                raise AssertionError(f"step {step.id} {reason}")
            if not partial and time.monotonic() < deadline and signature(response_text(observed)) == screen:
                self._pause(min(0.3, deadline - time.monotonic()))
                observed = self._look()
        return observed

    def _call_step_until_ready(self, step: CaseStep, index: int) -> dict:
        budget = 3.0 * step.max_scrolls if step.tool in {"scroll", "swipe"} else 3.0
        deadline = time.monotonic() + (step.timeout or budget)
        upcoming = self.case.steps[index + 1:index + 4]
        before = response_text(self.last_response or {})
        initial = None
        if step.tool in {"scroll", "swipe"} and upcoming and upcoming[0].tool == "look" and upcoming[0].expect_text:
            target = upcoming[0]
            observed = self._search(step, target.expect_text, target.match_mode,
                                    self.last_response if self.last_action and self.last_action["tool"] == "look"
                                    else self._look(), deadline)
            initial = observed
        elif step.tool == "look":
            initial = self._call("look", step.args)
            if loading(response_text(initial), step.expect_text):
                self.events.append("step_retry", step_id=step.id, tool=step.tool, attempt=1, reason="page loading")
                self._save_response(step.id, "loading", initial)
                initial, _ = poll_look(lambda: self._call("look", step.args), (), initial=initial,
                                       timeout=max(0, deadline - time.monotonic()), pause=self._pause)
        else:
            if step.expect_change and not before:
                before = response_text(self._look())
            args = step.args
            if step.tool == "tap":
                target = step.args.get("target")
                name = (target.get("text") or target.get("label")) if isinstance(target, dict) else None
                if (isinstance(name, str) and name and elements(before)
                        and missing_text(before, [name], step.match_mode)):
                    # A WebView may expose its title before the actionable children.
                    ready, reason = poll_look(self._look, [name], mode=step.match_mode,
                                              timeout=max(0, deadline - time.monotonic()), pause=self._pause)
                    self._save_response(step.id, "before", ready)
                    if reason:
                        raise AssertionError(f"step {step.id} target not ready: {reason}")
                    before = response_text(ready)
                args = target_arguments(args, before, step.match_mode)
            action = self._call(step.tool, args)
            if step.tool == "type_text":
                action = {"text": "[redacted]"}
                self.last_response = action
            self._save_response(step.id, "action", action)
            self.events.append("action_returned", step_id=step.id, tool=step.tool,
                               arguments=sanitize({"tool": step.tool, "args": args})["args"])
            if step.tool not in {"tap", "back", "open_url", "type_text"} or not (step.expect_text or step.expect_change):
                initial = action

        def retry(attempt: int, reason: str, observed: dict) -> None:
            self.events.append("step_retry", step_id=step.id, tool=step.tool, attempt=attempt, reason=reason)
            self._save_response(step.id, f"retry-{attempt}", observed)

        # Older cases sometimes assert multiple group headings just before
        # their explicit look -> scroll -> look chain. Reuse that same gesture
        # only if Tapwright reports more content and part of the group is seen.
        if step.tool == "look" and len(step.expect_text) > 1:
            gesture = next((s for s in upcoming[:2] if s.tool in {"scroll", "swipe"}), None)
            if gesture and upcoming[0].tool in {"look", "scroll", "swipe"}:
                text = response_text(initial)
                missing = missing_text(text, step.expect_text, step.match_mode)
                if (0 < len(missing) < len(step.expect_text) and not loading(text)
                        and re.search(r"\+\d+ below", text.split("\n", 1)[0]) and gesture.args.get("direction") == "down"):
                    initial = self._search(gesture, step.expect_text, step.match_mode, initial, deadline, partial=True)

        require_change = transition_needed(before, step.tool, step.args, step.expect_text, step.expect_change)
        if step.expect_text or require_change or step.tool == "look":
            # A delivered tap may echo the expected label while still on the source screen.
            read = (lambda: self._call("look", step.args)) if step.tool == "look" else self._look
            response, reason = poll_look(read, step.expect_text, mode=step.match_mode, initial=initial,
                                         before=before if require_change else "", pause=self._pause,
                                         timeout=max(0, deadline - time.monotonic()), on_retry=retry)
        else:
            response, reason = initial, ""
        self._save_response(step.id, "response", response)
        if reason:
            raise AssertionError(f"step {step.id} {reason}")
        return response
