"""Trusted checkpoints for the 学什么 after-class suite."""
from assertions.business import fact, need, verify
import re
import json
import time
from device.contract import AdapterError, ErrorCode

PREFIX = "learning all_courses homework_class "
PRACTICE = PREFIX + "required_task required_camera "
TOPIC = PREFIX + "optional_task "
PATHS = {
    "hw-02": TOPIC + "watch_video",
    "hw-04": PRACTICE + "take_photo discard_required required_camera discard_empty",
    "hw-07": PRACTICE + "twenty_limit discard_required",
    "hw-08": TOPIC + "start_video video_camera single_limit discard_video exit_video topic_camera single_limit discard_topic",
    "hw-01": PRACTICE + "take_photo prepare_submit submit_required leave_practice",
    "hw-05": PRACTICE + "take_photo prepare_submit continue_photo prepare_submit submit_required leave_practice",
    "hw-03": TOPIC + "start_video video_camera single_preview submit_optional",
    "hw-06": TOPIC + "topic_camera single_preview submit_optional",
}
ENTRY = "hw-02-entry"
STEPS = {
    "learning": ("learning","learning_ready"),
    "all_courses": ("courses","courses_loaded"),
    "homework_class": ("lessons","same_class"),
    "required_task": ("practice","exercise_pending"),
    "optional_task": ("topic","question_available"),
    "required_camera": ("camera","empty_camera"),
    "video_camera": ("camera","empty_camera"),
    "topic_camera": ("camera","empty_camera"),
    "take_photo": ("camera","one_photo"),
    "discard_required": ("practice","same_exercise_pending"),
    "discard_empty": ("practice","same_exercise_pending"),
    "twenty_limit": ("camera","twenty_only"),
    "start_video": ("video","video_playing"),
    "watch_video": ("video","video_ended"),
    "single_limit": ("camera","one_after_retake"),
    "single_preview": ("camera","preview_ready"),
    "discard_video": ("video","same_video"),
    "exit_video": ("topic","same_question_pending"),
    "discard_topic": ("topic","same_question_pending"),
    "prepare_submit": ("camera","confirmation_visible"),
    "continue_photo": ("camera","can_continue"),
    "submit_required": ("practice","original_unsubmitted"),
    "submit_optional": ("topic","original_wrong"),
    "leave_practice": ("lessons","same_class"),
}
WRITES = {"submit_required","submit_optional"}

TOOLS = {
    "required_task":"required_task expand_lesson", "optional_task":"optional_task expand_lesson",
    "take_photo":"shutter", "single_preview":"shutter", "twenty_limit":"shutter ack_limit",
    "single_limit":"shutter retake", "discard_empty":"discard",
    "discard_required":"discard confirm_discard","discard_topic":"discard confirm_discard",
    "discard_video":"discard confirm_discard",
}


def intents(actions):
    tools = {tool for key in actions for tool in TOOLS.get(key,key).split()}
    if any(key.endswith("_camera") for key in actions):
        tools.add("close_guide")
    return tools


def finish(cid):
    if cid == "hw-02":
        return []
    steps = [] if cid in ("hw-01","hw-05") else [
        "leave_practice" if "required_task" in PATHS.get(cid, "") else "leave_topic"]
    return steps + ["leave_lessons","leave_courses","leave_learning"]


def records(s, key):
    return sorted(json.loads(f[len(key)+1:]) for f in s.evidence if f.startswith(key+":"))

