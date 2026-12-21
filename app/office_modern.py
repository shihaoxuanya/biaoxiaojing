"""Read Office Open XML packages without opening Office, running code or resolving links."""
from __future__ import annotations

from collections import Counter
from copy import copy
from dataclasses import dataclass
from datetime import datetime
from io import BytesIO
import base64
import binascii
import posixpath
import re
import struct
from urllib.parse import unquote
from zipfile import ZipFile

from lxml import etree as ET

from scan_context import plain_xml_text, reserved
from device_choice import device_kind, keeping_devices
from encoded_metadata import decode, eligible_name, private_slot
from identifiers import classify, normalized_key, personal_property, protected_origin, standalone_contact


_CP = "http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
_DC = "http://purl.org/dc/elements/1.1/"
_TERMS = "http://purl.org/dc/terms/"
_XSI_TYPE = "{http://www.w3.org/2001/XMLSchema-instance}type"
_OD = ("http://schemas.openxmlformats.org/officeDocument/2006/",
       "http://purl.oclc.org/ooxml/officeDocument/")
_EXTENDED = {s + "extended-properties" for s in _OD}
_CUSTOM = {s + "custom-properties" for s in _OD}
_VT = {s + "docPropsVTypes" for s in _OD}
_WORD = {"http://schemas.openxmlformats.org/wordprocessingml/2006/main",
         "http://purl.oclc.org/ooxml/wordprocessingml/main"}
_SHEET = {"http://schemas.openxmlformats.org/spreadsheetml/2006/main",
          "http://purl.oclc.org/ooxml/spreadsheetml/main"}
_X14 = "http://schemas.microsoft.com/office/spreadsheetml/2009/9/main"
_X15AC = "http://schemas.microsoft.com/office/spreadsheetml/2010/11/ac"
# These otherwise ambiguous attribute names only have identity/path semantics
# in their own Office schema. Never treat every @name, @ed or @url as a person.
_SCOPED_FIELDS = {
    **{f"{{{ns}}}permStart": ("ed", "编辑权限账号") for ns in _WORD},
    **{f"{{{ns}}}userInfo": ("name", "修订参与者") for ns in _SHEET},
    **{f"{{{ns}}}pivotCacheDefinition": ("refreshedBy", "透视缓存刷新者") for ns in _SHEET},
    **{f"{{{ns}}}protectedRange": ("securityDescriptor", "编辑权限描述符") for ns in _SHEET | {_X14}},
    f"{{{_X15AC}}}absPath": ("url", "工作簿绝对路径"),
}
_FILE_TARGET = re.compile(r"^(?:file:|[a-z]:[/\\]|[/\\]{2}|\.\.?[/\\]|/(?:home|users)/)", re.I)
_IMAGES = (".png", ".jpg", ".jpeg", ".jfif", ".bmp", ".tif", ".tiff",
           ".gif", ".webp", ".emf", ".wmf", ".svg", ".heic", ".ico")
_MAX_XML = 64 << 20
_AUTO = {"author": "作者", "last": "上次保存者", "manager": "经理", "company": "公司"}
_W15 = "http://schemas.microsoft.com/office/word/2012/wordml"
_X18 = "http://schemas.microsoft.com/office/spreadsheetml/2018/threadedcomments"
_ALIASES = {
    "author": {"creator", "author", "authors", "作者", "创建者"},
    "last": {"lastmodifiedby", "lastsavedby", "上次保存者", "最后保存者", "上次修改者", "最后修改者"},
    "manager": {"manager", "经理", "管理者"},
    "company": {"company", "公司", "公司名称", "组织", "单位", "organization", "organisation"},
}
_CUSTOM_SAFE = {"作者": "author", "author": "author", "上次保存者": "last", "lastsavedby": "last"}
_PHONE_OR_NAME = re.compile(r"姓名|负责人|联系人|电话|手机|邮箱|邮件|身份证|单位|公司|组织|"
                            r"author|company|organisation|organization|username|email|phone|contact", re.I)


def _xml(raw):
    if len(raw) > _MAX_XML:
        raise ValueError("单个 XML 部件超出安全限额")
    parser = ET.XMLParser(load_dtd=False, resolve_entities=False, no_network=True,
                          huge_tree=False, recover=False, strip_cdata=False)
    root = ET.fromstring(raw, parser)
    if root.getroottree().docinfo.doctype:
        raise ValueError("文档含 DTD 声明，无法安全解析")
    return root


def _local(name):
    return name.rsplit("}", 1)[-1] if isinstance(name, str) else ""


def _attr(node, key, default=""):
    if key in node.attrib:
        return node.get(key)
    return next((v for k, v in node.items() if _local(k) == key), default)


def _on(value):
    return value.lower() not in ("0", "false", "off", "no", "none")


def _members(zf):
    infos = zf.infolist()
    if len(infos) > 10000 or sum(i.file_size for i in infos) > 512 << 20:
        raise ValueError("Office 包超出安全限额")
    seen = set()
    for info in infos:
        name = unquote(info.filename).replace("\\", "/").casefold()
        if (name in seen or name.startswith("/") or ".." in name.split("/")
                or "\\" in info.filename or info.flag_bits & 1):
            raise ValueError("Office 包含重复、加密或不安全的部件")
        seen.add(name)
    if "[content_types].xml" not in seen:
        raise ValueError("缺少 Office 内容类型清单")
    return [i.filename for i in infos]


@dataclass
class _Property:
    part: str
    label: str
    node: ET._Element
    role: str = ""
    manual: bool = False
    custom: bool = False


