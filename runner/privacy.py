"""One local privacy boundary for the model's image and accessibility labels."""
from io import BytesIO
import re

from PIL import Image

from device.contract import AdapterError, ErrorCode


PROTECTED = {"login", "change_password", "reset_password", "address", "address_list",
             "address_form", "address_edit", "address_management"}
PRIVATE_TITLES = {"登录", "验证码登录", "密码登录", "修改密码", "重置密码", "地址管理",
                  "收货地址", "新建地址", "新增地址", "编辑地址", "编辑收货地址", "新增收货地址"}
PUBLIC_UI = {"返回", "上一页", "关闭", "取消", "确定", "下一步", "保存", "保存地址", "管理", "编辑",
             "完成", "默认地址", "设为默认地址", "所在地区", "选择所在地区", "收货人",
             "收货人名字", "手机号", "手机号码", "详细地址", "获取验证码", "+新建地址"} | PRIVATE_TITLES


def login_surface(snap):
    """Whether the foreground surface is the app's own login form."""
    if snap.page == "login" or "login_required" in snap.evidence:
        return True
    labels = {e.label.strip() for e in snap.elements}
    return {"密码登录", "验证码登录"} <= labels or (
        any(e.kind.lower() in {"password", "securetextfield"} for e in snap.elements)
        and any("登录" in e.label for e in snap.elements)
    )


def protected(snap):
    if snap.page in PROTECTED or {"login_required", "address_view"} & snap.evidence:
        return True
    # Only a navigation title identifies the destination. A settings row or
    # an address card on the order summary does not identify a private page.
    width, height = snap.viewport
    labels = {e.label.strip() for e in snap.elements}
    for e in snap.elements:
        if e.label.strip() not in PRIVATE_TITLES:
            continue
        if e.region == "header" or e.kind == "header":
            return True
        if e.rect and e.kind in {"text", "staticText", "heading"}:
            x, y, w, h = e.rect
            if 0 <= y+h/2 <= min(130, height*.2) and abs(x+w/2-width/2) < width*.15:
                return True
    # Native form markers also work with the keyboard or region picker up.
    return bool({"收货人", "所在地区", "设为默认地址"} <= labels
                or ("默认地址" in labels and labels & {"保存地址", "收货人名字", "详细地址与门牌号"})
                or "+新建地址" in labels
                or ("新增地址" in labels and labels & {"管理", "编辑地址", "暂无地址，快去新建地址吧～"})
                or ("修改密码" in labels and labels & {"获取验证码", "请输入短信验证码"})
                or {"密码登录", "验证码登录"} <= labels)


def clean(text):
    return re.sub(r"(?i)(?:bearer\s+|sk-)[\w.-]+|\d{7,}|[\w.+-]+@[\w.-]+\.\w+",
                  "[已隐藏]", text)


def label(element, private):
    value = element.label.strip()
    if private and (element.kind in {"input", "password"} or value not in PUBLIC_UI):
        return "[已隐藏]"
    if not value:
        return "" if element.kind else element.role
    return value


def frame(snap, data):
    """Validate an ordinary full-size screenshot before encoding it for the planner."""
    if protected(snap):
        raise AdapterError(ErrorCode.DENIED, "受保护页面禁止传图")
    try:
        with Image.open(BytesIO(data)) as im:
            k = snap.scale
            if any(abs(d - k*v) > 1 for d, v in zip(im.size, snap.viewport)):
                raise ValueError()
            image = im.convert("RGB")
        out = BytesIO()
        image.save(out, format="PNG")
        return out.getvalue(), image.size
    except (OSError, ValueError, Image.DecompressionBombError, TypeError, OverflowError):
        raise AdapterError(ErrorCode.MISSING, "截图无效或无法安全处理") from None
