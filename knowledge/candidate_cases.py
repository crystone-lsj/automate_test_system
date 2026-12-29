"""Validate and promote candidate case drafts and requirement suites."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import tempfile
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

ORDER_FILE = ".suite-order"
CASE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
ALLOWED_REVIEW_STATUSES = {"draft", "pending", "approved", "rejected"}
SUITE_SCHEMA_VERSION = "phase5.candidate-suite.v1"
LEGACY_SCHEMA_VERSION = "phase5.candidate-case.v1"


class CandidateCaseError(RuntimeError):
    """Raised for invalid or unsafe candidate case operations."""


def _load_json(path: str | Path) -> dict[str, Any]:
    try:
        value = json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise CandidateCaseError(f"无法读取候选用例文件：{path}") from exc
    if not isinstance(value, dict):
        raise CandidateCaseError("候选用例文件顶层必须是对象")
    return value


def _relative_path_error(value: Any, field: str, suffix: str) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return f"{field} 不能为空"
    relative = Path(value)
    if relative.is_absolute() or ".." in relative.parts or value in {".", ".."}:
        return f"{field} 必须是目录内的相对路径"
    if relative.suffix.lower() != suffix:
        return f"{field} 必须使用 {suffix} 文件"
    return None


def _inside(base: Path, relative: str) -> Path | None:
    try:
        result = (base / relative).resolve()
        result.relative_to(base.resolve())
    except (OSError, ValueError):
        return None
    return result


def _review_errors(value: dict[str, Any]) -> list[str]:
    review = value.get("review")
    if not isinstance(review, dict):
        return ["review 必须是对象"]
    if not isinstance(review.get("status"), str) or review["status"] not in ALLOWED_REVIEW_STATUSES:
        return ["review.status 必须是 draft、pending、approved 或 rejected"]
    return []


def step_option_errors(step: dict[str, Any], label: str) -> list[str]:
    errors = []
    if step.get("match_mode", "normalized") not in ("normalized", "exact"):
        errors.append(f"{label}.match_mode 必须是 normalized 或 exact")
    if step.get("expect_change") is not None and type(step["expect_change"]) is not bool:
        errors.append(f"{label}.expect_change 必须是布尔值")
    count = step.get("max_scrolls", 4)
    if type(count) is not int or not 1 <= count <= 20:
        errors.append(f"{label}.max_scrolls 必须是 1 至 20 的整数")
    return errors


def goal_errors(goals, label):
    if not goals or (isinstance(goals, list) and all(isinstance(g, str) for g in goals)):
        return []
    if not isinstance(goals, list):
        return [f"{label}.goals 必须是目标数组"]
    seen = set()
    for goal in goals:
        if (not isinstance(goal, dict) or not isinstance(goal.get("id"), str)
                or not goal["id"].strip() or goal["id"] in seen):
            return [f"{label}.goals 需要唯一的目标 id"]
        seen.add(goal["id"])
        if not any(goal.get(k) for k in ("expect_text", "button", "header", "group")):
            return [f"{label}.goals 必须提供可观察的目标条件"]
        if "can_finish" in goal and (type(goal["can_finish"]) is not bool
                                     or not goal.get("via") or not goal.get("header")):
            return [f"{label}.goals 的可结束目标需要入口和详情标题"]
        for key in ("header", "button", "via", "from_goal", "same_prefix_as"):
            if key in goal and (not isinstance(goal[key], str) or not goal[key].strip()):
                return [f"{label}.goals 的 {key} 必须是非空文本"]
        for key in ("expect_text", "group"):
            items = goal.get(key, [])
            if (not isinstance(items, list) or not all(isinstance(i, str) and i.strip() for i in items)
                    or (key == "group" and key in goal and len(items) != 2)):
                return [f"{label}.goals 的 {key} 条件无效"]
    headers = {g["id"] for g in goals if g.get("header")}
    if any("same_prefix_as" in g and (not g.get("header") or g["same_prefix_as"] not in headers)
           for g in goals):
        return [f"{label}.goals 需要有效的标题对照目标"]
    if any("from_goal" in g and (g["from_goal"] not in seen or not g.get("via")
                                 or g["from_goal"] == g["id"]) for g in goals):
        return [f"{label}.goals 的入口来源无效"]
    return []


def _flow_case_errors(case: Any, label: str) -> list[str]:
    errors: list[str] = []
    if not isinstance(case, dict):
        return [f"{label} 必须是对象"]
    errors.extend(goal_errors(case.get("goals"), label))
    case_id = case.get("id")
    if not isinstance(case_id, str) or not CASE_ID_RE.fullmatch(case_id):
        errors.append(f"{label}.id 必须使用小写字母、数字、点、下划线或连字符")
    for field in ("title", "app"):
        if not isinstance(case.get(field), str) or not case[field].strip():
            errors.append(f"{label}.{field} 不能为空")
    steps = case.get("steps")
    if not isinstance(steps, list) or not steps:
        errors.append(f"{label}.steps 必须包含至少一个步骤")
    else:
        step_ids: set[str] = set()
        for step_index, step in enumerate(steps):
            label_step = f"{label}.steps[{step_index}]"
            if not isinstance(step, dict):
                errors.append(f"{label_step} 必须是对象")
                continue
            errors.extend(step_option_errors(step, label_step))
            step_id = step.get("id")
            if not isinstance(step_id, str) or not step_id.strip():
                errors.append(f"{label_step}.id 不能为空")
            elif Path(step_id).name != step_id or "\x00" in step_id:
                errors.append(f"{label_step}.id 不可用作证据文件名")
            elif step_id in step_ids:
                errors.append(f"{label} 存在重复步骤 id：{step_id}")
            else:
                step_ids.add(step_id)
            if not isinstance(step.get("tool"), str) or not step["tool"].strip():
                errors.append(f"{label_step}.tool 不能为空")
    final_expect = case.get("final_expect_text")
    if not isinstance(final_expect, list) or not all(isinstance(item, str) for item in final_expect):
        errors.append(f"{label}.final_expect_text 必须是字符串数组")
    return errors


def _legacy_case_errors(case: Any, index: int) -> list[str]:
    errors = _flow_case_errors(case, f"cases[{index}]")
    if not isinstance(case, dict):
        return errors
    error = _relative_path_error(case.get("description_file"), f"cases[{index}].description_file", ".md")
    if error:
        errors.append(error)
    return errors


def _description_errors(case: dict[str, Any], index: int, draft_path: Path | None) -> list[str]:
    description_file = case.get("description_file")
    error = _relative_path_error(description_file, f"cases[{index}].description_file", ".md")
    if error or draft_path is None:
        return []
    description_path = _inside(draft_path.parent, description_file)
    if description_path is None:
        return [f"cases[{index}].description_file 不得访问候选文件目录之外的路径"]
    if not description_path.is_file():
        return [f"cases[{index}].description_file 不存在：{description_file}"]
    try:
        content = description_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return [f"cases[{index}].description_file 无法读取：{description_file}"]
    return [] if content.strip() else [f"cases[{index}].description_file 不能为空：{description_file}"]


def validate_draft(value: dict[str, Any], draft_path: str | Path | None = None) -> list[str]:
    errors: list[str] = []
    if value.get("schema_version") != LEGACY_SCHEMA_VERSION:
        errors.append(f"schema_version 必须是 {LEGACY_SCHEMA_VERSION}")
    errors.extend(_review_errors(value))
    cases = value.get("cases")
    if not isinstance(cases, list) or not cases:
        errors.append("cases 必须包含至少一个候选用例")
        return errors
    path = Path(draft_path).expanduser().resolve() if draft_path else None
    case_ids: set[str] = set()
    description_files: set[str] = set()
    for index, case in enumerate(cases):
        errors.extend(_legacy_case_errors(case, index))
        if not isinstance(case, dict):
            continue
        errors.extend(_description_errors(case, index, path))
        case_id = case.get("id")
        if isinstance(case_id, str):
            if case_id in case_ids:
                errors.append(f"存在重复候选用例 id：{case_id}")
            case_ids.add(case_id)
        description_file = case.get("description_file")
        if isinstance(description_file, str) and description_file.strip():
            normalized = str(Path(description_file))
            if normalized in description_files:
                errors.append(f"存在重复候选用例说明文件：{description_file}")
            description_files.add(normalized)
    return errors


def _suite_errors(value: dict[str, Any], suite_dir: Path, files: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    if value.get("schema_version") != SUITE_SCHEMA_VERSION:
        errors.append(f"schema_version 必须是 {SUITE_SCHEMA_VERSION}")
    errors.extend(_review_errors(value))

    requirement = value.get("requirement")
    if not isinstance(requirement, dict):
        errors.append("requirement 必须是对象")
    else:
        if not isinstance(requirement.get("title"), str) or not requirement["title"].strip():
            errors.append("requirement.title 不能为空")
        directory_name = requirement.get("directory_name")
        if not isinstance(directory_name, str) or not directory_name.strip():
            errors.append("requirement.directory_name 不能为空")
        elif directory_name != suite_dir.name:
            errors.append("requirement.directory_name 必须与候选目录名称一致")

    overview_file = value.get("overview_file")
    error = _relative_path_error(overview_file, "overview_file", ".md")
    if error:
        errors.append(error)
    elif ORDER_FILE in Path(overview_file).parts:
        errors.append("overview_file 不能占用套件顺序文件")
    elif isinstance(overview_file, str):
        overview_path = _inside(suite_dir, overview_file)
        if overview_path is None:
            errors.append("overview_file 不得访问候选目录之外的路径")
        elif "agent_cases" in Path(overview_file).parts or overview_path != suite_dir.resolve() / overview_file:
            errors.append("overview_file 不可指向探索目录或符号链接")
        elif not overview_path.is_file():
            errors.append(f"overview_file 不存在：{overview_file}")
        else:
            try:
                files[overview_file] = overview_path.read_text(encoding="utf-8")
                if not files[overview_file].strip():
                    errors.append(f"overview_file 不能为空：{overview_file}")
            except (OSError, UnicodeError):
                errors.append(f"overview_file 无法读取：{overview_file}")

    cases = value.get("cases")
    if not isinstance(cases, list) or not cases:
        errors.append("cases 必须包含至少一个候选用例文件")
        return errors
    case_ids: set[str] = set()
    case_files: set[str] = set()
    numbers = set()
    for index, item in enumerate(cases):
        label = f"cases[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{label} 必须是对象")
            continue
        case_file = item.get("file")
        error = _relative_path_error(case_file, f"{label}.file", ".json")
        if error:
            errors.append(error)
            continue
        if Path(case_file).name == "candidate.json" or str(Path(case_file)) != case_file or ORDER_FILE in Path(case_file).parts:
            errors.append(f"{label}.file 必须使用规范路径且不能指向候选清单")
            continue
        if "agent_cases" in Path(case_file).parts:
            errors.append(f"{label} 不能引用 Agent 探索用例")
            continue
        if case_file in case_files:
            errors.append(f"存在重复候选用例文件：{case_file}")
            continue
        case_files.add(case_file)
        case_path = _inside(suite_dir, case_file)
        if case_path is None:
            errors.append(f"{label}.file 不得访问候选目录之外的路径")
            continue
        if case_path != suite_dir.resolve() / case_file:
            errors.append(f"{label}.file 不可指向符号链接")
            continue
        if not case_path.is_file():
            errors.append(f"{label}.file 不存在：{case_file}")
            continue
        try:
            case = _load_json(case_path)
        except CandidateCaseError as exc:
            errors.append(str(exc))
            continue
        if case.get("source") == "agent" or "agent_metadata" in case:
            errors.append(f"{label} 不能通过普通候选清单发布探索用例")
        number = item.get("case_number")
        if number is not None or case.get("case_number") is not None or value.get("layout_version") == 2:
            if (not isinstance(number, str) or not re.fullmatch(r"TC[0-9]{3,}", number)
                    or number in numbers or number != case.get("case_number")):
                errors.append(f"{label} 需要唯一且与 JSON 一致的 case_number")
            else:
                numbers.add(number)
            if value.get("layout_version") == 2 and not case_file.startswith(f"cases/{number}_"):
                errors.append(f"{label} 必须位于 cases/ 并以固定编号开头")
        files[case_file] = case
        errors.extend(_flow_case_errors(case, f"{label}.data"))
        actual_id = case.get("id")
        if item.get("id") != actual_id:
            errors.append(f"{label}.id 与 {case_file} 中的 id 不一致")
        if isinstance(actual_id, str) and actual_id in case_ids:
            errors.append(f"存在重复候选用例 id：{actual_id}")
        elif isinstance(actual_id, str):
            case_ids.add(actual_id)
    return errors


def _load_input(path: str | Path) -> tuple[dict[str, Any], Path, str]:
    source = Path(path).expanduser()
    if source.is_dir():
        manifest = source / "candidate.json"
        if manifest.is_symlink() or not manifest.is_file():
            raise CandidateCaseError(f"候选需求目录缺少 candidate.json：{source}")
        return _load_json(manifest), manifest.resolve(), "suite"
    if source.is_symlink():
        raise CandidateCaseError("候选清单不能是符号链接")
    value = _load_json(source)
    mode = "suite" if value.get("schema_version") == SUITE_SCHEMA_VERSION else "legacy"
    return value, source.resolve(), mode


def content_digest(value: Any) -> str:
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class CandidateSuite:
    source: Path
    manifest: dict[str, Any]
    files: dict[str, Any]
    revision: str

    @property
    def status(self) -> str:
        review = self.manifest["review"]
        if review["status"] == "approved" and review.get("reviewed_revision") != self.revision:
            return "pending"
        return review["status"]

    def summary(self) -> dict[str, Any]:
        review = self.manifest["review"]
        return {"revision": self.revision, "review_status": self.status,
                "recorded_status": review["status"], "reviewed_revision": review.get("reviewed_revision")}


def read_suite(path: str | Path) -> CandidateSuite:
    value, source, mode = _load_input(path)
    if mode != "suite" or source.name != "candidate.json":
        raise CandidateCaseError("需要候选套件目录或 candidate.json")
    files: dict[str, Any] = {}
    errors = _suite_errors(value, source.parent, files)
    if errors:
        raise CandidateCaseError("候选需求目录校验失败：" + "；".join(errors))
    # Bind review to the ordered manifest, case contents and the human review plan.
    business = {k: v for k, v in value.items() if k not in {"review", "execution", "promotion", "updated_at", "generated_at"}}
    return CandidateSuite(source, value, files, content_digest([business, files]))


def review_suite(path: str | Path, status: str, *, revision: str | None = None) -> dict[str, Any]:
    suite = read_suite(path)
    if status not in ALLOWED_REVIEW_STATUSES:
        raise CandidateCaseError("无效审核状态")
    if revision is not None and revision != suite.revision:
        raise CandidateCaseError("候选内容已变化，请核对当前版本")
    review = suite.manifest["review"]
    review.update(status=status, reviewed_revision=suite.revision if status == "approved" else None,
                  reviewed_at=datetime.now(timezone.utc).isoformat())
    with tempfile.TemporaryDirectory(dir=suite.source.parent) as tmp:
        staged = Path(tmp) / "manifest"
        staged.write_text(_render(suite.manifest), encoding="utf-8")
        staged.replace(suite.source)
    return suite.summary()


def _render(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


def validate_command(path: str | Path) -> tuple[bool, list[str]]:
    try:
        value, source, mode = _load_input(path)
        if mode == "suite":
            read_suite(path)
            return True, []
        errors = validate_draft(value, source)
    except CandidateCaseError as exc:
        return False, [str(exc)]
    return not errors, errors


def _formal_case(case: dict[str, Any]) -> dict[str, Any]:
    allowed = ("id", "case_number", "title", "app", "steps", "final_expect_text", "goals", "guidance")
    return {key: case[key] for key in allowed if key in case}


def _promote_legacy(value: dict[str, Any], source: Path, flows_dir: Path, overwrite: bool) -> list[str]:
    errors = validate_draft(value, source)
    if errors:
        raise CandidateCaseError("候选用例校验失败：" + "；".join(errors))
    if value["review"]["status"] != "approved":
        raise CandidateCaseError("只有 review.status=approved 的候选用例才能进入 flows")
    flows_dir.mkdir(parents=True, exist_ok=True)
    items: list[tuple[dict[str, Any], Path, Path, Path]] = []
    for case in value["cases"]:
        target = flows_dir / f"{case['id']}.json"
        description_target = flows_dir / f"{case['id']}.md"
        description_source = (source.parent / case["description_file"]).resolve()
        if not overwrite and target.exists():
            raise CandidateCaseError(f"正式用例已存在，拒绝覆盖：{target}")
        if not overwrite and description_target.exists():
            raise CandidateCaseError(f"正式用例说明已存在，拒绝覆盖：{description_target}")
        items.append((case, target, description_target, description_source))
    promoted: list[str] = []
    for case, target, description_target, description_source in items:
        target.write_text(json.dumps(_formal_case(case), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        description_target.write_text(description_source.read_text(encoding="utf-8"), encoding="utf-8")
        promoted.extend((str(target), str(description_target)))
    return promoted


def promotion_plan(suite: CandidateSuite, flows_dir: Path) -> tuple[Path, dict[str, str], dict[str, Any]]:
    root = flows_dir.expanduser().resolve()
    target = root / suite.source.parent.name
    if (target.is_symlink() or (target.exists() and not target.is_dir())
            or suite.source.parent.is_relative_to(target) or target.is_relative_to(suite.source.parent)):
        raise CandidateCaseError("正式目录必须与候选目录独立，且不能是符号链接")
    outputs = {name: _render(_formal_case(data)) if name.endswith(".json") else data
               for name, data in suite.files.items()}
    outputs[ORDER_FILE] = _render([item["file"] for item in suite.manifest["cases"]])
    old = {}
    if target.exists():
        for path in target.rglob("*"):
            if path.is_symlink():
                raise CandidateCaseError(f"正式目录含符号链接，无法安全覆盖：{path}")
            if path.is_file():
                old[str(path.relative_to(target))] = path
    changes = {
        "target": str(target), **suite.summary(),
        "added": sorted(outputs.keys() - old.keys()),
        "changed": sorted(k for k in old.keys() & outputs.keys() if old[k].read_bytes() != outputs[k].encode()),
        "old_only": sorted(old.keys() - outputs.keys()),
    }
    return target, outputs, changes


def publish_suite(suite: CandidateSuite, flows_dir: Path, *, overwrite: bool = False,
                  dry_run: bool = False) -> dict[str, Any]:
    target, outputs, changes = promotion_plan(suite, flows_dir)
    if dry_run:
        return changes
    if suite.status != "approved":
        raise CandidateCaseError("当前版本没有有效审核记录，请先审核确认并用 review 记录版本")
    if target.exists() and not overwrite:
        raise CandidateCaseError(f"正式需求目录已存在，拒绝覆盖：{target}")
    # Stage outside flows so discovery never runs unfinished files or backups.
    parent = target.parent.parent
    if (parent / ".case-backups").is_symlink():
        raise CandidateCaseError("备份目录不能是符号链接")
    target.parent.mkdir(parents=True, exist_ok=True)
    backup = None
    with tempfile.TemporaryDirectory(dir=parent, prefix=".publish-") as tmp:
        staged = Path(tmp) / target.name
        for name, text in outputs.items():
            output = staged / name
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(text, encoding="utf-8")
        current = read_suite(suite.source)
        if current.revision != suite.revision or current.status != "approved":
            raise CandidateCaseError("候选内容或审核状态在晋级期间发生变化")
        if target.exists():
            if not overwrite or target.is_symlink():
                raise CandidateCaseError("目标在晋级期间发生变化")
            backup = parent / ".case-backups" / uuid.uuid4().hex / target.name
            backup.parent.mkdir(parents=True)
            target.rename(backup)
        try:
            staged.rename(target)
        except OSError:
            if backup is not None:
                backup.rename(target)
            raise
    return {**changes, "backup": str(backup) if backup else None,
            "promoted": [str(target / name) for name in outputs if name != ORDER_FILE]}


def promote_draft(path: str | Path, flows_dir: str | Path, *, overwrite: bool = False) -> list[str]:
    value, source, mode = _load_input(path)
    if mode == "suite":
        return publish_suite(read_suite(path), Path(flows_dir), overwrite=overwrite)["promoted"]
    return _promote_legacy(value, source, Path(flows_dir).expanduser(), overwrite)


def case_stem(number: str, title: str) -> str:
    safe = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", title.strip())
    return number + "_" + safe.encode("utf-8")[:180].decode("utf-8", "ignore")


def migrate_suite(path: str | Path, *, dry_run: bool = False) -> dict[str, Any]:
    suite = read_suite(path)
    root = suite.source.parent
    if any(p.is_symlink() for p in root.rglob("*")):
        raise CandidateCaseError("候选目录含符号链接，不能自动迁移")
    manifest = suite.manifest
    plan = manifest["overview_file"]
    overview = suite.files[plan]
    used = {item.get("case_number") for item in manifest["cases"]}
    next_id = 1
    moves = {}
    for item in manifest["cases"]:
        old = item["file"]
        while f"TC{next_id:03d}" in used:
            next_id += 1
        number = item.get("case_number") or f"TC{next_id:03d}"
        used.add(number)
        data = suite.files[old]
        new = f"cases/{case_stem(number, data['title'])}.json"
        if old != new and (root / new).exists():
            raise CandidateCaseError(f"迁移目标已存在：{new}")
        item.update(case_number=number, file=new)
        data["case_number"] = number
        moves[old] = new
        overview = overview.replace(old, new)
    manifest["layout_version"] = 2
    changed = {a: b for a, b in moves.items() if a != b}
    if dry_run or (not changed and (root / "agent_cases").is_dir()):
        return {"moves": changed, "dry_run": dry_run}
    with tempfile.TemporaryDirectory(dir=root.parent, prefix=".layout-") as temp:
        staged = Path(temp) / root.name
        shutil.copytree(root, staged)
        (staged / "cases").mkdir(exist_ok=True)
        (staged / "agent_cases").mkdir(exist_ok=True)
        (staged / "agent_cases" / ".gitkeep").touch()
        for old, new in moves.items():
            (staged / new).write_text(_render(suite.files[old]), encoding="utf-8")
            if old != new:
                (staged / old).unlink()
        (staged / plan).write_text(overview, encoding="utf-8")
        (staged / "candidate.json").write_text(_render(manifest), encoding="utf-8")
        updated = read_suite(staged)
        if read_suite(root).revision != suite.revision:
            raise CandidateCaseError("迁移过程中候选已变化")
        backup = Path(temp) / ".original"
        root.rename(backup)
        try:
            staged.rename(root)
        except OSError:
            backup.rename(root)
            raise
    return {"moves": changed, **updated.summary()}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="校验或晋级候选用例需求目录")
    sub = parser.add_subparsers(dest="command", required=True)
    migrate = sub.add_parser("migrate", help="迁移到 cases 和 agent_cases 双目录")
    migrate.add_argument("--input", required=True)
    migrate.add_argument("--dry-run", action="store_true")
    validate = sub.add_parser("validate", help="校验候选用例 JSON 或需求目录")
    validate.add_argument("--input", required=True)
    validate.add_argument("--context", help="使用 prepare 或 context 结果额外检查候选套件的回归缺口")
    review = sub.add_parser("review", help="只记录当前版本的人工审核，保留候选")
    review.add_argument("--input", required=True)
    review.add_argument("--status", choices=sorted(ALLOWED_REVIEW_STATUSES), required=True)
    review.add_argument("--revision", help="验证人工审核的版本与当前内容一致")
    promote = sub.add_parser("promote", help="将已审核候选用例或需求目录写入正式 flows")
    promote.add_argument("--input", required=True)
    promote.add_argument("--flows-dir", required=True)
    promote.add_argument("--overwrite", action="store_true")
    promote.add_argument("--dry-run", action="store_true", help="仅列出套件晋级差异")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "migrate":
            result = migrate_suite(args.input, dry_run=args.dry_run)
        elif args.command == "review":
            result = review_suite(args.input, args.status, revision=args.revision)
        else:
            value, source, mode = _load_input(args.input)
            if args.command == "validate":
                if mode == "suite":
                    suite = read_suite(args.input)
                    result = {"valid": True, "errors": [], **suite.summary()}
                    if args.context:
                        from .regression import audit_suite
                        result["regression"] = audit_suite(suite, _load_json(args.context))
                elif args.context:
                    raise CandidateCaseError("--context 需要需求目录或新版 candidate.json")
                else:
                    errors = validate_draft(value, source)
                    result = {"valid": not errors, "errors": errors}
            elif mode == "suite":
                result = publish_suite(read_suite(args.input), Path(args.flows_dir),
                                       overwrite=args.overwrite, dry_run=args.dry_run)
            elif args.dry_run:
                raise CandidateCaseError("预览仅支持候选套件")
            else:
                result = {"promoted": _promote_legacy(value, source, Path(args.flows_dir), args.overwrite)}
            if args.command == "promote" and not args.dry_run:
                result["promoted_at"] = datetime.now(timezone.utc).isoformat()
    except (CandidateCaseError, OSError, UnicodeError) as exc:
        result = {"error": str(exc)}
        if args.command == "validate":
            result.update(valid=False, errors=[str(exc)])
    ok = result.get("valid", "error" not in result)
    print(_render({"ok": ok, **result}), end="")
    return 0 if ok else (1 if args.command == "validate" else 2)


if __name__ == "__main__":
    raise SystemExit(main())