def _properties(part, root):
    """Only standard scalar values and a small set of unambiguous personal fields."""
    for child in root.iterchildren(tag=ET.Element):
        name, ns = _local(child.tag), ET.QName(child).namespace
        if root.tag == f"{{{_CP}}}coreProperties":
            role = {(_DC, "creator"): "author", (_CP, "lastModifiedBy"): "last"}.get((ns, name), "")
            yield _Property(part, _AUTO.get(role, name), child, role)
        elif ET.QName(root).namespace in _EXTENDED and ns in _EXTENDED:
            if name in ("Manager", "Company", "Template", "HyperlinkBase", "Application", "AppVersion"):
                label = {"Manager": "经理", "Company": "公司", "Template": "模板",
                         "HyperlinkBase": "超链接基址", "Application": "创建程序", "AppVersion": "程序版本"}[name]
                yield _Property(part, label, child, name.lower() if name in ("Manager", "Company") else "",
                                name == "HyperlinkBase")
            elif classify(name) or personal_property(name) or _key(name) in (_DEVICE_KEYS|_LOCATION_KEYS):
                yield _Property(part,name,child,manual=True)
        elif ET.QName(root).namespace in _CUSTOM and name == "property":
            key = child.get("name", "")
            scalar = (len(child) == 1 and isinstance(child[0].tag, str)
                      and ET.QName(child[0]).namespace in _VT
                      and _local(child[0].tag) in ("lpwstr", "lpstr", "bstr")
                      and not child.get("linkTarget"))
            role = _CUSTOM_SAFE.get(key.casefold(), "") if scalar else ""
            if scalar and not role and personal_property(key):
                role="personal"
            if (part == "docProps/custom.xml" and scalar and not role
                    and set(child.attrib)=={"fmtid","pid","name"} and not child[0].attrib
                    and child.get("fmtid","").upper()=="{D5CDD505-2E9C-101B-9397-08002B2CF9AE}"
                    and re.fullmatch(r"[1-9][0-9]{0,8}",child.get("pid",""))
                    and int(child.get("pid"))>=2 and not len(child[0])
                    and (contact := standalone_contact(key,child[0].text))
                    and not (keeping_devices() and device_kind(contact))):
                role="standalone"
            yield _Property(part, key, child[0] if scalar else child, role,
                            bool(_PHONE_OR_NAME.search(key) or key.casefold() in _CUSTOM_SAFE), True)
        elif classify(name):
            yield _Property(part,name,child)


def _field_references(instruction, refs):
    # Field instructions often span runs. Unresolved/indirect property names are unsafe.
    upper = instruction.upper()
    if re.search(r"COMMONDATA|DOCVARIABLE|\b(?:MACROBUTTON|ADDIN|DDE|DDEAUTO)\b", upper):
        refs.add("commondata")
    if re.search(r"\b(?:DOCVARIABLE|DOCPROPERTY|INFO|MERGEFIELD)\b", upper):
        refs.add("personal")
    if re.search(r"\b(?:DOCPROPERTY|INFO)\b", upper):
        refs.add("optional")  # Built-in property names can be localized or indirect.
    for keyword, key in (("CREATEDATE", "created"), ("SAVEDATE", "modified"),
                         ("PRINTDATE", "lastPrinted"), ("REVNUM", "revision"),
                         ("TEMPLATE", "template"), ("TITLE", "title"), ("SUBJECT", "subject")):
        if re.search(r"\b" + keyword + r"\b", upper):
            refs.add(key)
    if re.search(r"\bAUTHOR\b", upper):
        refs.add("author")
    if re.search(r"\bLASTSAVEDBY\b", upper):
        refs.add("last")
    if re.search(r"\bCOMPANY\b", upper):
        refs.add("company")
    if re.search(r"\bMANAGER\b", upper):
        refs.add("manager")
    for match in re.finditer(r'\bDOCPROPERTY\b\s*(?:"([^"]*)"|([^\s\\{}]+))?', upper):
        key = re.sub(r"\s+", "", match[1] or match[2] or "").casefold()
        roles = {r for r, keys in _ALIASES.items() if key in keys}
        refs.update(roles or _AUTO.keys())


def _check_container(identifier, blocked):
    key = identifier.casefold()
    if any(marker in key for marker in ("vbaproject", "macroenabled", "macrosheet", "vba.data")):
        blocked.add("含宏或启用宏的格式，仅作只读检查")
    if any(marker in key for marker in ("_xmlsignatures/", "digital-signature", "vbaprojectsignature")):
        blocked.add("检测到数字签名，禁止改写签名覆盖的内容")
    if "activex" in key:
        blocked.add("含 ActiveX 控件，无法确认对个人属性的依赖")


def _target_part(relfile, target):
    base = posixpath.dirname(posixpath.dirname(relfile))
    return posixpath.normpath(posixpath.join(base, unquote(target.split("#", 1)[0]))).lstrip("/")


def _relationships(part, root, ctx, blocked, attachments, images, printers):
    for rel in root.iterchildren(tag=ET.Element):
        typ, target = rel.get("Type", ""), rel.get("Target", "")
        _check_container(typ, blocked)
        kind = typ.rsplit("/", 1)[-1].lower()
        if (rel.get("TargetMode", "").lower() == "external" or
                re.match(r"^(?:[a-z][\w+.-]*:|[/\\]{2})", target, re.I)):
            if ctx:
                place = part + " / " + rel.get("Id", "")
                local = _FILE_TARGET.match(unquote(target))
                if local:
                    ctx.add("外部链接", place, target, "review", "本地或共享文件引用，未访问目标")
                elif kind in {"attachedtemplate", "externallinkpath", "mailmergesource", "mailmergeheadersource"}:
                    ctx.add("关联模板路径" if kind == "attachedtemplate" else "外部资源路径",
                            place, target, "review", "保留关联资源的实际位置，未访问目标")
                ctx.text(unquote(target), place)
            if kind != "hyperlink":
                blocked.add("存在外部资源引用，保留原件且不访问目标")
            continue
        path = _target_part(part, target)
        if kind in ("package", "oleobject"):
            attachments.add(path)
        elif kind == "image":
            images.add(path)
        elif kind == "printersettings":
            printers.add(path)


