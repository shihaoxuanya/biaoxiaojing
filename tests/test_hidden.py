"""Integration checks for named OOXML identifiers. Use BID_TEST_DIST=1 for the release."""
from html import escape
from io import BytesIO
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from zipfile import ZipFile, ZIP_DEFLATED

PROJECT = Path(__file__).resolve().parents[1]
BASE = PROJECT / "dist/BidPrivacy-1.4.2" if os.environ.get("BID_TEST_DIST") == "1" else PROJECT
sys.path[:0] = [str(BASE / "app"), str(BASE / "vendor"), str(PROJECT / "tests")]
from main import Batch
from PIL import Image,PngImagePlugin
import office_modern
from check import inspect
from test_formats import modern_file, OD, MIME, relationships


W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W15 = "http://schemas.microsoft.com/office/word/2012/wordml"
X = "http://schemas.microsoft.com/office/spreadsheetml/2018/threadedcomments"
REL = "http://schemas.microsoft.com/office/"
BODY = "BODY_ONLY_TOKEN userId=00005678 hdid=0000000999"
PERSON = "000015<fixture>&甲"
HDID = "0000000000000987654321"


def fixture(path, *, people=False, custom=False, extra=None):
    """Make a standard, unsigned package with dummy identifiers and no ZIP comment."""
    modern_file(path)
    with ZipFile(path) as z:
        parts = {key: z.read(key).decode("utf-8") for key in z.namelist()}
    types = {}
    if path.suffix == ".docx":
        part = "word/document.xml"
        parts[part] = parts[part].replace("报价说明", BODY).replace(
            "</w:p>", f'<w:r><w:rPr><w:vanish/></w:rPr><w:t>{BODY}</w:t></w:r></w:p>')
        if people:
            types["word/settings.xml"] = MIME + "wordprocessingml.settings+xml"
            types["word/people.xml"] = "application/vnd.ms-word.people+xml"
            parts["word/_rels/document.xml.rels"] = relationships(
                (OD + "relationships/settings", "settings.xml"),
                (REL + "2011/relationships/people", "people.xml"))
            parts["word/people.xml"] = (
                f'<w15:people xmlns:w15="{W15}"><w15:person w15:author="示例编辑者">'
                f'<w15:presenceInfo w15:providerId="None" w15:userId="{escape(PERSON)}"/>'
                '</w15:person></w15:people>')
            parts["word/settings.xml"] = (
                f'<w:settings xmlns:w="{W}"><w:docVars>'
                f'<w:docVar w:name="hDiD" w:val="{HDID}"/>'
                '</w:docVars></w:settings>')
    else:
        part = "xl/worksheets/sheet1.xml"
        parts[part] = parts[part].replace("</sheetData>",
            f'<row r="4" hidden="1"><c r="A4" t="inlineStr"><is><t>{BODY}</t></is></c></row></sheetData>')
        if people:
            types["xl/persons/person.xml"] = "application/vnd.ms-excel.person+xml"
            parts["xl/_rels/workbook.xml.rels"] = parts["xl/_rels/workbook.xml.rels"].replace(
                "</Relationships>", f'<Relationship Id="rId2" Type="{REL}2017/10/relationships/person" '
                'Target="persons/person.xml"/></Relationships>')
            parts["xl/persons/person.xml"] = (
                f'<personList xmlns="{X}"><person displayName="测试账号" providerId="None" '
                f'id="{{01234567-ABCD-0000-0000-000000000001}}" userId="{escape(PERSON)}"/></personList>')
    if custom:
        types["docProps/custom.xml"] = MIME + "custom-properties+xml"
        parts["_rels/.rels"] = parts["_rels/.rels"].replace(
            "</Relationships>", f'<Relationship Id="rId3" Type="{OD}relationships/custom-properties" '
            'Target="docProps/custom.xml"/></Relationships>')
        parts["docProps/custom.xml"] = (
            f'<Properties xmlns="{OD}custom-properties" xmlns:vt="{OD}docPropsVTypes">'
            '<property fmtid="{D5CDD505-2E9C-101B-9397-08002B2CF9AE}" pid="2" name="HDID">'
            f'<vt:lpwstr>{HDID}</vt:lpwstr></property></Properties>')
    for name, mime in types.items():
        parts["[Content_Types].xml"] = parts["[Content_Types].xml"].replace(
            "</Types>", f'<Override PartName="/{name}" ContentType="{mime}"/></Types>')
    if extra:
        parts.update(extra)
    with ZipFile(path, "w", compression=ZIP_DEFLATED) as z:
        for key, text in parts.items():
            z.writestr(key, text)


