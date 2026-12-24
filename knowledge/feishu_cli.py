"""Small, read-only wrapper around lark-cli.

The wrapper deliberately parses stdout only. lark-cli writes progress and update
notices to stderr, and merging stderr into stdout would corrupt JSON parsing.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from typing import Any, Sequence


class FeishuCliError(RuntimeError):
    """Raised when lark-cli cannot complete a read-only request."""


@dataclass
class FeishuCli:
    executable: str = "lark-cli"
    identity: str = "user"
    timeout_seconds: int = 120

    def _run_json(self, args: Sequence[str]) -> dict[str, Any]:
        command = [self.executable, *args, "--as", self.identity, "--format", "json"]
        try:
            completed = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=self.timeout_seconds,
                check=False,
            )
        except FileNotFoundError as exc:
            raise FeishuCliError(
                "找不到 lark-cli，请先安装并完成飞书 CLI 配置。"
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise FeishuCliError(
                f"lark-cli 超时（{self.timeout_seconds}s）：{' '.join(command)}"
            ) from exc

        stdout = completed.stdout.strip()
        if not stdout:
            detail = completed.stderr.strip()[-1000:]
            raise FeishuCliError(
                f"lark-cli 没有返回 JSON，退出码 {completed.returncode}。{detail}"
            )
        try:
            payload = json.loads(stdout)
        except json.JSONDecodeError as exc:
            raise FeishuCliError(
                "lark-cli 输出不是合法 JSON。只解析 stdout，最近输出为：\n"
                + stdout[-2000:]
            ) from exc
        if not payload.get("ok", False):
            error = payload.get("error") or payload.get("message") or payload
            raise FeishuCliError(f"lark-cli 调用失败：{error}")
        if completed.returncode != 0:
            raise FeishuCliError(
                f"lark-cli 退出码为 {completed.returncode}：{payload}"
            )
        return payload

    def list_spaces(self) -> list[dict[str, Any]]:
        payload = self._run_json(["wiki", "+space-list"])
        return list(payload.get("data", {}).get("spaces", []))

    def list_wiki_nodes(
        self,
        *,
        space_id: str,
        parent_node_token: str = "",
        page_size: int = 50,
    ) -> list[dict[str, Any]]:
        """List all direct children, handling pagination explicitly."""
        if not space_id:
            raise ValueError("space_id 不能为空")
        nodes: list[dict[str, Any]] = []
        page_token = ""
        while True:
            args = [
                "wiki",
                "+node-list",
                "--space-id",
                space_id,
                "--page-size",
                str(min(max(page_size, 1), 50)),
            ]
            if parent_node_token:
                args.extend(["--parent-node-token", parent_node_token])
            if page_token:
                args.extend(["--page-token", page_token])
            payload = self._run_json(args)
            data = payload.get("data", {})
            nodes.extend(data.get("nodes", []))
            if not data.get("has_more"):
                break
            next_token = data.get("page_token")
            if not next_token or next_token == page_token:
                raise FeishuCliError(
                    f"知识库目录分页异常：parent={parent_node_token!r}"
                )
            page_token = next_token
        return nodes

    def get_wiki_node(self, node_token: str) -> dict[str, Any]:
        payload = self._run_json(["wiki", "+node-get", "--node-token", node_token])
        return dict(payload.get("data", {}))

    def search_wiki_documents(
        self,
        *,
        space_id: str,
        query: str,
        page_size: int = 20,
        max_pages: int = 3,
    ) -> list[dict[str, Any]]:
        """Search Wiki documents in a space without walking the whole tree."""
        query = query.strip()
        if not query:
            raise ValueError("全知识库搜索必须提供非空 query")
        # Search v2 rejects queries over 30 Unicode code points.
        if len(query) > 30:
            query = query[:30]
        results: list[dict[str, Any]] = []
        page_token = ""
        for _ in range(max(1, max_pages)):
            args = [
                "drive",
                "+search",
                "--query",
                query,
                "--space-ids",
                space_id,
                "--doc-types",
                "docx,wiki",
                "--page-size",
                str(min(max(page_size, 1), 20)),
            ]
            if page_token:
                args.extend(["--page-token", page_token])
            payload = self._run_json(args)
            data = payload.get("data", {})
            results.extend(data.get("results", []))
            if not data.get("has_more") or not data.get("page_token"):
                break
            page_token = str(data["page_token"])
        return results

    def fetch_document(self, node_token: str, domain: str) -> dict[str, Any]:
        url = f"{domain.rstrip('/')}/wiki/{node_token}"
        payload = self._run_json(
            [
                "docs",
                "+fetch",
                "--doc",
                url,
                "--doc-format",
                "markdown",
            ]
        )
        return dict(payload.get("data", {}).get("document", {}))
