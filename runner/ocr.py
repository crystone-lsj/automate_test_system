"""Use Tapwright look for visual text, with per-run fallback to ordinary screenshots."""
from __future__ import annotations

import re
import time

from device.tapwright_mcp import TapwrightError
from .agent_trace import save_image
from .model import RunCancelled
from .observation import elements, loading, missing_text, ocr_region, response_text, target_arguments

_OCR_FAILURE = re.compile(
    r"no OCR reading|OCR (?:isn't|is not|not) installed|(?:rapidocr|ocr) (?:unavailable|failed|error)|"
    r"no text read from the picture: .*?(?:failed|ocr)", re.I)
_EMPTY = re.compile(r"· 0 elements?\b|Elements: (?:none|partly read)|\bwebview\b", re.I)
_OCR_ROW = re.compile(r"^o\d+\s", re.M)
_CONTEXT = re.compile(r"^Screen \d+x\d+ pt|^App: [^\n]+", re.M)
_STALE = re.compile(r"^(?:official Tapwright call 'tap' failed: )?Error stale: (o\d+) .*?; nothing was touched\.")


def _diagnostic(text):
    # Only inspect tool diagnostics. A business label may itself say "OCR error".
    return _OCR_FAILURE.search("\n".join(line for line in text.splitlines()
                                         if not re.match(r"^[eo]\d+\s", line)))


def needs_ocr(page, expected, mode):
    text = response_text(page)
    if _OCR_ROW.search(text):
        return False  # The daemon already provided image text in this observation.
    picture = page.get("image_path") or any(isinstance(p, dict) and p.get("type") == "image"
                                            for p in page.get("content") or [])
    # A loaded WebView can still have an empty accessibility tree.
    if text.strip() and loading(re.sub(r"· 0 elements?\b", "", text), expected):
        return False
    if expected:
        return bool(text.strip() or picture) and bool(missing_text(text, expected, mode))
    rows = elements(text)
    navigation_only = (text.startswith("Screen ") and len(rows) <= 3 and
                       all(r.startswith(("header ", 'button "返回"', "webview ")) for r in rows))
    return bool(_EMPTY.search(text) or (picture and not rows) or navigation_only)


class VisualReader:
    def __init__(self, run_dir, state, events):
        self.run_dir = run_dir
        self.state = state
        self.events = events
        self.disabled = False

    def read(self, look, args, expected=(), mode="normalized", *, frame_ocr=None):
        """For scrolling, frame_ocr selects one read based on the previous frame."""
        plain = {**args, "ocr": False, "screenshot": True}
        if self.disabled:
            return look(plain)
        setting = args.get("ocr")
        if setting is False:
            return look(args)
        step = self.state.current_step
        requested = setting is True or frame_ocr is True
        try:
            if not requested:
                # Omitting the switch lets Tapwright run OCR on a partial tree.
                native = look({**args, "ocr": False})
                note = _diagnostic(response_text(native))
                if note:
                    raise ValueError(note.group())
                if frame_ocr is False or not native or not needs_ocr(native, expected, mode):
                    return native
                requested = True

            self.events.append("ocr_requested", step_id=step, automatic=setting is not True)
            page = look({**args, "ocr": True, "screenshot": True})
            text = response_text(page)
            note = _diagnostic(text)
            if note or not text.strip():
                raise ValueError(note.group() if note else "empty OCR response")
        except RunCancelled:
            raise
        except Exception as exc:
            if not requested and not _OCR_FAILURE.search(str(exc)):
                raise
            # Do not copy screen text or raw error payloads into the diagnostic.
            self.disabled = True
            info = {"step_id": step, "error_type": type(exc).__name__,
                    "category": "missing" if re.search(r"not installed|isn't installed|no OCR reading",
                                                        str(exc), re.I) else "error",
                    "reason": "OCR 不可用，已切换到原生元素和普通截图"}
            self.state.origin["ocr_fallback"] = info
            self.events.append("ocr_fallback", **info)
            # Retry only look. A failure here must reach the normal handoff path.
            page = look(plain)
            if page:
                info["screenshot"] = save_image(self.run_dir, "ocr-fallback", page, local=True)
            return page
        self.events.append("ocr_observed", step_id=step, rows=len(_OCR_ROW.findall(text)))
        return page

    def tap(self, look, send, args, before, mode, *, navigation=False, deadline, previous=""):
        """Resolve once per frame. Never retry an action whose delivery is uncertain."""
        target = args.get("target")
        name = (target.get("text") or target.get("label")) if isinstance(target, dict) else None
        resolved = target_arguments(args, before, mode)
        step = self.state.current_step
        context = _CONTEXT.findall(before)

        def refresh():
            if time.monotonic() >= deadline:
                raise AssertionError("OCR relocation timed out")
            page = self.read(look, {"screenshot": True}, [name], mode)
            text = response_text(page)
            if (_CONTEXT.findall(text) != context or loading(text) or missing_text(text, [name], mode)
                    or time.monotonic() >= deadline):
                raise AssertionError("OCR target or page changed before tap")
            return text, target_arguments(args, text, mode)

        def stable(a, b):
            return a and b and all(abs(x - y) <= 2 for x, y in zip(a, b))

        retries = 0
        while True:
            ref = resolved["target"].get("ref", "") if name else ""
            if not re.fullmatch(r"o\d+", ref):
                return send(resolved), resolved, before
            # Only an entry with a separately asserted destination can use a
            # point. Keep Tapwright's own checks for writes and partial labels.
            region = ocr_region(before, ref, name, mode) if navigation else None
            if region:
                prior = None
                if previous and _CONTEXT.findall(previous) == context:
                    earlier = target_arguments(args, previous, mode)["target"].get("ref")
                    if earlier:
                        prior = ocr_region(previous, earlier, name, mode)
                if not stable(prior, region):
                    before, resolved = refresh()
                    ref = resolved["target"].get("ref", "")
                    if not ref:
                        return send(resolved), resolved, before
                    current = ocr_region(before, ref, name, mode)
                    if not stable(region, current):
                        raise AssertionError("OCR navigation target is not stable")
                    region = current
                x, y, w, h = region
                point = {**args, "target": {"x": x + w // 2, "y": y + h // 2}}
                self.events.append("ocr_region_confirmed", step_id=step, bounds=list(region))
                return send(point), point, before
            try:
                return send(resolved), resolved, before
            except TapwrightError as exc:
                rejected = _STALE.match(str(exc))
                if not rejected or rejected[1] != ref or retries >= 2:
                    raise
                retries += 1
                self.events.append("ocr_relocate", step_id=step, attempt=retries, reason="stale")
                previous = ""
                before, resolved = refresh()
