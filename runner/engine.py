from __future__ import annotations

import json
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from device.tapwright_mcp import OfficialTapwrightClient, TapwrightConfig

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

    @staticmethod
    def _text(response: dict[str, Any]) -> str:
        text = response.get("text", "")
        return text if isinstance(text, str) else json.dumps(text, ensure_ascii=False)

    def _check_text(self, step: CaseStep, response: dict[str, Any]) -> None:
        text = self._text(response)
        missing = [value for value in step.expect_text if value not in text]
        if missing:
            raise AssertionError(f"step {step.id} missing expected text: {missing}")

    def run(self, manage_daemon: bool = True) -> RunState:
        self.state.status = "running"
        self.state.started_at = utc_now()
        self.events.append("run_started", case_id=self.case.id, title=self.case.title)
        self._write_state()
        try:
            if manage_daemon:
                self.client.start(keep_alive=False)
            for step in self.case.steps:
                self._check_cancelled()
                self.state.current_step = step.id
                self.events.append("step_started", step_id=step.id, tool=step.tool)
                self.last_action = {"tool": step.tool, "arguments": step.args}
                response = self._call_step_until_ready(step)
                self.last_response = response
                self.events.append("step_passed", step_id=step.id, tool=step.tool)
                self._write_state()
            self._check_cancelled()
            self.last_action = {"tool": "look", "arguments": {}}
            final = self.client.call("look", {})
            self.last_response = final
            self._save_response("final", "look", final)
            final_text = self._text(final)
            missing = [value for value in self.case.final_expect_text if value not in final_text]
            if missing:
                raise AssertionError(f"final assertion missing expected text: {missing}")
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

    def _call_step_until_ready(self, step: CaseStep) -> dict[str, Any]:
        """Call a step and optionally wait for a loading page to expose its text.

        Tapwright's ``look`` can legitimately return a loading skeleton just
        after a navigation. Only observation steps are retried here. Taps and
        other actions remain single-shot so a delayed response cannot duplicate
        a side effect.
        """
        retry_look = step.tool == "look" and bool(step.expect_text) and step.timeout
        deadline = time.monotonic() + step.timeout if retry_look else None
        attempt = 0
        last_error: AssertionError | None = None

        while True:
            attempt += 1
            response = self.client.call(step.tool, step.args)
            self._save_response(step.id, "response", response)
            try:
                self._check_text(step, response)
                return response
            except AssertionError as exc:
                last_error = exc
                if deadline is None or time.monotonic() >= deadline:
                    raise
                self.events.append(
                    "step_retry",
                    step_id=step.id,
                    tool=step.tool,
                    attempt=attempt,
                    reason=str(exc),
                )
                time.sleep(min(1.0, max(0.05, deadline - time.monotonic())))

        # Kept for type checkers. The loop either returns or raises above.
        if last_error is not None:
            raise last_error
        raise RuntimeError(f"step {step.id} did not produce a response")
