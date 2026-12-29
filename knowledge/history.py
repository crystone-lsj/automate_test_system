"""Read-only, version-bound history shared by preparation and device handoff."""
from __future__ import annotations

import argparse
import json
import re
from collections import defaultdict
from pathlib import Path

from runner.cases import CaseCatalog
from runner.goal_evidence import case_goals, trace_observations
from runner.model import TestCase
from runner.observation import normalize
from .candidate_cases import _formal_case, _flow_case_errors, content_digest

PROJECT = Path(__file__).resolve().parents[1]
DEFAULT_APP = "com.student.learnwhat"
_BAD_DATA = (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError, RuntimeError)
_SECRET = re.compile(r"密码|验证码|手机号|账号|姓名|住址|身份证|token|password|cookie|secret|api[_-]?key|"
                     r"https?://|@|\d{7,}|[a-z0-9_-]{40,}|\[redacted\]", re.I)
_COURSE = re.compile(r"配置[【\[]|【[^】]+】.*(?:年级|寒假|暑假|秋季|春季)|_配置")
_RUN = re.compile(r"run_[a-zA-Z0-9_.-]+")


def _label(value):
    if not isinstance(value, str) or not value.strip() or _SECRET.search(value):
        return ""
    if re.fullmatch(r"[eo]\d+", value):
        return ""
    if _COURSE.search(value):
        return "〈当前课程〉"
    return re.split(r"\s+[+＋]\d+(?:\s|$)", value, maxsplit=1)[0].strip()[:72]


def _terms(value):
    """Chinese bigrams work for short UI labels without a dictionary or network."""
    terms = set()
    for word in re.findall(r"[\u4e00-\u9fff]+|[a-z]{2,}", value.lower()):
        if word.isascii():
            terms.add(word)
        else:
            terms.update(word[i:i+2] for i in range(len(word)-1))
    return terms - {"家长", "长端", "用户", "页面", "需求", "点击", "查看", "测试", "显示", "进入", "当前",
                    "模式", "功能", "优化", "prd", "json", "app", "test", "parent"}


def _read(path):
    if path.is_symlink() or not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def _sources(flows, candidates, gaps):
    catalog = CaseCatalog(flows)
    if flows.is_dir():
        for folder in [flows, *sorted(flows.iterdir())]:
            if (folder.is_symlink() or not folder.is_dir() or folder.name.startswith(".")
                    or (folder / "candidate.json").exists()):
                continue
            try:
                files = catalog._formal_files(folder, recursive=folder != flows)
                for path in files:
                    if path.resolve() == path:
                        yield "formal", str(folder.relative_to(flows)), path
            except _BAD_DATA:
                gaps.add("invalid_formal_suite")
                continue
    for path in sorted(candidates.glob("*/agent_cases/*/*.json")):
        suite = path.relative_to(candidates).parts[0]
        if not suite.startswith(".") and path.resolve() == path:
            yield "agent", suite, path


def _catalog(flows, candidates, app, gaps):
    # A promoted script and its exploration share one entry and one set of run IDs.
    entries = {}
    for source, suite, path in _sources(flows, candidates, gaps):
        try:
            data = _read(path)
            if not data.get("app") or _flow_case_errors(data, "history"):
                gaps.add("invalid_" + source + "_case")
                continue
            if data.get("app") != app:
                continue
            agent = source == "agent"
            if agent != (data.get("source") == "agent") or agent != ("agent_metadata" in data):
                continue
            revision = content_digest(_formal_case(data) if agent else data)
            item = TestCase.from_mapping(data)
            origin = {"source": source, "path": str(path),
                      "case_file": str(path.relative_to((candidates if agent else flows) / suite))}
            if agent:
                meta = data["agent_metadata"]
                version = meta["version"]
                if (type(version) is not int or version < 1 or meta.get("review_status") == "rejected"
                        or meta.get("exploration_result") != "PASS"
                        or meta.get("generated_revision") != revision
                        or not isinstance(meta.get("run_ids"), list)
                        or not any(isinstance(r, str) and _RUN.fullmatch(r) for r in meta["run_ids"])):
                    continue
                origin.update(version=version, approved=meta.get("review_revision") == revision
                              and meta.get("review_status") == "approved")
            key = (suite, item.id, revision)
            entry = entries.setdefault(key, {"case": item, "sources": [], "runs": [], "explorations": set()})
            if agent:
                entry["agent"] = meta
            entry["sources"].append(origin)
        except _BAD_DATA:
            gaps.add("invalid_" + source + "_case")
            continue
    return entries


