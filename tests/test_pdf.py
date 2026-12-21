"""Synthetic, in-memory fixtures only. No Acrobat, Office or external files."""
import io
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "app"), str(ROOT / "vendor")]

import pikepdf as pdf
from PIL import Image
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas

import portable_pdf as mod
from scan_context import Context


def document(author="张明远", title="Quotation", pages=1, form=False, images=False):
    buf = io.BytesIO()
    c = Canvas(buf, pagesize=(320, 420), invariant=True)
    c.setAuthor(author)
    c.setTitle("Business content")
    for n in range(pages):
        c.drawString(20, 375, f"{title} {n + 1} info@example.org")
        if form and n == 0:
            c.acroForm.textfield(name="Quote", value="000123.50", x=20, y=180, width=200)
        if images:
            source = Image.new("RGB", (64, 48), "white")
            data = io.BytesIO()
            exif = Image.Exif()
            exif[315] = "Photo Author"
            source.save(data, "JPEG", exif=exif)
            c.drawImage(ImageReader(data), 15, 255)
            c.drawInlineImage(source, 120, 255)
        c.showPage()
    c.save()
    return buf.getvalue()


def change(data, edit, **kwargs):
    buf = io.BytesIO()
    with pdf.open(io.BytesIO(data)) as doc:
        edit(doc)
        doc.save(buf, fix_metadata_version=False, **kwargs)
    return buf.getvalue()


def incremental(data):
    with pdf.open(io.BytesIO(data)) as doc:
        index, gen = doc.docinfo.objgen
        root, rootgen = doc.Root.objgen
        size = doc.trailer.Size
    prev = int(re.findall(rb"startxref\s+(\d+)", data)[-1])
    obj = f"{index} {gen} obj\n<< /Author (Current author) >>\nendobj\n".encode()
    trailer = (f"xref\n{index} 1\n{len(data):010} {gen:05} n \n"
               f"trailer\n<< /Size {size} /Prev {prev} /Root {root} {rootgen} R "
               f"/Info {index} {gen} R >>\nstartxref\n{len(data) + len(obj)}\n%%EOF\n")
    return data + obj + trailer.encode()


def inspect(data):
    ctx = Context({})
    mod.analyze(data, ".pdf", ctx)
    return ctx


def author_packet(field):
    def edit(doc):
        payload = f"""<x:xmpmeta xmlns:x="adobe:ns:meta/">
          <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
                   xmlns:dc="http://purl.org/dc/elements/1.1/"
                   xmlns:pdf="http://ns.adobe.com/pdf/1.3/">
            <rdf:Description rdf:about="">
              {field}
              <dc:title xml:lang="zh-CN">Keep this title</dc:title>
            </rdf:Description>
          </rdf:RDF></x:xmpmeta>""".encode()
        doc.Root.Metadata = doc.make_stream(payload, Type=pdf.Name.Metadata, Subtype=pdf.Name.XML)
    return change(document(), edit)


