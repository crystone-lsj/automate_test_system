"""SCIENCE-DIAGNOSIS-SERVICE on USB iOS: WDA accessibility plus local icon detection."""
import argparse
import asyncio
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import runpy
import time

import yaml

nav = runpy.run_path(str(Path(__file__).with_name("ft-tw-explore.py")))
Phone, APP, ROOT, require, ui, arrow_point, COURSE = (
    nav[k] for k in ("Phone", "APP", "ROOT", "require", "ui", "arrow_point", "COURSE"))
from fusiontest.core.action_model import Action
from fusiontest.core.goal_verifier import VerifierResult
from fusiontest.core.replay import FileTraceStore, trace_key
from fusiontest.core.runner import FusionTestRunner, RunnerConfig
from fusiontest.core.screen_parser import UIElement

CASE = yaml.safe_load(Path(__file__).with_suffix(".yaml").read_text())
GOAL = CASE["goal"]
STEPS = CASE["checkpoints"]
OUT = ROOT / "reports" / "ft-tw-service"
CTA = re.compile(r"诊断后(?:添加(?:选课单)?|报名)")
CODE = re.compile(r"[A-Za-z]{2}\d{2}[A-Za-z]\d{6}")


def identify(items, width, height):
    def matching(*names):
        return [e for e in items if e.label in names]

    def buttons(*names):
        return [e for e in matching(*names) if e.role == "button"]

    def title(*names):
        return [e for e in matching(*names) if e.role in ("text", "header")
                and e.center[1] < height * .13 and abs(e.center[0] - width / 2) < width * .15]

    if title("在线客服", "客服中心"):
        if (not title("班级详情") and len(title("在线客服", "客服中心")) == 1
                and any(e.role == "input" and e.center[1] > height * .65 for e in items)):
            return "客服就绪", {}, None
        return "客服加载中", {}, None

    cancel = buttons("取消", "放弃诊断")
    service = buttons("进入客服", "在线客服")
    message = [e for e in items if "诊断" in e.label and e.role in ("header", "text")]
    if title("班级详情"):
        if cancel or service or message:
            if (len(cancel) == len(service) == 1 and message
                    and abs(cancel[0].y - service[0].y) < 10
                    and any(0 < service[0].y - e.y < height * .25 for e in message)):
                return "诊断弹窗", {e.label: e for e in service + cancel}, None
            return "弹窗过渡", {}, None
        courses = [e.label for e in items if e.role == "header" and e.label.startswith("【")
                   and COURSE.fullmatch(e.label)]
        codes = [e.label for e in items if e.role == "text" and CODE.fullmatch(e.label)]
        cta = [e for e in items if e.role == "button" and CTA.fullmatch(e.label)]
        if len(courses) == len(codes) == len(cta) == 1 and matching("美育"):
            return "班级详情", {cta[0].label: cta[0]}, (courses[0], codes[0])
        return "详情未就绪或班号不唯一", {}, None

    if any(e.role == "tab" and e.selected for e in matching("选课")) and matching("我的"):
        subjects = [e for e in items if e.label in nav["SUBJECTS"] and e.center[1] < height * .5]
        if sum(e.label == "美育" for e in subjects) == 1 and matching("科学思维"):
            return "选课首页", {"学科：" + e.label: e for e in subjects}, None
    rows = [e for e in items if e.role == "header" and COURSE.fullmatch(e.label)]
    if rows and matching("美育") and matching("线下面授") and matching("在线网课"):
        return "课程列表", {f"第{i}门：{e.label}": e for i, e in enumerate(rows, 1)}, None
    return "未识别", {}, None


