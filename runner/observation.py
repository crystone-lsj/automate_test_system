"""Read the visible part of a Tapwright observation, never the tap receipt."""
from __future__ import annotations

import json
import re
import time
from typing import Any, Iterable


def response_text(value: Any) -> str:
    if isinstance(value, dict):
        if isinstance(value.get("text"), str):
            return value["text"]
        parts = [item["text"] for item in value.get("content") or []
                 if isinstance(item, dict) and isinstance(item.get("text"), str)]
        if parts:
            return "\n".join(parts)
        value = value.get("structured_content", value.get("structuredContent", ""))
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


# Fold typographic variants only. Never remove a sign, decimal point or ID separator.
_PUNCT = str.maketrans("，。：；！？（）【】［］“”‘’•・‧⋅﹒．－＋／", ",.:;!?()[][]\"\"''····..-+/")
_SPACE = re.compile(r"[\s\u200b\ufeff]+")
_ELEMENT = re.compile(r"^(?:e|o)\d+\s", re.M)
_GEOMETRY = re.compile(r" @(-?\d+),(-?\d+) (\d+)x(\d+)")
_LOADING = re.compile(r"正在加载|加载中|请稍[候等]|^(?:loading|请等待)[. …]*$", re.I)


def normalize(text: str) -> str:
    # Keep separated numbers distinct even after layout folding.
    return _SPACE.sub("", re.sub(r"(?<=\d)\s+(?=\d)", "\x00", text.translate(_PUNCT)))


def elements(text: str) -> list[str]:
    size = re.search(r"Screen (\d+)x(\d+) pt", text)
    lines = []
    for part in _ELEMENT.split(text)[1:]:
        line = part.split("\n", 1)[0]
        bounds = _GEOMETRY.search(line)
        if size and bounds:
            x, y, w, h = map(int, bounds.groups())
            if x + w <= 0 or y + h <= 0 or x >= int(size[1]) or y >= int(size[2]):
                continue
        # Retain embedded newlines inside an accessibility label.
        if line.count('"') % 2 and '"' in part[len(line):]:
            line += part[len(line):].split('"', 1)[0] + '"'
        lines.append(line)
    return lines


def labels(text: str) -> list[str]:
    if _ELEMENT.search(text):
        values = re.findall(r"^App: (.+)$", text, re.M)
        for line in elements(text):
            values.extend(re.findall(r'"([^"]*)"', line))
        return values
    return [text]


def missing_text(text: str, expected: Iterable[str], mode: str = "normalized") -> list[str]:
    """Require every entry. An explicit 'any_of:A|B' entry accepts either literal."""
    values = labels(text)
    if text.startswith(("Error ", "Tapped ", "Scrolled ")) and not _ELEMENT.search(text):
        values = []
    folded = [] if mode == "exact" else [normalize(v) for v in values]

    def matches(item: str) -> bool:
        if mode == "exact":
            return any(item in v for v in values)
        key = normalize(item)
        # A numeric fragment must not be the prefix/suffix of another number.
        pattern = (r"(?<!\d)" if key[:1].isdigit() else "") + re.escape(key)
        if key[-1:].isdigit():
            pattern += r"(?!\d)"
        return bool(key) and any(re.search(pattern, value) for value in folded)

    def satisfied(item: str) -> bool:
        if not item.startswith("any_of:"):
            return matches(item)
        choices = [part.strip() for part in item[len("any_of:"):].split("|")]
        return len(choices) >= 2 and all(choices) and any(map(matches, choices))

    return [item for item in expected if not satisfied(item)]


def signature(text: str) -> tuple[str, ...]:
    """Ignore volatile element refs, clocks in receipts and layout jitter."""
    rows = elements(text)
    if rows:
        return tuple(normalize(_GEOMETRY.split(row)[0]) for row in rows)
    return (normalize(text),)


def same_viewport(before: str, after: str) -> bool:
    """A list can move without gaining or losing any labels. Ignore 1–2 pt jitter."""
    if signature(before) != signature(after):
        return False

    def positions(text):
        return [(int(m[1]), int(m[2])) for row in elements(text) if (m := _GEOMETRY.search(row))]

    old, new = positions(before), positions(after)
    return len(old) == len(new) and all(
        abs(x - u) <= 2 and abs(y - v) <= 2 for (x, y), (u, v) in zip(old, new))


def loading(text: str, expected: Iterable[str] = ()) -> bool:
    if any(_LOADING.search(v) for v in expected):
        return False
    return (not text.strip() or bool(re.search(r"^e\d+ activityindicator ", text, re.M))
            or (bool(re.search(r"· 0 elements\b", text)) and not elements(text))
            or any(_LOADING.search(v) for v in labels(text)))


def transition_needed(before: str, tool: str, args: dict, expected: Iterable[str],
                      explicit: bool | None = None) -> bool:
    if explicit is not None:
        return explicit
    if tool not in {"tap", "back", "open_url"} or not before or not expected:
        return False
    if tool != "tap":
        return True
    target = args.get("target", {})
    value = (target.get("text") or target.get("label")) if isinstance(target, dict) else None
    if not value:
        return False
    # A selected tab may legitimately remain on the same page.
    rows = elements(before)
    if not rows:
        return (not missing_text(before, expected) and str(value) in before
                and any(normalize(str(value)) == normalize(v) for v in expected))
    if any(str(value) in row and row.startswith("tab ") and "selected" in row for row in rows):
        return False
    return (any(normalize(str(value)) in normalize(row) for row in rows)
            and not missing_text(before, expected))