def _covered(case, report, directory):
    required = {g["id"] for g in case_goals(case) if isinstance(g, dict)}
    results = report.get("goal_results") or []
    trace_keys = None
    for goal in results:
        refs = goal.get("evidence")
        if goal.get("result") != "PASS" or not isinstance(refs, list) or not refs:
            return False
        for ref in refs:
            if ref.startswith("agent-trace.jsonl#"):
                if trace_keys is None:
                    trace = directory / "agent-trace.jsonl"
                    if trace.is_symlink() or not report.get("handoff_id"):
                        return False
                    with trace.open(encoding="utf-8") as stream:
                        rows = (json.loads(line) for line in stream if line.strip())
                        trace_keys = {o[0] for o in trace_observations(rows, report["run_id"], report["handoff_id"])}
                if ref not in trace_keys:
                    return False
            elif (Path(ref).name != ref or not ref.endswith(".json")
                  or (directory / ref).is_symlink() or not (directory / ref).is_file()):
                return False
        required.discard(goal["id"])
    return not required


def _evidence(entries, reports, exclude_run, gaps):
    """Count completed independent attempts once. Recovery is separate evidence."""
    for path in sorted(reports.glob("run_*/run.json")):
        run_id = path.parent.name
        if run_id == exclude_run or not _RUN.fullmatch(run_id) or path.parent.is_symlink():
            continue
        try:
            run = _read(path)
            if run.get("run_id") != run_id or run.get("result") not in {"PASS", "FAIL", "BLOCKED", "UNKNOWN"}:
                continue
            if not run.get("suite") or not run.get("case_id"):
                gaps.add("unversioned_report")
                continue
            key = (run["suite"], run["case_id"], run.get("case_revision"))
            entry = entries.get(key)
            replay = run.get("source") == "agent"
            same_version = (entry and any(s["source"] == run.get("source") for s in entry["sources"])
                            and (not replay or run.get("agent_version") == entry["agent"]["version"]))
            # A handoff marks the original script incomplete even if recovery later passed.
            if run.get("handoff_id"):
                if same_version:
                    entry["runs"].append((run_id, "handoff"))
                saved = run.get("agent_case") or {}
                dest = entries.get((*key[:2], saved.get("revision")))
                if (dest and saved.get("saved") is True and run["result"] == "PASS"
                        and run["status"] == "completed" and (run.get("host_assertion") or {}).get("passed") is True
                        and run_id in dest.get("agent", {}).get("run_ids", [])
                        and saved.get("version") == dest["agent"]["version"] and _covered(dest["case"], run, path.parent)):
                    dest["explorations"].add(run_id)
            elif not same_version:
                continue
            elif run["result"] == "FAIL":
                entry["runs"].append((run_id, "failed"))
            elif (run["result"] == "PASS" and run["status"] == "completed"
                  and (not replay or run.get("independent_replay") == "passed")
                  and _covered(entry["case"], run, path.parent)):
                entry["runs"].append((run_id, "passed"))
                if replay:
                    entry["replayed"] = True
        except _BAD_DATA:
            gaps.add("invalid_report")
            continue


def _stats(entry):
    runs = entry["runs"]
    total = len(runs)
    success = [rid for rid, result in runs if result == "passed"]
    failures = [rid for rid, result in runs if result != "passed"]
    passed = len(success)
    return {"attempts": total, "passed": passed, "handoffs": sum(r[1] == "handoff" for r in runs),
            "success_rate": round(passed / total, 4) if total else None,
            "last_pass_run": success[-1] if success else None,
            "last_incomplete_run": failures[-1] if failures else None,
            "exploration_passes": len(entry["explorations"]),
            "exploration_run_ids": sorted(entry["explorations"])[-2:]}


