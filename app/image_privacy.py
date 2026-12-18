"""Conservative lossless metadata edits for embedded JPEG and PNG images.

No image is ever encoded or transformed. JPEG segments and TIFF offsets retain
their physical positions. PNG edits are confined to metadata chunks.
"""
from __future__ import annotations

import hashlib
from io import BytesIO
import re
import struct
import warnings
import zlib

from PIL import Image


_PNG = b"\x89PNG\r\n\x1a\n"
_TEXT = {b"tEXt", b"zTXt", b"iTXt"}
_PRIVATE_KEYS = {"author", "creator", "owner", "username"}
_PRIVATE_TAGS = {271, 272, 315, 37510, 40092, 40093, 42032, 42033, 42037}
_WIDTH = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8}
_EXIF, _GPS, _INTEROP = 34665, 34853, 40965
_PROTECTED = re.compile(r"copyright|©|版权所有|著作权|来源[:：=]|签章|水印|C2PA|"
                        r"provenance|xmpmeta|xmlns[:=]|<\?xml|https?://", re.I)


def _require(ok):
    if not ok:
        raise ValueError("Cannot verify lossless metadata change")


def _check_value(value):
    # Keep non-personal evidence even if a producer put it in an author field.
    from scan_context import reserved
    from identifiers import protected_origin
    _require(not reserved(value) and not protected_origin("", value) and not _PROTECTED.search(value))


def _check_exif_text(tag, kind, raw):
    _require(kind in (1, 2, 7))
    if tag in (40092, 40093):
        value = raw.decode("utf-16-le")
    elif raw.startswith(b"UNICODE\x00"):
        text = raw[8:]
        _require(text.startswith((b"\xff\xfe", b"\xfe\xff")))
        value = text.decode("utf-16")
    else:
        value = raw.removeprefix(b"ASCII\x00\x00\x00").decode("utf-8")
    value = value.rstrip("\x00")
    _require("\x00" not in value)
    _check_value(value)


def _tiff_plan(raw):
    """Validate each TIFF range before shifting any records. No new offsets."""
    _require(8 <= len(raw) <= 8 * 1024**2 and raw[:2] in (b"II", b"MM"))
    order = "<" if raw[:2] == b"II" else ">"
    pack16 = struct.Struct(order + "H")
    unpack32 = struct.Struct(order + "I").unpack_from
    record = struct.Struct(order + "HHII")
    _require(pack16.unpack_from(raw, 2)[0] == 42)
    regions, patches, protected = [(0, 8)], [], {}
    seen = set()

    def region(start, size):
        _require(start >= 8 and size > 0 and start + size <= len(raw))
        regions.append((start, start + size))

    def directory(start, role):
        _require(role not in seen)
        seen.add(role)
        n = pack16.unpack_from(raw, start)[0]
        _require(n <= 4096)
        size = 2 + 12*n + 4
        region(start, size)
        # A second directory may store a thumbnail or private pointer system.
        _require(unpack32(raw, start+size-4)[0] == 0)
        tags, keep = set(), []
        for i in range(n):
            at = start + 2 + 12*i
            tag, kind, count, offset = record.unpack_from(raw, at)
            _require(tag not in tags and kind in _WIDTH and count)
            tags.add(tag)
            # SubIFDs, strips, tiles, embedded JPEG thumbnails and MakerNotes
            # can reference other bytes through offsets not visible here.
            _require(tag not in (273, 324, 330, 513, 37500))
            length = _WIDTH[kind] * count
            entry = raw[at:at+12]
            if length > 4:
                region(offset, length)
                value = raw[offset:offset+length]
            else:
                value = entry[8:8+length]
            remove = False
            if role == _GPS:
                _require(tag <= 31)
                if kind in (2, 7):
                    _check_exif_text(tag, kind, value)
                elif kind == 1:
                    _require(tag in (0, 5) and count <= 4)
                else:
                    _require(kind in (3, 5) and count <= 3)
                remove = True
            elif tag in (_EXIF, _GPS, _INTEROP):
                _require(kind == 4 and count == 1)
                _require(role == (_EXIF if tag == _INTEROP else 0))
                directory(offset, tag)
                remove = tag == _GPS
            elif role in (0, _EXIF) and tag in _PRIVATE_TAGS:
                _check_exif_text(tag, kind, value)
                remove = True
            if remove:
                if length > 4:
                    patches.append((offset, bytes(length)))
            else:
                keep.append(entry)
                protected[role, tag] = (entry, value)
        if role == _GPS:
            patches.append((start, bytes(size)))
        elif len(keep) < n:
            # Remove entries, retain every other entry verbatim, and wipe all
            # vacated bytes, including inline values. The next-IFD word is zero.
            new = pack16.pack(len(keep)) + b"".join(keep)
            patches.append((start, new.ljust(size, b"\x00")))

    directory(unpack32(raw, 4)[0], 0)
    regions.sort()
    _require(all(a[1] <= b[0] for a, b in zip(regions, regions[1:])))
    return patches, protected


