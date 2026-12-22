"""Strict offline loader. Only registered actions and read-only checks are executable."""
from dataclasses import asdict, dataclass, replace
import json
from hashlib import sha256
import re

import yaml

from device.contract import Binding, Capability, WriteGrant
from . import homework, checkout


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


def validate_migration(root, manifest):
    """Require the M5 migration ledger to match the executable YAML catalog."""
    path = root / "migration.yaml"
    require(path.is_file(), "缺少 M5 迁移台账 migration.yaml")
    plan = read(path)
    fields(plan, "baseline target platform_defaults exploration gaps suites".split())
    require(plan["target"] == "flows/{suite}/{id}.yaml", "M5 目标路径模板错误")
    defaults = plan["platform_defaults"]
    require(isinstance(defaults, dict) and set(defaults) == {"ios", "android"}
            and all(isinstance(value, str) and value for value in defaults.values()),
            "M5 平台迁移状态不完整")
    require(isinstance(plan["baseline"], dict) and plan["baseline"], "M5 基线记录缺失")
    require(isinstance(plan["exploration"], list) and isinstance(plan["gaps"], list),
            "M5 探索或缺口清单格式错误")
    require(set(plan["suites"]) == set(manifest["suites"]), "M5 套件台账与 suites.yaml 不一致")

    published = set()
    for suite, row in plan["suites"].items():
        fields(row, ["source", "cases"], ["data", "expect", "effects", "checkout_only"])
        require(isinstance(row["source"], str) and row["source"], f"{suite}: M5 来源缺失")
        case_rows = row["cases"]
        require(isinstance(case_rows, list) and case_rows, f"{suite}: M5 用例清单为空")
        ids = []
        for case in case_rows:
            fields(case, ["id", "batch", "data", "expect", "effects"], ["ios", "checkout"])
            cid = case["id"]
            require(isinstance(cid, str) and re.fullmatch(r"[a-z][a-z0-9_.-]*", cid),
                    f"{suite}: M5 用例 ID 无效")
            require(isinstance(case["batch"], str) and case["batch"] in {"A", "B", "C", "D"},
                    f"{cid}: M5 批次无效")
            require(all(isinstance(case[key], str) and case[key]
                        for key in ("data", "expect", "effects")),
                    f"{cid}: M5 数据、验收或副作用说明缺失")
            ids.append(cid)
        require(len(ids) == len(set(ids)), f"{suite}: M5 用例 ID 重复")
        require(ids == manifest["suites"].get(suite), f"{suite}: M5 台账顺序或用例集合不一致")
        published.update(ids)
        for cid in ids:
            flow = root / "flows" / suite / f"{cid}.yaml"
            require(flow.is_file(), f"{cid}: M5 目标 YAML 缺失")

    for item in plan["exploration"]:
        fields(item, ["id", "target", "data", "expect", "effects"])
        require(isinstance(item["id"], str) and item["id"] not in published,
                "M5 探索任务不能覆盖正式用例")
        target = (root / item["target"]).resolve()
        require(target.is_relative_to(root.resolve()) and str(target).endswith(".yaml"),
                f"{item['id']}: M5 探索目标路径无效")
    for item in plan["gaps"]:
        fields(item, ["source", "status"])
        require(all(isinstance(item[key], str) and item[key] for key in ("source", "status")),
                "M5 缺口记录不完整")


def fields(row, required, optional=()):
    require(isinstance(row, dict) and set(required) <= row.keys() <= set(required) | set(optional),
            f"缺少必要字段或有未知字段，必需: {', '.join(required)}")


def names(values):
    require(isinstance(values, list) and values and
            all(isinstance(v, str) and re.fullmatch(r"[a-z][a-z0-9_.-]*", v) for v in values)
            and len(set(values)) == len(values), "需要非空且不重复的标识符列表")
    return values


# A rule cannot be removed by deleting a checkpoint from the flow.
SESSION_CASES = {"ios-startup", "ios-login"}

CASES = {
    "ios-startup": ("app_launchable", ["startup.session"], []),
    "ios-login": ("signed_in_student", ["startup.login"], []),
    "open-orders": ("signed_in_student", ["startup.session", "orders.list"],
                    ["open_profile", "open_all_orders", "leave_orders", "select_home"]),
    "pending-orders": ("signed_in_student", ["startup.session", "orders.list", "orders.pending"],
                       ["open_profile", "open_all_orders", "select_pending", "leave_orders", "select_home"]),
    "science-diagnosis": ("eligible_art_course", ["diagnosis.abandon", "diagnosis.return.same_class"],
        ["open_art_subject_from_home", "open_eligible_diagnosis_course", "request_diagnosis", "abandon_diagnosis"]),
    "science-diagnosis-service": ("eligible_art_course",
        ["diagnosis.service.entry", "diagnosis.return.same_class"],
        ["open_art_subject_from_home", "open_eligible_diagnosis_course", "request_diagnosis",
         "enter_customer_service", "back_to_original_class"]),
}

