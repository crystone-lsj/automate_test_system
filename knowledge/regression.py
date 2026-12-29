"""Build reviewable regression scenarios and compare them to the current draft only."""
from __future__ import annotations

from collections import Counter, defaultdict
from pathlib import PurePosixPath

from runner.model import TestCase
from .candidate_cases import CandidateCaseError, content_digest
from .impact import _SIGNALS
from .impact_history import _matches, _norm, script_evidence, match_script

# Interaction patterns, not app routes or selectors. A source signal does not
# establish which controls, limits or post-return behavior the product requires.
_INTERACTIONS = {
    "倍速播放": [
        ("记录原速率，展开倍速菜单，选择一个可用的非默认速率并收起菜单",
         "核对当前选中速率。对照播放时间与实际经过时间，确认速率生效"),
        ("切回原速率并继续播放", "选中状态和实际播放速度均恢复"),
    ],
    "锁定与解锁": [
        ("锁定播放器，尝试操作受限控件和手势", "锁定状态可辨认，按产品约定限制操作，无意外跳转"),
        ("解锁后再次操作同一控件", "控件恢复响应，播放位置没有因锁定期间的操作发生意外改变"),
    ],
    "进度条拖动": [
        ("记录当前播放时间，在允许拖动的区间内拖动滑块到另一位置并松手",
         "比较松手前后的时间和实际播放画面，确认跳转到目标位置"),
        ("反向拖动，再操作相邻控件", "进度和播放状态符合拖动规则，手势没有误触其他入口"),
    ],
    "播放与暂停": [
        ("播放后暂停，观察播放时间", "暂停状态可辨认，播放时间停止推进"),
        ("继续播放", "播放时间从暂停位置继续推进，按钮状态同步"),
    ],
    "全屏切换": [
        ("切换全屏并操作原有控件", "画面与控件布局适配，控件仍可操作"),
        ("退出全屏", "布局和原页面操作恢复，播放状态符合产品约定"),
    ],
    "拍照与相机": [
        ("从目标入口打开相机，取消并返回", "返回原业务对象，取消操作没有新增照片或提交记录"),
        ("再次进入，使用测试照片完成拍摄", "检查照片、返回页面和原业务状态，判题结果按实际测试数据核对"),
    ],
    "提交与上传": [
        ("核对待提交对象和数据，使用独立测试数据发起一次提交或上传",
         "核对服务端结果与页面状态，未确认写入结果前不重复操作"),
        ("使用可控的失败条件检查失败提示和恢复入口", "已有数据和提交状态一致，恢复过程没有重复写入"),
    ],
    "页面生命周期": [
        ("记录当前页面状态，离开并返回，再切换前后台", "核对恢复后的数据和交互，同一次操作没有触发重复回调"),
    ],
    "手势交互": [
        ("分别在原控件和变更区域边界触发已支持的手势", "目标手势有响应，邻近控件和滚动区域未误触"),
    ],
}


def _unit(path):
    file = PurePosixPath(path)
    # Keep unrelated implementations and different directories separate.
    return str(file.with_suffix("")) if file.suffix in {".m", ".mm", ".h"} else path


def _group(impact):
    risks = impact.get("risks", [])
    signals = defaultdict(set)
    for risk in risks:
        if risk.get("name") in _SIGNALS and risk.get("state") != "removed":
            signals[_unit(risk["path"])].add(risk["name"])
    groups, review = defaultdict(list), defaultdict(list)
    for i, risk in enumerate(risks):
        path, name = risk["path"], risk.get("name", "")
        unit = _unit(path)
        if risk.get("state") == "removed" or not name:
            review[path, "removed" if name else risk.get("reason", "relationship")].append(i)
            continue
        if name.startswith(("控件文案 ", "交互事件 ")):
            label = name.split(" ", 1)[1]
            related = [s for s in sorted(signals[unit]) if _matches(s, _norm(label))
                       or _SIGNALS[s][0].search(label)]
            if len(related) == 1:
                name = related[0]
            elif name.startswith("交互事件 "):
                review[path, "event"].append(i)
                continue
        groups[unit, name].append(i)
    return groups, review


