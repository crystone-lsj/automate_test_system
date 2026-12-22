import json
import re
import unicodedata

from device.contract import AdapterError, ErrorCode

from .evidence import list_loaded, conflict
from .precision import fact, identity, need, verify


def match_card(snap, grade, mode, name, code):
    def normalize(text):
        text = re.sub(r"[\s\u200b]", "", unicodedata.normalize("NFKC", text))
        text = re.sub(r"^[【\[](面授|线下)[】\]]", "【线下】", text)
        return re.sub(r"^[【\[](在线|线上)[】\]]", "【在线】", text)

    title, number = identity(snap)
    prefix = {"在线网课": "【在线】", "线下面授": "【线下】"}[mode] + grade
    short = normalize(name).removeprefix(prefix)
    verify(short and normalize(title) == prefix + short and (not code or code == number),
           "列表授课方式、年级、课程名称或班号与详情不一致")
    return title, number


def check(name, snap, original, available):
    data = snap.evidence
    need(not conflict(data) and "obstructed" not in data, "页面证据冲突或被遮挡")
    if name == "signed_in":
        need(snap.page == "mine" and "my_orders" in data and "login_required" not in data,
             "请先完成隐私授权、登录并选择测试学员")
    elif name == "home_ready":
        need(snap.page == "home" and ("home_tabs" in data or sum(e.role == "tab:我的" and e.actionable
                                        for e in snap.elements) == 1), "选课首页未就绪")
    elif name in {"autumn_selected", "short_selected"}:
        term = "秋季课" if name == "autumn_selected" else "短期班"
        need(snap.page == "home" and "term:"+term in data, "首页学期未选中")
    elif name in {"science_list", "short_list", "term_list", "autumn_list"}:
        need(list_loaded(snap), "课程列表未加载")
        title = fact(snap, "heading").replace(" ", "")
        expected = {"science_list": "科学思维", "short_list": "短期班", "term_list": "秋季",
                    "autumn_list": "秋季"}.get(name)
        verify(expected in title and (name != "autumn_list" or "科学思维" in title), "课程列表标题不符")
    elif name in {"online_active", "offline_active", "same_mode_and_first"}:
        need(list_loaded(snap), "模式切换后未加载")
        verify(fact(snap, "mode") == ("在线网课" if name == "online_active" else "线下面授"),
               "授课模式与用例不一致")
        if name == "same_mode_and_first":
            cards = [json.loads(e[5:]) for e in data if e.startswith("card:")]
            verify(original and [c[1:3] for c in cards if c[3] == 0] == [list(original[2:])],
                   "返回课程列表后首课已变化")
    elif name == "routes_visible":
        need(snap.page == "map" and ("routes_visible" in data or all(sum(e.label == title and e.kind == "button" for e in snap.elements) == 1
             for title in ("驾车", "步行", "公交"))), "地图没有完整路线入口")
    elif name == "orders_or_empty":
        verify("wrong_order_tab" not in data, "订单列表未选择全部")
        need(snap.page == "orders" and len({"order_row", "orders_empty"} & data) == 1,
             "未确认订单记录或明确空态")
        return "empty" if "orders_empty" in data else "records"
    elif name == "pending_records_or_empty":
        empty = "pending_empty" in data
        records = {"pay_entry", "order_row", "pending_selected"} <= data
        need(snap.page == "orders" and (empty != records) and not (empty and "pay_entry" in data),
             "未确认待付款空态或已选标签、订单和支付入口")
        return "empty" if empty else "records"
    elif name == "art_course_list":
        need(list_loaded(snap)
             and fact(snap, "mode") in {"在线网课", "线下面授"}, "美育列表未就绪")
        if any(f.startswith("heading:") for f in data) or "dom:list" not in data:
            verify("美育" in fact(snap,"heading"), "未进入美育列表")
    elif name == "art_course_requires_diagnosis":
        need(("diagnose_visible" in data or available("request_diagnosis")) and "dialog_absent" in data, "无可用诊断入口")
        verify(identity(snap) == original, "详情班级不符")
    elif name == "abandon_dialog_visible":
        verify(identity(snap) == original, "弹窗班级不符")
        need(("abandon_visible" in data or available("abandon_diagnosis")) and "dialog_absent" not in data, "没有唯一放弃诊断入口")
    elif name == "diagnosis_dialog_visible":
        verify(identity(snap) == original, "弹窗班级不符")
        need(("dialog_service_visible" in data or available("enter_customer_service")) and "dialog_absent" not in data, "诊断弹窗客服入口不可用")
    elif name == "service_ready":
        chat_input = ("service_input" in data or ("dom:service" in data and
                      ("input_visible" in data or any(v.startswith("frame_input:") for v in data))))
        need(snap.page == "service" and "service_title" in data and chat_input,
             "未确认独立客服标题和输入框")
    elif name == "same_course_and_class_as_original":
        verify(original and identity(snap) == original[:2], "返回后课程全名或班号错误")
    elif name == "diagnosis_dialog_absent":
        verify("dialog_absent" in data, "返回后诊断弹窗未消失")
    else:
        raise AdapterError(ErrorCode.DENIED, "未注册的断言")
    return "verified"
