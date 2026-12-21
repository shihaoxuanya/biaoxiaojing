"""Exercise the shipped Batch and its isolated workers on five synthetic formats.

Run after assembling dist/BidPrivacy-1.4.2. The actual test always launches the
bundled interpreter and imports exclusively from the packaged app and vendor.
"""
import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile, ZIP_DEFLATED

DIST = Path(__file__).resolve().parents[1] / "dist" / "BidPrivacy-1.4.2"
PYTHON = DIST / "runtime" / "python.exe"
LO = DIST / "LibreOffice" / "program"
AUTHOR = "Fixture Author"
OD = "http://schemas.openxmlformats.org/officeDocument/2006/"
PK = "http://schemas.openxmlformats.org/package/2006/"
MIME = "application/vnd.openxmlformats-officedocument."


def relationships(*entries):
    body = "".join(f'<Relationship Id="rId{i}" Type="{kind}" Target="{target}"/>'
                   for i, (kind, target) in enumerate(entries, 1))
    return f'<Relationships xmlns="{PK}relationships">{body}</Relationships>'


def modern_file(path):
    """Minimal standard packages with a two-page letter or a cached sum."""
    if path.suffix == ".docx":
        main = "word/document.xml"
        types = {main: "wordprocessingml.document.main+xml"}
        parts = {main: f'''<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
            <w:body><w:p><w:r><w:t>报价说明</w:t><w:br w:type="page"/><w:t>项目清单</w:t></w:r></w:p>
            <w:sectPr><w:pgSz w:w="11906" w:h="16838"/></w:sectPr></w:body></w:document>'''}
    else:
        main = "xl/workbook.xml"
        sheet = "xl/worksheets/sheet1.xml"
        types = {main: "spreadsheetml.sheet.main+xml", sheet: "spreadsheetml.worksheet+xml"}
        ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
        parts = {
            main: f'''<workbook xmlns="{ns}" xmlns:r="{OD}relationships">
                <sheets><sheet name="报价" sheetId="1" r:id="rId1"/></sheets></workbook>''',
            "xl/_rels/workbook.xml.rels": relationships((OD + "relationships/worksheet", "worksheets/sheet1.xml")),
            sheet: f'''<worksheet xmlns="{ns}"><sheetData>
                <row r="1"><c r="A1"><v>10</v></c></row><row r="2"><c r="A2"><v>5</v></c></row>
                <row r="3"><c r="A3"><f>SUM(A1:A2)</f><v>15</v></c></row></sheetData></worksheet>''',
        }
    override = "".join(f'<Override PartName="/{key}" ContentType="{MIME}{value}"/>'
                       for key, value in types.items())
    parts["[Content_Types].xml"] = f'''<Types xmlns="{PK}content-types">
        <Default Extension="xml" ContentType="application/xml"/>
        <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
        <Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>
        {override}</Types>'''
    parts["_rels/.rels"] = relationships((OD + "relationships/officeDocument", main),
                                        (PK + "relationships/metadata/core-properties", "docProps/core.xml"))
    parts["docProps/core.xml"] = f'''<cp:coreProperties xmlns:cp="{PK}metadata/core-properties"
        xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:creator>{AUTHOR}</dc:creator>
        <cp:lastModifiedBy>Fixture Editor</cp:lastModifiedBy></cp:coreProperties>'''
    with ZipFile(path, "w", compression=ZIP_DEFLATED) as package:
        for name, text in parts.items():
            package.writestr(name, text)


