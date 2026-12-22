"""Write evidence is local to one attempt. A receipt or a toast cannot replace an after-state."""
from dataclasses import dataclass

from .precision import fact, identity, need, verify


@dataclass(frozen=True)
class Before:
    snapshot: str
    context: object
    intent: str
    identity: tuple
    value: int | None = None

    def after(self, snap):
        need(snap.context == self.context and self.snapshot != snap.snapshot_id,
             "写入后缺少同会话的新观察")
        if self.intent == "add_course":
            verify(identity(snap) == self.identity,"加购后班级发生变化")
            need("added" in snap.evidence,"没有确认原班级已添加")
            verify(count(snap) == self.value+1,"加购角标没有增加一")
        elif self.intent == "confirm_clear":
            need("cart_empty" in snap.evidence and "cart_loading" not in snap.evidence
                 and not any(v.startswith("block:") for v in snap.evidence),"清车后未确认空态")
        elif self.intent == "replace":
            verify(identity(snap) == self.identity,"替换后的班级不一致")
            need("added" in snap.evidence and not any(v.startswith("replacement:") for v in snap.evidence),
                 "未确认更换生效")
        elif self.intent in {"submit_optional","submit_required"}:
            need(snap.page == ("topic" if self.intent == "submit_optional" else "practice"),
                 "提交后尚未返回原作业页面")


def count(s):
    value = fact(s, "badge")
    need(value.isascii() and value.isdigit() and len(value) <= 6,"角标数量无法核实")
    return int(value)


def capture(a):
    s, key = a.snap, a.intent
    if key in {"add_course","replace"}:
        original = identity(s)
        verify(a.original and original == a.original[:2],"写入前班级不一致")
        need("added" not in s.evidence,"目标已加购")
        if key == "replace":
            need(fact(s,"replacement"), "缺少更换确认")
        return Before(s.snapshot_id,s.context,key,original,count(s) if key=="add_course" else None)
    if key == "confirm_clear":
        rows = tuple(sorted(v for v in s.evidence if v.startswith("block:")))
        need(rows and fact(s,"delete_message").replace("？","?")==f"确认删除{len(rows)}个课程?",
             "未确认清车前课程和数量")
        return Before(s.snapshot_id,s.context,key,rows)
    if key in {"submit_required","submit_optional"}:
        b = a.business
        need(b.bound and b.exercise and (b.question or key=="submit_required"),"缺少提交前作业身份")
        b.check("confirmation_visible" if key=="submit_required" else "preview_ready",s)
        return Before(s.snapshot_id,s.context,key,(*b.bound,b.exercise,b.question))


def new_order(baseline, rows, amount, title):
    need(baseline is not None and type(amount) is int and amount>0 and title,"缺少下单前基线")
    ids = [key for key,row in rows.items() if key not in baseline and row[2] == amount
           and title in row[3]]
    verify(len(ids)==1,"未找到唯一新增的同班同金额待付款订单")
    return ids[0]


def cancelled(before, after, key):
    need(key and key in before, "取消前缺少目标订单")
    verify(key not in after,"取消后原单仍在")
    need(before.keys()-after.keys() == {key},"其他订单也已消失，无法核对本次取消范围")
