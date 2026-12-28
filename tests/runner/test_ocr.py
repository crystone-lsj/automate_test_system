"""Offline OCR, installation and replay checks. No device, package install or service."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from device.tapwright_env import ocr_health, tapwright_python
from device.tapwright_mcp import TapwrightConfig, TapwrightError
from runner.engine import TestRun
from runner.exploration_builder import _stable_target
from runner.model import RunCancelled, RunState, TestCase
from runner.observation import target_arguments
from runner.ocr import VisualReader, needs_ocr
from runner.orchestrator import OrchestratorService
from runner.paths import PathStore


ROOT = Path(__file__).resolve().parents[2]
HEADER = 'Screen 414x896 pt @2x · 1 element\ne1 header "全部课程"'
EMPTY = 'Screen 414x896 pt @2x · 0 elements'
TARGET = '面授多作业_配置【1123-1】'
DONE = {'text': 'e1 header "已提交"'}
IMAGE = {"type": "image", "data": "/9j/"}


class OfflineTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="ocr test ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def executable(self, name, body):
        file = self.root / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(body)
        file.chmod(0o755)
        return file


class EnvironmentTests(OfflineTests):
    def test_uses_entrypoint_python_not_runner_or_symlink_destination(self):
        python = self.root / "python3.12"
        python.symlink_to(sys.executable)
        entry = self.executable("tapwright", "#!" + str(python))
        self.assertEqual(tapwright_python(entry), python)
        entry.write_text("#!/bin/sh\n'''exec' \"" + str(python) + "\" \"$0\" \"$@\"\n")
        self.assertEqual(tapwright_python(entry), python)
        entry.write_text("#!/bin/sh\nexit 0\n")
        self.assertIsNone(tapwright_python(entry))

    def test_ocr_missing_or_damaged_is_nonblocking(self):
        python = self.executable("python", "#!/bin/sh\necho '[true,false]'")
        entry = self.executable("bin/tapwright", "#!" + str(python))
        for name in (".tapwright-accounts.local.json", ".ios-smoke-tools/recovery.local.json",
                     ".ios-smoke.local.zsh", "flows/case.json"):
            file = self.root / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("{}")
        service = OrchestratorService(self.root, reports_root=self.root, case_root=self.root / "flows")
        with patch.dict(os.environ, TAPWRIGHT_BIN="bin/tapwright",
                        TAPWRIGHT_ACCOUNTS_FILE=".tapwright-accounts.local.json"):
            self.assertEqual(TapwrightConfig.from_environment(self.root, "test").executable, entry)
            for installed in (True, False):
                if not installed:
                    python.write_text("#!/bin/sh\necho '[false,false]'")
                result = service.health_check(run_doctor=False)
                self.assertTrue(result["ready"])
                self.assertEqual(result["checks"]["ocr_installed"], installed)
                self.assertFalse(result["checks"]["ocr_available"])
                self.assertIn("OCR", result["warnings"][0])
            entry.unlink()
            self.assertFalse(service.health_check(run_doctor=False)["ready"])

    def test_probe_success_and_timeout(self):
        python = self.executable("python", "#!/bin/sh\necho '[true,true]'")
        entry = self.executable("tapwright", "#!" + str(python))
        self.assertEqual(ocr_health(entry), dict(ocr_engine="RapidOCR", ocr_installed=True, ocr_available=True))
        with patch("device.tapwright_env.subprocess.run", side_effect=subprocess.TimeoutExpired("probe", 15)):
            self.assertFalse(ocr_health(entry)["ocr_available"])

    @unittest.skipUnless(shutil.which("zsh"), "macOS installer uses zsh")
    def test_installer_new_and_existing_environment_and_failures(self):
        command = "安装学什么测试环境.command"
        for name in (command, "本地环境.zsh", "device/tapwright_env.py"):
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / name, self.root / name)
        # Only the mock Python below handles pip, venv and runner health.
        fake = self.executable("creator", """#!/bin/sh
