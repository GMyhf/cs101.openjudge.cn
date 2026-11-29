"""逐题计时工具必须真正经过判题器，报告不带隐藏测试内容。"""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import judge
from tools.audit_problem_timing import audit_problem


class TimingAuditTests(unittest.TestCase):
    def test_correct_and_wrong_references_have_different_readiness(self):
        fixture = Path(__file__).parent / "fixtures" / "mirror"
        with tempfile.TemporaryDirectory() as temp, mock.patch.object(judge, "MIRROR", fixture), \
             mock.patch.object(judge, "LIMITS_CACHE", {"__missing__": True}):
            source = Path(temp) / "reference.py"
            source.write_text("print(sum(map(int, input().split())))\n")
            good = audit_problem("t001", "SUM2", [("Python", source)])
            self.assertTrue(good["ready"])
            entry = good["references"][0]
            self.assertEqual(entry["language"], "python")
            self.assertEqual(len(entry["timing_audit"]["cases"]), 2)
            self.assertEqual(entry["limits"]["total_s"], 8)
            source.write_text("print(0)\n")
            bad = audit_problem("t001", "SUM2", [("python", source)])
            self.assertFalse(bad["ready"])
            self.assertEqual(bad["references"][0]["verdict"]["status"], "Wrong Answer")
            self.assertNotEqual(entry["source_sha256"], bad["references"][0]["source_sha256"])
            self.assertNotIn("actual_output", bad["references"][0]["verdict"])

    def test_accepted_reference_without_timing_margin_needs_review(self):
        fixture = Path(__file__).parent / "fixtures" / "mirror"
        with tempfile.TemporaryDirectory() as temp, mock.patch.object(judge, "MIRROR", fixture), \
             mock.patch.object(judge, "LIMITS_CACHE", {"__missing__": True}):
            source = Path(temp) / "reference.py"
            source.write_text("print(3)\n")
            result = {"status": "Accepted", "time_ms": 3900,
                      "timing_audit": {"status": "insufficient_margin", "max_case": {"ratio": 0.98}}}
            with mock.patch.object(judge, "judge", return_value=result):
                report = audit_problem("t001", "SUM2", [("python", source)])
            self.assertFalse(report["ready"])
