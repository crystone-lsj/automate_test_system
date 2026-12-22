"""Regression checks using the repository's 学什么 journeys and business facts."""
from dataclasses import replace
import time
import unittest
from unittest.mock import patch

from assertions.business import check, identity
from assertions.evidence import combine
from assertions.precision import amount
from assertions.state import Before, cancelled, new_order
from assertions.visual import parse
from device.contract import AdapterError, ErrorCode
from device.queue import Checkpoint, Owner
from platforms.ios.bindings import POLICY
from runner.engine import Attempt
from runner.recovery import Session
from runner.schema import load
from tests.runner.test_runner import Journey, ROOT


def read(page, **fields):
    return dict(page=page, observations=[dict(kind=k,text=v) for k,v in fields.items()])


class VerifierTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.flow = load(ROOT,"ios",{"ios":POLICY})["science-diagnosis-service"]

    def setUp(self):
        self.events = []
        self.d = Journey()
        self.a = a = Attempt(self.flow,self.d,self.d.context,"run",None,lambda *_,**kw:None,
                             session=Session(planner=self))
        a.observe()
        a.begin_node(self.flow.nodes[0])
        a.sent = True
        a.checkpoint = Checkpoint("list","detail",True,a.ready)
        a.queue.takeover(a.checkpoint,ErrorCode.TIMEOUT)
        self.d.page = "list"

    def extract(self, context, timeout):
        self.assertEqual(set(context),{"image","image_size","masked"})
        self.events.append("vision")
        return self.reading,7

    def observe(self, reading):
        self.reading = reading
        a = self.a
        a.refresh_agent()
        original = self.d.observe_webview

        def web(*args):
            self.events.append("dom")
            return original(*args)

        with patch.object(self.d,"observe_webview",side_effect=web), \
             patch("runner.recovery.frame",return_value=(b"device frame",(1170,2532))), \
             patch("runner.recovery.pixels",return_value=b"1"):
            a.session.observe_goal(a,None,time.monotonic()+5)
        return a.assess(a.snap)["status"]

    def test_visual_only_list_then_late_result_rejected(self):
        old, raw = self.a.queue.observe(Owner.AGENT)
        result = self.observe(read("list",heading="一年级美育",selected_mode="线下面授",course_title="寒假C+"))
        self.assertEqual((self.events,result),(["vision"],"PASS"))
        with self.assertRaises(AdapterError):
            self.a.queue.annotate(old,raw,raw)
        self.assertEqual(self.a.queue.resume_if_ready(self.a.ticket),"detail")

    def test_missing_mode_reads_dom_only_after_image(self):
        result = self.observe(read("list",heading="一年级美育",course_title="寒假C+"))
        self.assertEqual((self.events,result),(["vision","dom"],"PASS"))

    def test_conflicting_pages_cannot_resume(self):
        self.assertEqual(self.observe(read("service",heading="在线客服",chat_input="输入框")),"CONFLICT")
        self.assertIsNone(self.a.queue.resume_if_ready(self.a.ticket))

    def test_visual_cannot_authorize_another_class_or_inject_fields(self):
        with self.assertRaises(AdapterError):
            parse(read("detail",**{"class":"BJ27H001096"}))
        a = self.a
        a.original = ("【线下】三年级寒假C+","B")
        a.begin_node(self.flow.nodes[-1])
        a.sent = True
        self.d.page = "detail"
        self.assertEqual(self.observe(read("detail",heading="班级详情",unobstructed="无遮挡")),"FAIL")
        self.assertEqual(self.events,["vision","dom"])
        self.assertIsNone(a.queue.resume_if_ready(a.ticket))

    def test_chat_requires_input_and_dialog_origin(self):
        a = self.a
        a.begin_node(self.flow.nodes[3])
        a.sent = True
        self.d.page = "service"
        self.assertEqual(self.observe(read("service",heading="在线客服",chat_input="输入框")),"INSUFFICIENT")
        title = replace(a.snap,evidence=frozenset({"service_title"}))
        with self.assertRaises(AdapterError):
            check("service_ready",title,None,None)

    def test_no_toast_or_old_snapshot_can_certify_addition(self):
        self.d.page = "detail"
        s = self.d.observe_webview(self.d.observe(),100)
        proof = Before(s.snapshot_id,s.context,"add_course",identity(s),1)
        with self.assertRaises(AdapterError):
            proof.after(replace(s,evidence=s.evidence | {"added","badge:2"}))
        for extra in ({"success","badge:2"},{"added","badge:1"}):
            with self.assertRaises(AdapterError):
                proof.after(replace(s,snapshot_id="later",evidence=s.evidence | extra))
        proof.after(replace(s,snapshot_id="later",evidence=s.evidence | {"added","badge:2"}))

    def test_exact_amount_and_change_of_order_set(self):
        self.assertEqual(amount("￥ 2,100.01"),210001)
        for invalid in ("21,00.01","2100.011","2 100","-1","0","1￥2"):
            with self.assertRaises(AdapterError):
                amount(invalid)
        title = "【线下】一年级寒假C+"
        rows = {key:[i,key,210001,[title]] for i,key in enumerate(("A","B"))}
        self.assertEqual(new_order({"A":rows["A"]},rows,210001,title),"B")
        with self.assertRaises(AdapterError):
            new_order({},rows,210001,title)
        with self.assertRaises(AdapterError):
            new_order({"A":rows["A"]},rows,210000,title)
        with self.assertRaises(AdapterError):
            cancelled(rows,{},"B")
        cancelled(rows,{"A":rows["A"]},"B")