def _printer_settings(ctx, part, zf):
    """[MS-OI29500] 2.1.34. Only the fixed public dmDeviceName, never driver bytes."""
    length = zf.getinfo(part).file_size
    # Both dmSize and dmDriverExtra are unsigned 16-bit integers.
    if length > 2 * 65535:
        ctx.incomplete(part + " 打印机设置超过 DEVMODE 大小上限")
        return
    with zf.open(part) as stream:
        raw = stream.read(72)  # DEVMODEW ends dmDriverExtra at offset 72.
    matches = []
    for width, encoding, max_public in ((64, "utf-16-le", 220), (32, "ascii", 156)):
        if length < width + 12:
            continue
        public, private = struct.unpack_from("<HH", raw, width + 4)
        if not width + 12 <= public <= max_public or public + private != length:
            continue
        # The ANSI variant does not specify its code page. Do not guess one.
        try:
            unit = 2 if width == 64 else 1
            end = next((i for i in range(0, width, unit) if raw[i:i+unit] == b"\0" * unit), width)
            text = raw[:end].decode(encoding)
        except UnicodeDecodeError:
            continue
        if text.strip() and text.isprintable():
            matches.append((text, private))
    if len(matches) != 1:
        ctx.incomplete(part + " 打印机设置格式或名称编码无法核实，未推断设备信息")
        return
    name, private = matches[0]
    place = part + " / DEVMODE / dmDeviceName"
    reason = "打印配置中的名称可能被截短，无法据此确认实际设备"
    if private:
        reason += f"。另有 {private} 字节驱动私有数据未解析"
    ctx.add("设备标识字段 · printerName", place, name, "review", reason)
    ctx.text(name, place)


def _scan_fields(root, refs, blocked):
    # Check even headers, glossary, footnotes, comments and alternate representations.
    pieces = []
    for node in root.iter(tag=ET.Element):
        name = _local(node.tag)
        if name in ("delInstrText", "altChunk", "mailMerge", "docVarsChange"):
            refs.add("commondata")
        if name in ("instrText", "delInstrText"):
            if any(_local(a.tag) in ("del","ins","moveFrom","moveTo","AlternateContent")
                   for a in node.iterancestors()):
                refs.add("commondata")
            pieces.append(node.text or "")
        elif name == "fldChar":
            pieces.append(" ")
        elif name == "fldSimple":
            _field_references(_attr(node, "instr"), refs)
        elif name == "dataBinding":
            # Named prefixes are arbitrary and XPath expressions may be indirect.
            refs.update(_AUTO)
            refs.update(("personal", "optional"))
        elif name in ("attachedTemplate", "updateStyles"):
            refs.add("template")
        elif name in ("documentProtection", "writeProtection", "sheetProtection", "workbookProtection"):
            flags = {"documentProtection": ("enforcement",), "sheetProtection": ("sheet", "objects", "scenarios"),
                     "workbookProtection": ("lockStructure", "lockWindows", "lockRevision")}
            if name == "writeProtection" or any(_on(_attr(node, key, "0")) for key in flags[name]):
                blocked.add("文档或工作表启用了保护，仅作只读检查")
        elif name in ("f", "formula", "formula1", "formula2", "definedName",
                      "calculatedColumnFormula", "totalsRowFormula"):
            # Inspect only active function references for rewrite safety.
            # Ignore quoted literals and sheet names. Never evaluate a formula.
            formula = re.sub(r'''["](?:[^"]|"")*["]|['](?:[^']|'')*[']''', "", node.text or "")
            for field in re.findall(r"\b(TITLE|SUBJECT)\s*\(", formula, re.I):
                refs.add(field.lower())
            if re.search(r"\b(?:DOCPROPERTY|GET\.DOCUMENT|GET\.WORKBOOK|AUTHOR|LASTSAVEDBY|COMPANY|MANAGER|"
                         r"CREATEDATE|SAVEDATE|PRINTDATE|REVNUM|TEMPLATE|APPLICATION|APPVERSION|KSOPRODUCTBUILDVER)\b",
                         formula, re.I):
                refs.update(_AUTO)
                refs.update(("personal", "optional"))
            if re.search(r"\b(?:EXEC|REGISTER|CALL|RUN|EVALUATE|AUTO_OPEN|AUTO_CLOSE)\s*\(", formula, re.I):
                blocked.add("检测到宏函数，仅作只读检查")
    if pieces:
        _field_references("".join(pieces), refs)


_CORE_RECORDS = {
    "title": (_DC, "标题"), "subject": (_DC, "主题"),
    "created": (_TERMS, "创建时间"), "modified": (_TERMS, "修改时间"),
    "lastPrinted": (_CP, "上次打印时间"), "revision": (_CP, "修订次数"),
}
_APP_RECORDS = {"Template": "template", "Application": "application", "AppVersion": "appversion"}
_BUILD_VERSION = r"[0-9]{1,8}(?:\.[0-9]{1,8}){1,5}"
_PRODUCT = re.compile(
    r"(?:(?:Microsoft(?:®)? (?:Office )?(?:Word|Excel)|LibreOffice|OpenOffice|WPS (?:Office|Writer|Spreadsheets))"
    rf"(?:[ _/]{_BUILD_VERSION})?|WPS Office_{_BUILD_VERSION}_"
    r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12})", re.I)
_TEMPLATE_NAME = re.compile(r"[\w][\w .()-]{0,127}\.(?:dot[xm]?|xlt[xm]?|wpt|ett)", re.I)


def _standard_timestamp(node, value):
    if node.attrib:
        if set(node.attrib) != {_XSI_TYPE} or ET.QName(node).namespace != _TERMS:
            return False
        prefix, _, name = node.get(_XSI_TYPE).partition(":")
        if not prefix or node.nsmap.get(prefix) != _TERMS or name != "W3CDTF":
            return False
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
                        r"(?:\.[0-9]{1,9})?(?:Z|[+-][0-9]{2}:[0-9]{2})?", value):
        return False
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
        return True
    except ValueError:
        return False


