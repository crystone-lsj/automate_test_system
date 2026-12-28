"""Use Tapwright look for visual text, with per-run fallback to ordinary screenshots."""
from __future__ import annotations

import re

from .agent_trace import save_image
from .model import RunCancelled
from .observation import elements, loading, missing_text, response_text

_OCR_FAILURE = re.compile(
    r"no OCR reading|OCR (?:isn't|is not|not) installed|(?:rapidocr|ocr) (?:unavailable|failed|error)|"
    r"no text read from the picture: .*?(?:failed|ocr)", re.I)
_EMPTY = re.compile(r"· 0 elements?\b|Elements: (?:none|partly read)|\bwebview\b", re.I)
_OCR_ROW = re.compile(r"^o\d+\s", re.M)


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
                # The daemon may itself return OCR rows or a diagnostic on a partial tree.
                native = look(args)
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
