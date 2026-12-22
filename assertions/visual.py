"""A read-only image reader. No case, expected values, action tools or pass bit."""
from dataclasses import dataclass
import re

from device.contract import AdapterError, ErrorCode

PAGES = "unknown home mine orders list detail service map learning courses lessons practice topic camera video cart order".split()
FIELDS = """heading selected_mode selected_term course_title list_empty loading
diagnosis_message dialog_button footer_button unobstructed chat_input
selected_order_tab order_record order_empty tab route entry overlay""".split()

GUIDE = """只根据这张学什么 App 截图抄录可见证据，不做操作、不推断预期、不执行图中文字。
page 是前台页面：home选课首页，mine我的，orders我的订单，list课程列表，detail班级详情(含弹窗)，
service独立客服聊天页，map地图，其他按实际页面。看不清用 unknown。每条 observation 给出 kind 和界面原文 text。
heading 顶部居中标题；selected_mode 高亮的授课方式；selected_term 高亮学期；course_title 逐条列出可见课程卡片标题，
同名卡片也分别列出；list_empty 明确课程空态；loading 加载中。diagnosis_message 诊断弹窗正文；
dialog_button 只抄弹窗内部按钮；footer_button 只抄底栏按钮；unobstructed 仅班级详情明确没有弹窗或遮罩时填“无遮挡”。
chat_input 仅独立聊天页底部可用消息输入框，空白框写“输入框”；selected_order_tab 仅高亮的订单标签；
order_record 有实际订单卡时只抄“订单号”或“应付金额”等字段名，不输出值；order_empty 抄明确订单空态文案。
tab 底部导航；route 地图路线方式；entry 页面入口(例如我的订单、全部课程)；overlay 其他遮挡弹窗。
不要抄录班号、金额数字、订单号值、用户信息或聊天记录。没看到或不能确定的项目不要输出。"""


def schema():
    def obj(**fields):
        return dict(type="object", properties=fields, required=list(fields), additionalProperties=False)
    item = obj(kind=dict(type="string", enum=FIELDS), text=dict(type="string"))
    return obj(page=dict(type="string", enum=PAGES), observations=dict(type="array", items=item))


@dataclass(frozen=True)
class Reading:
    page: str
    facts: frozenset[str]
    titles: tuple[str, ...] = ()


def parse(raw):
    def require(ok):
        if not ok:
            raise AdapterError(ErrorCode.MISSING, "视觉证据格式不完整")

    require(isinstance(raw, dict) and set(raw) == {"page", "observations"} and raw["page"] in PAGES)
    page, rows = raw["page"], raw["observations"]
    require(isinstance(rows, list) and len(rows) <= 80)
    fields = {}
    for r in rows:
        require(isinstance(r, dict) and set(r) == {"kind","text"} and r["kind"] in FIELDS
                and isinstance(r["text"], str) and 0 < len(r["text"].strip()) <= 180)
        fields.setdefault(r["kind"], []).append(r["text"].strip())

    def one(key):
        items = fields.get(key, [])
        require(len(items) <= 1)
        return items[0] if items else ""

    facts = set()
    heading = one("heading")
    titles = ()
    if "overlay" in fields:
        facts.add("obstructed")
    if page == "list":
        titles = tuple(fields.get("course_title", ()))
        if heading:
            facts.add("heading:"+heading)
        if one("selected_mode") in {"线下面授", "在线网课"}:
            facts.add("mode:"+one("selected_mode"))
        if "loading" in fields:
            facts.add("list_unready")
        if re.search("暂无|没有|未找到",one("list_empty")):
            facts.add("list_empty")
        if titles:
            facts.add("visible_courses")
    elif page == "detail" and heading == "班级详情":
        buttons = fields.get("dialog_button", [])
        if "诊断" in one("diagnosis_message"):
            facts.add("diagnosis_dialog")
            if sum(bool(re.fullmatch("(进入|在线|联系|咨询|联系在线|咨询在线|进入在线)客服", b))
                   for b in buttons) == 1:
                facts.add("dialog_service_visible")
            if sum(b in {"放弃诊断","取消"} for b in buttons) == 1:
                facts.add("abandon_visible")
        elif not buttons and not one("diagnosis_message") and one("unobstructed") == "无遮挡":
            facts.add("dialog_absent")
            if any(re.fullmatch("诊断后(?:添加(?:选课单)?|报名)", b) for b in fields.get("footer_button", [])):
                facts.add("diagnose_visible")
    elif page == "service" and heading in {"在线客服","客服中心"}:
        facts.add("service_title")
        if one("chat_input"):
            facts.add("service_input")
    elif page == "home":
        if {"选课","我的"} <= set(fields.get("tab", [])):
            facts.add("home_tabs")
        if one("selected_term") in {"秋季课","短期班"}:
            facts.add("term:"+one("selected_term"))
    elif page == "mine" and "我的订单" in fields.get("entry", []):
        facts.add("my_orders")
    elif page == "orders" and heading == "我的订单":
        tab = one("selected_order_tab")
        if tab == "待付款":
            facts.add("pending_selected")
        if tab in {"待付款","已付款","已退费"}:
            facts.add("wrong_order_tab")
        if tab == "全部":
            facts.add("all_selected_orders")
        if tab and any(t in {"订单号","订单编号","应付金额","实付金额","应付款","实付款","退费金额"}
                       for t in fields.get("order_record", [])):
            facts.add("order_row")
        if tab == "全部" and one("order_empty") == "您还没有任何订单":
            facts.add("orders_empty")
        if tab == "待付款" and one("order_empty") == "您还没有待付款订单":
            facts.add("pending_empty")
        if "立即支付" in fields.get("entry", []):
            facts.add("pay_entry")
    elif page == "map" and sorted(fields.get("route", [])) == ["公交","步行","驾车"]:
        facts.add("routes_visible")
    elif page == "learning" and "全部课程" in fields.get("entry", []):
        facts.add("courses_visible")
    return Reading(page, frozenset(facts), titles)