def _optional_property(prop, refs, blocked, ctx, edits, counts):
    """Only drop an independent optional element. Never blank XML dates or change a template link."""
    node = prop.node
    tag, ns = _local(node.tag), ET.QName(node).namespace
    if prop.custom:
        if prop.label.casefold() not in ("icv", "ksoproductbuildver"):
            return False
    elif prop.label not in _CORE_RECORDS and tag not in _APP_RECORDS:
        return False
    value = "".join(node.itertext())
    raw = value.strip()
    place = prop.part + " / " + prop.label
    if prop.custom and prop.label.casefold() == "icv":
        if ctx and raw:
            ctx.add("自定义文档属性", place, value, "info", "此自定义标识的用途尚未确认，保留原值")
            ctx.text(value, place)
            if node.get("linkTarget"):
                ctx.text(unquote(node.get("linkTarget")), place + " / 关联源")
        return True
    if prop.custom and prop.label.casefold() == "ksoproductbuildver":
        role = "personal"
        parent = node.getparent()
        valid = (prop.part == "docProps/custom.xml" and ns in _VT and tag in ("lpwstr", "lpstr", "bstr")
                 and not node.attrib and ET.QName(parent).namespace in _CUSTOM
                 and _local(parent.tag) == "property" and len(parent) == 1 and not (parent.text or "").strip()
                 and set(parent.attrib) == {"fmtid", "pid", "name"}
                 and parent.get("fmtid").upper() == "{D5CDD505-2E9C-101B-9397-08002B2CF9AE}"
                 and re.fullmatch(r"[1-9][0-9]{0,8}", parent.get("pid")) and int(parent.get("pid")) >= 2
                 and counts[("pid", prop.part, parent.get("pid"))] == 1
                 and re.fullmatch(rf"(?:[0-9]{{1,8}}-)?{_BUILD_VERSION}", raw))
        if valid:
            node = parent
        elif ctx and node.get("linkTarget"):
            ctx.text(unquote(node.get("linkTarget")), place + " / 关联源")
    elif not prop.custom and prop.label in _CORE_RECORDS:
        role = prop.label
        expected, description = _CORE_RECORDS[role]
        place += "（" + description + "）"
        valid = prop.part == "docProps/core.xml" and ns == expected
        if role in ("title", "subject"):
            # The core property is independent of body headings, sheet names
            # and custom properties with a similar label.
            valid = (valid and node.getparent().tag == f"{{{_CP}}}coreProperties"
                     and plain_xml_text(node) and not reserved(raw))
        elif role == "revision":
            valid = valid and not node.attrib and re.fullmatch(r"[0-9]{1,10}", raw)
        else:
            valid = valid and _standard_timestamp(node, raw)
    elif not prop.custom and tag in _APP_RECORDS and ns in _EXTENDED:
        role = _APP_RECORDS[tag]
        valid = prop.part == "docProps/app.xml" and not node.attrib
        if role == "application":
            valid = valid and _PRODUCT.fullmatch(raw)
        elif role == "template":
            if (valid and not len(node) and raw.casefold() == "normal"
                    and counts[(prop.part,prop.label.casefold())] == 1):
                if ctx:
                    ctx.add("文档属性", place, value, "info", "")
                return True
            valid = valid and _TEMPLATE_NAME.fullmatch(raw) and not reserved(raw)
        else:
            valid = valid and re.fullmatch(_BUILD_VERSION, raw)
    else:
        return False
    if not raw:
        return True
    if blocked or getattr(ctx, "depth", 0):
        reason = "受保护文件或嵌入附件仅检查，保留原值"
    elif role in refs or (not prop.custom and "optional" in refs):
        reason = "域、公式、内容控件或关联模板可能依赖此属性，保留原值"
    elif (not valid or len(prop.node) or (node.tail or "").strip() or (prop.node.tail or "").strip()
          or counts[(prop.part, prop.label.casefold())] > 1 or protected_origin(prop.label, raw)):
        reason = "属性格式、来源或关联关系无法确认，保留原值"
    else:
        reason = ""
        node.getparent().remove(node)
        edits.add(prop.part)
    if ctx:
        kind = "自定义文档属性" if prop.custom else "文档属性"
        if reason:
            ctx.add(kind, place, value, "review", reason)
            ctx.text(value, place)
        else:
            # A validated software version or WPS product string with a GUID can
            # resemble an IP or a device identifier to the generic text matcher.
            getattr(ctx, "_entry", ctx.add)(kind, place, value, "clean", "未发现引用的独立可选属性")
    return True


def _private_record(prop, value, refs, blocked, ctx, counts, edits):
    """A wholly private scalar can be erased. Never rewrite part of an opaque record."""
    rec = decode(value, prop.label)
    if not rec.private_only or not eligible_name(prop.label):
        return False
    node = prop.node
    parent = node.getparent()
    if (blocked or getattr(ctx, "depth", 0) or "personal" in refs or
            prop.part != "docProps/custom.xml" or ET.QName(node).namespace not in _VT or
            _local(node.tag) not in ("lpwstr","lpstr","bstr") or len(node) or node.attrib or
            len(parent) != 1 or _local(parent.tag) != "property" or ET.QName(parent).namespace not in _CUSTOM or
            (parent.text or "").strip() or (parent.tail or "").strip() or (node.tail or "").strip() or
            set(parent.attrib) != {"fmtid","pid","name"} or
            parent.get("fmtid").upper() != "{D5CDD505-2E9C-101B-9397-08002B2CF9AE}" or
            not re.fullmatch(r"[1-9][0-9]{0,8}", parent.get("pid")) or int(parent.get("pid")) < 2 or
            counts[("pid",prop.part,parent.get("pid"))] != 1 or
            counts[(prop.part,prop.label.casefold())] != 1):
        return False
    place = prop.part + " / " + prop.label
    if ctx:
        if hasattr(ctx,"record"):
            ctx.record(rec,place,clean=True,reason="整条记录仅含个人字段，未发现引用。清空值并保留属性定义")
        else:
            for kind,path,text in rec.hits:
                ctx.add(kind,place+path,text,"clean","无引用的独立属性")
    node.text = None
    edits.add(prop.part)
    return True


