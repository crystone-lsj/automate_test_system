"""Build a bounded, evidence-linked impact analysis from committed iOS and H5 source."""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import asdict
from difflib import SequenceMatcher
from pathlib import PurePosixPath

from .change_reader import GitChangeError, GitChangeReader
from .impact_cache import cached_impact
from .source_links import EXTENSIONS, WEB, classify, clean, relationships

# Scan budgets are separate from the output budget. Never return a file fragment
# as if it were a complete source file.
MAX_SCAN_BYTES = 80_000_000
MAX_BLOB_BYTES = 1_000_000
MAX_RELATED = 48
MAX_OUTPUT_BYTES = 2_000_000
DEPTH = 2


def add_impact_args(parser):
    parser.add_argument("--h5-repo", help="补充扫描本地 H5 仓库或应用子目录，按桥接事件关联")
    parser.add_argument("--h5-head", help="补充 H5 仓库的分支或提交，默认 HEAD")
    parser.add_argument("--impact-cache-dir", help="指定本地源码影响分析缓存目录")
    cache = parser.add_mutually_exclusive_group()
    cache.add_argument("--impact-refresh", action="store_true", help="重新分析并更新当前 Git 快照的缓存")
    cache.add_argument("--no-impact-cache", action="store_true", help="本次跳过影响分析缓存读写")


def _resolve_h5(repo, head):
    reader = GitChangeReader(repo)
    reader._ensure_repository()
    return reader, reader.commit_id(head or "HEAD")


def read_with_impact(reader, args):
    if args.h5_head and not args.h5_repo:
        raise GitChangeError("--h5-head 需要 --h5-repo")
    git = reader.read(base=args.base, head=args.head).to_dict()
    if not any(PurePosixPath(f["path"]).suffix.lower() in EXTENSIONS for f in git["changed_files"]):
        git["impact"] = analyze(git, reader)
        git["impact_cache"] = {"status": "skipped", "reason": git["impact"]["gaps"][0]["reason"]}
        return git
    h5 = _resolve_h5(args.h5_repo, args.h5_head) if args.h5_repo else None

    def compute():
        return analyze(git, reader, h5_snapshot=h5)

    if args.no_impact_cache:
        git["impact"], git["impact_cache"] = compute(), {"status": "disabled"}
    else:
        limits = dict(output=MAX_OUTPUT_BYTES, scan=MAX_SCAN_BYTES, blob=MAX_BLOB_BYTES,
                      related=MAX_RELATED, depth=DEPTH)
        git["impact"], git["impact_cache"] = cached_impact(
            git, reader, h5, limits, compute, directory=args.impact_cache_dir, refresh=args.impact_refresh)
    return git

# These are hints for review, not a catalogue of required controls. Unknown
# controls remain discoverable through action bindings and the full source.
_SIGNALS = {
    "倍速播放": (r"倍速|播放速度|playbackRate|play(?:back)?Speed|speed(?:Button|Options|Changed|Control|Menu)|setRate\b",
             "切换倍速后检查实际播放速度，以及页面切换前后的速率状态"),
    "锁定与解锁": (r"锁屏|解锁|锁定|lock(?:Btn|Button|Screen|Controls?|Player|Tapped|Action)|screenLock|isLocked\b",
               "检查锁定后手势和新增入口的响应范围，以及解锁后控件能否恢复"),
    "进度条拖动": (r"进度条|seekTo|seekBar|UISlider|slider(?:Gesture|Touch|ValueChanged|Drag|View)|onSeek|type=[\"']range",
               "检查拖动、松手后播放位置和手势冲突"),
    "播放与暂停": (r"播放暂停|暂停播放|playOrPause|playPause|(?:\bplay|\bpause)\s*[\](]|pausePlayback|isPlaying\b",
               "检查播放、暂停及离开页面返回后的播放状态"),
    "全屏切换": (r"全屏|fullScreen|landscapeRight|landscapeLeft", "检查全屏切换后的布局与控件可操作性"),
    "拍照与相机": (r"拍照|takePhoto|takePicture|photoCapture|openCamera|cameraPicker|capturePhoto|photoButton",
               "检查相机打开、取消、返回以及与原有交互的衔接"),
    "提交与上传": (r"提交|上传|upload(?:File|Image|Photo|Task)|submit(?:Homework|Answer|Button|Form)|\bsubmit\(",
               "检查重复提交、上传失败、重试和返回后的数据一致性"),
    "页面生命周期": (r"viewWillAppear|viewDidAppear|viewWillDisappear|didEnterBackground|onActivated|onDeactivated|onUnmounted",
                "检查离开、恢复、前后台切换后的页面状态及事件重复注册"),
    "手势交互": (r"GestureRecognizer|onPanGesture|touchmove|touchstart|@swipe|onSwipe|onDrag",
             "检查新增控件、遮罩与原有滑动或点击手势是否冲突"),
}
_SIGNALS = {k: (re.compile(pattern, re.I), risk) for k, (pattern, risk) in _SIGNALS.items()}
_ACTION = re.compile(
    r"""(?:[@#]selector\(\s*(?:self\.)?|@IBAction\s+func\s+|(?:@|v-on:)(?:click|tap|change|input|submit|touch\w*)(?:\.\w+)*\s*=\s*["']\s*|on(?:Click|Change|Press)=\{\s*|\.on(?:Tap|Change)\(\s*|IBAction\)\s*)([\w.]+)""")