class HiddenFields(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="BP-hidden-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root / "样本"
        self.folder.mkdir()
        self.events = []
        self.batch = Batch(None, send=lambda **event: self.events.append(event))

    def assert_field(self, row, key, value, part, action="review"):
        hits = [item for item in row["items"] if item["value"] == value
                and key.casefold() in item["kind"].casefold() and part in item["where"]]
        self.assertEqual(len(hits), 1, row)
        self.assertEqual(hits[0]["action"], action, row)

    def test_people_variables_persons_and_custom_properties(self):
        word = self.folder / "技术方案.docx"
        excel = self.folder / "工程量清单.xlsx"
        fixture(word, people=True)
        fixture(excel, people=True, custom=True)
        originals = {p.name: p.read_bytes() for p in (word, excel)}
        self.batch.scan([self.folder])
        self.assertEqual(self.events[-1]["event"], "scanned")
        self.assertFalse(self.events[-1]["includeDevices"])
        self.batch.select_devices(True)
        self.assertEqual(len(self.batch.rows), 2)
        for row in self.batch.rows:
            is_word = row["name"] == word.name
            self.assertEqual(row["status"], "review", row)
            self.assertTrue(row["canClean"], row)
            self.assert_field(row, "userId", PERSON, "word/people.xml" if is_word else "xl/persons/person.xml","clean")
            self.assert_field(row, "hdid", HDID, "word/settings.xml" if is_word else "docProps/custom.xml",
                              "review" if is_word else "clean")
            self.assertTrue(any("providerId" in item["reason"] and "None" in item["reason"]
                                for item in row["items"] if item["value"] == PERSON))
            self.assertNotIn("BODY_ONLY_TOKEN", json.dumps(row))
        self.batch.clean(self.root)
        self.assertEqual(self.events[-1]["event"], "done")
        for row in self.batch.rows:
            dest = Path(row["dest"])
            self.assertEqual(row["status"], "partial", row)
            self.assertGreaterEqual(row["cleaned"], 3)
            self.assertEqual(dest.relative_to(self.batch.output).parts[:2], ("待人工复核", "部分清理"))
            self.assertNotEqual(dest.read_bytes(), originals[row["name"]])
            with ZipFile(dest) as z:
                word_file = dest.suffix == ".docx"
                contact = z.read("word/people.xml" if word_file else "xl/persons/person.xml").decode()
                self.assertNotIn("userId", contact)
                self.assertIn("示例编辑者" if word_file else "测试账号", contact)
                self.assertEqual(word_file, HDID in z.read("word/settings.xml" if word_file else "docProps/custom.xml").decode())
                self.assertIn(BODY, z.read("word/document.xml" if word_file else "xl/worksheets/sheet1.xml").decode())
            self.assertEqual((self.folder / row["name"]).read_bytes(), originals[row["name"]])
        report = self.root / "属性明细.html"
        self.batch.report(report)
        html = report.read_text(encoding="utf-8")
        for token in ("word/people.xml", "word/settings.xml", "xl/persons/person.xml", "docProps/custom.xml",
                      escape(PERSON), HDID, "userId", "hdid"):
            self.assertIn(token, html)
        self.assertNotIn("<fixture>", html)
        self.assertNotIn("BODY_ONLY_TOKEN", html)

    def test_visible_and_hidden_document_text_is_not_identity_metadata(self):
        for name in ("正文.docx", "单元格.xlsx"):
            fixture(self.folder / name)
        self.batch.scan([self.folder], {"mode": "blind", "ocr": True, "keywords": ["userId", "hdid"]})
        self.assertEqual(len(self.batch.rows), 2)
        report = self.root / "对照.html"
        self.batch.report(report)
        for row in self.batch.rows:
            self.assertEqual(row["status"], "ready", row)
            self.assertTrue(row["canClean"])
            self.assertFalse(any(x["action"] == "review" for x in row["items"]))
        data = json.dumps(self.batch.rows) + report.read_text(encoding="utf-8")
        for token in ("BODY_ONLY_TOKEN", "00005678", "0000000999"):
            self.assertNotIn(token, data)

    def test_namespace_variants_and_unrelated_ids(self):
        path = self.folder / "扩展字段.docx"
        xml = ('<data xmlns:a="urn:synthetic:meta" a:USER_ID="000004567" '
               'a:providerId="ProviderOnly" a:authorId="LocalAuthorIndex" a:id="DocumentIndex">'
               '<a:HDID>0000991001</a:HDID><a:paragraph>BODY_ONLY_TOKEN</a:paragraph></data>')
        fixture(path, extra={"customXml/item1.xml": xml})
        self.batch.scan([path])
        row = self.batch.rows[0]
        self.assert_field(row, "userId", "000004567", "customXml/item1.xml")
        self.assert_field(row, "hdid", "0000991001", "customXml/item1.xml")
        flagged = {i["value"] for i in row["items"] if i["action"] == "review"}
        self.assertTrue(flagged.isdisjoint({"ProviderOnly", "LocalAuthorIndex", "DocumentIndex"}))
        self.assertNotIn("BODY_ONLY_TOKEN", json.dumps(row))

    def test_document_and_revision_ids_are_not_user_or_device_ids(self):
        path = self.folder / "版本记录.docx"
        xml = (f'<w:settings xmlns:w="{W}" xmlns:w15="{W15}">'
               '<w:rsids><w:rsidRoot w:val="00000ABC"/></w:rsids>'
               '<w15:docId w15:val="{01234567-ABCD-0000-0000-000000000005}"/></w:settings>')
        fixture(path, extra={"word/settings.xml": xml})
        self.batch.scan([path])
        row = self.batch.rows[0]
        self.assertEqual(row["status"], "ready", row)
        items = [i for i in row["items"] if "word/settings.xml" in i["where"]]
        self.assertEqual({i["value"] for i in items}, {"00000ABC", "{01234567-ABCD-0000-0000-000000000005}"})
        self.assertTrue(all(i["action"] == "info" for i in items))

    def test_personal_strings_image_and_independent_addresses(self):
        path=self.folder/"属性和图片.docx"
        test_image=BytesIO()
        meta=PngImagePlugin.PngInfo()
        meta.add_text("Author","Local Photographer")
        Image.new("RGB",(9,11),"teal").save(test_image,"PNG",pnginfo=meta)
        settings=(f'<w:settings xmlns:w="{W}"><w:docVars>'
                  '<w:docVar w:name="LoginName" w:val="example-login"/></w:docVars></w:settings>')
        fixture(path,custom=True,extra={"word/settings.xml":settings,"word/media/photograph.png":test_image.getvalue()})
        with ZipFile(path) as z:parts={n:z.read(n) for n in z.namelist()}
        fields={"LocalIP":"192.0.2.88","IPv6":"2001:db8::f","MAC地址":"02-03-04-AA-BB-CC",
                "电脑名称":"example-pc","User_Email":"example@example.test"}
        more="".join('<property fmtid="{D5CDD505-2E9C-101B-9397-08002B2CF9AE}" '
                     f'pid="{i}" name="{k}"><vt:lpwstr>{v}</vt:lpwstr></property>'
                     for i,(k,v) in enumerate(fields.items(),3))
        parts["docProps/custom.xml"]=parts["docProps/custom.xml"].replace(b"</Properties>",(more+"</Properties>").encode())
        with ZipFile(path,"w",compression=ZIP_DEFLATED) as z:
            for k,v in parts.items():z.writestr(k,v)
        original=path.read_bytes()
        self.batch.scan([path])
        self.batch.select_devices(True)
        row=self.batch.rows[0]
        self.assertEqual(row["status"],"ready",row)
        expected=set(fields.values())|{HDID,"example-login","Local Photographer"}
        self.assertTrue(expected<={i["value"] for i in row["items"] if i["action"]=="clean"},row)
        self.batch.clean(self.root)
        row=self.batch.rows[0]
        self.assertEqual(row["status"],"cleaned",row)
        self.assertEqual(original,path.read_bytes())
        out=Path(row["dest"]).read_bytes()
        self.assertFalse(any(i["action"]!="info" for i in inspect(out,".docx").items))
        with ZipFile(BytesIO(out)) as z:
            self.assertEqual(parts["word/document.xml"],z.read("word/document.xml"))
            for value in expected:
                self.assertFalse(any(value.encode() in z.read(n) for n in z.namelist()),value)
            with Image.open(BytesIO(z.read("word/media/photograph.png"))) as img:
                self.assertEqual(img.tobytes(),Image.open(BytesIO(test_image.getvalue())).tobytes())

    def test_references_paths_and_extended_properties(self):
        path=self.folder/"含引用.docx"
        settings=(f'<w:settings xmlns:w="{W}"><w:docVars>'
                  '<w:docVar w:name="LoginName" w:val="example-login"/></w:docVars></w:settings>')
        extra=(f'<Properties xmlns="{OD}extended-properties"><hdid>000099</hdid></Properties>')
        fixture(path,custom=True,extra={"word/settings.xml":settings,"docProps/app.xml":extra})
        with ZipFile(path) as z:parts={n:z.read(n) for n in z.namelist()}
        parts["word/document.xml"]=parts["word/document.xml"].replace(
            b'</w:p>',b'<w:fldSimple w:instr="DOCVARIABLE LoginName"/></w:p>')
        for value in ("电子签章-2024",r"C:\Users\Alice\file.docx","file%3A%2F%2F%2FC%3A%2FUsers%2FAlice%2Ftest"):
            data=BytesIO()
            with ZipFile(data,"w",compression=ZIP_DEFLATED) as z:
                for k,v in parts.items():z.writestr(k,v.replace(b"Fixture Author",value.encode()))
            src=data.getvalue()
            ctx=inspect(src,".docx")
            keep={i["value"] for i in ctx.items if i["action"]=="review"}
            self.assertTrue({value,HDID,"000099","example-login"}<=keep,ctx.items)
            dest=office_modern.clean(src,".docx",ctx)
            self.assertFalse(office_modern.verify(src,dest,".docx"))
            self.assertEqual(keep,{i["value"] for i in inspect(dest,".docx").items if i["action"]=="review"})
            self.assertNotEqual(dest,src)


if __name__ == "__main__":
    unittest.main()
