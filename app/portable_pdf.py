"""Offline PDF metadata inspection. A closed set of document properties is editable.

The writer deliberately does not resave the whole PDF. It changes two bounded
slots in a copy, retaining all other object bytes, xref offsets and trailer IDs.
Unsupported encodings, signed documents, incremental updates and active content
are read-only. No page text extraction, OCR, field-value or comment inspection.
No viewer actions, embedded programs or remote links are opened.
"""
from __future__ import annotations

from bisect import bisect_right
from contextlib import closing
from dataclasses import dataclass, field
from decimal import Decimal
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
from itertools import islice
import math
import re
import threading
from urllib.parse import unquote
import zlib

from lxml import etree as ET
import pikepdf as pdf
import pypdfium2 as pdfium
from identifiers import classify, personal_property, protected_origin
from scan_context import plain_xml_text, reserved
from encoded_metadata import decode, private_slot


_PDFIUM = threading.RLock()
# Cache field names only, never their values or arbitrary document content.
_identifier = lru_cache(maxsize=1024)(classify)
_EOF = re.compile(rb"startxref\s+(\d+)\s+%%EOF(?=[\x00\t\n\f\r ]|$)")
_MAX_STREAM = 96 << 20
_MAX_PIXELS = 36_000_000
_RDF = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}"
_DC = "{http://purl.org/dc/elements/1.1/}"
_AUTHORS = {_DC + "creator", "{http://ns.adobe.com/pdf/1.3/}Author"}
_PDFX = "http://ns.adobe.com/pdfx/1.3/"
# Exact, unqualified Info names or their document-level PDF extension equivalents.
# /Creator and /Producer identify applications. /UserID is not a user name.
_EDITABLE = {
    "author": "作者", "username": "用户名", "lastmodifiedby": "最后修改者",
    "lastsavedby": "最后保存者", "manager": "经理", "company": "公司", "email": "邮箱",
    "lasteditor": "最后编辑者", "lasteditorname": "最后编辑者姓名",
    "authorname": "作者姓名", "windowsusername": "Windows 用户名",
    "userfullname": "用户姓名", "authoremail": "作者邮箱", "useremail": "用户邮箱",
    "emailaddress": "电子邮箱", "editoremail": "编辑者邮箱",
}
_PERSONAL = re.compile(r"author|owner|contributor|username|creatorcontact|company|"
                       r"email|manager|lastmodifiedby|lastsavedby|lastauthor|organisation|"
                       r"organization|作者|姓名|单位|公司|联系|邮箱|创建者", re.I)
_ORIGIN_KEY = re.compile(
    r"(?:source|origin|creator|client|server|host|device|local|remote)?"
    r"(?:ip(?:v[46])?|mac)(?:addr(?:ess)?)?|hostname|computername|"
    r"(?:source|origin|file|local|original|network|template)(?:path|file)|"
    r"ip地址|mac地址|网络地址|主机名|计算机名|设备名|文件路径|源路径", re.I)
_LOCAL_FILE = re.compile(
    r"^\s*(?:file:|[a-z]:[\\/]|[/\\]{2}[^/\\]+[/\\]|/(?:[a-z]|users|home|volumes)/)", re.I)
_SIGNER = {"/Name": "签名姓名", "/ContactInfo": "签名联系方式", "/Location": "签名地点"}
_PHOTO = re.compile(
    r"GPS(?:Latitude|Longitude|Altitude|DestLatitude|DestLongitude)|"
    r"(?:Body|Lens|Camera)?SerialNumber|CameraOwnerName|Artist|ImageUniqueID", re.I)
_MARKUP = {
    "/Text", "/FreeText", "/Line", "/Square", "/Circle", "/Polygon",
    "/PolyLine", "/Highlight", "/Underline", "/Squiggly", "/StrikeOut",
    "/Stamp", "/Caret", "/Ink", "/FileAttachment", "/Sound", "/Redact",
}
_ACTIVE = {"/JavaScript", "/Launch", "/SubmitForm", "/ImportData", "/GoToR",
           "/GoToE", "/Rendition", "/RichMediaExecute", "/GoTo3DView"}
_SIG = "PDF 有数字签名、签名域或认证权限，仅作只读检查"
_HISTORY = "PDF 有增量保存记录，保留全部历史版本，仅作只读检查"
_META = "PDF 文档属性"
_TOOL_VERSION = re.compile(
    r"\b((?:LibreOffice|OpenOffice(?:\.org)?|WPS(?: Office)?|Acrobat|Adobe PDF Library|"
    r"Microsoft(?:®)? (?:Word|Excel|Office)|Skia/PDF|PDFium|iText|Ghostscript)"
    r"[ \t/-]*(?:v(?:ersion)?[ \t]*)?)\d+(?:\.\d+){3,}\b", re.I)


def _open(data):
    return pdf.open(BytesIO(data), attempt_recovery=False,
                    inherit_page_attributes=False, suppress_warnings=True)


def _incomplete(ctx, reason):
    if hasattr(ctx, "incomplete"):
        ctx.incomplete(reason)
    ctx.block(reason)


def _ref(obj):
    return getattr(obj, "objgen", (0, 0))


def _location(obj):
    n, gen = _ref(obj)
    return f"PDF 对象 {n} {gen}"


