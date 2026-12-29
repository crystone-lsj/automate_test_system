"""Versioned, independently reviewable Agent cases. Never part of candidate.json."""
from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import tempfile
import uuid
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

from knowledge.candidate_cases import (CASE_ID_RE, ORDER_FILE, CandidateCaseError, _flow_case_errors, _formal_case, _render,
                                       case_stem, content_digest, read_suite)
from .cases import CaseCatalog
from .exploration_builder import check_portable, fingerprint
from .model import TestCase, utc_now


def _write(path, text):
    with tempfile.TemporaryDirectory(dir=path.parent, prefix=".agent-") as temp:
        tmp = Path(temp) / "staged"
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)


@contextmanager
def _lock(directory):
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)


def _revision(data):
    return content_digest(_formal_case(data))


def _summary(path, data):
    meta = data["agent_metadata"]
    revision = _revision(data)
    return {"case_id": data["id"], "case_number": data["case_number"], "title": data["title"],
            "version": meta["version"], "path": str(path), "revision": revision,
            "source_run_id": meta["source_run_id"], "success_count": meta["success_count"],
            "pinned": meta["pinned"], "last_success_at": meta["last_success_at"],
            "review_status": meta["review_status"] if meta.get("review_revision") == revision else "pending",
            "replay_status": meta["replay_status"] if meta.get("replay_revision") == revision else "pending",
            "promoted": meta.get("promoted_revision") == revision}


def _plan(data):
    def cell(value):
        return str(value).replace("|", "\\|").replace("\n", " ")
    lines = [f"### {data['case_number']} {cell(data['title'])}（\x60{data['id']}\x60）", "",
             "| 步骤 | 操作 | 预期 |", "| --- | --- | --- |"]
    for i, step in enumerate(data["steps"], 1):
        args = step.get("args", {})
        tool = step["tool"]
        operation = {"look": "查看当前页面", "back": "返回上一页", "open_app": f"打开 {data['app']}"}.get(tool)
        if tool == "tap" and isinstance(args.get("target"), dict):
            target = args["target"]
            name = target.get("text") or target.get("label") or target.get("id")
            if name:
                operation = f"点击“{name}”"
                if (isinstance(step.get("evidence"), dict)
                        and step["evidence"].get("strategy") == "visual_list_entry"):
                    operation += "（探索时按截图点击，回放时重新定位列表项）"
                if "index" in target:
                    operation += f"（匹配索引 {target['index']}）"
            elif "x" in target and "y" in target:
                operation = f"点击坐标 ({target['x']}, {target['y']})"
        if tool in {"scroll", "swipe"}:
            direction = {"up": "上", "down": "下", "left": "左", "right": "右"}.get(args.get("direction"))
            if direction:
                following = data["steps"][i] if i < len(data["steps"]) else {}
                operation = f"向{direction}滑动"
                if following.get("tool") == "look" and following.get("expect_text"):
                    operation += f"查找目标，已可见时跳过，最多 {step.get('max_scrolls', 4)} 次"
        if not operation:
            operation = tool + " " + json.dumps(args, ensure_ascii=False)
        expected = step.get("expect_text", [])
        result = "、".join(expected) if isinstance(expected, list) else expected
        if not result:
            result = "观察当前页面" if step["tool"] == "look" else "执行操作，继续核对页面"
        if step.get("expect_change"):
            result = "页面发生变化，" + result
        if step.get("screen_size"):
            operation += f"（仅限 {step['screen_size']} pt）"
        lines.append(f"| {i} | {cell(operation)} | {cell(result)} |")
    final = "、".join(data["final_expect_text"])
    if data.get("guidance"):
        final += "。" + str(data["guidance"])
    return "\n".join(lines) + "\n\n最终核对 " + cell(final) + "\n"


