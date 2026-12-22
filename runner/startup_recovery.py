"""Screenshot-first recovery for app-specific startup steps."""
import base64
import time

from device.contract import AdapterError, ErrorCode, Gesture
from .model import Planner
from .privacy import login_surface, protected
from .tools import READS, controls, validate


def _points(request, screen):
    values = request.get("points", [])
    width, height = screen.viewport
    if request["tool"] == "swipe":
        return tuple((values[i] / 1000) * (width if i % 2 == 0 else height)
                     for i in range(4))
    return tuple((values[i] / 1000) * (width if i % 2 == 0 else height)
                 for i in range(2))


def recover_startup_step(adapter, startup_document, steps, step, error, events,
                         *, deadline=60, max_actions=8, stats=None,
                         credentials=None):
    """Let the model make one safe navigation change, then retry the script.

    Startup recovery can operate the app login form with the configured test
    account. It still cannot enter SMS codes, use biometrics, or switch apps.
    """
    planner = Planner()
    stats = stats if stats is not None else {}
    stats.setdefault("calls", 0)
    stats.setdefault("tokens", 0)
    stats.setdefault("operations", 0)
    end = time.monotonic() + deadline
    recent = []
    for _ in range(max_actions):
        if time.monotonic() >= end:
            return False
        try:
            screen = adapter.observe_agent()
        except AdapterError as observe_error:
            events("startup_agent_observation_error", step=step.get("id", step.get("kind")),
                   error=observe_error.code, reason=str(observe_error))
            if observe_error.code == ErrorCode.OFFLINE:
                try:
                    adapter.reconnect()
                except AdapterError:
                    pass
            time.sleep(.25)
            continue
        private = protected(screen)
        image = None
        if not private:
            try:
                image = adapter.screenshot(screen)
            except AdapterError as screenshot_error:
                events("startup_agent_screenshot_unavailable",
                       step=step.get("id", step.get("kind")),
                       error=screenshot_error.code)
        context = {
            "case": startup_document,
            "startup_steps": steps,
            "goal": step.get("id", step.get("kind")),
            "original_error": error.code.value,
            "error_detail": str(error),
            "business": {
                "phase": "startup",
                "current_page": screen.page,
                "device": screen.context.device_key,
                "platform": screen.context.platform,
                "build": screen.context.build,
                "recent_actions": recent,
            },
            "masked": private,
            "image_size": len(image) if image else 0,
        }
        if image:
            context["image"] = base64.b64encode(image).decode("ascii")
        if login_surface(screen) and credentials:
            context["login_credentials"] = {
                "phone": credentials[0], "password": credentials[1],
                "scope": "仅用于被测 App 当前登录表单"
            }
        if private:
            context["business"]["elements"] = controls(screen, True)
        events("startup_agent_input", step=context["goal"], page=screen.page,
               image_included=bool(image), masked=private)
        request, tokens = planner.choose(context, min(30, max(1, end - time.monotonic())))
        stats["calls"] += 1
        stats["tokens"] += tokens
        tool = validate(request)
        events("startup_agent_decision", step=context["goal"], action=tool,
               tokens=tokens)
        if tool in READS:
            if tool == "wait":
                time.sleep(min(request.get("duration_ms", 500), 3000) / 1000)
            continue
        if tool == "input":
            if not login_surface(screen) or not credentials:
                events("startup_agent_rejected", step=context["goal"],
                       reason="仅允许在被测 App 登录表单使用受控测试凭据")
                return False
            if request.get("text") not in set(credentials):
                events("startup_agent_rejected", step=context["goal"],
                       reason="登录页只能使用本次运行注入的测试账号或密码")
                return False
            gesture = Gesture(screen.snapshot_id, "input", _points(request, screen),
                              text=request.get("text", ""),
                              duration_ms=request.get("duration_ms", 0))
            adapter.gesture(gesture)
            stats["operations"] += 1
            recent.append({"tool": tool, "page": screen.page})
            events("startup_agent_action", step=context["goal"], action=tool,
                   page=screen.page, actions=len(recent))
            return True
        if tool == "tap_element":
            ref = request.get("ref", "")
            matches = [item for item in screen.elements if item.ref == ref]
            if len(matches) != 1:
                try:
                    item = screen.elements[int(ref)]
                except (ValueError, IndexError):
                    raise AdapterError(ErrorCode.TARGET, "启动恢复元素引用无效") from None
                matches = [item]
            x, y, width, height = matches[0].rect
            request = dict(request, tool="tap", points=[
                (x + width / 2) * 1000 / screen.viewport[0],
                (y + height / 2) * 1000 / screen.viewport[1],
            ])
            tool = "tap"
        if tool not in {"tap", "swipe", "back", "long_press", "double_tap", "hide_keyboard"}:
            return False
        gesture = Gesture(screen.snapshot_id, tool, _points(request, screen),
                          duration_ms=request.get("duration_ms", 0))
        adapter.gesture(gesture)
        stats["operations"] += 1
        recent.append({"tool": tool, "page": screen.page})
        events("startup_agent_action", step=context["goal"], action=tool,
               page=screen.page, actions=len(recent))
        return True
    return False
