"""M4 offline compiler. All outputs are new artifacts, never edits to the case tree."""
import argparse
from collections import Counter
import json
from pathlib import Path
import re
from uuid import uuid4

import yaml

from platforms.ios.bindings import POLICY
from .proof import collect
from .requirements import compile_rules, digest, proposals
from .schema import Invalid, fields, load, read, require


STATUS = {"MISSING": "缺数据", "BLOCKED": "阻塞", "FAIL": "失败", "PASS": "通过"}


def matrix(row, builds, reviews, flows, evidence):
    bid = row["id"]
    flow = flows.get(row["case"])
    review = reviews["reviewed"].get(bid)
    if review:
        fields(review, ["revision", "reviewer", "write"])
        require(isinstance(review["reviewer"], str) and review["reviewer"].strip()
                and review["write"] == row["write"], f"{bid}: 缺少评审人或写入未确认")
    approved = (review and review["revision"] == row["revision"]) or (
        row["proof"] is not None and reviews["published"].get(bid) == row["revision"])
    row["reviewed"] = bool(approved and not row["conflict"] and row["origin"] == "明确要求")
    row["results"] = {}
    for platform in builds:
        if platform not in row["platforms"] or row["origin"] == "推测":
            continue
        mapped = bool(flow and row["proof"] and platform in flow.document["platforms"])
        adapted = mapped and platform == "ios"
        record = evidence.get((platform, row["case"], row["proof"])) if adapted and row["reviewed"] else None
        state = (STATUS[record["state"]] if record else "手测" if row["manual"] else
                 "未适配" if not adapted else "未执行")
        row["results"][platform] = dict(designed=row["reviewed"], status=state, evidence=record)


def score(rows, builds):
    def count(items):
        states = Counter(r["status"] for r in items)
        return dict(total=len(items), designed=sum(r["designed"] for r in items),
                    passed=states["通过"], states=dict(states))

    results = {p: count([r["results"][p] for r in rows if p in r["results"]]) for p in builds}
    results["合计"] = count([s for r in rows for s in r["results"].values()])
    both = [r["results"] for r in rows if len(r["results"]) == 2]
    results["双端共同"] = dict(total=len(both), passed=sum(
        all(s["status"] == "通过" for s in pair.values()) for pair in both))
    return results


def changes(rows, previous, traces):
    old = {r["id"]: r for r in previous}
    current = {r["id"]: r for r in rows}
    delta = []
    for key in sorted(old.keys() | current.keys()):
        before, after = old.get(key), current.get(key)
        if before and after and before["revision"] == after["revision"]:
            continue
        affected = sorted({r["case"] for r in (before, after) if r})
        delta.append(dict(id=key, change="新增" if not before else "删除" if not after else "修改",
                          cases=affected, traces=sorted({t for cid in affected for t in traces.get(cid, [])}),
                          before=before and before["revision"], after=after and after["revision"]))
    return delta


def trace_index(reports):
    index = {}
    for path in reports.glob("*/traces/candidates/*.json"):
        data = json.loads(path.read_text())
        for cid, *_ in data["scope"]["cases"]:
            index.setdefault(cid, []).append(path.stem)
    return index


def add_material(suites, material):
    for value in material:
        sid, kind, filename = value.split(":", 2)
        require(sid in suites and kind in ("prd", "figma", "code", "defect", "exploration"),
                "补充资料格式：套件:prd|figma|code|defect|exploration:已授权本地文本")
        path = Path(filename)
        require(path.is_file() and path.stat().st_size <= 2_000_000, "资料不可读或过大")
        content = path.read_text()
        group = suites[sid]
        group["references"].append(dict(type=kind, revision=digest(content), status="本地导入"))
        for n, line in enumerate(content.splitlines(), 1):
            if line.strip() and not re.search(r"密码|地址|token|secret|cookie|https?://|\d{7}", line, re.I):
                group["unlinked"].append(dict(line=n, type=kind, text=line.strip()[:240]))


def fraction(n, total):
    return f"{n}/{total} ({n/total:.1%})" if total else "—"


