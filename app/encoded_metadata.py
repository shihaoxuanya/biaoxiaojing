"""Bounded recognition of private fields inside a single metadata value.

No data comes from document paragraphs, sheet cells, OCR, or arbitrary streams.
A positive match is NOT authority to edit. The container must independently
prove that the whole scalar is optional, unreferenced and safe to remove.
"""
from __future__ import annotations
import base64
import binascii
from dataclasses import dataclass, field
import html
import ipaddress
import json
import re
from urllib.parse import unquote
import zlib
from lxml import etree as ET
from device_choice import device_record, keeping_devices
from identifiers import (classify, normalized_key, protected_origin, personal_property,
                         standalone_contact, iter_pairs)

MAX_TEXT = 512 * 1024
MAX_WORK = 2 * 1024 * 1024
MAX_DEPTH = 10
MAX_NODES = 2048
_B64 = re.compile(r"[A-Za-z0-9_+/-]+={0,2}")
_TOKEN = re.compile(r"[A-Za-z0-9_+/-]{12,}={0,2}")
_ESCAPE = re.compile(r"%[0-9a-fA-F]{2}")
_DECLARED = re.compile(r"(?i)^(?:(?:data:[^,]{0,120};)?base64(?:url)?\s*[:,]|hex\s*:)\s*")
_SUSPECT = re.compile(r"^(?:eyJ|eyA|W3s|H4sI|eJ[wyz]|7[bB]22|ewAi|//57|PD94bW)")
_CONTEXT = re.compile(r"(?i)KSOTemplateDocerSaveRecord|(?:^|\W)(?:base64|encodedmetadata)(?:$|\W)")
_SPECIAL = re.compile(r"(?i)(?:^ICV$|audit|signat|certificate|license|platform|tender|protect|"
                      r"checksum|digest|authentic|integrity|encrypt|token|fingerprint|secret|"
                      r"签章|签名|平台|凭证|制标|存证|校验|密码|密钥|加密|审计|水印|来源|防伪)")
_WRAPPERS = {"data","meta","metadata","record","records","info","profile","user","users",
             "account","device","contacts","identity","editor","author","properties","payload"}
_DIRECT = {"userid","provideruserid","accountid","editorid","authoruserid","hdid","deviceid",
           "loginid","userguid","uid","wpsuserid","wpsuid","ksouserid","useridstr","用户id",
           "账号id","用户标识","设备id","设备标识","ownerid"}
_SIMPLE = re.compile(r"[\w.@+\-:]{1,180}")
_PAIR_STRICT = re.compile(r"([\w.\- ]{1,60})\s*[=:：]\s*([\w.@+\-:]{1,180})")
_UNICODE = re.compile(r'\\u([a-fA-F0-9]{4})')
_HEX = re.compile(r"(?:[0-9A-Fa-f]{2}){6,}")


class Object(list):
    """JSON object with original order and duplicate keys intact."""


@dataclass
class Record:
    hits: list = field(default_factory=list)  # (kind, path, exact scalar)
    texts: list = field(default_factory=list)  # decoded leaves for network/path matching
    issues: list = field(default_factory=list)
    protected: bool = False
    private_only: bool = False
    structured: bool = False
    expanded: int = 0
    layers: int = 0

    @property
    def guarded(self):
        return bool(self.hits or self.issues or self.protected or self.structured)


class Limit(Exception):
    pass


def _invalid_constant(token):
    raise ValueError("非标准 JSON 数值")


def _text(raw):
    if raw.startswith((b'\xff\xfe', b'\xfe\xff')):
        codec = "utf-16"
    elif raw[:4].count(0) >= 2:
        codec = "utf-16-be" if raw.startswith(b'\0') else "utf-16-le"
    else:
        codec = "utf-8-sig"
    try:
        s = raw.decode(codec)
    except UnicodeError:
        return ""
    if any(ord(c) < 32 and c not in '\t\r\n' for c in s):
        return ""
    return s.strip()


