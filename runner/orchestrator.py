from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable

from device.tapwright_env import ocr_health
from device.tapwright_mcp import OfficialTapwrightClient, TapwrightConfig, TapwrightError

from knowledge.candidate_cases import goal_errors, step_option_errors

from .goal_evidence import evaluate, finish_expectation, incomplete, trace_observations
from .cases import CaseCatalog
from .agent_cases import AgentCases
from .exploration_builder import UnconfirmedAction, build_exploration
from .agent_trace import TRACE, collect, record
from .handoff import sanitize
from .observation import ENTRY_ONLY, missing_text, poll_look, response_text
from .engine import TestRun
from .agent_session import AgentResultError, AgentSessionManager, parse_agent_result
from .auto_agent import AgentDriver, CodexCliAgentDriver
from .ownership import DeviceOwnership, OwnershipError
from .paths import PathStore
from .model import RunState, TestCase, utc_now


TERMINAL_RESULTS = {"PASS", "FAIL", "BLOCKED", "UNKNOWN", "CANCELLED"}
WAITABLE_STATUSES = {"completed", "failed", "blocked", "unknown", "cancelled", "handoff_required"}
RUN_ID_PATTERN = re.compile(r"^run_[A-Za-z0-9T_.-]+$")
SUPPORTED_TOOLS = {"open_app", "open_url", "look", "tap", "type_text", "wait", "wait_for", "run", "scroll", "swipe", "back", "toggle", "drive"}


class OrchestratorError(RuntimeError):
    pass


