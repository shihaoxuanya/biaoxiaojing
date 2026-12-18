"""Strict, static DOC/XLS inspection and narrowly scoped OLE property edits.

No Office automation or macros. The only mutable bytes are the length and
contents of individual, typed, root-level personal strings. In particular,
embedded files, worksheet records, document text and identifiers stay intact.
"""
from __future__ import annotations
from encoded_metadata import decode, private_slot

import io
import re
import struct
import uuid
from urllib.parse import unquote
from datetime import datetime, timedelta, timezone
from dataclasses import dataclass

import olefile
from identifiers import classify, personal_property, protected_origin
from scan_context import reserved

SUMMARY = "\x05SummaryInformation"
DETAIL = "\x05DocumentSummaryInformation"
_FMT = {
    SUMMARY: uuid.UUID("f29f85e0-4ff9-1068-ab91-08002b27b3d9").bytes_le,
    DETAIL: uuid.UUID("d5cdd502-2e9c-101b-9397-08002b2cf9ae").bytes_le,
}
_USER = uuid.UUID("d5cdd505-2e9c-101b-9397-08002b2cf9ae").bytes_le
_PERSONAL = {SUMMARY: {4: "文档作者", 8: "最后保存者"}, DETAIL: {14: "经理", 15: "公司属性"}}
_OTHER = {2: "标题", 3: "主题", 5: "关键词", 6: "说明", 7: "模板", 18: "创建程序"}
_FIELD = re.compile(rb"\s*(AUTHOR|LASTSAVEDBY|DOCPROPERTY|INFO|USERNAME|USERINITIALS|USERADDRESS|COMPANY|MANAGER)\b", re.I)


def _check(valid, message="文件结构异常"):
    if not valid:
        raise ValueError(message)


def _u32(raw, pos):
    return struct.unpack_from("<I", raw, pos)[0]


def _u16(raw, pos):
    return struct.unpack_from("<H", raw, pos)[0]


def _read(ole, path):
    size = ole.get_size(path)
    _check(0 <= size <= 256 * 1024**2, "旧版文档数据流超出处理范围")
    buf = ole.openstream(path).read()
    _check(len(buf) == size, "旧版文档数据流截断")
    return buf


@dataclass(frozen=True)
class _Prop:
    stream: str
    pid: int
    name: str
    value: str
    start: int
    end: int
    personal: bool
    blank_length: int
    custom: bool = False
    warning: str = ""


