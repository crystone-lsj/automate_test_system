"""Run from the repository root: python -m runner --platform ios --check."""
import argparse
from pathlib import Path
from uuid import uuid4

from device.contract import AdapterError, ErrorCode
from device.registry import Registry
from policy.ledger import Ledger
from reporting.events import Events
from .engine import Attempt
from .schema import Invalid, load

ROOT = Path(__file__).resolve().parents[1]


def execute(plan, registry, app, args):
    run_id = uuid4().hex
    directory = args.reports / args.platform / run_id
    events = Events(directory, run_id, args.platform, args.device, args.build)
    events("run", app=app, cases=[f.id for f in plan], report=str(events.path))
    ledger = Ledger(directory / "dispatch.sqlite")
    adapter = None
    try:
        required = frozenset.union(*(f.required for f in plan))
        adapter = registry.prepare(args.platform, app, args.build, required)
        ctx = adapter.open(args.device)
        if (ctx.platform, ctx.device_key, ctx.app_id, ctx.build) != (
                args.platform, args.device, app, args.build) or not required <= ctx.capabilities:
            raise AdapterError(ErrorCode.DENIED, "会话与目标不符")
        adapter.launch()
        for flow in plan:
            if Attempt(flow, adapter, ctx, run_id, ledger, events).run() != "PASS":
                break
    except (AdapterError, KeyboardInterrupt) as exc:
        reason = str(exc) if isinstance(exc, AdapterError) else "用户中断"
        events("blocked", reason=reason)
        current = next((flow for flow in plan if flow.id not in events.results), None)
        events("result", case=current.id if current else "session", status="BLOCKED")
    finally:
        ledger.close()
        if adapter:
            try:
                adapter.close()
            except AdapterError as exc:
                events("result", case="close", status="BLOCKED", reason=str(exc))
    for flow in plan:
        if flow.id not in events.results:
            events("result", case=flow.id, status="SKIPPED", reason="前序流程未通过，保留现场")
    return events.summarize()


def main():
    parser = argparse.ArgumentParser(description="M2 YAML 测试运行器")
    parser.add_argument("--platform", required=True, choices=["ios", "android"])
    parser.add_argument("--device", default="iPhone", choices=["iPad", "iPhone"])
    parser.add_argument("--build")
    parser.add_argument("--cases", type=Path, default=ROOT / "学什么测试用例仓库")
    parser.add_argument("--reports", type=Path, default=ROOT / "reports")
    parser.add_argument("--case", action="append", default=[])
    parser.add_argument("--check", action="store_true", help="只校验 YAML 和绑定")
    args = parser.parse_args()
    registry = Registry()
    policies = {}
    if args.platform == "ios":
        from platforms.ios.bindings import POLICY
        from platforms.ios.adapter import IOSAdapter
        registry.register("ios", lambda: IOSAdapter(args.device))
        policies["ios"] = POLICY
    try:
        flows = load(args.cases, args.platform, policies)
    except Invalid as exc:
        parser.error(str(exc))
    selected = list(dict.fromkeys(["ios-startup", *(args.case or flows)]))
    if set(selected) - flows.keys():
        parser.error("未注册的用例")
    if args.check:
        print("校验通过：", ", ".join(selected))
        return 0
    if not args.build:
        parser.error("真机运行必须指定 --build")
    return execute([flows[cid] for cid in selected], registry, policies[args.platform][0], args)


if __name__ == "__main__":
    raise SystemExit(main())
