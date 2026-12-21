"""Review 85 distinct, inline PNGs using the packaged Word verification pipeline.

Run with the release interpreter, or set BID_TEST_DIST_DIR to an extracted
application directory. All fixtures and output are private temporary files.
"""
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZIP_DEFLATED, ZipFile

TESTS = Path(__file__).resolve().parent
DIST = Path(os.getenv("BID_TEST_DIST_DIR", TESTS.parent / "dist" / "BidPrivacy-1.4.2")).resolve()
PYTHON = DIST / "runtime" / "python.exe"
PAGES, PER_PAGE = 17, 5
COUNT = PAGES * PER_PAGE


def picture(index):
    """Unique raster content, no image metadata or external resources."""
    from PIL import Image, ImageDraw

    rng = random.Random(index)
    im = Image.new("RGB", (1200, 300), "#f4f7fa")
    draw = ImageDraw.Draw(im)
    draw.rectangle((0, 0, 1199, 38), fill="#164474")
    draw.text((16, 11), f"Sample {index:02d}", fill="white")
    for x in range(20, 875, 26):
        draw.rectangle((x, rng.randrange(58, 251), x + 17, 279), fill="#4276b1")
    # Give each embedded image a realistically sized, noncompressible region.
    im.paste(Image.frombytes("L", (260, 210), rng.randbytes(260 * 210)), (910, 62))
    buf = BytesIO()
    im.save(buf, format="PNG", compress_level=1)
    return buf.getvalue()


def fixture(path):
    from test_formats import modern_file, relationships, OD

    modern_file(path)
    with ZipFile(path) as z:
        types = z.read("[Content_Types].xml").replace(
            b"</Types>", b'<Default Extension="png" ContentType="image/png"/></Types>')
        root_rels = z.read("_rels/.rels")
        props = z.read("docProps/core.xml")
    entries, paragraphs = [], []
    # Use real drawing references, not orphaned files in the package's media folder.
    for n in range(1, COUNT + 1):
        entries.append((OD + "relationships/image", f"media/image{n}.png"))
        page = "<w:pageBreakBefore/>" if n > 1 and (n - 1) % PER_PAGE == 0 else ""
        paragraphs.append(f"""<w:p><w:pPr>{page}<w:spacing w:before="0" w:after="0"/></w:pPr>
          <w:r><w:drawing><wp:inline>
            <wp:extent cx="4572000" cy="1143000"/><wp:docPr id="{n}" name="Graph {n}"/>
            <a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">
              <pic:pic><pic:nvPicPr><pic:cNvPr id="{n}" name="image{n}.png"/><pic:cNvPicPr/></pic:nvPicPr>
              <pic:blipFill><a:blip r:embed="rId{n}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>
              <pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="4572000" cy="1143000"/></a:xfrm>
              <a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr></pic:pic>
            </a:graphicData></a:graphic>
          </wp:inline></w:drawing></w:r></w:p>""")
    document = f"""<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
        xmlns:r="{OD}relationships"
        xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
        xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
        xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">
        <w:body>{''.join(paragraphs)}<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>
        <w:pgMar w:top="1134" w:right="1134" w:bottom="1134" w:left="1134"
          w:header="560" w:footer="560" w:gutter="0"/></w:sectPr></w:body></w:document>"""
    with ZipFile(path, "w", compression=ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", types)
        z.writestr("_rels/.rels", root_rels)
        z.writestr("docProps/core.xml", props)
        z.writestr("word/document.xml", document)
        z.writestr("word/_rels/document.xml.rels", relationships(*entries))
        for n in range(1, COUNT + 1):
            z.writestr(f"word/media/image{n}.png", picture(n))


class LargeWord(unittest.TestCase):
    def check_image_count(self, row):
        self.assertEqual(row["images"], COUNT)
        field, = (c for c in row["checks"] if c["id"] == "images")
        self.assertEqual(field["state"], "checked", field)
        self.assertIn(str(COUNT), field["label"])

    @unittest.skipUnless(PYTHON.is_file(), "Build the Windows distribution first")
    def test_word_with_eighty_five_images(self):
        if Path(sys.executable).resolve() != PYTHON.resolve() or not sys.flags.isolated:
            subprocess.run([str(PYTHON), "-I", "-B", "-X", "utf8", str(Path(__file__).resolve()), "-v"],
                           cwd=DIST, env=dict(os.environ, BID_TEST_DIST_DIR=str(DIST)),
                           check=True, timeout=650)
            return
        sys.path[:0] = [str(DIST / "app"), str(DIST / "vendor"), str(TESTS)]
        from main import Batch

        with tempfile.TemporaryDirectory(prefix="BP-large-", ignore_cleanup_errors=True) as temp:
            root = Path(temp)
            path = root / "合成文档 85 张图片.docx"
            fixture(path)
            digest = sha256(path.read_bytes()).hexdigest()
            events = []
            batch = Batch(None, send=lambda **e: events.append(e))
            batch.scan([path])
            initial, = batch.rows
            self.assertEqual(initial["status"], "ready", initial)
            self.check_image_count(initial)
            self.assertEqual(initial["sha"], digest)
            batch.clean(root)
            row, = batch.rows
            self.assertEqual(sha256(path.read_bytes()).hexdigest(), digest)
            self.assertEqual(row["status"], "cleaned", row)
            self.assertEqual(row["cleaned"], 2)
            self.check_image_count(row)
            self.assertEqual(row["pages"], PAGES)
            self.assertEqual(row["layout"], "本机逐页一致")
            self.assertFalse(row["errors"])
            self.assertTrue(any(e.get("phase") == "rescan" for e in events))
            details = [e.get("detail", "") for e in events if e["event"] == "progress"]
            exports = [next((i for i, text in enumerate(details) if stage in text), -1)
                       for stage in ("正在生成原件对照页", "正在生成副本对照页")]
            self.assertTrue(0 <= exports[0] < exports[1], details)
            dest = Path(row["dest"])
            self.assertEqual(dest, batch.output / "已清理文件" / path.name)
            self.assertEqual(sha256(dest.read_bytes()).hexdigest(), row["verifiedDigest"])
            with ZipFile(path) as source, ZipFile(dest) as cleaned:
                media = [k for k in source.namelist() if k.startswith("word/media/")]
                self.assertEqual(len(media), COUNT)
                self.assertEqual(len({sha256(source.read(k)).digest() for k in media}), COUNT)
                self.assertEqual(source.namelist(), cleaned.namelist())
                for part in source.namelist():
                    if part != "docProps/core.xml":
                        self.assertEqual(sha256(source.read(part)).digest(), sha256(cleaned.read(part)).digest(), part)
            post = Batch(None, send=lambda **e: None)
            post.scan([dest])
            saved, = post.rows
            self.assertEqual(saved["status"], "unchanged", saved)
            self.check_image_count(saved)
            print(f"{path.stat().st_size:,} bytes, {COUNT} PNGs, {PAGES} pages verified", flush=True)


if __name__ == "__main__":
    unittest.main()
