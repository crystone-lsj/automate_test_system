"""Relate static source risks to versioned scripts, without claiming runtime coverage."""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import PurePosixPath

from runner.goal_evidence import case_goals
from runner.observation import normalize
from .history import _BAD_DATA, _label, _steps, _terms
from .impact import _SIGNALS

# Source hints can be wider than UI labels. A menu, a selector and a gesture
# used to find a button are not assertions about the effect of an action.
_RATE = r"\d+(?:\.\d+)?[x×倍]"
_LABELS = {
    "倍速播放": rf"播放速度|倍速(?:播放)?|{_RATE}",
    "锁定与解锁": r"锁|解|锁定|解锁|锁屏|解除锁定|已锁定|已解锁",
    "进度条拖动": r"进度条|拖动进度条|播放进度|快进|快退",
    "播放与暂停": r"播放|暂停|继续播放|暂停播放|正在播放|已暂停",
    "全屏切换": r"全屏|进入全屏|退出全屏|全屏播放",
    "拍照与相机": r"(?:去|打开|重新)?拍照|相机|打开相机|拍照提交|拍照订正",
    "提交与上传": r"(?:去|确认|重新)?(?:提交|上传)(?:作业|图片|答案)?|拍照提交|提交成功|上传成功",
    "页面生命周期": r"返回前台|切换后台|恢复播放",
    "手势交互": r"双击|单击|长按|滑动手势",
}
_SCENES = (
    ("video", "player", "视频", "播放器", "看讲解"),
    ("homework", "afterclass", "lessontask", "作业", "课后"),
    ("camera", "photo", "拍照", "相机"),
)
_STRENGTH = {"assertion": 3, "action": 2, "visible": 1, "title": 0}


@dataclass
class _Script:
    info: dict
    labels: str
    evidence: dict
    anchors: dict


def _norm(text):
    return normalize(text).lower()


def _scene_terms(path):
    file = PurePosixPath(path)
    stem = file.parent.name if file.stem.lower() == "index" else file.stem
    words = _terms(re.sub(r"(?<=[a-z])(?=[A-Z])", " ", stem))
    words -= {"view", "page", "controller", "vc", "index", "component", "service", "button", "gs",
              "list", "detail", "root", "web", "main", "base", "model", "manager", "tool", "entry"}
    for aliases in _SCENES:
        if any(term in stem.lower() for term in aliases):
            return set(aliases)
    return words


def _matches(name, text):
    if name in _LABELS:
        return bool(re.fullmatch(_LABELS[name], text))
    value = _norm(name.removeprefix("控件文案 ").removeprefix("交互事件 "))
    return bool(value and value == text)


def _state_check(name, target, text):
    """Only recognize a specific resulting state, never a repeated target."""
    if text == target:
        return False
    if name == "倍速播放":
        return (bool(re.fullmatch(_RATE, target))
                and text in {"当前倍速" + target, "播放速度" + target, "已选择" + target, "当前速度" + target})
    if name == "锁定与解锁":
        return ((target in {"锁", "锁定", "锁屏"} and text in {"解", "解锁", "解除锁定", "已锁定"})
                or (target in {"解", "解锁", "解除锁定"} and text in {"锁", "锁屏", "锁定", "已解锁"}))
    if name == "播放与暂停":
        return ((target in {"播放", "继续播放"} and text in {"暂停", "暂停播放", "正在播放"})
                or (target in {"暂停", "暂停播放"} and text in {"播放", "继续播放", "已暂停"}))
    if name == "全屏切换":
        return (target == "退出全屏" and text in {"全屏", "进入全屏"}
                or target != "退出全屏" and text == "退出全屏")
    if name == "提交与上传":
        return text in {"提交成功", "上传成功"} and text[:2] in target and "成功" not in target
    if name == "拍照与相机":
        return text in {"快门", "切换摄像头", "重拍", "使用照片"}
    return False


