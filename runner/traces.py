"""FusionTest action codec + host-owned, content-addressed navigation traces."""
from dataclasses import asdict
from hashlib import sha256
import json
import os
import re
from uuid import uuid4

from fusiontest.core.action_model import Action
from fusiontest.core.replay import RecordedAction, record_action, resolve_action
from fusiontest.core.screen_parser import UIElement

from device.contract import AdapterError, ErrorCode


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def digest(value):
    return sha256(encode(value)).hexdigest()


def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix("." + uuid4().hex)
    temp.write_bytes(data)
    temp.replace(path)


def signature(snap):
    # Never persist positions, chat, AX ids or the class selected on a previous run.
    facts = {"service_title", "service_input", "dialog_absent", "my_orders", "keyboard",
             "dom:detail", "dom:list", "login_required", "wrong_order_tab"}
    # A chat title and input can settle before the local back chevron. The
    # back action still has to resolve its own unique, freshly checked target.
    roles = {"web:dialog_service", "web:dialog_consult", "notice:close", "web:notice_close",
             "web:diagnose"}
    return [snap.page, sorted(facts & snap.evidence),
            sorted({e.role for e in snap.elements if e.actionable} & roles)]


def require(ok, reason):
    if not ok:
        raise AdapterError(ErrorCode.DENIED, "轨迹：" + reason)


class Trace:
    def __init__(self, root, plan, ctx, replay, events):
        self.root, self.replay, self.events = root, replay, events
        self.scope = {"schema": 3, "platform": ctx.platform, "app": ctx.app_id,
                      "build": ctx.build, "device": ctx.device_key,
                      "cases": [[f.id, f.revision, f.binding_revision]
                                for f in plan]}
        self.rows = []
        self.saved = None
        self.active = None
        self.token = None
        self.bound = False
        self.learning = False
        self.safe = not any(b.write for f in plan for b in f.bindings.values())

    def start(self, snap):
        if self.bound:
            return
        self.bound = True
        self.scope.update(layout=[*snap.viewport, snap.orientation, snap.scale], entry=signature(snap))
        self.active = self.root / "verified" / (digest(self.scope) + ".txt")
        if self.replay or (not self.learning and self.active.exists()):
            try:
                self.token = (self.active.read_text() if self.replay in (None, "verified")
                              else self.replay)
                require(self.safe and re.fullmatch("[a-f0-9]{64}", self.token), "无有效回放摘要")
                data = json.loads((self.root / "candidates" / (self.token + ".json")).read_bytes())
                require(digest(data) == self.token and data["scope"] == self.scope,
                        "摘要、应用、平台、规则、布局或起点不符")
                require(data["pid"] != os.getpid() and isinstance(data["rows"], list) and data["rows"]
                        and all(isinstance(r, dict) and isinstance(r.get("after"), list)
                                and len(r["after"]) == 3 for r in data["rows"]),
                        "需由独立进程回放完整候选")
                self.saved = data["rows"]
                self.events("trace", state="loaded", digest=self.token, strict=bool(self.replay))
            except (ValueError, OSError, TypeError, KeyError, AdapterError):
                if self.replay:
                    raise AdapterError(ErrorCode.DENIED, "轨迹缺失、无效或与本次任务不匹配") from None
                self.invalidate()

    def invalidate(self):
        if self.active and self.active.exists() and self.active.read_text() == self.token:
            self.active.unlink(missing_ok=True)
        self.events("trace", state="invalidated", digest=self.token)
        self.saved = None

    def peek(self):
        if self.saved is not None and len(self.rows) < len(self.saved):
            return self.saved[len(self.rows)]
        return {}

    def action(self, attempt, intent, index, repair=False, live=None):
        binding = live.binding if live else attempt.bindings[intent]
        if binding.write:
            require(self.saved is None, "禁止回放写入")
            self.safe = False
        snap = attempt.snap
        if live:
            # The host independently classified the touch. Never persist text,
            # pixels or private identifiers, nor promote any possible write.
            from .privacy import protected
            if protected(snap) or live.tool == "input":
                self.safe = False
            row = dict(case=attempt.flow.id, node=attempt.node, intent=intent, before=signature(snap),
                       repair=attempt.intent, phase="after" if attempt.sent else "before",
                       primary=live.primary, gesture=live.record())
            if self.saved is not None:
                require(all(self.peek().get(k)==v for k,v in row.items()), "探索路径已变化")
            return row
        label = binding.role
        role = label.replace("{index}", str(index))
        # The host resolves the live card against current fixture data. FusionTest
        # sees the logical selector, never a prior rank or device handle.
        elements = [UIElement(i, snap.page, label if e.role == role else e.role)
                    for i, e in enumerate(snap.elements)
                    if e.actionable and e.snapshot_id == snap.snapshot_id]
        matches = [item for item in elements if item.label == label]
        if len(matches) != 1 or binding.page != snap.page:
            raise AdapterError(ErrorCode.TARGET, "控件不唯一或页面不符")
        action = Action(binding.action.value, matches[0].index, label)
        row = dict(case=attempt.flow.id, node=attempt.node, intent=intent, before=signature(snap),
                   action=asdict(record_action(action, elements)))
        if self.saved is not None:
            expected = self.peek()
            require(all(expected.get(k) == v for k, v in row.items()), "步骤或动作前页面不符")
            resolved = resolve_action(RecordedAction(**expected["action"]), elements)
            require(resolved is not None and resolved.element_index == matches[0].index
                    and resolved.action_type == binding.action.value, "无法重新定位")
        return row

    def append(self, row, snap):
        row["after"] = signature(snap)
        if self.saved is not None:
            require(self.peek() == row, "动作后页面或必经节点不符")
        self.rows.append(row)

    def finish(self, success):
        if not success or not self.safe or not self.bound:
            return
        if self.saved is not None:
            require(self.rows == self.saved, "路径未完整执行")
            if self.replay and self.replay != "verified":
                atomic(self.active, self.token.encode())
                self.events("trace", state="promoted", digest=self.token)
            else:
                self.events("trace", state="verified", digest=self.token)
        elif not self.replay and self.rows:
            data = dict(pid=os.getpid(), scope=self.scope, rows=self.rows)
            token = digest(data)
            atomic(self.root / "candidates" / (token + ".json"), encode(data))
            self.events("trace", state="candidate", digest=token)
