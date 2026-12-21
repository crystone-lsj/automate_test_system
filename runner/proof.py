"""Count only a single, complete, version-matched attempt for each outcome."""
import json

from .schema import ACTIONS, require


def complete(flow, events):
    assertions = [(e["node"], e.get("check"), e.get("page"), e.get("result"))
                  for e in events if e["kind"] == "assertion" and e.get("snapshot")]
    expected = [(node["id"], check, ACTIONS[node["action"]][0], "verified")
                for node in flow.nodes for check in ACTIONS[node["action"]][1]]
    nodes = [n["id"] for n in flow.nodes] + list(flow.finish)
    sent = {e["node"] for e in events if e["kind"] == "command" and e["state"] == "sent"
            and e.get("receipt") and not e.get("error")}
    return (assertions == expected and events[-1].get("confirmed") == nodes
            and set(nodes) <= sent and all(e.get("via_dialog") is True for e in events
                                          if e.get("check") == "service_ready"))


def outcomes(flow, events):
    fixtures = [e for e in events if e["kind"] == "fixture" and e["node"] == "detail"]
    result = events[-1]["status"]
    if not fixtures:
        return {"eligible": result} if result in ("FAIL", "BLOCKED") else {}
    if len(fixtures) != 1:
        return {}
    fixture = fixtures[0]
    if fixture.get("missing") == flow.document["fixture"]["id"] and result == "BLOCKED":
        return {"eligible": "MISSING"}
    if fixture.get("matched") != flow.document["fixture"]["id"]:
        return {}
    matched = ["eligible"]
    if fixture.get("alternate_mode") is True:
        matched.append("alternate_mode")
    elif fixture.get("first_ineligible") is True:
        matched.append("later_course")
    if any(e["node"] == "service" for e in events):
        matched.append("dialog")
    if result == "PASS" and not complete(flow, events):
        return {}
    return {p: result for p in matched}


def collect(paths, builds, flows, app):
    scores, ignored = {}, []
    for path in paths:
        rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
        require(rows and all(isinstance(e, dict) for e in rows), "无效事件文件")
        run, end = rows[0], rows[-1]
        platform = run.get("platform")
        if (run.get("kind") != "run" or end.get("kind") != "summary" or not run.get("run_id")
                or platform != "ios" or platform not in builds or run.get("build") != builds[platform]
                or run.get("app") != app or not run.get("device")
                or not all(all(e.get(k) == run.get(k) for k in ("run_id", "platform", "build", "device"))
                           for e in rows)):
            ignored.append(f"{path.name}：运行不完整或应用、平台、构建不匹配")
            continue
        for cid, flow in flows.items():
            if "diagnosis.service.entry" not in flow.rules or cid not in run["cases"]:
                continue
            case = [e for e in rows if e.get("case") == cid]
            if not case:
                continue
            attempt = case[-1].get("attempt")
            events = [e for e in case if e.get("attempt") == attempt]
            first, last = events[0], events[-1]
            status = last.get("status")
            if (not attempt or first["kind"] != "start" or last["kind"] != "result"
                    or first.get("revision") != flow.revision or first.get("bindings") != flow.binding_revision
                    or first.get("rules") != list(flow.rules) or first.get("suite") != flow.suite
                    or status not in ("PASS", "FAIL", "BLOCKED") or end["results"].get(cid) != status
                    or any(e["kind"] in ("start", "result") for e in events[1:-1])):
                ignored.append(f"{run['run_id']}：{cid} 缺少匹配的版本或完整结果")
                continue
            observed = outcomes(flow, events)
            if not observed:
                ignored.append(f"{run['run_id']}：缺少分支、操作或原断言证据")
            for proof, state in observed.items():
                key = (platform, cid, proof)
                if key not in scores or last["at"] > scores[key]["at"]:
                    scores[key] = dict(state=state, run=run["run_id"], device=run["device"],
                                       attempt=attempt, at=last["at"])
    return scores, ignored
