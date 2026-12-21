"""Exercise optional Office metadata on local fixtures only."""
from io import BytesIO
from pathlib import Path
import os
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist/BidPrivacy-1.4.2"
BASE = DIST if os.getenv("BID_TEST_DIST") == "1" else ROOT
sys.path[:0] = [str(BASE / "app"), str(BASE / "vendor"), str(ROOT / "tests")]
import check
import office_modern as office
from scan_context import Context, digest
from test_formats import modern_file, MIME, OD, relationships

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
CORE = "docProps/core.xml"
APP = "docProps/app.xml"
CUSTOM = "docProps/custom.xml"
APPNAME = "WPS Office_12.1.0.15990_00000000-1111-4222-8333-444444444444"
ICV = "F" * 32 + "_01"
BUILD = "2052-12.1.0.15990"
CREATED = "2024-01-01T12:00:00Z"
PRINTED = "2024-02-01T12:00:00Z"
MODIFIED = "2024-02-03T12:34:56.789+08:00"
TITLE = "运维服务方案"
SUBJECT = "项目案例及年度计划"
EXPECTED = {APPNAME, "Normal.dotm", "12.2.1.9", CREATED, MODIFIED, PRINTED, "19", BUILD, TITLE, SUBJECT}


def sample(path):
    modern_file(path)
    with ZipFile(path) as z:
        parts = {name: z.read(name).decode() for name in z.namelist()}
    for i, (part, kind) in enumerate(((APP, "extended-properties"), (CUSTOM, "custom-properties")), 3):
        parts["_rels/.rels"] = parts["_rels/.rels"].replace("</Relationships>",
            f'<Relationship Type="{OD}relationships/{kind}" Id="rId{i}" Target="{part}"/></Relationships>')
        parts["[Content_Types].xml"] = parts["[Content_Types].xml"].replace("</Types>",
            f'<Override PartName="/{part}" ContentType="{MIME}{kind}+xml"/></Types>')
    parts[CORE] = f'''<cp:coreProperties xmlns:cp="{office._CP}" xmlns:dc="{office._DC}"
        xmlns:dcterms="http://purl.org/dc/terms/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
        <dc:title>{TITLE}</dc:title><dc:subject xml:lang="zh-CN">{SUBJECT}</dc:subject><!--keep--><cp:revision>19</cp:revision>
        <cp:lastPrinted>{PRINTED}</cp:lastPrinted>
        <dcterms:created xsi:type="dcterms:W3CDTF">{CREATED}</dcterms:created>
        <dcterms:modified xsi:type="dcterms:W3CDTF">{MODIFIED}</dcterms:modified></cp:coreProperties>'''
    parts[APP] = f'''<Properties xmlns="{OD}extended-properties"><Template>Normal.dotm</Template>
        <Pages>2</Pages><Application>{APPNAME}</Application><AppVersion>12.2.1.9</AppVersion></Properties>'''
    fmt = "{D5CDD505-2E9C-101B-9397-08002B2CF9AE}"
    parts[CUSTOM] = f'''<Properties xmlns="{OD}custom-properties" xmlns:vt="{OD}docPropsVTypes">
        <property fmtid="{fmt}" pid="2" name="KSOProductBuildVer"><vt:lpwstr>{BUILD}</vt:lpwstr></property>
        <property fmtid="{fmt}" pid="3" name="ICV"><vt:lpwstr>{ICV}</vt:lpwstr></property></Properties>'''
    return parts


def pack(parts):
    stream = BytesIO()
    with ZipFile(stream, "w", ZIP_DEFLATED) as z:
        for name, content in parts.items():
            z.writestr(name, content)
    return stream.getvalue()


def values(ctx, action):
    return {x["value"] for x in ctx.items if x["action"] == action}


def space_marked(parts):
    core = parts[CORE].replace('<dc:title>', '<dc:title xml:space="preserve">')
    core = core.replace('<dc:subject ', '<dc:subject xml:space="default" ')
    return {**parts, CORE: core}


