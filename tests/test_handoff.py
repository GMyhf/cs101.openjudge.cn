"""交接闸门自己的判据：哪些改动可以不跑全套，以及并行之后有没有漏跑、漏报。"""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import handoff  # noqa: E402


class RecordsOnlyTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        patcher = mock.patch.object(handoff, "ROOT", self.root)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.run_git("init", "-q")
        for name in ("CHANGELOG.md", "collab/PLAN.md", "collab/input-domains.json",
                     "judge.py", "docs/手册.md"):
            self.write(name, f"{name} 的原始内容\n" * 5)
        self.commit()

    def run_git(self, *args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                        "-c", "commit.gpgsign=false", *args],
                       cwd=self.root, check=True, capture_output=True)

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def commit(self):
        self.run_git("add", "-A")
        self.run_git("commit", "-q", "-m", "x")

    def test_changelog_and_collab_markdown_count_as_records(self):
        self.write("CHANGELOG.md", "新\n")
        self.write("collab/新记录.md", "新\n")
        self.assertTrue(handoff.records_only("HEAD"))
        self.commit()
        self.assertTrue(handoff.records_only("HEAD~1"))

    def test_anything_else_needs_the_full_gate(self):
        for name in ("judge.py", "collab/input-domains.json", "docs/手册.md",
                     "collab/sub/x.md", "sub/CHANGELOG.md", "新文件.py"):
            with self.subTest(name):
                # 内容每轮不同：记录必须真的有改动，才证明是另一个文件拦下来的。
                self.write("CHANGELOG.md", f"为 {name} 改的\n")
                self.write(name, "新\n")
                self.assertFalse(handoff.records_only("HEAD"), "未提交")
                self.commit()
                self.assertFalse(handoff.records_only("HEAD~1"), "已提交")

    def test_renaming_code_into_a_record_needs_the_full_gate(self):
        self.run_git("mv", "judge.py", "collab/judge.md")
        self.commit()
        self.assertFalse(handoff.records_only("HEAD~1"))

    def test_no_change_or_unknown_ref_needs_the_full_gate(self):
        self.assertFalse(handoff.records_only("HEAD"))
        self.write("CHANGELOG.md", "新\n")
        self.assertFalse(handoff.records_only("没有这个引用"))


class VerifyTests(unittest.TestCase):
    def test_every_test_file_and_every_check_is_a_step(self):
        steps = handoff.verify_steps()
        names = {step[-1] for step in steps if "unittest" in step}
        self.assertEqual(names, {path.name for path in (ROOT / "tests").glob("test_*.py")})
        flat = [" ".join(step) for step in steps]
        self.assertIn("python3 tools/full_sweep.py", flat)
        self.assertIn("python3 tools/check_pending_rework.py", flat)
        self.assertTrue(any("py_compile" in step and "judge.py" in step for step in steps))

    def verify(self, *steps):
        with mock.patch.object(handoff, "verify_steps", return_value=list(steps)):
            return handoff.run_verify(2)

    def test_one_failing_step_fails_the_gate_and_shows_its_output(self):
        good = [sys.executable, "-c", "pass"]
        bad = [sys.executable, "-c", "import sys; print('坏在这里'); sys.exit(3)"]
        self.assertTrue(self.verify(good, good)[0])
        for steps in ((bad, good), (good, bad)):
            ok, output = self.verify(*steps)
            self.assertFalse(ok)
            self.assertIn("坏在这里", output)
            self.assertGreater(output.index("坏在这里"), output.rindex("✅"), "失败要排在最后")
            self.assertIn("1 步未通过", output)

    def test_a_test_file_that_runs_nothing_fails_the_gate(self):
        silent = [sys.executable, "-c", "print('Ran 0 tests in 0.000s')", "unittest"]
        self.assertFalse(self.verify(silent)[0])
        real = [sys.executable, "-c", "print('Ran 7 tests in 1s\\n\\nOK (skipped=2)')", "unittest"]
        ok, output = self.verify(real)
        self.assertTrue(ok)
        self.assertIn("共 7 条用例，跳过 2 条", output)


if __name__ == "__main__":
    unittest.main()
