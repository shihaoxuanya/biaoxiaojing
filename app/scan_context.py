"""Shared evidence collector. All source data is local. Embedded objects are read-only."""
from __future__ import annotations
from pathlib import Path
from io import BytesIO
from urllib.parse import unquote
import hashlib, re, ipaddress, warnings
from PIL import Image
from encoded_metadata import decode
from device_choice import device_kind, device_record
from identifiers import classify, iter_pairs, personal_property, protected_origin, standalone_contact

ROOT = Path(__file__).resolve().parent.parent
Image.MAX_IMAGE_PIXELS = 32_000_000
MAX_NESTED=50*1024*1024
MAX_FILE=256*1024*1024
MAX_OBJECTS=192
MAX_ITEMS=14000
SUPPORTED={'.docx','.doc','.xls','.xlsx','.pdf','.docm','.xlsm'}
SUPPORTED_IMG={'.png','.jpg','.jpeg','.tif','.tiff','.bmp','.gif','.webp'}
def digest(data):return hashlib.sha256(data).hexdigest()

def plain_xml_text(node):
    """Accept only literal metadata with optional XML language and whitespace hints."""
    xml = "{http://www.w3.org/XML/1998/namespace}"
    if len(node) or set(node.attrib) - {xml + "lang", xml + "space"}:
        return False
    lang = node.get(xml + "lang", "")
    return (node.get(xml + "space", "default") in {"default", "preserve"}
            and (not lang or re.fullmatch(r"[A-Za-z]{1,8}(?:-[A-Za-z0-9]{1,8})*", lang) is not None))

def parser(ext):
    if ext=='.pdf':
        import portable_pdf as m
    elif ext in ('.doc','.xls'):
        import legacy_office as m
    elif ext in SUPPORTED:
        import office_modern as m
    else:
        raise ValueError('不支持的格式')
    return m

# Only values from a format-specific metadata field are passed to these matchers.
PATTERNS=[
    ('邮件链接',re.compile(r'''(?i)\bmailto:[^?&<>"\s]{1,320}''')),
    ('本地或共享路径',re.compile(r'''(?:[A-Za-z]:[\\/](?:users|documents and settings)[\\/]|file:(?:/{2,3})|\\\\[\w.-]+\\)[^<>"\r\n\t|]{1,500}''',re.I)),
    ('疑似 IP 地址',re.compile(r'(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])')),
    ('疑似 IPv6 地址',re.compile(r'(?i)(?<![a-f0-9:])(?:[0-9a-f]{0,4}:){2,7}[0-9a-f]{0,4}(?![a-f0-9:])')),
    ('疑似 MAC 地址',re.compile(r'(?i)(?<![a-f0-9])(?:(?:[a-f0-9]{2}[:-]){5}[a-f0-9]{2}|(?:[a-f0-9]{4}\.){2}[a-f0-9]{4})(?![a-f0-9])')),
]
MAC_KEY=re.compile(r'(?i)(?<![a-z])mac(?:[ _-]?(?:address|addr))?(?![a-z])|物理地址|网卡地址')
MAC_PLAIN=re.compile(r'(?i)(?<![a-f0-9])[a-f0-9]{12}(?![a-f0-9])')
VERSION=re.compile(r'(?:版本号?|version|LibreOffice|Microsoft Office|\bv)\s*[:=]?\s*$',re.I)
def reserved(value):
    if decode(value).guarded:return True
    value=unquote(value)
    if protected_origin('',value) or next(iter_pairs(value),None):return True
    if re.search(r'机器码|设备码|标识码|序列号|数字签名|招投标平台|投标工具|(?:^|\b)(?:MAC|IP|UUID|GUID|certificate|fingerprint|machine[\s_-]*id)(?:\b|地址)|[0-9A-F]{8}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{12}|[0-9A-F]{24,}',value,re.I):return True
    return any(p.search(value) for _,p in PATTERNS)
def shorten_err(e):
    return str(e).splitlines()[0][:280] if str(e).strip() else type(e).__name__