def _dictionaries(obj, depth=0, path=""):
    """Walk direct children only. Indirect objects are enumerated separately."""
    if depth > 64:
        raise ValueError("PDF 对象嵌套层级超过限额")
    if isinstance(obj, (pdf.Dictionary, pdf.Stream)):
        yield obj, path
        children = obj.items()
    elif isinstance(obj, pdf.Array):
        children = enumerate(obj)
    else:
        return
    for key, child in children:
        if not _ref(child)[0] and isinstance(child, (pdf.Dictionary, pdf.Array)):
            step = f"[{key}]" if isinstance(key, int) else " " + key
            yield from _dictionaries(child, depth + 1, path + step)


def _guard_node(obj):
    kind = str(obj.get("/Type", ""))
    if (kind in {"/Sig", "/DocTimeStamp"} or str(obj.get("/FT", "")) == "/Sig"
            or any(key in obj for key in ("/ByteRange", "/DocMDP", "/SigFlags"))
            or isinstance(obj.get("/Perms"), pdf.Dictionary)
            or str(obj.get("/TransformMethod", "")) in {"/DocMDP", "/FieldMDP", "/UR"}):
        return _SIG
    if (any(key in obj for key in ("/JS", "/JavaScript", "/AA", "/XFA", "/RichMediaContent"))
            or str(obj.get("/S", "")) in _ACTIVE
            or str(obj.get("/Subtype", "")) in {"/RichMedia", "/3D", "/Movie", "/Sound"}):
        return "PDF 含脚本、动态表单或活动内容，仅作静态检查"
    if isinstance(obj, pdf.Stream) and "/F" in obj:
        return "PDF 含外部数据流，未访问外部资源"


def _parts(stream, limit=_MAX_STREAM):
    """Limit common deflated streams before allocating the entire plaintext."""
    if "/F" in stream:
        raise ValueError("外部流禁止读取")
    if int(stream.get("/Length", 0)) > limit:
        raise ValueError("数据流超过检查限额")
    if str(stream.get("/Filter", "")) == "/FlateDecode" and "/DecodeParms" not in stream:
        inflater = zlib.decompressobj()
        data = inflater.decompress(stream.read_raw_bytes(), limit + 1)
        if not inflater.eof or inflater.unconsumed_tail or inflater.unused_data:
            raise ValueError("压缩流不完整、含额外数据或解压后过大")
    else:
        data = stream.read_bytes()
    if len(data) > limit:
        raise ValueError("解压后超过检查限额")
    return data


def _offset(doc, obj):
    entry = doc.get_xref_table().get(_ref(obj))
    if not entry or entry.type != 1:
        raise ValueError("文档属性位于压缩对象或共享结构，无法独立修改")
    return entry.offset


def _info_label(key):
    if key.startswith("/") and key.isascii():
        return _EDITABLE.get(key[1:].lower())


def _record_slot(key, value):
    return (isinstance(value,pdf.String) and not value.is_indirect and
            key.startswith("/") and key.isascii() and private_slot(key[1:],str(value)))


def _xmp_label(tag,value=""):
    if tag in _AUTHORS:
        return "作者"
    if isinstance(tag, str):
        name = ET.QName(tag)
        if name.namespace == _PDFX and name.localname.isascii():
            if private_slot(name.localname,value):
                return name.localname
            return _EDITABLE.get(name.localname.lower())


def _prop_range(raw, key, value):
    """Locate a direct string using PDF string escapes, never a global substitution."""
    if (not (_info_label(key) or _record_slot(key,value)) or
            not isinstance(value, pdf.String) or value.is_indirect):
        raise ValueError(f"{key} 不是获准修改的独立文本属性")
    matches = []
    for match in re.finditer(re.escape(key.encode("ascii")) + rb"[\x00\s]*(?=[<(])", raw):
        i = match.end()
        if raw[i] == 60:
            i = raw.find(b">", i) + 1
            if not i:
                continue
        else:
            i += 1
            level = 1
            while i < len(raw) and level:
                c = raw[i]
                if c == 92:
                    i += 1
                elif c == 40:
                    level += 1
                elif c == 41:
                    level -= 1
                i += 1
            if level:
                continue
        # A key-looking sequence inside a title, annotation or comment cannot
        # pass the independent before/after dictionary check below.
        if bytes(pdf.Object.parse(raw[match.end():i])) == bytes(value):
            matches.append((match.start(), i))
    if len(matches) != 1:
        raise ValueError(f"无法唯一定位 PDF 属性 {key}")
    return matches[0]


def _edit_properties(raw, info, keys):
    spans = sorted(_prop_range(raw, key, info[key]) for key in keys)
    copy = bytearray(raw)
    previous = 0
    for start, end in spans:
        if start < previous:
            raise ValueError("个人属性的字节范围重叠")
        copy[start:end] = b" " * (end - start)
        previous = end
    return bytes(copy)


def _info_stream(doc, info, entry, keys):
    """Update all allowed slots in one pass, preserving all sibling object bytes."""
    stream = doc.get_object(entry.obj_stream_number, 0)
    if str(stream.get("/Type", "")) != "/ObjStm" or "/Extends" in stream:
        raise ValueError("不支持的压缩对象结构")
    raw = _parts(stream, 16 << 20)
    base, n, i = int(stream.First), int(stream.N), entry.obj_stream_index
    if not (0 < base < len(raw) and base <= 2 << 20 and 0 <= i < n <= 65000):
        raise ValueError("压缩对象目录无效")
    words = raw[:base].split()
    if len(words) != 2 * n or not all(w.isdigit() and len(w) <= 12 for w in words):
        raise ValueError("不能确定压缩对象偏移")
    ids = [int(w) for w in words[0::2]]
    offsets = [base + int(w) for w in words[1::2]] + [len(raw)]
    if (ids[i] != info.objgen[0] or len(set(ids)) != n or
            any(a >= b for a, b in zip(offsets, offsets[1:]))):
        raise ValueError("压缩对象目录与文档属性不符")
    pos, end = offsets[i:i + 2]
    edited = raw[:pos] + _edit_properties(raw[pos:end], info, keys) + raw[end:]
    return stream, edited


