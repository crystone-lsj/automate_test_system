"""Join only observations from the same device snapshot. The model cannot create controls."""
from dataclasses import replace
import json

from device.contract import AdapterError, ErrorCode


def conflict(facts):
    for key in ("heading:", "mode:", "term:", "class:", "total:", "quote:", "active_method:"):
        if sum(v.startswith(key) for v in facts) > 1:
            return key[:-1]
    for a,b in (("dialog_absent","diagnosis_dialog"),("order_row","orders_empty"),
                ("order_row","pending_empty"),("wrong_order_tab","all_selected_orders"),
                ("list_empty","visible_courses"),("pending_empty","pay_entry"),
                ("list_unready","visible_courses")):
        if {a,b} <= facts:
            return a
    if "list_empty" in facts and any(v.startswith("card:") for v in facts):
        return "list_empty"


def combine(snap, reading):
    if reading is None or reading.page == "unknown":
        return snap
    if snap.page not in ("unknown",reading.page):
        return replace(snap,evidence=snap.evidence | {"conflict:page"})
    facts = snap.evidence | reading.facts
    key = conflict(facts)
    if key:
        facts |= {"conflict:"+key}
    return replace(snap,page=reading.page,evidence=facts)


def cards(snap):
    from .precision import fact, need
    try:
        rows = [json.loads(e[5:]) for e in snap.evidence if e.startswith("card:")]
        count = int(fact(snap, "cards"))
    except ValueError:
        raise AdapterError(ErrorCode.MISSING, "列表证据格式无效") from None
    need(all(isinstance(r, list) and len(r) == 4 and type(r[0]) is int
             and isinstance(r[1], str) and (r[2] is None or isinstance(r[2], str))
             and type(r[3]) is int for r in rows), "课程卡片证据格式无效")
    need(len(rows) == count and len({r[0] for r in rows}) == len(rows),
         "无法唯一识别课程")
    return sorted(rows)


def list_loaded(snap):
    data = snap.evidence
    return (snap.page == "list" and "list_unready" not in data and not conflict(data)
            and ("list_empty" in data or "visible_courses" in data or
                 any(f.startswith("card:") for f in data)))
