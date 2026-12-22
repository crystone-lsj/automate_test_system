"""M6 iOS release gate for the new YAML runner.

The gate checks the release surface without starting a device session. Real
iPhone/iPad evidence remains a separate required release step because it needs
the signed IPA and a trusted USB device.
"""
import argparse
import subprocess
from pathlib import Path
import sys

import yaml


ROOT = Path(__file__).resolve().parents[1]
LAUNCHER_FILES = (
    ROOT / "运行学什么冒烟.command",
    ROOT / "安装学什么测试环境.command",
    ROOT / "teamcity-local-smoke/native_host.py",
)


def check(condition, message, failures):
    if condition:
        print(f"PASS {message}")
    else:
        print(f"FAIL {message}")
        failures.append(message)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--device", choices=("iPhone", "iPad"), help="执行一次设备库存检查")
    args = parser.parse_args()
    failures = []

    cases = ROOT / "学什么测试用例仓库"
    manifest = yaml.safe_load((cases / "suites.yaml").read_text(encoding="utf-8"))
    migration = yaml.safe_load((cases / "migration.yaml").read_text(encoding="utf-8"))
    ids = [case["id"] for suite in migration["suites"].values() for case in suite["cases"]]
    check(len(migration["suites"]) == 5 and len(ids) == len(set(ids)) == 35,
          "迁移台账包含 5 个套件和 35 条唯一用例", failures)
    check(set(migration["suites"]) == set(manifest["suites"]),
          "migration.yaml 与 suites.yaml 套件集合一致", failures)
    check(all((cases / "flows" / suite / f"{case['id']}.yaml").is_file()
              for suite, info in migration["suites"].items() for case in info["cases"]),
          "35 条用例均有 YAML 目标文件", failures)

    for path in LAUNCHER_FILES:
        text = path.read_text(encoding="utf-8")
        check("appium" not in text.lower() and "suites.mjs" not in text,
              f"{path.relative_to(ROOT)} 不依赖 Appium 或旧 JS 注册表", failures)
    launcher_text = (ROOT / "运行学什么冒烟.command").read_text(encoding="utf-8")
    check("-m runner" in launcher_text,
          "本机启动器调用唯一 Python Runner", failures)
    check("IOS_SMOKE_EXPECTED_BYTES" in launcher_text and "stat -f '%z'" in launcher_text,
          "本机启动器复核 TeamCity IPA 产物大小", failures)
    check("runner-venv" in (ROOT / "安装学什么测试环境.command").read_text(encoding="utf-8"),
          "安装器创建 Python 运行环境", failures)
    check("report.html" in (ROOT / "reporting/events.py").read_text(encoding="utf-8")
          and "junit.xml" in (ROOT / "reporting/events.py").read_text(encoding="utf-8"),
          "新事件报告生成 HTML 和 JUnit", failures)

    for script in (ROOT / "运行学什么冒烟.command", ROOT / "安装学什么测试环境.command"):
        result = subprocess.run(["zsh", "-n", str(script)], capture_output=True, text=True)
        check(result.returncode == 0, f"{script.name} shell 语法通过", failures)

    if args.device:
        result = subprocess.run([
            sys.executable, "-m", "platforms.ios", "inventory", "--device", args.device,
        ], cwd=ROOT, capture_output=True, text=True)
        check(result.returncode == 0, f"{args.device} USB 设备可用", failures)
    else:
        print("BLOCKED 真机库存检查未执行，请用 --device iPhone 或 --device iPad 验收")

    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
