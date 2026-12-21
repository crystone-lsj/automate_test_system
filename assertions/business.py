import json
import re
import unicodedata

from device.contract import AdapterError, ErrorCode


def need(condition, detail):
    if not condition:
        raise AdapterError(ErrorCode.MISSING, detail)


def verify(condition, detail):
    if not condition:
        raise AdapterError(ErrorCode.ASSERTION, detail)


def fact(snap, key):
    values = [e[len(key)+1:] for e in snap.evidence if e.startswith(key+":")]
    need(len(values) == 1 and values[0], f"缺少唯一证据 {key}")
    return values[0]


def identity(snap):
    need("dom:detail" in snap.evidence, "缺少详情 DOM")
    try:
        value = json.loads(fact(snap, "class"))
    except ValueError:
        raise AdapterError(ErrorCode.MISSING, "班级证据格式无效") from None
    need(isinstance(value, list) and len(value) == 2 and all(isinstance(x, str) and x.strip() for x in value),
         "课程全名或班号缺失")
    return tuple(value)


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
    if name == "signed_in":
        need(snap.page == "mine" and "my_orders" in data and "login_required" not in data,
             "请先完成隐私授权、登录并选择测试学员")
    elif name == "home_ready":
        need(snap.page == "home" and available("open_profile"), "选课首页未就绪")
    elif name == "orders_or_empty":
        verify("wrong_order_tab" not in data, "订单列表未选择全部")
        need(snap.page == "orders" and len({"order_row", "orders_empty"} & data) == 1,
             "未确认订单记录或明确空态")
        return "empty" if "orders_empty" in data else "records"
    elif name == "art_course_list":
        need(snap.page == "list" and "dom:list" in data and "list_unready" not in data
             and fact(snap, "mode") in {"在线网课", "线下面授"}, "美育列表未就绪")
    elif name == "art_course_requires_diagnosis":
        need(available("request_diagnosis") and "dialog_absent" in data, "无可用诊断入口")
        verify(identity(snap) == original, "详情班级不符")
    elif name == "diagnosis_dialog_visible":
        verify(identity(snap) == original, "弹窗班级不符")
        need(available("enter_customer_service") and "dialog_absent" not in data, "诊断弹窗客服入口不可用")
    elif name == "service_ready":
        need(snap.page == "service" and {"service_title", "service_input"} <= data,
             "未确认独立客服标题和输入框")
    elif name == "same_course_and_class_as_original":
        verify(original and identity(snap) == original, "返回后课程全名或班号错误")
    elif name == "diagnosis_dialog_absent":
        verify("dialog_absent" in data, "返回后诊断弹窗未消失")
    else:
        raise AdapterError(ErrorCode.DENIED, "未注册的断言")
    return "verified"
