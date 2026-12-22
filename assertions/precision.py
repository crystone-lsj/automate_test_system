"""Exact business identifiers and money. These values never come from a vision model."""
import json
import re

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
    need(snap.page == "detail" and {"native_class", "dom:detail"} & snap.evidence,
         "缺少原生或 DOM 班级身份")
    try:
        value = json.loads(fact(snap, "class"))
    except ValueError:
        raise AdapterError(ErrorCode.MISSING, "班级证据格式无效") from None
    need(isinstance(value, list) and len(value) == 2 and all(isinstance(x, str) and x.strip() for x in value),
         "课程全名或班号缺失")
    return tuple(value)


def amount(value):
    # Group separators must be real thousands separators. Never guess decimal position.
    match = re.fullmatch(r"\s*[¥￥]?\s*([0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.([0-9]{1,2}))?\s*",
                         value if isinstance(value, str) else "")
    need(match and len(match[1]) < 24, "金额不可识别")
    result = int(match[1].replace(",", ""))*100 + int((match[2] or "").ljust(2, "0"))
    need(result > 0, "零元不发起结算")
    return result