def _info_edit(data, doc, info, keys):
    entry = doc.get_xref_table().get(_ref(info))
    if entry and entry.type == 2:
        stream, updated = _info_stream(doc, info, entry, keys)
        return _stream_edit(data, doc, stream, updated)
    base = _offset(doc, info)
    stop = data.find(b"endobj", base, base + (4 << 20))
    if stop == -1:
        raise ValueError("无法确定文档属性边界")
    return base, stop, _edit_properties(data[base:stop], info, keys)


def _xml(data):
    parser = ET.XMLParser(load_dtd=False, resolve_entities=False, no_network=True,
                          huge_tree=False, recover=False, strip_cdata=False)
    tree = ET.parse(BytesIO(data), parser)
    if tree.docinfo.doctype:
        raise ValueError("XMP 含不支持的 DTD 声明")
    return tree


def _named_identity(key):
    return (_identifier(key) or _PERSONAL.search(key) or _PHOTO.fullmatch(key)
            or (key != "Creator" and personal_property(key)))


def _xmp(raw):
    """Plan only document-level fields. Leave third-party resources and nested schemas alone."""
    tree = _xml(raw)
    names, fields, issues = [], [], []
    for desc in tree.iter(_RDF + "Description"):
        # Nested descriptions and named resources can describe third-party works.
        parent = desc.getparent()
        if (parent is None or parent.tag != _RDF + "RDF"
                or (parent is not tree.getroot() and parent.getparent() is not tree.getroot())
                or desc.get(_RDF + "about", "") or _RDF + "nodeID" in desc.attrib):
            continue
        for key, val in list(desc.items()):
            label = _xmp_label(key,val)
            if label and val.strip():
                names.append((label, tree.getpath(desc) + "/@" + ET.QName(key).localname, val))
                del desc.attrib[key]
        for prop in list(desc):
            label = _xmp_label(prop.tag,prop.text)
            if not label:
                continue
            values = [s for s in prop.itertext() if s.strip()]
            literal = plain_xml_text(prop) if prop.tag in _AUTHORS else not prop.attrib and not len(prop)
            simple = not (prop.tail or "").strip() and (literal or (
                prop.tag in _AUTHORS and not prop.attrib and len(prop) == 1
                and prop[0].tag in {_RDF + "Seq", _RDF + "Bag", _RDF + "Alt"}
                and not prop[0].attrib and not (prop.text or "").strip()
                and not (prop[0].text or "").strip() and not (prop[0].tail or "").strip()
                and all(li.tag == _RDF + "li" and plain_xml_text(li) and not (li.tail or "").strip()
                        for li in prop[0])))
            if not simple:
                issues.append(f"XMP {label}含关联数据，仅作只读检查")
            elif values:
                path = tree.getpath(prop)
                names.extend((label, path, v) for v in values)
                desc.remove(prop)
    for elem in tree.iter():
        if not isinstance(elem.tag, str):
            continue
        qn = ET.QName(elem)
        if "pdfa/ns/id" in (qn.namespace or ""):
            issues.append("PDF/A 归档文档，仅作只读检查")
        key = qn.localname
        if elem.tag == _RDF + "li" and elem.getparent() is not None:
            outer = elem.getparent().getparent()
            if outer is not None:
                key = ET.QName(outer).localname
        elif elem.tag == _RDF + "value" and elem.getparent() is not None:
            parent = elem.getparent()
            if parent.tag == _RDF + "Description":
                parent = parent.getparent()
            if parent is not None and _named_identity(ET.QName(parent).localname):
                key = ET.QName(parent).localname
        if (elem.text or "").strip():
            path = tree.getpath(elem) if _identifier(key) else ""
            fields.append((key, elem.text, path))
        for tag, val in elem.items():
            if "pdfa/ns/id" in tag:
                issues.append("PDF/A 归档文档，仅作只读检查")
            if val.strip():
                attr = ET.QName(tag).localname
                label = key if tag == _RDF + "resource" and _named_identity(key) else attr
                path = tree.getpath(elem) + "/@" + attr if _identifier(label) else ""
                fields.append((label, val, path))
    if re.search(rb'<\?xpacket\s+end\s*=\s*["\x27]r', raw):
        issues.append("XMP 标记为只读")
    return names, fields, issues, ET.tostring(tree, encoding="UTF-8")