_CONTROL = re.compile(r'''(?:\bButton\(\s*|setTitle:\s*@?|accessibilityLabel\s*=\s*@?)"([^"\n]{1,50})"''')
_METHOD = re.compile(
    r"^\s*(?:[-+]\s*\([^)]*\)\s*|(?:(?:public|private|static|override|async|export|final|class|open|mutating|@objc|@IBAction)\s+)*(?:func|function)\s+)(\w+)"
    r"|^\s*(?:export\s+)?(?:const|let)\s+(\w+)\s*=\s*(?:async\s*)?(?:\([^)]*\)|\w+)\s*=>"
    r"|^\s*(?:async\s+)?([a-zA-Z_$]\w*)\s*\([^)]*\)\s*\{")
_SKIP = re.compile(r"(?:^|/)(?:__tests__|mocks?|tests?|fixtures|vendor|coverage|thirdparty)/|\.(?:min|spec|test)\.[^/]+$", re.I)


def _features(code, touched=()):
    found = {}
    for name, (pattern, _) in _SIGNALS.items():
        for match in pattern.finditer(code):
            line = code.count("\n", 0, match.start()) + 1
            if name not in found or line in touched:
                found[name] = {"line": line, "symbol": match[0]}
            if not touched or line in touched:
                break
    for match in _CONTROL.finditer(code):
        found.setdefault("控件文案 " + match[1], {"line": code.count("\n", 0, match.start()) + 1,
                                               "symbol": match[1]})
    for match in _ACTION.finditer(code):
        if code[max(0, match.start()-32):match.start()].rstrip().endswith("respondsToSelector:"):
            continue
        key = "交互事件 " + match[1]
        if key not in found:
            found[key] = {"line": code.count("\n", 0, match.start()) + 1, "symbol": match[1]}
    return found


def _changed_methods(before, after):
    """Report enclosing declaration hints, including methods removed by the diff."""
    old, new = before.splitlines(), after.splitlines()
    changes = [op for op in SequenceMatcher(None, old, new).get_opcodes() if op[0] != "equal"]
    result = []
    touched = set()
    for lines, side, offset in ((new, "head", 3), (old, "merge_base", 1)):
        changed = {i for change in changes for i in range(change[offset], change[offset + 1])}
        active = None
        if side == "head":
            touched.update(i + 1 for i in changed)
        depth = 0
        for index, line in enumerate(lines):
            declaration = _METHOD.match(line)
            if declaration and not active:
                name = next(s for s in declaration.groups() if s)
                if name not in {"if", "for", "while", "switch", "catch"} and not line.rstrip().endswith(";"):
                    active = (name, index + 1)
            if active:
                if index in changed and not any(r["symbol"] == active[0] for r in result):
                    result.append({"symbol": active[0], "line": active[1], "snapshot": side})
                body = re.sub(r"""["'][^"']*["']""", "", line)
                depth += body.count("{") - body.count("}")
                if depth <= 0 and ("}" in body or ";" in body or index + 1 - active[1] > 6):
                    if side == "head" and any(i in changed for i in range(active[1] - 1, index + 1)):
                        touched.update(range(active[1], index + 2))
                    active, depth = None, 0
    return result, touched


def _scan(reader, commit, priority, gaps, *, only=False, prefix=""):
    tree = reader.snapshot(commit)
    selected = {}
    used = 0
    skipped = defaultdict(int)
    for path in sorted(tree, key=lambda p: (p not in priority, p)):
        ext = PurePosixPath(path).suffix.lower()
        if ext not in (WEB if prefix else EXTENSIONS) or (only and path not in priority):
            continue
        if path not in priority and _SKIP.search(path):
            continue
        _, size = tree[path]
        if size > MAX_BLOB_BYTES or used + size > MAX_SCAN_BYTES:
            skipped["size_limit"] += 1
            continue
        selected[path] = tree[path]
        used += size
    files = reader.read_blobs(selected)
    if len(files) < len(selected):
        skipped["binary"] += len(selected) - len(files)
    for reason, count in skipped.items():
        gaps.append({"snapshot": commit, "reason": reason, "count": count})
    return {prefix + p: code for p, code in files.items()}


