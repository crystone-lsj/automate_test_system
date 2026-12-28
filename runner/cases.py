from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from knowledge.candidate_cases import ORDER_FILE, content_digest, read_suite

from .model import TestCase


class CaseCatalog:
    """Resolve one source only. Suite execution uses these in-memory snapshots."""

    def __init__(self, root: Path, source: str = "formal"):
        if source not in ("formal", "candidate"):
            raise ValueError(f"未知用例来源：{source}")
        self.root = root.resolve()
        self.source = source

    def suite_path(self, suite: str) -> Path:
        path = (self.root / Path(suite).expanduser()).resolve()
        if not path.is_relative_to(self.root) or path == self.root or not path.is_dir():
            raise ValueError(f"套件不在 {self.source} 目录内或不存在：{suite}")
        return path

    def _formal_files(self, directory: Path, *, recursive: bool = True) -> list[Path]:
        order = directory / ORDER_FILE
        if order.exists():
            if order.is_symlink():
                raise ValueError(f"非法套件顺序文件：{order}")
            names = json.loads(order.read_text(encoding="utf-8"))
            if not isinstance(names, list) or not names or not all(isinstance(n, str) for n in names):
                raise ValueError(f"无效套件顺序：{order}")
            if any(Path(n).is_absolute() or ".." in Path(n).parts for n in names):
                raise ValueError(f"套件顺序必须使用套件内相对路径：{order}")
            paths = [directory / name for name in names]
        else:
            paths = sorted(directory.glob("**/*.json" if recursive else "*.json"))
            paths = [path for path in paths if path.name != "candidate.json"]
        for path in paths:
            if (not path.resolve().is_relative_to(directory) or path.suffix != ".json"
                    or path.name == "candidate.json" or not path.is_file()):
                raise ValueError(f"非法正式用例路径：{path}")
        return paths

    def _load_suite(self, directory: Path, *, recursive: bool = True) -> list[TestCase]:
        suite = str(directory.relative_to(self.root))
        review_status = None
        requirement = {}
        if self.source == "candidate":
            candidate = read_suite(directory)
            requirement = candidate.manifest.get("requirement") or {}
            revision = candidate.revision
            review_status = candidate.status
            values = [(item["file"], candidate.files[item["file"]]) for item in candidate.manifest["cases"]]
        else:
            if (directory / "candidate.json").exists():
                raise ValueError("不能按正式用例加载候选清单，请指定 candidate 来源")
            files = self._formal_files(directory, recursive=recursive)
            values = [(str(path.relative_to(directory)), json.loads(path.read_text(encoding="utf-8"))) for path in files]
            revision = content_digest(values)
        cases = []
        seen = set()
        for name, value in values:
            try:
                case = TestCase.from_mapping(value)
            except (AttributeError, TypeError, ValueError, KeyError) as exc:
                raise ValueError(f"无效用例 {suite}/{name}：{exc}") from exc
            if case.id in seen:
                raise ValueError(f"套件 {suite} 存在重复用例 ID：{case.id}")
            seen.add(case.id)
            origin = {"source": self.source, "suite": suite, "case_file": name,
                      "case_revision": content_digest(value), "suite_revision": revision}
            if value.get("case_number"):
                origin["case_number"] = value["case_number"]
            if review_status:
                origin["review_status"] = review_status
            cases.append(replace(case, origin=origin, snapshot=value, requirement=requirement))
        return cases

    def list_cases(self, suite: str | None = None) -> list[TestCase]:
        if suite is not None:
            return self._load_suite(self.suite_path(suite))
        if not self.root.is_dir():
            raise FileNotFoundError(f"找不到 {self.source} 用例目录：{self.root}")
        cases = self._load_suite(self.root, recursive=False) if self.source == "formal" else []
        for directory in sorted(self.root.iterdir()):
            if directory.is_dir() and not directory.name.startswith("."):
                if self.source == "candidate" and not (directory / "candidate.json").exists():
                    continue
                cases.extend(self._load_suite(self.suite_path(directory.name)))
        return cases

    def load(self, path_or_id: str | Path) -> TestCase:
        path = Path(path_or_id)
        if path.suffix != ".json":
            return self.find(str(path_or_id))
        target = (self.root / path).resolve()
        for case in self.list_cases():
            if (self.root / case.origin["suite"] / case.origin["case_file"]).resolve() == target:
                return case
        raise FileNotFoundError(f"未登记的用例文件：{path_or_id}")

    def find(self, case_id: str, suite: str | None = None) -> TestCase:
        matches = [case for case in self.list_cases(suite) if case.id == case_id]
        if not matches:
            raise KeyError(f"case not found: {self.source}/{suite or '*'}/{case_id}")
        if len(matches) != 1:
            raise ValueError(f"多个套件含有同名用例，请指定 suite：{case_id}")
        return matches[0]