def _stream_edit(data, doc, meta, replacement):
    if "/DecodeParms" in meta or str(meta.get("/Filter", "")) not in ("", "/FlateDecode"):
        raise ValueError("数据流采用特殊编码，无法独立修改")
    start = _offset(doc, meta)
    header = re.compile(rb"\d+\s+\d+\s+obj\s*<<.{0,65535}?>>\s*stream(?:\r\n|\n)", re.S)
    match = header.match(data, start)
    if not match:
        raise ValueError("无法定位属性数据流")
    body = match.end()
    original = meta.read_raw_bytes()
    end = body + len(original)
    if data[body:end] != original:
        raise ValueError("属性原始数据不一致")
    if "/Filter" not in meta:
        if len(replacement) > len(original):
            raise ValueError("属性改写会影响其他对象")
        tail = replacement.rfind(b"<?xpacket end")
        if tail == -1:
            tail = len(replacement)
        return body, end, replacement[:tail].ljust(tail + len(original) - len(replacement)) + replacement[tail:]
    # For a deflated packet move the terminator with the compressed payload.
    # Padding belongs *outside* the stream, never inside the compressed data.
    packed = zlib.compress(replacement, 9)
    ending = re.compile(rb"\s*endstream\s*endobj\b").match(data, end)
    match_len = list(re.finditer(rb"/Length\s+(\d+)(?=\s*(?:/|>>))", data[start:body]))
    if (not ending or len(match_len) != 1 or int(match_len[0][1]) != len(original)
            or len(packed) > len(original)):
        raise ValueError("压缩属性无法保持对象边界")
    n = match_len[0]
    length = str(len(packed)).encode().rjust(len(n[1]))
    new = data[start:start + n.start(1)] + length + data[start + n.end(1):body] + packed
    return start, ending.end(), (new + data[end:ending.end()]).ljust(ending.end() - start)


@dataclass
class _Plan:
    blocked: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    edits: list[tuple[int, int, bytes]] = field(default_factory=list)
    personal: list[tuple[str, str, str]] = field(default_factory=list)
    info_keys: list[str] = field(default_factory=list)
    records: list = field(default_factory=list)
    fields: list[tuple[str, str, str]] = field(default_factory=list)

    @property
    def readonly(self):
        return bool(self.blocked or self.missing)


def _revision_ends(doc, data):
    """Ignore EOF markers within attached PDFs and other intact stream payloads."""
    matches = list(islice(_EOF.finditer(data), 129))
    if len(matches) <= 1:
        return matches
    if len(matches) > 128:
        raise ValueError("PDF 历史版本或内嵌文件数量过多")
    refs = {v.offset: k for k, v in doc.get_xref_table().items() if v.type == 1}
    positions = sorted(refs)
    endings = []
    for marker in matches:
        i = bisect_right(positions, marker.start()) - 1
        if i >= 0:
            pos = positions[i]
            obj = doc.get_object(refs[pos])
            if isinstance(obj, pdf.Stream):
                head = re.compile(rb"\bstream(?:\r\n|\n)").search(data, pos, marker.start())
                if head and marker.end() <= head.end() + int(obj.get("/Length", 0)):
                    continue
        endings.append(marker)
    return endings


def _unsafe_personal(label, value):
    decoded = unquote(value)
    if reserved(decoded) or protected_origin("", decoded):
        return True
    # A display name may have an alias in angle brackets. Structured markup
    # or a paired closing tag still prevents any rewrite.
    if label == "作者":
        decoded = re.sub(r"(?<=\s)<[\w.@+-]{1,80}>(?=\s|$)", "", decoded)
    if (len(value) > 512 or any(ord(c) < 32 for c in value) or "\ufffd" in value
            or re.search(r"(?i)(?:https?|file|ftp)://|[A-Z]:[\\/]|\\\\|[<>]|^[\[{]", decoded)):
        return True
    if label.endswith("邮箱") and not re.fullmatch(r"[^\s@;,]+@[^\s@;,]+\.[^\s@;,]+", value.strip()):
        return True
    if label != "作者" and re.search(
            r"(?i)投标人|招标人|受托方|合同编号|统一社会信用代码|营业执照|授权代表|"
            r"\b(?:bidder|contract|invoice|signatory|tax\s*id)\b", decoded):
        return True
    return False


def _array_reference(array, targets, depth=0):
    """A shared /Info or /Metadata can be reached via arrays as well as named entries."""
    if depth > 64:
        raise ValueError("PDF 数组层级过深")
    return any(_ref(v) in targets or (isinstance(v, pdf.Array) and not _ref(v)[0]
               and _array_reference(v, targets, depth+1)) for v in array)