def _tiff(raw):
    patches, protected = _tiff_plan(raw)
    if not patches:
        return raw
    result = bytearray(raw)
    for offset, replacement in patches:
        result[offset:offset+len(replacement)] = replacement
    result = bytes(result)
    left, preserved = _tiff_plan(result)
    _require(not left and protected == preserved and len(result) == len(raw))
    return result


def _jpeg(data):
    # Parse headers only, stopping at the first start-of-scan. Never edit
    # entropy-coded bytes, ICC profiles, comments, XMP, quantizers or tables.
    _require(data.endswith(b"\xff\xd9"))
    pos, payload = 2, None
    for _ in range(4096):
        _require(data[pos] == 0xff)
        while data[pos] == 0xff:
            pos += 1
        marker = data[pos]
        pos += 1
        _require(marker not in (0x00, 0x01, 0xeb) and not 0xd0 <= marker <= 0xd9)
        size = struct.unpack_from(">H", data, pos)[0]
        end = pos + size
        _require(size >= 2 and end <= len(data))
        if marker == 0xda:
            _require(b"\xff\xe1" not in data[end:] and b"\xff\xd8" not in data[end:])
            break
        if marker == 0xe1 and data[pos+2:pos+8] == b"Exif\x00\x00":
            _require(payload is None)
            payload = pos+8, end
        pos = end
    else:
        raise ValueError("No start of scan")
    if payload is None:
        return data
    start, end = payload
    old = data[start:end]
    new = _tiff(old)
    return data if old == new else data[:start] + new + data[end:]


def _png(data):
    pos, count = len(_PNG), 0
    seen, output = set(), [_PNG]
    while pos < len(data):
        count += 1
        size, kind = struct.unpack_from(">I4s", data, pos)
        end = pos + 12 + size
        _require(count <= 100000 and end <= len(data))
        _require(kind not in (b"acTL", b"fcTL", b"fdAT", b"caBX"))
        _require(zlib.crc32(data[pos+4:end-4]) == struct.unpack_from(">I", data, end-4)[0])
        content = data[pos+8:end-4]
        chunk = data[pos:end]
        if kind == b"eXIf":
            _require(kind not in seen)
            seen.add(kind)
            new = _tiff(content)
            if new != content:
                chunk = data[pos:pos+8] + new + struct.pack(">I", zlib.crc32(kind + new))
        elif kind in _TEXT:
            key, sep, _ = content.partition(b"\x00")
            _require(sep and 1 <= len(key) <= 79)
            name = key.decode("latin-1")
            if name.lower() in _PRIVATE_KEYS:
                _require(name.lower() not in seen)
                seen.add(name.lower())
                chunk = b""
        elif kind == b"IEND":
            _require(end == len(data) and size == 0)
        output.append(chunk)
        pos = end
    _require(kind == b"IEND")
    return b"".join(output), seen - {b"eXIf"}


def _snapshot(data, removed_keys):
    with Image.open(BytesIO(data)) as im:
        _require(im.format in ("JPEG", "PNG") and im.width * im.height <= 32_000_000)
        _require(getattr(im, "n_frames", 1) == 1)
        im.load()
        info = dict(im.info)
        info.pop("exif", None)
        removed = set()
        for key in list(info):
            if key.lower() in removed_keys:
                value = info.pop(key)
                _require(isinstance(value, str))
                _check_value(str(value))
                removed.add(key.lower())
        _require(removed == removed_keys)
        orientation = im.getexif().get(274, 1)
        pixels = hashlib.sha256()
        for y in range(0, im.height, 128):
            pixels.update(im.crop((0, y, im.width, min(im.height, y+128))).tobytes())
        return (im.format, im.size, im.mode, im.getpalette(), info, orientation, pixels.digest())


def cleaned_image(data: bytes) -> bytes:
    """Return a verified lossless copy, or byte-for-byte original on any doubt."""
    try:
        if data.startswith(_PNG):
            result, removed = _png(data)
        elif data.startswith(b"\xff\xd8"):
            result, removed = _jpeg(data), set()
        else:
            return data
        if result == data:
            return data
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            _require(_snapshot(data, removed) == _snapshot(result, set()))
        return result
    except Exception:
        return data