def _unwrap(s, rec, *, allow_empty_object=False):
    match = _DECLARED.match(s)
    token = s[match.end():] if match else s
    if '\n' in token or '\r' in token:
        token = ''.join(token.split())
    if len(token) < 8 and not (allow_empty_object and token == "e30="):
        return None
    if _HEX.fullmatch(token):
        raw = bytes.fromhex(token)
        label = 'Hex'
    elif _B64.fullmatch(token):
        try:
            raw = base64.b64decode(token+'='*(-len(token)%4),altchars=b'-_',validate=True)
        except (binascii.Error,ValueError):
            return None
        label = 'Base64URL' if '-' in token or '_' in token else 'Base64'
        if base64.b64encode(raw).decode().rstrip('=') != token.translate(str.maketrans('-_', '+/')).rstrip('='):
            return None
    else:
        return None
    if raw.startswith(b'\x1f\x8b\x08') or raw[:2] in (b'x\x01',b'x\x9c',b'x\xda',b'x^'):
        try:
            stream = zlib.decompressobj(47)
            raw = stream.decompress(raw, MAX_TEXT+1)
            if len(raw) > MAX_TEXT:
                raise Limit("压缩属性展开超限")
            if not stream.eof or stream.unused_data:
                rec.issues.append("压缩属性截断或有额外数据")
            label += ' / 解压'
        except zlib.error:
            if match or _SUSPECT.match(token):
                rec.issues.append("无法解压编码属性")
            return None
    decoded = _text(raw)
    if decoded and decoded != s:
        return label, decoded
    return None


def _safe_name(name):
    return (len(name) <= 128 and not protected_origin(name)
            and not _SPECIAL.search(name) and not classify_source(name))


def classify_source(name):
    named = classify(name)
    return named and named[0].startswith("专用标识")


def eligible_name(name):
    """Never clear an encoded property masquerading as a special system field."""
    return bool(name and _safe_name(name) and re.fullmatch(r"[\w. -]+", name)
                and not re.search(r"(?i)customxml|guid|doc(?:ument)?id|rsid|revision|templatepath|"
                                  r"serial|project|contract|amount|price|total|合同|报价|金额|项目|编号", name))


def private_slot(name, value):
    """Extra gate for binary containers with no OOXML property definition."""
    if (not isinstance(value,str) or not eligible_name(name) or
            not re.fullmatch(r"(?i)(?:KSOTemplateDocerSaveRecord|(?:wps|kso|office)?"
                             r"(?:account|device|user|editor|contact|private)(?:info|record|metadata))",name)):
        return False
    rec = decode(value,name)
    return rec.layers > 0 and rec.private_only


