from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from reporting.events import Events


class ReportingTest(unittest.TestCase):
    def test_summary_writes_html_and_junit_without_private_fields(self):
        with TemporaryDirectory() as folder:
            events = Events(Path(folder) / "run", "run-1", "ios", "iPhone", "42")
            events("run", app="com.student.learnwhat")
            events("result", case="science-service", status="PASS",
                   password="should-not-be-exported", screenshot="private.png")
            self.assertEqual(events.summarize(), 0)
            self.assertTrue(events.html_path.is_file())
            self.assertTrue(events.junit_path.is_file())
            html = events.html_path.read_text(encoding="utf-8")
            junit = events.junit_path.read_text(encoding="utf-8")
            self.assertIn("science-service", html)
            self.assertIn("science-service", junit)
            self.assertNotIn("should-not-be-exported", html)
            self.assertNotIn("private.png", html)

    def test_blocked_summary_is_an_error_in_junit(self):
        with TemporaryDirectory() as folder:
            events = Events(Path(folder) / "run", "run-2", "ios", "iPad", "43")
            events("blocked", case="science-service", reason="设备离线")
            events("result", case="science-service", status="BLOCKED", reason="设备离线")
            self.assertEqual(events.summarize(), 2)
            junit = events.junit_path.read_text(encoding="utf-8")
            self.assertIn('errors="1"', junit)
            self.assertIn("设备离线", junit)

    def test_html_contains_release_metadata_and_handoff_summary(self):
        with TemporaryDirectory() as folder:
            events = Events(Path(folder) / "run", "run-3", "ios", "iPhone", "44")
            events("start", case="science-service", page="home", revision="case-r1")
            events("takeover", case="science-service", owner="agent", error="timeout")
            events("verification", case="science-service", page="service",
                   sources=["vision", "native"])
            events("resume", case="science-service", owner="script", page="service")
            events("result", case="science-service", status="PASS", page="detail")
            self.assertEqual(events.summarize(), 0)
            html = events.html_path.read_text(encoding="utf-8")
            self.assertIn("Tapwright 2.2.0 + WDA", html)
            self.assertIn("Agent → 脚本", html)
            self.assertIn("vision, native", html)
            self.assertIn("home", html)
            self.assertIn("detail", html)


if __name__ == "__main__":
    unittest.main()
