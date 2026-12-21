"""Eight rows are evidence summaries, never prefilled green ticks."""
import json, os, sys, tempfile, unittest
from pathlib import Path

PROJECT=Path(__file__).resolve().parents[1]
BASE=PROJECT/'dist/BidPrivacy-1.4.2' if os.environ.get('BID_TEST_DIST')=='1' else PROJECT
sys.path[:0]=[str(BASE/'app'),str(BASE/'vendor'),str(PROJECT/'tests')]
from main import Batch
from checklist import CATALOG,checklist,category
from identifiers import classify
from test_batch import document
from test_hidden import fixture

def states(row):
    return {c['id']:c['state'] for c in row['checks']}

class ScanList(unittest.TestCase):
    def setUp(self):
        root=tempfile.TemporaryDirectory(prefix='BP-catalog-',ignore_cleanup_errors=True)
        self.addCleanup(root.cleanup)
        self.root=Path(root.name)
        self.events=[]
        self.batch=Batch(None,send=lambda **msg:self.events.append(msg))

    def test_scan_fresh_read_and_report(self):
        p=self.root/'示例.pdf'
        p.write_bytes(document(author='Sample Writer'))
        before=p.read_bytes()
        self.batch.scan([p])
        row=self.batch.rows[0]
        self.assertEqual(len(row['checks']),8)
        self.assertEqual(states(row)['properties'],'found')
        self.assertEqual(states(row)['images'],'na')
        self.assertEqual(states(row)['embedded'],'na')
        self.assertEqual(self.events[-2]['phase'],'audit')
        self.assertEqual(self.events[-2]['checks'],row['checks'])
        self.assertIn('XMP',row['checks'][1]['brief'])
        self.batch.clean(self.root)
        done=self.batch.rows[0]
        self.assertEqual(states(done)['properties'],'removed',done)
        second=next(event for event in self.events if event.get('phase')=='rescan')
        self.assertTrue(all(c['state'] not in ('found','removed') for c in second['checks']))
        report=self.root/'报告.html'
        self.batch.report(report)
        html=report.read_text(encoding='utf8')
        self.assertTrue(all(c['name'] in html for c in CATALOG))
        self.assertIn('副本复检清单',html)
        self.assertNotIn('平台上传环境',html)
        self.assertNotIn('“不适用”表示',html)
        self.assertEqual(p.read_bytes(),before)

    def test_cannot_report_empty_on_unreadable_file(self):
        (self.root/'加密.pdf').write_bytes(document('encrypted'))
        (self.root/'失败.docx').write_bytes(b'invalid')
        self.batch.scan([self.root])
        for row in self.batch.rows:
            self.assertEqual(row['status'],'review')
            self.assertEqual(set(states(row).values()),{'limited'},row)
            self.assertNotIn('未检出',json.dumps(row['checks'],ensure_ascii=False))

    def test_read_only_identifiers(self):
        p=self.root/'示例.docx'
        values={'文件创建标识码':'a-01','CPU序列号':'c-02','主板号':'d-03','硬盘编号':'e-04'}
        extra='<meta>'+''.join(f'<entry name="{k}" value="{v}"/>' for k,v in values.items())+'</meta>'
        fixture(p,extra={'customXml/item1.xml':extra})
        self.batch.scan([p])
        row=self.batch.rows[0]
        self.assertTrue(set(values.values())<={i['value'] for i in row['items'] if i['action']=='review'},row)
        self.assertEqual(states(row)['devices'],'review')
        self.assertEqual(states(row)['structure'],'review')
        self.assertTrue(all(classify(k) for k in values))

    def test_excluded_formats_are_listed_in_ui_and_report(self):
        (self.root/'一个文件.pdf').write_bytes(document())
        (self.root/'SAMPLE.hnstf').write_bytes(b"unread")
        (self.root/'~$文件.docx').write_bytes(b"skip")
        self.batch.scan([self.root])
        self.assertEqual(self.batch.skipped,2)
        note=self.events[-1]['skipNote']
        self.assertIn('HNSTF 1 份',note)
        self.assertIn('临时文件 1 份',note)
        report=self.root/'report.html'
        self.batch.report(report)
        self.assertIn(note,report.read_text(encoding="utf-8"))

    def test_partial_is_never_shown_as_all_removed(self):
        p=self.root/'混合.docx'
        fixture(p,people=True)
        self.batch.scan([p])
        self.batch.clean(self.root)
        row=self.batch.rows[0]
        self.assertEqual(row['status'],'partial',row)
        self.assertEqual(states(row)['accounts'],'removed')
        self.assertEqual(states(row)['history'],'review')
        self.assertEqual(states(row)['devices'],'review')
        self.assertTrue(any('部分清理' in x for x in Path(row['dest']).parts))
        self.assertEqual(sum(c['removed'] for c in row['checks']),row['cleaned'])

    def test_format_groups_and_batch_cancel(self):
        for raw,expected in [('PDF 签名姓名','structure'),('工作簿绝对路径','network'),
                ('修订参与者','history'),('编辑权限账号','accounts'),('设备标识字段 · printerName','devices'),
                ('图片属性 · 作者','images'),('文档属性','properties'),('内嵌文件','embedded')]:
            self.assertEqual(category(dict(kind=raw,where='part')),expected)
        self.assertTrue(all(c['state']=='limited' for c in checklist(dict(status='cancelled'))))
        self.assertEqual(len({c['id'] for c in CATALOG}),8)

if __name__=='__main__': unittest.main()