def _preflight(data, doc):
    plan = _Plan()
    if doc.is_encrypted or "/Encrypt" in doc.trailer:
        plan.blocked.append("PDF 已加密，仅作只读检查")
    if doc.is_linearized:
        plan.blocked.append("线性化 PDF 仅作只读检查")
    endings = _revision_ends(doc, data)
    if "/Prev" in doc.trailer or len(endings) > 1:
        plan.blocked.append(_HISTORY)
    if not endings or data[endings[-1].end():].strip(b" \r\n\t\x00\f"):
        plan.missing.append("PDF 尾部结构异常")
    info = doc.trailer.get("/Info")
    meta = doc.Root.get("/Metadata")
    targets = {_ref(t) for t in (info, meta) if _ref(t)[0]}
    for obj in doc.objects:
        if targets and isinstance(obj, pdf.Array) and _array_reference(obj, targets):
            plan.blocked.append("文档属性被数组引用，须人工确认")
        for node, _ in _dictionaries(obj):
            reason = _guard_node(node)
            if reason:
                plan.blocked.append(reason)
            for key, val in node.items():
                if key == "/Info" and str(node.get("/Type", "")) == "/XRef":
                    continue
                if (targets and isinstance(val, pdf.Array) and not _ref(val)[0]
                        and _array_reference(val, targets)):
                    plan.blocked.append("文档属性被数组引用，须人工确认")
                if (_ref(val) in targets and
                        not (_ref(node) == _ref(doc.Root) and key == "/Metadata")):
                    plan.blocked.append("文档属性被其他对象引用，须人工确认")
    if info is not None:
        for key, value in info.items():
            label = _info_label(key)
            if _record_slot(key,value):
                plan.records.append((_META+" "+key,decode(str(value),key)))
                plan.info_keys.append(key)
                continue
            if not label:
                continue
            if not isinstance(value, pdf.String) or value.is_indirect:
                plan.blocked.append(f"PDF {key} 不是独立的文本属性，仅作只读检查")
            if isinstance(value, (pdf.String, pdf.Name)) and str(value).strip():
                plan.personal.append((label, _META + " " + key, str(value)))
                plan.info_keys.append(key)
        if plan.info_keys and not plan.readonly:
            try:
                plan.edits.append(_info_edit(data, doc, info, plan.info_keys))
            except Exception as exc:
                plan.blocked.append(f"无法安全清理 PDF 个人属性，{exc}")
    if meta is not None:
        try:
            names, plan.fields, issues, xml = _xmp(_parts(meta, 8 << 20))
            plan.blocked.extend(issues)
            for label,path,value in names:
                if private_slot(label,value):
                    plan.records.append(("PDF 文档 XMP · "+path,decode(value,label)))
                else:
                    plan.personal.append((label,"PDF 文档 XMP · "+path,value))
            if names and not plan.readonly:
                try:
                    plan.edits.append(_stream_edit(data, doc, meta, xml))
                except Exception as exc:
                    plan.blocked.append(f"无法安全清理 XMP 个人属性，{exc}")
        except Exception as exc:
            plan.missing.append(f"文档 XMP 未能完整读取，{exc}")
    if any(_unsafe_personal(label, v) for label, _, v in plan.personal):
        plan.blocked.append("个人属性包含设备、来源标识或用途不明的内容，原样保留")
    if doc.get_warnings():
        plan.missing.append("PDF 解析出现结构警告，仅作只读检查")
    return plan


def _scan_fields(ctx, fields, where):
    for key, value, path in fields:
        label = str(key).lstrip("/")
        if not value.strip():
            continue
        place = f"{where} · {path or label}"
        marker = _identifier(label)
        if marker:
            kind, reason = marker
            ctx.add(kind, place, value, "review", reason)
            ctx.text(value, place)
            continue
        sensitive = (_named_identity(label) or protected_origin(label, value)
                     or _LOCAL_FILE.match(unquote(value)))
        ctx.add("PDF 属性 · " + label, place, value, "review" if sensitive else "info",
                "保留原属性，请核对是否包含身份信息" if sensitive else "保留原属性")
        # Keep the full property in the report. A four-part software version
        # is not a network address. Only mask version numbers in tool fields.
        source = _TOOL_VERSION.sub(r"\1", value) if label in {
            "Producer", "CreatorTool", "Creator", "xmptk"} else value
        ctx.text(source, place)


def _scan_image(image, where, ctx):
    try:
        w, h = image.size
        if not 0 < w * h <= _MAX_PIXELS:
            raise ValueError("图片尺寸超出限额")
        # A colour transform or /Decode can make the image extractor re-encode
        # JPEG as PNG and silently lose the original EXIF and XMP records.
        if isinstance(image, pdf.PdfImage) and image.filters == ["/DCTDecode"]:
            if int(image.obj.get("/Length", 0)) > _MAX_STREAM:
                raise ValueError("JPEG 数据流超过检查限额")
            ctx.image(image.obj.read_raw_bytes(), where)
            return
        buf = BytesIO()
        ext = image.extract_to(stream=buf, apply_mask=False, apply_decode_array=False)
        ctx.image(buf.getvalue(), where)
        if "/DCTDecode" in image.filters and ext != ".jpg":
            _incomplete(ctx, f"{where} · 图片经过转码，无法确认原始 JPEG 属性")
    except Exception as exc:
        _incomplete(ctx, f"{where} · 无法解码图片，{exc}")


def _page_assets(doc, ctx, prefix):
    """Locate images using only drawing and inline-image operators, never text."""
    seen = set()
    locations = {}

    def visit(content, resources, where, parents):
        if len(parents) >= 24 or _ref(content) in parents:
            raise ValueError("图片资源循环引用或嵌套过深")
        xobjects = resources.get("/XObject", {})
        for n, item in enumerate(pdf.parse_content_stream(content, operators="BI ID EI Do"), 1):
            if isinstance(item, pdf.ContentStreamInlineImage):
                _scan_image(item.operands[0], f"{where} · 内联图像 {n}", ctx)
            elif str(item.operator) == "Do":
                key = str(item.operands[0])
                child = xobjects[key]
                if "/F" in child:
                    raise ValueError("引用外部数据流，未读取")
                ref = _ref(child)
                if ref in seen:
                    continue
                seen.add(ref)
                if str(child.get("/Subtype", "")) == "/Image":
                    _scan_image(pdf.PdfImage(child), f"{where} · 图片 {key}", ctx)
                elif str(child.get("/Subtype", "")) == "/Form":
                    visit(child, child.get("/Resources", resources), where + " · " + key,
                          parents | {_ref(content)})

    for index, page in enumerate(doc.pages, 1):
        where = f"{prefix}第 {index} 页"
        locations[_ref(page)] = where
        try:
            for n, annot in enumerate(page.obj.get("/Annots", []), 1):
                if _ref(annot)[0]:
                    locations[_ref(annot)] = f"{where} · 注释或表单 {n}"
            node = page.obj
            for _ in range(64):
                if "/Resources" in node or "/Parent" not in node:
                    break
                node = node.Parent
            visit(page, node.get("/Resources", {}), where, set())
        except Exception as exc:
            _incomplete(ctx, f"{where} · 图片资源检查不完整，{exc}")
    return seen, locations


