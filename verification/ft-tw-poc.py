"""FusionTest + Tapwright, one USB iPhone, no business writes."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import socket
import subprocess
import time

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "reports" / "ft-tw-poc"
os.environ["TAPWRIGHT_HOME"] = str(ROOT / ".ios-smoke-tools" / "ft-tw-state")

from tapwright import store, ui
from tapwright.device import Device
from tapwright.session import Session
from fusiontest.core.action_model import Action
from fusiontest.core.screen_parser import UIElement
from fusiontest.core.replay import FileTraceStore, GoalTrace, record_action, trace_key
from fusiontest.core.runner import FusionTestRunner, RunnerConfig

APP = "com.student.learnwhat"
GOAL = "从选课进入我的，核对我的订单，再回到选课"
LABELS = {"选课", "我的", "我的订单", "美育", "科学思维", "点击登录", "学习", "选课单"}
KEY = trace_key(GOAL, "")


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def device_id():
    for port in (8100, 14723):
        with socket.socket() as sock:
            require(sock.connect_ex(("127.0.0.1", port)) != 0, "请先结束旧的真机测试")
    data = subprocess.check_output(["xcrun", "devicectl", "list", "devices", "--json-output", "-", "--quiet"], timeout=15)
    phones = [d["hardwareProperties"]["udid"] for d in json.loads(data)["result"]["devices"]
              if d["connectionProperties"].get("transportType") == "wired"
              and d["hardwareProperties"].get("deviceType") == "iPhone"]
    require(len(phones) == 1, "请只连接一台 USB iPhone")
    return phones[0]


class Phone:
    def __init__(self, loop):
        self.loop = loop
        self.session = Session(Device(udid=device_id(), log=lambda *args: None))

    def start(self):
        print("Tapwright: 连接 USB 真机并启动已有 WDA", flush=True)
        store.save_state(runner_id=APP + ".wda.xctrunner")
        self.loop.run(asyncio.wait_for(self.session.ensure(), 75))
        require(not self.loop.run(self.session.locked()), "请先解锁 iPhone")
        if self.loop.run(self.session.foreground_bundle_id()) != APP:
            self.loop.run(self.session.launch(APP))
            time.sleep(2)

    def read(self):
        snap = self.loop.run(self.session.snapshot(timeout=12))
        require(snap.app and snap.app[1] == APP, "前台不是被测 App")
        require(not snap.tree.alert and not snap.tree.keyboard, "请先关闭弹窗或键盘")
        return [e for e in snap.tree.items if e.label in LABELS and e.enabled and not e.covered_by]

    def tap(self, item):
        require(self.loop.run(self.session.foreground_bundle_id()) == APP, "已离开被测 App")
        self.loop.run(self.session.tap(ui.Target(ref=item.ref)))


TABS = ("我的", "选课")


class ReplayOnly(FusionTestRunner):
    def _run_goal(self, *args, **kwargs):
        # FusionTest normally invokes the LLM on a cache miss. Fail closed here.
        raise RuntimeError("未命中或回放失败，禁止调用模型")


class Adapter:
    def __init__(self, phone):
        self.phone = phone
        self.completed = []

    def get_screen(self):
        self.items = self.phone.read()
        labels = {item.label for item in self.items}
        tabs = [e for e in self.items if e.label in TABS and e.role == "tab"]
        require(len(tabs) == 2 and {e.label for e in tabs} == set(TABS), "请回到带选课、我的底栏的页面")
        self.tabs = tabs
        controls = [UIElement(i, "tab", e.label) for i, e in enumerate(tabs)]
        return controls, "\n".join(sorted(labels))

    def check(self, name):
        for _ in range(6):
            elements, text = self.get_screen()
            if not any(t.selected and t.label == name for t in self.tabs):
                time.sleep(.5)
                continue
            if name == "我的" and "我的订单" in text.splitlines():
                return elements, text
            if name == "选课" and "我的订单" not in text and "美育" in text:
                return elements, text
            time.sleep(.5)
        raise RuntimeError(f"目标页未通过复核: {name}")

    def execute(self, action, elements):
        step = len(self.completed)
        require(step < 2 and action.action_type == "tap" and action.element_label == TABS[step],
                "只允许依次点击底栏我的、选课")
        require(elements[action.element_index].label == action.element_label, "目标发生变化")
        require(any(t.selected and t.label == TABS[1 - step] for t in self.tabs), "起始页不匹配")
        item = ui.resolve(self.tabs, ui.Target(label=action.element_label))
        self.phone.tap(item)
        time.sleep(.5)
        self.check(action.element_label)
        self.completed.append(action.element_label)
        print("已点击并复核:", action.element_label)
        return True


def run_case(phone, mode, out):
    traces = FileTraceStore(out / "traces")
    if mode == "both":
        adapter = Adapter(phone)
        elements, _ = adapter.check("选课")
        actions = []
        for label in TABS:
            element = next(e for e in elements if e.label == label)
            action = Action("tap", element.index, label)
            adapter.execute(action, elements)
            actions.append(record_action(action, elements))
            elements, _ = adapter.get_screen()
        traces.save(GoalTrace(KEY, GOAL, "", actions, ["美育", "科学思维"]))
        print("已录制并保存两步，开始从磁盘回放")
    trace = traces.get(KEY)
    require(trace and [a.element_label for a in trace.actions] == list(TABS), "缺少可用路径")
    adapter = Adapter(phone)
    adapter.check("选课")
    config = RunnerConfig(trace_store=traces, reverify_every=10000, judge_vision=False,
                          screenshot_on_failure=False, classify_with_judge=False, judge_failures=False)
    runner = ReplayOnly(adapter, config)
    try:
        report = runner.run([GOAL], platform="ios", locale="zh-CN")
        step = report.steps[0]
        require(step.success and step.mode == "replayed" and adapter.completed == list(TABS),
                "回放未通过：" + str(step.actions))
        result = dict(goal=GOAL, mode=step.mode, performed=adapter.completed,
                      steps=step.steps_taken, seconds=round(step.duration_seconds, 2),
                      checks=["我的标签选中且出现我的订单", "选课标签选中且美育、科学思维出现"], trace=KEY)
        (out / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
        print(json.dumps(result, ensure_ascii=False))
    finally:
        runner.close()


def main(mode):
    with asyncio.Runner() as loop:
        phone = Phone(loop)
        try:
            phone.start()
            print("已识别:", [(e.label, e.role, e.selected, round(e.center[1])) for e in phone.read()])
            if mode != "inspect":
                run_case(phone, mode, OUT)
        finally:
            loop.run(phone.session.close())


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["inspect", "both", "replay"])
    main(parser.parse_args().mode)
