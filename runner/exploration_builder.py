"""Turn a successful takeover into an independent declarative test."""
from __future__ import annotations

import json
import re
from copy import deepcopy

from knowledge.candidate_cases import _formal_case, content_digest
from .handoff import sanitize
from .goal_evidence import finish_expectation
from .model import TestCase
from .observation import changed, elements, entry_only, labels, loading, missing_text, normalize

_LOGIN = re.compile(r"验证码登录|密码登录|请输入验证码|登录即表示")
_GESTURES = {"scroll", "swipe"}
_SUPPORTED = {"look", "tap", "back", "open_app", "open_url", "wait", "wait_for", *_GESTURES}


def fingerprint(data: dict) -> str:
    # Ignore logging, step labels, timestamps and comments. Keep gestures,
    # locators, waits, transition requirements and all assertions.
    steps = [{k: v for k, v in s.items() if k not in {"id", "note", "evidence"}}
             for s in data["steps"]]
    return content_digest([data["id"], data["app"], steps, data["final_expect_text"],
                           data.get("goals"), data.get("guidance")])


def target_name(args):
    target = args.get("target", {})
    return (target.get("text") or target.get("label")) if isinstance(target, dict) else None


def _stable_target(args, before, original):
    target = args.get("target")
    if not isinstance(target, dict):
        raise ValueError("点击缺少定位参数")
    ref = target.get("ref")
    if not ref:
        if not any(k in target for k in ("text", "label", "id")) and not {"x", "y"} <= target.keys():
            raise ValueError("点击缺少稳定定位")
        # A whole accessibility label can include a changing reward and CTA.
        # Only shorten it to a unique, declared locator, never a guessed prefix.
        label = target_name(args)
        if label and len(target) == 1 and re.search(r"\s+[+＋]\d+", label):
            prefix = re.split(r"\s+[+＋]\d+", label, maxsplit=1)[0]
            names = [target_name(s.args) for s in original if s.tool == "tap"]
            value = next((n for n in names if n and normalize(n) == normalize(prefix)), None)
            if (value and not missing_text(before, [label])
                    and sum(normalize(value) in normalize(v) for v in labels(before)) == 1):
                return {**args, "target": {"text": value}}
        return args
    # Tapwright emits o1 "text" for OCR and e1 button "text" for native rows.
    match = re.search(r"^" + re.escape(str(ref)) + r'[ \t]+(?:\S+ )?"([^"]+)"', before, re.M)
    if not match:
        raise ValueError("无法从点击前的观察还原临时定位")
    label = match[1]
    names = [target_name(s.args) for s in original if s.tool == "tap"]
    names = [v for v in names if v and normalize(v) in normalize(label)]
    value = max(names, key=len) if names else label
    if sum(normalize(value) in normalize(v) for v in labels(before)) != 1:
        raise ValueError(f"临时定位对应多个元素，需人工核对 {value}")
    return {**args, "target": {"text": value}}


def _search_plan(steps, name):
    """Borrow only a declared gesture whose following assertion targets this tap."""
    plans = []
    for i, step in enumerate(steps):
        if i < 2 or step.tool != "tap" or normalize(target_name(step.args) or "") != normalize(name):
            continue
        gesture, check = steps[i-2:i]
        if (gesture.tool not in _GESTURES or check.tool != "look"
                or gesture.args.get("direction") not in {"left", "right", "up", "down"}
                or not any(normalize(v) == normalize(name) for v in check.expect_text)):
            continue
        plans.append((gesture, check))
    # Never choose between two unrelated lists containing the same label.
    return plans[0] if len(plans) == 1 else None


def _after_login(rows, prefix):
    login = max((i for i, r in enumerate(rows) if _LOGIN.search(r["text"])), default=-1)
    if login < 0:
        return rows
    # The original script already took us to the course. Resume where the
    # user returned to that same screen, never include authentication steps.
    anchor = next((target_name(s.args) for s in reversed(prefix)
                   if s.tool == "tap" and target_name(s.args)), None)
    for i in range(login + 1, len(rows)):
        row = rows[i]
        if (anchor and row["tool"] == "tap" and
                (target_name(row["arguments"]) == anchor or anchor in row["text"].split("\n", 1)[0])):
            return rows[i + 1:]
    raise ValueError("登录后未找到返回原页面的可靠位置")


def _frames(rows, host):
    """Group observations with the action that caused them. Keep the last settled look."""
    frames = []
    action = None
    screen = ""
    for row in rows:
        if row["source"] == "reported" or row["status"] == "interrupted":
            raise ValueError("仅有动作描述或存在未完成的调用")
        if row["status"] != "completed":
            if row["tool"] in {"tap", "type_text"} and not re.search(
                    "not_found|not_actionable|ambiguous|stale", row["text"]):
                raise ValueError("写入结果未知，无法安全生成可执行路径")
            continue
        if row["tool"] not in _SUPPORTED:
            raise ValueError(f"需要人工整理的操作 {row['tool']}")
        if row["tool"] in {"look", "wait", "wait_for"}:
            if row["tool"] == "look" and not loading(row["text"]):
                screen = row["text"]
            continue
        frames.append((action, screen))
        action, screen = row, ""
    frames.append((action, host))
    return [(action, text) for i, (action, text) in enumerate(frames)
            if not (action and action["tool"] == "back" and i and text and frames[i - 1][1]
                    and not changed(frames[i - 1][1], text, ()))]


