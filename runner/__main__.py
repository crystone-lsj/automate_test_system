"""唯一测试入口。运行前先校验 YAML，再由平台适配器执行真实设备测试。"""
import argparse
import sys
from pathlib import Path
from uuid import uuid4

from device.contract import AdapterError, ErrorCode
from device.registry import Registry
from policy.ledger import Ledger
from reporting.events import Events
from .schema import Invalid, SESSION_CASES, load
from .accounts import load as load_account

ROOT = Path(__file__).resolve().parents[1]

GROUP_TITLES = {
    "orders": "订单",
    "parent-payment": "家长缴费与选课单",
    "parent-payment-checkout-branches": "课程、客服与支付分支",
    "after-class-homework": "课后作业",
}


def _grouped(plan):
    groups = []
    for flow in plan:
        if flow.id in SESSION_CASES:
            continue
        for suite, flows in groups:
            if suite == flow.suite:
                flows.append(flow)
                break
        else:
            groups.append((flow.suite, [flow]))
    return groups


def batches(plan, interactive):
    if not interactive:
        yield [flow for flow in plan if flow.id not in SESSION_CASES]
        return
    groups = _grouped(plan)
    group_menu = {str(i): group for i, group in enumerate(groups, 1)}
    group_names = {suite: (suite, flows) for suite, flows in groups}
    while True:
        print("业务测试分组：")
        print("  ".join(f"{key}. {GROUP_TITLES.get(suite, suite)}（{len(flows)} 条）"
                         for key, (suite, flows) in group_menu.items()))
        try:
            value = input("输入分组序号或名称（回车运行全部分组，0 结束）：").strip()
        except EOFError:
            return
        if value == "0":
            return
        if not value:
            chosen_groups = groups
        else:
            tokens = [token.strip() for token in value.split(",") if token.strip()]
            chosen_groups = [group_menu.get(token) or group_names.get(token)
                             for token in tokens]
            if not chosen_groups or any(group is None for group in chosen_groups):
                print("存在未注册的业务分组，请重新输入")
                continue
        for suite, flows in chosen_groups:
            print(f"\n{GROUP_TITLES.get(suite, suite)} 测试用例：")
            case_menu = {str(i): flow for i, flow in enumerate(flows, 1)}
            case_names = {flow.id: flow for flow in flows}
            print("  ".join(f"{key}. {flow.id}" for key, flow in case_menu.items()))
            try:
                selection = input("输入用例序号或编码，多个用逗号分隔（回车运行本组，b 返回分组）：").strip()
            except EOFError:
                return
            if selection.lower() == "b":
                continue
            if selection == "0":
                return
            if not selection:
                chosen = flows
            else:
                tokens = [token.strip() for token in selection.split(",") if token.strip()]
                chosen = [case_menu.get(token) or case_names.get(token) for token in tokens]
                if not chosen or any(flow is None for flow in chosen):
                    print("存在未注册的测试用例，本组未执行")
                    continue
            yield chosen