def _embedded(obj, streams, where, ctx):
    files = obj.get("/EF")
    if not isinstance(files, pdf.Dictionary):
        return
    for key, stream in files.items():
        if not isinstance(stream, pdf.Stream):
            _incomplete(ctx, f"{where} · 附件流无法读取")
            continue
        if _ref(stream) in streams:
            continue
        streams.add(_ref(stream))
        name = str(obj.get("/UF") or obj.get(key) or obj.get("/F") or "未命名附件")
        try:
            ctx.attachment(name, _parts(stream, 50 << 20), where + " · 附件")
        except Exception as exc:
            _incomplete(ctx, f"{where} · 附件 {name} 读取失败，{exc}")


def _scan_identifiers(obj, where, ctx):
    """Inspect explicitly named metadata only. Never stringify compound PDF objects."""
    for key, value in obj.items():
        marker = _identifier(key)
        if not marker:
            continue
        kind, reason = marker
        base = f"{where} · {key}"
        array = isinstance(value, pdf.Array)
        if array and len(value) > 256:
            _incomplete(ctx, base + " 的标识数组超出检查上限")
            continue
        for index, part in enumerate(value if array else [value]):
            if part is None:
                continue
            place = base + (f"[{index}]" if array else "")
            if isinstance(part, bool) or not isinstance(part, (pdf.String, pdf.Name, int, Decimal)):
                _incomplete(ctx, place + " 为复合标识，未读取其内部内容")
                continue
            text = str(part)
            if text.strip():
                ctx.add(kind, place, text, "review", reason)
                ctx.text(text, place)


def _scan_node(obj, where, ctx):
    # Only explicit metadata outside /Info and XMP. In particular /Contents,
    # /RC, /Subj, /V, /DV, /Alt and /ActualText can all contain document text.
    subtype = str(obj.get("/Subtype", ""))
    annotation = subtype in _MARKUP and "/FT" not in obj
    typ = str(obj.get("/Type", ""))
    signature = (typ in {"/Sig", "/DocTimeStamp"} or
                 all(key in obj for key in ("/Filter", "/ByteRange", "/Contents")))
    filespec = typ == "/Filespec" or "/EF" in obj
    _scan_identifiers(obj, where, ctx)
    for key, value in obj.items():
        if not isinstance(value, pdf.String) or _identifier(key):
            continue
        label = key.lstrip("/")
        if key == "/URI":
            kind, action, reason = "PDF 外部链接", "info", "仅检查地址，未访问链接"
        elif signature and key in _SIGNER:
            kind, action, reason = "PDF " + _SIGNER[key], "review", "保留签名字典的明文属性，未验证签名人身份"
        elif key == "/T" and annotation:
            kind, action, reason = "PDF 批注作者", "review", "保留批注作者，交由人工复核"
        elif key == "/Name" and str(obj.get("/Type", "")) == "/OCG":
            kind, action, reason = "PDF 图层", "info", "保留图层及可见性设置"
        elif key in {"/F", "/UF"} or (filespec and key in {"/DOS", "/Mac", "/Unix"}):
            # A portable display name (/UF) can coexist with a full source
            # path in another entry. Inspect each, never open the named file.
            action = "review" if _LOCAL_FILE.match(unquote(str(value))) else "info"
            kind, reason = "PDF 文件引用", "仅检查文件内的文件名或路径，未访问目标"
        elif (_PERSONAL.fullmatch(label) or (label != "Creator" and personal_property(label))
              or protected_origin(label)):
            kind, action, reason = "PDF 对象属性", "review", "非文档级个人或来源属性，保留原值"
        elif _ORIGIN_KEY.fullmatch(label.replace("_", "").replace("-", "")):
            action = "review" if _LOCAL_FILE.match(unquote(str(value))) else "info"
            kind, reason = "PDF 来源属性", "保留文件中的来源属性"
        else:
            continue
        text = str(value)
        if not text.strip():
            continue
        place = where + " · " + label
        ctx.add(kind, place, text, action, reason)
        ctx.text(text, place)


def _additional_metadata(stream, where, ctx):
    """Only inspect declared metadata. Never interpret arbitrary XML streams as XMP."""
    if (str(stream.get("/Type", "")) not in {"", "/Metadata"}
            or str(stream.get("/Subtype", "")) not in {"", "/XML"}):
        _incomplete(ctx, f"{where} · 附加元数据采用未支持的格式")
        return
    try:
        names, fields, _, _ = _xmp(_parts(stream, 8 << 20))
        _scan_fields(ctx, fields, where + " · XMP")
        for label, path, value in names:
            place = f"{where} · XMP · {path}"
            ctx.add("PDF 附加属性 · " + label, place, value, "review", "只读检查附属资源的属性")
            ctx.text(value, place)
    except Exception as exc:
        _incomplete(ctx, f"{where} · 附加 XMP 未完整检查，{exc}")