def _report_properties(props, refs, blocked, ctx):
    edits = set()
    counts = Counter((p.part, p.label.casefold()) for p in props)
    counts.update(("pid", p.part, _attr(p.node if _local(p.node.tag) == "property"
                                       else p.node.getparent(), "pid")) for p in props if p.custom)
    for prop in props:
        if _optional_property(prop, refs, blocked, ctx, edits, counts):
            continue
        place = prop.part + " / " + prop.label
        if prop.custom and ctx:
            ctx.text(prop.label, place + " / 属性名")
            if prop.node.get("linkTarget"):
                ctx.text(unquote(prop.node.get("linkTarget")), place + " / 关联源")
        value = "".join(prop.node.itertext())
        if (classify(prop.label) or prop.manual) and not value.strip():
            value=_attr(prop.node,"val") or _attr(prop.node,"value")
        if not value.strip():
            continue
        if prop.custom and _private_record(prop,value,refs,blocked,ctx,counts,edits):
            continue
        reason = ""
        action = "review" if prop.manual else "info"
        if not prop.custom and prop.label == "模板" and _FILE_TARGET.match(unquote(value)):
            action, reason = "review", "模板包含本地或共享位置，保留原引用"
        if prop.custom and not prop.role and not len(prop.node) and action == "info":
            raw = unquote(value.strip())
            if _FILE_TARGET.match(raw):
                action, reason = "review", "自定义属性中有文件路径，保留未知用途的属性"
            elif re.fullmatch(r"[\w.+%-]{1,64}@[\w.-]{1,240}\.[\w-]{2,63}", raw):
                action, reason = "review", "自定义属性中有疑似邮箱，保留未知用途的属性"
        private=standalone_contact(prop.label,value) if prop.role=="standalone" else None
        if prop.role:
            if blocked or getattr(ctx,"depth",0):
                reason = "该文件仅作只读检查"
            elif protected_origin(prop.label,value) or (reserved(value) and not (private and
                    ("地址" in private or (normalized_key(prop.label)=="hdid" and
                                          re.fullmatch(r"[A-Fa-f0-9]{32}",value))))):
                reason = "属性含可能的设备、网络或来源标识，保留原值"
            elif prop.role in refs or (prop.custom and "personal" in refs):
                reason = "字段、公式或内容控件可能引用此属性，清除会影响显示或计算"
            elif len(prop.node):
                reason = "复杂属性值需人工确认"
            else:
                prop.node.text = None
                edits.add(prop.part)
            action = "review" if reason else "clean"
        if ctx:
            if not prop.custom and not prop.role:
                labels = {"description":"说明",
                          "keywords":"关键词", "category":"类别", "identifier":"文档标识"}
                if prop.label in labels:
                    place += "（" + labels[prop.label] + "）"
            identity=classify(prop.label)
            if private and action=="clean":
                if hasattr(ctx,"personal_scalar"):ctx.personal_scalar(prop.label,place,value)
                else:ctx.add(private,place,value,"clean","独立个人自定义属性")
                continue
            if identity and action!='clean':
                ctx.add(identity[0], place, value, "review", reason or identity[1])
            elif identity:
                ctx.add(identity[0],place,value,'clean','未发现引用的个人文档属性')
            else:
                ctx.add("自定义文档属性" if prop.custom else "文档属性", place, value, action, reason)
            ctx.text(value, place)
    return edits


# Only named metadata may reach the evidence collector. In particular, do not
# treat runs, cell values, shared strings, deletion history, notes or drawing
# descriptions as a source of identity data.
_OWNER_KEYS = {
    "author", "creator", "initials", "userid", "username", "email", "displayname",
    "lasteditor", "lastmodifiedby", "lastsavedby", "provideruserid", "ownerid",
    "useremail", "authorname", "createdby", "modifiedby",
    "作者", "用户名", "用户名称", "上次保存者", "最后修改者",
}
_DEVICE_KEYS = {
    "ip", "ipaddress", "ipv4", "ipv6", "mac", "macaddress", "hostname",
    "localip", "localipaddress", "clientip", "sourceip", "clientipaddress", "macaddr",
    "localmac", "本机ip", "本机ip地址", "物理地址", "网卡地址",
    "computername", "machinename", "computerid", "deviceid", "machineid",
    "ip地址", "mac地址", "计算机名", "主机名", "机器码", "设备码",
}
_LOCATION_KEYS = {
    "href", "path", "url", "src", "sourcefile", "sourceconnectionfile", "odcfile",
    "connection", "server", "serveraddress", "database", "filelocation", "filepath",
    "sourcepath", "originalpath", "templatepath", "文件路径", "来源路径", "服务器地址",
}


def _key(raw):
    return re.sub(r"[\s_-]", "", raw).casefold()


def _other_metadata(ctx, part, root, already_reported=()):
    custom = part.lower().startswith("customxml/")
    settings = part.lower().endswith("/settings.xml")
    metadata_part = custom or settings or part.lower().startswith(("docprops/", "xl/persons/"))
    pairs = {"docvar","property","prop","entry","item","param","parameter","field","metadata","setting","record"}

    def attribute(place, key, val, comment=False, provider=""):
        if not val or not val.strip():
            return
        identity=classify(key)
        if identity:
            kind,why=identity
            if provider and normalized_key(key) in ("userid","provideruserid"):
                why += "。providerId 为 " + provider
            ctx.add(kind, place, val, "review", why)
        elif key in _OWNER_KEYS or personal_property(key):
            ctx.add("批注署名" if comment else "编辑者或用户属性", place, val, "review",
                    "保留关联的署名与账号信息")
        elif key in _DEVICE_KEYS:
            ctx.add("设备或网络属性", place, val, "review", "仅核对底层属性，未改写")
        elif key not in _LOCATION_KEYS:
            return
        ctx.text(unquote(val) if key in _LOCATION_KEYS else val, place)

    for node in root.iter(tag=ET.Element):
        name = _local(node.tag)
        if name=="docVar" and node in already_reported:
            continue  # Scan the replacement value only after saving and reopening.
        if name in ("t","v","f","delText","instrText","delInstrText") and not node.attrib:
            continue
        named_metadata=metadata_part and (personal_property(name) or _key(name) in (_DEVICE_KEYS|_LOCATION_KEYS|_OWNER_KEYS))
        if not node.attrib and not custom and name not in ("author", "creator", "lastModifiedBy") and not classify(name) and not named_metadata:
            continue
        place = f"{part} / {name}"
        scoped = _SCOPED_FIELDS.get(node.tag)
        if scoped:
            key, kind = scoped
            value = _attr(node, key)
            if value.strip():
                loc = place + " / " + key
                ctx.add(kind, loc, value, "review", "仅核对文件内的关联属性，未更改引用或权限")
                ctx.text(value, loc)
        comment = name in ("author", "comment", "person", "threadedComment")
        element_key=_key(name)
        provider=_attr(node,"providerId")
        # Spreadsheet comments store their authors as elements, Word stores
        # user attributes on the revision or comment itself.
        if classify(name):
            value=_attr(node,"val") or _attr(node,"value") or node.text
            if not value or not value.strip():
                ctx.incomplete(place+" 标识字段缺少可读取的值")
            else:
                attribute(place, name, value, comment,provider)
        elif name in ("author", "creator", "lastModifiedBy") or custom or named_metadata:
            attribute(place, element_key, _attr(node,"val") or _attr(node,"value") or node.text, comment)
        if element_key=="docvar" or (metadata_part and element_key in pairs):
            var_name = _attr(node,"name") or _attr(node,"key")
            value = _attr(node,"val") or _attr(node,"value") or node.text
            if (not value or not value.strip()) and len(node)==1 and _local(node[0].tag).lower() in (
                    "value","val","lpstr","lpwstr","bstr","i4","i8","ui4","ui8","string"):
                value=node[0].text
            loc=place+" / "+var_name
            if classify(var_name) and (not value or not value.strip()):
                ctx.incomplete(loc+" 标识字段缺少可读取的值")
            elif var_name:
                attribute(loc, _key(var_name), value, provider=provider)
                if not classify(var_name) and _key(var_name) not in (_OWNER_KEYS|_DEVICE_KEYS|_LOCATION_KEYS):
                    ctx.text(value, loc)
        elif custom and not named_metadata and not classify(name) and not len(node):
            # Encoded custom XML fields only. Never search ordinary body-like text.
            val = node.text or ""
            if val and hasattr(ctx,"record") and re.search(r"(?i)metadata|record|customprop|payload|docer|encoded|userinfo|deviceinfo",name):
                rec = decode(val,name)
                if rec.layers or rec.issues:ctx.record(rec,place)
        if settings and element_key in ("docid","rsidroot"):
            value=_attr(node,"val")
            if value:
                ctx.add("文档标识" if element_key=="docid" else "修订记录标识",place,value,"info",
                          "保留文档标识，不能据此确定作者或设备" if element_key=="docid" else
                          "记录文档最初编辑会话，保留以免影响版本对照和合并")
        for raw, value in node.items():
            attr = _local(raw)
            if scoped and attr == scoped[0]:
                continue
            if name == "table" and attr == "displayName" and ET.QName(node).namespace in _SHEET:
                continue  # A spreadsheet table label, not its editor's display name.
            attribute(place + " / " + attr, _key(attr), value, comment, provider)