def decode(value, location=""):
    rec = Record()
    if not isinstance(value, str) or not value.strip():
        return rec
    declared = bool(_CONTEXT.search(location))
    count = 0

    def cost(depth, size=0):
        nonlocal count
        count += 1
        rec.expanded += size
        if depth > MAX_DEPTH or count > MAX_NODES or rec.expanded > MAX_WORK or size > MAX_TEXT:
            raise Limit("编码层级、字段数或展开长度超限")

    def mark(key, scalar, path):
        if not scalar or not scalar.strip():
            return False
        kind = classify(key)
        contact = standalone_contact(key, scalar)
        name = normalized_key(key)
        if kind:
            typ = kind[0]
        elif contact:
            typ = contact
        elif personal_property(key):
            typ = "个人自定义属性 · " + key
        elif name in {"clientip","originip","clientipaddress","networkmac","sourceip","localmacaddress"}:
            typ = standalone_contact('mac' if "mac" in name else 'ip',scalar) or "设备或网络属性"
        else:
            return False
        rec.hits.append((typ, path, scalar))
        if not _safe_name(key) or protected_origin("",scalar):
            rec.protected = True
        return bool(_SIMPLE.fullmatch(scalar) and
                    (name in _DIRECT or personal_property(key) or contact))

    def tree(node, path, depth, parent=''):
        cost(depth)
        if isinstance(node,Object):
            seen = set()
            ok = bool(node)
            # Serialized property bags often supply the key as another member.
            # Do not infer deletability for a record with additional members.
            mapping = {k.casefold():v for k,v in node}
            name = mapping.get("name",mapping.get("key"))
            slot = next((k for k in ("value","val") if k in mapping),None)
            if slot and isinstance(name,str) and re.fullmatch(r"[\w. -]{1,64}",name):
                if classify(name) or personal_property(name) or standalone_contact(name,str(mapping[slot])):
                    match = tree(mapping[slot],path+' / '+name,depth+1,name)
                    if len(node)==2:
                        return match
            for key, child in node:
                key = unquote(key) if '%' in key else key
                cost(depth, len(key))
                if len(key)>256:
                    raise Limit("编码字段名过长")
                if any(0xd800 <= ord(c) <= 0xdfff for c in key):
                    raise Limit("编码字段名含无效 Unicode")
                norm = normalized_key(key)
                if not _safe_name(key):
                    rec.protected = True
                if norm in seen:
                    ok = False
                    rec.issues.append("编码记录存在重复键")
                seen.add(norm)
                if isinstance(child,list) and norm not in _WRAPPERS and not classify(key):
                    ok = False
                if not re.fullmatch(r"[\w. -]+",key):
                    ok = False
                if not tree(child, path+' / '+key, depth+1, key):
                    ok = False
            return ok
        if isinstance(node,list):
            results = [tree(v, path+f'[{i}]', depth+1, parent) for i,v in enumerate(node)]
            return bool(results) and all(results)
        if node is None or isinstance(node,bool):
            return False
        text = str(node)
        if any(0xd800 <= ord(c) <= 0xdfff for c in text):
            raise Limit("编码内容含无效 Unicode")
        return walk(text, path, depth, parent)

    def walk(s, path, depth, key=''):
        cost(depth,len(s))
        s = s.strip()
        if not s:
            return False
        if protected_origin("",s):
            rec.protected = True
        if s[0] in '[{' or (s[0]=='"' and s[-1]=='"' and len(s)>1):
            try:
                parsed = json.loads(s,object_pairs_hook=Object,parse_int=str,parse_float=str,
                                    parse_constant=_invalid_constant)
            except (ValueError, RecursionError):
                if '&' in s and html.unescape(s)!=s:
                    rec.layers += 1
                    return walk(html.unescape(s),path+' / 实体',depth+1,key)
                if _ESCAPE.search(s) and unquote(s)!=s:
                    rec.layers += 1
                    return walk(unquote(s),path+' / URL',depth+1,key)
                if declared or (path and s[0] in '[{') or s.startswith(('{"','[{"')):
                    rec.issues.append("编码 JSON 结构异常")
            else:
                rec.structured = True
                rec.layers += 1
                nested = tree(parsed,path+' / JSON',depth+1)
                return nested and (not key or normalized_key(key) in _WRAPPERS)
        if _ESCAPE.search(s):
            try:
                expanded = unquote(s,errors='strict')
            except UnicodeError:
                rec.issues.append("百分号编码无效")
            else:
                if expanded != s:
                    rec.layers += 1
                    return walk(expanded,path+' / URL',depth+1,key)
        if '&' in s and re.search(r'&(?:quot|amp|apos|lt|gt|#\w+);',s):
            expanded = html.unescape(s)
            if expanded != s:
                rec.layers += 1
                return walk(expanded,path+' / 实体',depth+1,key)
        if '\\u' in s and _UNICODE.search(s):
            expanded = _UNICODE.sub(lambda m:chr(int(m[1],16)),s)
            if any(0xd800 <= ord(c) <= 0xdfff for c in expanded):
                raise Limit("编码内容含无效 Unicode")
            rec.layers += 1
            return walk(expanded,path+' / Unicode',depth+1,key)
        if s.startswith("<") and s.endswith(">") and (path or declared or "</" in s or "/>" in s):
            rec.structured = True
            try:
                root = ET.fromstring(s.encode(),ET.XMLParser(resolve_entities=False,no_network=True,
                    load_dtd=False,huge_tree=False))
                if root.getroottree().docinfo.doctype:
                    raise Limit("编码 XML 含外部或内部声明")
                for node in root.iter(tag=ET.Element):
                    cost(depth)
                    tag = ET.QName(node).localname
                    loc = path+' / XML / '+tag
                    named = node.get("name") or node.get("key")
                    if named and len(named)>256:
                        raise Limit("编码 XML 字段名过长")
                    if node.text:
                        walk(node.text,loc,depth+1,named or tag)
                    for attr,val in node.items():
                        field = ET.QName(attr).localname
                        walk(val,loc+' / '+field,depth+1,
                             (named or tag) if field in ('value','val') else field)
            except (ET.XMLSyntaxError,ValueError):
                if path or declared:
                    rec.issues.append("编码 XML 结构异常")
            return False
        # Plain numbers, GUIDs and other identity values are not assumed to
        # be further encodings unless the interior has recognizable structure.
        # A cleaned Word commondata variable contains the Base64 form of {}.
        # Read it back on the second scan without guessing other short tokens.
        unwrapped = _unwrap(s,rec,allow_empty_object=not path and location.endswith(" / docVar / commondata"))
        if unwrapped:
            label, inner = unwrapped
            if (not key or any(c in inner for c in '{[<%:=') or _SUSPECT.match(inner)
                    or (classify(key) and (s.endswith('=') or _DECLARED.match(s)) and _SIMPLE.fullmatch(inner))):
                rec.layers += 1
                ok = walk(inner,path+' / '+label,depth+1,key)
                if _DECLARED.match(s) and not rec.hits and not rec.structured:
                    rec.issues.append("显式编码内容无法确认")
                return ok
        elif _DECLARED.match(s) or (len(s)>12 and _SUSPECT.match(s) and
                                     (not key or normalized_key(key) in _WRAPPERS)):
            rec.issues.append("疑似编码属性无法完整解码")
        if path and (any(c in s for c in ':./\\@-') or 'mac' in key.casefold()):
            rec.texts.append((path,s))
        if key:
            if mark(key,s,path):
                return True
            if classify(key) or personal_property(key):
                # Keep reporting unknown/complex values, including named aliases,
                # but never infer that the enclosing record is disposable.
                if not any(c in s for c in '=:：'):
                    return False
        if ':' in s and len(s)<=45:
            try:
                ipaddress.IPv6Address(s)
                return False
            except ValueError:
                pass
            if standalone_contact("mac",s):
                return False
        if any(c in s for c in '=:：'):
            if s.count('&')+s.count(';')+s.count('；')>MAX_NODES:
                raise Limit("编码属性键值对过多")
            parts = re.split('[&;；]',s)
            pairs = [_PAIR_STRICT.fullmatch(p.strip()) for p in parts]
            if all(pairs):
                flags = [walk(m[2],path+' / '+m[1],depth+1,m[1]) for m in pairs]
                if any(flags):
                    rec.structured = True
                return (all(flags) and len({normalized_key(m[1]) for m in pairs})==len(pairs)
                        and all(classify(m[1]) or personal_property(m[1]) or
                                standalone_contact(m[1],m[2]) for m in pairs)
                        and (not key or normalized_key(key) in _WRAPPERS))
            for name,val in iter_pairs(s):
                cost(depth,len(val))
                mark(name,val,path+' / '+name)
        # A token in a URI, prefixed string, or signed envelope is read-only.
        for m in _TOKEN.finditer(s):
            if m[0] == s:
                continue
            cost(depth)
            item = _unwrap(m[0],rec)
            if item and (any(c in item[1] for c in '{[<%:=') or _SUSPECT.match(item[1])):
                rec.layers += 1
                walk(item[1],path+f' / 片段 {m.start()+1} / '+item[0],depth+1)
        return False

    try:
        whole = walk(value,'',0)
        if declared and not rec.hits:
            rec.issues.append("已知编码记录未能识别内部字段")
        rec.private_only = bool(whole and rec.hits and not rec.protected and not rec.issues
                                and not (keeping_devices() and device_record(rec)))
    except (Limit,RecursionError,UnicodeError) as exc:
        rec.issues.append(str(exc) if isinstance(exc,Limit) else "编码文本结构或字符无效")
    return rec
