"""Real coordinator and isolated workers, with synthetic local documents only.

Run with the development interpreter, or set BID_TEST_DIST=1 to test the assembled app.
"""
from collections import Counter
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import sys
import tempfile
import unittest

BASE = Path(__file__).resolve().parents[1]
if os.environ.get("BID_TEST_DIST") == "1":
    BASE = BASE / "dist/BidPrivacy-1.4.2"
sys.path[:0] = [str(BASE / "app"), str(BASE / "vendor")]

import pikepdf
from PIL import Image, ImageDraw, ImageFont
from main import Batch, MARKER, enumerate_files


def document(kind="ready", author="Example User"):
    buf = BytesIO()
    with pikepdf.new() as doc:
        doc.add_blank_page(page_size=(120, 145))
        if kind != "unchanged":
            doc.docinfo.Author = author
        if kind == "signed":
            doc.Root.AcroForm = pikepdf.Dictionary(SigFlags=3, Fields=pikepdf.Array())
        options = {}
        if kind == "encrypted":
            options["encryption"] = pikepdf.Encryption(owner="owner", user="open")
        doc.save(buf, **options)
    return buf.getvalue()


def snapshot(directory):
    return {f.relative_to(directory): sha256(f.read_bytes()).hexdigest()
            for f in directory.rglob("*") if f.is_file()}


class BatchTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory(prefix="BidPrivacy-Integration-")
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        self.indir = self.root / "测试 副本"
        self.indir.mkdir()
        self.cancel = self.root / "cancel"
        self.events = []
        self.batch = Batch(self.cancel, lambda **event: self.events.append(event))

    def test_100_files(self):
        for kind in ("ready", "unchanged", "signed", "encrypted"):
            folder = self.indir / kind
            folder.mkdir()
            content = document(kind)
            for index in range(25):
                (folder / f"报价 {index:02}.pdf").write_bytes(content)
        (self.indir / "~$locked.docx").write_bytes(b"ignore")
        (self.indir / "notes.txt").write_bytes(b"ignore")
        originals = snapshot(self.indir)
        self.batch.scan([self.indir], {})
        self.assertEqual(len(self.batch.rows), 100)
        self.assertEqual(self.batch.skipped, 2)
        self.assertEqual(Counter(r["status"] for r in self.batch.rows),
                         {"ready": 25, "unchanged": 25, "review": 50})
        self.assertEqual(snapshot(self.indir), originals)
        self.batch.clean(self.root)
        out = self.batch.output
        self.assertEqual(Counter(r["status"] for r in self.batch.rows),
                         {"cleaned": 25, "unchanged": 25, "review": 50})
        self.assertEqual(snapshot(self.indir), originals)
        self.assertTrue((out / MARKER).exists())
        self.assertFalse(list(out.rglob("*.tmp")))
        self.assertEqual(len(list(out.rglob("*.pdf"))), 100)
        categories = {"ready": "已清理文件", "unchanged": "无需清理",
                      "signed": "待人工复核/已签章", "encrypted": "待人工复核/加密文件"}
        for row in self.batch.rows:
            rel = Path(row["rel"])
            dest = Path(row["dest"])
            self.assertEqual(dest, out / categories[rel.parts[0]] / rel)
            self.assertEqual(row["sha"], originals[rel])
            if row["status"] == "cleaned":
                self.assertGreater(row["cleaned"], 0)
                self.assertEqual(row["pages"], 1)
                with pikepdf.open(dest) as pdf:
                    self.assertNotIn("/Author", pdf.docinfo)
            else:
                self.assertEqual(sha256(dest.read_bytes()).hexdigest(), originals[rel])
        selected, *_ = enumerate_files([self.root])
        self.assertEqual(len(selected), 100, "Generated directories must not be scanned again")
        self.assertEqual(self.events[-1]["event"], "done")
        self.assertFalse(self.events[-1]["cancelled"])

    def test_scan_ignores_image_text_even_with_legacy_options(self):
        image = Image.new("RGB", (1080, 170), "white")
        ImageDraw.Draw(image).text((22, 16), "192.0.2.56 TEST 12345", font=ImageFont.truetype("arial.ttf", 60), fill="black")
        path = self.indir / "scan.pdf"
        image.save(path, "PDF", resolution=150)
        before = snapshot(self.indir)
        self.batch.scan([path], {})
        initial = self.batch.rows[0]
        self.assertGreater(initial["images"], 0)
        self.batch.scan([path], {"mode":"blind", "keywords":["TEST"], "ocr":True})
        checked = self.batch.rows[0]
        self.assertEqual(initial, checked)
        self.assertEqual(checked['scope'],'metadata')
        self.assertFalse(any('192.0.2.56' in i['value'] or 'TEST' in i['value'] for i in checked['items']))
        self.assertEqual(checked['status'],'unchanged')
        self.assertEqual(snapshot(self.indir), before)

    def test_batch_cancel_during_clean(self):
        for n in range(4):
            (self.indir / f"invoice-{n}.pdf").write_bytes(document())
        before = snapshot(self.indir)
        self.batch.scan([self.indir], {})

        def stop_on_second(**event):
            self.events.append(event)
            if event["event"] == "progress" and event["index"] == 2:
                self.cancel.touch()

        self.batch.send = stop_on_second
        self.batch.clean(self.root)
        self.assertEqual([r["status"] for r in self.batch.rows], ["cleaned", "cancelled", "cancelled", "cancelled"])
        self.assertTrue(self.events[-1]["cancelled"])
        self.assertEqual(len(list(self.batch.output.rglob("*.pdf"))), 1)
        self.assertFalse(list(self.batch.output.rglob("*.tmp")))
        self.assertEqual(snapshot(self.indir), before)

    def test_batch_cancel_during_scan(self):
        for n in range(3):
            (self.indir / f"invoice-{n}.pdf").write_bytes(document())
        before = snapshot(self.indir)
        self.cancel.touch()
        self.batch.scan([self.indir], {})
        self.assertEqual([r["status"] for r in self.batch.rows], ["cancelled"] * 3)
        self.assertTrue(self.events[-1]["cancelled"])
        self.assertIsNone(self.batch.output)
        self.assertEqual(snapshot(self.indir), before)

    def test_batch_changed_source_rejected_other_file_continues(self):
        first = self.indir / "first.pdf"
        second = self.indir / "second.pdf"
        first.write_bytes(document(author="Alicia"))
        second.write_bytes(document(author="Robert"))
        self.batch.scan([self.indir], {})
        size = first.stat().st_size
        first.write_bytes(document(author="Claire"))
        self.assertEqual(size, first.stat().st_size)
        snapshot2 = snapshot(self.indir)
        self.batch.clean(self.root)
        one, two = self.batch.rows
        self.assertEqual(one["status"], "failed", one)
        self.assertFalse(one.get("dest"))
        self.assertEqual(two["status"], "cleaned", two)
        self.assertEqual(len(list(self.batch.output.rglob("*.pdf"))), 1)
        self.assertEqual(snapshot(self.indir), snapshot2)

    def test_batch_report_original_unmasked_values(self):
        source = self.indir / "example.pdf"
        source.write_bytes(document(author='0001234 <demo> & "Smith"'))
        self.batch.scan([source], {})
        self.batch.clean(self.root)
        self.assertEqual(self.batch.rows[0]["status"], "cleaned")
        report = self.root / "summary.html"
        self.batch.report(report)
        html = report.read_text(encoding="utf-8")
        self.assertIn("0001234 &lt;demo&gt; &amp; &quot;Smith&quot;", html)
        self.assertIn(self.batch.rows[0]["sha"], html)
        self.assertNotIn("<demo>", html)
        self.assertNotIn("<script", html.lower())
        with self.assertRaises(ValueError):
            self.batch.report(Path(self.batch.rows[0]["dest"]).with_suffix(".html"))


if __name__ == "__main__":
    unittest.main()