def _single_commondata_hdid(value):
    """Only the tested Base64/JSON shape, never a generic record or a substring."""
    if not isinstance(value,str) or len(value)>4096:
        return None
    try:
        raw=base64.b64decode(value,validate=True)
    except (ValueError,binascii.Error):
        return None
    if base64.b64encode(raw).decode("ascii")!=value:
        return None
    # The shared decoder below independently requires valid JSON.
    match=re.fullmatch(rb'\s*\{\s*"hdid"\s*:\s*"([0-9a-fA-F]{32})"\s*\}\s*',raw)
    if not match:
        return None
    rec=decode(value,"commondata")
    if (not rec.private_only or rec.layers!=2 or len(rec.hits)!=1 or
            rec.hits[0][1:]!=(" / Base64 / JSON / hdid",match[1].decode("ascii"))):
        return None
    # Use the same identifier category as other editable device attributes.
    rec.hits[0]=("设备标识字段 · hdid",*rec.hits[0][1:])
    return rec


def _optional_contacts(root,part,refs,ctx):
    """Keep authors, revision links and comment GUIDs intact; remove optional contacts."""
    touched=set()
    variables=Counter(_attr(node,"name").strip().casefold() for node in root.iter("{*}docVar"))
    for node in list(root.iter(tag=ET.Element)):
        parent=node.getparent()
        if parent is None:continue
        if (part=='word/people.xml' and node.tag==f'{{{_W15}}}presenceInfo'
                and parent.tag==f'{{{_W15}}}person' and len(node)==0
                and not (node.text or '').strip() and not (node.tail or '').strip()
                and set(node.attrib)=={f'{{{_W15}}}userId',f'{{{_W15}}}providerId'}):
            user,provider=_attr(node,'userId'),_attr(node,'providerId')
            if not user.strip() or protected_origin(provider,user) or reserved(user):continue
            if ctx:
                ctx.add('账号标识 · userId',part+' / presenceInfo / userId',user,'clean',
                        '可选联系人信息，保留批注署名。providerId 为 '+provider)
            parent.remove(node)
            touched.add(node)
        elif (part.startswith('xl/persons/') and node.tag==f'{{{_X18}}}person'
              and parent.tag==f'{{{_X18}}}personList' and node.get('id') and node.get('displayName')):
            user,provider=node.get('userId',''),node.get('providerId','')
            if (not user.strip() or len(node) or provider.casefold()=='peoplepicker'
                    or protected_origin(provider,user) or reserved(user)):continue
            if ctx:
                ctx.add('账号标识 · userId',part+' / person / userId',user,'clean',
                        '可选联系人信息，保留人员编号。providerId 为 '+provider)
            del node.attrib['userId']
            node.attrib.pop('providerId',None)
            touched.add(node)
        elif (part=='word/settings.xml' and _local(node.tag)=='docVar' and ET.QName(node).namespace in _WORD
              and _local(parent.tag)=='docVars' and not len(node) and len(node.attrib)==2
              and 'personal' not in refs and not (node.text or '').strip() and not (node.tail or '').strip()):
            name,val=_attr(node,'name'),_attr(node,'val')
            if variables[name.casefold()]!=1:continue
            if name=="commondata" or private_slot(name,val):
                ns=ET.QName(node).namespace
                if (parent.tag!=f'{{{ns}}}docVars' or parent.getparent() is not root or
                        root.tag!=f'{{{ns}}}settings' or set(node.attrib)!={f'{{{ns}}}name',f'{{{ns}}}val'}):
                    continue
                if name=="commondata":
                    if (refs.intersection({"commondata","template"}) or parent.attrib or
                            len(root.findall("{*}docVars"))!=1):
                        continue
                    rec=_single_commondata_hdid(val)
                    if rec is None:continue
                    if ctx:ctx.record(rec,part+' / docVar / '+name,clean=True,
                                      reason='未发现引用，仅清理独立的 hdid')
                    # Preserve the variable, its format and all sibling entries.
                    node.set(f'{{{ns}}}val',base64.b64encode(b'{}').decode('ascii'))
                    touched.add(node)
                    continue
                if ctx:ctx.record(decode(val,name),part+' / docVar / '+name,clean=True)
            else:
                if not (personal_property(name) and val.strip()) or reserved(val) or protected_origin(name,val):continue
                key=classify(name)
                if ctx:ctx.add(key[0] if key else '个人文档变量',part+' / docVar / '+name,val,'clean','未发现动态域引用')
            parent.remove(node)
            if not len(parent) and not parent.attrib and parent.getparent() is not None:
                parent.getparent().remove(parent)
            touched.add(node)
    return touched