def load_history(*, app=DEFAULT_APP, flows=None, candidates=None, reports=None, exclude_run=""):
    """One local scan shared by route ranking and per-risk analysis."""
    gaps = set()
    entries = {}
    try:
        flows = Path(flows or PROJECT / "学什么测试用例仓库/flows").resolve()
        candidates = Path(candidates or flows.parent / "candidate_cases").resolve()
        reports = Path(reports or PROJECT / "reports/orchestrator").resolve()
        for name, root in (("formal", flows), ("agent", candidates), ("reports", reports)):
            if not root.is_dir():
                gaps.add(name + "_unavailable")
        entries = _catalog(flows, candidates, app, gaps)
        _evidence(entries, reports, exclude_run, gaps)
    except _BAD_DATA:
        gaps.add("history_read_error")
    eligible = {}
    for key, entry in entries.items():
        stats = _stats(entry)
        formal = any(o["source"] == "formal" for o in entry["sources"])
        agent_eligible = bool(entry.get("replayed") or (entry["explorations"] and not stats["attempts"]
                              and entry["agent"].get("replay_status") != "failed"))
        if not formal and not agent_eligible:
            continue
        if not agent_eligible:
            entry["sources"] = [s for s in entry["sources"] if s["source"] == "formal"]
        entry["stats"] = stats
        entry["status"] = ("independent_pass" if stats["passed"] else "needs_review" if stats["attempts"]
                           else "exploration_pass" if agent_eligible else "formal_unverified")
        eligible[key] = entry
    return eligible, sorted(gaps)


def _steps(case, *, limit=5):
    """Project only navigation and assertions. Never forward arbitrary tool arguments."""
    for index, step in enumerate(case.steps, 1):
        if step.tool not in {"tap", "scroll", "swipe", "back", "look"}:
            continue
        item = {"index": index, "tool": step.tool}
        if step.expect_change is not None:
            item["expect_change"] = step.expect_change
        if step.match_mode == "exact":
            item["match_mode"] = "exact"
        if step.screen_size and re.fullmatch(r"\d{2,5}x\d{2,5}", step.screen_size):
            item["screen_size"] = step.screen_size
        if step.tool == "tap":
            t = step.args.get("target")
            if not isinstance(t, dict):
                continue
            name = _label(t.get("text") or t.get("label"))
            if name:
                item["target"] = name
            elif "x" in t and "y" in t:
                item["requires_relocation"] = True
            else:
                continue
        if step.tool in {"scroll", "swipe"}:
            direction = step.args.get("direction")
            if direction in ("up", "down", "left", "right"):
                item["direction"] = direction
            elif all(isinstance(step.args.get(k), (float, int)) for k in ("x0", "y0", "x1", "y1")):
                dx, dy = (step.args[k+"1"] - step.args[k+"0"] for k in ("x", "y"))
                item["finger_direction"] = ("up" if dy < 0 else "down") if abs(dy) > abs(dx) else (
                    "left" if dx < 0 else "right")
            item["max_scrolls"] = step.max_scrolls
            if index < len(case.steps) and case.steps[index].tool == "look":
                checks = [v for v in map(_label, case.steps[index].expect_text) if v]
                if checks:
                    item["find"] = checks[:5]
        checks = [_label(v) for v in step.expect_text]
        if any(checks):
            item["expect_text"] = [v for v in checks if v][:limit]
        yield item


def _rank(key, entry, query, focus, context, case_id, suite):
    folder, identity, revision = key
    case = entry["case"]
    steps = list(_steps(case))
    targets = [s["target"] for s in steps if s.get("target")]
    if not targets:
        return None
    title = _label(case.title)
    final = [v for v in map(_label, case.final_expect_text) if v][:5]
    terms = _terms(" ".join([folder, title, identity, *targets, *final,
                             *(v for s in steps for v in s.get("expect_text", []))]))
    matched = terms & query
    targeted = terms & focus
    shared = terms & context
    same = identity == case_id
    if not (matched or targeted or same or len(shared) >= 2 or (suite and folder == suite and shared)):
        return None
    stats = entry["stats"]
    passed, attempts = stats["passed"], stats["attempts"]
    formal = any(o["source"] == "formal" for o in entry["sources"])
    # Laplace smoothing prevents a single success from receiving a perfect score.
    reliability = (passed + 1) / (attempts + 2)
    score = (min(len(matched), 12) * 2 + min(len(targeted), 6) * 6 + min(len(shared), 6)
             + 14 * same + 4 * (folder == suite) + 3 * formal
             + 24 * (reliability - .5) + 5 * bool(passed) + 2 * bool(entry["explorations"]))
    # Center a bounded navigation excerpt around the most relevant action.
    def relevance(pair):
        pos, step = pair
        words = _terms(" ".join([step.get("target", ""), *step.get("expect_text", [])]))
        return (len(words & focus), len(words & query), len(words & context), step["tool"] == "tap", pos)
    center = max(enumerate(steps), key=relevance)[0]
    start = max(0, min(center - 6, len(steps) - 10))
    window = steps[start:start+10]
    return {"id": identity, "title": title, "suite": folder, "app": case.app,
            "case_revision": revision, "sources": entry["sources"], "score": round(score, 3),
            "stats": stats, "status": entry["status"],
            "final_expect_text": final,
            "route": targets[:18], "step_range": [window[0]["index"], window[-1]["index"]],
            "steps": window, "matched_terms": sorted(targeted or matched or shared)[:10]}