def _objects(doc, ctx, prefix):
    info, meta = doc.trailer.get("/Info"), doc.Root.get("/Metadata")
    _scan_identifiers(doc.trailer, prefix + "PDF 文件尾字典", ctx)
    if meta is not None:
        _scan_identifiers(meta, prefix + "PDF 文档 XMP 字典", ctx)
    if info is not None:
        for node, path in _dictionaries(info):
            _scan_identifiers(node, prefix + _META + path, ctx)
        _scan_fields(ctx, ((k, str(v), "") for k, v in info.items()
                           if not _info_label(k) and not _identifier(k) and not _record_slot(k,v)
                           and isinstance(v, (pdf.String, pdf.Name))),
                     prefix + _META)
    uri = doc.Root.get("/URI")
    if isinstance(uri, pdf.Dictionary) and isinstance(uri.get("/Base"), pdf.String):
        value = str(uri.Base)
        ctx.add("PDF 链接基址", prefix + "PDF 目录 · URI/Base", value, "info", "仅检查地址，未访问链接")
        ctx.text(value, prefix + "PDF 目录 · URI/Base")
    images, locations = _page_assets(doc, ctx, prefix)
    streams, attachments = set(), []
    metadata = {}
    for obj in doc.objects:
        ref = _ref(obj)
        if ref in {_ref(info), _ref(meta)}:
            continue
        where = locations.get(ref, prefix + _location(obj))
        for node, path in _dictionaries(obj):
            _embedded(node, streams, where + path, ctx)
            _scan_node(node, where + path, ctx)
            child = node.get("/Metadata")
            if child is not None and (meta is None or _ref(child) != _ref(meta)):
                if isinstance(child, pdf.Stream):
                    # A page, image or form may point to XMP whose stream
                    # omits /Type or /Subtype. Follow only the explicit link.
                    metadata[_ref(child)] = (child, where + path + " /Metadata")
                else:
                    _incomplete(ctx, f"{where}{path} · 附加元数据不是可读取的数据流")
        if not isinstance(obj, pdf.Stream):
            continue
        typ, sub = str(obj.get("/Type", "")), str(obj.get("/Subtype", ""))
        if typ == "/EmbeddedFile":
            attachments.append(obj)
        elif sub == "/Image" and ref not in images and "/F" not in obj:
            try:
                _scan_image(pdf.PdfImage(obj), where + " · 图像资源", ctx)
            except Exception as exc:
                _incomplete(ctx, f"{where} · 图像资源未完整读取，{exc}")
        elif typ == "/Metadata":
            metadata.setdefault(ref, (obj, where))
    for stream, where in metadata.values():
        _additional_metadata(stream, where, ctx)
    for obj in attachments:
        if _ref(obj) not in streams:
            _incomplete(ctx, f"{prefix}{_location(obj)} · 发现未能定位文件名的内置附件")


def _scan_revision(data, ctx, prefix):
    with _open(data) as doc:
        plan = _preflight(data, doc)
        for reason in dict.fromkeys(plan.blocked):
            ctx.block(prefix + reason)
        for reason in dict.fromkeys(plan.missing):
            _incomplete(ctx, prefix + reason)
        for key,record in plan.records:
            ctx.record(record,prefix+key,
                       clean=not (plan.readonly or prefix or ctx.depth))
        for label, where, value in plan.personal:
            ctx.text(value, prefix + where)
            ctx.add("PDF " + label, prefix + where, value,
                    "review" if plan.readonly or prefix else "clean",
                    "仅作只读检查" if plan.readonly or prefix else "仅清理独立的文档级个人属性")
        _scan_fields(ctx, plan.fields, prefix + "PDF 文档 XMP")
        _objects(doc, ctx, prefix)
        if not len(doc.pages):
            _incomplete(ctx, prefix + "PDF 无可读取的页面")
        if doc.get_warnings():
            _incomplete(ctx, prefix + "PDF 部分对象解析异常")


def analyze(data: bytes, ext: str, ctx):
    """Report the latest revision and bounded, independently readable past revisions."""
    try:
        _scan_revision(data, ctx, "")
    except pdf.PasswordError:
        _incomplete(ctx, "PDF 已加密，需要打开密码，属性未检查")
        return
    except Exception as exc:
        _incomplete(ctx, f"PDF 结构或属性未能完整检查，{exc}")
        return
    with _open(data) as doc:
        endings = _revision_ends(doc, data)
        if doc.is_linearized and len(endings) <= 2:
            return
        linked = "/Prev" in doc.trailer
    if linked and len(endings) == 1:
        _incomplete(ctx, "PDF 指向历史记录，未能确定完整的旧版本边界")
    consumed = 0
    for i, marker in enumerate(endings[:-1], 1):
        consumed += marker.end()
        if i > 16 or consumed > 384 << 20:
            _incomplete(ctx, "增量历史超过离线复核限额，早期属性未完全检查")
            break
        prefix = f"历史版本 {i} · "
        try:
            _scan_revision(data[:marker.end()] + b"\n", ctx, prefix)
            ctx.add("PDF 增量历史", "历史记录", str(i), "review", "已读取旧版本，保留原始历史")
        except Exception as exc:
            _incomplete(ctx, f"{prefix}无法读取，{exc}")