def _image_change(data,name,ctx):
    """Only mark evidence actually removed by the lossless image processor."""
    from scan_context import Context
    from image_privacy import cleaned_image
    target=ctx if ctx is not None else Context()
    pos=len(target.items)
    target.image(data,name)
    before=target.items[pos:]
    if not before or target.depth or target.unknown:return None
    candidate=cleaned_image(data)
    if candidate==data:return None
    check=Context()
    check.image(candidate,name)
    if check.unknown:return None
    key=lambda row:(row["kind"],row["where"],row["value"])
    left={key(item) for item in check.items}
    removed=[item for item in before if key(item) not in left]
    if not removed or left-{key(item) for item in before}:return None
    if any(not i['kind'].startswith('图片属性 · ') or protected_origin(i['kind'],i['value'])
           or reserved(i['value']) for i in removed):return None
    for item in removed:
        item.update(action='clean',reason='只清除图片属性，保留像素、方向和分辨率')
    return candidate


def _handle_attachment(ctx, name, data):
    # OLE wrappers sometimes contain a single OOXML "Package" stream.
    if data.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        try:
            import olefile
            with olefile.OleFileIO(BytesIO(data)) as ole:
                if ole.exists("Package") and ole.get_size("Package") <= _MAX_XML:
                    payload = ole.openstream("Package").read()
                    if payload.startswith(b"PK\x03\x04"):
                        with ZipFile(BytesIO(payload)) as sub:
                            members = set(sub.namelist())
                            if "word/document.xml" in members:
                                ext = ".docm" if "word/vbaProject.bin" in members else ".docx"
                            elif "xl/workbook.xml" in members:
                                ext = ".xlsm" if "xl/vbaProject.bin" in members else ".xlsx"
                            else:
                                ext = ".zip"
                        ctx.attachment(posixpath.basename(name) + ext, payload, name)
                        return
                if ole.exists("WordDocument"):
                    name_hint = ".doc"
                elif ole.exists("Workbook") or ole.exists("Book"):
                    name_hint = ".xls"
                else:
                    name_hint = ""
        except Exception:
            ctx.incomplete(name + " 无法解析嵌入对象封装")
            name_hint = ""
    else:
        name_hint = ""
    ctx.attachment(posixpath.basename(name) + name_hint, data, name)


def _inspect(zf, ext, ctx=None):
    names = _members(zf)
    if ext not in (".docx", ".docm", ".xlsx", ".xlsm"):
        raise ValueError("不支持的 Office 文档扩展名")
    word_file = ext in (".docx", ".docm")
    main = "word/document.xml" if word_file else "xl/workbook.xml"
    blocked, refs, attachments, images, printers = set(), set(), set(), set(), set()
    if ext in (".docm", ".xlsm"):
        blocked.add("含宏或启用宏的格式，仅作只读检查")
    if "[Content_Types].xml" not in names:
        raise ValueError("Office 内容类型清单名称不规范")
    types, defaults = {}, {}
    for entry in _xml(zf.read("[Content_Types].xml")).iterchildren(tag=ET.Element):
        typ = entry.get("ContentType", "")
        _check_container(typ, blocked)
        if entry.get("PartName"):
            part_name=unquote(entry.get("PartName")).lstrip("/")
            if part_name=="word/settings.xml" and part_name in types:
                refs.add("commondata")
            types[part_name] = typ
        elif entry.get("Extension"):
            defaults[entry.get("Extension").lower()] = typ
    property_parts = set()
    settings_links = []
    for name in names:
        _check_container(name, blocked)
        if not name.lower().endswith(".rels"):
            continue
        rels = _xml(zf.read(name))
        _relationships(name, rels, ctx, blocked, attachments, images, printers)
        for rel in rels.iterchildren(tag=ET.Element):
            kind = rel.get("Type", "").rsplit("/", 1)[-1]
            if kind.casefold() == "attachedtemplate":
                refs.add("template")
            target = _target_part(name, rel.get("Target", ""))
            if kind.casefold()=="settings":
                settings_links.append((name,target))
                if rel.get("Type") not in {p+"relationships/settings" for p in _OD}:
                    refs.add("commondata")
            if kind.casefold() in ("afchunk","webextension","webextensiontaskpanes"):
                refs.add("commondata")
            if name == "_rels/.rels":
                if kind == "officeDocument":
                    main = target
                elif kind in ("core-properties", "extended-properties", "custom-properties"):
                    property_parts.add(target)
    if main not in names:
        raise ValueError("缺少主文档部件，无法核对原文")
    if (ext!=".docx" or main!="word/document.xml" or
            settings_links!=[("word/_rels/document.xml.rels","word/settings.xml")] or
            types.get("word/settings.xml")!="application/vnd.openxmlformats-officedocument.wordprocessingml.settings+xml"):
        refs.add("commondata")
    props, trees, supplementary, media = [], {}, {}, []
    seen_main = False

    for name in names:
        lower = name.lower()
        if lower.endswith(("/", ".rels")) or name == "[Content_Types].xml":
            continue
        typ = types.get(name, defaults.get(lower.rsplit(".", 1)[-1], "")).lower()
        if name in attachments or "/embeddings/" in lower:
            if ctx:
                _handle_attachment(ctx, name, zf.read(name))
            continue
        if (name in printers or typ.endswith(".printersettings") or
                (lower.startswith(("word/printersettings/", "xl/printersettings/")) and lower.endswith(".bin"))):
            if lower.endswith((".xml", ".vml")) or typ.endswith(("+xml", "/xml")):
                blocked.add("打印机设置与 XML 部件标记冲突，保留原件")
            else:
                if ctx:
                    _printer_settings(ctx, name, zf)
                continue
        if name in images or lower.endswith(_IMAGES) or typ.startswith("image/"):
            if lower.startswith(("word/media/","xl/media/")) and lower.endswith((".jpg",".jpeg",".png")):
                media.append(name)
            elif ctx:
                ctx.image(zf.read(name), name)
            continue
        if not (lower.endswith((".xml", ".vml")) or typ.endswith(("+xml", "/xml"))):
            continue
        root = _xml(zf.read(name))
        ns, tag = ET.QName(root).namespace, _local(root.tag)
        if name == main:
            seen_main = (ns in _WORD and tag == "document") if word_file else (ns in _SHEET and tag == "workbook")
        if ns == "http://www.w3.org/2000/09/xmldsig#" and tag == "Signature":
            blocked.add("检测到数字签名，禁止改写签名覆盖的内容")
        _scan_fields(root, refs, blocked)
        if name in property_parts or name in ("docProps/core.xml", "docProps/app.xml", "docProps/custom.xml"):
            if root.tag == f"{{{_CP}}}coreProperties" or (tag == "Properties" and ns in _CUSTOM | _EXTENDED):
                trees[name] = root
                props.extend(_properties(name, root))
            else:
                blocked.add("无法识别文档属性结构")
            if ctx:
                # Some producers attach private attributes to standard properties.
                # Do not read values from TitlesOfParts or HeadingPairs.
                for node in root.iter(tag=ET.Element):
                    if node is not root and node.getparent() is not root and classify(_local(node.tag)):
                        ident=classify(_local(node.tag))
                        val=_attr(node,"val") or _attr(node,"value") or node.text
                        if val and val.strip():
                            ctx.add(ident[0], name+" / "+_local(node.tag),val,"review",ident[1])
                    for raw,value in node.items():
                        ident=classify(_local(raw))
                        if ident and value.strip():
                            ctx.add(ident[0], name+" / "+_local(node.tag)+" / "+_local(raw),value,"review",ident[1])
            continue
        if lower in ('word/people.xml','word/settings.xml') or lower.startswith('xl/persons/'):
            supplementary[name]=root
        elif ctx:
            _other_metadata(ctx, name, root)
    if not seen_main:
        raise ValueError("文档结构与文件类型不匹配")
    if any(p.custom and (protected_origin(p.label,"".join(p.node.itertext())) or
                         decode("".join(p.node.itertext()),p.label).protected) for p in props):
        blocked.add('含专用来源、签章或平台属性，仅作只读检查')
    for part,root in supplementary.items():
        for node in root.iter('{*}docVar'):
            if (protected_origin(_attr(node,'name'),_attr(node,'val')) or
                    decode(_attr(node,'val'),_attr(node,'name')).protected):
                blocked.add('含专用文档变量，仅作只读检查')
    readonly=bool(blocked or getattr(ctx,'depth',0))
    changes={}
    for part,root in supplementary.items():
        touched=_optional_contacts(root,part,refs,ctx) if not readonly else set()
        if touched:
            changes[part]=root
        if ctx:_other_metadata(ctx,part,root,touched)
    for part in media:
        if readonly or (ctx is not None and not hasattr(ctx,'depth')):
            if ctx:ctx.image(zf.read(part),part)
        else:
            candidate=_image_change(zf.read(part),part,ctx)
            if candidate is not None:changes[part]=candidate
    if ctx:
        for missing in sorted((images | attachments | property_parts | printers).difference(names)):
            ctx.incomplete("未找到关联部件 " + missing)
        for reason in sorted(blocked):
            ctx.block(reason)
    edits = _report_properties(props, refs, blocked, ctx)
    changes.update({name: trees[name] for name in edits})
    return blocked, changes