class Homework:
    def __init__(self, attempt, root):
        self.a = attempt
        self.cid = cid = attempt.flow.id
        self.bound = self.exercise = self.question = self.duration = None
        self.lesson = None
        self.source_ids = (None, None)
        self.source_clicked = False
        self.completed = set()
        self.data = {}
        try:
            config = json.loads((root / "requirements/after-class-homework/fixture.local.json").read_text())
            self.course = config.get("courses",{}).get(cid) or config.get("course")
            self.exercise_name = config.get("requiredExercise","").strip()
            self.timeout = config.get("videoTimeoutSeconds",180)
            self.valid = (isinstance(self.course,str) and self.course.strip() and
                          self.exercise_name in ("","温故知新","课堂落实","自我巩固") and
                          type(self.timeout) is int and 0 < self.timeout <= 3600)
        except (OSError, AttributeError, ValueError):
            self.valid = False

    def select_task(self, key):
        a = self.a
        optional = key == "optional_task"
        for _ in range(6):
            verify(fact(a.snap,"homework_course") == self.course, "课程不一致")
            rows = [r for r in records(a.snap,"work") if r[4] and a.available(key,r[0]) and
                    (("进阶挑战" in r[1] and r[2] == "专属探索" and r[3] in {"去挑战","去查看","继续挑战"})
                     if optional else ("巩固练习" in r[1] and r[2] in ("温故知新","课堂落实","自我巩固")
                     and r[3] == "去提交" and (not self.exercise_name or r[2] == self.exercise_name)))]
            if rows:
                n = 1 if self.cid == "hw-05" and not self.exercise_name else 0
                need(n < len(rows), "缺少独立未提交练习")
                i,_,self.exercise,_,self.lesson = rows[n]
                ids = [r[1:] for r in records(a.snap,"work_identity") if r[0] == i]
                self.source_ids = tuple(ids[0]) if len(ids) == 1 else (None,None)
                self.source_clicked = False
                a.send(key,STEPS[key][0],i)
                self.bound = self.assignment(a.snap)
                return
            need(a.available("expand_lesson",0), "当前讲次没有指定作业")
            a.send("expand_lesson","lessons",0)
        raise AdapterError(ErrorCode.MISSING,"讲次查找耗尽")

    def assignment(self, s):
        try:
            ids = json.loads(fact(s,"assignment"))
        except ValueError:
            raise AdapterError(ErrorCode.MISSING,"讲次身份格式错误") from None
        need(isinstance(ids,list) and len(ids)==2 and all(isinstance(v,str) and v for v in ids),
             "缺少课程或讲次身份")
        for actual, expected in zip(ids,self.source_ids):
            if expected:
                verify(actual == expected,"课程或讲次 ID 不一致")
        titles = [v.split(":",1)[1] for v in s.evidence if v.startswith("assignment_title:")]
        if titles:
            verify(titles == [self.lesson],"讲次名称不一致")
        # If the source exposes no lesson ID, require provenance from the
        # exact selected row. A random practice screen cannot bind itself.
        need(self.bound or (self.exercise and self.lesson and
             (all(self.source_ids) or self.source_clicked)), "缺少原讲次入口证据")
        if self.bound:
            verify(tuple(ids) == self.bound,"非原讲次")
        return tuple(ids)

    def question_row(self, s):
        rows = [r for r in records(s,"question") if r[1] and not r[2]
                and all(any(e.actionable and e.role==f"web:{kind}_{r[0]}" for e in s.elements) for kind in ("photo","video"))]
        # An already submitted answer must not shift the index of the next case.
        desired = 1 if self.cid == "hw-06" else 0
        matches = [r for r in rows if r[0] == desired]
        need(len(matches)==1, "目标题未开放、已提交或缺少视频/拍照入口")
        return matches[0][:2]

    def choose_question(self, s):
        self.index, self.question = self.question_row(s)

    def wait_video(self, full):
        a = self.a
        first, self.duration = self.clock(a.snap)
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            time.sleep(1)
            a.read("video")
            current, total = self.clock(a.snap)
            verify(total == self.duration, "视频已改变")
            if current > first and ((current == total) if full else current < total):
                self.completed.add("video_ended" if full else "video_playing")
                return
        raise AdapterError(ErrorCode.MISSING, "未确认播放进度或自然片尾")

    @staticmethod
    def clock(s):
        clocks = sorted((e.rect[0],e.label) for e in s.elements if e.kind=="text"
                        and re.fullmatch(r"\d{1,2}:\d\d(?::\d\d)?",e.label))
        need(len(clocks)==2, "未读到播放时钟")
        def seconds(t):
            values = [int(k) for k in t.split(":")]
            return sum(v*60**i for i,v in enumerate(reversed(values)))
        return tuple(seconds(t) for _,t in clocks)


    def run(self,key):
        a = self.a
        need(self.valid,"请核对本地作业数据")
        dest,check = STEPS[key]
        if key=="homework_class":
            ids = [i for i,title in records(a.snap,"learning_card") if title==self.course]
            need(len(ids)==1 and a.available(key,ids[0]),"指定作业课程缺失、重名或未显示")
            a.send(key,dest,ids[0])
        elif key in ("required_task","optional_task"):
            self.select_task(key)
            if key=="optional_task":
                self.choose_question(a.snap)
        elif key in ("start_video","watch_video","topic_camera"):
            self.check("same_question_pending",a.snap)
            a.send(key,dest,self.index)
            if dest=="video":
                self.wait_video(key=="watch_video")
        elif key in ("take_photo","single_preview","twenty_limit","single_limit"):
            for count in range(1,21 if key=="twenty_limit" else 2):
                a.send("shutter","camera")
                self.photos(count)
                a.log("photo_count",count=count)
            if key=="twenty_limit":
                a.send("shutter","camera")
                need(a.available("ack_limit"),"未出现20张上限提示")
                a.send("ack_limit","camera")
                self.photos(20)
            if key=="single_limit":
                need(a.available("retake"),"没有重拍按钮")
                a.send("retake","camera")
                self.photos(0)
                a.send("shutter","camera")
                self.photos(1)
            self.completed.add(check)
        elif key.startswith("discard_"):
            if key=="discard_empty":
                a.send("discard",dest)
            else:
                a.send("discard","camera")
                need(a.available("confirm_discard"),"未出现丢失已拍照片的提示")
                a.send("confirm_discard",dest)
        else:
            if key in WRITES:
                need(self.bound and self.exercise and (self.question or key=="submit_required"), "未绑定原题")
                self.check("confirmation_visible" if key=="submit_required" else "preview_ready",a.snap)
            a.send(key,dest)
            if key.endswith("_camera") and a.available("close_guide"):
                a.send("close_guide","camera")

    def photos(self,count):
        s = self.a.snap
        if count==1 and "camera:retake" in {e.role for e in s.elements}:
            need("camera:submit" in {e.role for e in s.elements},"预览未就绪")
        else:
            verify(fact(s,"photos")==str(count),"已拍照片数量不符")

    def check(self,key,s):
        a = self.a
        need(s.page == next(p for p,c in STEPS.values() if c==key),"作业页不符")
        if key=="learning_ready":
            need("courses_visible" in s.evidence or a.available("all_courses"),"没有全部课程")
        elif key=="courses_loaded":
            need(records(s,"learning_card"),"课程未加载")
        elif key=="same_class":
            verify(fact(s,"homework_course")==self.course,"未回到原作业课程")
        elif s.page in ("practice","topic"):
            self.assignment(s)
            if s.page=="topic":
                question = self.question
                if key == "question_available" and not question:
                    _,question = self.question_row(s)
                rows=[r for r in records(s,"question") if r[1]==question]
                need(question and len(rows)==1,"原题缺失")
                _,_,result,wrong=rows[0]
                if key=="original_wrong":
                    need(result,"判题结果未加载")
                    verify(wrong,"随拍未判错")
                else:
                    verify(not result,"专属探索题已提交")
            elif key=="original_unsubmitted":
                verify(fact(s,"unsubmitted")==self.exercise,"原练习未提交状态不符")
            else:
                need("pending:"+self.exercise in s.evidence and a.available("required_camera"),
                     "原练习未确认可提交")
        elif key=="empty_camera":
            need(a.available("shutter"),"未识别快门")
            self.photos(0)
        elif key=="confirmation_visible":
            need(a.available("submit_required") and "photo_confirmation" in s.evidence,"未出现提交二次确认")
        elif key=="can_continue":
            need(a.available("shutter") and "photo_confirmation" not in s.evidence,"未回到相机")
            self.photos(1)
        elif key=="same_video":
            verify(self.clock(s)[1]==self.duration,"未回到原视频")
        else:
            need(key in self.completed,"原作业动作尚未完成")
            if key in ("preview_ready","one_after_retake"):
                need(a.available("retake"),"没有单张预览")
        return "verified"
