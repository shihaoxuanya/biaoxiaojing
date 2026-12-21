"""Synthetic regression fixtures. No real users, networks or files are needed."""
import base64
import gzip
from html import escape
from io import BytesIO
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import quote
from zipfile import ZipFile, ZIP_DEFLATED
import zlib

BASE = Path(__file__).resolve().parents[1]
DIST = BASE / "dist/BidPrivacy-1.4.2" if os.environ.get("BID_TEST_DIST") == "1" else BASE
sys.path[:0] = [str(DIST / "app"),str(DIST / "vendor"),str(BASE / "tests")]
from test_hidden import fixture,OD,W
from test_legacy import custom_stream,string_value
from main import Batch
from check import inspect, scan_file
from encoded_metadata import decode, MAX_TEXT
from scan_context import Context
import legacy_office
import office_modern
import portable_pdf
import pikepdf

NAME="KSOTemplateDocerSaveRecord"
SYNTH={"hdid":"f1"*16,"userId":"0000421876"}
RAW=json.dumps(SYNTH,separators=(',',':'))
ENC=base64.b64encode(RAW.encode()).decode()
PART="docProps/custom.xml"


def enc(raw):
    return base64.b64encode(raw.encode() if isinstance(raw,str) else raw).decode()


def make(path, value=ENC, name=NAME, attrs="", other="", extra=None, body=None):
    custom=(f'<Properties xmlns="{OD}custom-properties" xmlns:vt="{OD}docPropsVTypes">'
            '<property fmtid="{D5CDD505-2E9C-101B-9397-08002B2CF9AE}" pid="2" '
            f'name="{name}" {attrs}><vt:lpwstr>{escape(value)}</vt:lpwstr></property>{other}</Properties>')
    more={PART:custom,**(extra or {})}
    if body:
        more["word/document.xml"]=f'<w:document xmlns:w="{W}"><w:body>{body}</w:body></w:document>'
    fixture(path,custom=True,extra=more)
    return path.read_bytes()


def make_pdf(value=ENC,key=NAME,signed=False,compressed=False):
    buf=BytesIO()
    with pikepdf.Pdf.new() as pdf:
        pdf.add_blank_page()
        pdf.docinfo["/"+key]=value
        pdf.docinfo.Title="Example Title"
        if signed:
            pdf.Root.AcroForm=pikepdf.Dictionary(SigFlags=3, Fields=pikepdf.Array())
        pdf.save(buf,object_stream_mode=pikepdf.ObjectStreamMode.generate if compressed else pikepdf.ObjectStreamMode.disable)
    return buf.getvalue()


def fields(ctx,action):
    return {r["value"] for r in ctx.items if r["action"]==action and ("hdid" in r["kind"] or "userId" in r["kind"])}


