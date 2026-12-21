"""Read the delivery ZIP in a clean local directory with spaces and Chinese characters.
Launch the extracted interpreter, invoke the installed workers and remove only our temp tree.
"""
import sys,subprocess,io
from pathlib import Path
import tempfile, zipfile, unittest

PROJECT=Path(__file__).resolve().parents[1]
ZIP=PROJECT/'release'/'标小净-1.4.2-win-x64.zip'

def smoke(root):
    from base64 import b64encode
    from PIL import Image,ImageFont,ImageDraw
    import main,scan_context
    if not Path(main.__file__).resolve().is_relative_to(root) or not Path(Image.__file__).resolve().is_relative_to(root):
        raise RuntimeError('Unexpected import path')
    sys.path.append(str(PROJECT/'tests'))
    from test_formats import modern_file, OD, MIME, relationships
    samples=root.parent/'测试 文档'
    samples.mkdir()
    path=samples/'技术文件.docx'
    modern_file(path)
    value=b64encode(b'{"userId":"demo-user","hdid":"demo-device"}').decode()
    with zipfile.ZipFile(path) as z:
        parts={k:z.read(k).decode('utf8') for k in z.namelist()}
    parts['docProps/core.xml']=parts['docProps/core.xml'].replace('</cp:coreProperties>',
        '<dc:title xml:space="preserve">报价说明</dc:title>'
        '<dc:subject xml:lang="zh-CN" xml:space="default">项目清单</dc:subject></cp:coreProperties>')
    parts['docProps/app.xml']=f'<Properties xmlns="{OD}extended-properties"><Template>Normal</Template></Properties>'
    demo='cadb'*8
    record=b64encode(('{"hdid":"'+demo+'"}').encode()).decode()
    parts['word/settings.xml']=('<w:settings xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f'<w:docVars><w:docVar w:name="commondata" w:val="{record}"/>'
        '<w:docVar w:name="OtherField" w:val="unchanged"/></w:docVars></w:settings>')
    parts['word/_rels/document.xml.rels']=relationships((OD+'relationships/settings','settings.xml'))
    parts['[Content_Types].xml']=parts['[Content_Types].xml'].replace('</Types>',
        f'<Override PartName="/word/settings.xml" ContentType="{MIME}wordprocessingml.settings+xml"/></Types>')
    for n,part,kind in [(3,'app','extended-properties'),(4,'custom','custom-properties')]:
        parts['_rels/.rels']=parts['_rels/.rels'].replace('</Relationships>',
            f'<Relationship Id="rId{n}" Type="{OD}relationships/{kind}" Target="docProps/{part}.xml"/></Relationships>')
        parts['[Content_Types].xml']=parts['[Content_Types].xml'].replace('</Types>',
            f'<Override PartName="/docProps/{part}.xml" ContentType="{MIME}{kind}+xml"/></Types>')
    with zipfile.ZipFile(path,'w',compression=zipfile.ZIP_DEFLATED) as z:
        for name,part in parts.items():z.writestr(name,part)
        z.writestr('docProps/custom.xml',
            '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/custom-properties" '
            'xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes">'
            '<property fmtid="{D5CDD505-2E9C-101B-9397-08002B2CF9AE}" pid="2" name="KSOTemplateDocerSaveRecord">'
            f'<vt:lpwstr>{value}</vt:lpwstr></property></Properties>')
    source=path.read_bytes()
    # Exercise only the archive's own modules with a synthetic document variable.
    hidden=samples/'带隐藏字段.docx'
    modern_file(hidden)
    with zipfile.ZipFile(hidden,'a') as z:
        z.writestr('word/settings.xml','<w:settings xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:docVars><w:docVar w:name="hdid" w:val="000079"/></w:docVars></w:settings>')
        z.writestr('word/people.xml','<w:people xmlns:w="http://schemas.microsoft.com/office/word/2012/wordml"><w:person w:author="Example"><w:presenceInfo w:providerId="None" w:userId="000018"/></w:person></w:people>')
    original=hidden.read_bytes()
    pic=Image.new('RGB',(1024,158),'white')
    ImageDraw.Draw(pic).text((25,25),'华东测试工程有限公司',font=ImageFont.truetype('msyh.ttc',40),fill='black')
    pic.save(samples/'模拟扫描页.pdf','PDF',resolution=150)
    batch=main.Batch(None,lambda **e:None)
    batch.scan([samples])
    assert not batch.include_devices and batch.device_count
    assert any(i['value']==demo and i['action']=='info' for r in batch.rows for i in r['items'])
    batch.select_devices(True)
    word=next(row for row in batch.rows if row['name']==path.name)
    pdf=next(row for row in batch.rows if row['name'].endswith('.pdf'))
    assert word['status']=='ready',word
    assert len(word['checks'])==8 and any(c['state']=='found' for c in word['checks'])
    assert pdf['status']=='unchanged' and not any('华东测试' in i['value'] for i in pdf['items']),pdf
    batch.clean()
    outputs={r['name']:r for r in batch.rows}
    assert outputs[path.name]['status']=='cleaned',outputs[path.name]
    word=outputs[path.name]
    assert Path(word['backup']).read_bytes()==source==path.read_bytes()
    assert word["backupSha"]==word["sha"] and 'postDecodedLayers' in word
    assert {'demo-user','demo-device','报价说明','项目清单',demo}<={i['value'] for i in word['items'] if i['action']=='clean'}
    assert word['postDecodedLayers']>=2
    assert any(i['value']=='Normal' and i['action']=='info' for i in word['items'])
    with zipfile.ZipFile(word['dest']) as z:
        settings=z.read('word/settings.xml')
        assert record.encode() not in settings and b'e30=' in settings and b'unchanged' in settings
        assert value.encode() not in z.read('docProps/custom.xml')
        assert all(tag not in z.read('docProps/core.xml') for tag in (b'dc:title',b'dc:subject'))
        for name in ['word/document.xml','docProps/app.xml']:
            assert z.read(name)==parts[name].encode('utf8')
    signals=outputs[hidden.name]
    assert len(signals['checks'])==8
    assert any(c['state']=='review' for c in signals['checks'])
    assert any(c['state']=='removed' for c in signals['checks'])
    assert signals['status']=='partial' and hidden.read_bytes()==original,signals
    assert '000079' in {i['value'] for i in signals['items'] if i['action']=='review'}
    assert '000018' in {i['value'] for i in signals['items'] if i['action']=='clean'}
    with zipfile.ZipFile(signals['dest']) as z:
        assert b'000079' in z.read('word/settings.xml')
        assert b'000018' not in z.read('word/people.xml')
    for row in batch.rows:
        assert Path(row['dest']).is_file()
    print("Released package OK: DOCX rendered and verified, image text ignored, originals preserved.")

class Portable(unittest.TestCase):
    @unittest.skipUnless(ZIP.exists(),'Package first')
    def test_extracted_zip(self):
        with tempfile.TemporaryDirectory(prefix='BP-',dir=PROJECT,ignore_cleanup_errors=True) as temp:
            target=Path(temp)/'离线标书 测试'
            with zipfile.ZipFile(ZIP) as z:
                for name in z.namelist():
                    assert name.startswith('BidPrivacy/') and '..' not in name.split('/') and '\\' not in name
                z.extractall(target)
            root=target/'BidPrivacy'
            assert (root/'标小净.exe').exists()
            subprocess.run([str(root/'runtime/python.exe'),'-I','-B','-X','utf8',str(Path(__file__).resolve()),'--check',str(root)],
                           cwd=target,timeout=360,check=True)

if __name__=='__main__':
    if len(sys.argv)>1 and sys.argv[1]=='--check':smoke(Path(sys.argv[2]))
    else:unittest.main()
