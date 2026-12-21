"""Strict offline loader. Only registered actions and read-only checks are executable."""
from dataclasses import asdict, dataclass
import json
from hashlib import sha256
import re

import yaml

from device.contract import Binding, Capability


class Invalid(ValueError):
    pass


def require(ok, message):
    if not ok:
        raise Invalid(message)


class Loader(yaml.SafeLoader):
    def compose_node(self, parent, index):
        require(not self.check_event(yaml.AliasEvent), "禁止 YAML 引用")
        return super().compose_node(parent, index)

    def construct_mapping(self, node, deep=False):
        result = {}
        for key, value in node.value:
            name = self.construct_object(key)
            require(isinstance(name, str) and name not in result, "YAML 字段必须是唯一字符串")
            result[name] = self.construct_object(value, deep)
        return result


def read(path):
    try:
        data = yaml.load(path.read_text(encoding="utf-8"), Loader=Loader)
    except (yaml.YAMLError, OSError, UnicodeError, RecursionError) as exc:
        raise Invalid(f"{path.name}: 无法读取 YAML ({type(exc).__name__})") from None
    require(isinstance(data, dict), f"{path.name}: 需要映射")
    return data


def fields(row, required, optional=()):
    require(isinstance(row, dict) and set(required) <= row.keys() <= set(required) | set(optional),
            f"缺少必要字段或有未知字段，必需: {', '.join(required)}")


def names(values):
    require(isinstance(values, list) and values and
            all(isinstance(v, str) and re.fullmatch(r"[a-z][a-z0-9_.-]*", v) for v in values)
            and len(set(values)) == len(values), "需要非空且不重复的标识符列表")
    return values


# A rule cannot be removed by deleting a checkpoint from the flow.
CASES = {
    "ios-startup": ("signed_in_student", ["startup.session"], ["open_profile", "select_home"]),
    "open-orders": ("signed_in_student", ["startup.session", "orders.list"],
                    ["open_profile", "open_all_orders", "leave_orders", "select_home"]),
    "science-diagnosis-service": ("eligible_art_course",
        ["diagnosis.service.entry", "diagnosis.return.same_class"],
        ["open_art_subject_from_home", "open_eligible_diagnosis_course", "request_diagnosis",
         "enter_customer_service", "back_to_original_class"]),
}

# Named action contracts, in order: destination, mandatory assertions.
ACTIONS = {
    "open_profile": ("mine", ("signed_in",)),
    "select_home": ("home", ("home_ready",)),
    "open_all_orders": ("orders", ("orders_or_empty",)),
    "leave_orders": ("mine", ("signed_in",)),
    "open_art_subject_from_home": ("list", ("art_course_list",)),
    "open_eligible_diagnosis_course": ("detail", ("art_course_requires_diagnosis",)),
    "request_diagnosis": ("detail", ("diagnosis_dialog_visible",)),
    "enter_customer_service": ("service", ("service_ready",)),
    "back_to_original_class": ("detail", ("same_course_and_class_as_original", "diagnosis_dialog_absent")),
}
SEARCH = {"course_card", "next_cards", "leave_detail", "mode_online", "mode_offline"}
PERMISSIONS = {Capability.TAP: "navigate", Capability.BACK: "back", Capability.SCROLL: "scroll"}