# Named action contracts, in order: destination, mandatory assertions.
COURSES = {
    "h5-home-icons": "open_science_icon leave_list",
    "h5-autumn": "autumn autumn_first leave_list",
    "h5-short": "short_term short_all leave_list",
    "science-mode-return": "autumn autumn_science mode_online mode_offline first_course leave_detail leave_list",
    "science-service": "autumn autumn_science mode_offline first_course footer_service back_to_original_class",
    "science-navigation": "autumn autumn_science mode_offline map_course open_map leave_map",
}
for case, path in COURSES.items():
    CASES[case] = ("science_course", ["course." + case], path.split())

ACTIONS = {
    "open_science_icon": ("list", ("science_list",)),
    "autumn": ("home", ("autumn_selected",)),
    "short_term": ("home", ("short_selected",)),
    "short_all": ("list", ("short_list",)),
    "autumn_first": ("list", ("term_list",)),
    "autumn_science": ("list", ("autumn_list",)),
    "mode_online": ("list", ("online_active",)),
    "mode_offline": ("list", ("offline_active",)),
    "first_course": ("detail", ("same_course_and_class_as_original",)),
    "map_course": ("detail", ("same_course_and_class_as_original",)),
    "footer_service": ("service", ("service_ready",)),
    "open_map": ("map", ("routes_visible",)),
    "leave_map": ("detail", ("same_course_and_class_as_original",)),
    "leave_detail": ("list", ("same_mode_and_first",)),
    "leave_list": ("home", ("home_ready",)),
    "open_profile": ("mine", ("signed_in",)),
    "select_home": ("home", ("home_ready",)),
    "open_all_orders": ("orders", ("orders_or_empty",)),
    "select_pending": ("orders", ("pending_records_or_empty",)),
    "abandon_diagnosis": ("detail", ("same_course_and_class_as_original", "diagnosis_dialog_absent")),
    "leave_orders": ("mine", ("signed_in",)),
    "open_art_subject_from_home": ("list", ("art_course_list",)),
    "open_eligible_diagnosis_course": ("detail", ("art_course_requires_diagnosis",)),
    "request_diagnosis": ("detail", ("diagnosis_dialog_visible",)),
    "enter_customer_service": ("service", ("service_ready",)),
    "back_to_original_class": ("detail", ("same_course_and_class_as_original", "diagnosis_dialog_absent")),
}
SEARCH = {"course_card", "next_cards", "leave_detail", "mode_online", "mode_offline"}
for case, path in checkout.PATHS.items():
    CASES[case] = (case, ["checkout."+case], path.split())
ACTIONS.update({k:(page,(check,)) for k,(page,check) in checkout.STEPS.items()})
for case, path in homework.PATHS.items():
    CASES[case] = (case, ["homework."+case], path.split())
