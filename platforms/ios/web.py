"""Short-lived inspector process. No native session handles, callbacks or writable DOM API."""
import asyncio
import json
from pathlib import Path
import subprocess
import sys
from urllib.parse import urlsplit

from device.contract import AdapterError, ErrorCode


def inspect_web(serial, app, page, timeout_ms, *, stall_reply=False):
    if timeout_ms <= 0:
        raise AdapterError(ErrorCode.TIMEOUT)
    try:
        proc = subprocess.run([sys.executable, "-m", "platforms.ios.web"],
                              input=json.dumps([serial, app, page, stall_reply, timeout_ms]), text=True, capture_output=True,
                              timeout=timeout_ms / 1000, check=True)
        reply = json.loads(proc.stdout)
    except subprocess.TimeoutExpired:
        # subprocess.run kills and reaps the worker; it cannot deliver a late result.
        if stall_reply:
            raise AdapterError(ErrorCode.MISSING, "未确认 H5 超时注入及清理完成") from None
        raise AdapterError(ErrorCode.TIMEOUT, "Web Inspector") from None
    except (ValueError, subprocess.CalledProcessError, OSError):
        raise AdapterError(ErrorCode.MISSING, "Web Inspector 连接失败，检查设备与应用可检查性") from None
    if reply.get("timeout"):
        if stall_reply and not reply["sent"]:
            raise AdapterError(ErrorCode.MISSING, "超时前未发出 H5 查询: " + reply["stage"])
        raise AdapterError(ErrorCode.TIMEOUT, "Web Inspector: " + reply["stage"])
    if page == "__inventory__":
        return reply["documents"]
    return evidence(reply["documents"], page)


def evidence(documents, page):
    visible = [d for d in documents if d["visible"]]
    # The order summary can remain in the native snapshot while the SPA
    # opens the address form. Preserve the privacy veto, never stale targets.
    if any("address_view" in d.get("facts", ()) for d in visible):
        if len(visible) != 1 or not visible[0]["ready"] or visible[0]["page"] != page:
            return frozenset({"address_view"})
    if not visible:
        raise AdapterError(ErrorCode.MISSING, "无可检查的前台 WKWebView")
    if len(visible) != 1:
        raise AdapterError(ErrorCode.TARGET, "多个可见 WKWebView")
    doc = visible[0]
    if page == "unknown" and doc["page"] in {"list", "detail", "service", "order", "cart", "learning", "courses", "lessons", "practice", "topic"}:
        page = doc["page"]
    if doc["page"] != page:
        raise AdapterError(ErrorCode.PAGE, "DOM 与原生页面不一致")
    if not doc["ready"]:
        raise AdapterError(ErrorCode.STALE, "文档加载中")
    return frozenset({"dom:" + page, *doc["facts"]})


async def read(serial, bundle, expected, stall_reply, timeout_ms):
    state = {"sent": False, "stage": "connect"}
    try:
        # Reserve time for WIR teardown before the host's hard process limit.
        async with asyncio.timeout(max(0.01, timeout_ms / 1000 - 1.5)):
            state["documents"] = await collect(serial, bundle, expected, stall_reply, state)
    except TimeoutError:
        state["timeout"] = True
    return state


async def collect(serial, bundle, expected, stall_reply, state):
    from pymobiledevice3.lockdown import create_using_usbmux
    from pymobiledevice3.services.webinspector import WebinspectorService, WirTypes

    query = Path(__file__).with_name("observe.js").read_text()
    async with await create_using_usbmux(serial=serial, autopair=False) as client:
        async with WebinspectorService(client) as inspector:
            state["stage"] = "list"
            pairs = await inspector.get_open_application_pages(timeout=0.75)
            docs = []
            for pair in pairs:
                app, page = pair.application, pair.page
                if app.bundle != bundle or not app.active or page.type_ not in {
                        WirTypes.PAGE, WirTypes.WEB, WirTypes.WEB_PAGE}:
                    continue
                if expected == "__inventory__":
                    docs.append({"type":str(page.type_), "attached":bool(page.web_connection_id)})
                    continue
                if expected == "service" and "详情" in (page.web_title or ""):
                    continue  # The suspended class detail cannot answer WebKit queries.
                path = urlsplit(page.web_url or "").path.rstrip("/")
                if expected in {"courses","lessons","practice","topic","unknown"} and path.endswith("/learningIndex"):
                    continue
                if expected in {"lessons","practice","topic","unknown"} and path.endswith("/totalSession"):
                    continue
                if (expected in {"practice","topic","unknown"} and path.endswith(("/lessonDetail","/lessonDetailTemp"))
                        and any("/afterClass/" in (v.page.web_url or "") and v.application.bundle == bundle for v in pairs)):
                    continue
                if page.web_connection_id:
                    raise RuntimeError("WKWebView already inspected")
                state["stage"] = "attach"
                session = await inspector.inspector_session(app, page)
                try:
                    state["stage"] = "evaluate"
                    if stall_reply:
                        # Pause only the client after sending a real read.
                        await session.send_message_to_target({
                            "method": "Runtime.evaluate",
                            "params": {"expression": query, "returnByValue": True},
                        })
                        state["sent"] = True
                        state["stage"] = "await_reply"
                        async with asyncio.timeout(0.5):
                            await asyncio.Event().wait()
                    docs.append(await session.runtime_evaluate(query, return_by_value=True))
                finally:
                    await inspector.teardown_inspector_socket(session.protocol.id_, app.id_, page.id_)
            return docs


if __name__ == "__main__":
    print(json.dumps(asyncio.run(read(*json.load(sys.stdin)))))