def _button_checks(checks, page):
    # When a notice and an actionable button both match a short assertion,
    # retain the observed button label without volatile reward counters.
    result = []
    for item in checks:
        hits = [row for row in elements(page) if normalize(item) in normalize(row)]
        buttons = {re.split(r" +\+\d+$", row.split('"')[1])[0] for row in hits
                   if row.startswith('button "') and '"' in row}
        if len(buttons) == 1 and any(not row.startswith("button ") for row in hits):
            name = next(iter(buttons))
            if normalize(item) in normalize(name) and len(name) <= 24:
                item = name
        result.append(item)
    return result


def build_exploration(case: TestCase, handoff: dict, rows: list[dict], host: str) -> dict:
    final = case.final_expect_text
    if host and missing_text(host, final):
        final = finish_expectation(case.snapshot.get("goals") or [], host)
    if not rows or not final or not host or missing_text(host, final):
        raise ValueError("缺少可核对的接管过程或最终断言")
    if entry_only(host, case.steps, final) or loading(host) or _LOGIN.search(host):
        raise ValueError("最终页面仍是入口、登录或加载状态")
    original = deepcopy(case.snapshot)
    marker = handoff.get("current_step")
    split = next((i for i, s in enumerate(case.steps) if s.id == marker), None)
    if handoff.get("interruption") == "startup" and marker is None:
        split = 0
    if split is None:
        raise ValueError("无法定位脚本接管位置")
    if handoff.get("interruption") == "final_assertion":
        split = len(case.steps)
    prefix = case.steps[:split]
    if "completed_steps" in handoff and handoff["completed_steps"] != [s.id for s in prefix]:
        raise ValueError("脚本成功前缀与接管位置不一致")
    steps = original["steps"][:split]
    if handoff.get("action_receipt") and split < len(case.steps):
        # A single-shot action may have succeeded while the following assertion timed out.
        delivered = case.steps[split]
        if delivered.tool in {"tap", "back", "open_url", "open_app"}:
            step = deepcopy(original["steps"][split])
            step.pop("expect_text", None)
            step.pop("expect_change", None)
            steps.append(step)
        else:
            raise ValueError("中断动作的执行结果需要核对")

    remaining = case.steps[split:]
    frames = _frames(_after_login(rows, prefix), host)
    seen = set()
    screen = ""
    cursor = 0

    def add(tool, args=None, expect=(), **extra):
        sid = f"agent-{len(steps)+1:03d}-{tool}"
        step = {"id": sid, "tool": tool, **extra}
        if args:
            step["args"] = args
        if expect:
            step["expect_text"] = list(dict.fromkeys(expect))
            step.setdefault("timeout", 15)
        steps.append(step)

    for index, (action, after) in enumerate(frames):
        if not action and not after:
            after = (handoff.get("last_response") or {}).get("text", "")
        if not after and action:
            raise ValueError("缺少连续操作间的观察，无法核对跳转")
        next_action = frames[index + 1][0] if index + 1 < len(frames) else None
        checks = []
        if action:
            tool = action["tool"]
            args = dict(action["arguments"])
            for key in ("brief", "look", "screenshot"):
                args.pop(key, None)
            extra = {}
            if tool == "tap":
                args = _stable_target(args, screen, remaining)
                if "x" in args["target"]:
                    size = re.search(r"Screen (\d+x\d+) pt", screen)
                    if not size or not changed(screen, after, ()):
                        raise ValueError("坐标操作缺少屏幕尺寸或跳转证据")
                    extra.update(screen_size=size[1], expect_change=True, note="按探索截图定位，仅适用于相同屏幕尺寸")
            name = target_name(args)
            for pos, step in enumerate(remaining[cursor:], cursor):
                matches = step.tool == tool and tool not in _GESTURES
                if tool == "tap":
                    matches = (matches and name and target_name(step.args)
                               and normalize(target_name(step.args)) in normalize(name))
                    if "x" in args["target"] and step.tool == "back":
                        matches = True
                if matches:
                    cursor = pos + 1
                    if step.expect_text and not missing_text(after, step.expect_text, step.match_mode):
                        checks.extend(step.expect_text)
                        if step.match_mode == "exact":
                            extra["match_mode"] = "exact"
                    break
            if tool in {"tap", "back", "open_url"}:
                if screen and changed(screen, after, checks):
                    extra["expect_change"] = True
                # Wait for the observed detail content, not just its heading.
                for goal in original.get("goals") or []:
                    if not isinstance(goal, dict) or not name or goal.get("via") != name:
                        continue
                    detail = [goal.get("header"), goal.get("button"), *goal.get("expect_text", [])]
                    checks.extend(v for v in detail if v and not missing_text(after, [v]))
                if not checks or name in checks:
                    # Prefer a newly observed heading to a transient receipt.
                    header = re.search(r'^e\d+ header "([^"]{1,80})"', after, re.M)
                    if header and header[1] not in screen and len(set(checks)) <= 1:
                        checks.append(header[1])
                if name and name in case.final_expect_text and not changed(screen, after, [name]):
                    raise ValueError("同名点击未证明页面跳转")
            add(tool, args, _button_checks(checks, after), **extra)
        screen = after
        page_checks = list(checks)
        look_options = {}
        # Keep supported assertions from the interrupted step and following
        # observations, including group headings found after a scroll.
        for step in remaining[cursor:]:
            if next_action and next_action["tool"] in _GESTURES:
                break
            if step.tool not in {"look", "scroll", "swipe", "wait", "wait_for"}:
                break
            if (step.id not in seen and step.expect_text and after
                    and not missing_text(after, step.expect_text, step.match_mode)):
                checks.extend(step.expect_text)
                seen.add(step.id)
        if next_action and next_action["tool"] == "tap":
            target = _stable_target(next_action["arguments"], after, remaining)
            name = target_name(target)
            if name and not missing_text(after, [name]):
                checks.append(name)
                plan = _search_plan(case.steps, name)
                if plan:
                    gesture, check = plan
                    look_options.update(timeout=check.timeout or 15, match_mode=check.match_mode)
                    # The page anchor belongs before the search. Requiring the
                    # offscreen item here would prevent the search from running.
                    if steps and steps[-1]["tool"] not in _GESTURES:
                        add("look", expect=_button_checks(page_checks, after))
                        add(gesture.tool, deepcopy(gesture.args), max_scrolls=gesture.max_scrolls,
                            note=f"沿用原用例 {gesture.id}，目标已可见时跳过",
                            **({"timeout": gesture.timeout} if gesture.timeout else {}))
                        checks = [v for v in checks if v not in page_checks or v == name]
                    elif steps and steps[-1].get("args") == gesture.args:
                        steps[-1]["max_scrolls"] = gesture.max_scrolls
                        if gesture.timeout:
                            steps[-1]["timeout"] = gesture.timeout
        if not next_action:
            checks.extend(final)
        if after and (checks or next_action):
            add("look", expect=_button_checks(checks, after), **look_options)
    if not steps or steps[0]["tool"] not in {"open_app", "open_url"}:
        raise ValueError("未找到独立启动步骤")
    # Never publish a trace that skips another required detail on the way
    # to a matching final label. A corrected locator is fine if its page is observed.
    screens = [text for _, text in frames if text]
    for step in remaining:
        if step.tool != "tap" or not step.expect_text or step.expect_change is False:
            continue
        if target_name(step.args) in case.final_expect_text and not any(
                s["tool"] == "tap" for s in steps[split:]):
            raise ValueError("缺少进入目标页的探索动作")
        if not any(not missing_text(page, step.expect_text, step.match_mode)
                   and not entry_only(page, (step,), step.expect_text) for page in screens):
            # Script text may be wrong. A verified alternate transition can supply
            # the corrected assertion without prescribing the Agent's navigation.
            if not any(s["tool"] == "tap" and s.get("expect_change")
                       and s.get("expect_text") and target_name(s.get("args", {})) == target_name(step.args)
                       for s in steps[split:]):
                raise ValueError(f"缺少跳转证据 {step.id}")
    data = {**_formal_case(original), "steps": steps, "final_expect_text": list(final), "source": "agent"}
    if any(_LOGIN.search(row["text"]) for row in rows):
        data["guidance"] = (str(data.get("guidance", "")) + " 回放前请登录有权访问目标内容的测试账号。").strip()
    check_portable(data)
    return data


def check_portable(data):
    raw = json.dumps(data, ensure_ascii=False)
    if (sanitize(data) != data or "[redacted]" in raw
            or re.search(r'"ref"\s*:|"(?:id|target)"\s*:\s*"[eo]\d+"', raw)):
        raise ValueError("含敏感输入或临时元素引用，保留在报告内")
    for step in data["steps"]:
        if step["tool"] == "open_url":
            url = str(step.get("args", {}).get("url", ""))
            if re.search(r"(?i)(?:token|pwd|password|cookie|session|secret|api_key|code)=|://[^/]+@", url):
                raise ValueError("链接可能含凭据，保留在报告内")
    if any(s["tool"] not in _SUPPORTED for s in data["steps"]):
        raise ValueError("存在尚未支持自动整理的操作")