def fixture_files(folder):
    import pikepdf
    from render_office import _compact, _conversion_env, _write_profile
    for name, target in [("技术说明.docx", "doc:MS Word 97"), ("报价表.xlsx", "xls:MS Excel 97")]:
        source = folder / name
        modern_file(source)
        profile = folder.parent / ("profile" + source.suffix[1:])
        _write_profile(profile)
        subprocess.run([str(LO / "soffice.com"), "-env:UserInstallation=" + _compact(profile).as_uri(),
                        "--headless", "--norestore", "--nologo", "--nofirststartwizard",
                        "--convert-to", target, "--outdir", str(folder), str(source)],
                       env=_conversion_env(folder.parent), timeout=65, check=True,
                       capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
        if not source.with_suffix("." + target.split(":")[0]).is_file():
            raise RuntimeError("Could not create a synthetic legacy fixture for " + name)
    with pikepdf.Pdf.new() as pdf:
        for i in range(2):
            page = pdf.add_blank_page(page_size=(595, 842))
            page.Contents = pdf.make_stream(f"0.1 0.3 0.8 rg 30 {650-20*i} 160 36 re f".encode("ascii"))
        pdf.docinfo["/Author"] = AUTHOR
        xmp = b'''<x:xmpmeta xmlns:x="adobe:ns:meta/">
          <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
                   xmlns:dc="http://purl.org/dc/elements/1.1/">
            <rdf:Description rdf:about="">
              <dc:creator><rdf:Seq><rdf:li xml:lang="en" xml:space="preserve">Second Author</rdf:li></rdf:Seq></dc:creator>
            </rdf:Description>
          </rdf:RDF></x:xmpmeta>'''
        pdf.Root.Metadata = pdf.make_stream(xmp, Type=pikepdf.Name.Metadata, Subtype=pikepdf.Name.XML)
        pdf.save(folder / "附件.pdf", fix_metadata_version=False)


class PackagedFormats(unittest.TestCase):
    @unittest.skipUnless(PYTHON.is_file(), "Build the Windows distribution first")
    def test_five_formats(self):
        if Path(sys.executable).resolve() != PYTHON.resolve() or not sys.flags.isolated:
            subprocess.run([str(PYTHON), "-I", "-B", str(Path(__file__).resolve()), "-v"],
                           cwd=DIST, timeout=600, check=True)
            return
        sys.path[:0] = [str(DIST / "app"), str(DIST / "vendor")]
        from main import Batch
        from scan_context import parser
        import pikepdf

        with tempfile.TemporaryDirectory(prefix="标书 测试 ", ignore_cleanup_errors=True) as temp:
            root = Path(temp)
            folder = root / "原始文件"
            folder.mkdir()
            fixture_files(folder)
            originals = {f.name: f.read_bytes() for f in folder.iterdir() if f.is_file()}
            self.assertEqual({Path(n).suffix for n in originals}, {".doc", ".docx", ".xls", ".xlsx", ".pdf"})
            batch = Batch(None, send=lambda **event: None)
            options = {}
            batch.scan([str(folder)], options)
            self.assertEqual(len(batch.rows), 5)
            for row in batch.rows:
                self.assertEqual(row["status"], "ready", row)
                self.assertTrue(row["canClean"])
                self.assertIn(AUTHOR, [x["value"] for x in row["items"] if x["action"] == "clean"])
                self.assertEqual(row["sha"], hashlib.sha256(originals[row["name"]]).hexdigest())
            self.assertIsNone(batch.output)
            batch.clean(str(root))
            self.assertEqual(len(batch.rows), 5)
            outputs = []
            for row in batch.rows:
                with self.subTest(format=row["name"]):
                    original = originals[row["name"]]
                    self.assertEqual((folder / row["name"]).read_bytes(), original)
                    self.assertEqual(row["status"], "cleaned", row)
                    self.assertFalse(row["errors"])
                    self.assertGreaterEqual(row["cleaned"], 1)
                    self.assertEqual(row["layout"], "本机逐页一致")
                    dest = Path(row["dest"])
                    self.assertEqual(dest, batch.output / "已清理文件" / row["name"])
                    self.assertEqual(row["pages"], 1 if dest.suffix in (".xls", ".xlsx") else 2)
                    cleaned = dest.read_bytes()
                    self.assertNotEqual(original, cleaned)
                    if dest.suffix == ".pdf":
                        self.assertEqual(row["cleaned"], 2)
                        with pikepdf.open(dest) as pdf:
                            self.assertNotIn("/Author", pdf.docinfo)
                            self.assertNotIn(b"Second Author", pdf.Root.Metadata.read_bytes())
                    self.assertEqual(parser(dest.suffix).verify(original, cleaned, dest.suffix), [])
                    outputs.append(str(dest))
                    print(dest.suffix, row["cleaned"], "fields,", row["pages"], "pages verified", flush=True)
            self.assertEqual(len(outputs), 5)
            # Scan the actual on-disk copies once more in fresh processes.
            post = Batch(None, send=lambda **event: None)
            post.scan(outputs, options)
            self.assertEqual(len(post.rows), 5)
            for row in post.rows:
                self.assertEqual(row["status"], "unchanged", row)
                self.assertFalse(row["canClean"])
                self.assertFalse(any(x["action"] in ("clean", "review") for x in row["items"]))
                self.assertEqual((folder / row["name"]).read_bytes(), originals[row["name"]])
            post.clean(str(root))
            for row in post.rows:
                self.assertEqual(row["status"], "unchanged", row)
                self.assertEqual(row["layout"], "原样保存，未比对版式")
                self.assertEqual(Path(row["dest"]).read_bytes(),
                                 (batch.output / "已清理文件" / row["name"]).read_bytes())


if __name__ == "__main__":
    unittest.main()
