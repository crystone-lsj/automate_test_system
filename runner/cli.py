from __future__ import annotations

import argparse
import json
from pathlib import Path

from .cases import CaseCatalog
from .engine import TestRun
from .orchestrator import OrchestratorService


def project_root() -> Path:
    return Path(__file__).resolve().parents[1]


def case_root(root: Path, value: str | None) -> Path:
    return Path(value).resolve() if value else root.parent / "自动化测试方案研究" / "学什么测试用例仓库" / "flows"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Phase-one test runner using the official Tapwright tool surface")
    parser.add_argument("--case-root", help="directory containing declarative JSON cases")
    parser.add_argument("--reports-root", default="reports/orchestrator")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="list declarative cases")
    validate = sub.add_parser("validate", help="validate one declarative case")
    validate.add_argument("case_id")
    health = sub.add_parser("health", help="check the official Tapwright environment")
    health.add_argument("--no-doctor", action="store_true", help="skip the Tapwright doctor command")
    start = sub.add_parser("start", help="execute one case")
    start.add_argument("case_id")
    start.add_argument("--reuse-daemon", action="store_true", help="use an already running official Tapwright daemon")
    suite = sub.add_parser("suite", help="execute every case in one requirement directory")
    suite.add_argument("suite")
    suite.add_argument("--timeout-seconds", type=float, default=1800)
    suite.add_argument("--agent-timeout-seconds", type=float, default=900)
    suite.add_argument("--reuse-daemon", action="store_true")
    suite.add_argument("--stop-on-failure", action="store_true")
    status = sub.add_parser("status", help="read a saved run.json")
    status.add_argument("run_id")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = project_root()
    catalog = CaseCatalog(case_root(root, args.case_root))
    if args.command == "list":
        for case in catalog.list_cases():
            print(f"{case.id}\t{case.title}")
        return 0
    if args.command == "health":
        value = OrchestratorService(root, case_root=case_root(root, args.case_root)).health_check(run_doctor=not args.no_doctor)
        print(json.dumps(value, ensure_ascii=False, indent=2))
        return 0 if value.get("ready") else 1
    if args.command == "validate":
        value = OrchestratorService(root, case_root=case_root(root, args.case_root)).validate_case(args.case_id)
        print(json.dumps(value, ensure_ascii=False, indent=2))
        return 0 if value.get("valid") else 1
    if args.command == "start":
        case = catalog.find(args.case_id)
        result = TestRun(case, root / args.reports_root, root).run(manage_daemon=not args.reuse_daemon)
        print(json.dumps(result.as_dict(), ensure_ascii=False, indent=2))
        return 0 if result.result == "PASS" else 1
    if args.command == "suite":
        service = OrchestratorService(root, reports_root=root / args.reports_root, case_root=catalog.root)
        result = service.run_suite(
            args.suite,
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
