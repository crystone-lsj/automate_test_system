"""Single read-only catalog for the intake terminal and coverage compiler."""
import json
from pathlib import Path
import sys

from .schema import names, read, require


def catalog(root):
    manifest = read(root / "suites.yaml")["suites"]
    ledger = read(root / "migration.yaml")["suites"]
    result = []
    for suite in names(list(ledger)):
        cases = ledger[suite]["cases"]
        registered = manifest.get(suite, [])
        require(set(registered) <= set(names([c["id"] for c in cases])), f"{suite}: 台账缺少已注册用例")
        plan = root / "requirements" / suite / "test-plan.md"
        title = next((s.lstrip("# ").strip() for s in plan.read_text().splitlines()
                      if s.startswith("# ")), suite) if plan.exists() else suite
        result.append(dict(id=suite, title=title, cases=[
            dict(id=c["id"], title=c["expect"], published=c["id"] in registered) for c in cases]))
    require(manifest.keys() <= ledger.keys(), "台账缺少套件")
    return result


if __name__ == "__main__":
    print(json.dumps(catalog(Path(sys.argv[1])), ensure_ascii=False))
