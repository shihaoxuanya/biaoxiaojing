"""Synthetic recheck results only. No user documents or rendering tools required."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


PROJECT = Path(__file__).resolve().parents[1]
BASE = PROJECT / "dist/BidPrivacy-1.4.2" if os.getenv("BID_TEST_DIST") == "1" else PROJECT
sys.path[:0] = [str(BASE / "app"), str(BASE / "vendor")]
import check


class ResidualStatus(unittest.TestCase):
    def recheck(self, kept, *, residual=None, accepted=False):
        before, after = check.Context(), check.Context()
        before.add("文档属性", "作者", "Sample Writer", "clean")
        before.add("关联记录", "模板", "A", "review")
        before.add("关联记录", "模板", "B", "review")
        for value in kept:
            after.add("关联记录", "模板", value, "review")
        if residual:
            after.add("文档属性", "作者" if residual == "clean" else "另一位置", "Sample Writer", residual)

        def compare(work, ext, original, candidate, onpage, progress, images):
            onpage(1, 1)
            return []

        with tempfile.TemporaryDirectory(prefix="BP-recheck-") as folder:
            work = Path(folder)
            source = work / "sample.docx"
            source.write_bytes(b"original")
            with patch.object(check, "inspect", side_effect=[before, after]), \
                    patch.object(check, "parser") as parser, \
                    patch.object(check, "render", side_effect=compare):
                parser.return_value.clean.return_value = b"candidate"
                parser.return_value.verify.return_value = []
                row = check.scan_file(source, {}, check.digest(b"original"), work, lambda *args: None)
            self.assertEqual(source.read_bytes(), b"original")
            self.assertEqual((work / "out").read_bytes(), b"candidate" if accepted else b"original")
            self.assertEqual(row["status"], "partial" if accepted else "review", row)
            self.assertEqual(row["cleaned"], int(accepted))
            self.assertEqual("verifiedDigest" in row, accepted)
            return row

    def test_only_failed_targets_are_residual(self):
        row = self.recheck(["A", "B"], residual="clean")
        self.assertEqual([item["value"] for item in row["residual"]], ["Sample Writer"])
        self.assertNotIn("保留的属性", " ".join(row["errors"]))

    def test_changed_classification_does_not_hide_a_target(self):
        for action in ("info", "review"):
            with self.subTest(action=action):
                row = self.recheck(["A", "B"], residual=action)
                self.assertEqual([item["where"] for item in row["residual"]], ["另一位置"])
                self.assertIn("二次解码仍检出应清理的字段", row["errors"])

    def test_changed_missing_or_extra_retained_items_block_output(self):
        for kept in (["A", "C"], ["A"], ["A", "B", "C"]):
            with self.subTest(kept=kept):
                row = self.recheck(kept)
                self.assertFalse(row.get("residual"))
                self.assertIn("需保留的属性出现差异", row["errors"])
                self.assertNotIn("残留", " ".join(row["errors"]))

    def test_both_failures_remain_visible(self):
        row = self.recheck(["A"], residual="clean")
        self.assertEqual([item["value"] for item in row["residual"]], ["Sample Writer"])
        self.assertIn("需保留的属性出现差异", row["errors"])
        self.assertIn("授权清理项仍有残留", row["errors"])

    def test_reordering_retained_items_is_not_a_difference(self):
        row = self.recheck(["B", "A"], accepted=True)
        self.assertFalse(row["errors"])
        self.assertFalse(row.get("residual"))
        self.assertEqual(sum(i["action"] == "review" for i in row["items"]), 2)


if __name__ == "__main__":
    unittest.main()
