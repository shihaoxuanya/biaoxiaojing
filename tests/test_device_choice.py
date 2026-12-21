"""The desktop choice may only reduce the set of pre-approved edits."""
from io import BytesIO
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "dist/BidPrivacy-1.4.2" if os.getenv("BID_TEST_DIST") == "1" else ROOT
sys.path[:0] = [str(BASE / "app"), str(BASE / "vendor"), str(ROOT / "tests")]
import check
from device_choice import edit_scope, keeping_devices
from main import Batch
from test_hidden import fixture
from test_encoded import (ENC, NAME, PART, SYNTH, W, custom_stream, enc, legacy_office,
                          make, make_pdf, office_modern, pikepdf, string_value)


def optional(row):
    return [i for i in row["items"] if i.get("deviceOptional")]


class DeviceChoice(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="BP-Choice-", ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.events = []
        self.batch = Batch(None, lambda **event: self.events.append(event))

    def test_only_optional_switch_and_reset(self):
        path = self.root / "optional.pdf"
        original = make_pdf()
        path.write_bytes(original)
        self.batch.scan([path])
        event = self.events[-1]
        self.assertEqual(event["deviceCount"], 1)
        self.assertFalse(event["includeDevices"])
        self.assertFalse(self.batch.rows[0]["canClean"])
        self.assertEqual(self.batch.rows[0]["status"], "unchanged")
        for choice in (True, False, True, "true", 1, None, True):
            self.batch.select_devices(choice)
            current = self.events[-1]
            self.assertEqual(current["event"], "selection")
            self.assertIs(current["includeDevices"], choice is True)
            row = self.batch.rows[0]
            self.assertIs(row["canClean"], choice is True)
            self.assertEqual({i["value"] for i in optional(row)}, set(SYNTH.values()))
            self.assertEqual({i["action"] for i in optional(row)}, {"clean" if choice is True else "info"})
        self.assertFalse(event["rows"][0]["canClean"])
        self.batch.scan([path])
        self.assertFalse(self.batch.include_devices)
        self.batch.clean(self.root)
        row, = self.batch.rows
        self.assertEqual(row["cleaned"], 0)
        self.assertEqual(Path(row["dest"]).read_bytes(), original)
        self.assertEqual(Path(row["backup"]).read_bytes(), original)
        with self.assertRaises(ValueError):
            self.batch.select_devices(True)

    def test_unknown_protected_and_linked_fields_never_become_optional(self):
        signed = self.root / "signed.pdf"
        signed.write_bytes(make_pdf(signed=True))
        linked = self.root / "linked.docx"
        make(linked, attrs='linkTarget="Bookmark"')
        unknown = self.root / "unknown.docx"
        make(unknown, "abc123", "硬盘序列号")
        scoped = self.root / "scope.docx"
        make(scoped, "abc123", "文件创建标识码")
        self.batch.scan([signed, linked, unknown, scoped])
        self.assertFalse(self.batch.device_count)
        with self.assertRaises(ValueError):
            self.batch.select_devices(True)
        for row in self.batch.rows:
            self.assertFalse(optional(row))
            self.assertTrue(row['errors'] or any(i["action"] == "review" for i in row["items"]), row)

    def test_mixed_batch_opt_in_does_not_change_read_only_file(self):
        signed, ordinary = (self.root / n for n in ("signed.pdf", "ordinary.pdf"))
        raw = make_pdf(signed=True)
        signed.write_bytes(raw)
        ordinary.write_bytes(make_pdf())
        self.batch.scan([signed, ordinary])
        self.batch.select_devices(True)
        self.assertEqual(self.batch.device_count, 1)
        self.batch.clean(self.root)
        first, second = self.batch.rows
        self.assertEqual(Path(first["dest"]).read_bytes(), raw)
        self.assertEqual(first["status"], "review")
        self.assertEqual(second["status"], "cleaned", second)
        self.assertEqual(second["cleaned"], 2)
        self.assertFalse(optional(first))

    def test_off_preserves_office_metadata_and_still_cleans_author(self):
        word = self.root / "sample.docx"
        sheet = self.root / "sample.xlsx"
        var = enc(json.dumps({"hdid": SYNTH["hdid"]}))
        settings = (f'<w:settings xmlns:w="{W}"><w:docVars>'
                    f'<w:docVar w:name="commondata" w:val="{var}"/>'
                    f'<w:docVar w:name="{NAME}" w:val="{ENC}"/></w:docVars></w:settings>')
        make(word, extra={"word/settings.xml": settings})
        # An unlinked settings part must stay read-only. For the round trip use
        # the fixture with an actual settings relationship and content type.
        initial = check.inspect(word.read_bytes(), ".docx")
        self.assertTrue(any("commondata" in i["where"] and i["action"] == "review" for i in initial.items))
        with ZipFile(word) as z:
            custom = z.read(PART)
        fixture(word, people=True, custom=True, extra={"word/settings.xml": settings, PART: custom})
        make(sheet, SYNTH["hdid"], "hdid")
        self.batch.scan([word, sheet])
        self.assertEqual(self.batch.device_count, 4, self.batch.rows)
        self.batch.select_devices(True)
        self.batch.select_devices(False)
        self.batch.clean(self.root)
        for row in self.batch.rows:
            # The Word fixture also has one linked comment author which must
            # remain subject to review, independently of the device choice.
            is_word = row["name"] == word.name
            self.assertEqual(row["status"], "partial" if is_word else "cleaned", row)
            self.assertEqual([i["kind"] for i in row["items"] if i["action"] == "review"],
                             ["批注署名"] if is_word else [])
            self.assertGreater(row["cleaned"], 0)
            self.assertEqual({i["action"] for i in optional(row)}, {"info"})
            with ZipFile(self.root / row['name']) as before, ZipFile(row["dest"]) as after:
                self.assertNotEqual(before.read("docProps/core.xml"), after.read("docProps/core.xml"))
                self.assertEqual(before.read(PART), after.read(PART))
                if row["name"] == word.name:
                    self.assertEqual(before.read("word/settings.xml"), after.read("word/settings.xml"))
        report = self.root / "report.html"
        self.batch.report(report)
        self.assertIn("未勾选删除", report.read_text(encoding="utf-8"))

    def test_pdf_info_and_xmp_retain_entire_encoded_record(self):
        path = self.root / "mixed.pdf"
        raw = (f'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
               f'<rdf:Description rdf:about="" xmlns:e="http://ns.adobe.com/pdfx/1.3/" e:{NAME}="{ENC}">'
               f'<e:UserInfo>{ENC}</e:UserInfo></rdf:Description></rdf:RDF></x:xmpmeta>').encode()
        with pikepdf.open(BytesIO(make_pdf())) as pdf:
            pdf.docinfo.Author = "Sample Author"
            pdf.Root.Metadata = pdf.make_stream(raw, Type=pikepdf.Name.Metadata, Subtype=pikepdf.Name.XML)
            pdf.save(path, fix_metadata_version=False)
        self.batch.scan([path])
        self.assertEqual(self.batch.device_count, 3)
        self.batch.clean(self.root)
        row, = self.batch.rows
        self.assertEqual(row["status"], "cleaned", row)
        self.assertEqual(row["cleaned"], 1)
        with pikepdf.open(row["dest"]) as pdf:
            self.assertNotIn("/Author", pdf.docinfo)
            self.assertEqual(str(pdf.docinfo["/" + NAME]), ENC)
            self.assertEqual(pdf.Root.Metadata.read_bytes(), raw)

    def test_legacy_preserves_all_compound_values_and_restores_scope(self):
        blob = custom_stream([(2, NAME)], [(2, string_value(ENC, 1200, wide=True))], 1200)
        with self.assertRaisesRegex(RuntimeError, "stop"):
            with edit_scope(False):
                p, = legacy_office._properties(blob, legacy_office.DETAIL)
                self.assertFalse(p.personal)
                self.assertEqual(p.value, ENC)
                raise RuntimeError("stop")
        self.assertFalse(keeping_devices())
        with edit_scope(True):
            p, = legacy_office._properties(blob, legacy_office.DETAIL)
            self.assertTrue(p.personal)

    def test_post_scan_rejects_accidental_removal(self):
        path = self.root / "mistake.docx"
        raw = make(path)
        erroneous = office_modern.clean(raw, ".docx", None)
        with patch("office_modern.clean", return_value=erroneous):
            row = check.scan_file(path, {}, check.digest(raw), self.root, lambda *_: None)
        self.assertIn("需保留的属性出现差异", row["errors"])
        self.assertEqual(row["status"], "review")
        self.assertEqual((self.root / "out").read_bytes(), raw)


if __name__ == "__main__":
    unittest.main()
