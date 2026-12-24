"""Phase 5, first slice: read PRD documents from a Feishu Wiki directory.

This is intentionally a local, on-demand reader. It does not build a vector
index or copy source code to a remote service. The returned documents can be
used by Codex to generate candidate cases in the current Git worktree.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

from .feishu_cli import FeishuCli, FeishuCliError

DEFAULT_DOMAIN = "https://aixuexi.feishu.cn"
DEFAULT_SPACE_NAME = "产研知识库"
DEFAULT_PATH = "业务产品部/产品文档/400_高思运营/324_家长端"
DEFAULT_CACHE_DIR = Path("knowledge_cache/prd")


def _norm(value: str) -> str:
    value = value.strip().lower().replace("_", "").replace("-", "")
    value = re.sub(r"[\s/\\]+", "", value)
    return value


def _matches_title(title: str, segment: str) -> bool:
    left, right = _norm(title), _norm(segment)
    if not left or not right:
        return False
    return left == right or right in left


def _split_path(value: str) -> list[str]:
    return [part.strip() for part in re.split(r"[/\\]+", value or "") if part.strip()]


def _looks_like_prd(title: str) -> bool:
    lower = title.lower()
    markers = ("prd", "需求", "产品", "购课", "报名", "转调", "课程", "会员", "支付")
    return any(marker in lower for marker in markers)


def _safe_filename(value: str) -> str:
    value = re.sub(r"[^0-9A-Za-z一-龥._-]+", "_", value).strip("._")
    return value[:100] or "document"


@dataclass
class PrdDocument:
    node_token: str
    obj_token: str
    title: str
    url: str
    path: list[str]
    obj_type: str = "docx"
    updated_at: str | None = None
    content: str = ""
    revision_id: str | int | None = None
    source: str = "feishu"
    cache_file: str | None = None
    is_prd_candidate: bool = True


@dataclass
class PrdReadResult:
    space_id: str
    space_name: str
    requested_path: list[str]
    resolved_path: list[str]
    root_node_token: str | None
    documents: list[PrdDocument] = field(default_factory=list)
    skipped: list[dict[str, str]] = field(default_factory=list)
    fetched_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "space_id": self.space_id,
            "space_name": self.space_name,
            "requested_path": self.requested_path,
            "resolved_path": self.resolved_path,
            "root_node_token": self.root_node_token,
            "fetched_at": self.fetched_at,
            "documents": [asdict(document) for document in self.documents],
            "skipped": self.skipped,
        }


class FeishuPrdReader:
    def __init__(
        self,
        cli: FeishuCli | None = None,
        *,
        domain: str = DEFAULT_DOMAIN,
        cache_dir: str | Path = DEFAULT_CACHE_DIR,
    ) -> None:
        self.cli = cli or FeishuCli()
        self.domain = domain.rstrip("/")
        self.cache_dir = Path(cache_dir)

    def resolve_space_id(self, space: str = DEFAULT_SPACE_NAME) -> tuple[str, str]:
        if space.isdigit():
            return space, space
        spaces = self.cli.list_spaces()
        exact = next((item for item in spaces if item.get("name") == space), None)
        if exact:
            return str(exact["space_id"]), str(exact["name"])
        normalized = _norm(space)
        fuzzy = next(
            (item for item in spaces if _norm(str(item.get("name", ""))) == normalized),
            None,
        )
        if fuzzy:
            return str(fuzzy["space_id"]), str(fuzzy["name"])
        available = ", ".join(str(item.get("name")) for item in spaces)
        raise FeishuCliError(f"找不到知识空间 {space!r}。可用空间：{available}")

    def _children(self, space_id: str, parent: str) -> list[dict[str, Any]]:
        return self.cli.list_wiki_nodes(
            space_id=space_id,
            parent_node_token=parent,
            page_size=50,
        )

    def _find_segment(
        self,
        space_id: str,
        parent: str,
        segment: str,
        *,
        max_depth: int = 6,
    ) -> tuple[dict[str, Any], list[str]] | None:
        """Find a segment, allowing omitted intermediate folders.

        First try direct children. If not found, recursively search descendants
        so the user's shortened path can still resolve to 324_家长端 under
        450_PRD.
        """
        children = self._children(space_id, parent)
        direct = next(
            (node for node in children if _matches_title(str(node.get("title", "")), segment)),
            None,
        )
        if direct:
            return direct, [str(direct.get("title", ""))]
        if max_depth <= 0:
            return None
        for child in children:
            if not child.get("has_child"):
                continue
            found = self._find_segment(
                space_id,
                str(child.get("node_token", "")),
                segment,
                max_depth=max_depth - 1,
            )
            if found:
                node, suffix = found
                return node, [str(child.get("title", "")), *suffix]
        return None

    def resolve_path(
        self,
        space_id: str,
        path: Sequence[str] | str,
    ) -> tuple[dict[str, Any] | None, list[str]]:
        segments = _split_path(path) if isinstance(path, str) else list(path)
        if not segments:
            return None, []
        parent = ""
        resolved: list[str] = []
        current: dict[str, Any] | None = None
        for segment in segments:
            found = self._find_segment(space_id, parent, segment)
            if not found:
                raise FeishuCliError(
                    f"无法在知识库路径 {'/'.join(resolved) or '/'} 下找到 {segment!r}"
                )
            current, actual = found
            resolved.extend(actual)
            parent = str(current.get("node_token", ""))
        return current, resolved

    def _walk(
        self,
        space_id: str,
        parent: str,
        path: list[str],
    ) -> Iterable[tuple[dict[str, Any], list[str]]]:
        for node in self._children(space_id, parent):
            node_path = [*path, str(node.get("title", ""))]
            yield node, node_path
            if node.get("has_child"):
                yield from self._walk(space_id, str(node.get("node_token", "")), node_path)

    def _cache_path(self, node_token: str, title: str) -> Path:
        return self.cache_dir / f"{_safe_filename(title)}-{node_token[:12]}.json"

    def _read_cache(self, path: Path) -> PrdDocument | None:
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            return PrdDocument(**value)
        except (OSError, TypeError, ValueError, json.JSONDecodeError):
            return None

    def _write_cache(self, document: PrdDocument) -> None:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        path = self._cache_path(document.node_token, document.title)
        document.cache_file = str(path)
        path.write_text(
            json.dumps(asdict(document), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def _read_search_results(
        self,
        *,
        space_id: str,
        space_name: str,
        keywords: Sequence[str],
        limit: int,
        include_all: bool,
        refresh: bool,
    ) -> PrdReadResult:
        if not keywords:
            raise FeishuCliError(
                "扩大到整个产研知识库时，请至少提供一个 --keywords，避免无界扫描。"
            )
        docs: list[PrdDocument] = []
        skipped: list[dict[str, str]] = []
        seen: set[str] = set()
        for keyword in keywords:
            if limit > 0 and len(docs) >= limit:
                break
            for result in self.cli.search_wiki_documents(
                space_id=space_id, query=keyword, page_size=20, max_pages=3
            ):
                meta = result.get("result_meta", {})
                node_token = str(meta.get("token", ""))
                title = re.sub(
                    r"</?h(?:b)?[^>]*>", "",
                    str(result.get("title_highlighted", "")),
                    flags=re.IGNORECASE,
                )
                if not node_token or node_token in seen:
                    continue
                seen.add(node_token)
                if not title:
                    title = str(result.get("summary_highlighted", ""))
                if not include_all and not _looks_like_prd(title):
                    skipped.append({"title": title, "reason": "title_not_prd_like"})
                    continue
                if limit > 0 and len(docs) >= limit:
                    break
                url = str(meta.get("url") or f"{self.domain}/wiki/{node_token}")
                cached_path = self._cache_path(node_token, title)
                cached = None if refresh else self._read_cache(cached_path)
                remote_updated = str(meta.get("update_time_iso") or "") or None
                if cached and cached.content and (
                    not remote_updated or not cached.updated_at or remote_updated == cached.updated_at
                ):
                    document = cached
                    document.url = url
                else:
                    try:
                        detail = self.cli.get_wiki_node(node_token)
                        content = self.cli.fetch_document(node_token, self.domain)
                    except FeishuCliError as exc:
                        skipped.append({"title": title, "reason": str(exc)})
                        continue
                    document = PrdDocument(
                        node_token=node_token,
                        obj_token=str(detail.get("obj_token", "")),
                        title=title,
                        url=url,
                        path=[space_name, title],
                        obj_type=str(meta.get("doc_types", "DOCX")).lower(),
                        updated_at=str(meta.get("update_time_iso") or detail.get("updated_at") or "") or None,
                        content=str(content.get("content", "")),
                        revision_id=content.get("revision_id"),
                        is_prd_candidate=True,
                    )
                    self._write_cache(document)
                docs.append(document)
        return PrdReadResult(
            space_id=space_id,
            space_name=space_name,
            requested_path=[],
            resolved_path=[space_name],
            root_node_token=None,
            documents=docs,
            skipped=skipped,
        )

    def read_folder(
        self,
        *,
        space: str = DEFAULT_SPACE_NAME,
        path: str = DEFAULT_PATH,
        keywords: Sequence[str] = (),
        limit: int = 20,
        include_all: bool = False,
        refresh: bool = False,
    ) -> PrdReadResult:
        space_id, space_name = self.resolve_space_id(space)
        requested_path = _split_path(path)
        if not requested_path:
            return self._read_search_results(
                space_id=space_id,
                space_name=space_name,
                keywords=keywords,
                limit=limit,
                include_all=include_all,
                refresh=refresh,
            )
        root_node, resolved_path = self.resolve_path(space_id, requested_path)
        root_token = str(root_node.get("node_token")) if root_node else None
        docs: list[PrdDocument] = []
        skipped: list[dict[str, str]] = []
        keyword_values = [item.strip().lower() for item in keywords if item.strip()]

        if root_node is None:
            candidates = self._walk(space_id, "", [])
        else:
            candidates = self._walk(space_id, root_token, resolved_path)

        for node, node_path in candidates:
            obj_type = str(node.get("obj_type", ""))
            title = str(node.get("title", ""))
            if obj_type not in {"docx", "doc"}:
                continue
            if keyword_values and not any(k in title.lower() for k in keyword_values):
                continue
            if not include_all and not _looks_like_prd(title):
                skipped.append({"title": title, "reason": "title_not_prd_like"})
                continue
            if limit > 0 and len(docs) >= limit:
                break

            node_token = str(node.get("node_token", ""))
            url = f"{self.domain}/wiki/{node_token}"
            cached_path = self._cache_path(node_token, title)
            cached = None if refresh else self._read_cache(cached_path)
            detail: dict[str, Any] = {}
            if cached and cached.content:
                try:
                    detail = self.cli.get_wiki_node(node_token)
                except FeishuCliError:
                    # Reading a stale-check failure should not discard a usable
                    # local snapshot. The caller can use --refresh later.
                    detail = {}
                remote_updated = str(detail.get("updated_at") or node.get("obj_edit_time") or "") or None
                if not remote_updated or not cached.updated_at or remote_updated == cached.updated_at:
                    document = cached
                    document.path = node_path
                    document.url = url
                    docs.append(document)
                    continue
            try:
                if not detail:
                    detail = self.cli.get_wiki_node(node_token)
                content = self.cli.fetch_document(node_token, self.domain)
            except FeishuCliError as exc:
                skipped.append({"title": title, "reason": str(exc)})
                continue
            document = PrdDocument(
                node_token=node_token,
                obj_token=str(node.get("obj_token", detail.get("obj_token", ""))),
                title=title,
                url=url,
                path=node_path,
                obj_type=obj_type,
                updated_at=str(detail.get("updated_at") or node.get("obj_edit_time") or "") or None,
                content=str(content.get("content", "")),
                revision_id=content.get("revision_id"),
                is_prd_candidate=True,
            )
            self._write_cache(document)
            docs.append(document)

        result = PrdReadResult(
            space_id=space_id,
            space_name=space_name,
            requested_path=requested_path,
            resolved_path=resolved_path,
            root_node_token=root_token,
            documents=docs,
            skipped=skipped,
        )
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        (self.cache_dir / "last-read.json").write_text(
            json.dumps(result.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return result


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="读取飞书产研知识库中的 PRD 文档")
    parser.add_argument("read-prd-folder", nargs="?", help=argparse.SUPPRESS)
    parser.add_argument("--space", default=DEFAULT_SPACE_NAME, help="知识空间名称或 space_id")
    parser.add_argument(
        "--path",
        default=DEFAULT_PATH,
        help="知识库内路径。默认支持省略中间目录 450_PRD",
    )
    parser.add_argument(
        "--keywords",
        default="",
        help="按文档标题筛选，多个关键词用逗号分隔",
    )
    parser.add_argument("--limit", type=int, default=20, help="最多读取多少篇文档，0 表示不限制")
    parser.add_argument("--include-all", action="store_true", help="不按 PRD 标题特征过滤")
    parser.add_argument("--refresh", action="store_true", help="忽略本地缓存，重新读取正文")
    parser.add_argument("--domain", default=DEFAULT_DOMAIN, help="飞书域名")
    parser.add_argument("--cache-dir", default=str(DEFAULT_CACHE_DIR), help="本地缓存目录")
    parser.add_argument("--output", default="", help="额外写出完整 JSON 文件")
    parser.add_argument("--pretty", action="store_true", help="格式化输出 JSON")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    keywords = [item for item in args.keywords.split(",") if item.strip()]
    try:
        result = FeishuPrdReader(domain=args.domain, cache_dir=args.cache_dir).read_folder(
            space=args.space,
            path=args.path,
            keywords=keywords,
            limit=args.limit,
            include_all=args.include_all,
            refresh=args.refresh,
        )
    except (FeishuCliError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        return 1

    payload = {"ok": True, "data": result.to_dict()}
    rendered = json.dumps(payload, ensure_ascii=False, indent=2 if args.pretty else None)
    print(rendered)
    if args.output:
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(rendered + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
