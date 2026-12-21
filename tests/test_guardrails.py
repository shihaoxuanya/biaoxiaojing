"""Regression checks for output safety. All data is synthetic."""
from pathlib import Path
import os, sys, tempfile, unittest, io
from PIL import Image,PngImagePlugin
from unittest.mock import patch
src=Path(__file__).resolve().parents[1]
base=src/'dist/BidPrivacy-1.4.2' if os.environ.get('BID_TEST_DIST')=='1' else src
sys.path[:0]=[str(base/'app'),str(base/'vendor'),str(src/'tests')]
from scan_context import Context, digest
import main
from test_batch import document

class Guardrails(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory(prefix='BP-QA-')
        self.addCleanup(folder.cleanup)
        self.root=Path(folder.name)
        self.batch=main.Batch(None,lambda **event:None)

    def test_address_context(self):
        c=Context({})
        c.text('192.0.2.8、02:aa:bb:cc:dd:ee，2001:db8::9','自定义属性')
        c.text('LibreOffice 26.2.3.2 和 923.333.101.67','程序')
        self.assertEqual({i['value'] for i in c.items},{'192.0.2.8','02:aa:bb:cc:dd:ee','2001:db8::9'})
        self.assertTrue(all(i['action']=='review' for i in c.items))
        c=Context({})
        c.text('https://192.0.2.10:8000/share','链接目标')
        c.text('02AACCDDEEFF','MAC Address')
        c.text('2001%3Adb8%3A%3A3','自定义属性')
        c.text('IPv6:2001:db8::3','自定义属性')
        c.text('16.0.1.2','程序版本')
        self.assertEqual({i['value'] for i in c.items},{'192.0.2.10','02AACCDDEEFF','2001:db8::3'})

    def test_reserved_author_is_read_only(self):
        ctx=Context({})
        for value in ('192.0.2.1','设备码 abc','02:00:00:00:00:01','2001:db8::1'):
            ctx.add('作者','文档属性',value,'clean')
        self.assertTrue(all(i['action']=='review' for i in ctx.items))

    def test_mixed_unknown_and_signed_no_automatic_cleanup(self):
        originals={'损坏.docx':b'not a zip','锁定.pdf':document('encrypted'),'签章.pdf':document('signed')}
        for name,value in originals.items():(self.root/name).write_bytes(value)
        self.batch.scan([self.root],{})
        self.assertTrue(all(r['status']=='review' for r in self.batch.rows))
        self.batch.clean()
        for r in self.batch.rows:
            self.assertEqual(r['status'],'review')
            output=Path(r['dest'])
            self.assertIn('待人工复核',output.parts)
            self.assertEqual(output.read_bytes(),originals[r['name']])
            self.assertEqual((self.root/r['name']).read_bytes(),originals[r['name']])

    def test_unreadable_file_keeps_initial_error_while_remaining_files_are_cleaned(self):
        missing = self.root / 'missing.pdf'
        good = self.root / 'ok.pdf'
        good.write_bytes(document())
        with patch('main.enumerate_files', return_value=(
                [(missing, Path(missing.name)), (good, Path(good.name))], self.root, [], 0)):
            self.batch.scan([missing, good])
        failure = self.batch.rows[0].copy()
        self.assertEqual(failure['status'], 'failed')
        self.assertFalse(failure.get('sha'))
        self.assertIn('源文件已移动', failure['errors'][0])
        self.batch.clean()
        self.assertEqual(self.batch.rows[0], failure)
        self.assertNotIn('backup', self.batch.rows[0])
        self.assertNotIn('dest', self.batch.rows[0])
        self.assertEqual(self.batch.rows[1]['status'], 'cleaned')

    def test_file_change_after_verification(self):
        src=self.root/'原件.pdf';src.write_bytes(document())
        candidate=self.root/'candidate'
        candidate.write_bytes(b'changed')
        row=dict(status='cleaned',size=src.stat().st_size,sha=digest(src.read_bytes()),verifiedDigest=digest(b'allowed'))
        with self.assertRaisesRegex(ValueError,'版本不一致'):
            main.copy_result(src,Path('新文件.pdf'),row,candidate,self.root,None)
        self.assertFalse((self.root/'已清理文件').exists())

    def test_full_disk_no_publish(self):
        src=self.root/'source.pdf'
        src.write_bytes(document())
        before=src.read_bytes()
        self.batch.scan([src],{})
        with patch('main.os.fsync',side_effect=OSError('模拟磁盘空间不足')):
            self.batch.clean()
        self.assertEqual(self.batch.rows[0]['status'],'failed')
        self.assertNotIn('dest',self.batch.rows[0])
        self.assertFalse(list(self.batch.output.rglob('*.pdf')))
        self.assertFalse(list(self.batch.output.rglob('*.tmp')))
        self.assertEqual(src.read_bytes(),before)

    def test_image_metadata(self):
        info=PngImagePlugin.PngInfo()
        info.add_text("Author","测试甲")
        info.add_text("OriginIP","192.0.2.56")
        info.add_text("NetworkMAC","02:AB:10:11:12:13")
        raw=io.BytesIO()
        Image.new('RGB',(140,90),'white').save(raw,'PNG',pnginfo=info)
        c=Context({})
        c.image(raw.getvalue(),'word/media/photo.png')
        self.assertFalse(c.unknown)
        self.assertTrue({'测试甲','192.0.2.56','02:AB:10:11:12:13'}<={i['value'] for i in c.items})

    def test_nested_metadata_read_only(self):
        c=Context({})
        c.attachment('附件.pdf',document(author='示例甲'),'投标响应')
        self.assertTrue(any(i['value']=='示例甲' and i['action']=='review' and '附件.pdf' in i['where'] for i in c.items))
        self.assertFalse(any(i['action']=='clean' for i in c.items))
        self.assertEqual(c.nested,1)

if __name__=='__main__':unittest.main()
