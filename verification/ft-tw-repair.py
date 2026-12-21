"""Inject a stale locator or missing segment into a private copy, repair, then replay."""
import argparse
import asyncio
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import runpy
import time

svc = runpy.run_path(str(Path(__file__).with_name("ft-tw-service.py")))
from fusiontest.core.replay import FileTraceStore, trace_key, record_action, resolve_action, evidence_present
from fusiontest.core.runner import RunnerConfig

require, Phone, Service, Planner = (svc[k] for k in ("require", "Phone", "Service", "Planner"))
GOAL, STEPS = svc["GOAL"], svc["STEPS"]
KEY = trace_key(GOAL, "")
OUT = svc["ROOT"] / "reports" / "ft-tw-repair"
BASE = svc["OUT"] / "traces" / (KEY + ".json")
ReplayOnly = svc["nav"]["base"]["ReplayOnly"]


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def inject(root, gap):
    trace = FileTraceStore(BASE.parent).get(KEY)
    require(trace and trace.goal == GOAL and len(trace.actions) == len(STEPS)-1, "缺少上轮完整路径")
    index = next(i for i, s in enumerate(STEPS) if s[0] == "诊断弹窗")
    require(trace.actions[index].element_label == "在线客服", "基线路径已改变，检查注入条件")
    if gap:
        # Keep the page preconditions attached to the surviving script actions.
        script = [i for i in range(len(trace.actions)) if STEPS[i][0] not in ("班级详情", "诊断弹窗")]
        trace.actions = [trace.actions[i] for i in script]
        (root / "script.json").write_text(json.dumps([
            dict(step=i+1, expected=STEPS[i][0], action=a.element_label)
            for i, a in zip(script, trace.actions)
        ], ensure_ascii=False, indent=2))
    else:
        trace.actions[index].element_label = "进入客服"
    trace.last_passed_at = ""
    trace.replays_since_verify = 0
    FileTraceStore(root / "broken").save(trace)
    return index


class AuditedService(Service):
    owner = "script"

    def bind(self):
        self.sid = self.phone.session.sid
        require(self.sid, "无 WDA 会话")

    def session_tag(self):
        require(self.phone.session.sid == self.sid, "WDA 会话发生变化")
        return sha256(self.sid.encode()).hexdigest()[:12]

    def get_screen(self):
        self.session_tag()
        screen = super().get_screen()
        self.session_tag()
        return screen

    def execute(self, action, elements):
        self.session_tag()
        ok = super().execute(action, elements)
        self.events[-1].update(owner=self.owner, session=self.session_tag(), verifiedPage=self.page)
        print(self.owner, "操作后复核通过：", self.page, flush=True)
        return ok


def repair(root, adapter, planner, report):
    # Only the injected trace is used for action selection. Never retry an uncertain tap.
    trace = FileTraceStore(root / "broken").get(KEY)
    for i, saved in enumerate(trace.actions):
        elements, screen = adapter.get_screen()
        action = resolve_action(saved, elements)
        if action is not None:
            require(adapter.execute(action, elements), "脚本点击失败")
            continue

        require(not planner.calls, "发现第二处失效，超出本次单点实验范围")
        elements, screen = adapter.get_screen()
        require(resolve_action(saved, elements) is None, "控件已恢复，未复现持续失效")
        report["incident"] = dict(step=i+1, page=adapter.page, failedLabel=saved.element_label,
                                  candidates=[e.label for e in elements], session=adapter.session_tag())
        print("定位器连续两次未命中，Agent 接管", report["incident"], flush=True)
        adapter.owner = "agent"
        choices = {f"[{e.index}] {e.label}": e for e in elements}
        summary = dict(goal=STEPS[i][1], overallGoal=GOAL, checkpoints=STEPS, current=screen,
                       missingLocator=saved.element_label, expectedPage=STEPS[i+1][0],
                       history=[e["target"] for e in adapter.events], actions=list(choices))
        action, = planner.choose(summary, choices)
        require(action.action_type == "tap", "Agent 未选择可用控件")
        replacement = record_action(action, elements)
        require(adapter.execute(action, elements) and adapter.page == STEPS[i+1][0],
                "新控件未通过业务复核")
        trace.actions[i] = replacement
        adapter.owner = "script"
        report["incident"].update(replacement=replacement.element_label, verifiedPage=adapter.page,
                                  resumeStep=i+2)
        print("复核成功，归还脚本，从第", i+2, "步继续", flush=True)

    _, final = adapter.get_screen()
    require(adapter.passed() and evidence_present(trace.evidence, final), "业务证据不完整")
    require(planner.calls == 1, "没有出现预期的定位失败")
    return trace


