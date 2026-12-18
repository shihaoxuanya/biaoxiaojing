"""Synthetic, in-memory OOXML fixtures. No application automation or user files."""
from io import BytesIO
from pathlib import Path
import struct
import sys
import unittest
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "app"), str(ROOT / "vendor")]
from lxml import etree as ET
from scan_context import Context
import office_modern as modern


W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
X = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
OD = "http://schemas.openxmlformats.org/officeDocument/2006/"
R = OD + "relationships"
PKG = "http://schemas.openxmlformats.org/package/2006/"
TYPES = f'<Types xmlns="{PKG}content-types"><Default Extension="xml" ContentType="application/xml"/></Types>'
CORE = f'''<cp:coreProperties xmlns:cp="{PKG}metadata/core-properties" xmlns:dc="http://purl.org/dc/elements/1.1/">
<dc:title>总价清单</dc:title><dc:creator>张三</dc:creator><!--note--><cp:lastModifiedBy>李四</cp:lastModifiedBy>
</cp:coreProperties>'''
APP = f'<Properties xmlns="{OD}extended-properties"><Manager>王五</Manager><Company>甲方公司</Company></Properties>'
CUSTOM = f'''<Properties xmlns="{OD}custom-properties" xmlns:vt="{OD}docPropsVTypes">
<property name="作者" pid="2"><vt:lpwstr>赵六</vt:lpwstr></property>
<property name="预算" pid="3"><vt:r8>345.60</vt:r8></property>
<property name="联系人" pid="4"><vt:lpwstr>钱七</vt:lpwstr></property>
</Properties>'''


class Evidence:
    def __init__(self):
        self.items, self.texts, self.images, self.attachments = [], [], [], []
        self.blocks, self.unknown = [], []

    def add(self, kind, location, value, action="review", reason=""):
        self.items.append((kind, location, value, action, reason))

    def text(self, value, location):
        self.texts.append((location, value))

    def image(self, data, location):
        self.images.append((location, data))

    def attachment(self, name, data, location):
        self.attachments.append((name, location, data))

    def block(self, reason):
        self.blocks.append(reason)

    def incomplete(self, reason):
        self.unknown.append(reason)

    def values(self, action):
        return {item[2] for item in self.items if item[3] == action}


def pack(parts):
    buf = BytesIO()
    with ZipFile(buf, "w", ZIP_DEFLATED) as z:
        z.comment = b"preserve-comment"
        for k, v in parts.items():
            z.writestr(k, v)
    return buf.getvalue()


def unpack(data):
    with ZipFile(BytesIO(data)) as z:
        return {k: z.read(k) for k in z.namelist()}


def word(body="", **parts):
    return pack({"[Content_Types].xml": TYPES, "docProps/core.xml": CORE, "docProps/app.xml": APP,
                 "word/document.xml": f'<w:document xmlns:w="{W}"><w:body>{body}</w:body></w:document>',
                 **parts})


def sheet(cells, state="visible", protection="<workbookProtection/>", **parts):
    book = f'''<workbook xmlns="{X}" xmlns:r="{R}">{protection}
    <sheets><sheet name="报价" sheetId="1" state="{state}" r:id="rid1"/></sheets></workbook>'''
    rels = f'''<Relationships xmlns="{PKG}relationships">
    <Relationship Id="rid1" Type="{R}/worksheet" Target="worksheets/sheet1.xml"/></Relationships>'''
    return pack({"[Content_Types].xml": TYPES, "docProps/core.xml": CORE, "xl/workbook.xml": book,
                 "xl/_rels/workbook.xml.rels": rels,
                 "xl/worksheets/sheet1.xml": f'<worksheet xmlns="{X}"><sheetData>{cells}</sheetData></worksheet>',
                 **parts})


def inspect(data, ext=".docx"):
    ctx = Evidence()
    modern.analyze(data, ext, ctx)
    return ctx


