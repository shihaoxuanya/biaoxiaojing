"""Only synthetic image bytes. Verify payload, rendering and preservation boundaries."""
from io import BytesIO
import os
from pathlib import Path
import struct
import sys
import unittest
from unittest.mock import patch
import zlib

PROJECT = Path(__file__).resolve().parents[1]
ROOT = PROJECT / "dist/BidPrivacy-1.4.2" if os.environ.get("BID_TEST_DIST") == "1" else PROJECT
sys.path[:0] = [str(ROOT / "app"), str(ROOT / "vendor")]
from PIL import Image, ImageOps, PngImagePlugin
from PIL.TiffImagePlugin import IFDRational as R
from image_privacy import cleaned_image

XMP = (b'<x:xmpmeta xmlns:x="adobe:ns:meta/" xmlns:test="urn:test">'
       b'<test:Origin>Company-Record</test:Origin></x:xmpmeta>')
FORMAT = ("JPEG", "PNG")


def sample(fmt, tags=None, **options):
    buf = BytesIO()
    im = Image.new("RGB", (69, 51))
    for y in range(im.height):
        for x in range(im.width):
            im.putpixel((x, y), (x*3, y*5, (x*y) % 251))
    if tags:
        exif = Image.Exif()
        for tag, value in tags.items():
            exif[tag] = value
        options["exif"] = exif
    im.save(buf, fmt, dpi=(150, 220), icc_profile=b"FixtureICC" * 10, **options)
    return buf.getvalue()


def png_parts(data):
    pos = 8
    while pos < len(data):
        size, kind = struct.unpack_from(">I4s", data, pos)
        end = pos + 12 + size
        if zlib.crc32(data[pos+4:end-4]) != int.from_bytes(data[end-4:end], "big"):
            raise ValueError("Bad PNG CRC")
        yield kind, data[pos:end]
        pos = end


def rendered(data):
    with Image.open(BytesIO(data)) as im:
        im.load()
        oriented = ImageOps.exif_transpose(im)
        return (im.mode, im.size, im.info.get("dpi"), im.info.get("icc_profile"),
                im.getexif().get(274), im.tobytes(), oriented.size, oriented.tobytes())