def changed(before: str, after: str, expected: Iterable[str]) -> bool:
    if not before or signature(before) == signature(after):
        return False
    # A changing timer elsewhere on an unchanged course card is not navigation.
    old, new = elements(before), elements(after)
    if old and new:
        for item in expected:
            key = normalize(item)
            def matches(rows):
                return {normalize(_GEOMETRY.split(r)[0]) for r in rows if key in normalize(r)}
            if matches(old) != matches(new):
                return True
        # The same text may move from a list tab to the navigation bar.
        return (not expected or bool(missing_text(before, expected))
                or (any('"返回"' in r for r in new) and not any('"返回"' in r for r in old)))
    return True


def ready_reason(text: str, expected: Iterable[str], mode: str = "normalized",
                 before: str = "") -> str:
    if text.startswith("Error "):
        return text.splitlines()[0]
    if loading(text, expected):
        return "page loading"
    missing = missing_text(text, expected, mode)
    if missing:
        return f"missing expected text: {missing}"
    if before and not changed(before, text, expected):
        return "expected page transition, still on source page"
    return ""


def poll_look(read, expected, *, timeout=3.0, mode="normalized", before="",
              pause=None, on_retry=None, initial=None, final_steps=(), search_target=(),
              page_check=None):
    """Read-only, bounded polling. Return the last observation also on timeout."""
    deadline = time.monotonic() + timeout
    attempt = 0
    response = initial
    while True:
        if response is None:
            response = read()
        attempt += 1
        text = response_text(response)
        reason = ready_reason(text, expected, mode, before)
        if not reason and page_check:
            reason = page_check(text)
        if not reason and search_target and missing_text(text, search_target, mode):
            # An H5 list can initially expose only its navigation heading.
            rows = elements(text)
            if rows and all(row.startswith("header ") for row in rows):
                reason = "waiting for list content"
        if not reason and final_steps and entry_only(text, final_steps, expected):
            reason = ENTRY_ONLY
        if not reason and before and attempt == 1 and re.search(r"· 1 elements?\b", text):
            reason = "waiting for page content"
        left = deadline - time.monotonic()
        if not reason or left <= 0 or reason.startswith("Error "):
            return response, reason
        if on_retry:
            on_retry(attempt, reason, response)
        (pause or time.sleep)(min(0.35, left))
        response = None


ENTRY_ONLY = "只看到了同名入口按钮，无法验证详情页跳转"


def entry_only(text: str, steps, expected) -> bool:
    """Reject a final screen showing only the original named navigation button."""
    for step in reversed(steps):
        if step.tool in {"look", "wait", "wait_for"}:
            continue
        if step.tool != "tap" or step.expect_change is False:
            return False
        target = step.args.get("target", {})
        if not isinstance(target, dict):
            return False
        name = target.get("text") or target.get("label")
        if not name or name not in expected:
            return False
        hits = [row for row in elements(text) if normalize(name) in normalize(row)]
        return bool(hits) and all(row.startswith("button ") for row in hits)
    return False


def ocr_region(screen: str, ref: str, name: str, mode: str):
    """A complete, unmerged label in screen points. Resolve uniqueness before calling."""
    size = re.search(r"^Screen (\d+)x(\d+) pt", screen, re.M)
    row = re.search(r"^" + re.escape(ref) + r'[ \t]+(?:text )?"([^"\n]+)" @(-?\d+),(-?\d+) (\d+)x(\d+)', screen, re.M)
    if not size or not row or loading(screen) or re.search(r"^(?:Alert:|e\d+ (?:alert|sheet)\b)", screen, re.M):
        return None
    matches = row[1] == name if mode == "exact" else normalize(row[1]) == normalize(name)
    if not matches:
        return None
    x, y, w, h = map(int, row.groups()[1:])
    if min(x, y) < 0 or min(w, h) <= 0 or x + w > int(size[1]) or y + h > int(size[2]):
        return None
    return x, y, w, h


def target_arguments(args: dict, before: str, mode: str) -> dict:
    """Resolve a simple text locator against the current visible labels."""
    target = args.get("target")
    if (not _ELEMENT.search(before) or not isinstance(target, dict) or len(target) != 1
            or not ("text" in target or "label" in target)):
        return args
    key, value = next(iter(target.items()))
    if not isinstance(value, str) or not value:
        return args
    # OCR refs belong only to this frame. Never persist them in the case or
    # guess between multiple OCR rows. Prefer native labels when available.
    if re.search(r"^o\d+\s", before, re.M):
        native = re.sub(r"^o\d+\s.*$", "", before, flags=re.M)
        if missing_text(native, [value], mode):
            header = next((line for line in before.splitlines() if line.startswith("Screen ")), "")
            rows = re.findall(r"^o\d+[ \t]+.+$", before, re.M)
            hits = [row for row in rows if not missing_text(f"{header}\n{row}", [value], mode)]
            if len(hits) > 1:
                raise AssertionError("ambiguous OCR target")
            if hits:
                return {**args, "target": {"ref": hits[0].split()[0]}}
    if mode != "normalized":
        return args
    choices = labels(re.sub(r"^o\d+\s.*$", "", before, flags=re.M))
    # Bind a stable locator to the current reward label only when unambiguous.
    if any(normalize(re.split(r"\s+[+＋]\d+", label, maxsplit=1)[0]) == normalize(value)
           and re.search(r"\s+[+＋]\d+", label) for label in choices):
        hits = [label for label in choices if not missing_text(label, [value])]
        if len(hits) != 1:
            raise AssertionError("ambiguous reward target")
        return {**args, "target": {key: hits[0]}}
    if any(value in label for label in choices):
        return args
    hits = [label for label in choices if not missing_text(label, [value])]
    if len(hits) > 1:
        raise AssertionError("ambiguous normalized target")
    return {**args, "target": {key: hits[0]}} if hits else args