def _select(roots, edges, touched, gaps):
    """Explore callers and dependencies separately, ranking all roots together."""
    adjacency = defaultdict(list)
    for e in edges:
        if e.kind == "bridge_candidate":
            adjacency[e.source].append(("bridge", e.target, e))
            adjacency[e.target].append(("bridge", e.source, e))
        else:
            adjacency[e.source].append(("dependency", e.target, e))
            adjacency[e.target].append(("caller", e.source, e))
    paths = {p: {"role": "changed", "distance": 0} for p in sorted(roots)}
    frontier = list(paths)
    omitted = set()
    for depth in range(1, DEPTH + 1):
        choices = {}
        for path in frontier:
            direction = paths[path]["role"]
            for role, other, edge in adjacency[path]:
                if other in paths or (direction in {"caller", "dependency"} and role not in (direction, "bridge")):
                    continue
                # A shared bridge/router may expose hundreds of unrelated APIs.
                # Prefer actual calls inside edited functions over file-wide references.
                direct = edge.line in touched.get(edge.source, ())
                strong = edge.kind in {"call", "component_use", "implementation"}
                if role == "bridge" or direct or (direction == "bridge" and role == "caller"):
                    priority = 0
                elif strong or role == "caller":
                    priority = 1
                else:
                    priority = 2
                rank = (priority, not strong, len(adjacency[path]), path, role)
                if other not in choices or rank < choices[other]:
                    choices[other] = rank
        frontier = []
        per_root = defaultdict(int)
        for other, (priority, _, _, path, role) in sorted(choices.items(), key=lambda pair: (pair[1], pair[0])):
            if len(paths) - len(roots) >= MAX_RELATED or (priority and per_root[path] >= 6):
                omitted.add(other)
                continue
            if priority:
                per_root[path] += 1
            paths[other] = {"role": role, "distance": depth, "via": path}
            frontier.append(other)
    skipped = sorted(omitted - paths.keys())
    if skipped:
        gaps.append({"reason": "related_limit", "count": len(skipped),
                     "paths": skipped[:500], "paths_truncated": len(skipped) > 500})
    return paths