class Service:
    def __init__(self, phone):
        self.phone = phone
        self.events, self.checks = [], []
        self.original = self.first = self.error = None

    def observe(self):
        p = self.phone
        snap = p.loop.run(p.session.snapshot(timeout=12))
        require(snap.app and snap.app[1] == APP and not snap.tree.keyboard and not snap.tree.alert,
                "前台应用、键盘或系统弹窗异常")
        items = sorted((e for e in snap.tree.items if e.enabled and not e.secure and not e.covered_by),
                       key=lambda e: (e.y, e.x))
        return identify(items, *p.session.screen)

    def read(self):
        i = len(self.events)
        expected = STEPS[i][0]
        end = time.monotonic() + 20
        p = self.phone
        while True:
            page, targets, identity = self.observe()
            if expected == "原班级" and page == "班级详情":
                require(identity == self.original, "从客服返回后课程全名或班号不一致")
                page = "原班级"
            if page == expected:
                break
            require(time.monotonic() < end, f"等待{expected}超时，当前为{page}")
            time.sleep(.5)
        check = dict(page=page)
        if page == "课程列表":
            first = next(iter(targets.values())).label
            self.first = self.first or first
            require(first == self.first, "列表首课变化")
        if identity:
            course, code = identity
            require(course == "【线下】一年级" + self.first, "模式、年级或课程名不符")
            self.original = self.original or identity
            require(identity == self.original, "班级身份已变化")
            check.update(course=course, classFingerprint=hashlib.sha256(code.encode()).hexdigest()[:12],
                         dialogAbsent=True)
        if page == "客服就绪":
            check.update(serviceTitle=True, inputVisible=True)
        if page in ("课程列表", "班级详情", "客服就绪", "原班级"):
            point = arrow_point(p.loop.run(p.session.screenshot_png()), p.session.screen)
            require(point, "未识别导航栏返回箭头")
            targets["左上角返回箭头"] = point
        if len(self.checks) == i:
            self.checks.append(check)
            print("复核", check, flush=True)
        self.targets = targets
        self.controls = [UIElement(n, "button", label) for n, label in enumerate(targets)]
        self.page = page
        return self.controls, page + "：" + "、".join(targets)

    def get_screen(self):
        try:
            return self.read()
        except Exception as exc:
            self.error = str(exc)
            raise

    def execute(self, action, elements):
        i = action.element_index
        require(action.action_type == "tap" and i is not None and 0 <= i < len(elements), "只允许点击已知入口")
        label = action.element_label
        previous = self.page
        self.get_screen()
        require(previous == self.page and elements[i].label == self.controls[i].label == label,
                "操作前控件已变化")
        item = self.targets[label]
        if self.page == "选课首页":
            require(label == "学科：美育" and not self.events, "起点只允许美育金刚位")
        if self.page == "课程列表" and not self.original:
            require(label.startswith("第1门："), "需进入首课")
        if self.page == "诊断弹窗":
            require(label in ("在线客服", "进入客服"), "必须从诊断弹窗进入客服")
        if isinstance(item, tuple):
            p = self.phone
            require(p.loop.run(p.session.foreground_bundle_id()) == APP, "已离开学什么")
            p.loop.run(p.session.tap(ui.Target(x=item[0], y=item[1])))
        else:
            self.phone.tap(item)
        event = dict(page=previous, target=label, locator="visual" if isinstance(item, tuple) else "wda")
        self.events.append(event)
        print("执行", event, flush=True)
        time.sleep(.6)
        self.get_screen()
        return True

    def passed(self):
        return bool(self.original and len(self.events) == len(STEPS)-1
                    and [c["page"] for c in self.checks] == [s[0] for s in STEPS])


class Planner(nav["Planner"]):
    def predict(self, goal, screen_text, **kwargs):
        a = self.adapter
        if a.passed():
            return [Action("done", None, "")]
        choices = {f"[{e.index}] {e.label}": e for e in a.controls}
        remaining = [s[1] for s in STEPS[len(a.events):]]
        return self.choose(dict(goal=remaining[0], overallGoal=goal, current=screen_text,
                                remaining=remaining, history=a.events, actions=list(choices)), choices)


class Judge:
    def __init__(self, adapter):
        self.adapter = adapter

    def is_complete(self, *args):
        ok = self.adapter.passed()
        self.last_result = VerifierResult(ok, 1., "客服返回原班级并复位", ["选课首页", "学科：美育"])
        return ok


def run(mode, reset):
    root = OUT / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    root.mkdir(parents=True)
    print("结果目录", root.relative_to(ROOT), flush=True)
    live = mode == "explore"
    key = trace_key(GOAL, "")
    traces = FileTraceStore(OUT / "traces")
    if not live:
        require(not reset and traces.get(key), "回放必须有路径且禁止预操作")
    with asyncio.Runner() as loop:
        phone = Phone(loop)
        adapter = Service(phone)
        planner = Planner(adapter)
        config = RunnerConfig(trace_store=traces, reverify_every=0 if live else 10000,
                              max_steps_per_goal=10, max_goal_seconds=240, screenshot_on_failure=False,
                              judge_failures=False, classify_with_judge=False, judge_vision=False)
        runner = (FusionTestRunner if live else nav["base"]["ReplayOnly"])(adapter, config)
        if live:
            runner.model = planner
        runner.verifier = Judge(adapter)
        result = dict(case=CASE["case"], goal=GOAL, mode=mode, passed=False)
        try:
            phone.start()
            if reset:
                setup = nav["Adapter"](phone)
                nav["prepare_start"](setup)
                result["setup"] = setup.events
            step = runner.run([GOAL], platform="ios", locale="zh-CN").steps[0]
            result.update(engine=step.mode, seconds=round(step.duration_seconds, 2))
            require(step.success and adapter.passed(), adapter.error or step.error or "业务断言失败")
            trace = traces.get(key)
            require(trace and [a.element_label for a in trace.actions] == [e["target"] for e in adapter.events],
                    "保存的轨迹与实际路径不同")
            require((live and planner.calls) or (not live and step.mode == "replayed"), "执行模式不符")
            result.update(passed=True, trace=key)
        except Exception as exc:
            result["error"] = adapter.error or str(exc)[:250]
            raise
        finally:
            runner.close()
            result.update(checks=adapter.checks, actions=adapter.events, calls=planner.calls, tokens=planner.tokens)
            (root / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
            print("结果", result["passed"], "调用", planner.calls, "tokens", planner.tokens, result.get("error", ""))
            loop.run(phone.session.close())


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["explore", "replay"])
    parser.add_argument("--reset", action="store_true")
    args = parser.parse_args()
    run(args.mode, args.reset)
