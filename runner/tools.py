"""Decode a model-created gesture, then check the touched point locally."""
from dataclasses import dataclass, replace
from io import BytesIO
import math
import re

from PIL import Image

from device.contract import AdapterError, Binding, Capability, ErrorCode, Gesture, WriteGrant
from .privacy import label, login_surface, protected
from .traces import digest

READS = {"screenshot", "inspect_native", "inspect_dom", "list_webviews", "get_device_state",
         "get_history", "get_checkpoint", "verify_goal", "wait"}
TOOLS = READS | {"tap", "tap_element", "swipe", "long_press", "double_tap", "input",
                 "back", "hide_keyboard", "stop"}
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
BLOCK = re.compile(r"重启(?:应用|app)|重新启动|输入(?:密码|验证码)|获取验证码|生物识别|人脸验证", re.I)
NAV = re.compile(r"返回|上一页|关闭|知道了|稍后再说|暂不查看|取消|我的订单|详情|查看更多|"
                 r"选课|我的|客服|在线客服|联系(?:在线)?客服|进入客服|全部|展开|收起")
DIALOG = {"web:dialog_consult", "web:dialog_service"}


def require(ok, reason):
    if not ok:
        raise AdapterError(ErrorCode.DENIED, reason)


def validate(request):
    require(isinstance(request, dict) and set(request) <= {"tool","points","duration_ms","ref","text"},
            "工具请求格式错误")
    tool = request.get("tool")
    require(isinstance(tool, str) and tool in TOOLS, "未知工具")
    p, ms = request.get("points", []), request.get("duration_ms", 0)
    text, ref = request.get("text", ""), request.get("ref", "")
    size = 4 if tool == "swipe" else 2 if tool in {"tap","long_press","double_tap","input"} else 0
    require(isinstance(p, list) and len(p) == size and all(type(x) in (int,float) and
            0 <= x < 1000 and math.isfinite(x) for x in p), "请使用相对整屏的千分比坐标")
    if tool == "swipe":
        require(math.dist(p[:2],p[2:]) >= 10, "滑动距离过短")
    require(type(ms) is int and 0 <= ms <= (10000 if tool == "wait" else 3000), "时长无效")
    require(isinstance(ref,str) and (bool(ref) == (tool == "tap_element")) and len(ref) < 100,
            "元素引用无效")
    require(isinstance(text,str) and (bool(text) == (tool == "input")) and
            len(text) <= 500 and (not text or text.isprintable()), "输入内容无效")
    return tool


def anchor(e):
    # Stable across AX ref churn, never store a label in a replay file.
    return digest([e.source,e.role,e.kind,e.label,e.region,e.selected])


def controls(s, private):
    return [dict(ref=str(i), label=label(e, private), kind=e.kind or e.role, source=e.source,
                 rect=e.rect, region=e.region, selected=e.selected, enabled=e.actionable)
            for i,e in enumerate(s.elements)]


def locate(s, key):
    found = [e for e in s.elements if e.actionable and anchor(e) == key]
    if len(found) != 1:
        raise AdapterError(ErrorCode.STALE, "页面目标缺失或不唯一")
    return found[0]


def hits(s, xy):
    if not xy:
        return []
    x, y = xy[:2]
    found = []
    for e in s.elements:
        if not e.rect or not e.actionable or e.role in {"short:scroll","web:scroll"}:
            continue
        l,t,w,h = e.rect
        if l <= x < l+w and t <= y < t+h:
            found.append(e)
    return sorted(found, key=lambda e: (e.rect[2]*e.rect[3], e.source != "dom"))


def pixels(image, p):
    """Pin a tap to its local appearance; allow animation outside this region."""
    with Image.open(BytesIO(image)) as im:
        if len(p) == 2:
            x,y = [round(v*n/1000) for v,n in zip(p, im.size)]
            r = max(20, int(min(im.size)*.035))
            im = im.crop((x-r,y-r,x+r,y+r))
        return im.convert("L").resize((24,24)).tobytes()


def same_pixels(old, new):
    return sum(abs(a-b) for a,b in zip(old,new)) <= 6*len(old)


@dataclass(frozen=True)
class Command:
    binding: Binding
    element: object
    intent: str
    effect: str
    primary: bool
    selector: str | None
    tool: str
    points: tuple
    duration: int
    via_dialog: bool
    source: str

    def record(self):
        return dict(tool=self.tool, points=list(self.points), duration_ms=self.duration,
                    anchor=self.selector, source=self.source)