def execute(plan, registry, app, args):
    from .engine import Attempt
    from .recovery import Session
    from .startup_recovery import recover_startup_step
    from .traces import Trace

    run_id = uuid4().hex
    directory = args.reports / args.platform / run_id
    events = Events(directory, run_id, args.platform, args.device, args.build)
    interactive = getattr(args, "interactive", False)
    startup = next((flow for flow in plan if flow.id == "ios-startup"), None)
    login = next((flow for flow in plan if flow.id == "ios-login"), None)
    events("run", app=app,
           cases=[f.id for f in plan if f.id not in SESSION_CASES],
           interactive=interactive, report=str(events.path))
    ledger = Ledger(directory / "dispatch.sqlite")
    adapter = None
    selected = []
    setup = startup.document.get("startup", []) if startup else []
    login_setup = login.document.get("startup", []) if login else []
    ran_case = False
    startup_ready = False
    try:
        required = frozenset.union(*(f.required for f in plan))
        adapter = registry.prepare(args.platform, app, args.build, required)
        ctx = adapter.open(args.device)
        if (ctx.platform, ctx.device_key, ctx.app_id, ctx.build) != (
                args.platform, args.device, app, args.build) or not required <= ctx.capabilities:
            raise AdapterError(ErrorCode.DENIED, "会话与目标不符")
        try:
            adapter.launch()
        except AdapterError as exc:
            if exc.code not in {ErrorCode.OFFLINE, ErrorCode.TIMEOUT, ErrorCode.UNKNOWN}:
                raise
            reconnect = getattr(adapter, "reconnect", None)
            if not reconnect:
                raise
            context = reconnect()
            events("device_reconnected", phase="launch",
                   session_epoch=context.session_epoch)
            adapter.launch()
        handle_alerts = getattr(adapter, "handle_system_alerts", None)
        if handle_alerts:
            events("startup_system_alerts", status="handling")
            handle_alerts()
        session = Session(explore=getattr(args, "explore", ()))
        account_root = getattr(args, "cases", None) or (ROOT / "学什么测试用例仓库")
        credentials = load_account(account_root)
        session.set_credentials(*(credentials or (None, None)))
        if login and hasattr(adapter, "configure_case_setup"):
            adapter.configure_case_setup(login.document.get("login_guards", []))

        def ensure_startup():
            nonlocal startup_ready
            if startup_ready:
                return
            execute_setup = getattr(adapter, "execute_case_setup", None)
            if execute_setup:
                print("启动检查：打开 App、处理系统弹窗并收起年级选择")
                events("startup_case_setup", steps=[step.get("id", step.get("kind")) for step in setup])
                execute_setup(setup, recover=lambda step, error: recover_startup_step(
                    adapter, startup.document if startup else {}, setup, step, error, events,
                    credentials=credentials))
            if hasattr(adapter, "assert_app_ready"):
                adapter.assert_app_ready()
            startup_ready = True
            events("startup_case_setup_ready", status="verified_app_ready")
            if startup:
                events("result", case="ios-startup", status="PASS",
                       reason="App 已打开且页面稳定，系统弹窗和年级入口已处理")

        def ensure_login():
            ensure_startup()
            # Older test doubles and non-iOS adapters may not expose the
            # app-specific login contract. The real iOS adapter is required
            # to provide it, while generic runner tests can still exercise
            # business navigation without a fake login flow.
            if not login or not hasattr(adapter, "check_login"):
                return
            signed_in = adapter.check_login()
            events("login_check", status="signed_in" if signed_in else "login_required")
            print("登录检查：已登录" if signed_in else "登录检查：未登录，执行登录用例")
            if not signed_in:
                phone, password = credentials or (None, None)
                events("login_case_start", case="ios-login",
                       steps=[step.get("id", step.get("kind")) for step in login_setup])
                execute_setup = getattr(adapter, "execute_case_setup", None)
                if not execute_setup:
                    raise AdapterError(ErrorCode.MISSING, "平台未提供登录用例执行器")
                execute_setup(login_setup, phone, password,
                              recover=lambda step, error: recover_startup_step(
                                  adapter, login.document, login_setup, step, error, events,
                                  credentials=credentials))
                if not adapter.check_login():
                    raise AdapterError(ErrorCode.ASSERTION, "登录用例执行后仍未识别为已登录")
                events("login_case_complete", case="ios-login", status="PASS")
                events("result", case="ios-login", status="PASS", reason="独立登录用例执行完成")
            else:
                events("result", case="ios-login", status="PASS", reason="当前账号已登录，跳过登录操作")

        for selected in batches(plan, interactive):
            ensure_login()
            events("selection", cases=[flow.id for flow in selected])
            if not selected:
                continue
            ran_case = True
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
        if interactive and not ran_case and "session" not in events.results:
            events("result", case="session", status="PASS", reason="用户结束菜单，未选择业务用例")
        events("agent_summary", incidents=session.incidents, recovered=session.recovered,
               model_calls=session.calls, vision_calls=session.vision_calls, tokens=session.tokens, operations=session.operations)
    except (AdapterError, KeyboardInterrupt) as exc:
        reason = str(exc) if isinstance(exc, AdapterError) else "用户中断"
        events("blocked", reason=reason)
        if startup and startup.id not in events.results:
            events("result", case=startup.id, status="BLOCKED", reason=reason)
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
    parser = argparse.ArgumentParser(description="M6 YAML 真机测试运行器")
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
    selected = list(dict.fromkeys(["ios-startup", "ios-login", *(args.case or flows)]))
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