@dataclass(frozen=True)
class Flow:
    suite: str
    id: str
    rules: tuple
    nodes: tuple
    finish: tuple
    entry: dict
    required: frozenset
    bindings: dict
    max_pages: int
    document: dict
    revision: str

    @property
    def binding_revision(self):
        encoded = json.dumps({k: asdict(v) for k, v in self.bindings.items()},
                             sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        return sha256(encoded.encode()).hexdigest()


def load_flow(path, suite, cid, platform, bindings):
    raw = read(path)
    fields(raw, "id platforms requires rules source allow forbid fixture checkpoints".split(),
           ("entry", "finish", "acceptance", "source_lines"))
    require(raw["id"] == cid and cid in CASES and platform in names(raw["platforms"])
            and set(raw["platforms"]) <= {"ios", "android"}, f"{cid}: 平台或用例错误")
    fixture, rules, actions = CASES[cid]
    source = raw["source"]
    root = path.parents[2].resolve()
    require(raw["rules"] == rules and isinstance(source, str) and source
            and (root / source).resolve().is_relative_to(root)
            and (root / source).is_file(), f"{cid}: 规则或来源缺失")
    allow, forbid = set(names(raw["allow"])), set(names(raw["forbid"]))
    require(not allow & forbid and "restart_app" in forbid, f"{cid}: 权限冲突")
    service = fixture == "eligible_art_course"
    data = raw["fixture"]
    fields(data, ["id"] + ("search visit_each_class_once max_pages_per_mode on_exhausted".split() if service else []))
    require(data["id"] == fixture, f"{cid}: 前置数据不符")
    finish = raw.get("finish", [])
    entry = raw.get("entry", {})
    require(entry == ({"orders": "leave_orders"} if cid == "ios-startup" else {}), "入口隔离策略错误")
    require(finish == (["leave_detail", "leave_list"] if service else []), f"{cid}: 退出路径不符")
    if service:
        limit = data["max_pages_per_mode"]
        require(type(limit) is int and 1 <= limit <= 20 and data["visit_each_class_once"] is True
                and data["search"] == ["marked_courses", "remaining_loaded_courses", "alternate_mode"]
                and data["on_exhausted"] == "blocked", "课程查找无上限或策略无效")
        require({"send_message", "submit_diagnosis", "add_to_cart"} <= forbid, "客服禁止项缺失")
    nodes = raw["checkpoints"]
    require(isinstance(nodes, list) and len(nodes) == len(actions), f"{cid}: 必经节点缺失")
    previous = None
    ids = {"entry", "end", *finish}
    for node, action in zip(nodes, actions):
        extra = {"open_eligible_diagnosis_course": {"bind": {"original": ["course_title", "class_code"]}},
                 "enter_customer_service": {"via": "diagnosis_dialog_service_button"}}.get(action, {})
        fields(node, ["id", "action", "expect", *extra] + (["require"] if previous else []))
        node_id = names([node["id"]])[0]
        expect = node["expect"]
        checks = (expect,) if isinstance(expect, str) else tuple(names(expect))
        require(node_id not in ids and node.get("require") == previous and node["action"] == action
                and checks == ACTIONS[action][1] and all(node[k] == v for k, v in extra.items()),
                f"{cid}/{node_id}: 节点不可达、动作、绑定或原断言不符")
        previous = node_id
        ids.add(node_id)
    intents = (set(actions) - {"open_eligible_diagnosis_course"}) | set(finish) | set(entry.values())
    if service:
        intents.update(SEARCH)
    require(intents <= bindings.keys() and not intents & forbid, f"{cid}: 缺少端侧绑定或动作被禁止")
    selected = {k: bindings[k] for k in intents}
    required = {Capability.UI_TREE, *(b.action for b in selected.values())}
    if service:
        required.update({Capability.SCREENSHOT, Capability.DOM})
    require(set(names(raw["requires"])) == required and
            allow == {PERMISSIONS[b.action] for b in selected.values()}, f"{cid}: 权限或设备能力不符")
    content = (root / source).read_bytes()
    if "source_lines" in raw:
        anchors = raw["source_lines"]
        require(isinstance(anchors, list) and anchors and all(isinstance(a, str) and a for a in anchors),
                f"{cid}: 需求定位无效")
        lines = content.decode().splitlines()
        matches = [[line for line in lines if line.startswith(a)] for a in anchors]
        require(all(len(group) == 1 for group in matches), f"{cid}: 需求定位缺失或不唯一")
        content = "\n".join(group[0] for group in matches).encode()
    return Flow(suite, cid, tuple(rules), tuple(nodes), tuple(finish), entry, frozenset(required),
                selected, data.get("max_pages_per_mode", 0), raw,
                sha256(path.read_bytes() + content).hexdigest())


def load(root, platform, policies):
    manifest = read(root / "suites.yaml")
    fields(manifest, ["schema", "suites"])
    require(type(manifest["schema"]) is int and manifest["schema"] == 1
            and isinstance(manifest["suites"], dict), "不支持的用例 schema")
    require(platform in policies, f"未注册平台: {platform}")
    app, roles = policies[platform]
    data = read(root / "bindings" / platform / "navigation.yaml")
    fields(data, ["schema", "revision", "app", "bindings"])
    require(type(data["schema"]) is int and data["schema"] == 1 and data["app"] == app
            and isinstance(data["revision"], str) and data["revision"], "端侧版本或应用错误")
    fields(data["bindings"], roles)
    bindings = {}
    for intent, row in data["bindings"].items():
        fields(row, ["page", "role", "action"], ["parent", "direction"])
        require(all(isinstance(value, str) for value in row.values()) and
                (row["page"], row["role"], row["action"], row.get("parent"), row.get("direction"))
                in roles[intent], f"越权或错页绑定: {intent}")
        bindings[intent] = Binding(platform, app, data["revision"], row["page"], row["role"],
                                   Capability(row["action"]), row.get("parent"), row.get("direction"))
    flows = {}
    for suite in names(list(manifest["suites"])):
        for cid in names(manifest["suites"][suite]):
            require(cid not in flows, f"重复用例: {cid}")
            flows[cid] = load_flow(root / "flows" / suite / f"{cid}.yaml", suite, cid, platform, bindings)
    require(flows.keys() == CASES.keys(), "M2 用例清单不完整")
    return flows
