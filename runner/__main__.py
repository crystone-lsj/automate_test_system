"""Run from the repository root: python -m runner --platform ios --check."""
import argparse
import sys
from pathlib import Path
from uuid import uuid4

from device.contract import AdapterError, ErrorCode
from device.registry import Registry
from policy.ledger import Ledger
from reporting.events import Events
from .schema import Invalid, load

ROOT = Path(__file__).resolve().parents[1]


def batches(plan, interactive):
    if not interactive:
        yield plan
        return
    menu = {str(i): f for i, f in enumerate(plan, 1)}
    names = {f.id: f for f in plan}
    while True:
        print("  ".join(f"{key}. {flow.id}" for key, flow in menu.items()))
        try:
            value = input("输入用例编码或序号（回车全部，0 结束）：").strip()
        except EOFError:
            return
        if value == "0":
            return
        if not value:
            yield plan
        elif (flow := menu.get(value) or names.get(value)):
            yield [plan[0]] if flow == plan[0] else [plan[0], flow]
        else:
            print("未注册的用例")


def execute(plan, registry, app, args):
    from .engine import Attempt
    from .recovery import Session
    from .traces import Trace

    run_id = uuid4().hex
    directory = args.reports / args.platform / run_id
    events = Events(directory, run_id, args.platform, args.device, args.build)
    events("run", app=app, cases=[f.id for f in plan], report=str(events.path))
    ledger = Ledger(directory / "dispatch.sqlite")
    adapter = None
    interactive = getattr(args, "interactive", False)
    selected = [] if interactive else plan
    try:
        required = frozenset.union(*(f.required for f in plan))
        adapter = registry.prepare(args.platform, app, args.build, required)
        ctx = adapter.open(args.device)
        if (ctx.platform, ctx.device_key, ctx.app_id, ctx.build) != (
                args.platform, args.device, app, args.build) or not required <= ctx.capabilities:
            raise AdapterError(ErrorCode.DENIED, "会话与目标不符")
        adapter.launch()
        session = Session(explore=getattr(args, "explore", ()))
        for selected in batches(plan, interactive):
            trace = Trace(directory.parent / "traces", selected, ctx, getattr(args, "replay", None), events)
            session.attach(trace)
            for flow in selected:
                attempt = Attempt(flow, adapter, ctx, run_id, ledger, events, session=session, root=getattr(args, "cases", None))
                if attempt.run() != "PASS":
                    break
                ctx = attempt.ticket.context
            else:
                trace.finish(True)
                continue
            if trace.saved is not None and trace.replay == "verified":
                trace.invalidate()
            break
        events("agent_summary", incidents=session.incidents, recovered=session.recovered,
               model_calls=session.calls, vision_calls=session.vision_calls, tokens=session.tokens, operations=session.operations)
    except (AdapterError, KeyboardInterrupt) as exc:
        reason = str(exc) if isinstance(exc, AdapterError) else "用户中断"
        events("blocked", reason=reason)
        current = next((flow for flow in selected if flow.id not in events.results), None)
        events("result", case=current.id if current else "session", status="BLOCKED")
    finally:
        ledger.close()
        if adapter:
            try:
                adapter.close()
            except AdapterError as exc:
                events("result", case="close", status="BLOCKED", reason=str(exc))
    for flow in selected:
        if flow.id not in events.results:
            events("result", case=flow.id, status="SKIPPED", reason="前序流程未通过，保留现场")
    return events.summarize()


def main():
    if sys.argv[1:2] == ["coverage"]:
        from .coverage import main as coverage
        return coverage(ROOT, sys.argv[2:])
    parser = argparse.ArgumentParser(description="M3 YAML 真机执行与导航恢复")
    parser.add_argument("--platform", required=True, choices=["ios", "android"])
    parser.add_argument("--device", default="iPhone", choices=["iPad", "iPhone"])
    parser.add_argument("--build")
    parser.add_argument("--cases", type=Path, default=ROOT / "学什么测试用例仓库")
    parser.add_argument("--reports", type=Path, default=ROOT / "reports")
    parser.add_argument("--case", action="append", default=[])
    parser.add_argument("--check", action="store_true", help="只校验 YAML 和绑定")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--interactive", action="store_true", help="同一终端会话连续选例，0 退出")
    mode.add_argument("--replay", metavar="SHA256|verified", help="新进程严格回放候选或已验证路径，禁用模型")
    mode.add_argument("--explore", action="append", default=[], metavar="CASE:NODE",
                      help="撤去指定节点的脚本导航，由 Agent 补步，保留必经断言")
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
    allowed = {f"{cid}:{node['id']}" for cid in selected for node in flows[cid].nodes
               if node["action"] in flows[cid].bindings and not flows[cid].bindings[node["action"]].write}
    if set(args.explore) - allowed:
        parser.error("探索须指定当前用例可执行的导航节点")
    if args.check:
        print("校验通过：", ", ".join(selected))
        return 0
    if not args.case and not args.interactive:
        selected = [cid for cid in selected if not cid.startswith("hw-") and
                    not any(b.write for b in flows[cid].bindings.values())]
    if not args.build:
        parser.error("真机运行必须指定 --build")
    return execute([flows[cid] for cid in selected], registry, policies[args.platform][0], args)


if __name__ == "__main__":
    raise SystemExit(main())
