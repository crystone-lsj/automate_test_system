"""Validate and promote candidate case drafts and requirement suites."""

from __future__ import annotations

import argparse
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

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
    if review.get("status") not in ALLOWED_REVIEW_STATUSES:
        return ["review.status 必须是 draft、pending、approved 或 rejected"]
    return []


def _flow_case_errors(case: Any, label: str) -> list[str]:
    errors: list[str] = []
    if not isinstance(case, dict):
        return [f"{label} 必须是对象"]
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
            step_id = step.get("id")
            if not isinstance(step_id, str) or not step_id.strip():
                errors.append(f"{label_step}.id 不能为空")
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


def _suite_errors(value: dict[str, Any], suite_dir: Path) -> list[str]:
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
    elif isinstance(overview_file, str):
        overview_path = _inside(suite_dir, overview_file)
        if overview_path is None:
            errors.append("overview_file 不得访问候选目录之外的路径")
        elif not overview_path.is_file():
            errors.append(f"overview_file 不存在：{overview_file}")
        else:
            try:
                if not overview_path.read_text(encoding="utf-8").strip():
                    errors.append(f"overview_file 不能为空：{overview_file}")
            except (OSError, UnicodeError):
                errors.append(f"overview_file 无法读取：{overview_file}")

    cases = value.get("cases")
    if not isinstance(cases, list) or not cases:
        errors.append("cases 必须包含至少一个候选用例文件")
        return errors
    case_ids: set[str] = set()
    case_files: set[str] = set()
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
        if case_file in case_files:
            errors.append(f"存在重复候选用例文件：{case_file}")
            continue
        case_files.add(case_file)
        case_path = _inside(suite_dir, case_file)
        if case_path is None:
            errors.append(f"{label}.file 不得访问候选目录之外的路径")
            continue
        if not case_path.is_file():
            errors.append(f"{label}.file 不存在：{case_file}")
            continue
        try:
            case = _load_json(case_path)
        except CandidateCaseError as exc:
            errors.append(str(exc))
            continue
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
        if not manifest.is_file():
            raise CandidateCaseError(f"候选需求目录缺少 candidate.json：{source}")
        return _load_json(manifest), manifest.resolve(), "suite"
    value = _load_json(source)
    mode = "suite" if value.get("schema_version") == SUITE_SCHEMA_VERSION else "legacy"
    return value, source.resolve(), mode


def validate_command(path: str | Path) -> tuple[bool, list[str]]:
    try:
        value, source, mode = _load_input(path)
        errors = _suite_errors(value, source.parent) if mode == "suite" else validate_draft(value, source)
    except CandidateCaseError as exc:
        return False, [str(exc)]
    return not errors, errors


def _formal_case(case: dict[str, Any]) -> dict[str, Any]:
    allowed = ("id", "title", "app", "steps", "final_expect_text")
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


def _promote_suite(value: dict[str, Any], source: Path, flows_dir: Path, overwrite: bool) -> list[str]:
    suite_dir = source.parent
    errors = _suite_errors(value, suite_dir)
    if errors:
        raise CandidateCaseError("候选需求目录校验失败：" + "；".join(errors))
    if value["review"]["status"] != "approved":
        raise CandidateCaseError("只有 review.status=approved 的候选需求目录才能进入 flows")
    target_dir = flows_dir / suite_dir.name
    if target_dir.exists() and not overwrite:
        raise CandidateCaseError(f"正式需求目录已存在，拒绝覆盖：{target_dir}")
    files: list[tuple[Path, Path]] = []
    for item in value["cases"]:
        relative = Path(item["file"])
        files.append(((suite_dir / relative).resolve(), target_dir / relative))
    overview_relative = Path(value["overview_file"])
    files.append(((suite_dir / overview_relative).resolve(), target_dir / overview_relative))
    target_dir.mkdir(parents=True, exist_ok=True)
    promoted: list[str] = []
    for source_file, target in files:
        target.parent.mkdir(parents=True, exist_ok=True)
        if source_file.suffix.lower() == ".json":
            case = _load_json(source_file)
            target.write_text(json.dumps(_formal_case(case), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        else:
            target.write_text(source_file.read_text(encoding="utf-8"), encoding="utf-8")
        promoted.append(str(target))
    return promoted


def promote_draft(path: str | Path, flows_dir: str | Path, *, overwrite: bool = False) -> list[str]:
    value, source, mode = _load_input(path)
    if mode == "suite" or value.get("schema_version") == SUITE_SCHEMA_VERSION:
        return _promote_suite(value, source, Path(flows_dir).expanduser(), overwrite)
    return _promote_legacy(value, source, Path(flows_dir).expanduser(), overwrite)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="校验或晋级候选用例需求目录")
    sub = parser.add_subparsers(dest="command", required=True)
    validate = sub.add_parser("validate", help="校验候选用例 JSON 或需求目录")
    validate.add_argument("--input", required=True)
    promote = sub.add_parser("promote", help="将已审核候选用例或需求目录写入正式 flows")
    promote.add_argument("--input", required=True)
    promote.add_argument("--flows-dir", required=True)
    promote.add_argument("--overwrite", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "validate":
        valid, errors = validate_command(args.input)
        print(json.dumps({"ok": valid, "valid": valid, "errors": errors}, ensure_ascii=False, indent=2))
        return 0 if valid else 1
    try:
        promoted = promote_draft(args.input, args.flows_dir, overwrite=args.overwrite)
    except CandidateCaseError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        return 2
    print(json.dumps({"ok": True, "promoted": promoted, "promoted_at": datetime.now(timezone.utc).isoformat()}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