class Encoded(unittest.TestCase):
    def setUp(self):
        d=tempfile.TemporaryDirectory(prefix="BP-recode-",ignore_cleanup_errors=True)
        self.addCleanup(d.cleanup)
        self.root=Path(d.name)
        self.path=self.root/"sample.docx"

    def test_layers(self):
        for value in [RAW, ENC,ENC.rstrip('='),'\r\n'.join([ENC[:20],ENC[20:]]),
                      enc(ENC),enc(RAW.encode("utf-16le")),enc(RAW.encode("utf-16be")),
                      RAW.encode().hex(), quote(quote(RAW,safe=''),safe=''),
                      enc(quote(RAW,safe='')), enc(gzip.compress(RAW.encode())), enc(zlib.compress(RAW.encode())),
                      json.dumps({"data":[SYNTH]}), json.dumps([{"name":k,"value":v} for k,v in SYNTH.items()]),
                      enc(escape(RAW)), enc(RAW.replace('userId',r'user\u0049d')),
                      "data:application/json;base64,"+ENC, json.dumps({"payload":ENC}),
                      "userId="+SYNTH["userId"]+"&HD_ID="+SYNTH["hdid"]]:
            with self.subTest(sample=value[:20]):
                rec=decode(value)
                self.assertTrue(rec.private_only,rec)
                self.assertEqual([v for _,_,v in sorted(rec.hits,key=lambda r:r[2])],sorted(SYNTH.values()))
        urlsafe=base64.urlsafe_b64encode(json.dumps({"userId":"甲乙丙？？","hdid":SYNTH["hdid"]},ensure_ascii=False).encode()).decode().rstrip("=")
        self.assertIn(SYNTH["hdid"],[v for _,_,v in decode(urlsafe).hits])

    def test_mixed_records_report_only(self):
        for value in [enc(json.dumps({**SYNTH,"invoiceNumber":"1"})),
                      "https://example.invalid/?c="+ENC, "token="+ENC.rstrip('=')+"&ver=2",
                      "record="+ENC.rstrip('='),enc(f'<info hdid="{SYNTH["hdid"]}"><userId>{SYNTH["userId"]}</userId></info>')]:
            with self.subTest(value=value):
                ctx=inspect(make(self.path,value),'.docx')
                self.assertEqual(fields(ctx,'review'),set(SYNTH.values()),ctx.items)
                self.assertFalse(fields(ctx,'clean'))

    def test_preserved_docvar_has_no_generic_note(self):
        from main import build_report
        settings=f'<w:settings xmlns:w="{W}"><w:docVars><w:docVar w:name="commondata" w:val="{ENC}"/></w:docVars></w:settings>'
        data=make(self.path,"plain","Notes",extra={"word/settings.xml":settings})
        ctx=inspect(data,'.docx')
        self.assertEqual(fields(ctx,'review'),set(SYNTH.values()))
        hits=[i for i in ctx.items if 'commondata' in i['where']]
        self.assertEqual(len(hits),2)
        self.assertTrue(all(i['reason']=='' for i in hits))
        report=build_report([dict(ctx.result(),rel='example.docx',status='review')],[],0)
        for text in ['已保留','commondata',*SYNTH.values()]:
            self.assertIn(text,report)
        for text in ['保留，待核对','只读、含其他字段或无法排除引用','仅核对文件中可识别的元数据','“不适用”表示']:
            self.assertNotIn(text,report)

    def commondata_fixture(self, value=None, *, tail='', settings_extra='', extra=None, attrs=''):
        value=value if value is not None else enc(json.dumps({'hdid':SYNTH['hdid']}))
        xml=(f'<w:settings xmlns:w="{W}"><w:docVars>'
             f'<w:docVar w:name="commondata" w:val="{escape(value)}" {attrs}/>'
             '<w:docVar w:name="OtherField" w:val="TEST-42"/>'
             f'{tail}</w:docVars>{settings_extra}</w:settings>')
        fixture(self.path,people=True,extra={'word/settings.xml':xml,**(extra or {})})
        return self.path.read_bytes()

    def test_independent_commondata(self):
        from lxml import etree as ET
        toc=f'<w:hdr xmlns:w="{W}"><w:fldSimple w:instr="PAGE"/><w:fldSimple w:instr="TOC"/></w:hdr>'
        raw=self.commondata_fixture(extra={'word/header1.xml':toc})
        ctx=inspect(raw,'.docx')
        hits=[i for i in ctx.items if 'commondata' in i['where']]
        self.assertEqual(len(hits),1)
        self.assertEqual(hits[0]['where'],'word/settings.xml / docVar / commondata / Base64 / JSON / hdid')
        self.assertEqual(hits[0]['action'],'clean')
        self.assertEqual(ctx.decoded_layers,2)
        changed=office_modern.clean(raw,'.docx',ctx)
        self.assertFalse(office_modern.verify(raw,changed,'.docx'))
        with ZipFile(BytesIO(changed)) as z,ZipFile(BytesIO(raw)) as orig:
            st=ET.fromstring(z.read('word/settings.xml'))
            data={el.get('{'+W+'}name'):el.get('{'+W+'}val') for el in st.iter('{*}docVar')}
            self.assertEqual(data,{'commondata':enc('{}'),'OtherField':'TEST-42'})
            for part in ('word/document.xml','word/header1.xml','word/_rels/document.xml.rels'):
                self.assertEqual(z.read(part),orig.read(part))
        post=inspect(changed,'.docx')
        self.assertEqual(post.decoded_layers,2)
        self.assertFalse(any('hdid' in i['kind'] for i in post.items))
        self.assertEqual(changed,office_modern.clean(changed,'.docx',post))
        self.assertTrue(office_modern.verify(raw,raw,'.docx'))
        nested=Context()
        nested.attachment('nested.docx',raw,'inner')
        self.assertEqual(fields(nested,'review') & {SYNTH['hdid']},{SYNTH['hdid']})
        self.assertFalse(fields(nested,'clean'))

    def test_commondata_dependencies(self):
        for part,inst in [
            ('word/header1.xml','<w:fldSimple w:instr="DOCVARIABLE &quot;commondata&quot;"/>'),
            ('word/footer1.xml','<w:r><w:instrText>DOCVAR</w:instrText></w:r><w:r><w:instrText>IABLE commondata</w:instrText></w:r>'),
            ('word/endnotes.xml','<w:instrText>DOCVAR</w:instrText><w:delInstrText>old</w:delInstrText><w:instrText>IABLE</w:instrText>'),
            ('word/header1.xml','<w:instrText>DOCVAR</w:instrText><w:ins><w:instrText>old</w:instrText></w:ins><w:instrText>IABLE</w:instrText>'),
            ('word/footnotes.xml','<w:instrText>DOCVARIABLE</w:instrText><w:fldChar w:fldCharType="begin"/>'),
            ('word/header2.xml','<w:fldSimple w:instr="MACROBUTTON test"/>'),
            ('word/header2.xml','<w:altChunk/>'),('word/comments.xml','<w:dataBinding/>')]:
            with self.subTest(part=part,field=inst):
                data=self.commondata_fixture(extra={part:f'<w:hdr xmlns:w="{W}">{inst}</w:hdr>'})
                self.assert_commondata_unchanged(data)
        for options in [
            {'settings_extra':'<w:attachedTemplate/>'},
            {'settings_extra':'<w:documentProtection w:enforcement="1"/>'},
            {'attrs':'other="unexpected"'},
            {'tail':'<w:docVar w:name=" CommonData " w:val="extra"/>'},
            {'extra':{'word/_rels/document.xml.rels':'<Relationships/>'}},
            {'extra':{'_xmlsignatures/sig1.xml':'<Signature/>'}},
            {'extra':{'word/vbaProject.bin':b'dummy'}}]:
            with self.subTest(options=options):
                self.assert_commondata_unchanged(self.commondata_fixture(**options))
        self.assert_commondata_unchanged(self.commondata_fixture(),'.docm')

    def assert_commondata_unchanged(self,data,ext='.docx'):
        ctx=inspect(data,ext)
        self.assertIn(SYNTH['hdid'],fields(ctx,'review'),ctx.items)
        self.assertNotIn(SYNTH['hdid'],fields(ctx,'clean'))
        if not ctx.blocks:
            with ZipFile(BytesIO(data)) as before,ZipFile(BytesIO(office_modern.clean(data,ext,ctx))) as after:
                self.assertEqual(before.read('word/settings.xml'),after.read('word/settings.xml'))

    def test_commondata_unknown_shapes(self):
        h=SYNTH['hdid']
        for v in [ENC,enc(json.dumps({'hdid':h,'amount':100})),
                  enc(json.dumps({'hdid':h,'signature':'xyz'})),enc(json.dumps({'data':{'hdid':h}})),
                  enc('{"hdid":"'+h+'","hdid":"'+h+'"}'),enc(enc(json.dumps({'hdid':h}))),
                  json.dumps({'hdid':h})]:
            with self.subTest(value=v):
                self.assert_commondata_unchanged(self.commondata_fixture(v))
        for v in [enc('{"hdid":"short"}'),enc('{"hdid":123}'),enc('{"hdid":"'+h+'"}')+'=','not base64']:
            self.assertIsNone(office_modern._single_commondata_hdid(v))

    def test_commondata_failed_recheck_preserves_original(self):
        raw=self.commondata_fixture()
        start=scan_file(self.path,{},'',self.root,lambda *a:None)
        with patch('check.render',return_value=['版式发生变化']):
            row=scan_file(self.path,{'includeDevices':True},start['sha'],self.root,lambda *a:None)
        self.assertEqual(row['status'],'review')
        self.assertEqual(row['cleaned'],0)
        self.assertEqual((self.root/'out').read_bytes(),raw)
        copy=office_modern.clean(raw,'.docx',inspect(raw,'.docx'))
        with ZipFile(BytesIO(copy)) as z:
            tampered=BytesIO()
            with ZipFile(tampered,'w',ZIP_DEFLATED) as out:
                for key in z.namelist():
                    blob=z.read(key)
                    if key=='word/settings.xml':blob=blob.replace(b'TEST-42',b'TEST-43')
                    out.writestr(key,blob)
        self.assertTrue(office_modern.verify(raw,tampered.getvalue(),'.docx'))

    def test_expansion_failures_never_pass(self):
        for value in ["eyJ-invalid%", "base64:====", enc('{"userId":"1","userId":"2"}'),
                      enc('{"userId":NaN}'),enc('{"userId":Infinity}'),
                      enc('{"userId":"1",'),enc(r'{"\ud800":{"hdid":1}}'),
                      enc('<!DOCTYPE x [<!ENTITY y "sample">]><x>&y;</x>'),
                      enc(gzip.compress(b'x'*(MAX_TEXT+1))),enc('['*16+RAW+']'*16)]:
            ctx=inspect(make(self.path,value),'.docx')
            self.assertTrue(ctx.unknown,ctx.items)
            json.dumps(ctx.result(),ensure_ascii=False).encode()
        result=scan_file(self.path,{},'',self.root,lambda *args:None)
        self.assertFalse(result["canClean"])
        self.assertEqual(result["status"],"review")

    def test_modern_documents(self):
        for ext in ['.docx','.xlsx']:
            for key in [NAME,"OtherPrivateRecord"]:
                data=make(self.path.with_suffix(ext),enc(quote(RAW,safe="")),name=key)
                ctx=inspect(data,ext)
                self.assertEqual(fields(ctx,'clean'),set(SYNTH.values()),ctx.items)
                self.assertFalse(ctx.unknown or ctx.blocks)
                copy=office_modern.clean(data,ext,ctx)
                self.assertFalse(office_modern.verify(data,copy,ext))
                self.assertEqual(copy,office_modern.clean(copy,ext,inspect(copy,ext)))
                self.assertFalse(any(fields(inspect(copy,ext),s) for s in ('info','review','clean')))
                with ZipFile(BytesIO(copy)) as z:
                    self.assertIn(key.encode(),z.read(PART))
                    self.assertNotIn(b'JTdC',z.read(PART))

    def test_references_and_protection(self):
        self.assertFalse(decode(enc('{"audit:name":"userId","audit:value":"xx"}')).private_only)
        for opts in [
            {'attrs':'linkTarget="Bookmark1"'},
            {'body':'<w:p><w:r><w:instrText> DOCPRO</w:instrText></w:r><w:r><w:instrText>PERTY "'+NAME+'"</w:instrText></w:r></w:p>'},
            {'extra':{'word/header1.xml':f'<w:hdr xmlns:w="{W}"><w:fldSimple w:instr="DOCPROPERTY Example"/></w:hdr>'}},
            {'extra':{'word/settings.xml':f'<w:settings xmlns:w="{W}"><w:documentProtection w:enforcement="1"/></w:settings>'}},
            {'extra':{'_xmlsignatures/sig1.xml':'<Signature/>'}},
            {'other':'<property name="second" pid="2"><vt:lpwstr>keep</vt:lpwstr></property>'},
            {'name':'ICV'}, {'name':'AuditTrail'}, {'name':'文件制作机器码'}]:
            with self.subTest(opts=opts):
                data=make(self.path,**opts)
                ctx=inspect(data,'.docx')
                self.assertEqual(fields(ctx,'review'),set(SYNTH.values()),ctx.items)
                self.assertFalse(fields(ctx,'clean'))
                if not ctx.blocks:
                    out=office_modern.clean(data,'.docx',ctx)
                    with ZipFile(BytesIO(out)) as z:self.assertIn(ENC.encode(),z.read(PART))
        ctx=inspect(make(self.path,enc(json.dumps({**SYNTH,"投标文件制作机器码":"protected"}))),'.docx')
        self.assertTrue(ctx.blocks)

    def test_links_images_xml_and_attachments_readonly(self):
        from PIL import Image,PngImagePlugin
        buf=BytesIO()
        meta=PngImagePlugin.PngInfo()
        meta.add_text("Description",ENC)
        Image.new("RGB",(3,3),"red").save(buf,"PNG",pnginfo=meta)
        body=f'<w:p><w:r><w:t>{ENC}</w:t></w:r></w:p>'
        self.assertFalse(fields(inspect(make(self.path,"plain","Notes",body=body),'.docx'),'review'))
        ctx=inspect(make(self.path,'plain','Notes',extra={'customXml/item.xml':f'<meta><entry name="extra" value="{ENC}"/></meta>'}),'.docx')
        self.assertEqual(fields(ctx,'review'),set(SYNTH.values()))
        for name,blob in [('img.png',buf.getvalue()),('inner.pdf',make_pdf()),('inner.docx',make(self.path))]:
            ctx=Context();ctx.attachment(name,blob,"附件")
            self.assertEqual(fields(ctx,'review'),set(SYNTH.values()),ctx.items)
            self.assertFalse(fields(ctx,'clean'))

    def test_legacy_property_round_trip(self):
        for cp in [1200,65001]:
            raw=custom_stream([(2,NAME)],[(2,string_value(ENC,cp,wide=cp==1200))],cp)
            p,=legacy_office._properties(raw,legacy_office.DETAIL)
            ctx=Context();legacy_office._report_custom(ctx,p)
            self.assertEqual(fields(ctx,'clean'),set(SYNTH.values()),ctx.items)
            erased=raw[:p.start]+bytes([p.blank_length])+bytes(p.end-p.start-1)+raw[p.end:]
            self.assertFalse(list(legacy_office._properties(erased,legacy_office.DETAIL)))

    def test_typed_value_and_word_variable(self):
        data=make(self.path,SYNTH["hdid"],"hdid")
        ctx=inspect(data,'.docx')
        self.assertEqual(fields(ctx,'clean'),{SYNTH["hdid"]})
        var=f'<w:settings xmlns:w="{W}"><w:docVars><w:docVar w:name="{NAME}" w:val="{ENC}"/></w:docVars></w:settings>'
        for ref in [None,'<w:p><w:fldSimple w:instr="DOCVARIABLE '+NAME+'"/></w:p>']:
            data=make(self.path,"old","Notes",extra={"word/settings.xml":var},body=ref)
            ctx=inspect(data,'.docx')
            self.assertEqual(fields(ctx,'review' if ref else 'clean'),set(SYNTH.values()),ctx.items)
            out=office_modern.clean(data,'.docx',ctx)
            self.assertFalse(office_modern.verify(data,out,'.docx'))
            with ZipFile(BytesIO(out)) as z:
                self.assertEqual(ENC.encode() in z.read("word/settings.xml"),bool(ref))

    def test_pdf(self):
        for compressed in [False,True]:
            data=make_pdf(compressed=compressed)
            ctx=inspect(data,'.pdf')
            self.assertEqual(fields(ctx,'clean'),set(SYNTH.values()),ctx.result())
            out=portable_pdf.clean(data,'.pdf',ctx)
            self.assertFalse(portable_pdf.verify(data,out,'.pdf'))
            with pikepdf.open(BytesIO(out)) as pdf:
                self.assertNotIn('/'+NAME,pdf.docinfo)
                self.assertEqual(str(pdf.docinfo.Title),"Example Title")
            self.assertFalse(fields(inspect(out,'.pdf'),'review'))
        for data in [make_pdf(signed=True),make_pdf(key="UnknownExtension")]:
            ctx=inspect(data,'.pdf')
            self.assertEqual(fields(ctx,'review'),set(SYNTH.values()))
            self.assertFalse(fields(ctx,'clean'))

    def test_pdf_declared_xmp(self):
        with pikepdf.Pdf.new() as pdf:
            pdf.add_blank_page()
            raw=(f'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
                 f'<rdf:Description rdf:about="" xmlns:e="http://ns.adobe.com/pdfx/1.3/" e:{NAME}="{ENC}">'
                 f'<e:UserInfo>{ENC}</e:UserInfo><e:Other>Keep</e:Other></rdf:Description></rdf:RDF></x:xmpmeta>')
            pdf.Root.Metadata=pdf.make_stream(raw.encode(),Type=pikepdf.Name.Metadata,Subtype=pikepdf.Name.XML)
            buf=BytesIO()
            pdf.save(buf,fix_metadata_version=False)
        data=buf.getvalue()
        ctx=inspect(data,'.pdf')
        self.assertEqual(fields(ctx,'clean'),set(SYNTH.values()),ctx.result())
        out=portable_pdf.clean(data,'.pdf',ctx)
        self.assertFalse(portable_pdf.verify(data,out,'.pdf'))
        with pikepdf.open(BytesIO(out)) as doc:
            self.assertIn(b'Keep',doc.Root.Metadata.read_bytes())
            self.assertNotIn(ENC.encode(),doc.Root.Metadata.read_bytes())

    def test_network_and_aliases(self):
        values={"localIP":"192.0.2.15","macAddress":"02:22:33:44:55:66","wpsUserId":"editor-41","deviceId":"device-234"}
        rec=decode(enc(json.dumps(values)))
        self.assertTrue(rec.private_only)
        self.assertEqual({v for _,_,v in rec.hits},set(values.values()))
        ctx=Context();ctx.text("2001:db8::2","测试")
        self.assertEqual([i['value'] for i in ctx.items],["2001:db8::2"])

    def test_second_read_rejects_reencoded_residual(self):
        original=make(self.path)
        fake=make(self.root/'other.docx',enc(enc(RAW)))
        pre=scan_file(self.path,{},'',self.root,lambda *args:None)
        with patch('office_modern.clean',return_value=fake):
            done=scan_file(self.path,{'includeDevices':True},pre["sha"],self.root,lambda *args:None)
        self.assertEqual(done['status'],'review')
        self.assertGreater(done['postDecodedLayers'],done['decodedLayers'])
        self.assertTrue(any('二次解码' in err for err in done["errors"]))
        self.assertEqual(original,(self.root/'out').read_bytes())

    def test_durable_backup_report_and_clean(self):
        original=make(self.path)
        events=[]
        batch=Batch(None,lambda **e:events.append(e))
        batch.scan([self.path])
        self.assertFalse(batch.include_devices)
        batch.select_devices(True)
        self.assertEqual(batch.rows[0]['status'],'ready',batch.rows)
        batch.clean()
        row=batch.rows[0]
        self.assertEqual(row["status"],"cleaned",row)
        self.assertTrue(row["pages"])
        self.assertEqual(Path(row["backup"]).read_bytes(),original)
        self.assertEqual(row['backupSha'],row['sha'])
        self.assertTrue(events[-1]['backup'])
        self.assertIn("postDecodedLayers",row)
        clean=inspect(Path(row['dest']).read_bytes(),'.docx')
        self.assertFalse(fields(clean,"clean") or fields(clean,"review"))
        self.assertEqual(self.path.read_bytes(),original)
        report=self.root/'report.html'
        batch.report(report)
        html=report.read_text(encoding='utf8')
        for item in ['Base64','重新解码复检','备份 SHA-256',*SYNTH.values()]:
            self.assertIn(item,html)


if __name__=='__main__':
    unittest.main()
