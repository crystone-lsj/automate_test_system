"""M1 verification entry. No model, business writes or general-purpose click interface."""
import argparse
import json
import re
import time
import struct

from device.contract import AdapterError, Binding, Capability, ErrorCode
from device.queue import NavigationQueue, Owner
from device.registry import Registry
from runner.service import observe_service as read_service
from .adapter import IOSAdapter
from .host import APP, WDA, discover, installed


def emit(**result):
    print(json.dumps(result, ensure_ascii=False), flush=True)


def wait_page(queue, name):
    for _ in range(8):
        ticket, snap = queue.observe(Owner.SCRIPT)
        if snap.page == name and (name != "service" or any(e.role == "visual:back" for e in snap.elements)):
            return ticket, snap
        time.sleep(0.5)
    if name == snap.page == "service":
        raise AdapterError(ErrorCode.TARGET, "客服已出现，但未同时确认独立标题、输入框和唯一返回箭头")
    raise AdapterError(ErrorCode.PAGE, f"预期 {name}，实际 {snap.page}")


MODES = {"mode:在线网课", "mode:线下面授"}
WEB_ACTIONS = {
    "diagnose": ("detail", None),
    "dialog_service": ("detail", None), "leave_service": ("service", "detail"),
    "leave_detail": ("detail", "list"), "leave_list": ("list", "home"),
}


def observe_service(queue, ticket, timeout):
    read_service(queue, ticket, timeout, lambda: wait_page(queue, "service"), emit)


def check_service(queue, ticket, snap, timeout):
    def listing(s):
        return {e for e in s.evidence if e.startswith(("card:", "mode:"))}

    baseline = listing(snap)
    candidates = sorted(int(e.role.split("_")[-1]) for e in snap.elements
                        if e.role.startswith("web:candidate_"))
    for index in candidates:
        if listing(snap) != baseline:
            raise AdapterError(ErrorCode.STALE, "返回后列表变更")
        cards = [json.loads(e[5:]) for e in baseline if e.startswith("card:")]
        matches = [card for card in cards if card[0] == index]
        if len(matches) != 1:
            raise AdapterError(ErrorCode.TARGET, "课程卡片归属不唯一")
        _, name, code, _ = matches[0]
        queue.execute(ticket, "detail", f"candidate_{index}")
        time.sleep(0.8)
        ticket, _ = wait_page(queue, "detail")
        snap = queue.observe_webview(ticket, timeout)
        classes = [json.loads(e[6:]) for e in snap.evidence if e.startswith("class:")]
        if (len(classes) != 1 or not name or name not in classes[0][0]
                or (code and code != classes[0][1])):
            raise AdapterError(ErrorCode.ASSERTION, "课程卡片与详情不匹配")
        emit(card_title_matches=True, class_code_source="list_and_detail" if code else "detail")
        if any(e.role == "web:diagnose" for e in snap.elements):
            break
        queue.execute(ticket, "list", "leave_detail")
        ticket, _ = wait_page(queue, "list")
        snap = queue.observe_webview(ticket, timeout)
    else:
        raise AdapterError(ErrorCode.MISSING, "可见课程中没有可诊断班级")
    original = None
    for name, (page, parent) in WEB_ACTIONS.items():
        if snap.page != page:
            raise AdapterError(ErrorCode.PAGE, f"{name}: {snap.page}")
        data = snap.evidence
        controls = [e.role for e in snap.elements if e.role.startswith(("web:", "visual:"))]
        emit(step=name, page=page, controls=controls)
        identity = {e for e in data if e.startswith("class:")}
        if name == "diagnose":
            if len(identity) != 1 or "dialog_absent" not in data:
                raise AdapterError(ErrorCode.ASSERTION, "班级身份或弹窗状态不明确")
            original = identity
        if name in {"dialog_service", "leave_detail"} and identity != original:
            raise AdapterError(ErrorCode.ASSERTION, "课程全名或班号不符")
        if name == "leave_service":
            if not {"service_title", "service_input"} <= data:
                raise AdapterError(ErrorCode.ASSERTION, "客服标题和输入框未就绪")
            observe_service(queue, ticket, timeout)
            ticket, snap = wait_page(queue, "service")
        if name == "leave_detail" and "dialog_absent" not in data:
            raise AdapterError(ErrorCode.ASSERTION, "诊断弹窗未消失")
        queue.execute(ticket, name, name)
        time.sleep(0.8)
        expected = parent or {"diagnose": "detail",
                              "dialog_service": "service"}[name]
        ticket, snap = wait_page(queue, expected)
        if expected not in {"home", "service"}:
            snap = queue.observe_webview(ticket, timeout)
    emit(service_navigation="passed", same_class=True, dialog_absent=True, page=snap.page)


