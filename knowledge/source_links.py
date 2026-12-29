"""Static, local source relationships. Import and symbol evidence is not a runtime call trace."""
from __future__ import annotations

import posixpath
import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import PurePosixPath

NATIVE = {".m", ".mm", ".h", ".swift", ".xib", ".storyboard"}
WEB = {".vue", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"}
EXTENSIONS = WEB | NATIVE
_COMMENTS = re.compile(r"""("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\x60(?:\\.|[^\x60\\])*\x60)|//[^\n]*|/\*.*?\*/|<!--.*?-->""", re.S)
_OBJC_TYPE = re.compile(r"^\s*@(?:implementation|interface)\s+([A-Z]\w*)\b(?!\s*\()", re.M)
_SWIFT_TYPE = re.compile(r"\b(?:class|struct|enum|actor|protocol)\s+([A-Z]\w*)")
_IDENTIFIER = re.compile(r"\b[A-Z][A-Za-z0-9_]{2,}\b")
_IMPORT = re.compile(r"""(?:\bfrom\s*|\bimport\s*(?:\(\s*)?|\brequire\s*\(\s*)["']([^"'\n]+)["']""")
_HEADER = re.compile(r'^\s*#(?:import|include)\s*[<"]([^>"]+)[>"]')
_LITERAL = re.compile(r"""["']([A-Za-z][A-Za-z0-9_.:-]{5,95})["']""")
_BRIDGE = re.compile(r"bridge|handler|event|notify|callback|hbd[A-Z]|postMessage|callNative", re.I)


def clean(text):
    """Preserve literals and line numbers, including the lines inside block comments."""
    return _COMMENTS.sub(lambda m: m[1] if m[1] else " " + "\n" * m[0].count("\n"), text)


def classify(path, code):
    file = PurePosixPath(path)
    name = file.stem
    if re.search(r"bridge|jsapi", path, re.I):
        return "bridge"
    if (re.search(r"(?:VC|ViewController|Controller|Screen|Page)(?:\+.*)?$", name)
            or re.search(r":\s*(?:UI\w*ViewController|UIViewController)\b", code)
            or file.suffix == ".storyboard"):
        return "page"
    if "/components/" in "/" + path or re.search(r"(?:View|Player|Widget|Cell|Control|Button|Panel)$", name):
        return "component"
    if file.suffix in {".vue", ".jsx", ".tsx"}:
        return "page" if re.search(r"/(?:pages|views|screens)/", "/" + path, re.I) else "component"
    if re.search(r"(?:Service|Manager|Repository|ViewModel|Model|Store)$", name) or "/api/" in path:
        return "service"
    return "module"


@dataclass(frozen=True)
class Edge:
    source: str
    target: str
    kind: str
    symbol: str
    line: int | None
    target_line: int | None = None


def _web_target(path, name, paths):
    # Resolve aliases in the importing app, not a similarly named sibling app.
    if name.startswith("."):
        stem = posixpath.normpath(posixpath.join(posixpath.dirname(path), name))
    elif name.startswith(("@/", "~/")) and "/src/" in "/" + path:
        stem = ("/" + path).rsplit("/src/", 1)[0].lstrip("/")
        stem = posixpath.join(stem, "src", name[2:])
    else:
        return None
    if stem in paths:
        return stem
    for prefix in (stem, stem + "/index"):
        matches = [prefix + ext for ext in WEB if prefix + ext in paths]
        if matches:
            return matches[0] if len(matches) == 1 else None
    return None


def relationships(files, gaps):
    """Resolve native declarations, local imports and candidate bridge contracts."""
    types, headers, signals = defaultdict(set), defaultdict(set), defaultdict(dict)
    edges = {}
    bindings = defaultdict(list)
    web_paths = {"": {p for p in files if not p.startswith("h5:")},
                 "h5:": {p[3:] for p in files if p.startswith("h5:")}}
    native_paths = set()
    for path, code in files.items():
        file = PurePosixPath(path)
        if file.suffix.lower() not in NATIVE:
            continue
        native_paths.add(path)
        if file.suffix == ".h":
            headers[file.name].add(path)
        if file.suffix in (".m", ".mm", ".swift", ".h") and "+" not in file.stem:
            declarations = _SWIFT_TYPE if file.suffix == ".swift" else _OBJC_TYPE
            for name in declarations.findall(code):
                types[name].add(path)
            if file.suffix != ".swift" and file.stem[:1].isupper():
                types[file.stem].add(path)

    def link(src, dst, kind, symbol, line, target_line=None):
        if dst and src != dst:
            key = (src, dst, kind, symbol if kind in {"bridge_candidate", "call"} else "")
            edges.setdefault(key, Edge(src, dst, kind, symbol, line, target_line))

    for path, code in files.items():
        native = path in native_paths
        web_path = path.removeprefix("h5:")
        prefix = "h5:" if path.startswith("h5:") else ""
        if native and path.endswith((".m", ".mm")):
            header = posixpath.splitext(path)[0] + ".h"
            if header in files:
                link(path, header, "implementation", posixpath.basename(header), None)
        for line_no, line in enumerate(code.splitlines(), 1):
            if native:
                header = _HEADER.search(line)
                if header:
                    name = posixpath.basename(header[1])
                    local = posixpath.join(posixpath.dirname(path), name)
                    targets = {local} if local in files else headers[name]
                    if len(targets) == 1:
                        link(path, next(iter(targets)), "import", name, line_no)
                    elif len(targets) > 1:
                        gaps[path].add("ambiguous_import:" + name)
                    continue
                # Ignore literals in native code, except storyboard custom classes.
                body = line if path.endswith((".xib", ".storyboard")) else re.sub(r'"[^"]*"', '""', line)
                for name in _IDENTIFIER.findall(body):
                    candidates = types.get(name)
                    if not candidates:
                        continue
                    impls = {p for p in candidates if not p.endswith(".h")} or candidates
                    if len(impls) != 1:
                        gaps[path].add("ambiguous_type:" + name)
                        continue
                    target = next(iter(impls))
                    if posixpath.splitext(path)[0] == posixpath.splitext(target)[0]:
                        continue
                    call = re.search(r"\[\s*" + name + r"\s+(\w+)|\b" + name + r"\s*(?:\.(\w+)\s*)?\(", body)
                    if re.match(r"\s*@(?:implementation|interface|class)\b", body):
                        call = None
                    method = next((s for s in call.groups() if s), None) if call else None
                    link(path, target, "call" if call else "type_reference",
                         name + ("." + method if method else ""), line_no)
            else:
                for match in _IMPORT.finditer(line):
                    name = match[1].split("?")[0]
                    if not name.startswith((".", "@/", "~/")):
                        continue
                    target = _web_target(web_path, name, web_paths[prefix])
                    if target:
                        link(path, prefix + target, "import", name, line_no)
                        binding = re.search(r"\bimport\s+([^;]+)$", line[:match.start()])
                        if binding:
                            for item in binding[1].replace("{", "").replace("}", "").split(","):
                                alias = item.strip().split(" as ")[-1]
                                if re.fullmatch(r"[A-Za-z_]\w*", alias):
                                    bindings[path].append((alias, prefix + target))
                    elif not posixpath.splitext(name)[1] or posixpath.splitext(name)[1] in WEB:
                        gaps[path].add("unresolved_import:" + name)
            if _BRIDGE.search(line):
                for literal in _LITERAL.findall(line):
                    if re.search(r"[a-z][A-Z]|[.:_]", literal):
                        signals[literal].setdefault(path, line_no)

    for path, names in bindings.items():
        for name, target in names:
            use = re.search(r"(?<![\w.])" + re.escape(name) + r"\s*\(|<" + re.escape(name) + r"(?=[\s/>])", files[path])
            if use:
                link(path, target, "component_use" if use[0].startswith("<") else "call",
                     name, files[path].count("\n", 0, use.start()) + 1)

    for name, sites in signals.items():
        ios = sorted(set(sites) & native_paths)
        web = sorted(set(sites) - native_paths)
        if len(ios) * len(web) > 20:
            for path in sites:
                gaps[path].add("ambiguous_bridge:" + name)
            continue
        for src in ios:
            for dst in web:
                link(src, dst, "bridge_candidate", name, sites[src], sites[dst])
    return list(edges.values())