def bridge_gap(root, adapter, planner, report):
    trace = FileTraceStore(root / "broken").get(KEY)
    script = json.loads((root / "script.json").read_text())
    repaired = []
    for instruction, saved in zip(script, trace.actions, strict=True):
        expected = instruction["expected"]
        elements, screen = adapter.get_screen()
        if adapter.page != expected:
            require("incident" not in report and expected == "客服就绪", "出现额外的页面偏差")
            # This is a page mismatch even when the next tap would resolve on both pages.
            incident = report["incident"] = dict(
                page=adapter.page, expected=expected, session=adapter.session_tag(),
                pausedBefore=instruction["step"], pending=saved.element_label,
                pendingLocatorMatched=resolve_action(saved, elements) is not None, decisions=[])
            print("页面不符，暂停脚本并接管", incident, flush=True)
            adapter.owner = "agent"
            while adapter.page != expected:
                require(adapter.page in ("班级详情", "诊断弹窗"), "离开本次允许的恢复范围")
                require(planner.calls < 4, "恢复超出动作预算")
                choices = {f"[{e.index}] {e.label}": e for e in elements}
                summary = dict(goal="从入学诊断弹窗进入独立客服页，禁止发送消息。到达后由脚本负责返回。",
                               overallGoal=GOAL, current=screen, expectedPage=expected,
                               pausedScript=script, history=[e["target"] for e in adapter.events],
                               actions=list(choices))
                action, = planner.choose(summary, choices)
                require(action.action_type == "tap", "模型没有选择导航入口")
                decision = dict(page=adapter.page, candidates=[e.label for e in elements],
                                selected=action.element_label)
                incident["decisions"].append(decision)
                recorded = record_action(action, elements)
                require(adapter.execute(action, elements), "恢复点击失败")
                repaired.append(recorded)
                elements, screen = adapter.get_screen()
                decision.update(after=adapter.page, reachedTarget=adapter.page == expected)
                print("接管复核", decision, flush=True)
            require(adapter.observe()[0] == expected, "独立复读客服页面失败")
            incident.update(verifiedPage=adapter.page, resumeStep=instruction["step"],
                            releaseSession=adapter.session_tag())
            adapter.owner = "script"
            print("客服已就绪，归还脚本", flush=True)
            elements, screen = adapter.get_screen()
        require(adapter.page == expected, "归还后页面改变")
        action = resolve_action(saved, elements)
        require(action and adapter.execute(action, elements), "保留步骤未能继续")
        repaired.append(saved)

    _, final = adapter.get_screen()
    require(adapter.passed() and evidence_present(trace.evidence, final), "缺少业务证据")
    require(planner.calls >= 2 and len(repaired) == len(trace.actions)+planner.calls, "未验证连续接管")
    trace.actions = repaired
    return trace