class OptionalProperties(unittest.TestCase):
    def setUp(self):
        # LibreOffice's disposable registry can exceed MAX_PATH in Windows sandboxes.
        tmp = tempfile.TemporaryDirectory(prefix="BP-props-", ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.doc = sample(self.dir / "test.docx")

    def test_two_formats_verify_and_rescan(self):
        for ext, parts in ((".docx", self.doc), (".xlsx", sample(self.dir / "test.xlsx"))):
            with self.subTest(ext=ext):
                source = pack(parts)
                ctx = check.inspect(source, ext)
                self.assertEqual(values(ctx, "clean"), EXPECTED)
                self.assertFalse(values(ctx, "review") or ctx.unknown or ctx.blocks, ctx.items)
                result = office.clean(source, ext, ctx)
                self.assertFalse(office.verify(source, result, ext))
                self.assertEqual(office.clean(result, ext, None), result)
                post = check.inspect(result, ext)
                self.assertEqual(values(post, "info"), {ICV})
                self.assertFalse(values(post, "clean") or values(post, "review"))
                with ZipFile(BytesIO(result)) as z:
                    self.assertIsNone(z.testzip())
                    for name, old in parts.items():
                        if name not in (CORE, APP, CUSTOM):
                            self.assertEqual(z.read(name), old.encode())
                    self.assertIn(b"<!--keep-->", z.read(CORE))
                    self.assertNotIn(b"<dc:title", z.read(CORE))
                    self.assertNotIn(b"<dc:subject", z.read(CORE))
                    self.assertIn(b"<Pages>2</Pages>", z.read(APP))
                    self.assertNotIn(b"<cp:revision", z.read(CORE))
                    self.assertNotIn(b"dcterms:created", z.read(CORE))
                    self.assertNotIn(b"KSOProductBuildVer", z.read(CUSTOM))
                    self.assertIn(b'pid="3"', z.read(CUSTOM))
                    forged = {name: z.read(name) for name in z.namelist()}
                forged[CUSTOM] = forged[CUSTOM].replace(ICV.encode(), b"changed")
                self.assertTrue(office.verify(source, pack(forged), ext))

    def test_only_title_subject_removed_normal_and_body_unchanged(self):
        for ext in (".docx", ".xlsx"):
            with self.subTest(ext=ext):
                parts = sample(self.dir / ("normal"+ext))
                parts[CORE] = (f'<cp:coreProperties xmlns:cp="{office._CP}" xmlns:dc="{office._DC}">'
                               f'<dc:subject>{SUBJECT}</dc:subject><dc:title>{TITLE}</dc:title>'
                               '<cp:keywords>保留关键词</cp:keywords></cp:coreProperties>')
                parts[APP] = f'<Properties xmlns="{OD}extended-properties"><Template>Normal</Template></Properties>'
                parts[CUSTOM] = parts[CUSTOM].replace("KSOProductBuildVer", "Title")
                if ext == ".docx":
                    name = "word/document.xml"
                    parts[name] = parts[name].replace("报价说明", TITLE).replace("项目清单", SUBJECT)
                else:
                    name = "xl/worksheets/sheet1.xml"
                    parts[name] = parts[name].replace("</sheetData>",f'<row r="4"><c r="A4" t="inlineStr">'
                        f'<is><t>{TITLE}{SUBJECT}</t></is></c></row></sheetData>')
                src = pack(parts)
                ctx = check.inspect(src, ext)
                self.assertEqual(values(ctx, "clean"), {TITLE, SUBJECT})
                self.assertIn("Normal", values(ctx, "info"))
                self.assertFalse(values(ctx, "review") or ctx.blocks or ctx.unknown)
                out = office.clean(src, ext, ctx)
                self.assertFalse(office.verify(src, out, ext))
                with ZipFile(BytesIO(out)) as z:
                    self.assertEqual({k for k,v in parts.items() if z.read(k) != v.encode()}, {CORE})
                    self.assertIn("保留关键词".encode(), z.read(CORE))
                    for old in (TITLE, SUBJECT):
                        self.assertNotIn(old.encode(), z.read(CORE))
                        self.assertIn(old.encode(), z.read(name))
                    self.assertIn(b"<Template>Normal</Template>", z.read(APP))
                post = check.inspect(out,ext)
                self.assertFalse(values(post,"clean") or values(post,"review"))
                self.assertEqual(office.clean(out,ext,post),out)
                self.assertTrue(office.verify(src,src,ext))

    def test_space_markers_only_on_plain_unreferenced_properties(self):
        for ext in (".docx", ".xlsx"):
            for linked in (False, True):
                with self.subTest(ext=ext, linked=linked):
                    parts = space_marked(sample(self.dir / ("spaces" + ext)))
                    parts[APP] = parts[APP].replace("Normal.dotm", "Normal")
                    if linked:
                        if ext == ".docx":
                            parts["word/header1.xml"] = (
                                f'<w:hdr xmlns:w="{W}"><w:fldSimple w:instr="TITLE"/></w:hdr>')
                        else:
                            sheet = "xl/worksheets/sheet1.xml"
                            parts[sheet] = parts[sheet].replace("SUM(A1:A2)", "TITLE()")
                    source = pack(parts)
                    ctx = check.inspect(source, ext)
                    expected = {TITLE} if linked else set()
                    self.assertEqual(values(ctx, "review"), expected)
                    self.assertEqual(values(ctx, "clean"), EXPECTED - expected - {"Normal.dotm"})
                    result = office.clean(source, ext, ctx)
                    self.assertFalse(office.verify(source, result, ext))
                    post = check.inspect(result, ext)
                    self.assertFalse(values(post, "clean"))
                    self.assertEqual(values(post, "review"), expected)
                    self.assertEqual(values(post, "info"), {ICV, "Normal"})
                    with ZipFile(BytesIO(result)) as z:
                        self.assertNotIn(SUBJECT.encode(), z.read(CORE))
                        self.assertEqual(TITLE.encode() in z.read(CORE), linked)
                        for name, raw in parts.items():
                            if name not in (CORE, APP, CUSTOM):
                                self.assertEqual(z.read(name), raw.encode())

    def test_sheet_functions_protect_corresponding_core_fields(self):
        for field,expected in (("TITLE()",TITLE),("SUBJECT()",SUBJECT)):
            parts=sample(self.dir/"formula.xlsx")
            name="xl/worksheets/sheet1.xml"
            parts[name]=parts[name].replace("SUM(A1:A2)",field)
            src=pack(parts)
            ctx=check.inspect(src,".xlsx")
            self.assertEqual(values(ctx,"review"),{expected})
            with ZipFile(BytesIO(office.clean(src,".xlsx",ctx))) as z:
                self.assertIn(expected.encode(),z.read(CORE))
                self.assertEqual(z.read(name),parts[name].encode())

    def test_header_footer_split_fields_and_controls(self):
        for field, expected in (("CREATEDATE", CREATED), ("SAVEDATE", MODIFIED), ("REVNUM", "19"),
                                ("PRINTDATE", PRINTED), ("TEMPLATE", "Normal.dotm"),
                                ("TITLE", TITLE), ("SUBJECT", SUBJECT)):
            parts = dict(self.doc)
            parts["word/header1.xml"] = (f'<w:hdr xmlns:w="{W}"><w:p><w:r><w:instrText>{field[:3]}'
                f'</w:instrText></w:r><w:r><w:instrText>{field[3:]}</w:instrText></w:r></w:p></w:hdr>')
            source = pack(parts)
            ctx = check.inspect(source, ".docx")
            self.assertEqual(values(ctx, "review"), {expected})
            self.assertEqual(values(ctx, "clean"), EXPECTED - {expected})
            result = office.clean(source, ".docx", None)
            self.assertIn(expected, values(check.inspect(result, ".docx"), "review"))
            self.assertFalse(office.verify(source, result, ".docx"))
        for markup in ('<w:fldSimple w:instr="DOCPROPERTY KSOProductBuildVer"/>',
                       '<w:fldSimple w:instr="DOCPROPERTY &quot;Title&quot;"/>',
                       '<w:fldSimple w:instr="DOCPROPERTY 主题"/>',
                       '<w:fldSimple w:instr="INFO 创建时间"/>', '<w:dataBinding w:xpath="/var"/>'):
            parts = dict(self.doc)
            parts["word/footer1.xml"] = f'<w:ftr xmlns:w="{W}">{markup}</w:ftr>'
            source = pack(parts)
            self.assertEqual(values(check.inspect(source, ".docx"), "review"), EXPECTED)
            self.assertEqual(office.clean(source, ".docx", None), source)

    def test_internal_template_formula_and_linked_values(self):
        parts = dict(self.doc)
        parts["word/_rels/settings.xml.rels"] = relationships(
            (OD + "relationships/attachedTemplate", "internal.dotm"))
        parts[CUSTOM] = parts[CUSTOM].replace('pid="2"', 'pid="2" linkTarget="Bookmark"')
        parts["word/settings.xml"] = f'<w:settings xmlns:w="{W}"><w:rsids><w:rsidRoot w:val="ABCD1234"/></w:rsids></w:settings>'
        source = pack(parts)
        ctx = check.inspect(source, ".docx")
        self.assertEqual(values(ctx, "review"), {"Normal.dotm", BUILD})
        self.assertIn("ABCD1234", values(ctx, "info"))
        after = office.clean(source, ".docx", ctx)
        with ZipFile(BytesIO(after)) as z:
            self.assertEqual(z.read(CUSTOM), parts[CUSTOM].encode())
            self.assertEqual(z.read("word/settings.xml"), parts["word/settings.xml"].encode())
        parts = sample(self.dir / "test.xlsx")
        worksheet = "xl/worksheets/sheet1.xml"
        parts[worksheet] = parts[worksheet].replace("SUM(A1:A2)", "GET.DOCUMENT(1)")
        source = pack(parts)
        self.assertEqual(office.clean(source, ".xlsx", None), source)

    def test_ambiguous_values_and_nonstandard_shapes_stay(self):
        for part, before, after, expected in (
            (CORE, CREATED, "2024-13-99T00:00:00Z", "2024-13-99T00:00:00Z"),
            (CORE, "dcterms:W3CDTF", "dc:date", CREATED),
            (CORE, "<cp:revision>", '<cp:revision extra="1">', "19"),
            (CORE, "<cp:revision>", "<cp:revision>1</cp:revision><cp:revision>", "19"),
            (CORE, "<dc:title>", '<dc:title type="private">', TITLE),
            (CORE, "<dc:title>", '<dc:title xml:space="private">', TITLE),
            (CORE, "<dc:title>", '<dc:title xml:lang="not a language tag">', TITLE),
            (CORE, "<dc:title>", '<dc:title xml:space="default" type="private">', TITLE),
            (CORE, "<dc:title>", "<dc:title>other</dc:title><dc:title>", TITLE),
            (CORE, "<dc:title>", '<dc:title xmlns:dc="urn:vendor">', TITLE),
            (CORE, SUBJECT, f"<dc:other>{SUBJECT}</dc:other>", SUBJECT),
            (APP, "Normal.dotm", "file:///c:/folder/template.dotm", "file:///c:/folder/template.dotm"),
            (APP, APPNAME, "WPS Office_userId=example", "WPS Office_userId=example"),
            (CUSTOM, 'pid="3"', 'pid="2"', BUILD),
            (CUSTOM, BUILD, "eyJ1c2VySWQiOiJkZW1vIn0=", "eyJ1c2VySWQiOiJkZW1vIn0="),
        ):
            with self.subTest(value=after):
                parts = dict(self.doc)
                parts[part] = parts[part].replace(before, after)
                data = pack(parts)
                self.assertIn(expected, values(check.inspect(data, ".docx"), "review"))
                result = office.clean(data, ".docx", None)
                with ZipFile(BytesIO(result)) as z:
                    self.assertIn(expected.encode(), z.read(part))
                self.assertFalse(office.verify(data, result, ".docx"))

    def test_signed_protected_and_nested_are_read_only(self):
        for key, markup in (("_xmlsignatures/sig1.xml", "<Signature/>"),
                ("word/settings.xml", f'<w:settings xmlns:w="{W}"><w:documentProtection w:enforcement="1"/></w:settings>')):
            data = pack({**self.doc, key: markup})
            ctx = check.inspect(data, ".docx")
            self.assertTrue(ctx.blocks)
            self.assertFalse(values(ctx, "clean"))
            with self.assertRaises(ValueError):
                office.clean(data, ".docx", ctx)
        ctx = Context()
        ctx.attachment("inner.docx", pack(self.doc), "fixture")
        self.assertFalse(values(ctx, "clean"))
        self.assertTrue(EXPECTED <= values(ctx, "review"))

    @unittest.skipUnless((DIST / "LibreOffice/program/soffice.com").is_file(), "Requires local renderer")
    def test_real_offline_layout_and_disk_rescan(self):
        for ext, pages in ((".docx", 2), (".xlsx", 1)):
            with self.subTest(ext=ext), patch("check.ROOT", DIST):
                path = self.dir / ("test" + ext)
                original = pack(space_marked(sample(path)))
                path.write_bytes(original)
                work = self.dir / ext[1:]
                work.mkdir()
                row = check.scan_file(path, {}, digest(original), work, lambda *event: None)
                self.assertEqual(row["status"], "cleaned", row)
                self.assertEqual(row["cleaned"], len(EXPECTED))
                self.assertEqual(row["pages"], pages)
                self.assertEqual(path.read_bytes(), original)
                self.assertFalse(values(check.inspect((work / "out").read_bytes(), ext), "clean"))


if __name__ == "__main__":
    unittest.main()