def analyze(git, reader=None, *, h5_repo=None, h5_head=None, h5_snapshot=None):
    """Analyze a pinned snapshot or, for offline JSON, just its embedded sources."""
    files = {f["path"]: f for f in git.get("changed_files", []) if f.get("path")}
    roots = {path for path in files if PurePosixPath(path).suffix.lower() in EXTENSIONS}
    gaps, warnings = [], defaultdict(set)
    primary = {k: git.get(k) for k in ("repository", "scope", "head_commit", "merge_base")}
    report = {
        "schema_version": "impact.v1", "snapshots": {"primary": primary},
        "mode": "snapshot" if reader else "embedded", "depth": DEPTH, "scanned_file_count": 0,
        "affected_files": [], "relationships": [], "shared_components": [],
        "features": [], "risks": [], "sources": {}, "gaps": gaps,
        "limitations": ["静态关联不能证明运行时调用。动态路由、反射、服务端开关及范围外依赖需另行确认。",
                        "功能和风险是源码线索，需结合 PRD 与实际行为核实。"],
    }
    if not roots:
        reason = "no_supported_source" if files else "empty_diff"
        if git.get("head_commit") and git["head_commit"] == git.get("merge_base"):
            reason = "head_already_in_base"
        gaps.append({"reason": reason})
        return report
    baseline = {}
    if reader:
        raw = _scan(reader, git["head_commit"], roots, gaps)
        previous = {files[p].get("old_path") or p for p in roots
                    if not files[p]["status"].startswith("A")}
        if previous:
            baseline = _scan(reader, git["merge_base"], previous, gaps, only=True)
        if h5_snapshot or h5_repo:
            h5, commit = h5_snapshot or _resolve_h5(h5_repo, h5_head)
            report["snapshots"]["h5"] = {"repository": str(h5.repo), "scope": h5.scope, "head_commit": commit}
            raw.update(_scan(h5, commit, set(), gaps, prefix="h5:"))
    else:
        raw = {path: files[path]["content"] for path in roots if isinstance(files[path].get("content"), str)}
        gaps.append({"reason": "embedded_sources_only"})
    code = {p: clean(text) for p, text in raw.items()}
    methods, touched = {}, {}
    previous_code = {p: clean(text) for p, text in baseline.items()}
    for path in roots:
        item = files[path]
        previous = previous_code.get(item.get("old_path") or path)
        if ((previous is not None or item.get("status") == "A")
                and (path in code or item.get("status") == "D")):
            methods[path], touched[path] = _changed_methods(previous or "", code.get(path, ""))
    # Resolve surviving imports of deleted files using the old declaration only.
    # Never traverse the deleted implementation as if it were still running.
    removed = {p: previous_code[p] for p in roots if p in previous_code and files[p].get("status") == "D"}
    edges = []
    for edge in relationships({**code, **removed}, warnings):
        if edge.source in removed:
            continue
        if edge.kind == "bridge_candidate" and edge.source in touched and edge.line not in touched[edge.source]:
            # A shared native router often handles dozens of unrelated H5 flows.
            # Keep unchanged contracts available for review without expanding their subgraphs.
            report.setdefault("other_bridge_candidates", []).append(asdict(edge))
            continue
        edges.append(edge)
    selected = _select(roots, edges, touched, gaps)
    report["scanned_file_count"] = len(code)
    consumers = defaultdict(set)
    for edge in edges:
        if edge.source in selected and edge.target in selected:
            link = asdict(edge)
            link["in_changed_method_or_line"] = edge.line in touched.get(edge.source, ())
            report["relationships"].append(link)
            if edge.target in removed:
                report["risks"].append({**link, "path": edge.source, "reason": "removed_target",
                                        "check": "核对目标文件删除后仍保留的引用及替代路径"})
        if edge.target in selected and edge.kind not in {"bridge_candidate", "implementation"}:
            if PurePosixPath(edge.target).with_suffix("") != PurePosixPath(edge.source).with_suffix(""):
                consumers[edge.target].add(edge.source)
    remaining = min(MAX_OUTPUT_BYTES, reader.max_total_bytes - sum(
        f.get("content_bytes", 0) for f in files.values() if f.get("content") is not None
    )) if reader else 0
    for path, relation in selected.items():
        item = files.get(path, {})
        deleted = item.get("status", "").startswith("D")
        old_path = item.get("old_path") or path
        before = previous_code.get(old_path)
        after = code.get(path)
        if after is None and not deleted:
            gaps.append({"path": path, "reason": item.get("skip_reason") or "head_source_missing"})
        if reader and path in roots and before is None and not item.get("status", "").startswith("A"):
            gaps.append({"path": old_path, "reason": "baseline_source_missing"})
        for warning in sorted(warnings[path]):
            gaps.append({"path": path, "reason": warning})
        entry = {"path": path, **relation, "kind": classify(path, after or before or ""),
                 "snapshot": "merge_base" if deleted else "head"}
        if path in roots:
            entry["status"] = item.get("status")
            entry["changed_methods"] = methods.get(path, [])
        report["affected_files"].append(entry)
        if after is not None and item.get("content") == raw[path]:
            entry["source"] = "git.changed_files"
        else:
            text = baseline.get(old_path) if deleted else raw.get(path)
            if text is not None:
                size = len(text.encode())
                if size <= remaining and size <= reader.max_file_bytes:
                    report["sources"][path] = text
                    entry["source"] = "impact.sources"
                    remaining -= size
                else:
                    gaps.append({"path": path, "reason": "output_size_limit"})
        callers = sorted(consumers[path])
        if len(callers) > 1:
            report["shared_components"].append({"path": path, "consumer_count": len(callers),
                                                 "consumers": callers[:MAX_RELATED]})
            report["risks"].append({"path": path, "reason": "shared_dependency",
                                    "check": "核对其他引用方的使用场景和入口，确认是否共用受影响逻辑"})
        old = _features(before or "")
        current = _features(after or "", touched.get(path, ()))
        for name in sorted(set(current) | set(old)):
            if name not in current:
                if after is None and not deleted:
                    continue
                state = "removed"
            elif path not in roots:
                state = "related"
            elif before is None and item.get("status") != "A":
                state = "unknown"
            else:
                state = "existing" if name in old else "introduced"
            evidence = {"path": path, "name": name, "state": state,
                        "snapshot": "merge_base" if state == "removed" else "head",
                        **(current.get(name) or old[name])}
            if state == "removed":
                evidence["path"] = old_path
            evidence["in_changed_method_or_line"] = state != "removed" and evidence["line"] in touched.get(path, ())
            report["features"].append(evidence)
            if state == "removed":
                check = "核对原入口或事件是否有替代实现，确认原有行为是否仍需支持"
            elif name in _SIGNALS:
                check = _SIGNALS[name][1]
            else:
                check = "检查事件绑定和触发后的页面状态"
            report["risks"].append({**evidence, "reason": relation["role"], "check": check})
    for edge in report["relationships"]:
        if edge["kind"] == "bridge_candidate":
            report["risks"].append({"path": edge["source"], "line": edge["line"], "reason": "bridge_candidate",
                                    "symbol": edge["symbol"], "target": edge["target"],
                                    "check": "核对跨端事件名称、参数及回调时机，确认是否属于同一业务链路"})
    report["risks"].sort(key=lambda r: (
        not (r.get("in_changed_method_or_line") or r.get("reason") in {"removed_target", "bridge_candidate"}
             or r.get("state") == "removed"),
        r.get("path") not in roots, r.get("name") not in _SIGNALS))
    return report
