import subprocess
import tempfile
import unittest
from pathlib import Path

from knowledge.change_reader import GitChangeReader


def run_git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout


class GitChangeReaderTests(unittest.TestCase):
    def make_repo(self) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        repo = Path(tmp.name)
        run_git(repo, "init", "-b", "main")
        run_git(repo, "config", "user.name", "Test User")
        run_git(repo, "config", "user.email", "test@example.com")
        (repo / "app.py").write_text("print('base')\n", encoding="utf-8")
        (repo / "README.md").write_text("base\n", encoding="utf-8")
        run_git(repo, "add", ".")
        run_git(repo, "commit", "-m", "base commit")
        run_git(repo, "switch", "-c", "feature/checkout")
        (repo / "app.py").write_text("print('changed')\n", encoding="utf-8")
        (repo / "new.ts").write_text("export const checkout = true\n", encoding="utf-8")
        (repo / "notes.txt").write_text("not source\n", encoding="utf-8")
        (repo / "build").mkdir()
        (repo / "build" / "manifest.json").write_text('{"generated": true}\n', encoding="utf-8")
        run_git(repo, "add", ".")
        run_git(repo, "commit", "-m", "implement checkout")
        return repo

    def test_reads_commits_changed_files_and_source_content(self):
        repo = self.make_repo()
        result = GitChangeReader(repo).read(base="main")

        self.assertEqual(result.base_ref, "main")
        self.assertEqual(result.head_ref, "feature/checkout")
        self.assertEqual(len(result.commits), 1)
        files = {item.path: item for item in result.changed_files}
        self.assertIn("app.py", files)
        self.assertEqual(files["app.py"].content, "print('changed')\n")
        self.assertTrue(files["app.py"].is_source_candidate)
        self.assertTrue(files["new.ts"].is_source_candidate)
        self.assertIsNone(files["notes.txt"].content)
        self.assertEqual(files["notes.txt"].skip_reason, "not_source_extension")
        self.assertNotIn("build/manifest.json", files)
        self.assertEqual(result.ignored_generated_files, 1)

    def test_resolves_main_when_no_base_is_given(self):
        repo = self.make_repo()
        result = GitChangeReader(repo).read()
        self.assertEqual(result.base_ref, "main")

    def test_respects_file_size_limit(self):
        repo = self.make_repo()
        result = GitChangeReader(repo, max_file_bytes=5).read(base="main")
        app = next(item for item in result.changed_files if item.path == "app.py")
        self.assertIsNone(app.content)
        self.assertEqual(app.skip_reason, "file_size_limit")
        self.assertTrue(app.content_truncated)

    def test_accepts_a_subdirectory_inside_a_monorepo(self):
        repo = self.make_repo()
        nested = repo / "apps" / "sample"
        nested.mkdir(parents=True)
        (nested / "feature.swift").write_text("let feature = true\n", encoding="utf-8")
        (repo / "other.py").write_text("print('other')\n", encoding="utf-8")
        run_git(repo, "add", ".")
        run_git(repo, "commit", "-m", "add monorepo files")
        result = GitChangeReader(nested).read(base="main")
        feature = next(item for item in result.changed_files if item.path == "apps/sample/feature.swift")
        self.assertEqual(feature.content, "let feature = true\n")
        self.assertEqual(len(result.changed_files), 1)
        self.assertEqual(result.scope, "apps/sample")
        self.assertEqual(Path(result.repository), repo.resolve())


if __name__ == "__main__":
    unittest.main()