def resolve(a, request, *, element=None):
    """No target discovery or ranking: inspect only the action the model actually requested."""
    s = a.snap
    tool = validate(request)
    p = tuple(request.get("points", []))
    ms = request.get("duration_ms", 0) or {"swipe":400, "long_press":700}.get(tool,0)
    xy = tuple(v*s.viewport[i%2]/1000 for i,v in enumerate(p))
    touched = [element] if element else hits(s, xy) if tool != "swipe" else []
    binding = a.bindings.get(a.intent)
    role = binding.role.replace("{index}",str(a.index)) if binding else None
    primary = any(e.role == role for e in touched)
    via = any(e.role in DIALOG for e in touched)
    if a.intent == "enter_customer_service":
        primary = via
    if tool == "back" and binding and binding.action == Capability.BACK:
        primary = s.page == binding.page
    if tool == "swipe" and binding and binding.action == Capability.SCROLL:
        primary = s.page == binding.page
    if tool in {"input","double_tap","long_press","hide_keyboard"}:
        primary = False
    target = next((e for e in touched if e.role == role or e.role in DIALOG),
                  touched[0] if touched else None)
    known = target and any(b.page == s.page and b.role.replace("{index}",str(a.index)) == target.role
                           and not b.write for b in a.bindings.values())
    title = re.sub(r"\s+", "", target.label if target else "")
    allow_login_field = (tool == "input" and login_surface(s) and
                         any(e.kind.lower() in {"password", "securetextfield", "textfield", "input"}
                             for e in touched))
    sensitive = any((BLOCK.search(e.label) and not allow_login_field) or e.kind == "keyboard"
                    for e in touched)
    if tool != "input" or not login_surface(s):
        sensitive = sensitive or any(e.kind == "password" for e in touched)
    require(not sensitive, "凭据或系统操作不可执行")
    if tool == "input":
        require(login_surface(s) or not protected(s), "受保护页面只允许登录表单输入")
        require(not BLOCK.search(request["text"]), "不能输入验证码或系统凭据")
        if login_surface(s):
            credentials = getattr(a.session, "credentials", None)
            require(credentials and request["text"] in set(credentials),
                    "登录页只能使用本次运行注入的测试账号或密码")
    nav = (tool in {"swipe","back","hide_keyboard"} or
           (target and (known or via or target.role in {"notice:close","web:notice_close",
            "web:back","visual:back"} or NAV.fullmatch(title) or target.kind=="tab")))
    effect = next((k for k,v in EFFECTS.items() if re.search(v,title)), None)
    if known and primary and not binding.write and effect not in a.flow.document["forbid"]:
        effect = None
    effect = effect or ("navigate" if nav else "possible_write")
    # The model is not given a candidate-action allowlist and ordinary
    # in-app writes are part of exploration. Safety is enforced by the device
    # boundary, foreground check, write ledger and unknown-outcome freeze.
    # Flow-level forbid metadata remains documentation for the deterministic
    # script and is not an Agent action filter.
    grant = None
    if primary and binding and binding.write:
        grant = replace(binding.write, script_only=False, object_key=a.write_object or binding.write.object_key)
        effect = "write"
    elif effect != "navigate":
        # A pure coordinate can be an unnamed control. Never replay an unclassified touch.
        key = digest([a.original, a.node, s.page, effect, title or (target.role if target else p)])
        grant = WriteGrant(key,1,1)
    require(not grant or tool != "double_tap", "不可双击可能写入的目标")
    capability = {"back":Capability.BACK, "swipe":Capability.SCROLL, "input":Capability.INPUT}.get(tool, Capability.TAP)
    if element and element.role in {"web:back","visual:back"}:
        capability = Capability.BACK
    parent = None
    if element and capability == Capability.BACK:
        parent = (binding.expected_parent if primary else None) or {"service":"detail",
                  "detail":"list","list":"home"}.get(s.page, "unknown")
    live = Binding(s.context.platform,s.context.app_id,"live",s.page,
                   element.role if element else tool,capability,parent,write=grant)
    action = element or Gesture(s.snapshot_id,tool,xy,request.get("text",""),ms)
    return Command(live,action,a.intent if primary else tool,effect,primary,
                   anchor(target) if target else None, tool,p,ms,via,target.source if target else "visual")