def _observations(case):
    """Link checks only to the immediately preceding action, preserving gaps."""
    steps = list(_steps(case, limit=None))
    checks, taps = [], {}
    active = None
    last = 0
    for step in steps:
        index = step["index"]
        if index != last + 1 or step["tool"] != "look":
            active = None
        if step.get("target"):
            active = index
            taps[index] = step["target"]
        for text in step.get("expect_text", []):
            checks.append((active, index, text))
        last = index
    for text in case.final_expect_text:
        if _label(text):
            checks.append((active if last == len(case.steps) else None, "final", _label(text)))
    for number, goal in enumerate(case_goals(case), 1):
        via = _label(goal.get("via"))
        indices = [i for i, t in taps.items() if via and _norm(t) == _norm(via)]
        # An unbound or ambiguous goal only identifies visible text.
        bound = indices[0] if len(indices) == 1 else None
        for value in [goal.get("header"), goal.get("button"), *goal.get("expect_text", [])]:
            if _label(value):
                checks.append((bound, f"goal:{number}", _label(value)))
        for value in goal.get("group", []):
            if _label(value):
                checks.append((None, f"goal:{number}", _label(value)))
    return taps, checks


def _evidence(name, title, taps, checks):
    matched = {i: t for i, t in taps.items() if _matches(name, _norm(t))}
    for action, index, text in checks:
        if action in matched and _state_check(name, _norm(matched[action]), _norm(text)):
            return dict(kind="assertion", step=action, target=matched[action], check=index, text=text)
    if matched:
        index = next(reversed(matched))
        result = dict(kind="action", step=index, target=matched[index])
        # A matching label is useful for locating a step but may still be a menu option.
        for action, check, text in checks:
            if action == index and _matches(name, _norm(text)):
                result.update(check=check, text=text)
                break
        return result
    for _, index, text in checks:
        if _matches(name, _norm(text)):
            return dict(kind="visible", check=index, text=text)
    if name in _LABELS and (name in _norm(title) or any(
            len(part) > 1 and _matches(name, part) for part in re.split(r"[、与及，,和 ]+", _norm(title)))):
        return dict(kind="title")
    return None


def _return_check(case, name, hit, checks):
    """Expose the next back step separately. A return does not imply persistence."""
    step = hit.get("step")
    if not step:
        return
    for i in range(step, len(case.steps)):
        if case.steps[i].tool != "back":
            continue
        end = i + 1
        while end < len(case.steps) and case.steps[end].tool == "look":
            end += 1
        observed = [t for _, pos, t in checks if ((isinstance(pos, int) and i < pos <= end)
                    or (pos == "final" and end == len(case.steps)))
                    and (_matches(name, _norm(t)) or _state_check(name, _norm(hit["target"]), _norm(t)))]
        hit["next_back"] = {"step": i + 1, "related_labels": observed[:5]}
        break


def _paths(impact):
    """Include nearby page or component names for retrieval, never as proof."""
    neighbors = defaultdict(set)
    for edge in impact.get("relationships", []):
        source, target = edge["source"], edge["target"]
        neighbors[source].add(target)
        neighbors[target].add(source)
    for item in impact.get("affected_files", []):
        if item.get("via"):
            neighbors[item["path"]].add(item["via"])
    for item in impact.get("shared_components", []):
        neighbors[item["path"]].update(item["consumers"])
    return neighbors


def _before_action(case, step, taps, checks):
    """Only use the last named navigation and consecutive observations for scene binding."""
    start = step - 1
    while start > 0 and case.steps[start-1].tool in {"look", "scroll", "swipe"}:
        start -= 1
    if re.fullmatch(_RATE, _norm(taps[step])) and taps.get(start) in {"播放速度", "倍速", "倍速播放"}:
        start -= 1
    labels = [taps.get(start, "")]
    labels.extend(text for _, i, text in checks if isinstance(i, int) and start <= i < step)
    return " ".join(labels).lower()


def script_evidence(case, names):
    """Keep draft checks independent of the historical eligibility and run data."""
    title = _label(case.title)
    taps, checks = _observations(case)
    labels = " ".join([title, case.id, *taps.values(), *(c[2] for c in checks)]).lower()
    evidence = {}
    for name in names:
        hit = _evidence(name, title, taps, checks)
        if hit:
            _return_check(case, name, hit, checks)
            evidence[name] = hit
    for name in names:
        if name.startswith("交互事件 ") and name not in evidence:
            for signal, (pattern, _) in _SIGNALS.items():
                if signal in evidence and pattern.search(name):
                    evidence[name] = dict(evidence[signal], via_signal=signal)
                    break
    anchors = {h["step"]: _before_action(case, h["step"], taps, checks)
               for h in evidence.values() if h["kind"] == "assertion"}
    return _Script({"title": title}, labels, evidence, anchors)