class ModernTests(unittest.TestCase):
    def test_custom_labels_do_not_hide_a_standalone_mailbox_or_path(self):
        extra = r'''<property name="Extra1" pid="10"><vt:lpwstr>writer@example.test</vt:lpwstr></property>
          <property name="Extra2" pid="11"><vt:lpwstr>F:\Private\source.xlsx</vt:lpwstr></property>
          <property name="Extra3" pid="12"><vt:lpwstr>unrelated</vt:lpwstr></property>'''
        src = word(**{"docProps/custom.xml": CUSTOM.replace("</Properties>", extra + "</Properties>")})
        ctx = inspect(src)
        self.assertTrue({"writer@example.test", r"F:\Private\source.xlsx"} <= ctx.values("review"))
        self.assertIn("unrelated", ctx.values("info"))
        post = modern.clean(src, ".docx", ctx)
        self.assertEqual(ctx.values("review"), inspect(post).values("review"))
        self.assertFalse(modern.verify(src, post, ".docx"))

    def test_revision_users_cache_owner_and_workbook_location_are_scoped(self):
        folder = "D:\\Project Files\\Demo\\"
        book = (f'<workbook xmlns="{X}" xmlns:p="{modern._X15AC}">'
                f'<p:absPath url="{folder}"/><sheets><sheet name="Business sheet" /></sheets></workbook>')
        parts = {
            "xl/workbook.xml": book,
            "xl/revisions/userNames.xml": f'<users xmlns="{X}"><userInfo name="RevisionUser"/></users>',
            "xl/pivotCache/pivotCacheDefinition1.xml": (
                f'<pivotCacheDefinition xmlns="{X}" refreshedBy="RefreshUser">'
                '<cacheFields><cacheField name="Business cache label"/></cacheFields></pivotCacheDefinition>'),
            "xl/tables/table1.xml": f'<table xmlns="{X}" displayName="BusinessTable"/>',
            "xl/worksheets/sheet2.xml": (f'<worksheet xmlns="{X}"><protectedRanges>'
                '<protectedRange securityDescriptor="D:(A;;CC;;;S-1-5-21-1234)" name="Business range"/>'
                '</protectedRanges></worksheet>'),
            "customXml/item1.xml": '<userInfo name="Business attribute" ed="Business editor"/>',
        }
        src = sheet("", **parts)
        ctx = inspect(src, ".xlsx")
        self.assertTrue({folder, "RevisionUser", "RefreshUser", "D:(A;;CC;;;S-1-5-21-1234)"} <= ctx.values("review"))
        self.assertNotIn("Business", repr(ctx.items) + repr(ctx.texts))
        post = modern.clean(src, ".xlsx", ctx)
        self.assertFalse(modern.verify(src, post, ".xlsx"))
        for name in parts:
            self.assertEqual(unpack(src)[name], unpack(post)[name])

    def test_word_editing_account_and_external_template_path(self):
        target = "https://example.test/templates/edit.dotm"
        links = f'''<Relationships xmlns="{PKG}relationships"><Relationship Type="{R}/attachedTemplate"
              Id="r1" Target="{target}" TargetMode="External"/></Relationships>'''
        template = r"D:\Templates\FromClient.dotx"
        src = word('<w:permStart w:ed="editor@example.test" w:id="1"/><w:permEnd w:id="1"/>', **{
            "word/_rels/settings.xml.rels": links,
            "docProps/app.xml": APP.replace("</Properties>", f"<Template>{template}</Template></Properties>"),
        })
        ctx = inspect(src)
        self.assertTrue({target, "editor@example.test", template} <= ctx.values("review"))
        self.assertTrue(ctx.blocks)
        with self.assertRaises(ValueError):
            modern.clean(src, ".docx", ctx)

    def test_public_printer_name_without_private_driver_payload(self):
        for ext, codec, size, width, label in (
            (".docx", "utf-16-le", 220, 64, r"\\192.0.2.78\测试共享"),
            (".xlsx", "ascii", 156, 32, "PrintStudio"),
        ):
            with self.subTest(ext=ext):
                secret = b"userId=DriverOnly;192.0.2.99"
                header = bytearray(size)
                name = label.encode(codec)
                header[:len(name)] = name
                struct.pack_into("<4H", header, width, 0x401, 1, size, len(secret))
                if ext == ".docx":
                    part = "word/printerSettings/printerSettings1.bin"
                    src = word(**{part: header + secret})
                else:
                    part = "xl/printer/data.bin"
                    rel = f'''<Relationships xmlns="{PKG}relationships"><Relationship Type="{R}/printerSettings"
                              Id="r1" Target="../printer/data.bin"/></Relationships>'''
                    src = sheet("", **{part: header + secret, "xl/worksheets/_rels/sheet1.xml.rels":rel})
                ctx = Context()
                modern.analyze(src, ext, ctx)
                self.assertFalse(ctx.unknown)
                target, = (i for i in ctx.items if i["kind"].endswith("printerName"))
                self.assertEqual((target["value"], target["action"]), (label, "review"))
                self.assertIn("未解析", target["reason"])
                if ext == ".docx":
                    self.assertTrue(any(i["kind"] == "疑似 IP 地址" and i["value"] == "192.0.2.78"
                                        for i in ctx.items))
                self.assertNotIn("DriverOnly", repr(ctx.items))
                self.assertNotIn("192.0.2.99", repr(ctx.items))
                post = modern.clean(src, ext, ctx)
                self.assertEqual(unpack(src)[part], unpack(post)[part])
                self.assertFalse(modern.verify(src, post, ext))

    def test_missing_or_unreadable_printer_settings_never_count_as_checked(self):
        rel = f'''<Relationships xmlns="{PKG}relationships"><Relationship Type="{R}/printerSettings"
                  Id="r1" Target="printerSettings/p.bin"/></Relationships>'''
        for parts in ({}, {"word/printerSettings/p.bin": b"hdid=not_a_device"}):
            parts["word/_rels/document.xml.rels"] = rel
            ctx = inspect(word(**parts))
            self.assertTrue(any("printerSettings/p.bin" in s for s in ctx.unknown))
            self.assertNotIn("not_a_device", repr(ctx.items) + repr(ctx.texts))

    def test_personal_metadata_only_and_idempotence(self):
        source = word("<w:p><w:r><w:t>正文</w:t></w:r></w:p>", **{"docProps/custom.xml": CUSTOM})
        ctx = inspect(source)
        self.assertEqual(ctx.values("clean"), {"总价清单", "张三", "李四", "王五", "赵六", "甲方公司"})
        self.assertIn("钱七", ctx.values("review"))
        self.assertNotIn("总价清单", ctx.values("review"))
        result = modern.clean(source, ".docx", ctx)
        self.assertFalse(modern.verify(source, result, ".docx"))
        self.assertFalse(inspect(result).values("clean"))
        self.assertEqual(modern.clean(result, ".docx", Evidence()), result)
        post = unpack(result)
        self.assertIn(b"345.60", post["docProps/custom.xml"])
        self.assertIn(b"<!--note-->", post["docProps/core.xml"])
        self.assertNotIn("总价清单".encode(), post["docProps/core.xml"])
        self.assertNotIn("甲方公司".encode(), post["docProps/app.xml"])
        self.assertEqual(unpack(source)["word/document.xml"], post["word/document.xml"])

    def test_header_split_fields_and_bound_controls(self):
        header = f'''<w:hdr xmlns:w="{W}"><w:p>
        <w:r><w:instrText> DOCPRO</w:instrText></w:r><w:r><w:instrText>PERTY "Author" </w:instrText></w:r>
        <w:fldSimple w:instr="LASTSAVEDBY"/></w:p></w:hdr>'''
        source = word(**{"word/header1.xml": header, "docProps/custom.xml": CUSTOM})
        self.assertEqual(inspect(source).values("clean"), {"王五", "甲方公司"})
        post = modern.clean(source, ".docx", Evidence())
        self.assertEqual(unpack(post)["docProps/core.xml"], unpack(source)["docProps/core.xml"])
        for field in ('<w:dataBinding w:xpath="/x/y"/>', '<w:fldSimple w:instr="DOCPROPERTY"/>'):
            bound = word(field)
            self.assertFalse(inspect(bound).values("clean"))
            self.assertEqual(modern.clean(bound, ".docx", Evidence()), bound)

    def test_company_referenced_in_hidden_field_is_preserved(self):
        hidden = f'''<w:ftr xmlns:w="{W}"><w:p><w:r><w:rPr><w:vanish/></w:rPr>
        <w:instrText> DOCPROPERTY "Com</w:instrText></w:r><w:r><w:instrText>pany" </w:instrText>
        </w:r></w:p></w:ftr>'''
        data = word(**{"word/footer1.xml": hidden})
        ctx = inspect(data)
        self.assertIn("甲方公司", ctx.values("review"))
        self.assertNotIn("甲方公司", ctx.values("clean"))
        result = modern.clean(data, ".docx", ctx)
        self.assertIn("甲方公司".encode(), unpack(result)["docProps/app.xml"])
        self.assertNotIn("王五".encode(), unpack(result)["docProps/app.xml"])
        self.assertFalse(modern.verify(data, result, ".docx"))

    def test_revisions_hidden_styles_comments_and_assets(self):
        body = '''<w:p><w:pPr><w:pStyle w:val="private"/></w:pPr><w:r><w:t>test@</w:t></w:r>
        <w:r><w:t>example.org</w:t></w:r><w:del w:author="修订者"><w:r><w:delText>旧内容</w:delText></w:r></w:del></w:p>'''
        styles = f'<w:styles xmlns:w="{W}"><w:style w:styleId="private"><w:rPr><w:vanish/></w:rPr></w:style></w:styles>'
        comments = f'<w:comments xmlns:w="{W}"><w:comment w:author="批注人"><w:p><w:r><w:t>备注</w:t></w:r></w:p></w:comment></w:comments>'
        links = f'''<Relationships xmlns="{PKG}relationships"><Relationship Type="{R}/hyperlink" Id="r1"
        Target="file:///C:/Users/Demo/doc.txt" TargetMode="External"/></Relationships>'''
        nested = word()
        source = word(body, **{"word/media/photo.png": b"image", "word/embeddings/a.docx": nested,
                              "word/comments.xml": comments, "word/styles.xml": styles,
                              "word/_rels/document.xml.rels": links})
        ctx = inspect(source)
        self.assertFalse(ctx.blocks)
        self.assertTrue({"修订者", "批注人", "file:///C:/Users/Demo/doc.txt"} <= ctx.values("review"))
        for excluded in ("备注", "旧内容", "test@", "example.org"):
            self.assertNotIn(excluded, repr(ctx.items) + repr(ctx.texts))
        self.assertEqual(ctx.images, [("word/media/photo.png", b"image")])
        self.assertEqual(ctx.attachments, [("a.docx", "word/embeddings/a.docx", nested)])
        self.assertEqual(unpack(modern.clean(source, ".docx", ctx))["word/embeddings/a.docx"], nested)

    def test_signed_and_macro_packages_fail_closed(self):
        sources = [(word(), ".docm"), (sheet(""), ".xlsm"), (word(**{"word/vbaProject.bin": b"mock"}), ".docx"),
                   (word(**{"_xmlsignatures/sig1.xml": "<Signature/>"}), ".docx"),
                   (sheet("", protection='<workbookProtection lockStructure="1"/>'), ".xlsx"),
                   (sheet("", **{"xl/macrosheets/sheet.xml": "<macro/>"}), ".xlsx")]
        for data, ext in sources:
            with self.subTest(ext=ext):
                ctx = inspect(data, ext)
                self.assertTrue(ctx.blocks)
                self.assertFalse(ctx.values("clean"))
                with self.assertRaises(ValueError):
                    modern.clean(data, ext, ctx)

    def test_prices_and_preserved_cached_values(self):
        cells = '''<row r="1"><c r="A1"><v>12.5</v></c><c r="B1"><v>3</v></c>
        <c r="C1"><f>$A$1*B1</f><v>37.5</v></c>
        <c r="D1"><f>ROUND(SUM(A1:C1)*1.05,2)</f><v>55.65</v></c>
        <c r="E1"><f>-(A1+B1)/2+10%</f><v>-7.65</v></c></row>'''
        data = sheet(cells)
        ctx = inspect(data, ".xlsx")
        self.assertFalse(ctx.blocks)
        for excluded in ("37.5", "ROUND", "公式核算"):
            self.assertNotIn(excluded, repr(ctx.items) + repr(ctx.texts))
        post = modern.clean(data, ".xlsx", ctx)
        self.assertFalse(modern.verify(data, post, ".xlsx"))
        path = "xl/worksheets/sheet1.xml"
        self.assertEqual(unpack(data)[path], unpack(post)[path])
        changed = unpack(post)
        changed[path] = changed[path].replace(b"37.5", b"37.6")
        self.assertTrue(modern.verify(data, pack(changed), ".xlsx"))

    def test_uncomputed_and_uncached_formulas_do_not_block_metadata_cleaning(self):
        cases = ["SUM(A1:A1)", "'[price.xlsx]Sheet1'!B1", "TODAY()", "1/0", "SUM(B1:B1048576)",
                 'CONCAT("EXEC(","AUTHOR","192.0.2.79")', "'Company'!A1", "1+2"]
        for expr in cases:
            with self.subTest(expr=expr):
                data = sheet(f'<row><c r="A1"><f>{expr}</f></c></row>')
                ctx = inspect(data, ".xlsx")
                self.assertFalse(ctx.blocks or ctx.unknown)
                self.assertEqual({"总价清单", "张三", "李四"}, ctx.values("clean"))
                self.assertNotIn(expr, repr(ctx.items) + repr(ctx.texts))

    def test_dynamic_field_and_macro_protections_still_apply(self):
        for expr in ("GET.DOCUMENT(5)", "EXEC(A2)", "DOCPROPERTY(A1)"):
            with self.subTest(expr=expr):
                ctx = inspect(sheet(f'<row><c r="A1"><f>{expr}</f></c></row>'), ".xlsx")
                self.assertFalse(ctx.values("clean"))
                self.assertNotIn(expr, repr(ctx.items) + repr(ctx.texts))

    def test_hidden_sheets_shared_and_inline_strings(self):
        cells = '''<row hidden="1" r="1"><c r="A1" t="s"><v>0</v></c>
        <c r="B1" t="inlineStr"><is><t>编制人 02:aa:bb:cc:dd:ee</t></is></c>
        <c r="C1" t="str"><v>192.0.2.92</v></c></row>'''
        strings = f'<sst xmlns="{X}"><si><r><t>甲方</t></r><r><t>公司 192.0.2.12</t></r></si></sst>'
        comments = f'''<comments xmlns="{X}"><authors><author>王编辑</author></authors><commentList>
            <comment ref="A1" authorId="0"><text><t>192.0.2.13</t></text></comment>
            </commentList></comments>'''
        source = sheet(cells, "veryHidden", **{"xl/sharedStrings.xml": strings,
                                               "xl/comments1.xml": comments})
        ctx = inspect(source, ".xlsx")
        for excluded in ("报价", "编制人", "02:aa", "甲方", "192.0.2.", "隐藏工作表", "隐藏列", "隐藏行"):
            self.assertNotIn(excluded, repr(ctx.items) + repr(ctx.texts))
        self.assertIn("王编辑", ctx.values("review"))
        self.assertFalse(ctx.unknown)

    def test_word_text_never_passed_to_collector_including_headers_and_comments(self):
        secret = "甲公司 192.0.2.11 02:00:00:00:00:aa"
        paragraph = f'''<w:p><w:r><w:t>{secret}</w:t></w:r>
          <w:r><w:rPr><w:vanish/></w:rPr><w:t>{secret}</w:t></w:r>
          <w:del><w:r><w:delText>{secret}</w:delText></w:r></w:del></w:p>'''
        parts = {"word/header1.xml": f'<w:hdr xmlns:w="{W}">{paragraph}</w:hdr>',
                 "word/footer1.xml": f'<w:ftr xmlns:w="{W}">{paragraph}</w:ftr>',
                 "word/comments.xml": f'<w:comments xmlns:w="{W}"><w:comment>{paragraph}</w:comment></w:comments>',
                 "word/embeddings/none.txt": b"fixture",
                 "customXml/item1.xml": f'<data><paragraph>{secret}</paragraph></data>',
                 "word/afchunk.html": f'<html>{secret}</html>'}
        source = word(paragraph, **parts)
        ctx = inspect(source)
        self.assertNotIn(secret, repr(ctx.items) + repr(ctx.texts))
        self.assertFalse(ctx.unknown)
        for part, raw in unpack(source).items():
            if not part.startswith("docProps/"):
                self.assertEqual(raw, unpack(modern.clean(source, ".docx", ctx))[part])

    def test_addresses_only_from_named_metadata(self):
        body = "<w:p><w:r><w:t>192.0.2.77 02:aa:bb:cc:dd:ee</w:t></w:r></w:p>"
        source = word(body, **{
            "docProps/core.xml": CORE.replace("张三", "192.0.2.41"),
            "docProps/custom.xml": CUSTOM.replace("钱七", "02:01:02:03:04:05"),
            "word/settings.xml": f'<w:settings xmlns:w="{W}"><w:docVar w:name="IP" w:val="192.0.2.42"/></w:settings>',
            "customXml/item1.xml": '<device><MacAddress>02:01:02:03:04:06</MacAddress></device>',
            "word/_rels/document.xml.rels": f'''<Relationships xmlns="{PKG}relationships">
              <Relationship Type="{R}/hyperlink" Id="r1" Target="https://192.0.2.43/" TargetMode="External"/>
              </Relationships>'''})
        ctx = Context({})
        modern.analyze(source, ".docx", ctx)
        network = {i['value'] for i in ctx.items if '地址' in i['kind']}
        self.assertEqual(network, {"192.0.2.41", "192.0.2.42", "192.0.2.43",
                                   "02:01:02:03:04:05", "02:01:02:03:04:06"})
        self.assertNotIn("192.0.2.77", repr(ctx.items))
        self.assertIn(b"192.0.2.41", unpack(modern.clean(source, ".docx", ctx))["docProps/core.xml"])

    def test_unapproved_changes_and_corrupt_result_rejected(self):
        src = word()
        after = modern.clean(src, ".docx", Evidence())
        for part, raw in [("docProps/core.xml", CORE.replace("总价", "单价")), ("word/document.xml", "<fake/>"),
                          ("word/embeddings/new.bin", b"extra")]:
            broken = unpack(after)
            broken[part] = raw
            self.assertTrue(modern.verify(src, pack(broken), ".docx"))
        self.assertTrue(modern.verify(src, src, ".docx"))
        self.assertTrue(modern.verify(src, b"truncated", ".docx"))

    def test_reject_dtd_and_paths(self):
        for parts in [{"docProps/core.xml": '<!DOCTYPE x [<!ENTITY e "demo">]><x>&e;</x>'},
                      {"word/../bad.txt": b"bad"}, {"word/DOCUMENT.xml": b"dup"}]:
            with self.subTest(part=list(parts)):
                with self.assertRaises((ValueError, ET.XMLSyntaxError)):
                    inspect(word(**parts))


if __name__ == "__main__":
    unittest.main()

