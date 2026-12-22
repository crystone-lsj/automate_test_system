"""Load local test credentials for the current run.

The runner keeps them in memory and only injects them into model context while
the app's own login form is visible. Reports, traces and ordinary history do
not receive the values.
"""
import json
import os
import re
from pathlib import Path


def load(root: Path, alias: str | None = None) -> tuple[str | None, str | None]:
    phone = os.environ.get("IOS_SMOKE_LOGIN_PHONE")
    password = os.environ.get("IOS_SMOKE_LOGIN_PASSWORD")
    if phone and password:
        return phone, password

    alias = alias or os.environ.get("IOS_SMOKE_ACCOUNT", "parentPaymentTest")
    path = root / "cases" / "test-accounts.local.mjs"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None, None
    match = re.search(rf"export\s+const\s+{re.escape(alias)}\s*=\s*(\{{.*?\}})\s*;", text, re.S)
    if not match:
        return None, None
    try:
        data = json.loads(match.group(1))
    except json.JSONDecodeError:
        return None, None
    phone, password = data.get("phone"), data.get("password")
    return (phone, password) if isinstance(phone, str) and isinstance(password, str) else (None, None)
