"""Verify business goals using only observations from this run, in any order."""
from __future__ import annotations

import re

from .observation import changed, elements, loading, missing_text, normalize


def case_goals(case):
    """Preserve both sides of a legacy visit / back / visit sequence."""
    explicit = case.snapshot.get("goals")
    if explicit:
        return explicit
    goals = {}
    for i, step in enumerate(case.steps):
        if step.tool != "back":
            continue
        previous = next((s for s in reversed(case.steps[:i]) if s.tool == "tap"), None)
        following = next((s for s in case.steps[i+1:] if s.tool == "tap"), None)
        # Equal before/after assertions may describe an in-place action
        # (e.g. taking a photo), not two distinct detail screens.
        if (not previous or not following or previous.expect_text == following.expect_text
                or not previous.expect_text or not following.expect_text):
            continue
        for visit in (previous, following):
            target = _target(visit.args, "")
            if target and visit.expect_text and visit.expect_change is not False:
                goals[visit.id] = {"id": visit.id, "via": target, "expect_text": list(visit.expect_text)}
    return list(goals.values())


def _matches(goal, screen):
    if loading(screen) or missing_text(screen, goal.get("expect_text", [])):
        return False
    rows = elements(screen)
    for role in ("header", "button"):
        if role in goal and not any(row.startswith(role + " ") and
                                    normalize(goal[role]) in normalize(row) for row in rows):
            return False
    if "group" in goal:
        title, entry = map(normalize, goal["group"])
        active = False
        for row in rows:
            label = normalize(row.split('"')[1]) if '"' in row else ""
            if title in label:
                active = True
            elif active and entry in label:
                return True
            elif active and ("·" in label or re.match(r"第\d+讲", label)):
                active = False
        return False
    return True


def _target(args, screen):
    target = args.get("target", {})
    if not isinstance(target, dict):
        return ""
    if target.get("ref"):
        found = re.search(r"^" + re.escape(str(target["ref"])) + r'\s+\S+ "([^"]+)"', screen, re.M)
        return found[1] if found else ""
    return str(target.get("text") or target.get("label") or "")


def finish_expectation(goals, screen):
    for rule in goals:
        if isinstance(rule, dict) and rule.get("can_finish") and _matches(rule, screen):
            return [rule["header"], *rule.get("expect_text", []),
                    *([rule["button"]] if rule.get("button") else [])]
    return []


def evaluate(goals, observations):
    """An observation is (evidence ID, tool, arguments, settled page or empty)."""
    rules = {g["id"]: g for g in goals if isinstance(g, dict) and "id" in g}
    if not rules:
        return []
    found = {}
    prefixes = {}
    page = ref = ""
    tap = None
    for key, tool, args, text in observations:
        if tool == "tap":
            tap = (key, _target(args, page), page, ref)
        elif tool not in {"look", "wait", "wait_for"}:
            tap = None
        if not text or loading(text) or text.startswith(("Tapped ", "Error ", "Scrolled ")):
            if tool not in {"look", "wait", "wait_for"}:
                page = ref = ""
            continue
        page, ref = text, key
        for gid, rule in rules.items():
            if gid in found or not _matches(rule, page):
                continue
            evidence = [key]
            if rule.get("via"):
                if not tap:
                    continue
                action, target, before, source = tap
                name = rule["via"]
                # A sheet can leave its opener visible underneath. Require
                # newly visible destination text in addition to the tap.
                markers = [rule.get("header", name)]
                if rule.get("from_goal") and not rule.get("header"):
                    markers.extend(missing_text(before, rule.get("expect_text", [])))
                if (normalize(name) not in normalize(target) or missing_text(before, [name])
                        or not changed(before, page, markers)):
                    continue
                if rule.get("from_goal") and not _matches(rules[rule["from_goal"]], before):
                    continue
                evidence = list(dict.fromkeys([source, action, key]))
            if rule.get("header"):
                header = normalize(rule["header"])
                prefixes[gid] = {normalize(r.split('"')[1]).split(header, 1)[0] for r in elements(page)
                                 if r.startswith('header "') and header in normalize(r.split('"')[1])}
            found[gid] = evidence
    for gid, rule in rules.items():
        other = rule.get("same_prefix_as")
        if other and gid in found and other in found and not prefixes[gid].intersection(prefixes[other]):
            found.pop(gid)
    return [{"id": gid, "result": "PASS" if gid in found else "UNKNOWN",
             "evidence": found.get(gid, [])} for gid in rules]


def trace_observations(rows, run_id, handoff_id):
    for row in rows:
        if (row.get("run_id") != run_id or row.get("handoff_id") != handoff_id
                or row.get("source") == "reported" or row.get("status") != "completed"):
            continue
        tool = row["tool"]
        yield (f"agent-trace.jsonl#{row['sequence']}", tool, row["arguments"],
               row["text"] if tool == "look" else "")


def incomplete(results):
    return [r["id"] for r in results if r["result"] != "PASS"]
