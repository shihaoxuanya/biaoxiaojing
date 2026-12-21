"""Regressions for isolated PDF export and preserving original-file findings."""
from io import BytesIO
import os, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile
PROJECT=Path(__file__).resolve().parents[1]
BASE=PROJECT/'dist/BidPrivacy-1.4.2' if os.environ.get("BID_TEST_DIST")=='1' else PROJECT
sys.path[:0]=[str(BASE/'app'),str(BASE/'vendor'),str(PROJECT/'tests')]
from PIL import Image
from main import build_report,where,copy_result
from check import scan_file
from scan_context import digest
from test_formats import modern_file
import render_office as renderer

class OfflineLayout(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(prefix="BP-layout-")
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.src=self.root/'合成.docx'
        modern_file(self.src)
        image=BytesIO()
        Image.new('RGB',(16,12),'white').save(image,format="PNG")
        with ZipFile(self.src,"a") as z:
            z.writestr('word/media/demo.png',image.getvalue())
        self.original=self.src.read_bytes()
        self.events=[]

    def run_check(self):
        job=self.root/'job'
        job.mkdir()
        return scan_file(self.src,{},digest(self.original),job,lambda *msg:self.events.append(msg))

    def test_profile_and_export_child_only(self):
        original_env=os.environ.copy()
        staging=self.root/'source'
        with patch('render_office.subprocess.Popen') as start:
            p=start.return_value.__enter__.return_value
            p.returncode=0
            def wait(**kwargs):
                (staging/'input.pdf').write_bytes(b'%PDF-dummy')
                return 0
            p.wait.side_effect=wait
            renderer._export(Path('soffice.com'), self.src,staging,'.docx',120,'原件',lambda *_:None)
        self.assertEqual(original_env,dict(os.environ))
        cmd=start.call_args.args[0]
        self.assertIn('--headless',cmd)
        self.assertIn('--convert-to',cmd)
        self.assertNotIn('--print-to-file',cmd)
        self.assertNotIn('-p',cmd)
        env=start.call_args.kwargs['env']
        for switch in ('SAL_DISABLE_PRINTERLIST','SAL_DISABLE_DEFAULTPRINTER'):
            self.assertEqual(env[switch],'1')
        root=ET.parse(staging/'profile/user/registrymodifications.xcu')
        ns={'oor':'http://openoffice.org/2001/registry'}
        self.assertEqual(root.findtext(".//item[@oor:path='/org.openoffice.Office.Common/Save/Document']/prop[@oor:name='LoadPrinter']/value",namespaces=ns),'false')
        self.assertEqual(root.findtext(".//prop[@oor:name='DisableMacrosExecution']/value",namespaces=ns),'true')

    def test_export_budget_and_timeout(self):
        self.assertGreater(renderer.export_timeout(12223582,85),renderer.export_timeout(5000,0))
        self.assertLessEqual(renderer.export_timeout(256<<20,1600),240)
        with patch('render_office.subprocess.Popen') as start:
            p=start.return_value.__enter__.return_value
            p.poll.return_value=None
            with self.assertRaisesRegex(TimeoutError,'副本对照页导出超时'):
                renderer._export(Path('soffice.com'),self.src,self.root/'target','.docx',0,'副本',lambda *_:None)
            p.kill.assert_called_once()

    def test_timeout_keeps_original_checklist_and_bytes(self):
        with patch('render_office.render',side_effect=TimeoutError('原件对照页导出超时（121 秒）')):
            row=self.run_check()
        self.assertEqual(row['status'],'review',row)
        self.assertEqual(len(row['errors']),1)
        self.assertEqual(row['layout'],'导出超时')
        self.assertTrue(row['layoutOnly'])
        self.assertFalse(row['canClean'])
        self.assertFalse(row['cleaned'])
        self.assertNotIn('verifiedDigest',row)
        self.assertEqual(where(row),Path('待人工复核/版式待核'))
        by_key={x['id']:x for x in row['checks']}
        self.assertEqual(by_key['properties']['label'],'2 项未清理')
        self.assertEqual(by_key['network']['label'],'未检出')
        self.assertEqual(by_key['images']['label'],'已查 1 张')
        self.assertEqual(by_key['embedded']['state'],'na')
        self.assertFalse(any(c['state'] in ('found','limited','removed') for c in row['checks']))
        row['rel']=self.src.name
        row['dest']=copy_result(self.src,Path(row['rel']),row,self.root/'job/out',self.root/'out',None)
        self.assertEqual(Path(row['dest']).read_bytes(),self.original)
        self.assertEqual(self.src.read_bytes(),self.original)
        report=build_report([row],[],0)
        self.assertIn('已放弃清理结果',report)
        self.assertIn('原件检查清单',report)
        self.assertNotIn('未能核实',report)
        self.assertNotIn('可清理',report)

    def test_page_difference_still_blocks_release(self):
        with patch('check.render',return_value=['第 1 页渲染结果有变化']):
            row=self.run_check()
        self.assertEqual(row['status'],'review')
        self.assertEqual(row['layout'],'未通过')
        self.assertEqual((self.root/'job/out').read_bytes(),self.original)

    def test_structure_error_never_reported_as_layout_only(self):
        with patch('office_modern.verify',return_value=['部件不一致']),patch('check.render') as render:
            row=self.run_check()
        self.assertNotIn('layoutOnly',row)
        self.assertEqual(row['errors'],['部件不一致'])
        render.assert_not_called()

if __name__=='__main__':unittest.main()