def _scenario(name, changes, check):
    steps = _INTERACTIONS.get(name) or [
        (f"从当前业务页面触发「{name.removeprefix('控件文案 ')}」对应的操作",
         check or "核对操作后的业务状态及返回路径"),
    ]
    result = [dict(action=action, expected=expected) for action, expected in steps]
    interactions = []
    for change in changes:
        if change == "拍照与相机" and name == "锁定与解锁":
            interactions.append(dict(action="锁定时检查拍照入口的可用性，记录入口状态",
                                     expected="入口的显示和响应符合锁定规则，未误触相机"))
            result[-1]["expected"] += "。检查拍照入口是否恢复"
        elif change == "拍照与相机" and name == "倍速播放":
            interactions.append(dict(action="保持非默认倍速，进入相机并取消返回，重新查看当前速率并继续播放",
                                     expected="对照进入相机前的速率和返回后的播放进度，按已确认的速率恢复规则判断"))
        else:
            interactions.append(dict(action=f"记录「{name}」当前状态，经过「{change}」相关流程后回到原页面",
                                     expected=f"比较前后状态，并再次操作「{name}」。按已核实的保留或重置规则判断"))
    result[1:1] = interactions
    return result


def build_plan(impact, history, app):
    risks = impact.get("risks", [])
    files = {f["path"]: f for f in impact.get("affected_files", [])}
    evidence = {row["risk_index"]: row for row in history.get("risks", [])}
    groups, review = _group(impact)
    primary, introduced = {}, defaultdict(list)
    for (unit, name), indices in groups.items():
        # The implementation takes precedence over a declaration in its header.
        main = min(indices, key=lambda i: (risks[i]["name"] != name, risks[i]["path"].endswith(".h"),
                                           not risks[i].get("in_changed_method_or_line"), i))
        primary[unit, name] = main
        if risks[main].get("state") == "introduced" and risks[main].get("reason") == "changed":
            introduced[unit].append(name)
    drafts = []
    for (unit, name), indices in groups.items():
        main = primary[unit, name]
        risk = risks[main]
        path = risk["path"]
        file = files.get(path, {})
        direct = risk.get("reason", file.get("role")) == "changed"
        state = risk.get("state", "unknown")
        touched = any(risks[i].get("in_changed_method_or_line") for i in indices)
        if not direct and file.get("kind") not in {"page", "component"}:
            review[path, "dependency"].extend(indices)
            continue
        if not direct:
            scope, priority = "related", "P2"
        elif state == "introduced":
            scope, priority = "change", "P0"
        else:
            scope, priority = "regression", "P1"
        changes = introduced[unit] if scope == "regression" else []
        row = evidence.get(main, {})
        status = row.get("status", "no_history")
        strategy = {"action_asserted": "adapt", "partial": "extend", "review": "verify"}.get(status, "add")
        requires_review = (not direct or state == "unknown" or not file.get("source")
                           or file.get("kind") not in {"page", "component"})
        item = {
            "id": "REG-" + content_digest([unit, name])[:12],
            "title": f"{PurePosixPath(path).stem} · {name}", "feature": name,
            "scope": scope, "priority": priority, "requires_confirmation": requires_review,
            "source": {k: risk[k] for k in ("path", "line", "snapshot", "state", "reason") if k in risk},
            "risk_indices": indices, "primary_risk_index": main,
            "history_status": status, "strategy": strategy,
            "history_refs": [m["ref"] for m in row.get("matches", [])],
            "precondition": f"核实当前账号和测试数据可到达对应页面，确认「{name}」的适用条件与初始状态",
            "in_changed_method_or_line": touched,
            "interaction_with": changes, "steps": _scenario(name, changes, risk.get("check")),
        }
        if file.get("via"):
            item["via"] = file["via"]
        drafts.append(item)
    drafts.sort(key=lambda d: (d["priority"], d["requires_confirmation"], not d["in_changed_method_or_line"],
                               d["primary_risk_index"]))
    checks = []
    for (path, reason), indices in review.items():
        check = next((risks[i]["check"] for i in indices if risks[i].get("check")), None)
        if reason == "shared_dependency":
            check = "从 shared_components 选择实际使用变更逻辑的另一业务入口，核对操作前后状态及原有返回路径"
        elif reason == "event":
            check = "回看事件绑定和实际触发位置，将确认可达的交互归入对应页面用例"
        checks.append({"path": path, "reason": reason, "risk_indices": indices,
                       "check": check or "确认是否经过当前变更，再决定是否补写用例"})
    return {
        "schema_version": "regression-plan.v1", "app": app, "cases": drafts, "review": checks,
        "summary": {"case_count": len(drafts), "by_scope": dict(Counter(d["scope"] for d in drafts)),
                    "review_group_count": len(checks)},
        "source_gaps": sorted({g["reason"] for g in impact.get("gaps", [])}),
        "history_gaps": history.get("gaps", []),
    }


