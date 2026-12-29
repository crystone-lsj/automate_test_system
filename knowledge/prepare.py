"""Prepare a local PRD + Git analysis context for Codex.

The command is the small, high-level entry point for the daily workflow.  A
user supplies a PRD title, repository and optional branch names.  The command
finds likely PRDs in the preferred Feishu folder, falls back to the whole
knowledge space, and either returns a confirmation list or writes the normal
analysis-context JSON.  It never generates or promotes formal flows.
"""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import asdict
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Sequence

from .change_reader import GitChangeError, GitChangeReader
from .context_builder import build_context
from .history import DEFAULT_APP
from .impact import add_impact_args, read_with_impact
from .feishu_cli import FeishuCliError
from .prd_reader import (
    DEFAULT_CACHE_DIR,
    DEFAULT_DOMAIN,
    DEFAULT_PATH,
    DEFAULT_SPACE_NAME,
    FeishuPrdReader,
    PrdDocument,
)


class PrepareError(RuntimeError):
    """Raised when the high-level preparation workflow cannot continue."""


def _normalize_title(value: str) -> str:
    value = value.lower().strip()
    value = re.sub(r"[【】\[\]（）(){}<>《》]", "", value)
    value = re.sub(r"(?:^|[-_\s])prd(?:$|[-_\s])", " ", value)
    return re.sub(r"[^0-9a-z一-龥]+", "", value)


def _title_parts(value: str) -> list[str]:
    """Return useful search fragments without requiring a Chinese tokenizer."""
    cleaned = re.sub(r"[【】\[\]（）(){}<>《》]", " ", value.lower())
    cleaned = re.sub(r"prd", " ", cleaned, flags=re.IGNORECASE)
    parts = [part for part in re.split(r"[^0-9a-z一-龥]+", cleaned) if part]
    if parts:
        return parts
    normalized = _normalize_title(value)
    return [normalized] if normalized else []


def _title_score(query: str, title: str) -> float:
    left = _normalize_title(query)
    right = _normalize_title(title)
    if not left or not right:
        return 0.0
    if left == right:
        return 1.0
    if left in right or right in left:
        shorter = min(len(left), len(right))
        longer = max(len(left), len(right))
        return min(0.97, 0.82 + 0.15 * shorter / max(longer, 1))
    sequence = SequenceMatcher(None, left, right).ratio()
    query_parts = _title_parts(query)
    covered = sum(1 for part in query_parts if part in title.lower())
    coverage = covered / len(query_parts) if query_parts else 0.0
    return max(sequence, 0.55 * sequence + 0.45 * coverage)


def _candidate(document: PrdDocument, query: str, index: int) -> dict[str, Any]:
    return {
        "index": index,
        "node_token": document.node_token,
        "title": document.title,
        "url": document.url,
        "path": document.path,
        "updated_at": document.updated_at,
        "cache_file": document.cache_file,
        "score": round(_title_score(query, document.title), 4),
        "match_reason": "标题完全匹配"
        if _normalize_title(query) == _normalize_title(document.title)
        else "标题相似或包含关键词",
    }


def _discover_documents(
    reader: FeishuPrdReader,
    title: str,
    limit: int,
    *,
    space: str = DEFAULT_SPACE_NAME,
    refresh: bool = False,
) -> list[PrdDocument]:
    """Search the preferred folder first, then the complete target space."""
    documents: list[PrdDocument] = []
    seen: set[str] = set()
    search_values = [title, *_title_parts(title)]

    def add(items: Sequence[PrdDocument]) -> None:
        for item in items:
            if item.node_token and item.node_token not in seen:
                seen.add(item.node_token)
                documents.append(item)

    # A title search is cheap for the normal parent-app path and preserves the
    # complete folder path in the result.
    try:
        result = reader.read_folder(
            space=space,
            path=DEFAULT_PATH,
            keywords=[title],
            limit=max(limit, 20),
            refresh=refresh,
        )
        add(result.documents)
    except FeishuCliError:
        # The folder may have moved.  The whole-space fallback below is the
        # supported recovery path, so do not fail the workflow here.
        pass

    # If the preferred folder only contains a fuzzy hit, search the whole
    # space as well.  The requested PRD can live in another product folder.
    has_exact_match = any(
        _normalize_title(title) == _normalize_title(document.title)
        for document in documents
    )
    if not documents or not has_exact_match:
        # Search the full space with the complete title first.  If the Feishu
        # search index does not return it, try meaningful title fragments.
        for value in search_values:
            if not value:
                continue
            before_count = len(documents)
            try:
                result = reader.read_folder(
                    space=space,
                    path="",
                    keywords=[value],
                    limit=max(limit, 20),
                    refresh=refresh,
                )
            except FeishuCliError:
                continue
            add(result.documents)
            if len(documents) > before_count:
                break
    return documents


def _rank_documents(documents: Sequence[PrdDocument], title: str, limit: int) -> list[PrdDocument]:
    ranked = sorted(
        documents,
        key=lambda item: (_title_score(title, item.title), item.updated_at or ""),
        reverse=True,
    )
    return ranked[:limit] if limit > 0 else ranked


def _needs_confirmation(candidates: Sequence[dict[str, Any]]) -> bool:
    if not candidates:
        return False
    if len(candidates) > 1:
        first, second = candidates[0]["score"], candidates[1]["score"]
        return first < 1.0 or (first - second) < 0.08
    return candidates[0]["score"] < 0.9