class PdfTests(unittest.TestCase):
    def read_only(self, raw):
        ctx = inspect(raw)
        self.assertTrue(ctx.blocks, ctx.items)
        self.assertFalse(any(x["action"] == "clean" for x in ctx.items))
        with self.assertRaises((ValueError, pdf.PdfError)):
            mod.clean(raw, ".pdf", ctx)
        return ctx

    def test_info_literal_and_exact_pixel_check(self):
        for name in ("Alex (QA)\\Sales", "张明远", "écolier"):
            with self.subTest(name=name):
                src = document(name, pages=2)
                ctx = inspect(src)
                self.assertFalse(ctx.blocks)
                self.assertIn(name, [x["value"] for x in ctx.items if x["action"] == "clean"])
                self.assertNotIn("info@example.org", [x["value"] for x in ctx.items])
                out = mod.clean(src, ".pdf", ctx)
                self.assertEqual(len(src), len(out))
                seen = []
                self.assertEqual(mod.verify(src, out, ".pdf", lambda i, n: seen.append((i, n))), [])
                self.assertEqual(seen, [(1, 2), (2, 2)])
                self.assertEqual(out, mod.clean(out, ".pdf", ctx))
                self.assertNotIn(b"/Author", out)
                self.assertTrue(mod.verify(src, src, ".pdf"))

    def test_several_independent_info_values_are_removed_together(self):
        values = {"/UserName": "S.User", "/LastModifiedBy": "上次修改者", "/Company": "示例工程有限公司",
                  "/Manager": "Test Manager", "/Email": "qa@example.org", "/LastSavedBy": "J. Li",
                  "/AuthorName": "Alice", "/UserEmail": "test@example.net"}
        def edit(doc):
            for name, value in values.items():
                doc.docinfo[name] = value
            doc.docinfo["/Creator"] = "Document Editor 3.0"
            doc.docinfo["/Title"] = "Quoted business title"
            doc.docinfo["/CustomProject"] = "Keep project"
        for mode in (pdf.ObjectStreamMode.disable, pdf.ObjectStreamMode.generate):
            with self.subTest(mode=mode):
                raw = change(document("Lead Author"),edit, object_stream_mode=mode)
                ctx = inspect(raw)
                self.assertFalse(ctx.blocks, ctx.blocks)
                self.assertFalse(any(i["action"] == "review" for i in ctx.items), ctx.items)
                selected = [i["value"] for i in ctx.items if i["action"]=="clean"]
                self.assertCountEqual(selected, list(values.values()) + ["Lead Author"])
                out = mod.clean(raw, ".pdf", ctx)
                self.assertEqual(len(raw), len(out))
                self.assertEqual(mod.verify(raw,out,".pdf"),[])
                self.assertEqual(out, mod.clean(out, ".pdf", ctx))
                with mod._open(raw) as before, mod._open(out) as after:
                    self.assertEqual(before.trailer.ID.unparse(),after.trailer.ID.unparse())
                    self.assertEqual(before.pages[0].Contents.read_raw_bytes(),
                                     after.pages[0].Contents.read_raw_bytes())
                    for key in (*values,"/Author"):
                        self.assertNotIn(key,after.docinfo)
                    for key in ["/Creator","/Title","/Producer","/CustomProject"]:
                        self.assertEqual(bytes(before.docinfo[key]), bytes(after.docinfo[key]))
                if mode==pdf.ObjectStreamMode.disable:
                    self.assertTrue(mod.verify(raw,out.replace(b"Keep project",b"Lost project"),".pdf"))

    def test_document_pdfx_is_scoped_to_plain_properties(self):
        def edit(doc):
            del doc.docinfo["/Author"]
            payload = b"""<x:xmpmeta xmlns:x="adobe:ns:meta/">
              <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
                       xmlns:p="http://ns.adobe.com/pdfx/1.3/" xmlns:alt="urn:custom">
                <rdf:Description rdf:about="" p:UserName="Writer A" p:Company="Test Group">
                  <p:LastModifiedBy>Writer B</p:LastModifiedBy>
                  <p:Manager>Creator C</p:Manager><p:Email>writer@example.org</p:Email>
                  <p:hdid>device-identifier-kept</p:hdid>
                  <alt:Manager>Unverified field</alt:Manager>
                  <p:ContractNumber>C00081</p:ContractNumber>
                </rdf:Description>
                <rdf:Description rdf:about="urn:external:asset" p:UserName="Resource owner"/>
              </rdf:RDF></x:xmpmeta>"""
            doc.Root.Metadata = doc.make_stream(payload,Type=pdf.Name.Metadata,Subtype=pdf.Name.XML)
        raw=change(document(),edit)
        ctx=inspect(raw)
        clean=[i["value"] for i in ctx.items if i["action"]=="clean"]
        self.assertCountEqual(clean,["Writer A","Test Group","Writer B","Creator C","writer@example.org"])
        review={i["value"] for i in ctx.items if i["action"]=="review"}
        self.assertTrue({"device-identifier-kept","Unverified field","Resource owner"}<=review)
        self.assertTrue(set(clean).isdisjoint(review))
        result=mod.clean(raw,".pdf",ctx)
        self.assertEqual(mod.verify(raw,result,".pdf"),[])
        with mod._open(result) as checked:
            packet=checked.Root.Metadata.read_bytes()
            self.assertTrue(all(x.encode() not in packet for x in clean))
            self.assertTrue(all(x.encode() in packet for x in (*review,"C00081")))
        self.assertFalse(any(i["action"]=="clean" for i in inspect(result).items))

    def test_protected_info_values_and_shared_info_stay_read_only(self):
        for key,value in [
                ("/Company","投标人：示例企业"),("/Manager","hdid:37c"),
                ("/UserName","平台校验记录"),("/Email","unsupported.rtf"),
                ("/LastModifiedBy","192.0.2.7"),("/Manager","2001:db8::1"),
                ("/UserName","0011.AABB.32C1"),("/UserName",pdf.Name("/User")),
                ("/LastSavedBy",pdf.Array(["nested","structure"]))]:
            with self.subTest(key=key,value=str(value)):
                self.read_only(change(document(),lambda d:d.docinfo.__setitem__(key,value)))
        def share(doc):
            doc.docinfo["/Company"]="Fixture"
            doc.Root.HiddenRefs=pdf.Array([pdf.Array([doc.docinfo])])
        self.read_only(change(document(),share))

    def test_mixed_info_keeps_identifiers_and_metadata_containing_links(self):
        def edit(doc):
            doc.docinfo["/UserName"]="local-writer"
            doc.docinfo["/userId"]="account-marker"
            doc.docinfo["/hdid"]="unclassified-device-value"
            doc.docinfo["/CompanyID"]="organization-key"
            doc.docinfo["/ApproverEmail"]="workflow@example.org"
            doc.docinfo["/URL"]="https://example.org/reader"
            doc.docinfo["/LegalCompany"]="Legal wording"
        raw=change(document(),edit)
        ctx=inspect(raw)
        self.assertEqual({i["value"] for i in ctx.items if i["action"]=="clean"},
                         {"local-writer","张明远"})
        result=mod.clean(raw,".pdf",ctx)
        self.assertEqual(mod.verify(raw,result,".pdf"),[])
        with mod._open(raw) as before,mod._open(result) as after:
            self.assertEqual(after.trailer.ID.unparse(),before.trailer.ID.unparse())
            for key in ("/userId","/hdid","/CompanyID","/ApproverEmail","/URL","/LegalCompany"):
                self.assertEqual(bytes(before.docinfo[key]),bytes(after.docinfo[key]))
        self.assertFalse(any(i["action"]=="clean" for i in inspect(result).items))

    def test_xmp_plain_authors_with_language_and_whitespace(self):
        for field in (
            '<pdf:Author xml:lang="zh-CN">Writer A</pdf:Author>',
            '<dc:creator><rdf:Seq><rdf:li xml:space="preserve">Writer A</rdf:li></rdf:Seq></dc:creator>',
            '<dc:creator><rdf:Seq><rdf:li xml:lang="zh-Hans-CN" xml:space="default">'
            'Writer A</rdf:li></rdf:Seq></dc:creator>',
        ):
            with self.subTest(field=field):
                src = author_packet(field)
                ctx = inspect(src)
                self.assertEqual({r["value"] for r in ctx.items if r["action"] == "clean"},
                                 {"张明远", "Writer A"})
                result = mod.clean(src, ".pdf", ctx)
                self.assertEqual(mod.verify(src, result, ".pdf"), [])
                with mod._open(result) as checked:
                    self.assertNotIn("/Author", checked.docinfo)
                    packet = checked.Root.Metadata.read_bytes()
                    self.assertNotIn(b"Writer A", packet)
                    self.assertIn(b'<dc:title xml:lang="zh-CN">Keep this title</dc:title>', packet)
                post = inspect(result)
                self.assertFalse(post.blocks or post.unknown)
                self.assertFalse(any(r["action"] == "clean" for r in post.items))

    def test_xmp_linked_or_complex_authors_stay_read_only(self):
        for item in (
            '<rdf:li xml:lang="en" rdf:resource="urn:other">Writer A</rdf:li>',
            '<rdf:li xml:lang="en"><rdf:value>Writer A</rdf:value></rdf:li>',
            '<rdf:li xml:space="keep">Writer A</rdf:li>',
            '<rdf:li xml:lang="invalid language">Writer A</rdf:li>',
            '<rdf:li custom="extra">Writer A</rdf:li>',
        ):
            with self.subTest(item=item):
                self.read_only(author_packet(f"<dc:creator><rdf:Seq>{item}</rdf:Seq></dc:creator>"))
        self.read_only(author_packet('<pdf:Author xml:lang="en" rdf:resource="urn:other"/>'))

    def test_preserve_xmp_other_properties_and_ids(self):
        def xmp(doc):
            doc.docinfo["/PlatformID"] = "record-271828"
            with doc.open_metadata(set_pikepdf_as_editor=False, update_docinfo=False) as md:
                md["dc:creator"] = ["王甲", "Author B"]
                md["dc:title"] = "Technical report"
                md["xmp:CreatorTool"] = "Original Writer"
        src = change(document(), xmp)
        ctx = inspect(src)
        self.assertFalse(ctx.blocks, ctx.blocks)
        self.assertEqual({x["value"] for x in ctx.items if x["action"] == "clean"},
                         {"张明远", "王甲", "Author B"})
        out = mod.clean(src, ".pdf", ctx)
        self.assertEqual(mod.verify(src, out, ".pdf"), [])
        with pdf.open(io.BytesIO(src)) as a, pdf.open(io.BytesIO(out)) as b:
            self.assertEqual(a.trailer.ID.unparse(), b.trailer.ID.unparse())
            self.assertEqual(str(b.docinfo.PlatformID), "record-271828")
            packet = b.Root.Metadata.read_bytes()
            self.assertNotIn(b"Author B", packet)
            self.assertIn(b"Original Writer", packet)
            self.assertIn(b"Technical report", packet)
        self.assertTrue(mod.verify(src, out.replace(b"record-271828", b"record-271829"), ".pdf"))

    def test_forms_layers_annotations_and_nested_pdf(self):
        inner = document("Embedded Author")

        def edit(doc):
            doc.attachments["annex.pdf"] = inner
            layer = doc.make_indirect(pdf.Dictionary(Type=pdf.Name.OCG, Name="Protected layer"))
            doc.Root.OCProperties = pdf.Dictionary(OCGs=[layer], D=pdf.Dictionary(OFF=[layer]))
            doc.pages[0].Annots.append(doc.make_indirect(pdf.Dictionary(
                Type=pdf.Name.Annot, Subtype=pdf.Name.Text, T="Reviewer", Contents="Note",
                Rect=[20, 10, 50, 50])))
        src = change(document(form=True), edit)
        ctx = inspect(src)
        self.assertFalse(ctx.blocks, ctx.blocks)
        self.assertEqual(ctx.nested, 1)
        values = {x["value"]: x for x in ctx.items}
        for val in ["Embedded Author", "Reviewer", "Protected layer"]:
            self.assertIn(val, values)
        self.assertTrue({"Quote", "000123.50", "Note"}.isdisjoint(values))
        self.assertEqual(values["Embedded Author"]["action"], "review")
        self.assertIn("annex.pdf", values["Embedded Author"]["where"])
        out = mod.clean(src, ".pdf", ctx)
        self.assertEqual(mod.verify(src, out, ".pdf"), [])
        with pdf.open(io.BytesIO(out)) as doc:
            self.assertEqual(doc.attachments["annex.pdf"].get_file().read_bytes(), inner)
        for old, new in [(b"000123.50", b"000123.51"), (b"Protected layer", b"Different layer")]:
            self.assertIn(old, out)
            self.assertTrue(mod.verify(src, out.replace(old, new), ".pdf"))

    def test_images_on_page_with_text(self):
        ctx = inspect(document(images=True))
        self.assertFalse(ctx.unknown, ctx.unknown)
        self.assertEqual(ctx.assets, 2)
        self.assertTrue(any(x["value"] == "Photo Author" for x in ctx.items), ctx.items)

    def test_raw_jpeg_exif_survives_a_pdf_color_transform(self):
        image = io.BytesIO()
        exif = Image.Exif()
        exif[315] = "Stored EXIF artist"
        Image.new("RGB", (8, 8), "red").save(image, format="JPEG", exif=exif)
        def edit(doc):
            photo = doc.make_stream(image.getvalue(), Type=pdf.Name.XObject,
                Subtype=pdf.Name.Image, Width=8, Height=8, ColorSpace=pdf.Name.DeviceRGB,
                BitsPerComponent=8, Filter=pdf.Name.DCTDecode,
                DecodeParms=pdf.Dictionary(ColorTransform=0))
            # This unused image may not be drawn on the page at all.
            doc.pages[0].obj.Resources.XObject = pdf.Dictionary(StoredPhoto=photo)
        raw = change(document(), edit)
        ctx = inspect(raw)
        self.assertEqual(ctx.assets, 1)
        self.assertFalse(ctx.unknown, ctx.unknown)
        self.assertIn("Stored EXIF artist", {i["value"] for i in ctx.items if i["action"] == "review"})
        out = mod.clean(raw, ".pdf", ctx)
        self.assertIn(image.getvalue(), out)
        self.assertFalse(mod.verify(raw, out, ".pdf"))

    def test_file_specification_alternates_are_all_checked_without_opening(self):
        paths = {"/F": r"C:\Users\Fixture-User\part.pdf", "/Unix": "/home/editor/test.pdf",
                 "/DOS": r"D:\project\source.pdf"}
        def edit(doc):
            doc.attachments["annex.pdf"] = document("Nested")
            filespec = doc.attachments["annex.pdf"].obj
            for key, value in paths.items():
                filespec[key] = value
            doc.Root.PieceInfo = pdf.Dictionary(SourcePath=r"E:\team\reviewer\project.docx")
            doc.docinfo["/TemplatePath"] = "F%3A%5Ctemplate%5Csource.dotx"
        src = change(document(), edit)
        with patch.object(Path, "open", side_effect=AssertionError("Do not open file specs")):
            ctx = inspect(src)
        self.assertFalse(ctx.unknown, ctx.unknown)
        self.assertEqual(ctx.nested, 1)
        review = {i["value"] for i in ctx.items if i["action"] == "review"}
        self.assertTrue(set(paths.values()) | {"Nested", "F%3A%5Ctemplate%5Csource.dotx",
                        r"E:\team\reviewer\project.docx"} <= review, ctx.items)
        out = mod.clean(src, ".pdf", ctx)
        with mod._open(out) as doc:
            fs = doc.attachments["annex.pdf"].obj
            for key, value in paths.items():
                self.assertEqual(str(fs[key]), value)
        self.assertFalse(mod.verify(src, out, ".pdf"))

    def test_only_plain_signature_attributes_are_reported(self):
        def edit(doc):
            doc.Root.Example = pdf.Dictionary(Type=pdf.Name.Sig, Name="Demo Signer",
                ContactInfo="qa@example.test", Location="Example City", Contents=b"hidden-payload",
                Reason="hidden-reason")
            doc.Root.ExampleOther = pdf.Dictionary(Name="unrelated-name", Location="unrelated-location")
        ctx = self.read_only(change(document(), edit))
        found = {i["value"] for i in ctx.items if i["kind"].startswith("PDF 签名")}
        self.assertEqual(found, {"Demo Signer", "qa@example.test", "Example City"})
        for text in ("hidden-payload", "hidden-reason", "unrelated-name", "unrelated-location"):
            self.assertNotIn(text, str(ctx.items))

    def test_linked_xmp_without_required_type_and_qualified_identity(self):
        packet = b"""<x:xmpmeta xmlns:x="adobe:ns:meta/">
            <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
              <rdf:Description xmlns:ex="urn:metadata-test" ex:hdid="page-marker"
                ex:BodySerialNumber="camera-id" ex:GPSLongitude="test-longitude"
                xmlns:dc="http://purl.org/dc/elements/1.1/">
                  <dc:creator rdf:resource="urn:profile:owner"/>
                  <ex:Author rdf:parseType="Resource"><rdf:value>page-author</rdf:value></ex:Author>
              </rdf:Description>
            </rdf:RDF></x:xmpmeta>"""
        def edit(doc):
            stream = doc.make_stream(packet, Subtype=pdf.Name.XML)
            doc.pages[0].obj.Metadata = stream
            doc.pages[0].obj.Other = pdf.Dictionary(Metadata=stream)
            # Ordinary XML streams without a metadata declaration are out of scope.
            doc.Root.Unrelated = doc.make_stream(packet.replace(b"page-marker", b"ignored-id"),
                                                  Subtype=pdf.Name.XML)
        raw = change(document(), edit)
        ctx = inspect(raw)
        self.assertFalse(ctx.unknown, ctx.unknown)
        review = [i for i in ctx.items if i["action"] == "review"]
        self.assertCountEqual([i["value"] for i in review], ["page-marker", "camera-id",
                              "test-longitude", "urn:profile:owner", "page-author"])
        self.assertTrue(all("第 1 页" in i["where"] and "XMP" in i["where"] for i in review))
        self.assertNotIn("ignored-id", str(ctx.items))
        out = mod.clean(raw, ".pdf", ctx)
        self.assertFalse(mod.verify(raw, out, ".pdf"))
        with mod._open(out) as checked:
            self.assertEqual(checked.pages[0].obj.Metadata.read_bytes(), packet)

    def test_unrecognized_or_unreadable_additional_metadata_is_not_a_pass(self):
        for obj in (lambda d: d.make_stream(b"<invalid", Subtype=pdf.Name.XML),
                    lambda d: d.make_stream(b"binary", Type=pdf.Name.Metadata, Subtype=pdf.Name.Other),
                    lambda d: pdf.Dictionary(NotAStream="unknown-format")):
            raw = change(document(), lambda d: d.pages[0].obj.__setitem__("/Metadata", obj(d)))
            ctx = inspect(raw)
            self.assertTrue(ctx.unknown, ctx.items)
            self.assertTrue(ctx.blocks)
            with self.assertRaises(ValueError):
                mod.clean(raw, ".pdf", ctx)

    def test_compare_pages_only_and_incomplete_input(self):
        first = document("A")
        self.assertEqual(mod.compare_pages(first, document("B")), [])
        self.assertTrue(mod.compare_pages(first, document("A", "Change")))
        self.assertTrue(mod.compare_pages(first, document(pages=2)))
        self.assertTrue(mod.compare_pages(first, b"bad"))
        self.assertTrue(inspect(first[:70]).unknown)

    def test_signatures_encryption_script_and_device_marker_are_protected(self):
        src = document()
        for key, val in [
            ("/Perms", pdf.Dictionary(DocMDP=pdf.Dictionary(Type=pdf.Name.Sig))),
            ("/AcroForm", pdf.Dictionary(Fields=[pdf.Dictionary(FT=pdf.Name.Sig)])),
            ("/OpenAction", pdf.Dictionary(S=pdf.Name.JavaScript, JS="void(0)")),
            ("/Unknown", pdf.Dictionary(ByteRange=[0, 12, 20, 46])),
        ]:
            with self.subTest(key=key):
                self.read_only(change(src, lambda d: d.Root.__setitem__(key, val)))
        for pwd in ("", "open"):
            data = change(src, lambda _: None, encryption=pdf.Encryption(owner="owner", user=pwd))
            self.assertTrue(any("加密" in r for r in self.read_only(data).blocks))
        self.read_only(document("制作机器码 123456"))

    def test_history_is_reported_and_never_rewritten(self):
        ctx = self.read_only(incremental(document("Old author")))
        self.assertTrue(any("增量" in r for r in ctx.blocks))
        self.assertIn("Current author", [x["value"] for x in ctx.items])
        self.assertTrue(any(x["value"] == "Old author" and "历史版本 1" in x["where"]
                            for x in ctx.items))

    def test_unreadable_metadata_is_not_cleaned(self):
        def broken(doc):
            doc.Root.Metadata = doc.make_stream(b"<invalid", Type=pdf.Name.Metadata,
                                                Subtype=pdf.Name.XML)
        self.assertTrue(self.read_only(change(document(), broken)).unknown)

    def test_embedded_raw_pdf_is_not_a_previous_revision(self):
        inner = document("Separate author")
        raw = change(document(), lambda doc: doc.attachments.__setitem__("detail.pdf", inner),
                     compress_streams=False)
        self.assertIn(inner, raw)
        ctx = inspect(raw)
        self.assertEqual(ctx.nested, 1)
        self.assertFalse(ctx.blocks, ctx.blocks)
        self.assertFalse(any(r["kind"] == "PDF 增量历史" for r in ctx.items))
        result = mod.clean(raw, ".pdf", ctx)
        self.assertIn(inner, result)
        self.assertEqual(mod.verify(raw, result, ".pdf"), [])

    def test_compressed_info_retains_object_stream_peers(self):
        raw = change(document(form=True), lambda _: None,
                     object_stream_mode=pdf.ObjectStreamMode.generate)
        ctx = inspect(raw)
        self.assertFalse(ctx.blocks, ctx.blocks)
        result = mod.clean(raw, ".pdf", ctx)
        self.assertEqual(mod.verify(raw, result, ".pdf"), [])
        with pdf.open(io.BytesIO(raw)) as src, pdf.open(io.BytesIO(result)) as dst:
            number = src.get_xref_table()[src.docinfo.objgen].obj_stream_number
            self.assertNotIn("/Author", dst.docinfo)
            old = src.get_object(number, 0).read_bytes()
            new = dst.get_object(number, 0).read_bytes()
            marker = b"/Author " + src.docinfo.Author.unparse()
            self.assertIn(marker, old)
            self.assertEqual(old.replace(marker, b" " * len(marker), 1), new)

    def test_software_version_is_not_network_address(self):
        original = "LibreOffice 26.2.3.2 (X86_64) 192.0.2.42"
        raw = change(document(), lambda d: d.docinfo.__setitem__("/Producer", original))
        items = inspect(raw).items
        self.assertIn(original, [r["value"] for r in items])
        self.assertEqual(["192.0.2.42"], [r["value"] for r in items if "IP" in r["kind"]])

    def test_never_extract_or_index_document_text(self):
        def edit(doc):
            page = doc.pages[0]
            widget = page.Annots[0]
            widget.T = "192.0.2.5"
            widget.V = "192.0.2.6"
            widget.DV = "192.0.2.7"
            widget.TU = "192.0.2.8"
            page.Annots.append(doc.make_indirect(pdf.Dictionary(
                Type=pdf.Name.Annot, Subtype=pdf.Name.Text, T="Reviewer",
                Contents="192.0.2.2", Subj="192.0.2.3", RC="<p>192.0.2.4</p>",
                Rect=[20, 10, 50, 50])))
            page.PieceInfo = pdf.Dictionary(ActualText="192.0.2.9", Alt="192.0.2.10",
                                            Title="192.0.2.11", Unknown="192.0.2.12")
        src = change(document(title="192.0.2.1 02:00:00:00:00:01", form=True), edit)
        with patch.object(mod.pdfium.PdfPage, "get_textpage",
                          side_effect=AssertionError("No page text extraction")) as textpage:
            ctx = Context({})
            with patch.object(ctx, "text", wraps=ctx.text) as calls:
                mod.analyze(src, ".pdf", ctx)
            self.assertFalse(ctx.blocks, ctx.blocks)
            self.assertFalse(ctx.unknown, ctx.unknown)
            for payload in (str(ctx.items), str(calls.call_args_list)):
                self.assertNotIn("192.0.2.", payload)
                self.assertNotIn("02:00:00:00:00:01", payload)
                self.assertNotIn("info@example.org", payload)
            self.assertIn("Reviewer", {x["value"] for x in ctx.items})
            out = mod.clean(src, ".pdf", ctx)
            self.assertEqual(mod.verify(src, out, ".pdf"), [])
            textpage.assert_not_called()

    def test_origin_signals_in_metadata_are_still_checked(self):
        def edit(doc):
            doc.docinfo["/SourceIP"] = "source 192.0.2.21"
            doc.Root.URI = pdf.Dictionary(Base="https://192.0.2.22/")
            doc.Root.Private = pdf.Dictionary(MACAddress="02:00:00:00:00:24")
            doc.pages[0].Annots = [doc.make_indirect(pdf.Dictionary(
                Type=pdf.Name.Annot, Subtype=pdf.Name.Link,
                A=pdf.Dictionary(S=pdf.Name.URI, URI="https://192.0.2.23/path"),
                Rect=[20, 10, 50, 50]))]
            with doc.open_metadata(set_pikepdf_as_editor=False, update_docinfo=False) as md:
                md["dc:creator"] = ["source 192.0.2.25"]
                md["dc:title"] = "metadata title 192.0.2.26"
        raw = change(document("source 192.0.2.20", title="192.0.2.99"), edit)
        ctx = self.read_only(raw)
        ips = {x["value"] for x in ctx.items if x["kind"] == "疑似 IP 地址"}
        self.assertEqual(ips, {"192.0.2." + str(i) for i in (20, 21, 22, 23, 25, 26)})
        self.assertIn("02:00:00:00:00:24", [r["value"] for r in ctx.items if "MAC" in r["kind"]])

    def test_explicit_identifier_keys_in_info_and_private_objects(self):
        def edit(doc):
            doc.docinfo["/userId"] = "00000910"
            doc.docinfo["/custom:HDID"] = "legacy-id"
            doc.Root.PieceInfo = pdf.Dictionary(Private=pdf.Dictionary(
                providerUserId="group-019", device_id=790, hardwareId=pdf.Name("/unit")))
            doc.pages[0].obj["/Vendor"] = pdf.Dictionary(hdid=["one", "two"])
            doc.pages[0].obj["/VendorExtra"] = pdf.Dictionary(ID="ordinary-object-id",
                DocumentID="document-only", instanceID="instance-only", authorId="author-index")
        src = change(document(), edit, object_stream_mode=pdf.ObjectStreamMode.generate)
        ctx = inspect(src)
        self.assertFalse(ctx.unknown, ctx.unknown)
        ids = {r["value"]: r for r in ctx.items if r["action"] == "review"}
        self.assertEqual(set(ids), {"00000910", "legacy-id", "group-019", "790", "/unit", "one", "two"})
        self.assertIn("userId", ids["00000910"]["kind"])
        self.assertIn("hdid", ids["legacy-id"]["kind"])
        self.assertIn("/custom:HDID", ids["legacy-id"]["where"])
        self.assertIn("/PieceInfo /Private", ids["group-019"]["where"])
        self.assertIn("第 1 页 /Vendor", ids["two"]["where"])
        self.assertNotEqual(ids["one"]["where"], ids["two"]["where"])
        for marker in ("ordinary-object-id", "document-only", "instance-only", "author-index"):
            self.assertNotIn(marker, str(ctx.items))

    def test_xmp_named_attributes_resources_and_sequences(self):
        def edit(doc):
            payload = b"""<x:xmpmeta xmlns:x="adobe:ns:meta/">
              <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
                <rdf:Description rdf:about="" xmlns:ex="urn:test:metadata"
                         ex:userId="account-007" ex:DocumentID="doc-ident">
                  <ex:hdid>field-009</ex:hdid>
                  <ex:deviceId rdf:resource="urn:sample:10"/>
                  <ex:providerUserId><rdf:Seq><rdf:li>group-012</rdf:li></rdf:Seq></ex:providerUserId>
                  <ex:machineId rdf:parseType="Resource"><rdf:value>pc-013</rdf:value></ex:machineId>
                </rdf:Description>
              </rdf:RDF></x:xmpmeta>"""
            doc.Root.Metadata = doc.make_stream(payload, Type=pdf.Name.Metadata, Subtype=pdf.Name.XML)
            page_meta = payload.replace(b'account-007', b'page-user')
            doc.pages[0].obj.Metadata = doc.make_stream(page_meta, Type=pdf.Name.Metadata, Subtype=pdf.Name.XML)
        ctx = inspect(change(document(), edit))
        self.assertFalse(ctx.unknown, ctx.unknown)
        records = [r for r in ctx.items if r["action"] == "review"]
        self.assertEqual(len(records), 10, records)
        self.assertEqual({r["value"] for r in records}, {
            "account-007","field-009","urn:sample:10","group-012","pc-013","page-user"})
        self.assertTrue(all("XMP" in r["where"] for r in records))
        self.assertTrue(any("@userId" in r["where"] for r in records))
        self.assertTrue(any("ex:hdid" in r["where"] for r in records))
        self.assertTrue(any("hdid" in r["kind"] and "field-009" == r["value"] for r in records))
        self.assertTrue(any("providerUserId" in r["kind"] and "group-012" == r["value"] for r in records))

    def test_explicit_identifiers_in_author_history_and_attachments(self):
        for value in ("userId=key-003", "hdid:legacy", "providerUserId%3Dlegacy"):
            with self.subTest(author=value):
                self.read_only(document(value))
        inner = change(document(),lambda doc:doc.docinfo.__setitem__("/HDID","old-record"))
        prior = incremental(inner)
        raw = change(document(),lambda doc: doc.attachments.__setitem__("previous.pdf", prior))
        records = [r for r in inspect(raw).items if r["value"] == "old-record"]
        self.assertEqual(len(records), 1, records)
        self.assertIn("previous.pdf", records[0]["where"])
        self.assertIn("历史版本 1", records[0]["where"])
        self.assertEqual(records[0]["action"], "review")

    def test_ids_in_form_values_or_comments_do_not_trigger(self):
        def edit(doc):
            widget = doc.pages[0].Annots[0]
            widget.T = "userId"
            widget.V = "hdid=field-value"
            widget.DV = "userId=field-default"
            doc.pages[0].Annots.append(doc.make_indirect(pdf.Dictionary(
                Type=pdf.Name.Annot, Subtype=pdf.Name.Text,
                Contents="hdid=comment-only", Rect=[20,10,50,50])))
        ctx = inspect(change(document(form=True,title="hdid=body-only"), edit))
        self.assertFalse(any(r["action"] == "review" for r in ctx.items),ctx.items)
        for val in ("field-value", "field-default", "comment-only", "body-only"):
            self.assertNotIn(val,str(ctx.items))


if __name__ == "__main__":
    unittest.main()