class Context:
    def __init__(self,opts=None,progress=None,cache=None):
        # Previous desktop builds sent content-related options. Ignore them entirely.
        self.items=[];self.seen=set();self.blocks=[];self.unknown=[]
        self.depth=0;self.prefix='';self.nested=0;self.assets=0;self.bytes=0;self.text_size=0
        self.assets_hash=[]
        self.decoded_layers=0
        self.decode_work=0
    def _entry(self,kind,where,value,action,reason,*,group_device=False):
        if len(self.items)>=MAX_ITEMS:
            if '发现项过多，已停止收集' not in self.unknown:self.unknown.append('发现项过多，已停止收集')
            return
        key=tuple(str(x) for x in (kind,where,value,action,reason))
        if key not in self.seen:
            self.seen.add(key)
            entry=dict(zip(['kind','where','value','action','reason'],key))
            if action=='clean' and (group_device or device_kind(kind)):
                entry['deviceOptional']=True
            self.items.append(entry)
    def add(self,kind,location,value,action='review',reason=''):
        if action=='clean' and reserved(str(value)):
            action='review';reason='可能含来源、网络或设备标识，保留原值供核对'
        if self.depth and action=='clean':
            action='review';reason='嵌入附件仅检查，未改写'
        if action not in ('clean','review','info'):action='review'
        self._entry(kind,self.prefix+str(location),value,action,reason)
    def personal_scalar(self,name,location,value):
        kind=standalone_contact(name,value)
        if not kind or self.depth:
            raise ValueError('独立个人属性无法核实')
        self._entry(kind,location,value,'clean','仅清空无关联的个人自定义属性值，保留属性定义')
    def _status(self,arr,value):
        t=self.prefix+str(value)
        if t not in arr and len(arr)<200:arr.append(t)
    def block(self,reason): self._status(self.unknown if self.depth else self.blocks,reason)
    def incomplete(self,reason):self._status(self.unknown,reason)
    def record(self,rec,location,*,clean=False,reason=''):
        """Use the same evidence and limits on initial read and fresh recheck."""
        self.decode_work+=rec.expanded
        self.decoded_layers+=rec.layers
        if self.decode_work>64*1024**2:
            self.incomplete('编码元数据展开总量超限')
            return
        for issue in dict.fromkeys(rec.issues):
            self.incomplete(str(location)+' · '+issue)
        if rec.protected and rec.layers:
            self.block(str(location)+' · 编码属性可能包含专用标识或签章，保留原件')
        if clean and (not rec.private_only or self.depth):
            raise ValueError('编码记录不满足独立清理条件')
        why=reason or ('已确认整条属性只含独立的个人字段' if clean else '')
        grouped=clean and device_record(rec)
        for kind,path,value in rec.hits:
            self._entry(kind,self.prefix+str(location)+path,value,'clean' if clean else 'review',why,
                        group_device=grouped)
        if not clean:
            seen={v for kind,_,v in rec.hits if kind.startswith("疑似 ")}
            for path,value in rec.texts:
                if value not in seen:self._plain(value,str(location)+path)
    def text(self,text,location,*,pairs=True):
        """Classify signals in a known metadata field. Never call on document text."""
        if text is None:return
        s=str(text)
        if not s.strip():return
        self.text_size+=len(s)
        if self.text_size>30_000_000:
            self.incomplete('元数据超出离线检查容量');return
        if len(self.items)>=MAX_ITEMS:
            self.incomplete('发现项过多，已停止收集');return
        if pairs:
            rec=decode(s,'' if str(location).endswith(' / 属性名') else str(location))
            self.record(rec,location)
            if (rec.layers and (rec.hits or rec.texts)) or rec.private_only:return
        self._plain(unquote(s) if '%' in s else s,location)
    def _plain(self,s,location):
        # Keep the separator in "IPv6:2001:db8::1" out of the captured address.
        s=re.sub(r'(?i)(\bipv6|\bip|IP地址|IPv6地址)[:：](?=[0-9a-f:])',r'\1 ',s)
        patterns=PATTERNS
        if MAC_KEY.search(str(location)) or MAC_KEY.search(s):
            patterns=patterns+[('疑似 MAC 地址',MAC_PLAIN)]
        for kind,pat in patterns:
            for m in pat.finditer(s):
                found=m.group()
                if 'IP' in kind:
                    if VERSION.search(s[max(0,m.start()-40):m.start()]):continue
                    if (VERSION.search(str(location)) or str(location).endswith('创建程序')) and s.strip()==found:continue
                    try:ipaddress.ip_address(found)
                    except ValueError:continue
                    if found=='::':continue
                why=('邮件链接可能包含个人地址，保留链接目标' if kind=='邮件链接' else
                     '路径可能包含用户名或共享位置' if '路径' in kind else
                     '该值来自文件内的元数据，无法据此确定实际设备')
                self.add(kind,location,found,'review',why+'，请核对来源')
    def _image_xmp(self,data,location):
        from lxml import etree as ET
        raw=data if isinstance(data,bytes) else data.encode('utf-8')
        if len(raw)>8*1024**2:
            self.incomplete(location+' · XMP 超出检查范围')
            return
        try:
            parser=ET.XMLParser(resolve_entities=False,no_network=True,load_dtd=False,huge_tree=False)
            tree=ET.fromstring(raw,parser)
            if tree.getroottree().docinfo.doctype:
                self.incomplete(location+' · XMP 含 DTD 声明')
                return
        except (ValueError,ET.XMLSyntaxError):
            self.incomplete(location+' · 无法完整解析图片 XMP')
            return
        for node in tree.iter(tag=ET.Element):
            label=ET.QName(node).localname
            place=location+' / '+label
            def field(name,value,where):
                if not value or not value.strip():return
                identity=classify(name)
                if identity:
                    self.add(identity[0],where,value,'review',identity[1])
                self.text(value,where)
            for key,val in node.items():
                local=ET.QName(key).localname
                field(local,val,place+' / '+local)
            field(label,node.text,place)
            if classify(label):
                for child in node.iterdescendants(tag=ET.Element):
                    if ET.QName(child).localname in ('li','value','val'):
                        field(label,child.text,place+' / '+ET.QName(child).localname)
                for key,val in node.items():
                    if ET.QName(key).localname in ('resource','val','value'):
                        field(label,val,place+' / '+ET.QName(key).localname)
    def image(self,data,location):
        self.assets+=1
        if self.assets>1600:
            self.incomplete('图片数量超出检查上限');return
        try:
            def record(label,value):
                if value is None or value=='':return
                place=str(location)+' / '+label
                identity=classify(label)
                if identity:self.add(identity[0],place,value,'review',identity[1])
                else:self.add('图片属性 · '+label,place,value,'review','内嵌图片仅查属性，保留原图')
                self.text(value,place)
            with warnings.catch_warnings():
                warnings.simplefilter('error',Image.DecompressionBombWarning)
                with Image.open(BytesIO(data)) as im:
                    if im.width*im.height>32000000:raise ValueError('图像超过 3200 万像素')
                    ex=im.getexif()
                    keys={270:'图片描述',315:'作者',33432:'版权',34853:'GPS 信息',42033:'相机序列号',
                          42032:'设备所有者',271:'设备厂商',272:'设备型号',40093:'作者',37510:'用户备注',
                          40091:'标题',40092:'备注',40094:'关键词',40095:'主题',42037:'镜头序列号'}
                    for group in (ex,ex.get_ifd(34665) if 34665 in ex else {}):
                        for k,label in keys.items():
                            if k not in group:continue
                            val=ex.get_ifd(34853) if k==34853 else group[k]
                            if isinstance(val,bytes):
                                if val.startswith(b'ASCII\0\0\0'):val=val[8:]
                                val=val.decode('utf-16le' if 40091<=k<=40095 else 'utf-8','replace').strip('\x00')
                            record(label,val)
                    for k,val in im.info.items():
                        if not isinstance(val,(bytes,str)) or k.lower() in ('exif','icc_profile','transparency'):continue
                        if k.lower() in ('xmp','xml:com.adobe.xmp'):
                            place=str(location)+' / '+k
                            self._image_xmp(val,place)
                            xml=val.decode('utf-8','replace') if isinstance(val,bytes) else val
                            self.add('图片属性 · XMP',place,xml,'review','图片附带元数据，原图保持不变')
                            continue
                        if isinstance(val,bytes):
                            if not classify(k) and k.lower() not in ('comment','description'):continue
                            val=val.decode('utf-8','replace')
                        if classify(k) or personal_property(k) or k.lower() in ('author','creator','copyright','comment','description','owner','username'):
                            record(k,val)
                        else:self.text(val,str(location)+' / '+k)
                    if getattr(im,'n_frames',1)>1:self.incomplete(str(location)+' 含多帧，已检查首帧属性')
        except Exception as e:
            self.incomplete(str(location)+' · 图像属性未完整检查：'+shorten_err(e))
    def attachment(self,name,data,location):
        self.nested+=1
        if self.nested>MAX_OBJECTS:
            self.incomplete('嵌入附件数量达到上限');return
        old=self.prefix
        self.prefix+=str(location)+' → '+str(name)+' → '
        self.depth+=1
        try:
            if self.depth>5 or not data or len(data)>MAX_NESTED:raise ValueError('嵌套过深、过大或为空')
            self.bytes+=len(data)
            if self.bytes>MAX_FILE:raise ValueError('附件展开总量超限')
            self.assets_hash.append(digest(data))
            ext=Path(str(name)).suffix.lower()
            self.text(name,'附件属性 / 内部名称')
            if ext in SUPPORTED_IMG:self.image(data,'图像')
            elif ext in SUPPORTED:parser(ext).analyze(data,ext,self)
            else:raise ValueError('暂不支持的嵌入格式')
            self.add('内嵌文件','附件',name,'info','逐层只读检查，未改写')
        except Exception as e:self.incomplete('附件未完整检查：'+shorten_err(e))
        finally:self.depth-=1;self.prefix=old
    def result(self):
        return dict(items=self.items,blocks=self.blocks,unknown=self.unknown,
                    attachments=self.nested,images=self.assets,scope='metadata',
                    decodedLayers=self.decoded_layers)