def check_h5(queue, adapter, result, timeout):
    from .web import inspect_web

    active = result.evidence & MODES
    if len(active) != 1:
        raise AdapterError(ErrorCode.TARGET, "未能唯一确定选中的授课模式")
    try:
        inspect_web(adapter.serial, APP, "list", timeout, stall_reply=True)
    except AdapterError as exc:
        if exc.code != ErrorCode.TIMEOUT:
            raise
        emit(dom_timeout="after_runtime_evaluate_sent")
    else:
        raise AdapterError(ErrorCode.ASSERTION, "未触发查询超时")
    for mode in [next(iter(MODES - active)), next(iter(active))]:
        ticket, _ = wait_page(queue, "list")
        queue.execute(ticket, "list", mode)
        time.sleep(1)
        confirmed_ticket, _ = wait_page(queue, "list")
        confirmed = queue.observe_webview(confirmed_ticket, timeout)
        if mode not in confirmed.evidence:
            raise AdapterError(ErrorCode.ASSERTION, "DOM 未确认切换结果")
        emit(selected=mode, session_epoch=confirmed_ticket.context.session_epoch)
    emit(h5_roundtrip="passed")


def check_scroll(queue, ticket, before, timeout):
    def first_y(snap):
        values = [int(f[8:]) for f in snap.evidence if f.startswith("first_y:")]
        if len(values) != 1:
            raise AdapterError(ErrorCode.MISSING, "未确定列表滚动位置")
        return values[0]

    previous = first_y(before)
    directions = ("up", "down", "up") if previous < 0 else ("down", "up")
    for direction in directions:
        queue.execute(ticket, "list", direction)
        time.sleep(1)
        ticket, _ = wait_page(queue, "list")
        snap = queue.observe_webview(ticket, timeout)
        current = first_y(snap)
        targets = [e.role for e in snap.elements if e.role.startswith("web:candidate_")]
        if (not targets or len(targets) != len(set(targets)) or
                (previous-current if direction == "down" else current-previous) <= 1):
            raise AdapterError(ErrorCode.ASSERTION, "滚动未生效或可见目标不唯一")
        emit(direction=direction, delta=current-previous, visible_targets=len(targets))
        previous = current
    queue.execute(ticket, "home", "leave_list")
    wait_page(queue, "home")
    emit(scroll="passed", page="home")


def check_order(snap):
    data = snap.evidence
    courses = [e.split(":", 2)[-1] for e in data if e.startswith("course:")]
    totals = [e[6:] for e in data if e.startswith("total:")]
    methods = [e[7:].rsplit(":", 1) for e in data if e.startswith("method:")]
    if (snap.page != "order" or "dom:order" not in data or not courses or not all(courses)
            or len(totals) != 1 or not re.fullmatch(r"[¥￥]?\s*\d+(?:\.\d{1,2})?", totals[0].replace(",", ""))
            or "methods_ready" not in data or not methods or f"method_count:{len(methods)}" not in data
            or any(len(m) != 2 or not m[0] or m[1] not in {"true", "false"} for m in methods)
            or len(dict(methods)) != len(methods)):
        raise AdapterError(ErrorCode.MISSING, "订单明细、金额或支付渠道状态不完整")
    emit(order_dom="observed", course_count=len(courses), total=totals[0],
         available={name: state == "true" for name, state in methods})