def markdown(report):
    builds = report["builds"]
    lines = ["# 学什么 · 规则覆盖报告", "", "范围：本次导入的业务分支。设计按已发布映射或有效评审统计；实测只认匹配版本的完整通过记录。",
             "每个平台、分支取传入证据中最新的有效结果。推测与未关联资料不计分。未适配和无人覆盖可以同时存在。", "",
             "| 业务 | 平台 / 构建 | 设计 | 实测通过 |", "|---|---|---:|---:|"]
    for name, scores in report["scores"].items():
        for key, stats in scores.items():
            if key == "双端共同" and not stats["total"]:
                continue
            designed = fraction(stats["designed"], stats["total"]) if "designed" in stats else "—"
            platform = f"{key} / {builds[key]}" if key in builds else key
            lines.append(f"| {name} | {platform} | {designed} | {fraction(stats['passed'], stats['total'])} |")
    lines += ["", "## 需要评审", ""]
    for r in report["rows"]:
        source = f"requirements/{r['suite']}/test-plan.md:" + ",".join(str(v["line"]) for v in r["sources"].values())
        if r["conflict"]:
            lines.append(f"- 冲突 · {r['id']}：{r['conflict']}（{source}）。")
        if r["code"] and not r["code"]["found"]:
            lines.append(f"- 缺口 · {r['case']} · {r['condition']}：现有脚本未找到 {r['code']['marker']} 调用，需补核该入口。")
        if r["origin"] == "推测":
            lines.append(f"- 推测 · {r['action']}？待业务确认。")
    lines += ["", "## 运行状态", ""]
    for platform in builds:
        total = report["scores"]["全部"][platform]
        counts = total["states"]
        lines.append(f"- {platform}：" + "，".join(f"{k} {counts.get(k, 0)}" for k in
                     ["通过", "失败", "阻塞", "缺数据", "未执行", "未适配", "手测"])
                     + f"；无人覆盖 {total['total']-total['designed']}。")
    runs = {s["evidence"]["run"] for r in report["rows"] for s in r["results"].values() if s["evidence"]}
    lines.extend(f"- 运行证据：{run}" for run in sorted(runs))
    lines.extend(f"- 已排除：{note}" for note in report["ignored"])
    for sid, group in report["sources"].items():
        lines += ["", "## " + group["title"], "",
                  "| 分支 | 类型 | 条件 / 操作 | 设计 | " + " | ".join(builds) + " |",
                  "|---|---|---|---|" + "---|" * len(builds)]
        for r in report["rows"]:
            if r["suite"] != sid or not r["results"]:
                continue
            statuses = " | ".join(r["results"].get(p, {}).get("status", "不适用") for p in builds)
            action = r["action"] + (" · " + r["condition"] if r["condition"] and r["condition"] not in r["action"] else "")
            lines.append(f"| [{r['id']}](candidates/{r['id']}.yaml) | {r['kind']} | {action} | "
                         f"{r['case'] if r['reviewed'] else '无人覆盖'} | {statuses} |")
        lines += ["", f"未关联资料 {len(group['unlinked'])} 条，详见 [待梳理资料](intake.yaml)。"]
        for item in group["proposals"]:
            lines.append(f"- [{item['origin']} · {item['case'] or item['id']}](intake/{item['id']}.yaml)")
    delta = report["changes"]
    lines += ["", "## 修订影响", "", "首次建立基线。" if delta is None else f"变化 {len(delta)} 个分支。"]
    for item in delta or []:
        lines.append(f"- {item['change']} {item['id']}：{', '.join(item['cases'])}，关联 {len(item['traces'])} 条轨迹。")
    lines += ["", "[数据清单](data.yaml) · [分支、来源与版本差异](coverage.json)"]
    return "\n".join(lines) + "\n"


def save(report, directory):
    drafts = directory / "candidates"
    drafts.mkdir(parents=True, exist_ok=False)

    def write(path, value):
        path.write_text(yaml.safe_dump(value, allow_unicode=True, sort_keys=False, width=120))

    data = {}
    for r in report["rows"]:
        draft = {k: v for k, v in r.items() if k != "results"}
        draft["executable"] = False
        draft["checks"] = [] if not r["expect"] else r["expect"].split("；")
        draft["policy"] = ["同一会话逐层返回并核对", "禁止重启和重复未决写入",
                           "最多提交一次，需评审和适配" if r["write"] == "submit_once" else "禁止提交"]
        write(drafts / (r["id"] + ".yaml"), draft)
        fixture = data.setdefault(r["fixture"], dict(requirement=r["data"], branches=[], independent=[]))
        fixture["branches"].append(r["id"])
        if r["write"] == "submit_once":
            fixture["independent"].append(r["id"])
    write(directory / "data.yaml", data)
    intake = directory / "intake"
    intake.mkdir()
    for group in report["sources"].values():
        for proposal in group["proposals"]:
            write(intake / (proposal["id"] + ".yaml"), proposal)
    write(directory / "intake.yaml", report["sources"])
    (directory / "coverage.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    (directory / "report.md").write_text(markdown(report))


def generate(root, reports, builds, events, previous=None, material=()):
    flows = load(root, "ios", {"ios": POLICY})
    suites = compile_rules(root, flows)
    add_material(suites, material)
    reviews = read(root / "reviews.yaml")
    fields(reviews, ["published", "reviewed"])
    evidence, ignored = collect(events, builds, flows, POLICY[0])
    rows, scores = [], {}
    for sid, group in suites.items():
        group["proposals"] = list(proposals(sid, group["unlinked"]))
        branches = group.pop("rows")
        for row in branches:
            matrix(row, builds, reviews, flows, evidence)
        scores[group["title"]] = score(branches, builds)
        rows.extend(branches)
    scores["全部"] = score(rows, builds)
    delta = None if not previous else changes(rows, json.loads(previous.read_text())["rows"], trace_index(reports))
    return dict(builds=builds, scores=scores, sources=suites, rows=rows, changes=delta, ignored=ignored)


def main(base, args):
    parser = argparse.ArgumentParser(description="M4 需求、候选与跨端覆盖报告")
    parser.add_argument("--cases", type=Path, default=base / "学什么测试用例仓库")
    parser.add_argument("--reports", type=Path, default=base / "reports")
    parser.add_argument("--build", required=True, help="iOS 构建号")
    parser.add_argument("--android-build", default="待指定")
    parser.add_argument("--events", type=Path, action="append", default=[])
    parser.add_argument("--previous", type=Path, help="上次生成的 coverage.json")
    parser.add_argument("--material", action="append", default=[], help="套件:资料类型:本地文本")
    opts = parser.parse_args(args)
    try:
        output = opts.reports.resolve() / "coverage" / uuid4().hex
        require(not output.resolve().is_relative_to(opts.cases.resolve()), "报告不能写入用例仓库")
        report = generate(opts.cases, opts.reports, {"ios": opts.build, "android": opts.android_build},
                          opts.events, opts.previous, opts.material)
        save(report, output)
    except (Invalid, OSError, ValueError, KeyError, TypeError) as exc:
        parser.error(str(exc))
    print(output / "report.md")
    return 0
