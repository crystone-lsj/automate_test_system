"""Pure verdicts: no model, driver or side effects inside the queue's original check."""
from dataclasses import replace

from device.contract import AdapterError, ErrorCode
from .business import check
from .evidence import conflict, list_loaded
from .precision import fact, need, verify

STATUS = {"satisfied":"PASS", "missing":"INSUFFICIENT", "off_path":"OFF_PATH",
          "conflict":"CONFLICT", "mismatch":"FAIL", "obstructed":"BLOCKED", "blocked":"BLOCKED"}

# Only assertions whose entire predicate can be expressed in visible facts.
VISIBLE = frozenset("""signed_in home_ready autumn_selected short_selected science_list short_list
term_list autumn_list online_active offline_active routes_visible orders_or_empty
pending_records_or_empty art_course_list service_ready choice_list learning_ready""".split())


def verdict(state, **details):
    return dict(state=state, status=STATUS[state], **details)


def guard(snap):
    key = next((v[9:] for v in snap.evidence if v.startswith("conflict:")), None) or conflict(snap.evidence)
    if key:
        return verdict("conflict", reason="同屏证据冲突："+key)
    if (snap.page == "alert" or {"login_required","obstructed"} & snap.evidence or
            any(e.role in ("notice:close","web:notice_close") for e in snap.elements)):
        return verdict("obstructed", reason="页面被遮挡或需要登录")


def visual_check(attempt, snap, reading):
    if reading is None or reading.page == "unknown":
        return verdict("missing")
    if reading.page != attempt.destination:
        return verdict("off_path")
    if not (attempt.sent or attempt.probing) or not attempt.checks:
        return verdict("missing")
    if attempt.intent == "enter_customer_service" and not attempt.service_via_dialog:
        return verdict("missing")
    view = replace(snap,page=reading.page,evidence=reading.facts,elements=())
    issue = guard(view)
    if issue:
        return issue
    for name in attempt.checks:
        if name not in VISIBLE:
            return verdict("missing", check=name)
        try:
            if name == "choice_list":
                need(list_loaded(view),"列表未就绪")
            elif name == "learning_ready":
                need("courses_visible" in view.evidence,"课程入口未就绪")
            else:
                check(name,view,None,lambda _: False)
        except AdapterError as err:
            return verdict("mismatch" if err.code == ErrorCode.ASSERTION else "missing",check=name)
    return verdict("satisfied")


def search_step(a, snap):
    # Nested steps in a course search cannot be checked with the outer node's goal.
    if a.intent in {"mode_online","mode_offline","next_cards","leave_detail"} and a.destination=="list":
        need(list_loaded(snap), "课程列表未就绪")
        mode = fact(snap,"mode")
        if a.intent.startswith("mode_"):
            verify(mode == ("在线网课" if a.intent == "mode_online" else "线下面授"),"授课模式未切换")
        need("list_empty" in snap.evidence or any(v.startswith("card:") for v in snap.evidence),
             "缺少可复核的课程行")
        return True
    return False