def _read_selected_document(
    reader: FeishuPrdReader,
    *,
    title: str,
    node_token: str,
    candidate_documents: Sequence[PrdDocument],
    space: str = DEFAULT_SPACE_NAME,
) -> PrdDocument:
    for document in candidate_documents:
        if document.node_token == node_token and document.content:
            return document
    try:
        detail = reader.cli.get_wiki_node(node_token)
        fetched = reader.cli.fetch_document(node_token, reader.domain)
    except FeishuCliError as exc:
        raise PrepareError(f"无法读取已选择的 PRD：{exc}") from exc
    document = PrdDocument(
        node_token=node_token,
        obj_token=str(detail.get("obj_token", "")),
        title=title,
        url=f"{reader.domain}/wiki/{node_token}",
        path=[space, title],
        obj_type="docx",
        updated_at=str(detail.get("updated_at") or "") or None,
        content=str(fetched.get("content", "")),
        revision_id=fetched.get("revision_id"),
    )
    reader._write_cache(document)
    return document


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="根据 PRD 标题和 Git 分支准备 Codex 候选用例分析上下文"
    )
    parser.add_argument("--prd-title", required=True, help="PRD 标题或标题中的关键词")
    parser.add_argument("--app", default=DEFAULT_APP, help="限定历史检索的 App bundle ID")
    parser.add_argument("--prd-node-token", help="已确认的飞书 PRD node_token")
    parser.add_argument("--prd-index", type=int, help="候选列表中的序号，从 1 开始")
    parser.add_argument("--repo", required=True, help="Git 仓库目录")
    parser.add_argument("--base", help="基准分支，默认依次尝试 master、main")
    parser.add_argument("--head", help="开发分支，默认当前分支")
    add_impact_args(parser)
    parser.add_argument("--space", default=DEFAULT_SPACE_NAME)
    parser.add_argument("--prd-limit", type=int, default=8)
    parser.add_argument("--prd-refresh", action="store_true")
    parser.add_argument("--prd-cache-dir", default=str(DEFAULT_CACHE_DIR))
    parser.add_argument("--domain", default=DEFAULT_DOMAIN)
    parser.add_argument("--output", required=True, help="分析上下文或确认结果的输出 JSON")
    parser.add_argument("--pretty", action="store_true")
    return parser


def _render(value: dict[str, Any], pretty: bool) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2 if pretty else None)


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        reader = FeishuPrdReader(
            domain=args.domain,
            cache_dir=args.prd_cache_dir,
        )
        documents = _discover_documents(
            reader,
            args.prd_title,
            args.prd_limit,
            space=args.space,
            refresh=args.prd_refresh,
        )
        documents = _rank_documents(documents, args.prd_title, args.prd_limit)
        if not documents:
            raise PrepareError(
                f"在“{args.space}”中没有找到与 PRD 标题相符的文档：{args.prd_title}"
            )
        candidates = [_candidate(document, args.prd_title, index) for index, document in enumerate(documents, 1)]

        selected: dict[str, Any] | None = None
        if args.prd_node_token:
            selected = next(
                (item for item in candidates if item["node_token"] == args.prd_node_token),
                None,
            )
            if selected is None:
                raise PrepareError("--prd-node-token 不在本次 PRD 搜索结果中，请重新搜索")
        elif args.prd_index is not None:
            if args.prd_index < 1 or args.prd_index > len(candidates):
                raise PrepareError(f"--prd-index 超出候选范围，应为 1 到 {len(candidates)}")
            selected = candidates[args.prd_index - 1]
        elif _needs_confirmation(candidates):
            payload = {
                "ok": True,
                "status": "needs_confirmation",
                "needs_confirmation": True,
                "prd_title_query": args.prd_title,
                "prd_candidates": candidates,
                "message": "找到多个或低置信度 PRD。请在对话中确认候选序号，再使用 --prd-index 重新执行。",
                "git": {
                    "repository": str(Path(args.repo).expanduser()),
                    "base_ref": args.base or "master/main 自动探测",
                    "head_ref": args.head or "当前分支",
                },
                "candidate_directory": None,
            }
            output = Path(args.output).expanduser()
            output.parent.mkdir(parents=True, exist_ok=True)
            rendered = _render(payload, args.pretty)
            output.write_text(rendered + "\n", encoding="utf-8")
            print(rendered)
            return 0
        else:
            selected = candidates[0]

        selected_document = _read_selected_document(
            reader,
            title=selected["title"],
            node_token=selected["node_token"],
            candidate_documents=documents,
            space=args.space,
        )
        git_data = read_with_impact(GitChangeReader(args.repo), args)
        prd_data = {
            "space_id": None,
            "space_name": args.space,
            "requested_path": [],
            "resolved_path": selected_document.path,
            "root_node_token": None,
            "documents": [asdict(selected_document)],
            "skipped": [],
        }
        context = build_context(prd_data=prd_data, git_data=git_data, app=args.app).to_dict()
        output = Path(args.output).expanduser()
        output.parent.mkdir(parents=True, exist_ok=True)
        context_payload = {
            "ok": True,
            "status": "ready",
            "needs_confirmation": False,
            "selected_prd": selected,
            "prd_candidates": candidates,
            "context_file": str(output),
            "candidate_directory": None,
            "data": context,
        }
        rendered = _render(context_payload, args.pretty)
        output.write_text(rendered + "\n", encoding="utf-8")
        print(rendered)
        return 0
    except (PrepareError, FeishuCliError, GitChangeError, ValueError) as exc:
        print(_render({"ok": False, "error": str(exc)}, True))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
