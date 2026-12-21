"""Turn this observation into short-lived choices. No device handles leave the host."""
from collections import Counter
from dataclasses import dataclass
import re

from device.contract import Binding, Capability, Element, WriteGrant
from .privacy import label
from .traces import digest


EFFECTS = {
    "cancel_order": r"取消订单|撤销订单",
    "pay": r"支付|付款|扣款",
    "checkout": r"结算",
    "order": r"下单|提交订单|确认订单|购买",
    "add_to_cart": r"加入选课单|添加选课单|加入购物车|加购",
    "submit_diagnosis": r"提交诊断|开始诊断",
    "send_message": r"发送|发消息",
    "write": r"提交|删除|保存|清空|确认|领取|报名|退款|退费|绑定|退出登录|同意|兑换",
}
NAV = re.compile(r"返回|上一页|关闭|知道了|稍后再说|暂不查看|取消|我的订单|详情|查看更多|"
                 r"选课|我的|客服|在线客服|联系(?:在线)?客服|进入客服|全部|展开|收起")
BLOCK = re.compile(r"重启(?:应用|app)|重新启动|输入(?:密码|验证码)|获取验证码|生物识别|人脸验证", re.I)


@dataclass(frozen=True)
class Choice:
    element: Element
    binding: Binding
    selector: str
    intent: str
    effect: str
    primary: bool
    rank: int

    def describe(self, private):
        e = self.element
        return dict(label=label(e, private), kind=e.kind or e.role, source=e.source,
                    region=e.region, rect=e.rect, selected=e.selected, effect=self.effect,
                    hint=self.intent if self.intent != "tap" else None, matches_step=self.primary)


def effect_of(e, known):
    if known or e.role in {"notice:close", "web:notice_close", "web:dialog_consult", "web:back",
                           "visual:back", "web:scroll", "web:diagnose", "web:dialog_service"}:
        return "navigate"
    text = re.sub(r"\s+", "", e.label)
    for effect, pattern in EFFECTS.items():
        if re.search(pattern, text):
            return effect
    if NAV.fullmatch(text) or e.kind == "tab":
        return "navigate"
    # An unfamiliar action can change state: offer it, but never blindly replay it.
    return "possible_write"


def choices(a):
    s = a.snap
    if (s.foreground != s.context.app_id or s.page == "alert" or "login_required" in s.evidence):
        return {}
    live = [e for e in s.elements if e.actionable and e.snapshot_id == s.snapshot_id]
    roles = Counter(e.role for e in live)
    hints = {b.role.replace("{index}", str(a.index)): (name, b)
             for name, b in a.bindings.items() if b.page == s.page and not b.write}
    # A lost transition may have dismissed its prerequisite (e.g. the diagnosis dialog).
    previous = next((node.get("require") for node in a.flow.nodes if node["id"] == a.node), None)
    prerequisite = next((node["action"] for node in a.flow.nodes if node["id"] == previous), None)
    # Qualified DOM anchors and their generic DOM/AX twins represent one target.
    def priority(e):
        return (e.role not in hints, e.source != "dom", e.role == "web:control")
    seen, options = set(), []
    for e in sorted(live, key=priority):
        if e.rect:
            x, y, w, h = e.rect
            center = (round(x+w/2), round(y+h/2))
            if (min(w, h) <= 0 or not 0 <= center[0] < s.viewport[0]
                    or not 0 <= center[1] < s.viewport[1] or center in seen):
                continue
            seen.add(center)
        name, known = hints.get(e.role, ("tap", None)) if roles[e.role] == 1 else ("tap", None)
        if (s.page == "service" and a.intent == "enter_customer_service"
                and e.role in {"visual:back", "web:back", "返回", "上一页"}
                and "service_input" not in s.evidence):
            # Leaving a still-loading service page would lose the required evidence.
            continue
        if BLOCK.search(e.label) or e.kind in {"password", "keyboard"}:
            continue
        effect = effect_of(e, known)
        if a.flow.id.startswith("hw-") and (effect != "navigate" or s.page == "camera"):
            continue
        if any(b.write for b in a.bindings.values()) and effect != "navigate":
            continue
        if effect in a.flow.document["forbid"]:
            continue
        if e.role == "web:dialog_consult":
            name = "consult_from_dialog"
        primary = name == a.intent or (a.intent == "enter_customer_service" and
                                        e.role in {"web:dialog_service", "web:dialog_consult"})
        if e.role in {"notice:close", "web:notice_close"}:
            name = "dismiss_notice"
        if known:
            action, parent, direction = known.action, known.expected_parent, known.direction
        elif e.role == "web:back":
            action, parent, direction = Capability.BACK, {"detail": "list", "list": "home",
                                                          "service": "detail"}.get(s.page), None
        elif e.role in {"web:scroll", "short:scroll"}:
            action, parent, direction = Capability.SCROLL, None, "down"
        elif e.role == "visual:back":
            action, parent, direction = Capability.BACK, "detail", None
        else:
            action, parent, direction = Capability.TAP, None, None
        if action == Capability.BACK and not parent:
            continue
        key = digest([s.page, e.source, e.role, e.kind, e.region, e.label, e.selected,
                      [round(v) for v in e.rect], effect])
        grant = None
        if effect != "navigate":
            # A payment confirmation is a separate step from choosing the
            # channel or opening checkout. Never key a write by screen position.
            stage = None
            if effect == "pay":
                stage = ("confirm" if re.search("确认|确定", e.label) else
                         "channel" if re.fullmatch("微信支付|支付宝|银联支付", e.label) else "start")
            elif effect in {"possible_write", "write"}:
                stage = e.label or e.role
            obj = digest([a.original, effect, stage])
            grant = WriteGrant(obj, 1, 1)
        b = Binding(s.context.platform, s.context.app_id, "live", s.page, e.role, action,
                    parent, direction, grant)
        rank = (100*primary + 50*(name == "dismiss_notice") + 20*(e.region == "dialog")
                + 15*(name == prerequisite and effect == "navigate")
                + 5*bool(known) + 2*(e.kind in {"button", "tab", "a"}) - 10*bool(grant))
        if a.intent == "short_all" and s.page == "home":
            if re.fullmatch(r"(查看)?全部(课程|短期班)?|查看更多短期班", e.label):
                rank += 65
            if e.role == "short:scroll":
                rank += 40
            if "诊断" in e.label:
                rank -= 80
        options.append(Choice(e, b, key, name, effect, primary, rank))
    counts = Counter(t.selector for t in options)
    return {"e" + str(i): t for i, t in enumerate(sorted(options, key=lambda t: -t.rank))
            if counts[t.selector] == 1}
