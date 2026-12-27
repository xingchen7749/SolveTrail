import os
import tempfile
import unittest
from pathlib import Path

from android_release import ROOT, git, plan, stamp


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(folder.name)
        git("init", "-q")
        git("config", "user.name", "Test")
        git("config", "user.email", "test@example.org")
        git("config", "commit.gpgsign", "false")
        git("config", "tag.gpgsign", "false")
        git("config", "core.autocrlf", "false")
        self.commit(ROOT / "pubspec.yaml", "version: 2026.12.27+3")
        git("tag", "-a", "android-2026.12.27", "-m", "SolveTrail Android 2026.12.27")
        self.gradle = ROOT / "android/app/build.gradle.kts"
        self.commit(self.gradle, '        versionCode = 4\n        versionName = "2026.12.27"')
        git("tag", "-a", "android-2026.12.27-2", "-m", "SolveTrail Android 2026.12.27 (4)")

    def commit(self, path, text, title="fixture"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        git("add", ".")
        git("commit", "-qm", title)

    def test_skip(self):
        for file in ("training/views.py", ".github/workflows/checks.yml",
                     "SolveTrail-Android/README.md", "SolveTrail-Android/android/README.md",
                     "SolveTrail-Android/android/app/src/test/Test.kt"):
            self.commit(Path(file), "example")
            self.assertIsNone(plan("2026.12.28"))

    def test_new_release(self):
        self.commit(ROOT / "android/app/src/main/Main.kt", "example", "修复返回键")
        self.commit(ROOT / "lib/main.dart", "example", "优化加载")
        self.commit(ROOT / "README.md", "example", "不应出现在更新说明")
        self.assertEqual(plan("2026.12.27")["tag"], "android-2026.12.27-3")
        result = plan("2027.1.2")
        self.assertEqual(result, dict(tag="android-2027.1.2", version="2027.1.2",
                                      code=5, notes="- 优化加载\n- 修复返回键"))
        stamp(result["version"], result["code"])
        self.assertEqual((ROOT / "pubspec.yaml").read_text(), "version: 2027.1.2+5")
        self.assertEqual(self.gradle.read_text(), '        versionCode = 5\n        versionName = "2027.1.2"')

    def test_retry_and_next(self):
        self.commit(ROOT / "pubspec.lock", "changed")
        git("tag", "-a", "android-2026.12.28", "-m", "SolveTrail Android 2026.12.28 (5)")
        retry = plan("2026.12.29")
        self.assertEqual((retry["tag"], retry["code"]), ("android-2026.12.28", 5))
        self.commit(ROOT / "assets/icon.png", "fixture")
        self.assertEqual(plan("2026.12.29")["code"], 6)

    def test_refuse_stale_commit_and_invalid_tag(self):
        git("checkout", "-q", "--detach", "android-2026.12.27")
        with self.assertRaises(ValueError):
            plan("2026.12.28")
        git("tag", "android-2026.12.28")
        with self.assertRaises(ValueError):
            plan("2026.12.28")


if __name__ == "__main__":
    unittest.main()