def run(args):
    if args.mode == "inventory":
        apps = installed(discover(args.device))
        emit(device=args.device, app_build=apps.get(APP), wda_build=apps.get(WDA+".xctrunner"))
        return
    if not args.build:
        raise AdapterError(ErrorCode.MISSING, "请用 --build 指定待验收的学什么构建号")
    registry = Registry()
    registry.register("ios", lambda: IOSAdapter(args.device))
    adapter = registry.prepare("ios", APP, args.build, frozenset({Capability.UI_TREE, Capability.TAP}))
    emit(device=args.device, build=args.build, preflight="ok")
    try:
        ctx = adapter.open(args.device)
        if args.launch:
            adapter.launch()
        bindings = {key: Binding("ios", APP, "m1", page, "tab:" + label, Capability.TAP)
                    for key, page, label in [("mine", "home", "我的"), ("home", "mine", "选课")]}
        bindings["art"] = Binding("ios", APP, "m1", "home", "subject:美育", Capability.TAP)
        for mode in MODES:
            bindings[mode] = Binding("ios", APP, "m1", "list", mode, Capability.TAP)
        for direction in ("up", "down"):
            bindings[direction] = Binding("ios", APP, "m1", "list", "web:scroll",
                                          Capability.SCROLL, direction=direction)
        for name, (page, parent) in WEB_ACTIONS.items():
            role = "visual:back" if page == "service" else "web:back" if parent else "web:"+name
            bindings[name] = Binding("ios", APP, "m1", page, role,
                                     Capability.BACK if parent else Capability.TAP, parent)
        for i in range(16):
            bindings[f"candidate_{i}"] = Binding("ios", APP, "m1", "list", f"web:candidate_{i}", Capability.TAP)
        queue = NavigationQueue(adapter, ctx, "m1", "probe", bindings)
        ticket, snap = queue.observe(Owner.SCRIPT)
        emit(page=snap.page, viewport=snap.viewport, scale=snap.scale, controls=len(snap.elements))
        if args.mode == "inspect" or snap.page == "unknown":
            labels = {"选课", "我的", "我的订单", "科学思维", "美育", "在线网课", "线下面授",
                      "班级详情", "在线客服", "客服中心", "确认订单", "全部", "已退费", "待付款", "已付款",
                      "您还没有任何订单", "返回", "上一页", "全部课程", "查看全部", "短期班", "秋季课",
                      "学习", "讲次列表", "专属探索", "去拍照", "拍照提交", "示例"}
            emit(markers=[(c.label, c.role, c.rect, c.selected, c.enabled, c.covers)
                          for c in adapter.screen.items if c.label in labels],
                 roles=[(e.role, e.actionable) for e in snap.elements
                        if e.role in {"orders:all", "返回", "上一页"}],
                 evidence=sorted(e for e in snap.evidence if not e.startswith("grade:")),
                 grade_detected=any(e.startswith("grade:") for e in snap.evidence),
                 tab_count=sum(c.role == "tab" for c in adapter.screen.items))
            if snap.page == "service":
                emit(back_points=[point for e, point in adapter.points.items() if e.role == "visual:back"],
                     insets=adapter.screen.insets, evidence=sorted(snap.evidence))
        if args.mode in {"courses", "h5-roundtrip", "service", "scroll"}:
            if args.mode == "service" and snap.page == "mine":
                queue.execute(ticket, "home", "home")
                ticket, snap = wait_page(queue, "home")
            if snap.page == "home":
                emit(subject_candidates=sum(e.role == "subject:美育" for e in snap.elements))
                queue.execute(ticket, "list", "art")
            ticket, snap = wait_page(queue, "list")
            emit(page=snap.page, controls=len(snap.elements),
                 back=sum(e.role in {"返回", "上一页"} for e in snap.elements))
            result = queue.observe_webview(ticket, args.timeout)
            emit(anchors=sorted(e.role for e in result.elements if e.role.startswith("web:")))
            emit(evidence=sorted(e for e in result.evidence if not e.startswith(("card:", "anchor:"))))
            if args.mode == "h5-roundtrip":
                check_h5(queue, adapter, result, args.timeout)
            if args.mode == "service":
                check_service(queue, ticket, result, args.timeout)
            if args.mode == "scroll":
                check_scroll(queue, ticket, result, args.timeout)
        elif args.mode == "service-return":
            queue.execute(ticket, "return", "leave_service")
            ticket, _ = wait_page(queue, "detail")
            result = queue.observe_webview(ticket, args.timeout)
            emit(page=result.page, dialog_absent="dialog_absent" in result.evidence,
                 class_present=any(e.startswith("class:") for e in result.evidence))
            queue.execute(ticket, "list", "leave_detail")
            ticket, _ = wait_page(queue, "list")
            queue.observe_webview(ticket, args.timeout)
            queue.execute(ticket, "home", "leave_list")
            wait_page(queue, "home")
            emit(page="home")
        elif args.mode == "order":
            if snap.page != "order":
                raise AdapterError(ErrorCode.PAGE, "请先停在确认订单页")
            check_order(queue.observe_webview(ticket, args.timeout))
        elif args.mode == "web":
            result = queue.observe_webview(ticket, args.timeout)
            emit(evidence=sorted(e for e in result.evidence
                                 if not e.startswith(("class:", "card:", "anchor:", "course:"))))
        elif args.mode == "roundtrip":
            if snap.page != "home":
                raise AdapterError(ErrorCode.PAGE, "请停在底部选课首页")
            image = adapter.screenshot(snap)
            emit(screenshot_pixels=struct.unpack(">II", image[16:24]))
            queue.execute(ticket, "mine", "mine")
            ticket, mine = wait_page(queue, "mine")
            emit(page=mine.page, my_orders="my_orders" in mine.evidence)
            queue.execute(ticket, "home", "home")
            wait_page(queue, "home")
            if "my_orders" not in mine.evidence:
                raise AdapterError(ErrorCode.ASSERTION, "我的订单证据缺失")
            emit(page="home", roundtrip="passed")
        elif args.mode == "reconnect":
            new, current = queue.reconnect(Owner.SCRIPT)
            try:
                queue.observe_webview(ticket, 1000)
            except AdapterError as exc:
                if exc.code != ErrorCode.STALE:
                    raise
            else:
                raise AdapterError(ErrorCode.ASSERTION, "旧快照未作废")
            emit(session_epoch=new.context.session_epoch, page=current.page, old_ticket="rejected")
    finally:
        adapter.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["inventory", "inspect", "roundtrip", "web", "courses", "h5-roundtrip",
                                         "service", "service-return", "reconnect", "scroll", "order"])
    parser.add_argument("--build")
    parser.add_argument("--device", choices=["iPhone", "iPad"], default="iPhone")
    parser.add_argument("--launch", action="store_true", help="会话首次启动学什么")
    parser.add_argument("--timeout", type=int, default=25000)
    try:
        run(parser.parse_args())
    except AdapterError as exc:
        emit(blocked=str(exc))
        raise SystemExit(2)
