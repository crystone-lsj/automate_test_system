"""Compile local requirements into review-only branch proposals."""
from hashlib import sha256
import json
import re

from .catalog import catalog
from .schema import fields, names, read, require


def digest(data):
    return sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def locate(lines, prefix):
    hits = [(i, line) for i, line in enumerate(lines, 1) if line.startswith(prefix)]
    require(len(hits) == 1, f"需求定位缺失或不唯一：{prefix}")
    i, text = hits[0]
    return dict(line=i, text=text)


def conflict(test, refs, flow):
    if not test or test["contains"] not in refs[test["source"]]["text"]:
        return None
    if "other" in test:
        disagrees = test["alternative"] in refs[test["other"]]["text"]
    else:
        disagrees = flow and test["rejects"] in flow.document["acceptance"]["reject"]
    return test["reason"] if disagrees else None


def inspect_case(root, suite, cid, marker):
    # Read legacy implementation as source evidence only. Never import its account module.
    path = root / "cases" / (suite + ".mjs")
    blocks = path.read_text().split("scenario('")
    block = next((s for s in blocks if s.startswith(cid + "'")), "")
    return dict(path=str(path.relative_to(root)), marker=marker,
                found=("page." + marker) in block)


def compile_suite(root, suite, cases, flows, fixtures):
    spec = read(root / "rules" / (suite + ".yaml"))
    fields(spec, "title scope platforms sources branches".split(), ["common", "default_case"])
    directory = root / "requirements" / suite
    lines = (directory / "test-plan.md").read_text().splitlines()
    refs = {k: locate(lines, v) for k, v in spec["sources"].items()}
    goals_file = directory / "goals.json"
    goals = json.loads(goals_file.read_text()) if goals_file.exists() else {}
    remote = directory / "sources.json"
    references = [dict(type=r["type"], revision=r.get("revision"), status="仅登记")
                  for r in json.loads(remote.read_text())] if remote.exists() else []
    rows = []
    for item in spec["branches"]:
        fields(item, ["id", "kind", "refs", "action"],
               "case variants fixture expect write proof compare inspect inferred platforms basis manual".split())
        cid = item.get("case", spec.get("default_case"))
        require(cid in cases, f"{cid}: 不在迁移台账")
        flow = flows.get(cid)
        sources = {k: refs[k] for k in names(spec.get("common", []) + item["refs"])}
        target = goals.get("cases", {}).get(cid)
        if target:
            sources[cid] = locate(lines, "| " + cid.upper() + " |")
        platforms = names(item.get("platforms", spec["platforms"]))
        require(set(platforms) <= {"ios", "android"} and
                (len(platforms) == 2 or item.get("basis") in sources), "排除平台必须有来源依据")
        inferred = item.get("inferred", False)
        require(item["kind"] in "数据 正向 拒绝 边界 返回 重复 中断".split()
                and type(item.get("manual", False)) is bool
                and isinstance(item["action"], str) and item["action"].strip()
                and type(inferred) is bool and inferred == ("expect" not in item)
                and (inferred or isinstance(item["expect"], str) and item["expect"].strip())
                and item.get("write", "none") in ("none", "submit_once"), "草案动作、类型、断言或写入无效")
        reason = conflict(item.get("compare"), sources, flow)
        proof = item.get("proof")
        if proof:
            require(flow and flow.suite == suite and cid == "science-diagnosis-service"
                    and proof in ("eligible", "later_course", "alternate_mode", "dialog")
                    and not (inferred or reason or "write" in item or "variants" in item),
                    "该分支没有已发布的检查路径")
        if "variants" in item:
            names(list(item["variants"]))
            require(all(isinstance(v, str) and v.strip() for v in item["variants"].values()),
                    "分支入口必须有说明")
        for key, label in item.get("variants", {"": ""}).items():
            bid = item["id"] + ("." + key if key else "")
            fixture = item.get("fixture", key)
            require(fixture in fixtures, f"{bid}: 未知数据")
            code = inspect_case(root, suite, cid, item["inspect"][key]) if "inspect" in item else None
            proposal = dict(id=bid, suite=suite, case=cid, platforms=platforms, kind=item["kind"],
                            origin="推测" if inferred else "明确要求", condition=label, fixture=fixture,
                            data=fixtures[fixture], goal=target, constraints=goals.get("constraints", []),
                            acceptance=[] if inferred else goals.get("acceptance", []),
                            action=item["action"].replace("{入口}", label),
                            expect=item.get("expect", "").replace("{入口}", label) or None,
                            write=item.get("write", "none"), manual=item.get("manual", False),
                            conflict=reason, proof=proof, code=code)
            revision = digest([proposal, {k: r["text"] for k, r in sources.items()}])
            rows.append(dict(**proposal, sources=sources, revision=revision))

    linked = {r["line"] for row in rows for r in row["sources"].values()}
    pending = [dict(line=i, text=line, type="plan") for i, line in enumerate(lines, 1)
               if i not in linked and spec["scope"] in line and not line.startswith(("#", "["))
               and "https://" not in line
               and not re.match(r"^\|\s*[^|]+\|\s*每次最多", line)]
    return dict(title=spec["title"], references=references, unlinked=pending, rows=rows)


def proposals(sid, entries):
    """Turn newly discovered rows into unscored questions, never runnable actions."""
    seen = set()
    for entry in entries:
        kind, line = entry["type"], entry["text"]
        cells = [s.strip() for s in line.strip("|").split("|")]
        table = len(cells) == 4 and re.fullmatch(r"[a-zA-Z]+-\d+", cells[0])
        action = cells[2] if table else line
        key = digest([sid, action, cells[3] if table else None])[:16]
        if key in seen:
            continue
        seen.add(key)
        yield dict(id="intake." + key, suite=sid, source=entry, executable=False,
                   origin={"code": "代码现状", "defect": "历史缺陷", "exploration": "探索发现"}.get(kind, "待评审资料"),
                   case=cells[0].lower() if table else None, action=action,
                   proposed_expect=cells[3] if table else None, write="待确认",
                   review=["明确适用端和数据条件", "核对预期、拒绝与中断分支", "确认业务写入及原断言"])


def compile_rules(root, flows):
    sets = {s["id"]: {c["id"] for c in s["cases"]} for s in catalog(root)}
    fixtures = read(root / "fixtures/coverage.yaml")
    suites = {}
    for path in sorted((root / "rules").glob("*.yaml")):
        require(path.stem in sets, f"{path.name}: 缺少套件")
        suites[path.stem] = compile_suite(root, path.stem, sets[path.stem], flows, fixtures)
    rows = [row for group in suites.values() for row in group["rows"]]
    names([r["id"] for r in rows])
    require(len({(r["fixture"], r["action"], r["expect"]) for r in rows}) == len(rows), "重复场景")
    proofs = [(r["case"], r["proof"]) for r in rows if r["proof"]]
    require(len(proofs) == len(set(proofs)), "重复证据映射")
    return suites
