"""Put identical network data in a page and in its metadata, then verify both reports."""
from pathlib import Path
import json, os, sys, tempfile, unittest, zipfile
PROJECT=Path(__file__).resolve().parents[1]
BASE=PROJECT/'dist/BidPrivacy-1.4.2' if os.environ.get('BID_TEST_DIST')=='1' else PROJECT
sys.path[:0]=[str(BASE/'app'),str(BASE/'vendor'),str(PROJECT/'tests')]
from main import Batch
from test_formats import modern_file
import pikepdf

PAIR='192.0.2.58 02:AA:BB:CC:DD:EE'
BODY=PAIR+' 198.51.100.39 02:11:22:33:44:55 BODY_ONLY_TOKEN'

def sample(path,include_property):
    if path.suffix=='.pdf':
        with pikepdf.Pdf.new() as pdf:
            page=pdf.add_blank_page()
            page.Resources=pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=pikepdf.Dictionary(
                Type=pikepdf.Name.Font,Subtype=pikepdf.Name.Type1,BaseFont=pikepdf.Name.Helvetica)))
            page.Contents=pdf.make_stream(('BT /F1 10 Tf 10 200 Td ('+BODY+') Tj ET').encode())
            pdf.docinfo.Author='Test Author'
            if include_property:pdf.docinfo.Subject=PAIR
            pdf.save(path)
        return
    modern_file(path)
    with zipfile.ZipFile(path) as z:
        parts={name:z.read(name) for name in z.namelist()}
    if path.suffix=='.docx':
        parts['word/document.xml']=parts['word/document.xml'].replace('报价说明'.encode(),BODY.encode())
    else:
        sheet='xl/worksheets/sheet1.xml'
        parts[sheet]=parts[sheet].replace(b'</sheetData>',(
            '<row r="4"><c r="A4" t="inlineStr"><is><t>'+BODY+'</t></is></c></row></sheetData>').encode())
    if include_property:
        part='docProps/core.xml'
        parts[part]=parts[part].replace(b'</cp:coreProperties>',(
            '<dc:subject>'+PAIR+'</dc:subject></cp:coreProperties>').encode())
    with zipfile.ZipFile(path,'w',compression=zipfile.ZIP_DEFLATED) as z:
        for k,v in parts.items():z.writestr(k,v)

class OnlyMetadata(unittest.TestCase):
    def test_paired_files_ui_data_and_html(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for ext in ('.docx','.xlsx','.pdf'):
                for name in ['body','meta']:
                    sample(root/(name+ext),name=='meta')
            batch=Batch(None,lambda **event:None)
            batch.scan([root],{'mode':'blind','ocr':True,'keywords':['BODY_ONLY_TOKEN']})
            self.assertEqual(len(batch.rows),6)
            for row in batch.rows:
                meta=row['name'].startswith('meta')
                self.assertEqual(row['status'],'review' if meta else 'ready',row)
                signals=[i for i in row['items'] if i['kind'] in ('疑似 IP 地址','疑似 MAC 地址')]
                self.assertEqual({i['value'] for i in signals},set(PAIR.split()) if meta else set(),row)
                self.assertTrue(all('subject' in i['where'].lower() for i in signals),signals)
            report=root/'report.html'
            batch.report(report)
            for data in (json.dumps(batch.rows,ensure_ascii=False),report.read_text(encoding='utf-8')):
                for text in PAIR.split():self.assertIn(text,data)
                for text in ('198.51.100.39','02:11:22:33:44:55','BODY_ONLY_TOKEN','暗标','OCR'):self.assertNotIn(text,data)
    def test_outer_filename_is_not_source_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'192.0.2.58-02-AA-BB-CC-DD-EE.docx'
            sample(path,False)
            batch=Batch(None,lambda **event:None)
            batch.scan([path])
            self.assertEqual(batch.rows[0]['status'],'ready',batch.rows)
            self.assertFalse(any('地址' in item['kind'] for item in batch.rows[0]['items']))

if __name__=='__main__':unittest.main()