echo "$*" >> "$PWD/calls"
case "$2" in
  venv) mkdir -p "$3/bin"; cp "$0" "$3/bin/python" ;;
  device.tapwright_env) exec "$REAL_PYTHON" "$@" ;;
  pip)
    if [ "$4" = 'tapwright[ocr]==2.2.0' ] && [ "$FAIL_OCR" = 1 ]; then exit 1; fi
    printf '#!%s\\n' "$0" > "$TAPWRIGHT_BIN"
    chmod +x "$TAPWRIGHT_BIN" ;;
  runner) exit "$HEALTH" ;;
esac
""")
        env = dict(PATH=os.environ["PATH"], PYTHON_BIN=str(fake), REAL_PYTHON=sys.executable,
                   FAIL_OCR="1", HEALTH="0")
        def run():
            return subprocess.run(["zsh", str(self.root / command)], env=env, capture_output=True,
                                  text=True, timeout=6, cwd=self.root.parent)
        first = run()
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertIn("警告", first.stderr)
        env.update(FAIL_OCR="0", HEALTH="1")
        second = run()
        self.assertNotEqual(second.returncode, 0)
        self.assertIn("基础测试环境", second.stderr)
        commands = (self.root / "calls").read_text()
        self.assertEqual(commands.count("-m pip install tapwright[ocr]==2.2.0"), 2)
        self.assertEqual(commands.count("-m pip install tapwright==2.2.0"), 1)
        self.assertEqual(commands.count("-m venv"), 1)


class AutomaticOcrTests(OfflineTests):
    def setUp(self):
        super().setUp()
        self.state = RunState("run", "id", "title", current_step="read")
        self.reader = VisualReader(self.root, self.state, Mock())

    def test_trigger_rules(self):
        for page, expected, needed in [
            ({"text": HEADER}, ["全部课程"], False),
            ({"text": HEADER}, [], True),
            ({"text": HEADER + '\ne2 button "其他"'}, [TARGET], True),
            ({"text": HEADER + '\ne2 activityindicator "等待"'}, [TARGET], False),
            ({"text": "加载中"}, [TARGET], False),
            ({"text": EMPTY}, [], True),
            ({"content": [IMAGE]}, [TARGET], True),
            ({"text": 'o1 "已识别"'}, [TARGET], False),
        ]:
            with self.subTest(page=page):
                self.assertEqual(needs_ocr(page, expected, "normalized"), needed)

    def test_explicit_false_and_native_match_do_not_request_ocr(self):
        look = Mock(return_value={"text": HEADER})
        self.reader.read(look, {"ocr": False}, [TARGET])
        self.reader.read(look, {}, ["全部课程"])
        self.assertEqual([c.args[0] for c in look.call_args_list], [{"ocr": False}, {}])

    def test_business_content_is_not_an_engine_error(self):
        page = {"text": 'e1 header "OCR error"'}
        look = Mock(return_value=page)
        self.assertEqual(self.reader.read(look, {}, ["OCR error"]), page)
        self.assertFalse(self.reader.disabled)
        look.assert_called_once()

    def test_implicit_and_explicit_failures_only_retry_plain_look(self):
        failures = [({}, TapwrightError("OCR isn't installed")),
                    ({}, {"text": HEADER + "\nNote: no OCR reading, so this look is the elements alone."}),
                    ({"ocr": True}, {"text": "Note: no text read from the picture: reading it here failed (ValueError)."}),
                    ({"ocr": True}, {"text": ""}), ({"ocr": True}, RuntimeError("private payload"))]
        for args, failed in failures:
            with self.subTest(args=args, failed=failed):
                reader = VisualReader(self.root, self.state, Mock())
                look = Mock(side_effect=[failed, DONE, DONE])
                self.assertEqual(reader.read(look, args), DONE)
                self.assertEqual(reader.read(look, {"ocr": True}), DONE)
                self.assertNotIn("private payload", str(self.state.origin))
                self.assertEqual([c.args[0] for c in look.call_args_list[1:]],
                                 [{"ocr": False, "screenshot": True}] * 2)

    def test_cancellation_and_native_failure_are_not_swallowed(self):
        for args, error in [({"ocr": True}, RunCancelled()), ({}, TapwrightError("not connected"))]:
            look = Mock(side_effect=error)
            with self.assertRaises(type(error)):
                self.reader.read(look, args)
            look.assert_called_once()
            self.assertFalse(self.reader.disabled)

    def test_exact_ocr_uses_unique_current_ref_and_recovers_business_label(self):
        args = {"target": {"label": "提交"}}
        page = 'o1 "练习" @12,30 120x25\no7 "提交" @120,380 80x22'
        resolved = target_arguments(args, page, "exact")
        self.assertEqual(resolved, {"target": {"ref": "o7"}})
        self.assertEqual(_stable_target(resolved, page, []), {"target": {"text": "提交"}})
        with self.assertRaisesRegex(AssertionError, "ambiguous"):
            target_arguments(args, page + '\no9 "提交"', "exact")

    def test_failure_after_submit_does_not_repeat_tap(self):
        case = TestCase.from_mapping(dict(id="submit", app="demo", steps=[
            dict(id="send", tool="tap", args={"target": {"text": "提交"}}, expect_text=["已提交"]),
        ], final_expect_text=["已提交"]))
        phone = Mock()
        phone.call.side_effect = [{"text": "Tapped"}, {"text": HEADER},
                                  TapwrightError("OCR failed"), DONE, DONE]
        run = TestRun(case, self.root, self.root, phone)
        self.assertEqual(run.run(manage_daemon=False).result, "PASS")
        self.assertEqual([c.args[0] for c in phone.call.call_args_list], ["tap"] + ["look"] * 4)
        self.assertEqual(run.state.origin["ocr_fallback"]["category"], "error")

    def test_scroll_and_replay_resolve_different_ocr_references(self):
        class Phone:
            def __init__(self, number):
                self.number = number
                self.swipes = 0
                self.clicked = None

            def start(self, **kwargs):
                pass

            def stop(self):
                pass

            def call(self, tool, args):
                if tool == "swipe":
                    self.swipes += 1
                    return {"text": "Swiped"}
                if tool == "tap":
                    self.clicked = args
                    return {"text": "Tapped"}
                if self.clicked:
                    return DONE
                if not self.swipes:
                    return {"text": HEADER + '\ne2 button "其他课程"'}
                if not args.get("ocr"):
                    return {"text": EMPTY}
                return {"text": EMPTY + f'\no{self.number} "{TARGET}" @12,200 260x25'}

        case = TestCase.from_mapping(dict(id="auto", title="课程", app="demo", steps=[
            dict(id="list", tool="look"),
            dict(id="find", tool="swipe", args={"direction": "left"}, max_scrolls=1),
            dict(id="check", tool="look", expect_text=[TARGET]),
            dict(id="open", tool="tap", args={"target": {"text": TARGET}}, expect_text=["已提交"]),
        ], final_expect_text=["已提交"]))
        phone = Phone(3)
        run = TestRun(case, self.root, self.root, phone)
        with patch.object(run, "_pause"):
            self.assertEqual(run.run(manage_daemon=False).result, "PASS")
        self.assertEqual(phone.clicked, {"target": {"ref": "o3"}})
        store = PathStore(self.root)
        artifact = store.save_candidate(run_dir=run.run_dir, case=case, run_state=run.state.as_dict())
        self.assertEqual(artifact["actions"][-1]["arguments"], {"target": {"text": TARGET}})
        fresh = Phone(8)
        result = store.replay(artifact["path_id"], project_root=self.root, client_factory=lambda _: fresh)
        self.assertEqual(result["result"], "PASS", result["error"])
        self.assertEqual(fresh.swipes, 1)
        self.assertEqual(fresh.clicked, {"target": {"ref": "o8"}})
