"""Trusted iOS navigation roles: a case cannot rename a purchase button to a safe intent."""
from .host import APP


def tap(page, role):
    return {(page, role, "tap", None, None)}


def back(page, role, parent):
    return {(page, role, "back", parent, None)}


POLICY = APP, {
    "open_profile": tap("home", "tab:我的"),
    "select_home": tap("mine", "tab:选课"),
    "open_all_orders": tap("mine", "orders:all"),
    "leave_orders": back("orders", "返回", "mine") | back("orders", "上一页", "mine"),
    "open_art_subject_from_home": tap("home", "subject:美育"),
    "course_card": tap("list", "web:candidate_{index}"),
    "next_cards": {("list", "web:scroll", "scroll", None, "down")},
    "mode_online": tap("list", "mode:在线网课"),
    "mode_offline": tap("list", "mode:线下面授"),
    "request_diagnosis": tap("detail", "web:diagnose"),
    "enter_customer_service": tap("detail", "web:dialog_service"),
    "back_to_original_class": back("service", "visual:back", "detail"),
    "leave_detail": back("detail", "web:back", "list"),
    "leave_list": back("list", "web:back", "home"),
}