class ImagePrivacy(unittest.TestCase):
    def verified(self, data):
        after = cleaned_image(data)
        self.assertTrue(after != data)
        self.assertEqual(rendered(data), rendered(after))
        self.assertEqual(cleaned_image(after), after)
        if data.startswith(b"\xff\xd8"):
            self.assertEqual(len(data), len(after))
            start = data.index(b"\xff\xda")
            self.assertEqual(after[start:], data[start:])
        else:
            structural = {b"eXIf", b"iTXt", b"tEXt", b"zTXt"}
            self.assertEqual([b for c,b in png_parts(data) if c not in structural],
                             [b for c,b in png_parts(after) if c not in structural])
        return after

    def test_camera_author_gps_and_nested_exif(self):
        gps = {0: b"\x02\x03\x00\x00", 1:"N", 2: (R(30), R(23), R(45, 2)), 3:"E",
               4: (R(111), R(52), R(11)), 18:"ExampleDatum"}
        private = {42032:"TestOwner", 42033:"UniqueBodySerial", 42037:"UniqueLensSerial",
                   37510:b"ASCII\x00\x00\x00PrivateComment", 36867:"2025:01:01 08:12:23"}
        for fmt in FORMAT:
            with self.subTest(fmt=fmt):
                tags = {271:"DummyMaker", 272:"DummyModel", 315:"DummyArtist", 274:6,
                        282:R(150), 283:R(220), 296:2, 34853:gps, 34665:private, 33432:"ExampleRights",
                        305:"ExampleSoftware", 270:"OriginalDescription", 65001:"VendorPrivate"}
                data = sample(fmt, tags, progressive=True)
                after = self.verified(data)
                for value in (b"DummyMaker", b"DummyModel", b"DummyArtist", b"ExampleDatum", b"TestOwner",
                              b"UniqueBodySerial", b"UniqueLensSerial", b"PrivateComment"):
                    self.assertIn(value, data)
                    self.assertNotIn(value, after)
                with Image.open(BytesIO(after)) as im:
                    ex = im.getexif()
                    for k in (274, 282, 283, 296, 33432, 305, 270, 65001):
                        self.assertEqual(ex[k], tags[k])
                    self.assertFalse({271,272,315,34853}.intersection(ex))
                    self.assertEqual(ex.get_ifd(34665), {36867:private[36867]})

    def test_single_tag_inline_or_external_and_xp(self):
        for fmt in FORMAT:
            for tag, value in [(315,"AB"), (315,"TestArtist"), (40093,"作者甲".encode("utf-16-le")),
                               (40092,"中文测试".encode("utf-16-le")), (42033,"007")]:
                with self.subTest(fmt=fmt, tag=tag):
                    data = sample(fmt, {tag:value})
                    after = self.verified(data)
                    with Image.open(BytesIO(after)) as im:
                        self.assertNotIn(tag, im.getexif())
                    if isinstance(value, bytes):
                        self.assertNotIn(value, after)

    def test_little_endian_tiff_no_reencode(self):
        tiff = (b"II*\x00\x08\x00\x00\x00" + struct.pack("<H", 2)
                + struct.pack("<HHII", 274, 3, 1, 8)
                + struct.pack("<HHII", 315, 2, 11, 38) + bytes(4) + b"TestArtist\x00")
        data = sample("JPEG", exif=b"Exif\x00\x00"+tiff)
        after = self.verified(data)
        self.assertNotIn(b"TestArtist", after)
        self.assertIn(b"II*\x00", after)

    def test_png_independent_text_and_xmp(self):
        fields = PngImagePlugin.PngInfo()
        fields.add_text("Author", "TestAuthor")
        fields.add_text("Creator", "TestCreator", zip=True)
        fields.add_itxt("Owner", "图片所有人", zip=True)
        fields.add_itxt("UserName", "示例用户")
        fields.add_text("Copyright", "RightsReserved")
        fields.add_text("Comment", "KeepComment")
        fields.add_text("hdid", "PreserveThisVendorValue")
        fields.add_itxt("XML:com.adobe.xmp", XMP.decode())
        data = sample("PNG", {315:"PhotoArtist"}, pnginfo=fields)
        after = self.verified(data)
        retained = [chunk for k, chunk in png_parts(data)
                    if k in (b"tEXt", b"zTXt", b"iTXt") and chunk[8:].split(b"\x00")[0] in
                    (b"Copyright", b"Comment", b"hdid", b"XML:com.adobe.xmp")]
        self.assertEqual(len(retained), 4)
        for chunk in retained:
            self.assertIn(chunk, after)
        with Image.open(BytesIO(after)) as im:
            self.assertFalse({"Author","Creator","Owner","UserName"}.intersection(im.text))
            self.assertEqual(im.text["Copyright"], "RightsReserved")
            self.assertEqual(im.text["XML:com.adobe.xmp"], XMP.decode())
            self.assertEqual(im.text["hdid"], "PreserveThisVendorValue")

    def test_jpeg_unrelated_app1_is_byte_identical(self):
        data = sample("JPEG", {315:"ExampleAuthor", 33432:"ExampleRights"})
        body = b"http://ns.adobe.com/xap/1.0/\x00"+XMP
        segment = b"\xff\xe1"+struct.pack(">H", len(body)+2)+body
        after = self.verified(data[:2]+segment+data[2:])
        self.assertIn(segment, after)
        self.assertIn(b"ExampleRights", after)
        self.assertNotIn(b"ExampleAuthor", after)

    def test_non_targets_and_protected_values_remain_untouched(self):
        for fmt in FORMAT:
            for fields in [{}, {274:8, 33432:"Rights", 270:"Keep me"},
                           {315:"Copyright (c) Example"}, {315:"userId=AccountRecord"},
                           {315:"TenderPlatform"}, {34853:{18:"Origin:AuditTrail"}},
                           {315:"X", 37500:b"OpaqueMakerNote"}, {37510:b"ASCII\x00\x00\x00hdid=Vendor"}]:
                data = sample(fmt, fields)
                self.assertEqual(cleaned_image(data), data)
        fields = PngImagePlugin.PngInfo()
        fields.add_itxt("Author", "来源：测试系统")
        data = sample("PNG", pnginfo=fields)
        self.assertEqual(cleaned_image(data),data)
        for data in (b"", b"hello", b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff\xd9"):
            self.assertEqual(cleaned_image(data), data)

    def test_malformed_duplicate_overlapping_and_signed(self):
        jpg = sample("JPEG", {315:"ExampleAuthor", 33432:"KeepOriginal!"})
        pos = jpg.index(b"Exif\x00\x00")+6
        alias = bytearray(jpg)
        alias[pos+18:pos+22] = jpg[pos+30:pos+34]
        self.assertEqual(cleaned_image(bytes(alias)), bytes(alias))
        end = pos-8 + int.from_bytes(jpg[pos-8:pos-6], "big")
        duplicate = jpg[:2]+jpg[pos-10:end]+jpg[2:]
        signed = jpg[:2]+b"\xff\xeb\x00\x08JPTEST"+jpg[2:]
        png = sample("PNG", {315:"PrivateAuthor"})
        corrupt = png.replace(b"PrivateAuthor", b"DamagedAuthor")
        for data in (duplicate, signed, jpg[:-2], png[:-4], corrupt, png+b"trailer"):
            self.assertEqual(cleaned_image(data), data)

    def test_reject_even_if_only_decoded_pixels_differ(self):
        data = sample("PNG", {315:"PrivateAuthor"})
        with patch("image_privacy._snapshot", side_effect=[("same", b"a"),("same", b"b")]):
            self.assertEqual(cleaned_image(data), data)


if __name__ == "__main__":
    unittest.main()
