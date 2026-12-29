"""Phase 5, second slice: read local Git changes and changed source files.

The reader is deliberately local.  It compares a committed snapshot with a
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
    ".vue",
    ".mjs",
    ".cjs",
    ".storyboard",
    ".xib",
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
    "dist",
    ".output",
    ".nuxt",
    "flutterframeworks",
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
    head_commit: str = ""
    base_commit: str = ""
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
        self.requested_path = self.repo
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
        requested_path = self.requested_path
        root = self._git("rev-parse", "--show-toplevel").strip()
        if not root:
            raise GitChangeError(f"无法确定 Git 根目录：{self.repo}")
        # Git diff paths are always relative to the repository root.  The
        # caller may pass a project subdirectory inside a monorepo, so use the
        # actual root before reading source blobs.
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
                "--end-of-options",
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
        records = iter(raw.rstrip("\0").split("\0")) if raw else ()
        for line in records:
            add, delete, path = line.split("\t", 2)
            if not path:  # -z puts the two names after a rename in separate fields.
                next(records)
                path = next(records)
            result[path] = (int(add) if add.isdigit() else None, int(delete) if delete.isdigit() else None)
        return result

    @staticmethod
    def _parse_name_status(raw: str) -> list[tuple[str, str, str | None]]:
        result = []
        records = iter(raw.rstrip("\0").split("\0")) if raw else ()
        for status in records:
            old = next(records) if status.startswith(("R", "C")) else None
            result.append((status, next(records), old))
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
        return any(part in GENERATED_PATH_PARTS or part.endswith((".framework", ".xcframework")) for part in parts)

    def snapshot(self, commit: str) -> dict[str, tuple[str, int]]:
        """List only regular blobs inside the requested scope, never follow symlinks."""
        scope = ["--", ":(literal)" + self.scope] if self.scope else []
        raw = self._git("ls-tree", "-rlz", commit, *scope)
        files = {}
        for row in raw.split("\0"):
            if not row:
                continue
            meta, path = row.split("\t", 1)
            mode, kind, oid, size = meta.split()
            if kind == "blob" and mode.startswith("100") and not self._is_generated_path(path):
                files[path] = (oid, int(size))
        return files

    def read_blobs(self, selected: dict[str, tuple[str, int]]) -> dict[str, str]:
        """Batch reads by object ID, so even unusual filenames cannot change the query."""
        result = {}
        items = list(selected.items())
        for start in range(0, len(items), 128):
            batch = items[start:start + 128]
            proc = subprocess.run(
                ["git", "-C", str(self.repo), "cat-file", "--batch"],
                input="".join(oid + "\n" for _, (oid, _) in batch).encode(),
                capture_output=True, check=False)
            if proc.returncode:
                raise GitChangeError("无法读取 Git 源码快照")
            pos = 0
            for path, (oid, size) in batch:
                end = proc.stdout.find(b"\n", pos)
                if proc.stdout[pos:end] != f"{oid} blob {size}".encode():
                    raise GitChangeError(f"Git 源码快照不一致：{path}")
                data = proc.stdout[end + 1:end + 1 + size]
                pos = end + 2 + size
                if b"\x00" not in data:
                    result[path] = data.decode("utf-8", errors="replace")
        return result

    def commit_id(self, ref: str) -> str:
        return self._git("rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}").strip()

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
        base_commit, head_commit = self.commit_id(base_ref), self.commit_id(head_ref)
        merge_base = self._git("merge-base", base_commit, head_commit).strip()
        commits = self._commits(base_commit, head_commit)
        diff = ["-z", "-M", "--no-ext-diff", "--no-textconv", merge_base, head_commit, "--"]
        name_status = self._parse_name_status(self._git("diff", "--name-status", *diff))
        numstat = self._parse_numstat(self._git("diff", "--numstat", *diff))
        tree = self.snapshot(head_commit) if name_status else {}
        selected = {}
        changed_files: list[ChangedFile] = []
        total_bytes = 0
        ignored_generated_files = 0
        for status, path, old_path in name_status:
            # A move crossing the requested subtree is a deletion or addition
            # within the analysis boundary. Never read the other side outside it.
            counts = numstat.get(path, (None, None))
            if (status.startswith("R") and old_path and self._in_scope(old_path)
                    and not self._in_scope(path)):
                status, path, old_path, counts = "D", old_path, None, (None, None)
            elif not self._in_scope(path):
                continue
            elif old_path and not self._in_scope(old_path):
                status, old_path, counts = "A", None, (None, None)
            if self._is_generated_path(path):
                ignored_generated_files += 1
                continue
            additions, deletions = counts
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
                item.skip_reason = "deleted" if status.startswith("D") else "not_source_extension"
            elif path not in tree:
                item.skip_reason = "not_regular_blob"
            else:
                _, size = tree[path]
                item.content_bytes = size
                if size > self.max_file_bytes:
                    item.content_truncated = True
                    item.skip_reason = "file_size_limit"
                elif total_bytes + size > self.max_total_bytes:
                    item.skip_reason = "total_size_limit"
                else:
                    selected[path] = tree[path]
                    total_bytes += size
            changed_files.append(item)
        sources = self.read_blobs(selected)
        for item in changed_files:
            if item.path in selected:
                item.content = sources.get(item.path)
                if item.content is None:
                    item.skip_reason = "binary_file"
        return GitChangeSet(
            repository=str(self.repo),
            scope=self.scope,
            base_ref=base_ref,
            head_ref=head_ref,
            merge_base=merge_base,
            base_commit=base_commit,
            head_commit=head_commit,
            ignored_generated_files=ignored_generated_files,
            commits=commits,
            changed_files=changed_files,
        )


def _build_parser() -> argparse.ArgumentParser:
    from .impact import add_impact_args

    parser = argparse.ArgumentParser(description="读取本地 Git 分支变更和源码")
    parser.add_argument("--repo", default=".", help="Git 仓库目录，默认当前目录")
    parser.add_argument("--base", help="基准分支或提交，默认依次尝试 master/main")
    parser.add_argument("--head", help="目标分支或提交，默认当前分支")
    parser.add_argument("--max-file-bytes", type=int, default=DEFAULT_MAX_FILE_BYTES)
    parser.add_argument("--max-total-bytes", type=int, default=DEFAULT_MAX_TOTAL_BYTES)
    parser.add_argument("--output", help="额外写出完整 JSON 文件")
    parser.add_argument("--pretty", action="store_true", help="格式化输出 JSON")
    parser.add_argument("--impact", action="store_true", help="分析页面、组件、调用关系和回归风险")
    add_impact_args(parser)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    from .impact import read_with_impact

    args = _build_parser().parse_args(argv)
    try:
        reader = GitChangeReader(
            args.repo,
            max_file_bytes=args.max_file_bytes,
            max_total_bytes=args.max_total_bytes,
        )
        if (args.impact or args.h5_repo or args.h5_head or args.impact_cache_dir
                or args.impact_refresh or args.no_impact_cache):
            result = read_with_impact(reader, args)
        else:
            result = reader.read(base=args.base, head=args.head).to_dict()
    except GitChangeError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        return 2
    payload = {"ok": True, "data": result}
    text = json.dumps(payload, ensure_ascii=False, indent=2 if args.pretty else None)
    print(text)
    if args.output:
        output = Path(args.output).expanduser()
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(text + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