def _allowed_copy(data, doc):
    plan = _preflight(data, doc)
    if plan.readonly:
        raise ValueError((plan.blocked + plan.missing)[0])
    out = bytearray(data)
    previous = 0
    for start, end, replacement in sorted(plan.edits):
        if not previous <= start < end <= len(data) or len(replacement) != end - start:
            raise ValueError("属性范围重叠或尺寸不符")
        out[start:end] = replacement
        previous = end
    return bytes(out)


def _check_copy(before, candidate=None):
    with _open(before) as old:
        expected = _allowed_copy(before, old)
        # This byte comparison also covers every layer (including hidden ones),
        # annotation, image, form value, attachment, identifier and xref entry.
        if candidate is not None and candidate != expected:
            raise ValueError("目标属性以外的数据发生变化，或个人属性仍有残留")
        with _open(expected) as new:
            checked = _preflight(expected, new)
            if checked.readonly or checked.personal or checked.records:
                raise ValueError("复检时仍含目标个人属性或发现不支持的结构")
            if len(old.pages) != len(new.pages) or not len(old.pages):
                raise ValueError("PDF 页数异常")
            if old.get_xref_table().keys() != new.get_xref_table().keys():
                raise ValueError("交叉引用发生变化")
            if "/Info" in old.trailer:
                remaining = old.trailer.Info.copy()
                keys = [key for key, value in remaining.items() if (_info_label(key) or _record_slot(key,value))
                        and isinstance(value, pdf.String) and str(value).strip()]
                if keys:
                    entry = old.get_xref_table().get(old.trailer.Info.objgen)
                    if entry and entry.type == 2:
                        stream, payload = _info_stream(old, old.trailer.Info, entry, keys)
                        if payload != _parts(new.get_object(stream.objgen), 16 << 20):
                            raise ValueError("压缩属性所在对象流另有改动")
                    for key in keys:
                        del remaining[key]
                if new.trailer.Info.unparse(resolved=True) != remaining.unparse(resolved=True):
                    raise ValueError("非目标文档属性发生变化")
            if "/Metadata" in old.Root:
                raw = _parts(old.Root.Metadata, 8 << 20)
                names, _, _, filtered = _xmp(raw)
                current = _parts(new.Root.Metadata, 8 << 20)
                if names:
                    if current.rstrip() != filtered.rstrip():
                        # Standard XMP packets may have whitespace before the end PI.
                        end = b"<?xpacket end"
                        if (end not in current or end not in filtered or
                                current.rsplit(end, 1)[0].rstrip() != filtered.rsplit(end, 1)[0].rstrip() or
                                current.rsplit(end, 1)[1] != filtered.rsplit(end, 1)[1]):
                            raise ValueError("XMP 其余属性发生变化")
                elif current != raw:
                    raise ValueError("XMP 内容发生变化")
    return expected


def clean(data: bytes, ext: str, ctx) -> bytes:
    """Return a structurally checked candidate. Caller must verify before publishing."""
    if getattr(ctx, "blocks", None) or getattr(ctx, "unknown", None):
        raise ValueError("PDF 受保护或元数据未完整检查，保留原文件")
    try:
        return _check_copy(data)
    except pdf.PasswordError as exc:
        raise ValueError("PDF 已加密，不能清理") from exc


def _render(page):
    width, height = page.get_size()
    scale = 2   # 144 dpi for a standard PDF user unit
    if (not all(math.isfinite(v) and 0 < v <= 16000 for v in (width, height))
            or math.ceil(scale * width) * math.ceil(scale * height) > _MAX_PIXELS):
        raise ValueError("页面尺寸超出渲染限额")
    with closing(page.render(scale=scale, draw_annots=True,
                             force_bitmap_format=pdfium.raw.FPDFBitmap_BGRA)) as bitmap:
        return bitmap.width, bitmap.height, sha256(bitmap.buffer).digest()


def _layout(page):
    return (page.get_size(), page.get_rotation(), page.get_mediabox(), page.get_cropbox(),
            page.get_bleedbox(), page.get_trimbox(), page.get_artbox())


def compare_pages(before: bytes, after: bytes, progress=None) -> list[str]:
    """Compare page layout and rendered pixels without extracting text."""
    issues = []
    try:
        with _PDFIUM, pdfium.PdfDocument(before) as left, pdfium.PdfDocument(after) as right:
            # No scripting engine is needed to draw ordinary AcroForm controls.
            for doc in (left, right):
                if (doc.get_formtype() == pdfium.raw.FORMTYPE_ACRO_FORM
                        and "XFA" not in pdfium.PDFIUM_INFO.flags):
                    doc.init_forms()
            count = len(left)
            if not count or len(right) != count:
                return [f"版面对照页数异常：原件 {count} 页，副本 {len(right)} 页"]
            for i in range(count):
                with closing(left[i]) as a, closing(right[i]) as b:
                    if _layout(a) != _layout(b):
                        issues.append(f"第 {i + 1} 页尺寸、旋转或裁切边界有变化")
                    if _render(a) != _render(b):
                        issues.append(f"第 {i + 1} 页渲染结果有变化")
                if progress is not None:
                    progress(i + 1, count)
    except Exception as exc:
        issues.append(f"页面渲染对照未完成，{exc}")
    return issues


def verify(before: bytes, after: bytes, ext: str, progress=None) -> list[str]:
    try:
        _check_copy(before, after)
    except Exception as exc:
        return [f"PDF 复检未通过，{exc}"]
    return compare_pages(before, after, progress)
