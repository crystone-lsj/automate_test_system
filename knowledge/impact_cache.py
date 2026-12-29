"""Bounded local cache of static impact metadata for immutable Git snapshots."""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from collections import defaultdict
from pathlib import Path

from .change_reader import GitChangeError

DEFAULT_DIR = Path(__file__).resolve().parents[1] / "knowledge_cache" / "impact"
MAX_ENTRIES = 32
MAX_BYTES = 64 * 1024 * 1024
MAX_ENTRY_BYTES = 8 * 1024 * 1024
_FILENAME = re.compile(r"impact-v1-[0-9a-f]{64}\.json")


def _encode(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def _digest(data):
    return hashlib.sha256(_encode(data)).hexdigest()


def _rules_version():
    digest = hashlib.sha256()
    for name in ("impact_cache.py", "impact.py", "source_links.py", "change_reader.py"):
        digest.update(Path(__file__).with_name(name).read_bytes())
    return digest.hexdigest()


def cache_key(git, reader, h5, limits):
    # Branch names and timestamps are not snapshot identities. Include diff
    # metadata in case Git resolved renames or file inclusion differently.
    primary = {k: git[k] for k in ("repository", "scope", "base_commit", "head_commit", "merge_base")}
    auxiliary = [str(h5[0].repo), h5[0].scope, h5[1]] if h5 else None
    return _digest([_rules_version(), primary, auxiliary, limits, reader.max_file_bytes,
                    reader.max_total_bytes, sorted(reader.source_extensions), git["changed_files"]])


def _restore_sources(report, reader, git, h5, budget):
    """Resolve paths only against live, pinned readers. Never use cached repos or revisions."""
    groups = defaultdict(list)
    for item in report["affected_files"]:
        if item.get("source") != "impact.sources":
            continue
        path = item["path"]
        if path.startswith("h5:"):
            if not h5:
                raise ValueError("unexpected auxiliary source")
            groups[h5].append((path, path[3:]))
        else:
            commit = git["merge_base"] if item["snapshot"] == "merge_base" else git["head_commit"]
            groups[reader, commit].append((path, path))
    sources = {}
    for (repo, commit), paths in groups.items():
        tree = repo.snapshot(commit)
        selected = {}
        for name, path in paths:
            oid, size = tree[path]
            budget -= size
            if size > reader.max_file_bytes or budget < 0:
                raise ValueError("source budget changed")
            selected[name] = (oid, size)
        sources.update(repo.read_blobs(selected))
    return sources


def _load(path, key, reader, git, h5, budget):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_ENTRY_BYTES:
        raise ValueError("invalid cache entry")
    payload = json.loads(path.read_bytes())
    report = payload["impact"]
    if (payload["key"] != key or report["schema_version"] != "impact.v1"
            or payload["digest"] != _digest([key, report, payload["sources_digest"]])):
        raise ValueError("invalid impact metadata")
    sources = _restore_sources(report, reader, git, h5, budget)
    if _digest(sources) != payload["sources_digest"]:
        raise ValueError("source snapshot changed")
    report["sources"] = sources
    return report


def _prune(directory):
    entries = []
    for file in directory.glob("impact-v1-*.json"):
        if not _FILENAME.fullmatch(file.name) or file.is_symlink() or not file.is_file():
            continue
        stat = file.stat()
        entries.append((stat.st_mtime_ns, file, stat.st_size))
    size = 0
    for number, (_, path, length) in enumerate(sorted(entries, reverse=True)):
        size += length
        if number >= MAX_ENTRIES or size > MAX_BYTES:
            path.unlink(missing_ok=True)


def _save(path, key, report):
    metadata = {k: v for k, v in report.items() if k != "sources"}
    sources_digest = _digest(report["sources"])
    data = _encode(dict(key=key, impact=metadata, sources_digest=sources_digest,
                        digest=_digest([key, metadata, sources_digest])))
    if len(data) > MAX_ENTRY_BYTES:
        return False
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    stream = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with stream:
            stream.write(data)
        os.replace(stream.name, path)
    finally:
        Path(stream.name).unlink(missing_ok=True)
    _prune(path.parent)
    return True


def cached_impact(git, reader, h5, limits, compute, *, directory=None, refresh=False):
    """Cache failures do not hide failures of the actual source analysis."""
    try:
        key = cache_key(git, reader, h5, limits)
        directory = Path(directory or DEFAULT_DIR).expanduser()
        path = directory / f"impact-v1-{key}.json"
        if directory.is_symlink() or path.is_symlink():
            raise OSError("unsafe cache location")
        exists = path.exists()
    except (OSError, RuntimeError, ValueError):
        return compute(), {"status": "unavailable"}
    status = "refreshed" if refresh else "miss"
    if not refresh and exists:
        budget = min(limits["output"], reader.max_total_bytes - sum(
            f["content_bytes"] for f in git["changed_files"] if f.get("content") is not None))
        try:
            report = _load(path, key, reader, git, h5, budget)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError, GitChangeError):
            status = "rebuilt"
        else:
            try:
                os.utime(path, follow_symlinks=False)
            except OSError:
                pass
            return report, {"status": "hit", "key": key}
    report = compute()
    try:
        if not _save(path, key, report):
            status = "too_large"
    except OSError:
        status = "unavailable"
    return report, {"status": status, "key": key}
