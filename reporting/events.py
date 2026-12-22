from datetime import datetime, timezone
from html import escape
import json
from pathlib import Path
import xml.etree.ElementTree as ET


_PRIVATE_KEYS = {
    "password", "phone", "email", "token", "api_key", "key", "secret",
    "screenshot", "image", "raw", "controls", "elements", "snapshot",
    "account", "credential", "credentials",
}


def _safe(value, key=""):
    """Keep report fields useful while excluding credentials and raw device data."""
    if key.lower() in _PRIVATE_KEYS or any(part in key.lower() for part in _PRIVATE_KEYS):
        return "[已隐藏]"
    if isinstance(value, dict):
        return {str(k): _safe(v, str(k)) for k, v in value.items()
                if str(k).lower() not in _PRIVATE_KEYS}
    if isinstance(value, (list, tuple)):
        return [_safe(v, key) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


class Events:
    def __init__(self, directory, run_id, platform, device, build, metadata=None):
        directory.mkdir(parents=True, exist_ok=False)
        self.path = directory / "events.jsonl"
        self.html_path = directory / "report.html"
        self.junit_path = directory / "junit.xml"
        self.started_at = datetime.now(timezone.utc)
        self.context = dict(run_id=run_id, platform=platform, device=device, build=build,
                            system="iOS" if platform == "ios" else platform,
                            runner="YAML Runner M6",
                            driver="Tapwright 2.2.0 + WDA")
        if metadata:
            self.context.update(metadata)
        self.results = {}

    def __call__(self, kind, **fields):
        row = dict(self.context, at=datetime.now(timezone.utc).isoformat(), kind=kind, **fields)
        line = json.dumps(row, ensure_ascii=False)
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(line+"\n")
        if kind == "result":
            self.results[fields["case"]] = fields["status"]
        if kind != "command":
            print(line, flush=True)

    def summarize(self):
        states = set(self.results.values())
        code = 1 if "FAIL" in states else 0 if states == {"PASS"} else 2
        finished = datetime.now(timezone.utc)
        self("summary", results=self.results, exit_code=code,
             started_at=self.started_at.isoformat(), finished_at=finished.isoformat(),
             duration_ms=round((finished-self.started_at).total_seconds()*1000))
        self._write_reports(code)
        print(f"报告 HTML: {self.html_path}", flush=True)
        print(f"报告 JUnit: {self.junit_path}", flush=True)
        return code

    def _rows(self):
        rows = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            try:
                rows.append(_safe(json.loads(line)))
            except json.JSONDecodeError:
                continue
        return rows

    def _write_reports(self, code):
        rows = self._rows()
        results = [row for row in rows if row.get("kind") == "result"]
        summary = {row.get("case"): row.get("status") for row in results if row.get("case")}
        title = f"学什么自动化测试 · {self.context['platform']} · {self.context['device']}"
        def case_rows(case):
            return [row for row in rows if row.get("case") == case]

        def first_page(items):
            return next((row.get("page") for row in items if row.get("page")), "")

        def last_page(items):
            return next((row.get("page") for row in reversed(items) if row.get("page")), "")

        def sources(items):
            values = []
            for row in items:
                for key in ("sources", "source"):
                    value = row.get(key)
                    if isinstance(value, list):
                        values.extend(str(item) for item in value)
                    elif value:
                        values.append(str(value))
            return ", ".join(dict.fromkeys(values))

        def handoff(items):
            reasons = [str(row.get("error") or row.get("reason")) for row in items
                       if row.get("kind") in {"takeover", "handoff_end", "checkpoint"}
                       and (row.get("error") or row.get("reason"))]
            owners = [str(row.get("owner")) for row in items if row.get("owner")]
            return ("Agent → 脚本" if "script" in owners and "agent" in owners else
                    "Agent" if "agent" in owners else "脚本"), (reasons[-1] if reasons else "")

        action_count = sum(row.get("kind") in {"command", "decision", "recheck"} for row in rows)
        takeover_count = sum(row.get("kind") == "takeover" for row in rows)
        trace_states = [str(row.get("state")) for row in rows if row.get("kind") == "trace"]
        model_calls = next((row.get("model_calls") for row in reversed(rows)
                            if row.get("kind") == "agent_summary"), 0)
        evidence = sorted({item for row in rows for item in (
            row.get("sources") if isinstance(row.get("sources"), list) else [])})
        body = [
            "<!doctype html><meta charset=\"utf-8\"><title>学什么自动化测试报告</title>",
            "<style>body{font:14px -apple-system,BlinkMacSystemFont,sans-serif;margin:24px}"
            "table{border-collapse:collapse;width:100%}th,td{border:1px solid #ddd;padding:6px;text-align:left}"
            ".PASS{color:#087f23}.FAIL{color:#b42318}.BLOCKED,.SKIPPED{color:#9a6700}</style>",
            f"<h1>{escape(title)}</h1>",
            f"<p>系统：{escape(str(self.context.get('system')))}　驱动：{escape(str(self.context.get('driver')))}"
            f"　构建：{escape(str(self.context.get('build') or '未提供'))}　退出码：{code}</p>",
            f"<p>动作：{action_count}　接管：{takeover_count}　模型调用：{escape(str(model_calls))}"
            f"　轨迹：{escape(', '.join(trace_states) or '无')}</p>",
            f"<p>证据来源：{escape(', '.join(evidence) or '未记录')}</p>",
            "<table><thead><tr><th>用例</th><th>状态</th><th>起始页</th><th>结束页</th>"
            "<th>控制权</th><th>证据</th><th>原因</th></tr></thead><tbody>",
        ]
        for case, status in summary.items():
            items = case_rows(case)
            reasons = [str(row.get("reason", "")) for row in items
                       if row.get("kind") in {"checkpoint", "blocked", "result"}
                       and row.get("reason")]
            owner, handoff_reason = handoff(items)
            reason = reasons[-1] if reasons else handoff_reason
            body.append(f"<tr><td>{escape(str(case))}</td><td class=\"{escape(str(status))}\">"
                        f"{escape(str(status))}</td><td>{escape(first_page(items))}</td>"
                        f"<td>{escape(last_page(items))}</td><td>{escape(owner)}</td>"
                        f"<td>{escape(sources(items) or '未记录')}</td><td>{escape(reason)}</td></tr>")
        if not summary:
            body.append("<tr><td>session</td><td class=\"BLOCKED\">BLOCKED</td>"
                        "<td></td><td></td><td>脚本</td><td>未记录</td><td>未产生用例结果</td></tr>")
        body.append("</tbody></table>")
        body.append("<h2>事件摘要</h2><pre>")
        body.append(escape(json.dumps(rows, ensure_ascii=False, indent=2)))
        body.append("</pre>")
        self.html_path.write_text("\n".join(body), encoding="utf-8")

        suite = ET.Element("testsuite", {
            "name": "学什么自动化测试",
            "tests": str(max(1, len(summary))),
            "failures": str(sum(status == "FAIL" for status in summary.values())),
            "errors": str(sum(status == "BLOCKED" for status in summary.values())),
            "skipped": str(sum(status == "SKIPPED" for status in summary.values())),
        })
        if summary:
            for case, status in summary.items():
                test = ET.SubElement(suite, "testcase", {"name": str(case)})
                if status == "FAIL":
                    failure = ET.SubElement(test, "failure", {"message": "用例失败"})
                    failure.text = next((str(row.get("reason")) for row in rows
                                         if row.get("case") == case and row.get("reason")), "")
                elif status == "BLOCKED":
                    error = ET.SubElement(test, "error", {"message": "用例受阻"})
                    error.text = next((str(row.get("reason")) for row in rows
                                       if row.get("case") == case and row.get("reason")), "")
                elif status == "SKIPPED":
                    ET.SubElement(test, "skipped")
        else:
            ET.SubElement(suite, "testcase", {"name": "session"}).append(
                ET.Element("error", {"message": "未产生用例结果"}))
        ET.ElementTree(suite).write(self.junit_path, encoding="utf-8", xml_declaration=True)
