from __future__ import annotations

import json
import re
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from device.tapwright_mcp import OfficialTapwrightClient, TapwrightConfig, TapwrightError

from .agent_trace import save_image
from .observation import (elements, loading, missing_text, poll_look, response_text,
                          same_viewport, target_arguments, transition_needed)
from .events import EventLog
from .goal_evidence import case_goals, evaluate, incomplete
from .handoff import build_handoff, sanitize
from .model import CaseStep, RunCancelled, RunState, TestCase, utc_now


# Confirm the list with a second read instead of acting on a single H5 frame.
_SEARCH_SETTLE_SECONDS = 0.4
_STALL_LIMIT = 2


@dataclass
class _SearchProgress:
    attempts: int = 0
    stalled: int = 0
    frames: int = 0
    visible_at: str | None = None
    deadline: float | None = None

    def stop_reason(self, limit: int, deadline: float) -> str | None:
        if self.stalled >= _STALL_LIMIT:
            return "no_progress"
        if self.attempts >= limit:
            return "max_scrolls"
        if time.monotonic() >= deadline:
            return "timeout"
        return None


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
            origin=dict(case.origin),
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
        self.goals = case_goals(case)
        self.observations = []
        self._searches: dict[str, _SearchProgress] = {}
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
                if self.goals:
                    self.observations.append((f"{step.id}.response.json", "look" if step.tool == "tap" else step.tool, step.args, response_text(response)))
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
            if self.goals:
                self.observations.append(("final.look.json", "look", {}, response_text(final)))
                results = evaluate(self.goals, self.observations)
                self.state.origin["goal_results"] = results
                if incomplete(results):
                    raise AssertionError(f"缺少业务目标证据 {incomplete(results)}")
            self.state.status = "completed"
            self.state.result = "PASS"
            self.events.append("run_completed", result="PASS")
        except AssertionError as exc:
            self.state.status = "handoff_required"
            self.state.result = None
            self.state.error = str(exc)
            if self.goals:
                self.state.origin["goal_results"] = evaluate(self.goals, self.observations)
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
                goal_results=self.state.origin.get("goal_results"),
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
        """Confirm a settled viewport before scrolling and after each declared gesture."""
        step_id = self.state.current_step
        # A late rebound in the following look must not reset the gesture budget.
        progress = self._searches.setdefault(step.id, _SearchProgress())
        if not partial:
            # The paired look has its own timeout, but cannot extend the gesture's.
            if progress.deadline is None:
                progress.deadline = deadline
            deadline = min(deadline, progress.deadline)
        context = {"step_id": step_id, "gesture_id": step.id}
        self.events.append("search_started", **context)
        args = dict(step.args)
        if step.tool == "scroll" and args.get("direction") and args.get("to") == "target":
            args.pop("to")
            args.pop("target", None)

        def capture(page, source):
            progress.frames += 1
            stem = f"{step_id}.search-{progress.attempts}-frame-{progress.frames}"
            frame = {"at": utc_now(), "source": source, "text": response_text(page),
                     "screenshot": save_image(self.run_dir, stem, page, local=True)}
            name = stem + ".json"
            (self.run_dir / name).write_text(json.dumps(frame, ensure_ascii=False, indent=2) + "\n",
                                             encoding="utf-8")
            return name

        def warn(reason, first, last):
            warning = dict(context, attempt=progress.attempts, reason=reason, evidence=[first, last])
            self.state.origin.setdefault("scroll_warnings", []).append(warning)
            self.events.append("scroll_rebound", **warning)

        def settled_page(first=None, *, baseline=None, receipt=None):
            previous = None
            moved_at = None
            # A gesture receipt can show a transient target. Never use it as proof of success.
            if receipt and elements(response_text(receipt)):
                ref = capture(receipt, "gesture")
                if not missing_text(response_text(receipt), expected, mode):
                    progress.visible_at = ref
            while True:
                page, reason = poll_look(lambda: self._call("look", {"screenshot": True}), (),
                                         initial=first, mode=mode, search_target=expected,
                                         timeout=max(0, deadline - time.monotonic()), pause=self._pause)
                first = None
                ref = capture(page, "look")
                if reason:
                    raise AssertionError(f"step {step.id} {reason}")
                text = response_text(page)
                if not missing_text(text, expected, mode):
                    progress.visible_at = ref
                elif progress.visible_at:
                    warn("target_disappeared", progress.visible_at, ref)
                    progress.visible_at = None
                    moved_at = None
                elif baseline is not None:
                    if not same_viewport(baseline, text):
                        moved_at = ref
                    elif moved_at:
                        warn("position_restored", moved_at, ref)
                        moved_at = None

                if previous is not None and same_viewport(previous, text):
                    return page
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise AssertionError(f"step {step.id} timed out waiting for stable viewport")
                previous = text
                self._pause(min(_SEARCH_SETTLE_SECONDS, remaining))

        observed = settled_page(first=initial)
        while True:
            before = response_text(observed)
            if not missing_text(before, expected, mode):
                if not progress.attempts:
                    self.events.append("scroll_skipped", **context, reason="target visible")
                break
            reason = progress.stop_reason(step.max_scrolls, deadline)
            if reason:
                self.events.append("search_stopped", **context, reason=reason, attempts=progress.attempts)
                break
            receipt = self._call(step.tool, args)
            progress.attempts += 1
            self.events.append("search_scroll", **context, tool=step.tool, attempt=progress.attempts,
                               arguments=sanitize(args))
            observed = settled_page(baseline=before, receipt=receipt)
            self._save_response(step_id, f"search-{progress.attempts}", observed)
            if same_viewport(before, response_text(observed)):
                progress.stalled += 1
                self.events.append("scroll_no_progress", **context, attempt=progress.attempts,
                                   consecutive=progress.stalled)
            else:
                progress.stalled = 0
        if partial:
            # The older group assertion and the declared search use different targets.
            progress.visible_at = None
        return observed

    def _call_step_until_ready(self, step: CaseStep, index: int) -> dict:
        budget = 1.0 + 4.0 * step.max_scrolls if step.tool in {"scroll", "swipe"} else 3.0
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
            # The list may reset after the gesture step passed but before this fresh look.
            previous = self.case.steps[index - 1] if index else None
            progress = self._searches.get(previous.id) if previous else None
            if (progress and progress.visible_at and step.expect_text
                    and missing_text(response_text(initial), step.expect_text, step.match_mode)):
                initial = self._search(previous, step.expect_text, step.match_mode, initial, deadline)
        else:
            if step.expect_change and not before:
                before = response_text(self._look())
            if step.screen_size:
                before = response_text(self._look())
                if f"Screen {step.screen_size} pt" not in before:
                    raise AssertionError(f"step {step.id} requires screen {step.screen_size}")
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
            if self.goals and step.tool == "tap":
                self.observations.append((f"{step.id}.action.json", step.tool, step.args, ""))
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