class AgentCases:
    def __init__(self, candidates: Path, flows: Path, reports: Path):
        self.candidates = candidates.resolve()
        self.flows = flows.resolve()
        self.reports = reports.resolve()

    def directory(self, suite):
        if (not isinstance(suite, str) or not suite or Path(suite).name != suite
                or suite.startswith(".") or "\\" in suite):
            raise ValueError("无效的需求目录")
        parent = self.candidates / suite
        directory = parent / "agent_cases"
        if parent.is_symlink() or directory.is_symlink():
            raise ValueError("探索目录不能是符号链接")
        if directory.exists() and any(p.is_symlink() for p in directory.rglob("*")):
            raise ValueError("探索目录中含有符号链接")
        return directory

    def entries(self, suite):
        root = self.directory(suite)
        seen = set()
        numbers = {}
        for path in sorted(root.glob("*/*.json")):
            data = json.loads(path.read_text(encoding="utf-8"))
            meta = data["agent_metadata"]
            version = meta["version"]
            number = data["case_number"]
            key = (data["id"], version)
            if (data.get("source") != "agent" or not re.fullmatch(r"TC\d{3,}", number)
                    or type(version) is not int or version < 1 or key in seen
                    or numbers.setdefault(number, data["id"]) != data["id"]
                    or not path.parent.name.startswith(number + "_")
                    or path.name != f"{path.parent.name}_agent_{version:03d}.json"):
                raise ValueError(f"探索用例标识或文件名无效 {path}")
            seen.add(key)
            yield path, data

    def list(self, suite, case_id=None):
        return [_summary(p, d) for p, d in self.entries(suite) if not case_id or d["id"] == case_id]

    def get(self, suite, case_id, version):
        for path, data in self.entries(suite):
            if data["id"] == case_id and data["agent_metadata"]["version"] == version:
                return path, data
        raise ValueError(f"找不到探索版本 {suite}/{case_id}/{version}")

    def resolve(self, suite, case_id, version):
        path, data = self.get(suite, case_id, version)
        errors = _flow_case_errors(data, str(path))
        if errors or not data["final_expect_text"]:
            raise ValueError("；".join(errors) or "缺少最终断言")
        check_portable(_formal_case(data))
        info = _summary(path, data)
        origin = {"suite": suite, "source": "agent", "case_file": str(path.relative_to(self.candidates / suite)),
                  "case_number": data["case_number"], "agent_version": version,
                  "case_revision": info["revision"], "review_status": info["review_status"]}
        root = self.candidates / suite
        requirement = {}
        if (root / "candidate.json").is_file():
            try:
                requirement = read_suite(root).manifest.get("requirement", {})
            except CandidateCaseError:
                # An unrelated draft may be mid-edit. This version is standalone.
                pass
        return replace(TestCase.from_mapping(data), origin=origin, requirement=requirement)

    def _number(self, suite, case_id, entries):
        directory = self.directory(suite).parent
        numbers = {d["id"]: d["case_number"] for _, d in entries}
        if case_id in numbers:
            return numbers[case_id]
        if (directory / "candidate.json").is_file():
            for i, item in enumerate(read_suite(directory).manifest["cases"], 1):
                numbers.setdefault(item["id"], item.get("case_number", f"TC{i:03d}"))
        if case_id in numbers:
            return numbers[case_id]
        # A formal-only requirement can have its own exploration history.
        if (self.flows / suite).is_dir():
            items = CaseCatalog(self.flows).list_cases(suite)
            for item in items:
                if item.origin.get("case_number"):
                    numbers.setdefault(item.id, item.origin["case_number"])
            for item in items:
                if item.id not in numbers:
                    n = max([int(v[2:]) for v in numbers.values()] or [0]) + 1
                    numbers[item.id] = item.origin.get("case_number", f"TC{n:03d}")
        if case_id not in numbers:
            raise ValueError("未找到与探索记录对应的候选或正式用例")
        return numbers[case_id]

    def save(self, suite, data, state, run_dir, *, rebuild=False):
        directory = self.directory(suite)
        directory.mkdir(parents=True, exist_ok=True)
        with _lock(directory):
            entries = list(self.entries(suite))
            case_id = data["id"]
            number = self._number(suite, case_id, entries)
            if any(d["case_number"] == number and d["id"] != case_id for _, d in entries):
                raise ValueError("固定编号与已有探索用例冲突")
            data = {**_formal_case(data), "case_number": number, "source": "agent"}
            check_portable(data)
            errors = _flow_case_errors(data, case_id)
            if errors:
                raise ValueError("；".join(errors))
            versions = [(p, d) for p, d in entries if d["id"] == case_id]
            digest = fingerprint(data)
            run_id = state["run_id"]
            previous = [d["agent_metadata"]["version"] for _, d in versions
                        if run_id in d["agent_metadata"]["run_ids"]]
            for path, existing in versions:
                meta = existing["agent_metadata"]
                same = fingerprint(existing) == digest
                if run_id in meta["run_ids"] and (not rebuild or same):
                    return {"saved": True, "operation": "existing", **_summary(path, existing)}
                if same:
                    meta["run_ids"].append(run_id)
                    meta.update(success_count=len(meta["run_ids"]), last_success_at=utc_now())
                    _write(path, _render(existing))
                    return {"saved": True, "operation": "duplicate", **_summary(path, existing)}

            # Retain the high-water mark even if the newest file is removed.
            folder = versions[0][0].parent if versions else directory / case_stem(number, data["title"])
            folder.mkdir(exist_ok=True)
            counter = folder / ".last-version"
            last = int(counter.read_text(encoding="utf-8")) if counter.exists() else 0
            version = max([last] + [d["agent_metadata"]["version"] for _, d in versions]) + 1
            now = utc_now()
            data["agent_metadata"] = {
                "version": version, "source_run_id": run_id, "source": state.get("source"),
                "source_case_revision": state.get("case_revision"), "takeover_step": state.get("current_step"),
                "exploration_result": "PASS", "created_at": now, "last_success_at": now,
                "success_count": 1, "run_ids": [run_id], "pinned": False,
                "review_status": "pending", "replay_status": "pending",
                "fingerprint": digest, "generated_revision": _revision(data),
            }
            if rebuild and previous:
                data["agent_metadata"]["rebuilt_from_version"] = max(previous)
            victim = None
            if len(versions) >= 5:
                available = [(p, d) for p, d in versions if not d["agent_metadata"]["pinned"]]
                if not available:
                    pending = run_dir / "pending-agent-case.json"
                    _write(pending, _render(data))
                    return {"saved": False, "reason": "全部五个版本均已保留", "pending": str(pending)}
                victim, _ = min(available, key=lambda pair: (
                    _summary(*pair)["replay_status"] == "passed", pair[1]["agent_metadata"]["last_success_at"]))
            path = folder / f"{folder.name}_agent_{version:03d}.json"
            if path.exists() or path.with_suffix(".md").exists():
                raise ValueError("版本文件已存在")
            _write(counter, str(version) + "\n")
            _write(path.with_suffix(".md"), _plan(data))
            try:
                _write(path, _render(data))
            except OSError:
                path.with_suffix(".md").unlink(missing_ok=True)
                raise
            if victim:
                try:
                    # Retain the evicted version with the new run's evidence.
                    _write(run_dir / "evicted-agent-case.json", victim.read_text(encoding="utf-8"))
                    victim.unlink()
                except OSError:
                    path.unlink()
                    path.with_suffix(".md").unlink()
                    raise
                victim.with_suffix(".md").unlink(missing_ok=True)
            return {"saved": True, "operation": "created", **_summary(path, data)}

    def update(self, suite, case_id, version, action, *, revision=None, run=None):
        with _lock(self.directory(suite)):
            path, data = self.get(suite, case_id, version)
            meta = data["agent_metadata"]
            if action in {"pin", "unpin"}:
                meta["pinned"] = action == "pin"
            elif revision != _revision(data):
                raise ValueError("探索用例已变化，请重新核对版本摘要")
            elif action in {"approved", "rejected"}:
                meta.update(review_status=action, review_revision=revision, reviewed_at=utc_now())
                _write(path.with_suffix(".md"), _plan(data))
            elif action == "replay":
                passed = run["result"] == "PASS" and not run.get("handoff_id")
                meta.update(replay_status="passed" if passed else "failed", replay_revision=revision,
                            replay_run_id=run["run_id"], replayed_at=utc_now())
            else:
                raise ValueError("无效的探索用例操作")
            _write(path, _render(data))
            return _summary(path, data)

    def promote(self, suite, case_id, version, *, revision, dry_run=False, overwrite=False):
        with _lock(self.directory(suite)):
            path, data = self.get(suite, case_id, version)
            info = _summary(path, data)
            meta = data["agent_metadata"]
            if not CASE_ID_RE.fullmatch(case_id):
                raise ValueError("无效的用例 ID")
            target = self.flows / suite
            if (target.is_symlink() or target.is_relative_to(self.candidates)
                    or self.candidates.is_relative_to(target)
                    or (target.exists() and any(p.is_symlink() for p in target.rglob("*")))):
                raise ValueError("正式目录与候选目录必须独立，且不能包含符号链接")
            current = CaseCatalog(self.flows).list_cases(suite) if target.exists() else []
            names = [c.origin["case_file"] for c in current]
            old = next((c for c in current if c.id == case_id), None)
            name = old.origin["case_file"] if old else f"{case_id}.json"
            if any(c.id != case_id and c.origin.get("case_number") == data["case_number"] for c in current):
                raise ValueError("正式用例已有相同编号，请核对需求和用例 ID")
            if not old and (target / name).exists():
                raise ValueError("正式目录存在未登记的同名文件")
            result = {**info, "target": str(target / name), "overwrite_required": bool(old)}
            if dry_run:
                return result
            if (revision != info["revision"] or info["review_status"] != "approved"
                    or info["replay_status"] != "passed"):
                raise ValueError("晋级前需对当前版本完成独立回放和人工审核")
            replay_id = meta["replay_run_id"]
            if not re.fullmatch(r"run_[A-Za-z0-9_.-]+", replay_id):
                raise ValueError("无效回放记录")
            evidence = json.loads((self.reports / replay_id / "run.json").read_text(encoding="utf-8"))
            if (evidence.get("result") != "PASS" or evidence.get("handoff_id")
                    or evidence.get("independent_replay") != "passed" or evidence.get("status") != "completed"
                    or evidence.get("source") != "agent" or evidence.get("suite") != suite
                    or evidence.get("case_id") != case_id or evidence.get("case_revision") != revision
                    or evidence.get("agent_version") != version or evidence.get("run_id") != replay_id):
                raise ValueError("独立回放报告与当前版本不一致")
            if old and not overwrite:
                raise ValueError("正式用例已存在，需明确指定 overwrite")
            parent = self.flows.parent
            if (parent / ".case-backups").is_symlink():
                raise ValueError("备份目录不可为符号链接")
            self.flows.mkdir(parents=True, exist_ok=True)
            backup = None
            with tempfile.TemporaryDirectory(dir=parent, prefix=".publish-") as tmp:
                stage = Path(tmp) / suite
                if target.exists():
                    shutil.copytree(target, stage)
                else:
                    stage.mkdir()
                if not old:
                    names.append(name)
                (stage / name).write_text(_render(_formal_case(data)), encoding="utf-8")
                (stage / ORDER_FILE).write_text(_render(names), encoding="utf-8")
                plan = stage / "test-plan.md"
                overview = plan.read_text(encoding="utf-8") if plan.exists() else ""
                section = _plan(data)
                # Replace only the matching step table, preserving unrelated notes.
                pattern = (r"(^### [^\n]*`" + re.escape(case_id) +
                           r"`[^\n]*\n(?:(?!### |\|)[^\n]*\n)*)"
                           r"(?:\|[^\n]*\n)+(?:\n最终(?:核对 |预期：)[^\n]*\n)?")
                table = section.split("\n\n", 1)[1]
                updated, count = re.subn(pattern, lambda m: m[1] + table + "\n", overview, count=1, flags=re.M)
                if not count:
                    updated = overview.rstrip() + "\n\n" + section
                plan.write_text(updated, encoding="utf-8")
                CaseCatalog(Path(tmp)).find(case_id, suite)
                if target.exists():
                    backup = parent / ".case-backups" / uuid.uuid4().hex / suite
                    backup.parent.mkdir(parents=True)
                    target.rename(backup)
                try:
                    stage.rename(target)
                except OSError:
                    if backup:
                        backup.rename(target)
                    raise
            meta.update(promoted_at=utc_now(), promoted_revision=revision)
            _write(path, _render(data))
            return {**result, "promoted": True, "backup": str(backup) if backup else None}
