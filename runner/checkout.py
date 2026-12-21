"""Case-level policies for the two enrollment suites."""
import json
import re
import time
from assertions.business import check, fact, identity, match_card, need, verify
from device.contract import AdapterError, ErrorCode

SCIENCE = "autumn autumn_science mode_offline first_course "
CART = "ensure_added detail_cart "
PENDING = "open_profile open_all_orders select_pending "
PATHS = {
    "h5-home-cart": "home_cart empty_cart choose_cart return_cart exit_home_cart",
    "h5-my-cart": "open_profile my_cart empty_cart choose_cart return_cart exit_my_cart select_home",
    "h5-pending": PENDING+"empty_pending choose_pending return_pending leave_orders select_home",
    "science-cart-detail": SCIENCE+CART+"cart_detail return_to_cart",
    "science-replace": SCIENCE+CART+"return_science alternate_class replace_course verify_replacement",
}
MAIN = {
    "pending-empty-to-checkout": "choose_pending from_list",
    "cart-from-home": "home_cart prepare_cart",
    "empty-cart-to-checkout": "open_profile my_cart prepare_cart",
    "home-course-sample": "sample_list from_list",
    "short-course-list-from-home": "short_term short_all from_list",
    "short-course-detail-from-home": "short_term direct_short",
}
BRANCH = ("science-offline","science-online","science-coupon","science-address")
PAYMENT = set(MAIN) | set(BRANCH)
for cid, entry in MAIN.items():
    before = "require_empty " if cid=="pending-empty-to-checkout" else "snapshot_home "
    PATHS[cid] = PENDING + before + entry + " select_course checkout review_order handoff verify_pending"
for cid in BRANCH:
    mode = "mode_online" if cid in ("science-online","science-address") else "mode_offline"
    options = {"science-coupon":"coupon ","science-address":"address "}.get(cid,"")
    PATHS[cid] = (PENDING + "snapshot_home autumn autumn_science " + mode + " first_course " +
                  CART + "select_course checkout " + options + "review_order handoff verify_pending cancel_new")

STEPS = {
    "home_cart": ("cart","cart_loaded"), "my_cart": ("cart","cart_loaded"),
    "empty_cart": ("cart","cart_empty"), "choose_cart": ("list","choice_list"),
    "return_cart": ("cart","cart_empty"), "exit_home_cart": ("home","home_ready"),
    "exit_my_cart": ("mine","signed_in"), "empty_pending": ("orders","pending_empty"),
    "choose_pending": ("list","choice_list"), "return_pending": ("orders","pending_empty"),
    "ensure_added": ("detail","original_added"), "detail_cart": ("cart","original_in_cart"),
    "cart_detail": ("detail","same_course_and_class_as_original"),
    "return_to_cart": ("cart","original_in_cart"), "return_science": ("list","same_mode_and_first"),
    "alternate_class": ("detail","different_class"), "replace_course": ("detail","replacement_added"),
    "verify_replacement": ("cart","only_replacement"),
    "snapshot_home": ("home","home_ready"), "require_empty": ("orders","pending_empty"),
    "sample_list": ("list","choice_list"), "from_list": ("cart","original_in_cart"),
    "prepare_cart": ("cart","original_in_cart"), "direct_short": ("cart","original_in_cart"),
    "select_course": ("cart","only_target_selected"), "checkout": ("order","matching_quote"),
    "coupon": ("order","coupon_returned"), "address": ("order","new_default"),
    "review_order": ("order","channel_ready"), "handoff": ("order","manual_return"),
    "verify_pending": ("orders","new_order_verified"), "cancel_new": ("orders","new_order_removed"),
}

WRITES = {"confirm_clear","confirm_cancel","add_course","add_alternate","replace","pay",
          "save_address","remove_original"}
