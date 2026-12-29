"""Build one local analysis context from Feishu PRD and Git changes.

This module is the hand-off point for Codex. It gathers the two existing
readers into one JSON file and records enough provenance for a reviewer to
trace a candidate case back to its PRD and code inputs. It does not call a
model and it never writes formal flows.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from .change_reader import GitChangeReader
from .history import DEFAULT_APP, load_history, rank_history
from .impact import add_impact_args, analyze, read_with_impact
from .impact_history import correlate
from .regression import build_plan
from .prd_reader import (
    DEFAULT_CACHE_DIR,
    DEFAULT_DOMAIN,
    DEFAULT_PATH,
    DEFAULT_SPACE_NAME,
    FeishuPrdReader,
)


class ContextBuildError(RuntimeError):
    """Raised when an analysis context cannot be assembled."""


@dataclass
class AnalysisContext:
    schema_version: str
    generated_at: str
    prd: dict[str, Any]
    git: dict[str, Any]
    analysis_contract: dict[str, Any] = field(default_factory=dict)
    history: dict[str, Any] = field(default_factory=dict)
    impact: dict[str, Any] = field(default_factory=dict)
    impact_cache: dict[str, Any] = field(default_factory=dict)
    impact_history: dict[str, Any] = field(default_factory=dict)
    regression_plan: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _load_json(path: str | Path, label: str) -> dict[str, Any]:
    try:
        value = json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise ContextBuildError(f"无法读取{label} JSON：{path}") from exc
    if not isinstance(value, dict):
        raise ContextBuildError(f"{label} JSON 顶层必须是对象：{path}")
    if value.get("ok") is False:
        raise ContextBuildError(f"{label}读取失败：{value.get('error', 'unknown error')}")
    data = value.get("data", value)
    if not isinstance(data, dict):
        raise ContextBuildError(f"{label} JSON 缺少对象形式的 data：{path}")
    return data


def _prd_summary(data: dict[str, Any]) -> dict[str, Any]:
    documents = list(data.get("documents", []))
    return {
        "space_id": data.get("space_id"),
        "space_name": data.get("space_name"),
        "requested_path": data.get("requested_path", []),
        "resolved_path": data.get("resolved_path", []),
        "root_node_token": data.get("root_node_token"),
        "fetched_at": data.get("fetched_at"),
        "document_count": len(documents),
        "documents": documents,
        "skipped": data.get("skipped", []),
    }


def _git_summary(data: dict[str, Any]) -> dict[str, Any]:
    files = list(data.get("changed_files", []))
    return {
        "repository": data.get("repository"),
        "scope": data.get("scope"),
        "base_ref": data.get("base_ref"),
        "head_ref": data.get("head_ref"),
        "head_commit": data.get("head_commit"),
        "base_commit": data.get("base_commit"),
        "merge_base": data.get("merge_base"),
        "generated_at": data.get("generated_at"),
        "commit_count": len(data.get("commits", [])),
        "commits": data.get("commits", []),
        "changed_file_count": len(files),
        "ignored_generated_files": data.get("ignored_generated_files", 0),
        "source_file_count": sum(1 for item in files if item.get("is_source_candidate")),
        "source_file_with_content_count": sum(
            1 for item in files if item.get("content") is not None
        ),
        "changed_files": files,
    }


def build_context(*, prd_data: dict[str, Any], git_data: dict[str, Any],
                  app: str = DEFAULT_APP, history_options=None) -> AnalysisContext:
    documents = prd_data.get("documents", [])
    titles = " ".join(str(d.get("title", "")) for d in documents)
    details = " ".join(str(d.get("content", ""))[:8000] for d in documents)
    files = " ".join(str(f.get("path", "")) for f in git_data.get("changed_files", [])[:50])
    impact = git_data.get("impact") or analyze(git_data)
    options = dict(history_options or {})
    lookup = {key: options.pop(key) for key in ("flows", "candidates", "reports", "exclude_run") if key in options}
    entries, gaps = load_history(app=app, **lookup)
    history = rank_history(entries, titles, context=files + " " + details, **options)
    impact_history = correlate(impact, entries, gaps)
    return AnalysisContext(
        schema_version="phase5.analysis-context.v1",
        generated_at=datetime.now(timezone.utc).isoformat(),
        prd=_prd_summary(prd_data),
        git=_git_summary(git_data),
        history=history,
        impact=impact,
        impact_cache=git_data.get("impact_cache") or {"status": "offline"},
        impact_history=impact_history,
        regression_plan=build_plan(impact, impact_history, app),
        analysis_contract={
            "purpose": "为 Codex 评估需求变更、生成候选测试用例提供本地资料",
            "rules": [
                "区分 PRD 明确要求、源码现状、历史事实和推测",
                "核对 impact 的受影响页面、完整源码、原有交互、上下游引用和复用方，结合变更判断回归风险。按 path、line 和 snapshot 回查证据，桥接候选和静态引用需核实，gaps 中的缺口不得视为无风险",
                "按 impact_history.risks 的 risk_index 回查 impact.risks，按 ref 核对历史版本、步骤和执行记录。区分已写的操作断言、仅有入口或动作、待核实项和未找到证据的风险。单个断言不能代表整项风险已覆盖",
                "在 PRD 主流程之外，根据 regression_plan.cases 核实同页原功能和调用方，合并重复场景，为适用的缺口补写候选 JSON 或扩充原用例。清单 cases[].regression_ids 关联草案编号，审核表注明操作、结果断言和返回后的状态",
                "结合 regression_plan.review 及资料缺口核实适用性。缺少可靠操作或可观察预期时写明人工检查步骤或待确认原因。用 candidates validate --context 复核本次候选，不能用历史记录抵消本次缺口",
                "编写前核对 history.common_behaviors 和 history.matches，按当前 PRD 与源码适配查找步骤及断言，在审核表注明采纳来源、版本和差异",
                "历史动作仅供参考，禁止照搬课程数据、账号、坐标和临时定位。历史执行结论不能替代本次验证",
                "用例默认省略 look.args.ocr，由执行器按需识别。保留明确的业务文案、滑动步骤和落地页断言，不把 o1 等临时 OCR 引用写入定位参数。",
                "推测不得直接成为验收标准",
                "每条候选用例应能追溯到 PRD 文档或代码变更依据",
                "每个需求必须生成一个候选目录，目录名称根据需求文档标题设置，清单设置 layout_version=2，按英文 id 保留固定 case_number，在 cases/ 内按 TC001_标题.json 命名。agent_cases/ 单独保存探索结果，不写入清单",
                "每个需求目录必须提供一份按用例顺序编写的 Markdown 说明，覆盖目标、前置条件、步骤、预期结果、测试数据、依据、回归范围、风险和缺口",
                "候选用例先进入人工审核，不直接写入正式 flows",
                "资料不足时标记缺口，不通过换对象或跳过步骤制造通过",
            ],
            "next_output": {
                "format": "candidate-suite.v1",
                "directory": "学什么测试用例仓库/candidate_cases/<requirement-directory>/",
                "required_files": ["candidate.json", "cases/<case_number>_<title>.json", "test-plan.md"],
                "markdown_file": "test-plan.md",
                "required_review_status": "approved",
            },
        },
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="合并 PRD 和 Git 变更为 Codex 分析上下文")
    parser.add_argument("--prd-json", help="已有 PRD 读取 JSON。提供后不访问飞书")
    parser.add_argument("--app", default=DEFAULT_APP, help="限定历史检索的 App bundle ID")
    parser.add_argument("--git-json", help="已有 Git 读取 JSON。提供后不读取 Git")
    parser.add_argument("--space", default=DEFAULT_SPACE_NAME)
    parser.add_argument("--prd-path", default=DEFAULT_PATH)
    parser.add_argument("--prd-keywords", default="")
    parser.add_argument("--prd-limit", type=int, default=10)
    parser.add_argument("--prd-refresh", action="store_true")
    parser.add_argument("--prd-cache-dir", default=str(DEFAULT_CACHE_DIR))
    parser.add_argument("--domain", default=DEFAULT_DOMAIN)
    parser.add_argument("--repo", default=".")
    parser.add_argument("--base")
    parser.add_argument("--head")
    add_impact_args(parser)
    parser.add_argument("--output", required=True)
    parser.add_argument("--pretty", action="store_true")
    return parser


def _read_prd(args: argparse.Namespace) -> dict[str, Any]:
    if args.prd_json:
        return _load_json(args.prd_json, "PRD")
    keywords = [item.strip() for item in args.prd_keywords.split(",") if item.strip()]
    result = FeishuPrdReader(domain=args.domain, cache_dir=args.prd_cache_dir).read_folder(
        space=args.space,
        path=args.prd_path,
        keywords=keywords,
        limit=args.prd_limit,
        refresh=args.prd_refresh,
    )
    return result.to_dict()


def _read_git(args: argparse.Namespace) -> dict[str, Any]:
    if args.git_json:
        if args.h5_repo or args.h5_head:
            raise ContextBuildError("--git-json 仅合并已保存资料，补充 H5 请先运行 knowledge impact")
        if args.impact_refresh:
            raise ContextBuildError("--git-json 不读取 Git，刷新影响分析请指定 --repo")
        return {**_load_json(args.git_json, "Git"), "impact_cache": {"status": "offline"}}
    return read_with_impact(GitChangeReader(args.repo), args)


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        context = build_context(prd_data=_read_prd(args), git_data=_read_git(args), app=args.app)
    except (ContextBuildError, RuntimeError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        return 2
    output = Path(args.output).expanduser()
    output.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(
        {"ok": True, "data": context.to_dict()},
        ensure_ascii=False,
        indent=2 if args.pretty else None,
    )
    output.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