def match_script(script, path, name, *, terms=None, related=False):
    hit = script.evidence.get(name)
    if not hit:
        return None
    if terms is None:
        terms = [word for word in _scene_terms(path) if word in script.labels]
    scope = "page" if terms else "related" if related else "unconfirmed"
    if hit["kind"] == "assertion" and terms:
        if not any(t in script.anchors[hit["step"]] for t in terms):
            scope = "unconfirmed"
    return dict(scope=scope, **hit)


def _scripts(entries, names, gaps):
    scripts = {}
    for (suite, identity, revision), entry in sorted(entries.items()):
        case = entry["case"]
        try:
            script = script_evidence(case, names)
        except _BAD_DATA:
            gaps.add("invalid_history_steps")
            continue
        script.info.update(suite=suite, id=identity, app=case.app, case_revision=revision,
                           sources=entry["sources"], stats=entry["stats"], status=entry["status"])
        scripts[f"H{len(scripts)+1}"] = script
    return scripts


def _order(match, scripts):
    info = scripts[match["ref"]].info
    stats = info["stats"]
    reliability = (stats["passed"] + 1) / (stats["attempts"] + 2)
    return (match["scope"] != "page", -_STRENGTH[match["kind"]], -reliability,
            -stats["exploration_passes"], match["ref"])


def correlate(impact, entries, history_gaps):
    """Each row points back to a zero-based impact.risks index and original script steps."""
    risks = impact.get("risks", [])
    gaps = set(history_gaps)
    names = {r["name"] for r in risks if r.get("name")}
    files = {f["path"] for f in impact.get("affected_files", [])} | {r["path"] for r in risks}
    scripts = _scripts(entries, names, gaps) if files else {}
    neighbors = _paths(impact)
    rows, used = [], set()
    pages = {}
    for path in sorted(files):
        local = _scene_terms(path)
        refs = {ref: sorted(t for t in local if t in script.labels)
                for ref, script in scripts.items()}
        pages[path] = {ref: terms for ref, terms in refs.items() if terms}
        used.update(pages[path])
    for index, risk in enumerate(risks):
        path, name = risk["path"], risk.get("name", "")
        related = {ref for p in neighbors[path] for ref in pages.get(p, {})}
        matches = []
        for ref, script in scripts.items():
            hit = match_script(script, path, name, terms=pages[path].get(ref, []), related=ref in related)
            if hit:
                matches.append(dict(ref=ref, **hit))
        matches.sort(key=lambda m: _order(m, scripts))
        structural = not name or name.startswith("交互事件 ") or risk.get("state") == "removed"
        if structural or (matches and (matches[0]["scope"] != "page" or matches[0]["kind"] == "title")):
            status = "review"
        elif not matches:
            status = "no_match" if scripts else "no_history"
        elif matches[0]["kind"] == "assertion":
            status = "action_asserted"
        else:
            status = "partial"
        row = dict(risk_index=index, path=path, name=name or risk.get("reason"), status=status,
                   matches=matches[:5], match_count=len(matches))
        if not name:
            row["related_refs"] = sorted(related | pages[path].keys())[:5]
        for key in ("snapshot", "line", "state"):
            if key in risk:
                row[key] = risk[key]
        used.update(m["ref"] for m in row["matches"])
        rows.append(row)
    return {
        "schema_version": "impact-history.v1",
        "summary": {"eligible_versions": len(entries), "risk_count": len(rows),
                    "by_status": dict(Counter(row["status"] for row in rows))},
        "gaps": sorted(gaps), "references": {k: v.info for k, v in scripts.items() if k in used},
        "page_hints": {k: v for k, v in pages.items() if v}, "risks": rows,
        "limitations": [
            "按源码与用例文本推断场景，需核对实际页面。步骤和断言只代表脚本意图，不证明整个风险已覆盖或本次运行通过。",
            "未找到历史证据时检查历史来源、impact.gaps 及原 JSON。坐标、普通滑动和隐式状态不能确认操作目标。",
        ],
    }
