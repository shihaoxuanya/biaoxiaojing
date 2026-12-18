"""Regression tests use only temporary, synthetic files."""
import io
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

PROJECT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(PROJECT / "app"), str(PROJECT / "vendor")]
import legacy_office as legacy
import olefile
from scan_context import Context

LO = Path(os.environ.get("BID_LO_DIR", r"C:\Program Files\LibreOffice\program"))


def property_stream(name, pid, value):
    payload = (value + "\0").encode("utf-16-le")
    section = struct.pack("<IIIIII", 24 + len(payload), 1, pid, 16, 31, len(payload)//2) + payload
    header = struct.pack("<HHI16xI", 0xfffe, 0, 0, 1)
    return header + legacy._FMT[name] + struct.pack("<I", 48) + section


def alter_stream(data, name, modify):
    output = io.BytesIO(data)
    with olefile.OleFileIO(output, write_mode=True) as ole:
        raw = bytearray(ole.openstream(name).read())
        modify(raw)
        ole.write_stream(name, bytes(raw))
    return output.getvalue()


def custom_stream(names, values, cp=1200):
    """Synthetic DocumentSummaryInformation with a distinct user-defined set."""
    def align(raw):
        return raw + bytes(-len(raw) % 4)

    def encode_section(props):
        header = b""
        body = b""
        start = 8 + len(props) * 8
        for pid, raw in props:
            header += struct.pack("<II", pid, start + len(body))
            body += align(raw)
        return struct.pack("<II", start + len(body), len(props)) + header + body

    codepage = struct.pack("<IHxx", 2, cp)
    dictionary = struct.pack("<I", len(names))
    for pid, key in names:
        buf = (key + "\0").encode("utf-16-le" if cp == 1200 else f"cp{cp}")
        length = len(buf) // (2 if cp == 1200 else 1)
        dictionary += struct.pack("<II", pid, length)
        dictionary += align(buf) if cp == 1200 else buf
    first = encode_section([(1, codepage)])
    second = encode_section([(0, dictionary), (1, codepage), *values])
    header = struct.pack("<HHI16xI", 0xfffe, 1, 0, 2)
    return (header + legacy._FMT[legacy.DETAIL] + struct.pack("<I", 68) +
            legacy._USER + struct.pack("<I", 68 + len(first)) + first + second)


def string_value(value, cp=65001, wide=False):
    content = (value + "\0").encode("utf-16-le" if cp == 1200 or wide else f"cp{cp}")
    return struct.pack("<II", 31 if wide else 30, len(content) // (2 if wide else 1)) + content


class LegacyProperties(unittest.TestCase):
    def test_custom_property_name_by_pid_and_read_only_classification(self):
        text = "测试账号-0007"
        string = (text + "\0").encode("utf-16-le")
        number = 18446744073709551614
        raw = custom_stream([(14, "hdid"), (2, "userId"), (15, "数量")],
                            [(2, struct.pack("<II", 31, len(string)//2) + string),
                             (15, struct.pack("<Ii", 3, -15)),
                             (14, struct.pack("<IQ", 21, number))])
        props = list(legacy._properties(raw, legacy.DETAIL))
        self.assertEqual({p.name:p.value for p in props}, {"hdid":str(number), "userId":text, "数量":"-15"})
        self.assertTrue(all(p.custom and not p.personal for p in props))
        ctx = Context({})
        for prop in props:
            legacy._report_custom(ctx, prop, "嵌入文档 A / ")
        review = {x["value"]:x for x in ctx.items if x["action"] == "review"}
        self.assertEqual(set(review), {str(number), text})
        self.assertIn("hdid", review[str(number)]["kind"])
        self.assertIn("userId", review[text]["kind"])
        self.assertIn("嵌入文档 A", review[text]["where"])
        self.assertIn("PID 14", review[str(number)]["where"])

    def test_custom_ansi_no_inter_entry_padding(self):
        raw = custom_stream([(3, "hdid"), (17, "USER_ID"), (12, "备注")],
                            [(17, struct.pack("<II", 8, 5) + b"007a\0"),
                             (3, struct.pack("<II", 30, 5) + b"D421\0"),
                             (12, struct.pack("<Ihxx", 2, -123))], cp=936)
        props = list(legacy._properties(raw, legacy.DETAIL))
        self.assertEqual({p.name:p.value for p in props}, {"USER_ID":"007a", "hdid":"D421", "备注":"-123"})
        self.assertFalse(any(p.warning for p in props))

    def test_custom_cannot_verify(self):
        for raw in (
            custom_stream([(2, "hdid")], [(2, struct.pack("<I", 65))]),
            custom_stream([(2, "userId")], [(2, struct.pack("<II", 31, 500))]),
            custom_stream([(2, "userId"), (2, "hdid")], [(2, struct.pack("<II", 19, 45))]),
            custom_stream([(2, "hdid")], []),
        ):
            with self.subTest(raw=raw):
                ctx = Context({})
                for prop in legacy._properties(raw, legacy.DETAIL):
                    legacy._report_custom(ctx, prop)
                self.assertTrue(ctx.unknown)
                self.assertFalse(any(x["action"] == "clean" for x in ctx.items))

    def test_personal_names_and_email_only_unlinked_strings(self):
        data = {"作者":"张三", "最后保存者":"Li", "电子邮箱":"test@example.net",
                "LoginName":"Alice", "projectEmail":"business@example.net", "项目名称":"标书"}
        for cp, wide in ((1200, False), (1200, True), (65001, False)):
            names = list(enumerate(data, 2))
            vals = [(pid, string_value(data[key], cp, wide)) for pid, key in names]
            raw = custom_stream(names, vals, cp)
            edited = bytearray(raw)
            ctx = Context({})
            for prop in legacy._properties(raw, legacy.DETAIL):
                legacy._report_custom(ctx, prop)
                if prop.personal:
                    edited[prop.start:prop.end] = bytes([prop.blank_length]) + bytes(prop.end-prop.start-1)
            self.assertEqual({i["value"] for i in ctx.items if i["action"]=="clean"},
                             {"张三", "Li", "test@example.net", "Alice"})
            self.assertFalse([i for i in ctx.items if i["action"]=="review"])
            remaining = list(legacy._properties(bytes(edited), legacy.DETAIL))
            self.assertEqual({p.name:p.value for p in remaining},
                             {"projectEmail":"business@example.net", "项目名称":"标书"})

    def test_linked_and_protected_custom_fields(self):
        pairs = [(2, "author"), (3, "username"), (4, "email"), (5, "HDID"), (6, "authorId"),
                 (7, "创建人"), (8, "最后保存者"), (9, "提交平台签名"), (10, "userId")]
        values = ["显示名", r"C:\Users\liz\file.doc", "hdid=private", "device", "project", "127.0.0.1",
                  "交易平台ABC", "保留", "00041"]
        payloads = [(pid, string_value(text)) for (pid, _), text in zip(pairs, values)]
        payloads.append((2 | 0x01000000, string_value("LINK_TARGET_NOT_AN_ATTRIBUTE")))
        stream = custom_stream(pairs, payloads, 65001)
        ctx = Context({})
        props = list(legacy._properties(stream, legacy.DETAIL))
        self.assertFalse(any(p.personal for p in props))
        for prop in props:
            legacy._report_custom(ctx, prop)
        self.assertFalse(any(item["action"] == "clean" for item in ctx.items))
        self.assertTrue(any("链接" in issue for issue in ctx.unknown))
        self.assertNotIn("LINK_TARGET_NOT_AN_ATTRIBUTE", str(ctx.items))
        self.assertTrue(any(item["kind"] == "本地或共享路径" for item in ctx.items))

    def test_custom_in_attachment_or_read_only_source(self):
        stream = custom_stream([(2, "username")], [(2, string_value("Alice"))], 65001)
        prop, = legacy._properties(stream, legacy.DETAIL)
        self.assertTrue(prop.personal)
        for prefix, reason in [("内嵌 / ", ""), ("", "存在保护")]:
            ctx = Context({})
            legacy._report_custom(ctx, prop, prefix, reason)
            self.assertEqual([x["action"] for x in ctx.items], ["review"])

    def test_whitelist(self):
        for stream, pid, personal in [(legacy.SUMMARY, 4, True), (legacy.SUMMARY, 8, True),
                                      (legacy.DETAIL, 14, True), (legacy.DETAIL, 15, True),
                                      (legacy.SUMMARY, 2, False), (legacy.DETAIL, 100, False)]:
            raw = property_stream(stream, pid, "测试用户")
            prop, = legacy._properties(raw, stream)
            self.assertEqual(prop.personal, personal)
            self.assertEqual(prop.value, "测试用户")
            self.assertEqual(raw[prop.start+4:prop.end], "测试用户\0".encode("utf-16-le"))

    def test_signature_corruption_and_invalid_type(self):
        signed = property_stream(legacy.DETAIL, 24, "signature")
        broken = property_stream(legacy.DETAIL, 15, "test")[:-1]
        for raw in [signed, broken]:
            with self.assertRaises(ValueError):
                list(legacy._properties(raw, legacy.DETAIL))
        ctx = MagicMock()
        legacy.analyze(b"Not a binary document", ".xls", ctx)
        ctx.block.assert_called()
        self.assertTrue(legacy.verify(b"", b"", ".doc"))

    def test_biff_link_skips_display_text(self):
        def counted(s):
            return struct.pack("<I", len(s) + 1) + (s + "\0").encode("utf-16-le")
        target = "https://192.0.2.7/item"
        link = bytes(24) + struct.pack("<II", 2, 0x115) + counted("192.0.2.80") + counted(target)
        ctx = MagicMock()
        legacy._excel_metadata(0x1b8, 3, link, ctx)
        ctx.text.assert_called_once_with(target, "Workbook / 0x3 / HLink")

    def test_biff_author_no_padding_no_comment(self):
        author = "张三 192.0.2.82"
        encoded = struct.pack("<HB", len(author), 1) + author.encode("utf-16-le")
        rec = (encoded + b"192.0.2.84").ljust(112, b" ")
        ctx = MagicMock()
        legacy._excel_metadata(0x5c, 25, rec, ctx)
        legacy._excel_metadata(0x1c, 16, bytes(8) + encoded, ctx)
        self.assertEqual([c.args[2] for c in ctx.add.call_args_list], [author, author])
        self.assertEqual([c.args[0] for c in ctx.text.call_args_list], [author, author])
        bad = MagicMock()
        legacy._excel_metadata(0x5c, 25, b"\xff\xff" + bytes(110), bad)
        bad.incomplete.assert_called_once()
        bad.add.assert_not_called()

    def test_dynamic_controls_across_pieces(self):
        narrow = b"\x13 AU"
        wide = "THOR \x14field result".encode("utf-16-le")
        with self.assertRaises(ValueError):
            legacy._check_field_controls(narrow + wide, [(0, len(narrow), 1),
                                                         (len(narrow), len(narrow + wide), 2)])
        visible = "AUTHOR 192.0.2.1 \x13PAGE\x14".encode("utf-16-le")
        legacy._check_field_controls(visible, [(0, len(visible), 2)])


@unittest.skipUnless((LO / "soffice.com").is_file(), "LibreOffice unavailable")
class LegacyRoundTrip(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from docx import Document
        from openpyxl import Workbook
        cls.samples = {}
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as path:
            root = Path(path)
            doc = Document()
            doc.add_paragraph("BID PROJECT Sample 016. 192.168.7.1 投标人识别字符串")
            doc.sections[0].header.paragraphs[0].text = "192.0.2.10"
            doc.sections[0].footer.paragraphs[0].text = "08:22:33:44:55:66"
            doc.core_properties.author = "Zhang 张三"
            doc.core_properties.last_modified_by = "Li"
            doc.core_properties.title = "Document"
            doc.core_properties.keywords = "198.51.100.24"
            doc.save(root / "project.docx")
            wb = Workbook()
            wb.properties.creator = "Chen 陈"
            wb.properties.lastModifiedBy = "Lee"
            wb.properties.keywords = "198.51.100.24"
            wb.active["A1"] = "Trade 08:22:33:44:55:66"
            wb.active["A2"] = "192.168.7.1"
            wb.active.oddHeader.left.text = "192.0.2.10"
            wb.active["B1"] = 10
            wb.active["B2"] = 5
            wb.active["B3"] = "=SUM(B1:B2)"
            wb.save(root / "bid.xlsx")
            for name, target in [("project.docx", "doc:MS Word 97"), ("bid.xlsx", "xls:MS Excel 97")]:
                subprocess.run([str(LO / "soffice.com"), "-env:UserInstallation=" + (root / "prof").as_uri(),
                                "--headless", "--nologo", "--nofirststartwizard", "--norestore",
                                "--convert-to", target, "--outdir", path, str(root / name)],
                               capture_output=True, timeout=45, check=True)
                ext = "." + target.split(":")[0]
                cls.samples[ext] = (root / name).with_suffix(ext).read_bytes()

    def test_minimal_diff_and_recheck(self):
        for ext, before in self.samples.items():
            with self.subTest(ext=ext):
                ctx = MagicMock()
                legacy.analyze(before, ext, ctx)
                ctx.block.assert_not_called()
                ctx.incomplete.assert_not_called()
                ctx.formula_issue.assert_not_called()
                values = {c.args[2] for c in ctx.add.call_args_list if c.args[3] == "clean"}
                self.assertEqual(values, {"Zhang 张三", "Li"} if ext == ".doc" else {"Chen 陈", "Lee"})
                observed = [c.args[0] for c in ctx.text.call_args_list]
                self.assertIn("198.51.100.24", observed)
                self.assertTrue(values.issubset(observed))
                for phrase in ("投标人识别", "Trade", "192.0.2.10", "08:22:33:44:55:66", "192.168.7.1"):
                    self.assertNotIn(phrase, str(ctx.mock_calls))
                cleaned = legacy.clean(before, ext, ctx)
                self.assertNotEqual(before, cleaned)
                self.assertEqual(len(cleaned), len(before))
                self.assertEqual(cleaned, legacy.clean(cleaned, ext, ctx))
                self.assertEqual(legacy.verify(before, cleaned, ext), [])
                self.assertTrue(legacy.verify(before, before, ext))
                with legacy._open(before) as a, legacy._open(cleaned) as b:
                    for name in a.listdir():
                        if name != [legacy.SUMMARY]:
                            self.assertEqual(a.openstream(name).read(), b.openstream(name).read())
                    props = b.getproperties(legacy.SUMMARY)
                    self.assertFalse(props[4])
                    self.assertFalse(props[8])
                    if ext == ".doc":
                        self.assertEqual(props[2], b"Document")
                    else:
                        raw = b.openstream("Workbook").read()
                        rec = next(r for op, _, r in legacy._records(raw) if op == 6)
                        self.assertEqual(struct.unpack_from("<d", rec, 6)[0], 15)
                stream = "WordDocument" if ext == ".doc" else "Workbook"
                bad = alter_stream(cleaned, stream, lambda b: b.__setitem__(0, b[0] ^ 1))
                self.assertTrue(legacy.verify(before, bad, ext))

    def test_custom_identifiers_in_real_ole(self):
        for ext, sample in self.samples.items():
            for key, value, raw in (("userId", "0021", struct.pack("<II", 30, 5) + b"0021\0"),
                                    ("hdid", "1234567890123456789", struct.pack("<IQ", 21, 1234567890123456789))):
                with self.subTest(ext=ext, key=key):
                    payload = custom_stream([(14, key)], [(14, raw)], 65001)
                    def modify(stream):
                        self.assertLessEqual(len(payload), len(stream))
                        stream[:] = payload.ljust(len(stream), b"\0")
                    source = alter_stream(sample, legacy.DETAIL, modify)
                    ctx = Context({})
                    legacy.analyze(source, ext, ctx)
                    self.assertFalse(ctx.blocks + ctx.unknown)
                    found, = [item for item in ctx.items if item["value"] == value]
                    self.assertEqual(found["action"], "review")
                    self.assertIn(key, found["kind"])
                    self.assertIn(key, found["where"])
                    with self.assertRaises(ValueError):
                        legacy.clean(source, ext, ctx)
                    with legacy._open(source) as doc:
                        self.assertTrue(doc.openstream(legacy.DETAIL).read().startswith(payload))

    def test_edit_custom_strings_only_on_eligible_ole(self):
        for ext, sample in self.samples.items():
            for name, text, cp in (("email", "a@x.io", 65001), ("作者", "张三", 1200),
                                   ("userId", "a@b.co", 65001)):
                with self.subTest(ext=ext, field=name):
                    payload = custom_stream([(14, name)], [(14, string_value(text, cp))], cp)
                    def modify(raw):
                        self.assertLessEqual(len(payload), len(raw))
                        raw[:] = payload.ljust(len(raw), b"\x00")
                    before = alter_stream(sample, legacy.DETAIL, modify)
                    ctx = Context({})
                    legacy.analyze(before, ext, ctx)
                    hits = [i for i in ctx.items if i["value"]==text]
                    self.assertEqual([i["action"] for i in hits], ["clean"])
                    after = legacy.clean(before, ext, ctx)
                    self.assertEqual(legacy.verify(before, after, ext), [])
                    self.assertEqual(len(before),len(after))
                    reread = Context({})
                    legacy.analyze(after,ext,reread)
                    self.assertNotIn(text, [i["value"] for i in reread.items])
                    with legacy._open(before) as a,legacy._open(after) as b:
                        original=a.openstream(legacy.DETAIL).read()
                        edited=b.openstream(legacy.DETAIL).read()
                        prop, = legacy._properties(original,legacy.DETAIL)
                        self.assertEqual(original[:prop.start],edited[:prop.start])
                        self.assertEqual(original[prop.end:],edited[prop.end:])
                        self.assertFalse(any(edited[prop.start+4:prop.end]))
                        for stream in a.listdir():
                            if stream in ([legacy.DETAIL],[legacy.SUMMARY]):
                                continue
                            self.assertEqual(a.openstream(stream).read(),b.openstream(stream).read())
                    protected = alter_stream(before, "WordDocument" if ext==".doc" else "Workbook",
                                             lambda b: b.__setitem__(0, b[0]^1))
                    self.assert_locked(protected,ext)

    def assert_locked(self, data, ext):
        ctx = MagicMock()
        legacy.analyze(data, ext, ctx)
        ctx.block.assert_called()
        self.assertFalse(any(c.args[3] == "clean" for c in ctx.add.call_args_list))
        with self.assertRaises(ValueError):
            legacy.clean(data, ext, ctx)

    def test_word_protection_and_dynamic_fields(self):
        def protected(b):
            b[11] |= 1

        def author_field(b):
            offset = b.index("BID PROJECT".encode("utf-16-le"))
            text = "\x13 AUTHOR \x14".encode("utf-16-le")
            b[offset:offset+len(text)] = text

        for edit in [protected, author_field]:
            self.assert_locked(alter_stream(self.samples[".doc"], "WordDocument", edit), ".doc")

    def test_xls_macro_and_encryption(self):
        def macro_sheet(b):
            pos = next(at for op, at, _ in legacy._records(b) if op == 0x85)
            b[pos + 9] = 1

        def encrypted(b):
            pos = next(at for op, at, _ in legacy._records(b) if op == 0x85)
            struct.pack_into("<H", b, pos, 0x2f)

        for edit in [macro_sheet, encrypted]:
            self.assert_locked(alter_stream(self.samples[".xls"], "Workbook", edit), ".xls")

    def test_xls_does_not_audit_formula_cache(self):
        def edit(b):
            pos = next(at for op, at, _ in legacy._records(b) if op == 0x06)
            struct.pack_into("<d", b, pos + 10, 9999.0)

        ctx = MagicMock()
        data = alter_stream(self.samples[".xls"], "Workbook", edit)
        legacy.analyze(data, ".xls", ctx)
        ctx.formula_issue.assert_not_called()
        ctx.block.assert_not_called()
        cleaned = legacy.clean(data, ".xls", ctx)
        self.assertEqual(legacy.verify(data, cleaned, ".xls"), [])
        with legacy._open(data) as a, legacy._open(cleaned) as b:
            self.assertEqual(a.openstream("Workbook").read(), b.openstream("Workbook").read())


if __name__ == "__main__":
    unittest.main()