def audit_suite(suite, context):
    """Advisory only. Never substitute historical assertions for the user's draft."""
    data = context.get("data", context)
    plan = data.get("regression_plan") if isinstance(data, dict) else None
    if (context.get("ok") is False or not isinstance(plan, dict)
            or plan.get("schema_version") != "regression-plan.v1"
            or not isinstance(plan.get("cases"), list) or not plan.get("app")):
        raise CandidateCaseError("需要包含 data.regression_plan 的 prepare 或 context 结果")
    if (not isinstance(plan.get("review"), list) or not isinstance(plan.get("source_gaps"), list)
            or any(not isinstance(item, dict) or not isinstance(item.get("source"), dict)
                   or not isinstance(item["source"].get("path"), str)
                   or not all(isinstance(item.get(key), str) for key in ("id", "feature", "priority"))
                   or type(item.get("requires_confirmation")) is not bool for item in plan["cases"])):
        raise CandidateCaseError("回归草案字段不完整，请重新生成分析上下文")
    scenarios = {item["id"]: item for item in plan["cases"]}
    if len(scenarios) != len(plan["cases"]):
        raise CandidateCaseError("回归草案编号重复")
    names = {item["feature"] for item in scenarios.values()}
    hits, warnings = defaultdict(list), []
    for record in suite.manifest["cases"]:
        case = TestCase.from_mapping(suite.files[record["file"]])
        if case.app != plan["app"]:
            raise CandidateCaseError("候选用例与回归分析的 App 不一致")
        links = record.get("regression_ids", [])
        if not isinstance(links, list) or not all(isinstance(s, str) for s in links):
            raise CandidateCaseError("清单中的 regression_ids 应为字符串数组")
        for key in sorted(set(links) - scenarios.keys()):
            warnings.append({"case_id": case.id, "unknown_regression_id": key})
        script = script_evidence(case, names)
        for key, scenario in scenarios.items():
            hit = match_script(script, scenario["source"]["path"], scenario["feature"])
            if hit is None and key not in links:
                continue
            if hit is None:
                hit = {"kind": "declared", "scope": "unconfirmed"}
            elif hit["scope"] != "page" and key not in links:
                continue
            hits[key].append(dict(case_id=case.id, **hit))
    rows = []
    for key, scenario in scenarios.items():
        matches = hits[key]
        if any(h["kind"] == "assertion" and h["scope"] == "page" for h in matches):
            status = "action_asserted"
        elif any(h["kind"] in {"action", "visible"} for h in matches):
            status = "partial"
        else:
            status = "review" if matches or scenario["requires_confirmation"] else "missing"
        if (scenario.get("interaction_with") and any(h.get("next_back") for h in matches)
                and not any(h.get("next_back", {}).get("related_labels") for h in matches)):
            warnings.append({"id": key, "reason": "no_related_assertion_after_back"})
        rows.append({"id": key, "feature": scenario["feature"], "priority": scenario["priority"],
                     "path": scenario["source"]["path"], "status": status, "matches": matches,
                     "check_interactions": scenario.get("interaction_with", [])})
    return {"summary": dict(Counter(row["status"] for row in rows)), "cases": rows, "warnings": warnings,
            "review_group_count": len(plan["review"]), "source_gaps": plan["source_gaps"],
            "note": "仅比较候选脚本中的动作及状态断言。逐项核对关联流程、返回后的状态和未识别的手势，不能据此判定测试通过。"}