class OrchestratorService:
    """The phase-two orchestration API used by the Codex MCP server.

    The service is deliberately independent of any UI control abstraction. A
    run delegates device actions to ``TestRun`` and the official Tapwright
    command surface only. The in-memory registry is a convenience for runs
    started by this MCP process. Status and reports are always recoverable from
    the report directory after a process restart.
    """

    def __init__(
        self,
        project_root: Path,
        reports_root: Path | None = None,
        case_root: Path | None = None,
        client_factory: Callable[[str], Any] | None = None,
        agent_driver: AgentDriver | None = None,
        candidate_root: Path | None = None,
    ) -> None:
        self.project_root = project_root.resolve()
        self.reports_root = (reports_root or self.project_root / "reports" / "orchestrator").resolve()
        self.case_root = (case_root or self.project_root / "学什么测试用例仓库" / "flows").resolve()
        self.catalog = CaseCatalog(self.case_root)
        self.candidates = CaseCatalog(candidate_root or self.case_root.parent / "candidate_cases", "candidate")
        self.explorations = AgentCases(self.candidates.root, self.case_root, self.reports_root)
        self.client_factory = client_factory
        self._runs: dict[str, TestRun] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._lock = threading.RLock()
        self.ownership = DeviceOwnership(self.reports_root / "device.lease.json")
        self.agent_sessions = AgentSessionManager()
        self.agent_driver = agent_driver or CodexCliAgentDriver()
        self.path_store = PathStore(self.project_root, paths_root=self.reports_root / "paths")

    def _save_exploration(self, case, state, handoff, rows, *, rebuild=False):
        run_dir = self._run_dir(state["run_id"])
        try:
            host = state.get("host_assertion") or {}
            if state.get("result") != "PASS" or not host.get("passed") or not state.get("handoff_id"):
                raise ValueError("仅保存宿主核验通过的接管记录")
            if any(r.get("run_id") != state["run_id"] or r.get("handoff_id") != state["handoff_id"] for r in rows):
                raise ValueError("探索记录不属于当前运行或接管会话")
            goals = [g for g in case.snapshot.get("goals") or [] if isinstance(g, dict)]
            if goals and {g["id"] for g in goals} != {g["id"] for g in state.get("goal_results", [])}:
                raise ValueError("缺少本次业务目标核验结果")
            if incomplete(state.get("goal_results", [])):
                raise ValueError("目标证据不完整")
            data = build_exploration(case, handoff, rows, host["observed_text"])
            self._require_valid(TestCase.from_mapping(data))
            result = self.explorations.save(state["suite"], data, state, run_dir, rebuild=rebuild)
        except UnconfirmedAction as exc:
            # Keep the trace order for manual review. Never write a runnable
            # case, input values, page contents or credentials into this file.
            result = {"saved": False, "reason": str(exc), "sequence": exc.sequence}
            draft = {"run_id": run_dir.name, "review_status": "pending", "replayable": False,
                     "trace": TRACE, "unconfirmed_sequence": exc.sequence, "reason": str(exc),
                     "actions": [{"sequence": row.get("sequence"), "tool": row["tool"],
                                  "status": row["status"]} for row in rows]}
            try:
                path = run_dir / "agent-review-draft.json"
                with tempfile.TemporaryDirectory(dir=run_dir) as tmp:
                    staged = Path(tmp) / path.name
                    staged.write_text(json.dumps(draft, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                    staged.replace(path)
                result["review_draft"] = str(path)
            except OSError as error:
                result["review_draft_error"] = str(error)
        except Exception as exc:
            # A capture issue must never replace a business result or keep a lease.
            result = {"saved": False, "reason": str(exc)}
        return result

    def import_exploration(self, run_id, *, rebuild=False):
        """Build from a saved run without altering the original observation files."""
        state = self._load_state(run_id)
        directory = self._run_dir(run_id)
        handoff = self._read_json(directory / "handoff.json")
        case = TestCase.from_mapping(self._read_json(directory / "case.snapshot.json"))
        if handoff.get("run_id") != run_id or handoff.get("case_id") != case.id:
            raise OrchestratorError("接管文件不属于该用例或运行")
        if (state.get("run_id") != run_id or state.get("case_id") != case.id
                or state.get("handoff_id") != handoff.get("handoff_id")):
            raise OrchestratorError("报告、用例快照与接管记录不一致")
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / run_id
            copy.mkdir()
            for name in ("agent-trace.jsonl", "takeover-observations.json", "agent-codex-events.jsonl", "handoff.json"):
                if (directory / name).is_file():
                    shutil.copyfile(directory / name, copy / name)
            rows = collect(copy)
        return self._save_exploration(case, state, handoff, rows, rebuild=rebuild)

    def agent_cases(self, action, *, suite=None, case_id=None, version=None, revision=None,
                    overwrite=False, dry_run=False, run_id=None, reuse_daemon=False,
                    timeout_seconds=1800, agent_timeout_seconds=900):
        store = self.explorations
        if action != "promote" and (dry_run or overwrite):
            raise ValueError("dry_run 和 overwrite 仅适用于 promote")
        if action in {"import-run", "rebuild"}:
            return self.import_exploration(run_id, rebuild=action == "rebuild")
        if action == "list":
            items = store.list(suite, case_id)
            return {"cases": items, "count": len(items)}
        if not case_id or type(version) is not int or version < 1:
            raise ValueError("需要指定用例 ID 和正整数版本号")
        case = store.resolve(suite, case_id, version)
        if action == "validate":
            return self._validation(case)
        self._require_valid(case, for_execution=action == "replay")
        if action == "replay":
            # Record the independent verdict even when a new takeover later succeeds.
            outcome = self._run_case(case, float(timeout_seconds), float(agent_timeout_seconds), reuse_daemon)
            run = outcome["run"]
            outcome["independent_replay"] = run.get("independent_replay", "pending")
            return outcome
        if action == "promote":
            return store.promote(suite, case_id, version, revision=revision, overwrite=overwrite, dry_run=dry_run)
        if action not in {"approved", "rejected", "pin", "unpin"}:
            raise ValueError("未知探索用例操作")
        return store.update(suite, case_id, version, action, revision=revision)

    def _catalog(self, source: str) -> CaseCatalog:
        if source == "candidate":
            return self.candidates
        if source == "formal":
            return self.catalog
        raise ValueError(f"未知用例来源：{source}")

    def list_cases(self, include_steps: bool = False, *, source: str = "formal", suite: str | None = None) -> dict[str, Any]:
        catalog = self._catalog(source)
        cases = []
        for case in catalog.list_cases(suite):
            item: dict[str, Any] = {
                **case.origin,
                "case_id": case.id,
                "title": case.title,
                "app": case.app,
                "step_count": len(case.steps),
            }
            if include_steps:
                item["steps"] = [{"id": step.id, "tool": step.tool} for step in case.steps]
            cases.append(item)
        return {"cases": cases, "count": len(cases), "case_root": str(catalog.root), "source": source}

    def health_check(self, run_doctor: bool = True) -> dict[str, Any]:
        executable = TapwrightConfig.executable_path(self.project_root)
        # Official Tapwright has its own versioned vault format. Do not pass
        # unrelated local account files to ``tapwright doctor``.
        accounts = Path(os.environ.get("TAPWRIGHT_ACCOUNTS_FILE", self.project_root / ".tapwright-accounts.local.json")).expanduser()
        if not accounts.is_absolute():
            accounts = self.project_root / accounts
        recovery = self.project_root / ".ios-smoke-tools" / "recovery.local.json"
        signing = self.project_root / ".ios-smoke.local.zsh"
        checks = {
            "tapwright_executable": executable.is_file() and os.access(executable, os.X_OK),
            "case_repository": self.case_root.exists(),
            "reports_directory": self.reports_root.exists() or self.reports_root.parent.exists(),
            "test_accounts": accounts.exists(),
            "sdk_gateway_config": recovery.exists(),
            "wda_signing_config": signing.exists(),
        }
        doctor: dict[str, Any] | None = None
        if run_doctor and checks["tapwright_executable"]:
            command = [str(executable), "doctor", "--unattended"]
            if accounts.exists():
                command.extend(["--accounts", str(accounts)])
            completed = subprocess.run(command, cwd=self.project_root, capture_output=True, text=True, timeout=90, check=False)
            doctor_output = (completed.stdout + completed.stderr).strip()[-12000:]
            wda_ready = "WebDriverAgent is installed" in doctor_output or "WebDriverAgent set up" in doctor_output
            fail_lines = [line.strip().lower() for line in doctor_output.splitlines() if line.strip().lower().startswith("fail")]
            only_missing_identity = (
                any("no signing identity" in line for line in fail_lines)
                and len(fail_lines) == 1
                and wda_ready
                and "accounts file" not in doctor_output.lower()
            )
            doctor = {
                "returncode": completed.returncode,
                "ok": completed.returncode == 0,
                "usable": completed.returncode == 0 or only_missing_identity,
                "wda_installed": wda_ready,
                "signing_identity_missing": only_missing_identity,
                "output": doctor_output,
            }
        ready = all(checks.values()) and (doctor is None or doctor["usable"])
        # The optional CPU fallback must never change the readiness of a device.
        checks.update(ocr_health(executable))
        warnings = []
        if not checks["ocr_available"]:
            warnings.append("本机 OCR 未安装或不可用。可继续使用原生元素、普通截图和 Agent 接管。"
                            "运行安装学什么测试环境.command 可补装 OCR。")
        return {"ready": ready, "checks": checks, "warnings": warnings, "doctor": doctor,
                "project_root": str(self.project_root)}

    def resolve_case(self, case_id: str, *, source: str = "formal", suite: str | None = None) -> TestCase:
        case = self._catalog(source).find(case_id, suite)
        self._require_valid(case, for_execution=True)
        return case

    def start_run(self, case_id: str, reuse_daemon: bool = False, *, source: str = "formal",
                  suite: str | None = None) -> dict[str, Any]:
        return self._start_case(self.resolve_case(case_id, source=source, suite=suite), reuse_daemon)

    def _start_case(self, case: TestCase, reuse_daemon: bool) -> dict[str, Any]:
        with self._lock:
            for run_id in list(self._runs):
                current = self._read_state(run_id)
                if current and current.get("status") in {"pending", "running"}:
                    raise OrchestratorError(f"已有运行正在执行: {run_id}")
            client = self.client_factory(case.app) if self.client_factory else None
            test_run = TestRun(case, self.reports_root, self.project_root, client)
            test_run.history_root = self.case_root
            test_run.candidate_root = self.candidates.root
            try:
                lease = self.ownership.acquire(test_run.state.run_id, "runner")
            except OwnershipError as exc:
                # Do not leave an empty run directory when the device is busy.
                raise OrchestratorError(str(exc)) from exc
            test_run.state.lease_id = lease.lease_id
            test_run.state.owner = "runner"
            test_run.lease = lease.as_dict()
            test_run._write_state()
            self._runs[test_run.state.run_id] = test_run
            thread = threading.Thread(
                target=self._execute,
                args=(test_run, not reuse_daemon),
                name=f"test-run-{test_run.state.run_id}",
                daemon=True,
            )
            self._threads[test_run.state.run_id] = thread
            thread.start()
            return self._state_with_runtime(test_run.state.as_dict())

    def run_case(
        self,
        case_id: str,
        timeout_seconds: float = 1800.0,
        agent_timeout_seconds: float = 900.0,
        reuse_daemon: bool = False,
        *, source: str = "formal", suite: str | None = None,
    ) -> dict[str, Any]:
        case = self.resolve_case(case_id, source=source, suite=suite)
        return self._run_case(case, timeout_seconds, agent_timeout_seconds, reuse_daemon)

    def _run_case(self, case: TestCase, timeout_seconds: float, agent_timeout_seconds: float,
                  reuse_daemon: bool) -> dict[str, Any]:
        started = self._start_case(case, reuse_daemon)
        case_id = case.id
        run_id = started["run_id"]
        run_dir = self._run_dir(run_id)
        test_run = self._runs.get(run_id)
        if test_run is not None:
            test_run.events.append("auto_run_started", case_id=case_id)
        deadline = time.monotonic() + max(1.0, float(timeout_seconds))
        waited = self.wait_run(run_id, timeout_seconds=max(0.0, deadline - time.monotonic()))
        if waited.get("timed_out"):
            self.cancel_run(run_id, reason="auto_run_timeout")
            return {"run": self.get_run_status(run_id), "report": self.get_report(run_id), "timed_out": True}
        # ``wait_run`` observes the persisted terminal state, which can be
        # written just before the worker releases its device lease. Join the
        # worker before returning so a following case in ``run_suite`` can
        # acquire the device without racing the previous cleanup.
        worker = self._threads.get(run_id)
        if worker is not None and worker.is_alive():
            worker.join(timeout=min(10.0, max(0.0, deadline - time.monotonic())))
        state = self.get_run_status(run_id)
        if state.get("status") == "completed" and state.get("result") == "PASS" and test_run is not None and not state.get("candidate_path_id"):
            self._ensure_candidate_path(test_run, state)
            state = self.get_run_status(run_id)
        if state.get("status") == "handoff_required":
            handoff_result = self.get_handoff(run_id)
            takeover = self.takeover_run(run_id, owner="codex-auto")
            if not takeover.get("accepted"):
                return {"run": self.get_run_status(run_id), "handoff": handoff_result, "takeover": takeover, "report": self.get_report(run_id)}
            if test_run is not None:
                test_run.events.append("auto_agent_started", session_id=takeover["agent_session"]["session_id"])
            try:
                driver_options = {}
                if isinstance(self.agent_driver, CodexCliAgentDriver) and test_run is not None:
                    driver_options["cancel_event"] = test_run.cancel_event
                agent_result = self.agent_driver.run(
                    project_root=self.project_root,
                    run_dir=run_dir,
                    session=takeover["agent_session"],
                    handoff=handoff_result["handoff"],
                    timeout_seconds=min(float(agent_timeout_seconds), max(30.0, deadline - time.monotonic())),
                    **driver_options,
                )
            except Exception as exc:
                agent_result = {"outcome": "BLOCKED", "protocol": "", "confidence": "unknown", "summary": str(exc), "observed_goal": "", "actions": [], "evidence": [], "blocked_reason": str(exc)}
            if test_run is not None:
                test_run.events.append("auto_agent_finished", outcome=agent_result.get("outcome"), protocol=agent_result.get("protocol", ""))
            with self._lock:
                if test_run is not None and test_run.cancel_event.is_set():
                    self._cancel_handoff(test_run, self._load_state(run_id))
                    return {"run": self.get_run_status(run_id), "report": self.get_report(run_id)}
                submitted = self.submit_agent_result(run_id, agent_result, takeover["agent_session"].get("lease_id"))
            if test_run is not None:
                test_run.events.append("auto_run_completed", result=submitted.get("result"))
            final = {
                "run": self.get_run_status(run_id),
                "handoff": handoff_result,
                "takeover": takeover,
                "agent_result": submitted.get("agent_result"),
                "host_assertion": submitted.get("host_assertion"),
                "candidate_path": submitted.get("candidate_path"),
                "agent_case": submitted.get("agent_case"),
                "report": self.get_report(run_id),
            }
            return final
        return {
            "run": state,
            "candidate_path": self.path_store.find_by_source_run(run_id),
            "report": self.get_report(run_id),
        }

    def run_suite(
        self,
        suite: str,
        timeout_seconds: float = 1800.0,
        agent_timeout_seconds: float = 900.0,
        reuse_daemon: bool = False,
        stop_on_failure: bool = False,
        *, source: str = "formal",
    ) -> dict[str, Any]:
        catalog = self._catalog(source)
        suite_path = catalog.suite_path(suite)
        cases = catalog.list_cases(suite)
        if not cases:
            raise OrchestratorError(f"测试用例目录中没有 JSON 用例：{suite_path}")
        for case in cases:
            self._require_valid(case, for_execution=True)
        suite_id = f"suite_{utc_now().replace(':', '').replace('-', '').replace('.', '')}_{uuid.uuid4().hex[:8]}"
        suite_dir = self.reports_root / suite_id
        suite_dir.mkdir(parents=True, exist_ok=True)
        results: list[dict[str, Any]] = []
        for case in cases:
            try:
                result = self._run_case(
                    case,
                    timeout_seconds=timeout_seconds,
                    agent_timeout_seconds=agent_timeout_seconds,
                    reuse_daemon=reuse_daemon,
                )
            except Exception as exc:
                result = {
                    "run": {
                        **case.origin,
                        "case_id": case.id,
                        "title": case.title,
                        "status": "blocked",
                        "result": "BLOCKED",
                        "error": str(exc),
                    },
                    "error": str(exc),
                }
            results.append(result)
            if result["run"].get("result") == "CANCELLED" or (stop_on_failure and result["run"].get("result") != "PASS"):
                break

        run_results = [item.get("run", {}).get("result") for item in results]
        if all(result == "PASS" for result in run_results) and len(results) == len(cases):
            suite_result = "PASS"
        elif "CANCELLED" in run_results:
            suite_result = "CANCELLED"
        elif any(result == "FAIL" for result in run_results):
            suite_result = "FAIL"
        elif "UNKNOWN" in run_results and "BLOCKED" not in run_results:
            suite_result = "UNKNOWN"
        else:
            suite_result = "BLOCKED"
        report = {
            "suite_id": suite_id,
            "source": source,
            "suite_name": cases[0].origin["suite"],
            "suite_revision": cases[0].origin["suite_revision"],
            "case_order": [case.id for case in cases],
            "suite": str(suite_path),
            "result": suite_result,
            "case_count": len(cases),
            "executed_count": len(results),
            "passed_count": sum(result == "PASS" for result in run_results),
            "failed_count": sum(result == "FAIL" for result in run_results),
            "blocked_count": run_results.count("BLOCKED"),
            "unknown_count": run_results.count("UNKNOWN"),
            "cancelled_count": run_results.count("CANCELLED"),
            "stop_on_failure": stop_on_failure,
            "cases": results,
            "generated_at": utc_now(),
        }
        report_file = suite_dir / "suite.json"
        report_file.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        report["report_file"] = str(report_file)
        return report

    def _execute(self, test_run: TestRun, manage_daemon: bool) -> None:
        state = test_run.run(manage_daemon=manage_daemon)
        try:
            if state.origin.get("source") == "agent":
                independent = "passed" if state.result == "PASS" and not state.handoff_id else "failed"
                state.origin["independent_replay"] = independent
                try:
                    self.explorations.update(state.origin["suite"], state.case_id, state.origin["agent_version"],
                                             "replay", revision=state.origin["case_revision"], run=state.as_dict())
                except (ValueError, OSError, KeyError, TypeError) as exc:
                    state.origin["replay_record_error"] = str(exc)
                test_run._write_state()
            if state.status == "completed" and state.result == "PASS":
                self._ensure_candidate_path(test_run, state.as_dict())
        finally:
            if state.status != "handoff_required":
                self.ownership.release(state.run_id, state.lease_id)

    def _ensure_candidate_path(self, test_run: TestRun, run_state: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            existing = self.path_store.find_by_source_run(test_run.state.run_id)
            if existing is not None:
                return existing
            artifact = self.path_store.save_candidate(
                run_dir=test_run.run_dir,
                case=test_run.case,
                run_state=run_state,
            )
            state_dict = self._read_state(test_run.state.run_id)
            if state_dict is not None and not state_dict.get("candidate_path_id"):
                state_dict["candidate_path_id"] = artifact["path_id"]
                self._write_state_file(test_run.state.run_id, state_dict)
            return artifact

    def list_paths(self, status: str | None = None, limit: int = 100) -> dict[str, Any]:
        return self.path_store.list(status=status, limit=limit)

    def get_path(self, path_id: str) -> dict[str, Any]:
        return self.path_store.load(path_id)

    def replay_path(self, path_id: str) -> dict[str, Any]:
        replay_lock_id = f"replay_lock_{time.time_ns()}"
        try:
            lease = self.ownership.acquire(replay_lock_id, "path-replay")
        except OwnershipError as exc:
            raise OrchestratorError(str(exc)) from exc
        try:
            result = self.path_store.replay(path_id, project_root=self.project_root, client_factory=self.client_factory)
            result["lease_id"] = lease.lease_id
            return result
        finally:
            self.ownership.release(replay_lock_id, lease.lease_id)

    def promote_path(self, path_id: str, replay_id: str) -> dict[str, Any]:
        return self.path_store.promote(path_id, replay_id)

    def get_run_status(self, run_id: str) -> dict[str, Any]:
        return self._state_with_runtime(self._load_state(run_id))

    def list_runs(self, case_id: str | None = None, status: str | None = None, limit: int = 20,
                  *, source: str | None = None, suite: str | None = None) -> dict[str, Any]:
        limit = max(1, min(int(limit), 100))
        runs: list[dict[str, Any]] = []
        if self.reports_root.exists():
            paths = sorted(self.reports_root.glob("run_*/run.json"), key=lambda item: item.stat().st_mtime, reverse=True)
            for path in paths:
                try:
                    state = self._read_json(path)
                except (OSError, json.JSONDecodeError):
                    continue
                if case_id and state.get("case_id") != case_id:
                    continue
                if source and state.get("source") != source:
                    continue
                if suite and state.get("suite") != suite:
                    continue
                if status and state.get("status") != status:
                    continue
                runs.append(self._state_with_runtime(state))
                if len(runs) >= limit:
                    break
        return {"runs": runs, "count": len(runs), "reports_root": str(self.reports_root)}

    def validate_case(self, case_id: str, *, source: str = "formal", suite: str | None = None) -> dict[str, Any]:
        try:
            case = self._catalog(source).find(case_id, suite)
        except (KeyError, OSError, ValueError, TypeError, RuntimeError) as error:
            return {"valid": False, "case_id": case_id, "source": source, "suite": suite,
                    "errors": [str(error)], "warnings": []}
        return self._validation(case)

    def _require_valid(self, case: TestCase, *, for_execution: bool = False) -> None:
        errors = self._validation(case, for_execution=for_execution)["errors"]
        if errors:
            raise OrchestratorError(f"{case.id}: " + "；".join(errors))

    @staticmethod
    def _validation(case: TestCase, *, for_execution: bool = False) -> dict[str, Any]:
        errors = goal_errors(case.snapshot.get("goals"), case.id)
        warnings: list[str] = []
        seen: set[str] = set()
        for step in case.steps:
            if not step.id.strip() or Path(step.id).name != step.id or "\x00" in step.id:
                errors.append(f"invalid step id: {step.id}")
            if step.id in seen:
                errors.append(f"duplicate step id: {step.id}")
            seen.add(step.id)
            if step.tool not in SUPPORTED_TOOLS:
                errors.append(f"unsupported tool {step.tool!r} at step {step.id}")
            errors.extend(step_option_errors(asdict(step), step.id))
            if step.tool == "scroll" and step.args.get("direction") and step.args.get("to") == "target":
                warnings.append(f"{step.id} 同时指定 direction 和 to: target，条件查找时使用 direction")
            if step.timeout is not None and (not math.isfinite(step.timeout) or step.timeout <= 0):
                errors.append(f"timeout must be positive at step {step.id}")
            if step.screen_size is not None and (not isinstance(step.screen_size, str)
                                                  or not re.fullmatch(r"[1-9]\d*x[1-9]\d*", step.screen_size)):
                errors.append(f"invalid screen_size at step {step.id}")
            # Explicit validation stays strict. The runner hands a malformed action
            # to the Agent at its step, before sending it to the device.
            argument_error = step.argument_error()
            if argument_error and not for_execution:
                errors.append(argument_error)
        if not case.id.strip() or not case.app.strip():
            errors.append("case id and app are required")
        if not case.steps:
            errors.append("case has no steps")
        if not case.final_expect_text:
            warnings.append("case has no final_expect_text")
        return {
            "valid": not errors,
            **case.origin,
            "case_id": case.id,
            "title": case.title,
            "app": case.app,
            "step_count": len(case.steps),
            "errors": errors,
            "warnings": warnings,
        }

    def cancel_run(self, run_id: str, reason: str = "user_requested") -> dict[str, Any]:
        with self._lock:
            return self._cancel_run(run_id, reason)

    def _cancel_run(self, run_id: str, reason: str) -> dict[str, Any]:
        state = self._load_state(run_id)
        if state.get("result") in TERMINAL_RESULTS or state.get("status") in {"completed", "failed", "blocked", "cancelled"}:
            return {"requested": False, "already_terminal": True, "run": self._state_with_runtime(state)}
        test_run = self._runs.get(run_id)
        if test_run is None:
            return {"requested": False, "recoverable": False, "reason": "运行由其他 MCP 进程拥有，当前进程不能取消它。", "run": state}
        if state["status"] in {"handoff_required", "agent_owned"}:
            # The script worker has already stopped. Keep the active Agent's lease
            # until the driver has actually exited, and never publish its late result.
            test_run.cancel_event.set()
            test_run.events.append("run_cancel_requested", reason=reason)
            state["error"] = f"cancellation requested: {reason}"
            if state["status"] == "agent_owned" and state["owner"] == "codex-auto":
                state["status"] = "cancelling"
                self._write_state_file(run_id, state)
            else:
                self._cancel_handoff(test_run, state)
        elif state["status"] != "cancelling":
            test_run.cancel(reason)
        return {"requested": True, "run": self.get_run_status(run_id)}

    def _cancel_handoff(self, test_run: TestRun, state: dict[str, Any]) -> None:
        run_id = state["run_id"]
        state.update(status="cancelled", result="CANCELLED", finished_at=utc_now())
        try:
            self._write_state_file(run_id, state)
            test_run.events.append("run_cancelled", result="CANCELLED", error=state["error"])
            test_run.client.stop()
        finally:
            self.ownership.release(run_id, state["lease_id"])

    def wait_run(self, run_id: str, timeout_seconds: float = 300.0) -> dict[str, Any]:
        timeout_seconds = max(0.0, min(float(timeout_seconds), 3600.0))
        deadline = time.monotonic() + timeout_seconds
        while True:
            state = self.get_run_status(run_id)
            if state.get("result") in TERMINAL_RESULTS or state.get("status") in WAITABLE_STATUSES:
                return state
            if time.monotonic() >= deadline:
                return {"timed_out": True, "timeout_seconds": timeout_seconds, "run": state}
            time.sleep(0.25)

    def get_handoff(self, run_id: str) -> dict[str, Any]:
        run_dir = self._run_dir(run_id)
        handoff = run_dir / "handoff.json"
        if handoff.exists():
            value = self._read_json(handoff)
            return {"available": True, "run_id": run_id, "handoff": value, "agent_session": self._read_json(run_dir / "agent-session.json") if (run_dir / "agent-session.json").exists() else None}
        state = self._load_state(run_id)
        return {
            "available": False,
            "run_id": run_id,
            "owner": state.get("owner", "runner"),
            "status": state.get("status"),
            "current_step": state.get("current_step"),
            "reason": "当前运行没有产生可接管的 handoff。",
        }

    def takeover_run(self, run_id: str, owner: str = "codex") -> dict[str, Any]:
        with self._lock:
            return self._takeover_run(run_id, owner)

    def _takeover_run(self, run_id: str, owner: str) -> dict[str, Any]:
        if not owner.strip():
            raise OrchestratorError("owner 不能为空")
        run_dir = self._run_dir(run_id)
        handoff = run_dir / "handoff.json"
        if not handoff.exists():
            return {
                "accepted": False,
                "run_id": run_id,
                "owner": owner,
                "reason": "当前第二阶段只提供接管协议，运行器尚未产生可接管的 handoff。",
            }
        state = self._load_state(run_id)
        if state.get("status") not in {"handoff_required", "agent_owned"}:
            return {"accepted": False, "run_id": run_id, "owner": owner, "reason": f"当前状态不可接管: {state.get('status')}"}
        test_run = self._runs.get(run_id)
        if test_run is None:
            return {"accepted": False, "run_id": run_id, "owner": owner, "reason": "当前 MCP 进程没有保留官方 Tapwright Session"}
        if state.get("status") == "agent_owned":
            return {"accepted": True, "run_id": run_id, "owner": state.get("owner"), "status": "agent_owned", "handoff": self._read_json(handoff), "agent_session": self._read_json(run_dir / "agent-session.json")}
        try:
            self.ownership.release(run_id, state.get("lease_id"))
            lease = self.ownership.acquire(run_id, owner)
        except OwnershipError as exc:
            raise OrchestratorError(str(exc)) from exc
        session = self.agent_sessions.create(self._read_json(handoff), owner, lease.as_dict())
        if owner != "codex-auto":
            session["prompt"] += ("\n交互接管使用 test_orchestrator.agent_call 转发官方 Tapwright 调用，"
                                  "传入 run_id、lease_id、tool、arguments，自动保存观察记录。")
        self._capture_boundary(test_run, "handoff")
        (run_dir / "agent-session.json").write_text(json.dumps(session, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        state["owner"] = owner
        state["lease_id"] = lease.lease_id
        state["agent_session_id"] = session["session_id"]
        state["status"] = "agent_owned"
        self._write_state_file(run_id, state)
        test_run.events.append("agent_takeover_started", owner=owner, lease_id=lease.lease_id, session_id=session["session_id"])
        request = {
            "run_id": run_id,
            "owner": owner,
            "requested_at": utc_now(),
            "status": "accepted",
            "lease_id": lease.lease_id,
            "session_id": session["session_id"],
        }
        (run_dir / "takeover.request.json").write_text(json.dumps(request, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return {"accepted": True, "run_id": run_id, "owner": owner, "status": "agent_owned", "handoff": self._read_json(handoff), "agent_session": session}

    @staticmethod
    def _capture_boundary(test_run: TestRun, source: str, args=None) -> dict:
        if args is None:
            args = {"screenshot": True, "ocr": False}
        try:
            response = test_run.client.call("look", args)
            if not isinstance(response, dict):
                raise TapwrightError("invalid look response")
        except Exception as exc:
            record(test_run.run_dir, "look", args, {"text": str(exc)}, source=source, status="failed")
            if source == "host":
                # Let VisualReader distinguish implicit OCR failure from a lost connection.
                raise
            return {}
        row = record(test_run.run_dir, "look", args, response, source=source, local=True)
        test_run.events.append("agent_observation", source=source, sequence=row["sequence"],
                               screenshot=row["screenshot"], step_id=test_run.state.current_step)
        if source == "host" and row["status"] != "completed":
            raise TapwrightError(response_text(response)[:500] or "宿主观察失败")
        return response if row["status"] == "completed" else {}

    def agent_call(self, run_id: str, lease_id: str, tool: str, arguments: dict) -> dict:
        """Forward an interactive call through the retained official client and journal it."""
        with self._lock:
            state = self._load_state(run_id)
            run = self._runs.get(run_id)
            if (run is None or state.get("status") != "agent_owned" or not lease_id
                    or state.get("lease_id") != lease_id or not self.ownership.check(run_id, lease_id)["valid"]):
                raise OrchestratorError("当前接管会话或设备租约无效")
            if state.get("owner") == "codex-auto":
                raise OrchestratorError("自动接管正在使用设备")
            if not re.fullmatch(r"[a-z][a-z0-9_]*", tool) or not isinstance(arguments, dict):
                raise OrchestratorError("Tapwright 参数格式无效")
            args = dict(arguments)
            if tool == "look":
                args.setdefault("screenshot", True)
                args.setdefault("ocr", False)
            try:
                observed = run.client.call(tool, args)
            except Exception as exc:
                record(run.run_dir, tool, args, {"text": str(exc)}, status="failed")
                raise
            row = record(run.run_dir, tool, args, observed, local=True)
            return {"sequence": row["sequence"], "status": row["status"], "text": row["text"],
                    "screenshot": str(run.run_dir / row["screenshot"]) if row["screenshot"] else None}

    def submit_agent_result(self, run_id: str, result: Any, lease_id: str | None = None) -> dict[str, Any]:
        state = self._load_state(run_id)
        if state.get("status") != "agent_owned":
            raise OrchestratorError(f"当前状态不能提交 Agent 结果: {state.get('status')}")
        if lease_id and state.get("lease_id") != lease_id:
            raise OrchestratorError("lease_id 与当前 Agent 会话不匹配")
        try:
            agent = parse_agent_result(result)
        except AgentResultError as exc:
            agent = parse_agent_result({"outcome": "UNKNOWN", "summary": str(exc)})
        run_dir = self._run_dir(run_id)
        rows = collect(run_dir, agent.as_dict())
        state["agent_trace"] = TRACE
        state["agent_action_count"] = len(rows)
        (run_dir / "agent-result.json").write_text(json.dumps(sanitize(agent.as_dict()), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        test_run = self._runs.get(run_id)
        host: dict[str, Any] = {"passed": None, "reason": "官方 Tapwright Session 不在当前 MCP 进程中"}
        host_text = ""
        if test_run is not None:
            try:
                expected = test_run.case.final_expect_text

                def read_host():
                    if agent.outcome != "PASS":
                        return self._capture_boundary(test_run, "host")
                    response = test_run.visual.read(
                        lambda args: self._capture_boundary(test_run, "host", args),
                        {"screenshot": True}, expected)
                    if not response:
                        raise TapwrightError("宿主观察失败")
                    return response

                observed, reason = poll_look(read_host, expected, timeout=3 if agent.outcome == "PASS" else 0,
                                             final_steps=test_run.case.steps)
                test_run._save_response("agent-host", "look", observed)
                host_text = response_text(observed)
                if reason and agent.outcome == "PASS":
                    alternate = finish_expectation(test_run.goals, host_text)
                    if alternate:
                        expected, reason = alternate, ""
                missing = missing_text(host_text, expected)
                host = {"passed": not reason, "expected_text": list(expected), "observed_text": host_text,
                        "missing": missing, "reason": reason or "宿主重新 look 后核对最终业务状态"}
            except Exception as exc:
                host = {"passed": None, "reason": f"宿主无法重新观察设备: {exc}"}
            if test_run.state.origin.get("ocr_fallback"):
                state["ocr_fallback"] = test_run.state.origin["ocr_fallback"]
        if agent.outcome == "PASS" and agent.protocol != "official-tapwright-mcp":
            final = "BLOCKED"
            host = {**host, "passed": False, "reason": "Agent 结果未声明 official-tapwright-mcp，拒绝把旧设备链路当作成功"}
        elif agent.outcome == "PASS":
            final = "PASS" if host.get("passed") is True else "FAIL" if host.get("passed") is False else "BLOCKED"
            if host.get("reason") in {ENTRY_ONLY, "page loading"}:
                final = "UNKNOWN"
        elif agent.outcome in {"FAIL", "BLOCKED", "UNKNOWN"}:
            final = agent.outcome
        else:
            final = "UNKNOWN"
        if test_run and test_run.goals:
            observations = list(test_run.observations)
            observations.extend(trace_observations(rows, run_id, state["handoff_id"]))
            observations.append(("agent-host.look.json", "look", {}, host_text))
            try:
                goals = evaluate(test_run.goals, observations)
            except Exception as exc:
                goals = [{"id": goal["id"], "result": "UNKNOWN", "evidence": []}
                         for goal in test_run.goals if isinstance(goal, dict)]
                test_run.events.append("goal_evaluation_failed", error_type=type(exc).__name__)
                if final == "PASS":
                    final = "UNKNOWN"
                    host.update(passed=False, reason="业务目标核验异常")
            state["goal_results"] = host["goal_results"] = goals
            if final == "PASS" and incomplete(goals):
                final = "UNKNOWN"
                host.update(passed=False, reason=f"缺少业务目标证据 {incomplete(goals)}")
        state["status"] = {"PASS": "completed", "FAIL": "failed", "BLOCKED": "blocked", "UNKNOWN": "unknown"}[final]
        state["result"] = final
        state["finished_at"] = utc_now()
        state["host_assertion"] = host
        state["error"] = None if final == "PASS" else (
            host.get("reason") if agent.outcome == "PASS" else agent.summary or agent.blocked_reason or host.get("reason"))
        candidate_path = None
        try:
            if final == "PASS" and test_run is not None:
                candidate_path = self.path_store.find_by_source_run(run_id)
                if candidate_path is None:
                    candidate_path = self.path_store.save_candidate(
                        run_dir=test_run.run_dir,
                        case=test_run.case,
                        run_state=state,
                        agent_result=agent.as_dict(),
                    )
                state["candidate_path_id"] = candidate_path["path_id"]
                state["agent_case"] = self._save_exploration(test_run.case, state, test_run.handoff or {}, rows)
                test_run.events.append("agent_case_processed", **state["agent_case"])
            self._write_state_file(run_id, state)
            if test_run is not None:
                test_run.events.append("agent_result_submitted", agent_outcome=agent.outcome, result=final, host_assertion=host)
                test_run.events.append("run_completed", result=final, owner=state.get("owner"))
        finally:
            try:
                if test_run is not None:
                    test_run.client.stop()
            finally:
                self.ownership.release(run_id, state.get("lease_id"))
        return {
            "run_id": run_id,
            "agent_result": agent.as_dict(),
            "host_assertion": host,
            "result": final,
            "status": state["status"],
            "candidate_path": candidate_path,
            "agent_case": state.get("agent_case"),
        }

    def release_run(self, run_id: str, owner: str | None = None) -> dict[str, Any]:
        state = self._load_state(run_id)
        if owner and state.get("owner") != owner:
            raise OrchestratorError("owner 与当前运行不匹配")
        released = self.ownership.release(run_id, state.get("lease_id"))
        test_run = self._runs.get(run_id)
        if test_run is not None:
            test_run.client.stop()
        if state.get("status") == "agent_owned":
            state["agent_action_count"] = len(collect(self._run_dir(run_id)))
            state["agent_trace"] = TRACE
            state["status"] = "unknown"
            state["result"] = "UNKNOWN"
            state["finished_at"] = utc_now()
            state["error"] = "Agent 主动释放设备，未提交可验证结果"
            self._write_state_file(run_id, state)
        return {"run_id": run_id, "released": released, "result": state.get("result")}

    def verify_run(self, run_id: str, expected_result: str | None = None) -> dict[str, Any]:
        state = self._load_state(run_id)
        result = state.get("result")
        if expected_result is not None and expected_result not in TERMINAL_RESULTS:
            raise OrchestratorError(f"expected_result 必须是 {sorted(TERMINAL_RESULTS)} 之一")
        verified = result in TERMINAL_RESULTS and (expected_result is None or result == expected_result)
        return {
            "verified": verified,
            "run_id": run_id,
            "result": result,
            "status": state.get("status"),
            "expected_result": expected_result,
            "error": state.get("error"),
            "evidence_dir": state.get("evidence_dir"),
        }

    def get_report(self, run_id: str) -> dict[str, Any]:
        run_dir = self._run_dir(run_id)
        state = self._load_state(run_id)
        events_path = run_dir / "events.jsonl"
        events = []
        if events_path.exists():
            for line in events_path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    events.append(json.loads(line))
        files = sorted(path.name for path in run_dir.iterdir() if path.is_file())
        return {
            "run": state,
            "events": events,
            "evidence_files": files,
            "report_dir": str(run_dir),
        }

    def get_run_events(self, run_id: str, after: int = 0, limit: int = 100) -> dict[str, Any]:
        self._validate_run_id(run_id)
        after = max(0, int(after))
        limit = max(1, min(int(limit), 1000))
        path = self._run_dir(run_id) / "events.jsonl"
        if not path.exists():
            raise OrchestratorError(f"events not found: {run_id}")
        events: list[dict[str, Any]] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        selected = events[after:after + limit]
        return {
            "run_id": run_id,
            "events": selected,
            "after": after,
            "next": after + len(selected),
            "has_more": after + len(selected) < len(events),
            "total": len(events),
        }

    def _state_with_runtime(self, state: dict[str, Any]) -> dict[str, Any]:
        run_id = state.get("run_id")
        thread = self._threads.get(run_id)
        return {**state, "thread_alive": bool(thread and thread.is_alive())}

    def _read_state(self, run_id: str) -> dict[str, Any] | None:
        path = self._run_dir(run_id) / "run.json"
        if not path.exists():
            return None
        return self._read_json(path)

    def _write_state_file(self, run_id: str, state: dict[str, Any]) -> None:
        path = self._run_dir(run_id) / "run.json"
        temp = path.with_name(f"run.json.{threading.get_ident()}.tmp")
        temp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temp.replace(path)

    def _load_state(self, run_id: str) -> dict[str, Any]:
        self._validate_run_id(run_id)
        state = self._read_state(run_id)
        if state is None:
            raise OrchestratorError(f"run not found: {run_id}")
        return state

    def _run_dir(self, run_id: str) -> Path:
        self._validate_run_id(run_id)
        return self.reports_root / run_id

    @staticmethod
    def _validate_run_id(run_id: str) -> None:
        if not isinstance(run_id, str) or not RUN_ID_PATTERN.fullmatch(run_id):
            raise OrchestratorError("无效的 run_id")

    @staticmethod
    def _read_json(path: Path) -> dict[str, Any]:
        return json.loads(path.read_text(encoding="utf-8"))