def _segments(steps):
    """Keep the actual search chain. Never infer a direct link across an omitted action."""
    chain = []
    for step in steps:
        if chain and step["index"] != chain[-1]["index"] + 1:
            chain = []
        if step.get("target"):
            if chain and len(chain) < 10:
                yield chain + [step]
            chain = [step]
        elif chain and step["tool"] in {"look", "scroll", "swipe"}:
            chain.append(step)
        else:
            chain = []


def _common(matches, entries):
    # Count distinct formal cases, not the number of revisions of a single case.
    groups = defaultdict(dict)
    for match in matches:
        if not any(s["source"] == "formal" for s in match["sources"]):
            continue
        key = (match["suite"], match["id"], match["case_revision"])
        for segment in _segments(_steps(entries[key]["case"])):
            pair = tuple(normalize(s["target"]) for s in (segment[0], segment[-1]))
            if pair[0] != pair[1]:
                example = {k: match[k] for k in ("suite", "id", "case_revision", "status")}
                groups[pair].setdefault(key[:2], dict(example, steps=segment))
    return [{"from": pair[0], "to": pair[1], "case_count": len(items),
             "example": next(iter(items.values()))}
            for pair, items in sorted(groups.items(), key=lambda p: (-len(p[1]), p[0]))
            if len(items) > 1][:8]


def search_history(query, *, app=DEFAULT_APP, flows=None, candidates=None, reports=None,
                   focus="", context="", case_id="", suite="", exclude_revision="", exclude_run="", limit=5):
    """Rebuild a small local index per query. Missing history must not block a run."""
    entries, _ = load_history(app=app, flows=flows, candidates=candidates, reports=reports,
                              exclude_run=exclude_run)
    return rank_history(entries, query, focus=focus, context=context, case_id=case_id, suite=suite,
                        exclude_revision=exclude_revision, limit=limit)


def rank_history(entries, query, *, focus="", context="", case_id="", suite="", exclude_revision="", limit=5):
    empty = {"matches": [], "common_behaviors": []}
    try:
        matches = []
        current = None
        words, priority, extra = _terms(query), _terms(focus), _terms(context[:16000])
        for key, entry in entries.items():
            try:
                match = _rank(key, entry, words, priority, extra, case_id, suite)
                if key[2] == exclude_revision:
                    # Previous evidence for this very script is not an alternative path.
                    if match and key[:2] == (suite, case_id) and (entry["runs"] or entry["explorations"]):
                        current = match
                    continue
                if match:
                    matches.append(match)
            except _BAD_DATA:
                continue
        matches.sort(key=lambda m: (-m["score"], m["suite"], m["id"], m["case_revision"]))
        result = {"matches": matches[:max(1, min(limit, 10))], "common_behaviors": _common(matches, entries)}
        if current:
            result["current_version"] = current
        return result
    except _BAD_DATA:
        return empty


def main(argv=None):
    parser = argparse.ArgumentParser(description="离线检索正式用例和成功的 Agent 探索路径")
    parser.add_argument("--query", required=True)
    parser.add_argument("--app", default=DEFAULT_APP)
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument("--case-root", type=Path)
    parser.add_argument("--candidate-root", type=Path)
    parser.add_argument("--reports-root", type=Path)
    args = parser.parse_args(argv)
    result = search_history(args.query, app=args.app, flows=args.case_root, candidates=args.candidate_root,
                            reports=args.reports_root, limit=args.limit)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0