LOAD = "course_card next_cards leave_detail request_diagnosis abandon_diagnosis add_course detail_cart"
TOOLS = {
    "empty_cart":"manage select_all delete_cart confirm_clear",
    "empty_pending":"cancel_pending confirm_cancel",
    "ensure_added":"add_course", "first_course":"course_card leave_detail",
    "return_science":"exit_detail_cart leave_detail",
    "alternate_class":"course_card", "replace_course":"add_alternate replace",
    "verify_replacement":"detail_cart", "snapshot_home":"leave_orders select_home",
    "require_empty":"", "short_all":"scroll_short short_all",
    "sample_list":"open_science_icon autumn autumn_first",
    "from_list":LOAD, "prepare_cart":"choose_cart cart_detail return_to_cart "+LOAD,
    "direct_short":"short_card add_course detail_cart",
    "select_course":"toggle_course",
    "review_order":"choose_method", "handoff":"pay", "coupon":"coupon_list return_coupon",
    "address":"addresses new_address save_address remove_original choose_address",
    "verify_pending":"back_order exit_detail_cart leave_detail leave_list exit_home_cart exit_my_cart return_pending return_cart select_home leave_orders "+PENDING,
    "cancel_new":"cancel_pending confirm_cancel",
}


def finish(cid):
    if cid in ("science-cart-detail","science-replace"):
        return ["exit_detail_cart","leave_detail","leave_list"]
    if cid in PAYMENT:
        return ["leave_orders","select_home"]
    return []


def intents(actions):
    return {tool for key in actions for tool in TOOLS.get(key,key).split()}


from decimal import Decimal
from hashlib import sha256


def amount(value):
    text = re.sub(r"[¥￥,\s]", "", value)
    need(re.fullmatch(r"[0-9]+(?:\.[0-9]{1,2})?",text),"金额不可识别")
    result = int(Decimal(text)*100)
    need(result > 0,"零元不发起结算")
    return result


def matches(row, target):
    _,title,subject,semester = row
    full,_,short,_ = target
    normalize = lambda s: re.sub(r"\s+","",s).replace("【面授】","【线下】").replace("【线上】","【在线】")
    full,title,short = map(normalize,(full,title,short))
    period = r"秋季|春季|寒假|暑假|暑期"
    term, shown = re.search(period,full), re.search(period,semester)
    if term and shown and term[0] != shown[0]:
        return False
    return title in {full,short} or bool(term and shown and title==re.sub(period,"",full,count=1))


def records(s,key):
    return sorted(json.loads(f[len(key)+1:]) for f in s.evidence if f.startswith(key+":"))


def pending(s):
    if "pending_empty" in s.evidence:
        need("order_row" not in s.evidence and "pay_entry" not in s.evidence,"待付款空态与记录冲突")
        return {}
    rows = records(s,"unpaid")
    need("pending_selected" in s.evidence and rows and
         len({r[1] for r in rows})==len(rows) and len(rows)==sum(e.label=="立即支付" for e in s.elements),
         "未获得完整可归属的待付款订单卡片")
    return {row[1]:row for row in rows}