def _serialize(root):
    if isinstance(root,bytes):return root
    tree = root.getroottree()
    return ET.tostring(tree, xml_declaration=True, encoding=tree.docinfo.encoding or "UTF-8",
                       standalone=tree.docinfo.standalone)


def analyze(data: bytes, ext: str, ctx):
    """Inspect metadata, keeping referenced fields and protected files read-only."""
    with ZipFile(BytesIO(data)) as src:
        for place,comment in [("文档包",src.comment)]+[(item.filename,item.comment) for item in src.infolist() if item.comment]:
            if comment:
                value=comment.decode("utf-8","replace")
                ctx.add("压缩包注释",place,value,"review","保留压缩包注释，核对是否包含个人信息")
                ctx.text(value,place)
        _inspect(src, ext, ctx)


def clean(data: bytes, ext: str, ctx) -> bytes:
    """Always recheck dependencies and signatures, even if the caller did not scan first."""
    with ZipFile(BytesIO(data)) as src:
        blocked, changes = _inspect(src, ext)
        if blocked:
            raise ValueError("；".join(sorted(blocked)))
        if not changes:
            return data
        buf = BytesIO()
        with ZipFile(buf, "w") as dest:
            dest.comment = src.comment
            for item in src.infolist():
                part = item.filename
                content = _serialize(changes[part]) if part in changes else src.read(item)
                dest.writestr(copy(item), content)
        return buf.getvalue()


def verify(before: bytes, after: bytes, ext: str) -> list[str]:
    """Compare every original uncompressed byte outside the approved metadata parts."""
    issues = []
    try:
        with ZipFile(BytesIO(before)) as src, ZipFile(BytesIO(after)) as dst:
            blocked, allowed = _inspect(src, ext)
            if blocked:
                return sorted(blocked)
            if src.namelist() != _members(dst) or src.comment != dst.comment:
                return ["Office 包部件清单、顺序或包注释发生变化"]
            for item in src.infolist():
                part = item.filename
                if part in allowed:
                    if isinstance(allowed[part],bytes):
                        if dst.read(part)!=allowed[part]:issues.append(part+" 图片属性或图像数据发生非预期变化")
                        continue
                    # Reparse the saved XML and compare the entire tree, including attributes,
                    # unapproved properties, comments, processing instructions and namespaces.
                    observed = _xml(dst.read(part)).getroottree()
                    expected = allowed[part].getroottree()
                    if ET.tostring(observed) != ET.tostring(expected):
                        issues.append(part + " 存在未授权的属性变化或仍有应清除的值")
                elif src.read(item) != dst.read(part):
                    issues.append(part + " 非目标部件发生变化")
    except Exception as exc:
        issues.append("无法复核 Office 副本：" + str(exc))
    return issues