def replay(root, adapter, report):
    original = json.loads((root / "repair.json").read_text())
    candidate = root / "candidate" / (KEY + ".json")
    require(original["passed"] and digest(candidate) == original["candidateHash"], "候选路径不匹配")
    require(original["pid"] != os.getpid(), "回放必须使用独立进程")
    # FusionTest updates counters on success. Preserve the exact candidate for comparison.
    store = FileTraceStore(root / "replay")
    store.save(FileTraceStore(candidate.parent).get(KEY))
    config = RunnerConfig(trace_store=store, reverify_every=10000, judge_vision=False,
                          screenshot_on_failure=False, classify_with_judge=False, judge_failures=False)
    runner = ReplayOnly(adapter, config)
    runner.verifier = svc["Judge"](adapter)
    try:
        step = runner.run([GOAL], platform="ios", locale="zh-CN").steps[0]
        report.update(engine=step.mode, candidateHash=digest(candidate))
        require(step.success and step.mode == "replayed" and adapter.passed(), "严格回放未通过")
        require(adapter.checks == original["checks"], "业务检查点或班级变化")
        return store.get(KEY)
    finally:
        runner.close()


def run(source, gap):
    live = source is None
    root = OUT / (datetime.now().strftime("%Y%m%d-%H%M%S-%f") if live else source)
    require(root.parent.resolve() == OUT.resolve() and root.name not in ("..", "."), "运行目录无效")
    mode = "repair" if live else "replay"
    if live:
        root.mkdir(parents=True)
    print("运行目录", root, flush=True)
    report = dict(case=svc["CASE"]["case"], mode=mode, pid=os.getpid(), passed=False,
                  baselineHash=digest(BASE))
    if live:
        fault = inject(root, gap)
    else:
        require((root / "repair.json").is_file(), "未找到修复报告")
    report["scenario"] = "missing_segment" if (root / "script.json").is_file() else "stale_locator"
    with asyncio.Runner() as loop:
        phone = Phone(loop)
        adapter = AuditedService(phone)
        planner = Planner(adapter) if live else None
        try:
            phone.start()
            adapter.bind()
            start = time.monotonic()
            recover = bridge_gap if gap else repair
            trace = recover(root, adapter, planner, report) if live else replay(root, adapter, report)
            report["seconds"] = round(time.monotonic() - start, 2)
            require([a.element_label for a in trace.actions] == [e["target"] for e in adapter.events],
                    "轨迹与实际点击不一致")
            require(report["baselineHash"] == digest(BASE), "原文件已变化")
            if live:
                broken = FileTraceStore(root / "broken").get(KEY)
                if gap:
                    start_gap = next(i for i, s in enumerate(STEPS) if s[0] == "班级详情")
                    end_gap = next(i for i, s in enumerate(STEPS) if s[0] == "客服就绪")
                    require(trace.actions[:start_gap] + trace.actions[end_gap:] == broken.actions,
                            "原有脚本动作发生变化")
                    agent_steps = range(start_gap, end_gap)
                else:
                    changes = [i for i, pair in enumerate(zip(broken.actions, trace.actions)) if pair[0] != pair[1]]
                    require(changes == [fault] and report["incident"]["step"] == fault+1, "修复范围不符")
                    agent_steps = [fault]
                require([i for i, event in enumerate(adapter.events) if event["owner"] == "agent"]
                        == list(agent_steps), "控制权交接不符")
                FileTraceStore(root / "candidate").save(trace)
                report.update(candidateHash=digest(root / "candidate" / (KEY + ".json")))
            else:
                FileTraceStore(root / "verified").save(trace)
            report["passed"] = True
        except Exception as exc:
            report["error"] = adapter.error or str(exc)[:240]
            raise
        finally:
            report.update(checks=adapter.checks, actions=adapter.events, calls=planner.calls if live else 0,
                          tokens=planner.tokens if live else 0)
            (root / (mode + ".json")).write_text(json.dumps(report, ensure_ascii=False, indent=2))
            print(mode, report["passed"], "模型调用", report["calls"], "tokens", report["tokens"],
                  "耗时", report.get("seconds"), report.get("error", ""), flush=True)
            loop.run(phone.session.close())


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--gap", action="store_true", help="删除诊断与进入客服的中间动作，验证多步接管")
    modes.add_argument("--replay", metavar="RUN_ID", help="从指定实验的修复候选进行无模型回放")
    args = parser.parse_args()
    run(args.replay, args.gap)