class Checkout:
    def __init__(self, attempt, root):
        self.a = attempt
        self.cid = attempt.flow.id
        self.old = self.quote = self.base = self.receipt = self.new = None
        self.stack = []
        self.coupon_done = self.address_done = self.returned = False
        self.config = {}
        if self.cid in PAYMENT:
            try:
                config = json.loads((root/"requirements/parent-payment/checkout-fixture.local.json").read_text())
                if isinstance(config,dict):
                    self.config = config
            except (OSError,ValueError):
                pass

    def row(self,s):
        a = self.a
        rows = [r for r in records(s,"block") if matches(r,a.original)]
        verify(len(rows)==1, "选课单未找到唯一目标班级")
        if self.cid.startswith("science-"):
            verify(not rows[0][2] or rows[0][2]=="科学思维","科目不符")
        return rows[0]

    def empty_cart(self):
        a = self.a
        if "cart_empty" in a.snap.evidence:
            return
        rows = records(a.snap,"block")
        need(rows and self.cid in ("h5-home-cart","h5-my-cart"),"非清车专项或数量未知")
        a.send("manage","cart")
        if "all_selected" not in a.snap.evidence:
            a.send("select_all","cart")
        verify("all_selected" in a.snap.evidence and records(a.snap,"block")==rows,"全选后课程变化")
        a.send("delete_cart","cart")
        verify(fact(a.snap,"delete_message").replace("？","?")==f"确认删除{len(rows)}个课程?",
               "清车确认数量不符")
        a.send("confirm_clear","cart")

    def cancel(self, key):
        a = self.a
        current = pending(a.snap)
        need(key in current and (self.cid=="h5-pending" or
             (self.cid in BRANCH and key==self.new and key not in self.base)), "非本次新单")
        a.send("cancel_pending","orders",current[key][0])
        need(a.available("confirm_cancel"),"未出现唯一购课订单确认")
        a.write_object = key
        a.send("confirm_cancel","orders")
        a.write_object = None
        verify(key not in pending(a.snap),"取消后原单仍在")


    def select(self):
        a = self.a
        target = self.row(a.snap)[0]
        choices = records(a.snap,"choice")
        ids = [i for i,n,chosen,enabled in choices if n==target and enabled]
        need(ids and (self.cid in MAIN or len(ids)==1),"不存在可勾选的目标课段或存在多个课段")
        self.chosen = next((r[0] for r in choices if r[0] in ids and r[2]),ids[0])
        for i,n,chosen,enabled in choices:
            if chosen != (i==self.chosen):
                need(enabled and self.row(a.snap)[0]==target,"勾选状态不可调整")
                a.send("toggle_course","cart",i)
                verify([r[2] for r in records(a.snap,"choice") if r[:2]==[i,n]]==[not chosen],"课段选择未生效")
        self.quote = amount(fact(a.snap,"quote"))

    def add(self):
        a = self.a
        verify(identity(a.snap)==a.original[:2],"加购前班级变化")
        if "added" not in a.snap.evidence:
            count = int(fact(a.snap,"badge"))
            need(a.available("add_course"),"未找到可加购入口")
            a.send("add_course","detail")
            verify(int(fact(a.snap,"badge"))==count+1,"加购角标没有增加一")
        self.check("original_added",a.snap)

    def from_list(self):
        a = self.a
        mode = fact(a.snap,"mode")
        requested = self.config.get("entries",{}).get(self.cid,{}).get("course")
        visited=set()
        for _ in range(8):
            for rank,name,code,pos in sorted(a.candidates(),key=lambda row:row[3]):
                if pos in visited or pos<0 or not a.available("course_card",rank):
                    continue
                visited.add(pos)
                a.send("course_card","detail",rank)
                title,number=identity(a.snap)
                verify(name in title and (not code or code==number),"候选班级不匹配")
                a.original=(title,number,name,code)
                if a.available("request_diagnosis"):
                    a.send("request_diagnosis","detail")
                    a.send("abandon_diagnosis","detail")
                    verify(identity(a.snap)==a.original[:2] and "dialog_absent" in a.snap.evidence,
                           "放弃诊断后课程变化")
                elif (not requested or title==requested) and (a.available("add_course") or "added" in a.snap.evidence):
                    self.add()
                    a.send("detail_cart","cart")
                    self.stack = ["exit_detail_cart","leave_detail"]+self.stack
                    return
                a.send("leave_detail","list")
                verify(fact(a.snap,"mode")==mode,"列表模式变化")
            if not a.available("next_cards"):
                break
            a.send("next_cards","list")
        raise AdapterError(ErrorCode.MISSING,"已查找的课程均不可加购")

    def cart(self):
        a = self.a
        if "cart_empty" in a.snap.evidence:
            a.send("choose_cart","list")
            self.stack.insert(0,"return_cart")
            self.from_list()
        else:
            rows = records(a.snap,"block")
            need(rows,"选课单没有班级")
            i,title,subject,semester=rows[0]
            a.send("cart_detail","detail",i)
            full,code = identity(a.snap)
            a.original=(full,code,full,code)
            verify(matches(rows[0],a.original),"选课单与详情课程不一致")
            a.send("return_to_cart","cart")


    def order(self,s):
        a = self.a
        rows = records(s,"enrollment")
        need(len(rows)==1,"确认订单不止一门课程")
        title,subject,terms=rows[0]
        verify(all(matches((0,title,subject,t),a.original) for t in terms or [""]),"确认订单班级不符")
        if self.cid in BRANCH:
            verify(subject in ("","科学思维"),"确认订单学科错误")
        cents = amount(fact(s,"total"))
        expected = self.config.get("entries",{}).get(self.cid,{}).get("payableCents")
        verify(cents==self.quote and (expected is None or cents==expected),"报价、应付金额或配置不一致")
        return cents

    def channels(self):
        a = self.a
        enabled = self.config.get("payment",{})
        available = records(a.snap,"channel")
        prefer = "alipay" if self.cid in ("pending-empty-to-checkout","empty-cart-to-checkout",
                                         "short-course-list-from-home","science-online") else "wechat"
        candidates = []
        for key,label in (("alipay","支付宝支付"),("wechat","微信支付")):
            choices = [i for i,name,usable in available if usable and name==label]
            if len(choices)==1 and enabled.get(key,{}).get("enabled") is True:
                candidates.append((key==prefer,key,label,choices[0]))
        need(candidates and "methods_ready" in a.snap.evidence,"未找到获准且可用的支付渠道")
        for _,key,label,i in sorted(candidates):
            if "active_method:"+label not in a.snap.evidence:
                a.send("choose_method","order",i)
            verify(fact(a.snap,"active_method")==label,"切换支付渠道失败")
        self.method = label
        self.seconds = enabled[key].get("timeoutSeconds",180)
        need(type(self.seconds) is int and 30<=self.seconds<=300,"人工返回时限无效")
        self.receipt = self.order(a.snap)

    def run(self,key):
        a = self.a
        cid = self.cid
        if cid in PAYMENT:
            need(self.config and isinstance(self.config.get("payment"),dict),"缺少独立支付配置")
        if key=="select_pending":
            a.send(key,"orders")
            if cid in PAYMENT:
                self.base = pending(a.snap)
                a.log("baseline",count=len(self.base))
        elif key=="snapshot_home":
            a.send("leave_orders","mine")
            a.send("select_home","home")
        elif key=="require_empty":
            need(not self.base,"已有待付款，不能从空态下单")
        elif key=="empty_pending":
            for _ in range(30):
                rows = pending(a.snap)
                if not rows:
                    break
                self.cancel(next(iter(rows)))
        elif key=="empty_cart":
            self.empty_cart()
        elif key=="ensure_added":
            self.add()
        elif key=="cart_detail":
            a.send(key,"detail",self.row(a.snap)[0])
        elif key=="return_science":
            a.send("exit_detail_cart","detail")
            verify(identity(a.snap)==a.original[:2],"返回时原班变化")
            a.send("leave_detail","list")
        elif key=="alternate_class":
            self.old=a.original
            rows = [r for r in a.candidates() if r[1]!=self.old[2] and a.available("course_card",r[0])]
            need(rows,"未找到同类型的新班级")
            i,name,code,_=rows[0]
            a.send("course_card","detail",i)
            a.original=(*match_card(a.snap,a.grade,"线下面授",name,code),name,code)
        elif key=="replace_course":
            a.send("add_alternate","detail")
            old,new = json.loads(fact(a.snap,"replacement"))
            verify(len(old)==1 and old[0] in self.old[::2] and new in a.original[::2],"更换弹层的新旧班级不符")
            a.send("replace","detail")
        elif key=="verify_replacement":
            a.send("detail_cart","cart")
        elif key=="sample_list":
            if a.available("open_science_icon"):
                a.send("open_science_icon","list")
            else:
                a.send("autumn","home")
                a.send("autumn_first","list")
            self.stack=["leave_list"]
        elif key=="from_list":
            self.stack = ["return_pending","leave_orders","select_home"] if cid=="pending-empty-to-checkout" else ["leave_list"]
            self.from_list()
        elif key=="direct_short":
            a.send("short_card","detail",0)
            title,code=identity(a.snap)
            a.original=(title,code,title,code)
            self.add()
            a.send("detail_cart","cart")
            self.stack=["exit_detail_cart","leave_short"]
        elif key=="prepare_cart":
            self.stack=["exit_home_cart"] if cid=="cart-from-home" else ["exit_my_cart","select_home"]
            self.cart()
        elif key=="select_course":
            self.select()
        elif key=="review_order":
            self.channels()
        elif key=="handoff":
            self.check("channel_ready",a.snap)
            a.log("manual",reason="请在外部渠道不付款返回学什么")
            a.handoff=(self.method,self.seconds)
            a.send("pay","order")
            self.returned=True
        elif key=="verify_pending":
            for intent in ["back_order",*(self.stack or ["exit_detail_cart","leave_detail","leave_list"])]:
                a.send(intent,a.bindings[intent].expected_parent or "home")
            for intent,page in zip(PENDING.split(),("mine","orders","orders")):
                a.send(intent,page)
            rows=pending(a.snap)
            fresh=[k for k,v in rows.items() if k not in self.base and v[2]==self.receipt and a.original[0] in v[3]]
            verify(len(fresh)==1,"未找到唯一新增的同班同金额待付款订单")
            self.new=fresh[0]
        elif key=="cancel_new":
            self.cancel(self.new)
        elif key=="coupon":
            if a.available("coupon_list"):
                a.send("coupon_list","coupons")
                a.send("return_coupon","order")
                self.coupon_done=True
            else:
                a.log("gap",reason="没有可用优惠券入口")
        elif key=="address":
            self.address()
        else:
            a.send(key,a.destination)


    def check(self,key,s):
        a=self.a
        if key not in {v[1] for v in STEPS.values()} or key in {"signed_in","home_ready","same_mode_and_first","same_course_and_class_as_original"}:
            return check(key,s,a.original,a.available_for_check)
        if key=="cart_loaded":
            need("cart_loading" not in s.evidence and (bool(records(s,"block")) != ("cart_empty" in s.evidence)),
                 "选课单证据不完整")
        elif key=="cart_empty":
            need("cart_empty" in s.evidence and not records(s,"block") and a.available("choose_cart"),"未确认选课单空态")
        elif key=="choice_list":
            need("dom:list" in s.evidence and "list_unready" not in s.evidence and
                 (a.candidates() or "list_empty" in s.evidence),"未进入可识别课程列表")
        elif key=="pending_empty":
            need(not pending(s) and a.available("choose_pending"),"未确认待付款空态和去选课入口")
        elif key in ("original_added","replacement_added","different_class"):
            verify(a.original and identity(s)==a.original[:2],"非目标课程")
            if key=="different_class":
                verify(self.old and self.old[1]!=a.original[1],"新旧班号相同")
            else:
                verify("added" in s.evidence,"未确认已添加选课单")
        elif key in ("original_in_cart","only_replacement","only_target_selected"):
            idx=self.row(s)[0]
            if key=="only_replacement":
                verify(not any(matches(r,self.old) for r in records(s,"block")),"原班仍在")
            if key=="only_target_selected":
                verify([r[:2] for r in records(s,"choice") if r[2]]==[[self.chosen,idx]] and a.available("checkout"),
                       "未仅选目标课段")
        elif key in ("matching_quote","channel_ready","manual_return","new_default","coupon_returned"):
            self.order(s)
            if key=="coupon_returned":
                if "coupon_present" not in s.evidence:
                    return "absent"
                need(self.coupon_done,"优惠券入口不可用")
            if key=="new_default":
                need(self.address_done,"默认地址未核实")
            if key=="channel_ready":
                need("agreed" in s.evidence and a.available("pay") and fact(s,"active_method")==self.method,
                     "渠道、协议或支付按钮未就绪")
                if self.cid in ("science-online","science-address"):
                    need("has_address" in s.evidence,"未确认收货地址")
            if key=="manual_return":
                need(self.returned,"未观察到不付款返回")
        elif key=="new_order_verified":
            verify(self.new and self.new in pending(s) and self.new not in self.base,"未核实新增订单")
        elif key=="new_order_removed":
            verify(self.new and self.new not in pending(s),"新单未取消")
        else:
            raise AdapterError(ErrorCode.DENIED,"未注册的缴费断言")
        return "verified"
