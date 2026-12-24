"""Phase 5, second slice: read local Git changes and changed source files.

The reader is deliberately local.  It compares a working tree branch with a
base branch, collects the commits and changed-file metadata, and includes the
text of changed source files when they are small enough to read safely.  The
result is a JSON document for a later candidate-test generator.  It does not
modify the repository, upload source code, or generate executable cases.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence


DEFAULT_SOURCE_EXTENSIONS = {
    ".py",
    ".js",
    ".jsx",
    ".ts",
    ".tsx",
    ".swift",
    ".java",
    ".kt",
    ".kts",
    ".m",
    ".mm",
    ".h",
    ".hpp",
    ".c",
    ".cc",
    ".cpp",
    ".xml",
    ".json",
    ".yaml",
    ".yml",
}

DEFAULT_BASE_CANDIDATES = ("master", "main", "origin/master", "origin/main")
DEFAULT_MAX_FILE_BYTES = 200_000
DEFAULT_MAX_TOTAL_BYTES = 2_000_000
GENERATED_PATH_PARTS = {
    ".build",
    ".gradle",
    ".idea",
    "build",
    "builds",
    "carthage",
    "deriveddata",
    "node_modules",
    "pods",
    "xcuserdata",
}


class GitChangeError(RuntimeError):
    """Raised when the local Git repository cannot be inspected safely."""


@dataclass
class CommitInfo:
    commit: str
    short_commit: str
    author: str
    authored_at: str
    subject: str


@dataclass
class ChangedFile:
    status: str
    path: str
    old_path: str | None = None
    additions: int | None = None
    deletions: int | None = None
    is_source_candidate: bool = False
    content: str | None = None
    content_bytes: int = 0
    content_truncated: bool = False
    skip_reason: str | None = None


@dataclass
class GitChangeSet:
    repository: str
    scope: str | None
    base_ref: str
    head_ref: str
    merge_base: str
    ignored_generated_files: int = 0
    generated_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    commits: list[CommitInfo] = field(default_factory=list)
    changed_files: list[ChangedFile] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class GitChangeReader:
    def __init__(
        self,
        repo: str | Path = ".",
        *,
        max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
        max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
        source_extensions: set[str] | None = None,
    ) -> None:
        self.repo = Path(repo).expanduser().resolve()
        self.scope: str | None = None
        self.max_file_bytes = max_file_bytes
        self.max_total_bytes = max_total_bytes
        self.source_extensions = source_extensions or DEFAULT_SOURCE_EXTENSIONS

    def _git(self, *args: str, check: bool = True) -> str:
        process = subprocess.run(
            ["git", "-C", str(self.repo), *args],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if check and process.returncode != 0:
            detail = process.stderr.strip() or process.stdout.strip()
            raise GitChangeError(f"git {' '.join(args)} 失败：{detail}")
        return process.stdout

    def _ensure_repository(self) -> None:
        if not self.repo.exists() or not self.repo.is_dir():
            raise GitChangeError(f"仓库目录不存在：{self.repo}")
        requested_path = self.repo
        root = self._git("rev-parse", "--show-toplevel").strip()
        if not root:
            raise GitChangeError(f"无法确定 Git 根目录：{self.repo}")
        # Git diff paths are always relative to the repository root.  The
        # caller may pass a project subdirectory inside a monorepo, so use the
        # actual root before reading changed files from the worktree.
        self.repo = Path(root).expanduser().resolve()
        relative_scope = os.path.relpath(requested_path, self.repo)
        self.scope = None if relative_scope == "." else relative_scope.replace(os.sep, "/")

    def current_head(self) -> str:
        value = self._git("symbolic-ref", "--quiet", "--short", "HEAD", check=False)
        branch = value.strip()
        if branch:
            return branch
        return self._git("rev-parse", "HEAD").strip()

    def resolve_ref(self, requested: str | None, *, role: str) -> str:
        candidates = [requested] if requested else list(DEFAULT_BASE_CANDIDATES)
        for candidate in candidates:
            if not candidate:
                continue
            result = self._git(
                "rev-parse",
                "--verify",
                f"{candidate}^{{commit}}",
                check=False,
            ).strip()
            if result:
                return candidate
        joined = ", ".join(str(item) for item in candidates)
        raise GitChangeError(f"找不到{role}分支或提交：{joined}")

    def _commits(self, base_ref: str, head_ref: str) -> list[CommitInfo]:
        raw = self._git(
            "log",
            "--format=%H%x1f%h%x1f%an%x1f%aI%x1f%s%x1e",
            f"{base_ref}..{head_ref}",
        )
        commits: list[CommitInfo] = []
        for record in raw.split("\x1e"):
            record = record.strip("\r\n")
            if not record:
                continue
            parts = record.split("\x1f", 4)
            if len(parts) != 5:
                continue
            commits.append(CommitInfo(*parts))
        return commits

    @staticmethod
    def _parse_numstat(raw: str) -> dict[str, tuple[int | None, int | None]]:
        result: dict[str, tuple[int | None, int | None]] = {}
        for line in raw.splitlines():
            parts = line.split("\t", 2)
            if len(parts) != 3:
                continue
            additions, deletions, path = parts
            try:
                add_value = int(additions)
            except ValueError:
                add_value = None
            try:
                del_value = int(deletions)
            except ValueError:
                del_value = None
            result[path] = (add_value, del_value)
        return result

    @staticmethod
    def _parse_name_status(raw: str) -> list[tuple[str, str, str | None]]:
        result: list[tuple[str, str, str | None]] = []
        for line in raw.splitlines():
            parts = line.split("\t")
            if len(parts) < 2:
                continue
            status = parts[0]
            if status.startswith(("R", "C")) and len(parts) >= 3:
                result.append((status, parts[2], parts[1]))
            else:
                result.append((status, parts[1], None))
        return result

    def _is_source_candidate(self, path: str, status: str) -> bool:
        if status.startswith("D"):
            return False
        normalized = path.replace("\\", "/")
        parts = normalized.lower().split("/")
        if any(part in GENERATED_PATH_PARTS for part in parts):
            return False
        return Path(path).suffix.lower() in self.source_extensions

    def _is_generated_path(self, path: str) -> bool:
        parts = path.replace("\\", "/").lower().split("/")
        return any(part in GENERATED_PATH_PARTS for part in parts)

    def _read_file(self, path: str) -> tuple[str | None, int, bool, str | None]:
        file_path = self.repo / path
        try:
            resolved = file_path.resolve()
            resolved.relative_to(self.repo)
        except (OSError, ValueError):
            return None, 0, False, "path_outside_repository"
        if not resolved.exists() or not resolved.is_file():
            return None, 0, False, "file_not_present_in_worktree"
        try:
            size = resolved.stat().st_size
        except OSError:
            return None, 0, False, "stat_failed"
        if size > self.max_file_bytes:
            return None, size, True, "file_size_limit"
        try:
            data = resolved.read_bytes()
        except OSError:
            return None, 0, False, "read_failed"
        if b"\x00" in data:
            return None, len(data), False, "binary_file"
        if len(data) > self.max_file_bytes:
            return None, len(data), True, "file_size_limit"
        return data.decode("utf-8", errors="replace"), len(data), False, None

    def _in_scope(self, path: str) -> bool:
        if not self.scope:
            return True
        normalized = path.replace("\\", "/")
        return normalized == self.scope or normalized.startswith(f"{self.scope}/")

    def read(self, *, base: str | None = None, head: str | None = None) -> GitChangeSet:
        self._ensure_repository()
        base_ref = self.resolve_ref(base, role="基准")
        head_ref = head or self.current_head()
        self.resolve_ref(head_ref, role="当前")
        merge_base = self._git("merge-base", base_ref, head_ref).strip()
        commits = self._commits(base_ref, head_ref)
        name_status = self._parse_name_status(
            self._git("diff", "--name-status", "-M", f"{base_ref}...{head_ref}")
        )
        numstat = self._parse_numstat(
            self._git("diff", "--numstat", "-M", f"{base_ref}...{head_ref}")
        )
        changed_files: list[ChangedFile] = []
        total_bytes = 0
        ignored_generated_files = 0
        for status, path, old_path in name_status:
            if not self._in_scope(path):
                continue
            if self._is_generated_path(path):
                ignored_generated_files += 1
                continue
            additions, deletions = numstat.get(path, (None, None))
            is_source = self._is_source_candidate(path, status)
            item = ChangedFile(
                status=status,
                path=path,
                old_path=old_path,
                additions=additions,
                deletions=deletions,
                is_source_candidate=is_source,
            )
            if not is_source:
                item.skip_reason = "not_source_extension"
            elif total_bytes >= self.max_total_bytes:
                item.skip_reason = "total_size_limit"
            else:
                content, size, truncated, reason = self._read_file(path)
                item.content_bytes = size
                item.content_truncated = truncated
                item.content = content
                item.skip_reason = reason
                if content is not None:
                    total_bytes += size
            changed_files.append(item)
        return GitChangeSet(
            repository=str(self.repo),
            scope=self.scope,
            base_ref=base_ref,
            head_ref=head_ref,
            merge_base=merge_base,
            ignored_generated_files=ignored_generated_files,
            commits=commits,
            changed_files=changed_files,
        )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="读取本地 Git 分支变更和源码")
    parser.add_argument("--repo", default=".", help="Git 仓库目录，默认当前目录")
    parser.add_argument("--base", help="基准分支或提交，默认依次尝试 master/main")
    parser.add_argument("--head", help="目标分支或提交，默认当前分支")
    parser.add_argument("--max-file-bytes", type=int, default=DEFAULT_MAX_FILE_BYTES)
    parser.add_argument("--max-total-bytes", type=int, default=DEFAULT_MAX_TOTAL_BYTES)
    parser.add_argument("--output", help="额外写出完整 JSON 文件")
    parser.add_argument("--pretty", action="store_true", help="格式化输出 JSON")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        result = GitChangeReader(
            args.repo,
            max_file_bytes=args.max_file_bytes,
            max_total_bytes=args.max_total_bytes,
        ).read(base=args.base, head=args.head)
    except GitChangeError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        return 2
    payload = {"ok": True, "data": result.to_dict()}
    text = json.dumps(payload, ensure_ascii=False, indent=2 if args.pretty else None)
    print(text)
    if args.output:
        output = Path(args.output).expanduser()
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(text + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