def _dictionary(raw, pos, end, cp):
    """Read MS-OLEPS 2.16–17. Entries are keyed by PID, not by stream order."""
    count = _u32(raw, pos)
    pos += 4
    _check(count <= min(65536, (end - pos) // 9), "自定义属性字典条数异常")
    width = 2 if cp == 1200 else 1
    codec = "utf-16-le" if width == 2 else f"cp{cp}"
    names = {}
    for _ in range(count):
        _check(pos + 8 <= end, "自定义属性名记录截断")
        pid, length = struct.unpack_from("<II", raw, pos)
        _check(2 <= pid <= 0x7fffffff and pid not in names, "自定义属性字典编号重复或非法")
        pos += 8
        finish = pos + width * length
        _check(1 < length <= 4096 and finish <= end, "自定义属性名长度异常")
        _check(raw[finish-width:finish] == bytes(width), "自定义属性名未正确终止")
        name = raw[pos:finish-width].decode(codec)
        _check(name.strip() and "\x00" not in name, "自定义属性名为空或含分隔符")
        names[pid] = name
        # Only UTF-16 entries receive individual DWORD padding.
        pos = finish + (-width * length % 4 if width == 2 else 0)
        _check(pos <= end and not any(raw[finish:pos]), "自定义属性名填充异常")
    _check(not any(raw[pos:end]), "自定义属性字典尾部存在未知记录")
    return names


_INT_FORMATS = {2:"h", 3:"i", 16:"b", 17:"B", 18:"H", 19:"I", 20:"q", 21:"Q", 22:"i", 23:"I"}
_LINK = 0x01000000  # MS-OSHARED 2.3.3.2.3.3. Link records are unnamed.


def _protected_personal(value):
    """Avoid treating paths or serialized attributes as plain personal names."""
    decoded = unquote(value)
    return (reserved(decoded) or protected_origin("", decoded) or len(value) > 1024 or
            re.search(r"(?i)[a-z]:[\\/]|[/\\]{2}|file:|[<>{}\r\n]|^\s*[/\\=]", decoded) or
            re.fullmatch(r"(?i)[a-f0-9]{12}", decoded.strip()))


def _custom_value(raw, pos, end, cp):
    """Read supported scalar values without relying on their dictionary names."""
    kind = _u32(raw, pos)
    pos += 4
    if kind in _INT_FORMATS:
        fmt = "<" + _INT_FORMATS[kind]
        _check(pos + struct.calcsize(fmt) <= end, "整数属性截断")
        # Preserve 64-bit integers precisely through JSON and the web view.
        return str(struct.unpack_from(fmt, raw, pos)[0])
    if kind in (8, 30, 31):
        _check(pos + 4 <= end, "字符串属性缺少长度")
        length = _u32(raw, pos)
        pos += 4
        if not length:
            return ""
        width = 2 if kind == 31 or cp == 1200 else 1
        size = length * (2 if kind == 31 else 1)
        _check(size % width == 0 and pos + size <= end, "字符串属性长度异常")
        _check(raw[pos+size-width:pos+size] == bytes(width), "字符串属性未正确终止")
        value = raw[pos:pos+size-width].decode("utf-16-le" if width == 2 else f"cp{cp}")
        _check("\x00" not in value, "字符串属性含意外分隔符")
        return value
    if kind == 72:
        _check(pos + 16 <= end, "GUID 属性截断")
        return str(uuid.UUID(bytes_le=raw[pos:pos+16]))
    if kind in (0, 1):
        return ""
    raise ValueError(f"属性类型 0x{kind:04X} 未解析")


def _custom_properties(raw, spans, cp):
    names = {}
    issue = ""
    if 0 in spans and 1 in spans:
        try:
            names = _dictionary(raw, *spans[0], cp)
        except (ValueError, LookupError) as exc:
            issue = "自定义属性字典无法核实：" + str(exc)[:90]
    else:
        issue = "自定义属性缺少名称字典或字符集"
    keys = [key.strip().casefold() for key in names.values()]
    if len(set(keys)) != len(keys):
        issue = "自定义属性名称重复，无法区分引用"
    for pid, (pos, end) in spans.items():
        if not 2 <= pid <= 0x7fffffff:
            continue
        if _LINK < pid < 2*_LINK and pid not in names and (pid ^ _LINK) in spans:
            # The corresponding base record is reported below. Never inspect
            # the link expression or change a content-derived property.
            continue
        name = names.get(pid, f"未命名属性 {pid}")
        warning = issue or ("" if pid in names else "字典中没有此属性名")
        if pid >= _LINK or (pid | _LINK) in spans:
            warning = "属性含链接或保留编号，无法安全解除关联"
        try:
            value = _custom_value(raw, pos, end, cp)
        except (ValueError, LookupError) as exc:
            value = ""
            warning = (warning + " " + str(exc)[:100]).strip()
        if value and (protected_origin(name, value) or decode(value,name).protected):
            warning = "自定义属性可能包含来源或制标信息，保留原值"
        # A plain email in a stand-alone userId property can be personal.
        # Keep opaque IDs, numbers and all other identified keys read-only.
        ordinary = not classify(name) or re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value)
        encoded = private_slot(name,value)
        if value and not warning and ordinary and (personal_property(name) or encoded):
            kind = _u32(raw, pos)
            if kind not in (30, 31):
                warning = "个人自定义属性不是普通字符串，保留原值"
            elif (not encoded and _protected_personal(value)) or any(c in name for c in ":/{}"):
                warning = "无法排除系统来源、账号编码或设备标识，保留原值"
            else:
                # _custom_value validated the terminator and declared length.
                # Leave the type, property name, PID, padding and offsets in place.
                unit = 2 if kind == 31 else 1
                size = _u32(raw, pos + 4) * unit
                terminator = 2 if kind == 31 or cp == 1200 else 1
                yield _Prop(DETAIL, pid, name, value, pos + 4, pos + 8 + size,
                            True, terminator // unit, True)
                continue
        if value or warning:
            yield _Prop(DETAIL, pid, name, value, pos, end, False, 0, True, warning)
    for pid in names.keys() - spans.keys():
        yield _Prop(DETAIL, pid, names[pid], "", 0, 0, False, 0, True, "字典名称没有对应属性值")


def _report_custom(ctx, prop, prefix="", readonly=""):
    loc = f"{prefix}DocumentSummaryInformation / 自定义属性 / {prop.name}（PID {prop.pid}）"
    found = classify(prop.name)
    if prop.warning:
        ctx.incomplete(loc + " " + prop.warning)
    if prop.personal:
        reason = readonly or ("嵌入文档仅作只读检查" if prefix else "")
        if private_slot(prop.name,prop.value):
            ctx.record(decode(prop.value,prop.name),loc,clean=not (reason or ctx.depth),reason=reason)
            return
        ctx.add("个人自定义属性 · " + prop.name, loc, prop.value, "review" if reason else "clean",
                reason or "只清空无关联的个人字符串值，保留属性定义")
        if hasattr(ctx, "text"):
            ctx.text(prop.value, loc)
        return
    if found:
        kind, reason = found
        ctx.add(kind, loc, prop.value, "review", prop.warning or reason)
    elif prop.value:
        ctx.add("自定义文档属性", loc, prop.value, "review" if prop.warning else "info",
                prop.warning or "保留原属性")
    if prop.value:
        ctx.text(prop.value, loc)


def _properties(raw, stream):
    """MS-OLEPS. Do not guess property offsets, encodings or string lengths."""
    _check(raw[:2] == b"\xfe\xff" and _u16(raw, 2) < 2, "不支持的属性流版本")
    count = _u32(raw, 24)
    _check(count == 1 or (stream == DETAIL and count == 2))
    prev_end = 28 + 20 * count
    for ix in range(count):
        entry = 28 + ix * 20
        _check(raw[entry:entry + 16] == (_USER if ix else _FMT[stream]), "属性集标识无法核对")
        start = _u32(raw, entry + 16)
        stop = start + _u32(raw, start)
        n = _u32(raw, start + 4)
        _check(prev_end <= start and n <= 65536 and start + 8 + 8*n <= stop <= len(raw))
        prev_end = stop
        pairs = [struct.unpack_from("<II", raw, start + 8 + i * 8) for i in range(n)]
        entries = sorted((start + off, pid) for pid, off in pairs)
        _check(len(dict(pairs)) == n, "属性编号重复")
        spans = {}
        for index, (pos, pid) in enumerate(entries):
            end = entries[index + 1][0] if index + 1 < n else stop
            _check(start + 8 + n * 8 <= pos and pos + 4 <= end)
            spans[pid] = (pos, end)
        # Check the property-set signature and document security flags
        # before considering any string for automatic removal.
        if not ix and stream == DETAIL and (24 in spans or 0x80000005 in spans):
            raise ValueError("存在 Office 数字签名属性，只读检查")
        if not ix and stream == SUMMARY and 19 in spans and _u32(raw, spans[19][0] + 4):
            raise ValueError("文档标记为受保护，仅可只读检查")
        cp = 1252
        if 1 in spans:
            pos, end = spans[1]
            _check(_u32(raw, pos) == 2 and end >= pos + 6, "无法确认属性字符集")
            cp = _u16(raw, pos + 4)
        if ix:
            yield from _custom_properties(raw, spans, cp)
            continue
        for pid, (pos, end) in spans.items():
            if pid in (0, 1):
                continue
            kind = _u32(raw, pos)
            label = None if ix else _PERSONAL[stream].get(pid)
            if not ix and stream == SUMMARY and kind == 64 and pid in (11,12,13) and pos + 12 <= end:
                ticks = struct.unpack_from("<Q",raw,pos+4)[0]
                if ticks:
                    try:
                        value=(datetime(1601,1,1,tzinfo=timezone.utc)+timedelta(microseconds=ticks//10)).isoformat()
                    except OverflowError:
                        value=str(ticks)+' FILETIME'
                    yield _Prop(stream,pid,{11:"上次打印时间",12:"创建时间",13:"修改时间"}[pid],
                                value,pos+4,pos+12,False,0)
                continue
            if kind not in (30, 31):
                _check(not label or kind in (0, 1), "个人属性类型不受支持")
                continue
            _check(pos + 8 <= end)
            width = 2 if kind == 31 or cp == 1200 else 1
            length = _u32(raw, pos + 4)
            # VT_LPSTR counts bytes even for CP_WINUNICODE. VT_LPWSTR
            # counts UTF-16 code units. Keep the right-sized NUL in each.
            unit = 2 if kind == 31 else 1
            string_end = pos + 8 + length * unit
            _check(length * unit % width == 0, "字符串长度与编码不匹配")
            _check(string_end <= end, "属性长度异常")
            if not length:
                continue
            _check(raw[string_end - width:string_end] == bytes(width), "属性未正确结束")
            codec = "utf-16-le" if width == 2 else f"cp{cp}"
            value = raw[pos + 8:string_end - width].decode(codec)
            _check("\x00" not in value, "属性包含意外分隔符")
            if value:
                title = _OTHER.get(pid) if stream == SUMMARY else None
                yield _Prop(stream, pid, label or title or f"扩展属性 {pid}", value,
                            pos + 4, string_end, bool(label), width // unit)


def _word_strings(raw, owners=False, files=False):
    """Read revision-author STTB or comment-owner XST. Never edit a table."""
    index = 0
    extra = 0
    if not owners:
        extra = _u16(raw, 4)
        _check(_u16(raw, 0) == 0xffff and (files or extra == 0))
        count = _u16(raw, 2)
        index = 6
    else:
        count = 65536
    for _ in range(count):
        if owners and index == len(raw):
            return
        length = _u16(raw, index)
        index += 2
        if length == 0xffff:
            yield ""
            continue
        end = index + 2 * length
        _check(end <= len(raw))
        yield raw[index:end].decode("utf-16-le")
        index = end + extra
        _check(index <= len(raw))


def _check_field_controls(doc, pieces):
    """Check only the field instruction token following a Word field-start control.

    Text pieces are retained as offsets. Never decode a story, field result,
    comment, or header. A field token can span adjacent formatting runs.
    """
    for number, (start, end, width) in enumerate(pieces):
        mark = b"\x13" if width == 1 else b"\x13\x00"
        cursor = start
        while cursor < end:
            position = doc.find(mark, cursor, end)
            if position < 0:
                break
            cursor = position + 1
            if (position - start) % width:
                continue
            token = bytearray()
            current = number
            offset = position + width
            while current < len(pieces):
                _, bound, nbytes = pieces[current]
                while offset < bound:
                    c = doc[offset] if nbytes == 1 else _u16(doc, offset)
                    if c in (9, 10, 13, 32) and not token:
                        offset += nbytes
                        continue
                    if not (65 <= c <= 90 or 97 <= c <= 122):
                        break
                    token.append(c)
                    _check(len(token) <= 128, "动态域指令过长，无法核实属性依赖")
                    offset += nbytes
                if offset < bound:
                    break
                current += 1
                if current < len(pieces):
                    offset = pieces[current][0]
            _check(not _FIELD.fullmatch(token), "Word 动态域可能引用个人属性")


def _word(ole, ctx):
    doc = _read(ole, "WordDocument")
    _check(doc[:2] == b"\xec\xa5" and _u16(doc, 2) in (0xc1, 0xd9, 0x101, 0x10c, 0x112),
           "只支持 Word 97–2003 二进制格式")
    flags = _u16(doc, 10)
    _check(not flags & 0x8d00, "Word 已加密、混淆或有写入保护")
    _check(_u16(doc, 32) == 14 and _u16(doc, 62) == 22 and _u16(doc, 152) >= 93)
    table = _read(ole, "1Table" if flags & 0x200 else "0Table")

    def part(i):
        offset, length = struct.unpack_from("<II", doc, 0x9a + i * 8)
        if not length:
            return b""
        _check(offset + length <= len(table))
        return table[offset:offset + length]

    # Resolve the piece map only to protect active property references.
    clx = part(33)
    k = 0
    while k < len(clx) and clx[k] == 1:
        k += 3 + _u16(clx, k + 1)
    _check(k + 5 <= len(clx) and clx[k] == 2, "未能读取 Word 文字分段表")
    size = _u32(clx, k + 1)
    n, remainder = divmod(size - 4, 12)
    _check(not remainder and 0 < n <= 500000 and k + 5 + size <= len(clx))
    first = k + 5
    _check(_u32(clx, first) == 0 and _u32(clx, first + n * 4) <= min(len(doc), 16000000))
    pieces = []
    for i in range(n):
        cp, nxt = struct.unpack_from("<II", clx, first + 4*i)
        fc = _u32(clx, first + (n + 1) * 4 + i * 8 + 2)
        compressed = bool(fc & 0x40000000)
        start = (fc & 0x3fffffff) // (2 if compressed else 1)
        end = start + (nxt - cp) * (1 if compressed else 2)
        _check(nxt >= cp and start <= end <= len(doc))
        pieces.append((start, end, 1 if compressed else 2))
    _check_field_controls(doc, pieces)
    _check(not part(60), "Word 包含自定义变量或签名信息，保留原件")
    _check(not part(85), "Word 包含活动控件，保留原件")
    if ctx is None:
        return
    for ix, label in ((36, "批注作者"), (51, "修订作者"), (71, "保存历史"), (32, "文档关联信息"),
                      (72, "外部文件路径")):
        raw = part(ix)
        if not raw:
            continue
        try:
            for num, value in enumerate(_word_strings(raw, owners=ix == 36, files=ix == 72)):
                if not value.strip():
                    continue
                if ix == 32 and num not in (1, 2, 3, 4, 6, 7, 8, 9):
                    continue
                loc = f"Word 内部属性表 {ix} / {num + 1}"
                ctx.text(value, loc)
                if ix != 32 or num in (6, 7, 8, 9):
                    key = ({6: "关联作者", 7: "关联修订者", 8: "邮件合并源路径",
                            9: "邮件合并表头路径"}.get(num, label) if ix == 32 else label)
                    ctx.add(key, loc, value, "review", "保留内部关联记录，需人工核对")
        except (ValueError, struct.error, UnicodeError):
            ctx.incomplete(f"未能完整核实 Word {label}")
    _pictures(part(50), "Word 绘图", ctx)
    if ole.exists("Data"):
        _pictures(_read(ole, "Data"), "Word 图像数据", ctx)


def _records(raw):
    """Iterate BIFF8 records. Do not execute formulas or refresh links."""
    at = 0
    while at + 4 <= len(raw):
        code, size = struct.unpack_from("<HH", raw, at)
        if code == size == 0:
            break
        _check(at + 4 + size <= len(raw), "Excel 记录截断")
        yield code, at, raw[at + 4:at + 4 + size]
        at += size + 4
    _check(not any(raw[at:]), "Excel 数据尾部无法核实")


def _biff_string(raw, pos, limit):
    """Read an XLUnicodeString without consuming padding or following records."""
    length = _u16(raw, pos)
    _check(length <= limit)
    if not length:
        return ""
    flags = raw[pos + 2]
    _check(flags in (0, 1))
    width = 1 + flags
    end = pos + 3 + length * width
    _check(end <= len(raw))
    return raw[pos + 3:end].decode("utf-16-le" if width == 2 else "latin1")


def _link_target(raw):
    """Read BIFF HLINK target only. Skip display text, tooltips and cell labels."""
    _check(len(raw) >= 32 and _u32(raw, 24) == 2)
    options = _u32(raw, 28)
    if not options & 1:
        return ""
    pos = 32
    for mask in (0x14, 0x80):
        if options & mask:
            pos += 4 + 2 * _u32(raw, pos)
            _check(pos <= len(raw))
    if options & 0x100:
        size = 2 * _u32(raw, pos)
        pos += 4
    else:
        clsid = uuid.UUID(bytes_le=raw[pos:pos + 16])
        pos += 16
        if clsid == uuid.UUID("79eac9e0-baf9-11ce-8c82-00aa004ba90b"):
            size = _u32(raw, pos)
            pos += 4
        elif clsid == uuid.UUID("00000303-0000-0000-c000-000000000046"):
            # FileMoniker, with optional extended Unicode path.
            n = _u32(raw, pos + 2)
            pos += 6
            _check(n and pos + n + 28 <= len(raw) and raw[pos + n - 1] == 0)
            short = raw[pos:pos+n-1]
            pos += n + 24
            if not _u32(raw, pos):
                return short.decode("mbcs")
            size = _u32(raw, pos + 4)
            pos += 10
        else:
            raise ValueError("未知的超链接目标类型")
    _check(size % 2 == 0 and pos + size <= len(raw))
    for stop in range(pos, pos + size, 2):
        if not _u16(raw, stop):
            return raw[pos:stop].decode("utf-16-le")
    return raw[pos:pos + size].decode("utf-16-le")


def _excel_metadata(op, at, rec, ctx):
    loc = f"Workbook / 0x{at:X}"
    try:
        if op == 0x5c:
            # MS-XLS WriteAccess. Bytes outside the counted username have no meaning.
            _check(len(rec) == 112)
            name = _biff_string(rec, 0, 54).strip(" \x00")
            if name and name.casefold() not in ("calc", "excel", "microsoft excel"):
                ctx.add("文件操作用户名", loc + " / WriteAccess", name, "review", "保留工作簿内部记录")
                ctx.text(name, loc + " / WriteAccess")
        elif op == 0x1c:
            # The NOTE header contains the author. The separate TXO comment is ignored.
            name = _biff_string(rec, 8, 255).strip(" \x00")
            if name:
                ctx.add("批注作者", loc + " / Note", name, "review", "保留批注作者属性")
                ctx.text(name, loc + " / Note")
        elif op == 0x1ae and rec[2:4] not in (b"\x01\x04", b"\x01\x3a"):
            source = _biff_string(rec, 2, 0x3ff)
            ctx.add("外部引用", loc + " / SupBook", source, "review", "只检查外部引用记录，不打开目标")
            ctx.text(source, loc + " / SupBook")
        elif op == 0x1b8:
            target = _link_target(rec)
            if target:
                ctx.text(target, loc + " / HLink")
    except (IndexError, ValueError, struct.error, UnicodeError):
        ctx.incomplete(loc + " 的 Excel 元数据结构无法核实")


def _excel(ole, ctx):
    """Walk BIFF record boundaries without opening sheets or decoding cell records."""
    raw = _read(ole, "Workbook")
    _check(_u16(raw, 0) == 0x809 and _u16(raw, 4) == 0x600 and _u16(raw, 6) == 5,
           "仅支持 Excel 97–2003 BIFF8 工作簿")
    sheet_offsets = set()
    actual_sheets = set()
    depth = 0
    drawing = None
    for op, at, rec in _records(raw):
        if op == 0x2f:
            raise ValueError("工作簿加密，保留原件")
        if op == 0x809:
            typ = _u16(rec, 2)
            _check(typ not in (0x06, 0x40), "工作簿含宏表或 VBA 模块，只读检查")
            _check(typ in (5, 0x10, 0x20), "工作簿包含未知的子表类型")
            if typ == 0x10:
                actual_sheets.add(at)
            depth += 1
        if op == 0x0a:
            _check(depth, "Excel 子流结构异常")
            depth -= 1
        if op == 0x85:
            _check(len(rec) >= 8 and rec[5] in (0, 2), "工作簿含宏表或未知工作表，只读检查")
            if rec[5] == 0:
                pos = _u32(rec, 0)
                _check(pos not in sheet_offsets, "Excel 工作表位置重复")
                sheet_offsets.add(pos)
        if op in (0x86, 0xd3) or (op in (0x12, 0x19, 0x5b) and any(rec)):
            raise ValueError("工作簿存在保护、宏或共享限制")
        if op == 0x81 and _u16(rec, 0) & 0x10:
            raise ValueError("工作簿包含对话框表，只读检查")
        if ctx is None:
            continue
        if op in (0x5c, 0x1c, 0x1ae, 0x1b8):
            _excel_metadata(op, at, rec, ctx)
        if drawing is not None and op != 0x3c:
            _pictures(bytes(drawing), "Excel 绘图", ctx)
            drawing = None
        if op == 0xeb:
            drawing = bytearray(rec)
        elif op == 0x3c and drawing is not None:
            drawing.extend(rec)
    _check(depth == 0 and sheet_offsets and sheet_offsets == actual_sheets,
           "Excel 工作表结构不一致")


def _pictures(buf, label, ctx):
    marker = re.compile(rb"\x89PNG\r\n\x1a\n|\xff\xd8\xff")
    next_pos = 0
    # A blip record has an eight-byte header. Two arbitrary bytes in the
    # middle of an image are not evidence of another image.
    vector = re.compile(rb"[\x00\x10\x20\x30\x40\x50\x60\x70\x80\x90\xa0\xb0\xc0\xd0\xe0\xf0].[\x1a-\x1c\x1f]\xf0", re.S)
    for m in vector.finditer(buf):
        if m.end() + 4 <= len(buf) and 16 < _u32(buf, m.end()) <= len(buf) - m.end() - 4:
            ctx.incomplete(f"{label} 存在尚未支持的图形，无法核实图像元数据")
            break
    for i, match in enumerate(marker.finditer(buf), 1):
        if i > 500:
            ctx.incomplete(f"{label} 中图片过多")
            break
        if match.start() < next_pos:
            continue
        start = match.end()
        if match.group()[0] == 137:
            term = b"IEND\xaeB\x60\x82"
        else:
            # APP1 can itself contain a full thumbnail with its own EOI.
            start -= 1
            while start + 4 <= len(buf) and buf[start] == 0xff and 0xe0 <= buf[start + 1] <= 0xef:
                start += 2 + struct.unpack_from(">H", buf, start + 2)[0]
            term = b"\xff\xd9"
        end = buf.find(term, start)
        if end < 0:
            ctx.incomplete(f"{label} 第 {i} 张图片未能解析")
            break
        next_pos = end + len(term)
        ctx.image(buf[match.start():next_pos], f"{label} 第 {i} 张")


def _embedded_name(payload):
    if payload.startswith(b"%PDF-"):
        return "附件.pdf"
    if payload.startswith(b"PK\x03\x04"):
        if b"word/document.xml" in payload:
            return "附件.docx"
        if b"xl/workbook.xml" in payload:
            return "附件.xlsx"
    if payload.startswith(olefile.MAGIC):
        with _open(payload) as embedded:
            if embedded.exists("WordDocument"):
                return "附件.doc"
            if embedded.exists("Workbook"):
                return "附件.xls"
    return "未知附件"


def _attachments(ole, paths, ctx):
    # Only unambiguous binary payloads are handed off. Never activate OLE.
    handled = set()
    for path in paths:
        key = path[-1].lower()
        if key in ("package", "contents", "\x01ole10native"):
            payload = _read(ole, path)
            if key == "\x01ole10native":
                # MS-OLEDS OLE native format is application-dependent.
                ctx.incomplete("未解析的 OLE 本机对象：" + "/".join(path))
                continue
            ctx.attachment(_embedded_name(payload), payload, "旧版嵌入对象 " + "/".join(path))
            handled.add(tuple(path[:-1]))
        elif len(path) > 1 and path[-1] in _PERSONAL:
            try:
                for prop in _properties(_read(ole, path), path[-1]):
                    loc = "嵌入文档 " + "/".join(path[:-1])
                    if prop.custom:
                        _report_custom(ctx, prop, loc + " / ")
                        continue
                    if prop.personal:
                        ctx.add(prop.name, loc, prop.value, "review", "嵌入对象仅检查")
                    ctx.text(prop.value, f"{loc} / {prop.name}")
            except Exception:
                ctx.incomplete("无法读取嵌入文档属性：" + "/".join(path[:-1]))
    for key in set(tuple(p[:-1]) for p in paths if len(p) > 1) - handled:
        ctx.incomplete("嵌入存储需人工复核：" + "/".join(key))


def _inspect(ole, data, ext, ctx=None):
    _check(ext in (".doc", ".xls"), "旧版文档格式不受支持")
    paths = ole.listdir()
    _check(len(paths) <= 10000 and sum(ole.get_size(p) for p in paths) <= len(data), "复合文档目录异常")
    names = {x.lower() for p in ole.listdir(streams=True, storages=True) for x in p}
    _check(not names.intersection({"encryptioninfo", "encryptedpackage"}), "文件已加密")
    _check(not any("signature" in n or "digitalsign" in n for n in names), "文件含电子签章，原样保留")
    _check(not names.intersection({"vba", "macros", "_vba_project_cur", "_vba_project", "projectwm", "project"}),
           "文件含宏，保留原样且不执行")
    _check(not any("activex" in n for n in names), "存在活动控件，保留原样")
    if ext == ".doc":
        _check("worddocument" in names and not ole.exists("Workbook"), "非标准二进制 Word 文档")
        _word(ole, ctx)
    else:
        _check("workbook" in names and not ole.exists("WordDocument"), "非标准二进制 Excel 文档")
        _excel(ole, ctx)
    if ctx:
        _attachments(ole, paths, ctx)
    return list(_all_props(ole))


def _all_props(ole):
    for name in (SUMMARY, DETAIL):
        if ole.exists(name):
            raw = _read(ole, name)
            _check(len(raw) < 16 * 1024**2, "属性流过大")
            yield from _properties(raw, name)


def _open(data):
    _check(data[:8] == olefile.MAGIC and len(data) >= 512, "文件不是有效的旧版 Office 二进制文档")
    return olefile.OleFileIO(io.BytesIO(data), raise_defects=olefile.DEFECT_INCORRECT)


def analyze(data: bytes, ext: str, ctx):
    """Report safe-to-clear fields separately from protected or unknown ones."""
    try:
        with _open(data) as ole:
            reason = ""
            try:
                props = _inspect(ole, data, ext, ctx)
            except Exception as exc:
                reason = str(exc) if isinstance(exc, ValueError) else "旧版文档结构无法完整核实"
                ctx.block(reason)
                props = list(_all_props(ole))
            for prop in props:
                if prop.custom:
                    _report_custom(ctx, prop, readonly=reason)
                    continue
                loc = "文档属性" if prop.stream == SUMMARY else "文档扩展属性"
                if prop.personal:
                    why = reason or ("个人属性含路径或来源标识，保留原值" if _protected_personal(prop.value) else "")
                    ctx.add(prop.name, loc, prop.value, "review" if why else "clean",
                            why or "仅清空此个人属性，保留原文件格式")
                else:
                    ctx.add(prop.name, loc, prop.value, "info", "保留原属性")
                ctx.text(prop.value, f"{loc} / {prop.name}")
    except Exception as exc:
        ctx.block("旧版文档未能完整读取：" + str(exc)[:150])


def _chain(fat, first, size, unit):
    """Only traverse bounded, exact-length, non-cyclic sector chains."""
    result = []
    current = first
    seen = set()
    for _ in range((size + unit - 1) // unit):
        _check(0 <= current < len(fat) and current not in seen, "复合文档扇区链异常")
        result.append(current)
        seen.add(current)
        current = fat[current]
    _check(current == olefile.ENDOFCHAIN, "数据流长度与扇区不匹配")
    return result


def _replace(ole, out, name, original, updated):
    # olefile.write_stream pads the last sector. Patch the exact existing
    # bytes instead, so even unused sector padding remains byte-identical.
    entry = ole.direntries[ole._find(name)]
    unit = ole.sector_size
    if entry.size < ole.minisectorcutoff:
        root = _chain(ole.fat, ole.root.isectStart, ole.root.size, unit)
        unit = ole.mini_sector_size
        ids = _chain(ole.minifat, entry.isectStart, entry.size, unit)
        ratio = ole.sector_size // unit
        offsets = [(root[i // ratio] + 1)*ole.sector_size + i % ratio * unit for i in ids]
    else:
        ids = _chain(ole.fat, entry.isectStart, entry.size, unit)
        offsets = [(i + 1) * unit for i in ids]
    for i, dest in enumerate(offsets):
        start = i * unit
        old = original[start:start+unit]
        _check(out[dest:dest+len(old)] == old, "数据流映射无法核实")
        out[dest:dest+len(old)] = updated[start:start+unit]


def _rewrite(data, ext):
    out = bytearray(data)
    expected = {}
    with _open(data) as ole:
        props = _inspect(ole, data, ext)
        _check(not any(p.custom and not p.personal and (classify(p.name) or p.warning) for p in props),
               "自定义属性含标识或未能核实，仅作只读检查")
        _check(not any(p.personal and not (p.custom and private_slot(p.name,p.value))
                       and _protected_personal(p.value) for p in props),
               "个人属性含路径或来源标识，保留原值")
        for key in (SUMMARY, DETAIL):
            targets = [p for p in props if p.personal and p.stream == key]
            if not targets:
                continue
            original = _read(ole, key)
            edited = bytearray(original)
            for prop in targets:
                edited[prop.start:prop.end] = bytes([prop.blank_length]) + bytes(prop.end - prop.start - 1)
            _replace(ole, out, key, original, edited)
            expected[key] = bytes(edited)
    return bytes(out), expected


def _compare(before, after, ext, expected):
    with _open(before) as a, _open(after) as b:
        _check(a.listdir() == b.listdir(), "文档目录发生变化")
        for path in a.listdir():
            target = expected.get(path[0]) if len(path) == 1 else None
            if target is None:
                target = _read(a, path)
            _check(_read(b, path) == target, "非预期修改发生在 " + "/".join(path))
        _check(not any(p.personal for p in _inspect(b, after, ext)), "个人属性仍有残留")


def clean(data: bytes, ext: str, ctx) -> bytes:
    out, expected = _rewrite(data, ext)
    _compare(data, out, ext, expected)
    return out


def verify(before: bytes, after: bytes, ext: str) -> list[str]:
    try:
        correct, expected = _rewrite(before, ext)
        _compare(before, after, ext, expected)
        _check(after == correct, "授权属性之外存在意外的字节变动")
        return []
    except Exception as exc:
        return ["旧版 Office 复检未通过：" + str(exc)[:150]]
