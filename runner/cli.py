from __future__ import annotations

import argparse
import json
from pathlib import Path

from .engine import TestRun
from .orchestrator import OrchestratorService


def project_root() -> Path:
    return Path(__file__).resolve().parents[1]


def case_root(root: Path, value: str | None) -> Path:
    return Path(value).resolve() if value else root / "学什么测试用例仓库" / "flows"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Phase-one test runner using the official Tapwright tool surface")
    parser.add_argument("--case-root", help="directory containing declarative JSON cases")
    parser.add_argument("--candidate-root", type=Path, help="候选套件根目录，默认与 flows 同级")
    parser.add_argument("--source", choices=("formal", "candidate"), default="formal")
    parser.add_argument("--reports-root", default="reports/orchestrator")
    sub = parser.add_subparsers(dest="command", required=True)
    listing = sub.add_parser("list", help="list declarative cases")
    validate = sub.add_parser("validate", help="validate one declarative case")
    validate.add_argument("case_id")
    health = sub.add_parser("health", help="check the official Tapwright environment")
    health.add_argument("--no-doctor", action="store_true", help="skip the Tapwright doctor command")
    start = sub.add_parser("start", help="execute one case")
    start.add_argument("case_id")
    start.add_argument("--reuse-daemon", action="store_true", help="use an already running official Tapwright daemon")
    run = sub.add_parser("run", help="execute one case with automatic takeover")
    run.add_argument("case_id")
    run.add_argument("--timeout-seconds", type=float, default=1800)
    run.add_argument("--agent-timeout-seconds", type=float, default=900)
    run.add_argument("--reuse-daemon", action="store_true")
    suite = sub.add_parser("suite", help="execute every case in one requirement directory")
    suite.add_argument("suite")
    suite.add_argument("--timeout-seconds", type=float, default=1800)
    suite.add_argument("--agent-timeout-seconds", type=float, default=900)
    suite.add_argument("--reuse-daemon", action="store_true")
    suite.add_argument("--stop-on-failure", action="store_true")
    for command in (listing, validate, start, run, suite):
        command.add_argument("--source", choices=("formal", "candidate"), default=argparse.SUPPRESS)
        if command != suite:
            command.add_argument("--suite", help="限定需求目录")
    agent = sub.add_parser("agent", help="按编号管理独立探索版本，仅 replay 操作设备")
    agent.add_argument("action", choices=("list", "validate", "replay", "approved", "rejected",
                                          "pin", "unpin", "promote", "import-run", "rebuild"))
    agent.add_argument("--suite")
    agent.add_argument("--case-id")
    agent.add_argument("--version", type=int)
    agent.add_argument("--revision")
    agent.add_argument("--run-id")
    agent.add_argument("--timeout-seconds", type=float, default=1800)
    agent.add_argument("--agent-timeout-seconds", type=float, default=900)
    agent.add_argument("--reuse-daemon", action="store_true")
    agent.add_argument("--dry-run", action="store_true")
    agent.add_argument("--overwrite", action="store_true")
    status = sub.add_parser("status", help="read a saved run.json")
    status.add_argument("run_id")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return execute(args)
    except (OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        return 2


def execute(args: argparse.Namespace) -> int:
    root = project_root()
    service = OrchestratorService(root, reports_root=root / args.reports_root,
                                  case_root=case_root(root, args.case_root), candidate_root=args.candidate_root)
    source = args.source
    suite = getattr(args, "suite", None)
    if args.command == "agent":
        options = {key: value for key, value in vars(args).items()
                   if key not in {"case_root", "candidate_root", "reports_root", "source", "command"}}
        result = service.agent_cases(**options)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if args.action == "replay":
            return 0 if result["independent_replay"] == "passed" else 1
        return 0 if result.get("valid", True) and result.get("saved", True) else 1
    if args.command == "list":
        for case in service.list_cases(source=source, suite=suite)["cases"]:
            print(f"{case['case_id']}\t{case['title']}\t{source}\t{case['suite']}")
        return 0
    if args.command == "health":
        value = service.health_check(run_doctor=not args.no_doctor)
        print(json.dumps(value, ensure_ascii=False, indent=2))
        return 0 if value.get("ready") else 1
    if args.command == "validate":
        value = service.validate_case(args.case_id, source=source, suite=suite)
        print(json.dumps(value, ensure_ascii=False, indent=2))
        return 0 if value.get("valid") else 1
    if args.command == "start":
        case = service.resolve_case(args.case_id, source=source, suite=suite)
        run = TestRun(case, root / args.reports_root, root)
        run.history_root = service.case_root
        run.candidate_root = service.candidates.root
        result = run.run(manage_daemon=not args.reuse_daemon)
        print(json.dumps(result.as_dict(), ensure_ascii=False, indent=2))
        return 0 if result.result == "PASS" else 1
    if args.command == "run":
        result = service.run_case(args.case_id, args.timeout_seconds, args.agent_timeout_seconds,
                                  args.reuse_daemon, source=source, suite=suite)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["run"].get("result") == "PASS" else 1
    if args.command == "suite":
        result = service.run_suite(
            args.suite, source=source,
            timeout_seconds=args.timeout_seconds,
            agent_timeout_seconds=args.agent_timeout_seconds,
            reuse_daemon=args.reuse_daemon,
            stop_on_failure=args.stop_on_failure,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["result"] == "PASS" else 1
    run_file = root / args.reports_root / args.run_id / "run.json"
    if args.command == "status":
        if not run_file.exists():
            raise SystemExit(f"run not found: {args.run_id}")
        print(run_file.read_text(encoding="utf-8"), end="")
        return 0
    return 2
