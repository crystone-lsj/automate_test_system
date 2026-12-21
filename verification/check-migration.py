"""One-time M0 comparison against the original JS registry. Never run by the runner."""

import json
from pathlib import Path
import subprocess
import sys

import yaml


ROOT = Path(__file__).resolve().parents[1]
CASES = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "学什么测试用例仓库"


def require(condition, problem):
    if not condition:
        raise ValueError(problem)


def check_sample(path, case_id):
    flow = yaml.safe_load(path.read_text(encoding="utf-8"))
    require(flow["id"] == case_id, f"用例 ID 不一致：{path}")
    require(set(flow["allow"]) == {"navigate", "scroll", "back"}
            and "send_message" in flow["forbid"], "客服权限不符")
    nodes = flow["checkpoints"]
    require([node["id"] for node in nodes] == ["list", "detail", "dialog", "service", "returned"],
            "客服必经节点缺失或乱序")
    for prev, node in zip(nodes, nodes[1:]):
        require(node.get("require") == prev["id"], f"断开的节点：{node['id']}")
    require(nodes[1]["bind"]["original"] == ["course_title", "class_code"], "未绑定完整班级")
    require(nodes[3]["via"] == "diagnosis_dialog_service_button"
            and nodes[3]["expect"] == "service_ready", "客服入口或断言不符")
    require(set(nodes[-1]["expect"]) == {"same_course_and_class_as_original",
                                         "diagnosis_dialog_absent"}, "缺少返回复核")
    require(flow["fixture"]["on_exhausted"] == "blocked", "无可诊断课程时必须阻塞")


def main():
    ledger = yaml.safe_load((CASES / "migration.yaml").read_text(encoding="utf-8"))
    for name, repo in (("runner", ROOT), ("cases", CASES)):
        subprocess.run(["git", "merge-base", "--is-ancestor", ledger["baseline"][name], "HEAD"],
                       cwd=repo, check=True)
    # Read the exported order, including cases reordered at module initialization.
    registry = json.loads(subprocess.check_output([
        "node", "--input-type=module", "-e", """
        import {suites, explorationEntry} from './suites.mjs';
        console.log(JSON.stringify({
          ordered: suites.map(s => [s.id, s.cases.map(c => c.id)]),
          exploration: explorationEntry.id
        }));
        """], cwd=CASES, text=True))
    ordered = []
    targets = set()
    sample = "science-diagnosis-service"
    for suite, info in ledger["suites"].items():
        ids = []
        for case in info["cases"]:
            cid = case["id"]
            ids.append(cid)
            require(case["batch"] in {"A", "B", "C", "D"}
                    and all(case[k].strip() for k in ("data", "expect", "effects")),
                    f"缺少迁移信息：{cid}")
            target = ledger["target"].format(suite=suite, id=cid)
            require(target == f"flows/{suite}/{cid}.yaml", f"迁移路径错误：{target}")
            targets.add(target)
            if cid == sample:
                check_sample(CASES / target, cid)
        ordered.append([suite, ids])
    require(ordered == registry["ordered"], "迁移清单与注册表的套件、用例或顺序不一致")
    all_ids = [cid for _, ids in ordered for cid in ids]
    require(len(ordered) == 5 and len(all_ids) == len(set(all_ids)) == len(targets) == 34
            and sample in all_ids, "基线必须是 5 套件、34 条独立用例和目标路径")
    require([item["id"] for item in ledger["exploration"]] == [registry["exploration"]]
            and registry["exploration"] not in all_ids, "独立探索入口登记错误")
    print("两仓基线可追溯；5 套件、34 条用例和顺序一致；独立探索入口及客服草案检查通过。")


if __name__ == "__main__":
    main()
