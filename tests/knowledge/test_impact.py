"""Exercise local Git snapshots, without Feishu, a device, or a checkout of the analyzed ref."""
import contextlib
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from knowledge.candidate_cases import content_digest
from knowledge.change_reader import GitChangeReader, main as changes
from knowledge.context_builder import build_context, main as context
from knowledge.impact import analyze
from knowledge.prepare import main as prepare
from knowledge.prd_reader import PrdDocument


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                          check=True).stdout.strip()


def commit(repo, files):
    for name, text in files.items():
        file = repo / name
        file.parent.mkdir(parents=True, exist_ok=True)
        if text is None:
            file.unlink()
        else:
            file.write_text(text, encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "snapshot")
    return git(repo, "rev-parse", "HEAD")


def create(root, files):
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.name", "Test")
    git(root, "config", "user.email", "test@example.com")
    commit(root, files)
    git(root, "switch", "-qc", "feature")
    return root


class ImpactTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def inspect(self, repo, **options):
        reader = GitChangeReader(repo)
        result = reader.read(base="main", head="feature").to_dict()
        return result, analyze(result, reader, **options)

    def test_swift_complete_source_reverse_consumers_and_scope(self):
        path = "app/视频/VideoPlayer.swift"
        original = """class VideoPlayer {
  func changeSpeed() { player.playbackRate = 2 }
  func lockScreen() { lockButton.toggle() }
  func seekTo() { sliderValueChanged() }
  // fullScreenButton is not implemented
  func submitHomework() { store.submit() }
}
"""
        repo = create(self.root / "ios", {
            path: original, "app/Store.swift": "class Store {}",
            "app/LessonViewController.swift": "class LessonViewController { let player = VideoPlayer() }",
            "app/OtherPage.swift": "let player = VideoPlayer()",
            "app/More.swift": "let lesson = LessonViewController()",
            "app/Ignore.swift": '// VideoPlayer()\nlet s = "VideoPlayer()"',
            "app/Pods/Third.swift": "let third = VideoPlayer()",
            "other/Ignore.swift": "let foreign = VideoPlayer()",
        })
        updated = original.replace("store.submit()", "takePhoto(); Store().submit()")
        head = commit(repo, {path: updated, "other/Ignore.swift": "let external = VideoPlayer()"})
        git(repo, "switch", "main")
        (repo / path).write_text("uncommitted()")
        result, report = self.inspect(repo / "app")
        self.assertEqual(result["head_commit"], head)
        self.assertEqual(result["changed_files"][0]["content"], updated)
        self.assertEqual((repo / path).read_text(), "uncommitted()")
        self.assertEqual(git(repo, "branch", "--show-current"), "main")
        entries = {e["path"]: e for e in report["affected_files"]}
        self.assertEqual(entries[path]["changed_methods"][0]["symbol"], "submitHomework")
        self.assertEqual(entries["app/More.swift"]["distance"], 2)
        self.assertEqual(entries["app/LessonViewController.swift"]["kind"], "page")
        self.assertEqual(entries["app/Store.swift"]["role"], "dependency")
        self.assertEqual(report["sources"]["app/Store.swift"], "class Store {}")
        self.assertFalse(any(p.endswith(("Ignore.swift", "Third.swift")) for p in entries))
        features = {e["name"]: e for e in report["features"] if e["path"] == path}
        for name in ("倍速播放", "锁定与解锁", "进度条拖动"):
            self.assertEqual(features[name]["state"], "existing")
        self.assertNotIn("全屏切换", features)
        self.assertEqual(features["拍照与相机"]["state"], "introduced")
        self.assertEqual(report["shared_components"][0]["consumer_count"], 2)
        self.assertTrue(any(r.get("name") == "倍速播放" and r["line"] == 2 for r in report["risks"]))

    def test_objc_bridge_and_vue_callers_using_pinned_secondary_ref(self):
        repo = create(self.root / "ios", {"PlayerVC.m": '#import "Panel.h"\n@implementation PlayerVC\n@end',
                                         "Panel.h": "@interface Panel : UIView\n@end",
                                         "Panel.m": '#import "Panel.h"\n@implementation Panel\n@end'})
        commit(repo, {"PlayerVC.m": '''#import "Panel.h"
@implementation PlayerVC
- (void)openPlayer {
    [Panel show];
    [self dispatchH5GlobalEvent:@"afterClassPhotoAction"];
    [button addTarget:self action:@selector(toggleOverlay:) forControlEvents:tap];
}
@end'''})
        h5 = create(self.root / "web", {"app/src/helpers/video.ts": "export function openVideo() {}"})
        h5_head = commit(h5, {
            "app/src/helpers/video.ts": 'const EVENT_NAME = "afterClassPhotoAction";\nexport function openVideo() {}',
            "app/src/pages/Lesson.vue": """<button @click="showHelp">帮助</button>
import { openVideo } from "@/helpers/video";
openVideo()
""",
            "app/src/pages/Unrelated.vue": "const url = 'notAnEvent'",
        })
        git(h5, "switch", "main")
        _, report = self.inspect(repo, h5_repo=h5 / "app", h5_head="feature")
        self.assertEqual(report["snapshots"]["h5"]["head_commit"], h5_head)
        edges = report["relationships"]
        self.assertTrue(any(e["symbol"] == "Panel.show" and e["target"] == "Panel.m" for e in edges))
        self.assertTrue(any(e["kind"] == "bridge_candidate" and e["line"] == 5
                            and e["target_line"] == 1 for e in edges))
        self.assertTrue(any(e["kind"] == "call" and e["symbol"] == "openVideo" for e in edges))
        self.assertIn("h5:app/src/pages/Lesson.vue", report["sources"])
        self.assertNotIn("h5:app/src/pages/Unrelated.vue", report["sources"])
        self.assertTrue({"toggleOverlay", "showHelp"} <= {x["symbol"] for x in report["features"]})

    def test_vue_component_and_cyclic_relative_imports(self):
        repo = create(self.root / "web", {
            "src/pages/index.vue": '<template><Player /></template>\nimport Player from "../components/Player"',
            "src/components/Player/index.vue": '<button @tap="oldTap"></button>',
            "src/helpers/usePlayer.ts": 'import Player from "../components/Player"',
            "src/unrelated.ts": 'import x from "../components/Player"',
        })
        commit(repo, {"src/components/Player/index.vue":
                      '<button @tap="newTap"></button>\nimport { seekTo } from "../../helpers/usePlayer"'})
        _, report = self.inspect(repo)
        self.assertEqual(len(report["affected_files"]), 3)
        self.assertIn("component_use", {e["kind"] for e in report["relationships"]})
        self.assertTrue(any(f["state"] == "removed" and f["symbol"] == "oldTap" for f in report["features"]))

    def test_delete_rename_and_symlink(self):
        original = "class PlayerVC {\n  func pause() { player.pause() }\n}\n"
        repo = create(self.root / "app", {"Old.swift": original, "Delete.swift": "func lockScreen() {}"})
        (repo / "external.swift").symlink_to(self.root / "secret")
        (self.root / "secret").write_text("private")
        commit(repo, {"Old.swift": None, "新名字.swift": original, "Delete.swift": None})
        result, report = self.inspect(repo)
        renamed = next(f for f in result["changed_files"] if f["path"] == "新名字.swift")
        self.assertEqual(renamed["old_path"], "Old.swift")
        self.assertEqual(renamed["additions"], 0)
        self.assertEqual(report["sources"]["Delete.swift"], "func lockScreen() {}")
        self.assertTrue(any(f["state"] == "removed" and f["snapshot"] == "merge_base"
                            for f in report["features"]))
        self.assertNotIn("external.swift", report["sources"])
        self.assertTrue(any(g["reason"] == "not_regular_blob" for g in report["gaps"]))

    def test_scope_limits_and_missing_source_are_explicit(self):
        repo = create(self.root / "app", {"A.swift": "class Player {}", "Screen.swift": "let video = Player()"})
        commit(repo, {"A.swift": "class Player { func seekTo() {} }"})
        with patch("knowledge.impact.MAX_OUTPUT_BYTES", 1):
            _, report = self.inspect(repo)
            self.assertIn("output_size_limit", {g["reason"] for g in report["gaps"]})
            self.assertEqual(report["sources"], {})
        with patch("knowledge.impact.MAX_BLOB_BYTES", 1):
            _, report = self.inspect(repo)
            self.assertTrue(report["gaps"])
            self.assertEqual(report["features"], [])
        with patch("knowledge.impact.MAX_RELATED", 0):
            _, report = self.inspect(repo)
            skipped = next(g for g in report["gaps"] if g["reason"] == "related_limit")
            self.assertEqual(skipped["paths"], ["Screen.swift"])
            self.assertFalse(skipped["paths_truncated"])

    def test_move_out_of_scope_treats_old_feature_as_removed(self):
        player = "class VideoPlayer { func seekTo() {} }"
        repo = create(self.root / "app", {"ios/Player.swift": player, "ios/Keep.swift": "class Screen {}"})
        commit(repo, {"ios/Player.swift": None, "sibling/Player.swift": player})
        result, report = self.inspect(repo / "ios")
        self.assertEqual(result["changed_files"][0]["status"], "D")
        self.assertEqual(report["features"][0]["state"], "removed")
        self.assertNotIn("sibling/Player.swift", report["sources"])

    def test_prepare_and_saved_impact_without_reopening_repo(self):
        repo = create(self.root / "web", {"Page.vue": "<button/>"})
        commit(repo, {"Page.vue": '<button @click="newAction">操作</button>'})
        doc = PrdDocument("a", "b", "视频", "url", ["视频"], content="需求")
        out = self.root / "out.json"
        args = ["--repo", str(repo), "--base", "main", "--output", str(out),
                "--impact-cache-dir", str(self.root / "cache")]
        with contextlib.redirect_stdout(io.StringIO()), patch("knowledge.prepare._discover_documents", return_value=[doc]):
            self.assertEqual(prepare(["--prd-title", "视频", *args]), 0)
            live = json.loads(out.read_text())["data"]
            self.assertEqual(live["impact_cache"]["status"], "miss")
            self.assertEqual(live["impact"]["features"][0]["symbol"], "newAction")
            self.assertEqual(live["impact_history"]["risks"][0]["name"], "交互事件 newAction")
            self.assertEqual(live["regression_plan"]["review"][0]["reason"], "event")
            self.assertNotIn("impact", live["git"])
            self.assertEqual(changes(["--impact", *args]), 0)
            self.assertEqual(json.loads(out.read_text())["data"]["impact_cache"]["status"], "hit")
            prd = self.root / "prd.json"
            prd.write_text('{"documents":[]}')
            merged = self.root / "merged.json"
            with patch("knowledge.change_reader.GitChangeReader._git", side_effect=AssertionError):
                self.assertEqual(context(["--git-json", str(out), "--prd-json", str(prd),
                                          "--output", str(merged)]), 0)
            offline = json.loads(merged.read_text())["data"]
            self.assertEqual(offline["impact_cache"]["status"], "offline")
            self.assertEqual(offline["impact"], live["impact"])
            self.assertEqual(offline["impact_history"], live["impact_history"])
            self.assertEqual(offline["regression_plan"], live["regression_plan"])

    def test_zero_diff_does_not_fabricate_scope(self):
        repo = create(self.root / "same", {"Page.vue": "hello"})
        _, report = self.inspect(repo)
        self.assertEqual(report["affected_files"], [])
        self.assertEqual(report["gaps"], [{"reason": "head_already_in_base"}])

    def test_removed_component_keeps_remaining_caller_and_ignores_its_old_dependencies(self):
        repo = create(self.root / "app", {
            "pages/Book.vue": 'import Card from "../components/Card.vue"',
            "components/Card.vue": 'import Other from "./Other.vue"',
            "components/Other.vue": '<div>old</div>',
        })
        commit(repo, {"components/Card.vue": None})
        _, report = self.inspect(repo)
        self.assertIn("pages/Book.vue", report["sources"])
        self.assertNotIn("components/Other.vue", report["sources"])
        self.assertIn("removed_target", {risk["reason"] for risk in report["risks"]})

    def test_shared_router_only_expands_edited_contracts(self):
        original = '''@implementation WebBridge
- (void)coupon {
    [self dispatchEvent:@"couponResult"];
}
- (void)photo {
    [self dispatchEvent:@"photoResult"];
}
@end'''
        repo = create(self.root / "app", {"WebBridge.m": original,
                                          "Coupon.ts": 'const event = "couponResult";',
                                          "Camera.ts": 'const event = "photoResult";'})
        commit(repo, {"WebBridge.m": original.replace('@"photoResult"', '@"photoResult" data:images')})
        _, report = self.inspect(repo)
        self.assertEqual([e["symbol"] for e in report["other_bridge_candidates"]], ["couponResult"])
        self.assertEqual(set(report["sources"]), {"Camera.ts"})

    def test_ambiguous_types_and_extensions_do_not_invent_callers(self):
        repo = create(self.root / "app", {"Screen.swift": "let player = VideoPlayer()",
                                          "a/Player.swift": "struct VideoPlayer {}",
                                          "b/Player.swift": "class VideoPlayer {}",
                                          "Utils.m": "@implementation NSObject (Utils)\n@end",
                                          "Business.m": "@interface Business : NSObject\n@end"})
        commit(repo, {"Screen.swift": 'let player = VideoPlayer()\nButton("字幕切换") {}',
                      "Business.m": "@interface Business : NSObject\n@property int value;\n@end"})
        _, report = self.inspect(repo)
        self.assertIn("ambiguous_type:VideoPlayer", {g["reason"] for g in report["gaps"]})
        self.assertFalse(report["relationships"])
        self.assertIn("字幕切换", {f["symbol"] for f in report["features"]})

    def test_legacy_json_never_reads_local_paths_or_assumes_old_features(self):
        with patch("knowledge.change_reader.GitChangeReader._git", side_effect=AssertionError):
            report = analyze({"repository": str(self.root), "changed_files": [
                {"path": "A.swift", "status": "M", "content": "let rate = player.playbackRate"}]})
        self.assertEqual(report["features"][0]["state"], "unknown")
        self.assertEqual(report["gaps"][0]["reason"], "embedded_sources_only")


class ImpactCacheTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cache = self.root / "cache"
        self.repo = create(self.root / "app", {
            "src/Player.swift": "class Player {}",
            "src/Use.swift": "let instance = Player() // SOURCE_BODY_ONLY",
            "src/Old.swift": "class Old { func lockScreen() {} }",
        })
        commit(self.repo, {"src/Player.swift": "class Player { func takePhoto() {} }",
                           "src/Old.swift": None})

    def read(self, *extra, repo=None, cache=None):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(changes(["--impact", "--repo", str(repo or self.repo),
                                      "--base", "main", "--head", "feature",
                                      "--impact-cache-dir", str(cache or self.cache), *extra]), 0)
        return json.loads(out.getvalue())["data"]

    def test_hit_skips_analysis_restores_related_and_deleted_sources_without_caching_bodies(self):
        first = self.read()
        file, = self.cache.glob("*.json")
        self.assertNotIn("SOURCE_BODY_ONLY", file.read_text())
        self.assertNotIn("sources", json.loads(file.read_text())["impact"])
        self.assertEqual(file.stat().st_mode & 0o077, 0)
        (self.repo / "src/Use.swift").write_text("uncommitted edit")
        with patch("knowledge.impact.analyze", side_effect=AssertionError):
            second = self.read()
        self.assertEqual(second["impact_cache"]["status"], "hit")
        self.assertEqual(second["impact"], first["impact"])
        self.assertIn("SOURCE_BODY_ONLY", second["impact"]["sources"]["src/Use.swift"])
        self.assertIn("lockScreen", second["impact"]["sources"]["src/Old.swift"])

    def test_scope_commit_options_and_analyzer_changes_invalidate(self):
        first = self.read()
        self.assertEqual(self.read(repo=self.repo / "src")["impact_cache"]["status"], "miss")
        self.assertEqual(self.read("--max-total-bytes", "1")["impact_cache"]["status"], "miss")
        with patch("knowledge.impact_cache._rules_version", return_value="new"):
            self.assertEqual(self.read()["impact_cache"]["status"], "miss")
        commit(self.repo, {"src/Player.swift": "class Player { func seekTo() {} }"})
        after = self.read()
        self.assertNotEqual(first["impact_cache"]["key"], after["impact_cache"]["key"])
        self.assertIn("进度条拖动", [f["name"] for f in after["impact"]["features"]])
        git(self.repo, "switch", "main")
        commit(self.repo, {"docs.md": "updated base"})
        self.assertEqual(self.read()["impact_cache"]["status"], "miss")

    def test_h5_head_pinned_and_refreshed(self):
        commit(self.repo, {"src/Player.swift": 'func show() { dispatchEvent("photoResult") }'})
        web = create(self.root / "web", {"sub/page.ts": 'const event = "photoResult";'})
        args = ["--h5-repo", str(web / "sub")]
        first = self.read(*args)
        old = first["impact"]["snapshots"]["h5"]["head_commit"]
        self.assertIn("h5:sub/page.ts", first["impact"]["sources"])
        commit(web, {"sub/page.ts": 'const event = "anotherEvent";'})
        self.assertEqual(self.read(*args)["impact_cache"]["status"], "miss")
        with patch("knowledge.impact._scan", side_effect=AssertionError):
            saved = self.read(*args, "--h5-head", old)
        self.assertEqual(saved["impact"], first["impact"])
        self.assertEqual(saved["impact_cache"]["status"], "hit")

    def test_bad_cache_recovers_disabled_refresh_and_write_failure(self):
        uncached = self.read("--no-impact-cache")
        self.assertEqual(uncached["impact_cache"]["status"], "disabled")
        self.assertFalse(self.cache.exists())
        self.read()
        file, = self.cache.glob("*.json")
        for invalid in ("{", "[]", file.read_text().replace("拍照与相机", "错误数据")):
            file.write_text(invalid)
            result = self.read()
            self.assertEqual(result["impact_cache"]["status"], "rebuilt")
            self.assertEqual(result["impact"], uncached["impact"])
        self.assertEqual(self.read("--impact-refresh")["impact_cache"]["status"], "refreshed")
        with patch("knowledge.impact_cache.os.replace", side_effect=PermissionError):
            result = self.read("--impact-refresh")
        self.assertEqual(result["impact_cache"]["status"], "unavailable")
        self.assertEqual(result["impact"], uncached["impact"])
        self.assertEqual(list(self.cache.iterdir()), [file])
        self.assertEqual(self.read()["impact_cache"]["status"], "hit")
        other = self.root / "other"
        other.write_text("preserve")
        file.unlink()
        file.symlink_to(other)
        self.assertEqual(self.read()["impact_cache"]["status"], "unavailable")
        self.assertEqual(other.read_text(), "preserve")
        self.assertTrue(file.is_symlink())

    def test_limits_and_empty_diff(self):
        self.assertEqual(self.read("--head", "main")["impact_cache"]["status"], "skipped")
        with patch("knowledge.impact_cache.MAX_ENTRY_BYTES", 1):
            self.assertEqual(self.read()["impact_cache"]["status"], "too_large")
        self.assertFalse(self.cache.exists())
        self.read()
        unrelated = self.cache / "my-file.json"
        unrelated.write_text("keep")
        with patch("knowledge.impact_cache.MAX_ENTRIES", 1):
            self.read("--max-file-bytes", "500")
        self.assertEqual(len(list(self.cache.glob("impact-v1-*.json"))), 1)
        self.assertEqual(unrelated.read_text(), "keep")

    def test_cached_source_never_reuses_history_or_regression_conclusions(self):
        flows = self.root / "flows" / "demo"
        flows.mkdir(parents=True)
        reports = self.root / "reports"
        def current():
            return build_context(prd_data={"documents": [{"title": "拍照"}]}, git_data=self.read(),
                                 app="demo", history_options=dict(flows=flows.parent, reports=reports))
        first = current()
        self.assertEqual(first.impact_history["summary"]["eligible_versions"], 0)
        case = dict(id="video", app="demo", title="视频拍照", final_expect_text=["相机"],
                    steps=[{"tool": "tap", "id": "a", "args": {"target": {"text": "视频"}}},
                           {"tool": "tap", "id": "b", "args": {"target": {"text": "去拍照"}}}])
        (flows / "video.json").write_text(json.dumps(case))
        second = current()
        self.assertEqual(second.impact_cache["status"], "hit")
        self.assertEqual(second.regression_plan["cases"][0]["history_status"], "partial")
        self.assertEqual(second.history["matches"][0]["status"], "formal_unverified")
        run = reports / "run_success"
        run.mkdir(parents=True)
        (run / "run.json").write_text(json.dumps(dict(run_id=run.name, case_id="video", suite="demo",
                                      source="formal", status="completed", result="PASS",
                                      case_revision=content_digest(case))))
        third = current()
        self.assertEqual(third.impact_cache["status"], "hit")
        self.assertEqual(third.history["matches"][0]["status"], "independent_pass")
        self.assertEqual(third.impact, first.impact)