ACTIONS.update({k:(page,(check,)) for k,(page,check) in homework.STEPS.items()})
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
           ("entry", "finish", "acceptance", "source_lines", "startup", "startup_guards",
            "session", "login_guards"))
    require(raw["id"] == cid and cid in CASES and platform in names(raw["platforms"])
            and set(raw["platforms"]) <= {"ios", "android"}, f"{cid}: 平台或用例错误")
    fixture, rules, actions = CASES[cid]
    hw = cid in homework.PATHS
    payment = cid in checkout.PATHS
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
    startup = raw.get("startup", [])
    if cid in SESSION_CASES:
        expected_session = "startup" if cid == "ios-startup" else "login"
        require(raw.get("session") == expected_session,
                f"{cid}: session 类型错误")
        require(entry == {} and finish == [] and isinstance(startup, list) and startup,
                f"{cid}: 会话用例必须只有独立步骤")
        require(isinstance(startup, list) and startup, f"{cid} 必须声明独立会话步骤")
        guards = raw.get("login_guards", [])
        require(isinstance(guards, list) and all(isinstance(v, str) and v for v in guards),
                f"{cid}: 登录标记格式错误")
        setup_kinds = {"tap_if_present", "tap_unique_if_present", "dismiss_row_arrow_if_present",
                       "password_login_if_present", "tap_first_card_if_present", "wait_for_labels"}
        setup_ids = set()
        for step in startup:
            require(isinstance(step, dict), "启动步骤必须是映射")
            fields(step, ["id", "kind"], ("labels", "roles", "title", "arrow_role", "arrow_size",
                                           "right_margin", "row_tolerance", "edge_tolerance", "input_roles",
                                           "consent_words", "submit_labels", "submit_roles", "headers",
                                           "min_width_ratio", "settle_seconds", "required"))
            require(isinstance(step["id"], str) and re.fullmatch(r"[a-z][a-z0-9_.-]*", step["id"])
                    and step["id"] not in setup_ids, "启动步骤 ID 无效或重复")
            require(step["kind"] in setup_kinds, f"未知启动步骤类型: {step['kind']}")
            if "required" in step:
                require(type(step["required"]) is bool, f"{cid}/{step['id']}: required 必须是布尔值")
            setup_ids.add(step["id"])
        required = set()
        try:
            required = {Capability(value) for value in names(raw["requires"])}
        except ValueError:
            raise Invalid(f"{cid}: requires 包含未知设备能力") from None
        require(set(names(raw["requires"])) == {value.value for value in required},
                f"{cid}: requires 格式错误")
        require(Capability.UI_TREE in required and Capability.TAP in required,
                f"{cid}: 会话用例至少需要 ui_tree 和 tap")
        if cid == "ios-login":
            require(Capability.INPUT in required and
                    any(step["kind"] == "password_login_if_present" for step in startup),
                    "ios-login 缺少账号输入步骤")
        content = (root / source).read_bytes()
        if "source_lines" in raw:
            anchors = raw["source_lines"]
            require(isinstance(anchors, list) and anchors and all(isinstance(a, str) and a for a in anchors),
                    f"{cid}: 需求定位无效")
            lines = content.decode().splitlines()
            matches = [[line for line in lines if line.startswith(a)] for a in anchors]
            require(all(len(group) == 1 for group in matches), f"{cid}: 需求定位缺失或不唯一")
            content = "\n".join(group[0] for group in matches).encode()
        return Flow(suite, cid, tuple(rules), (), (), {}, frozenset(required), {}, 0, raw,
                    sha256(path.read_bytes() + content).hexdigest())
    else:
        require(startup == [], f"{cid}: 只有会话用例可以声明启动步骤")
    require(entry == {}, "入口隔离策略错误")
    require(finish == (checkout.finish(cid) if payment else homework.finish(cid) if hw else ["leave_detail", "leave_list"] if service or actions[-1] in
                        ("leave_map", "back_to_original_class") else []), f"{cid}: 退出路径不符")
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
        required_checks = (("abandon_dialog_visible",) if action == "request_diagnosis" and
                           "abandon_diagnosis" in actions else ACTIONS[action][1])
        require(node_id not in ids and node.get("require") == previous and node["action"] == action
                and checks == required_checks and all(node[k] == v for k, v in extra.items()),
                f"{cid}/{node_id}: 节点不可达、动作、绑定或原断言不符")
        previous = node_id
        ids.add(node_id)
    intents = (set(actions) - {"open_eligible_diagnosis_course"}) | set(finish) | set(entry.values())
    if hw:
        intents = homework.intents(actions) | set(finish)
        require({"pay","cancel_order","add_to_cart","send_message"} <= forbid, "作业禁止项缺失")
    if service:
        intents.update(SEARCH)
    for search in ("first_course", "map_course"):
        if search in intents:
            intents.remove(search)
            intents.update(["course_card", "leave_detail"])
    if "map_course" in actions:
        intents.add("next_cards")
    if "short_all" in actions:
        intents.add("scroll_short")
    if payment:
        intents = checkout.intents(actions) | set(finish)
        require("external_payment" in forbid and
                ("pay" in forbid) == (cid not in checkout.PAYMENT) and
                ("cancel_order" in forbid) == (cid not in (*checkout.BRANCH,"h5-pending")),
                f"{cid}: 缴费边界错误")
    require(intents <= bindings.keys() and not intents & forbid, f"{cid}: 缺少端侧绑定或动作被禁止")
    selected = {k: bindings[k] for k in intents}
    writes = intents & (homework.WRITES | checkout.WRITES)
    for k in writes:
        selected[k] = replace(bindings[k], write=WriteGrant(cid+":"+k, 1, 1, True))
    required = {Capability.UI_TREE, *(b.action for b in selected.values())}
    if service:
        required.update({Capability.SCREENSHOT, Capability.DOM})
    if cid in COURSES or hw or payment:
        required.add(Capability.DOM)
        if "footer_service" in actions:
            required.add(Capability.SCREENSHOT)
    require(set(names(raw["requires"])) == required and
            allow == {PERMISSIONS[b.action] for b in selected.values()} | writes, f"{cid}: 权限或设备能力不符")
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
    validate_migration(root, manifest)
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
    require(flows.keys() == CASES.keys(), "用例清单与执行契约不一致")
    return flows
