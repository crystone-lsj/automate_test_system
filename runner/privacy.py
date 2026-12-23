"""Agent-visible page evidence.

All in-app pages are observable by the Agent. This module does not redact
screenshots, DOM facts, native labels, or business fields. Agent action choice
is also not filtered here; only the device transport still validates the
current session and foreground application.
"""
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
    # Page privacy is intentionally disabled. The Agent receives the same
    # evidence on login, address, settings and ordinary business pages.
    return False


def clean(text):
    # Agent evidence is intentionally complete.  Do not redact account,
    # address, phone, URL or other page text here; the caller is the trusted
    # local test session and the page visibility policy is disabled.
    return str(text)


def label(element, private):
    value = element.label.strip()
    if not value:
        return "" if element.kind else element.role
    return value


def frame(snap, data):
    """Validate an ordinary full-size screenshot before encoding it for the planner."""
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
