"""Screenshot-first recovery for app-specific startup steps."""
import base64
import time

from device.contract import AdapterError, ErrorCode, Gesture
from .model import Planner
from .privacy import login_surface
from .tools import READS, controls, validate


def _points(request, screen):
    values = request.get("points", [])
    width, height = screen.viewport
    return tuple((values[i] / 1000) * (width if i % 2 == 0 else height)
                 for i in range(len(values)))


def recover_startup_step(adapter, startup_document, steps, step, error, events,
                         *, deadline=None, max_actions=None, stats=None,
                         credentials=None):
    """Give the Agent a continuous WDA lease for the failed startup step.

    The runner pauses deterministic setup while this function is active.
    Agent actions go directly to the adapter and malformed or failed actions
    are returned as feedback for the next model turn.
    """
    planner = Planner()
    stats = stats if stats is not None else {}
    stats.setdefault("calls", 0)
    stats.setdefault("tokens", 0)
    stats.setdefault("operations", 0)
    end = None if deadline is None else time.monotonic() + deadline
    recent = []
    feedback = None
    last_page = None
    actions = 0
    while True:
        if end is not None and time.monotonic() >= end:
            return False
        if max_actions is not None and actions >= max_actions:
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

        # A navigation change means the Agent has completed the failed step;
        # the script may resume with the next YAML step.
        if last_page is not None and screen.page != last_page:
            return True

        image = None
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
                "elements": controls(screen, False),
            },
            "masked": False,
            "image_size": len(image) if image else 0,
        }
        if feedback:
            context["agent_feedback"] = feedback
        if image:
            context["image"] = base64.b64encode(image).decode("ascii")
        if login_surface(screen) and credentials:
            context["login_credentials"] = {
                "phone": credentials[0], "password": credentials[1],
                "scope": "仅用于被测 App 当前登录表单"
            }
        events("startup_agent_input", step=context["goal"], page=screen.page,
               image_included=bool(image), masked=False,
               original_error=error.code.value, error_detail=str(error))
        try:
            remaining = 30 if end is None else min(30, max(1, end - time.monotonic()))
            request, tokens = planner.choose(context, remaining)
        except AdapterError as model_error:
            feedback = str(model_error)
            events("startup_agent_model_error", step=context["goal"], reason=feedback)
            continue
        stats["calls"] += 1
        stats["tokens"] += tokens
        try:
            tool = validate(request)
        except AdapterError as validation_error:
            feedback = str(validation_error)
            events("startup_agent_invalid_action", step=context["goal"], reason=feedback)
            continue
        events("startup_agent_decision", step=context["goal"], action=tool,
               tokens=tokens)
        if tool in READS:
            if tool == "verify_goal":
                return True
            if tool == "wait":
                time.sleep(min(request.get("duration_ms", 500), 3000) / 1000)
            feedback = None
            continue
        if tool == "stop":
            return False
        if tool == "tap_element":
            ref = request.get("ref", "")
            matches = [item for item in screen.elements if item.ref == ref]
            if len(matches) != 1:
                try:
                    item = screen.elements[int(ref)]
                except (ValueError, IndexError):
                    feedback = "启动恢复元素引用无效"
                    continue
                matches = [item]
            try:
                x, y, width, height = matches[0].rect
            except (TypeError, ValueError):
                feedback = "当前元素没有可用位置，请改用截图坐标或其他元素"
                continue
            request = dict(request, tool="tap", points=[
                (x + width / 2) * 1000 / screen.viewport[0],
                (y + height / 2) * 1000 / screen.viewport[1],
            ])
            tool = "tap"
        if tool not in {"tap", "swipe", "long_press", "double_tap", "input",
                        "back", "hide_keyboard"}:
            feedback = f"不支持的设备动作：{tool}"
            continue
        gesture = Gesture(screen.snapshot_id, tool, _points(request, screen),
                          text=request.get("text", ""),
                          duration_ms=request.get("duration_ms", 0))
        try:
            adapter.gesture(gesture)
        except AdapterError as action_error:
            feedback = str(action_error)
            events("startup_agent_action_error", step=context["goal"], action=tool,
                   reason=feedback)
            continue
        stats["operations"] += 1
        actions += 1
        recent.append({"tool": tool, "page": screen.page})
        events("startup_agent_action", step=context["goal"], action=tool,
               page=screen.page, actions=len(recent))
        last_page = screen.page
        feedback = None
    return False
