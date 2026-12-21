"""Backup/restore, fault injection and isolation using synthetic files only."""
from hashlib import sha256
from html import escape
from pathlib import Path
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

PROJECT = Path(__file__).resolve().parents[1]
BASE = PROJECT / "dist/BidPrivacy-1.4.2" if os.environ.get("BID_TEST_DIST") == "1" else PROJECT
sys.path[:0] = [str(BASE / "app"), str(BASE / "vendor"), str(PROJECT / "tests")]
import main
from test_batch import document
import pikepdf


class OriginalBackups(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="BP-backup-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.cancel = self.root / "cancel"
        self.events = []
        self.batch = main.Batch(self.cancel, lambda **event: self.events.append(event))

    def sample(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def prepare(self, *paths, ready=False):
        """Inject the result of a known-good scan to isolate coordinator faults."""
        def initial(work, src, expected, signal, notify):
            data = src.read_bytes()
            return dict(sha=sha256(data).hexdigest(), size=len(data), canClean=ready,
                        status='ready' if ready else 'unchanged', errors=[], items=[], cleaned=0)
        with patch('main.run_worker', side_effect=initial):
            self.batch.scan(paths)
        self.assertEqual(self.events[-1]['backup'], '')
        self.assertIsNone(self.batch.backup)

    def test_real_clean_restore_and_report(self):
        data = document(author='Backup Fixture')
        src = self.sample('样本/子目录/报价 & 说明.pdf', data)
        self.batch.scan([self.root / '样本'])
        self.assertIsNone(self.batch.backup)
        self.batch.clean()
        row, = self.batch.rows
        self.assertEqual(row['status'], 'cleaned', row)
        self.assertEqual(row['backupSha'], sha256(data).hexdigest())
        self.assertEqual(row['sha'], row['backupSha'])
        root = Path(self.events[-1]['backup'])
        self.assertTrue(root.name.startswith(main.BACKUP_PREFIX))
        self.assertEqual(root.parent, self.batch.output.parent)
        self.assertNotEqual(root, self.batch.output)
        self.assertTrue((root / main.MARKER).exists())
        backup = Path(row['backup'])
        self.assertEqual(backup, root / '子目录' / src.name)
        self.assertEqual(backup.read_bytes(), data)
        self.assertFalse(backup.samefile(src))
        self.assertEqual(src.read_bytes(), data)
        self.assertNotEqual(Path(row['dest']).read_bytes(), data)
        self.assertEqual(main.enumerate_files([self.root])[0], [(src, src.relative_to(self.root))])
        for directory in [root, backup.parent]:
            with self.assertRaises(ValueError):
                main.enumerate_files([directory])
        with self.assertRaises(ValueError):
            self.batch.report(root / 'report.html')
        report = self.root / 'report.html'
        self.batch.report(report)
        html = report.read_text(encoding='utf-8')
        self.assertIn(escape(str(backup)), html)
        self.assertIn('备份 SHA-256　' + row['sha'], html)
        # Overwriting a fixture must not overwrite its independently stored backup.
        src.write_bytes(b'simulate lost original')
        restored = self.sample('恢复/报价.pdf', backup.read_bytes())
        self.assertEqual(restored.read_bytes(), data)
        with pikepdf.open(restored) as doc:
            self.assertEqual(str(doc.docinfo.Author), 'Backup Fixture')

    def test_same_name_different_origins_and_separate_batches(self):
        paths = [self.sample(d + '/报价.pdf', d.encode()) for d in ['first', 'second', 'third']]
        self.prepare(*paths)
        self.batch.clean(self.root)
        saved = [Path(row['backup']) for row in self.batch.rows]
        self.assertEqual(len(set(saved)), len(paths))
        self.assertEqual(len(set(r['dest'] for r in self.batch.rows)), len(paths))
        first = self.batch.backup
        self.prepare(*paths)
        self.batch.clean(self.root)
        self.assertNotEqual(first, self.batch.backup)
        for src, backup, row in zip(paths, saved, self.batch.rows):
            self.assertEqual(backup.read_bytes(), src.read_bytes())
            self.assertEqual(Path(row['backup']).read_bytes(), src.read_bytes())

    def test_backup_is_final_before_worker_and_survives_failure(self):
        src = self.sample('测试.pdf', b'original')
        self.prepare(src, ready=True)
        seen = []
        def fail(*args):
            seen.append((self.batch.backup / src.name).read_bytes())
            raise RuntimeError('模拟复检组件故障')
        with patch('main.run_worker', side_effect=fail):
            self.batch.clean(self.root)
        self.assertEqual(seen, [src.read_bytes()])
        row, = self.batch.rows
        self.assertEqual(row['status'], 'failed')
        self.assertNotIn('dest', row)
        self.assertEqual(Path(row['backup']).read_bytes(), src.read_bytes())

    def test_pending_corruption_blocks_only_one_file(self):
        bad = self.sample('bad.pdf', b'bad')
        good = self.sample('good.pdf', b'good')
        self.prepare(bad, good)
        original_digest = main.file_digest
        def corrupt(path, *args):
            if path.suffix == '.tmp' and path.parent == self.batch.backup and path.read_bytes() == b'bad':
                path.write_bytes(b'xxx')
            return original_digest(path, *args)
        with patch('main.file_digest', side_effect=corrupt):
            self.batch.clean(self.root)
        first, second = self.batch.rows
        self.assertEqual(first['status'], 'failed')
        self.assertNotIn('backup', first)
        self.assertNotIn('dest', first)
        self.assertIn('备份失败', first['errors'][0])
        self.assertIn('SHA-256', first['errors'][0])
        self.assertEqual(bad.read_bytes(), b'bad')
        self.assertEqual(Path(second['backup']).read_bytes(), good.read_bytes())
        self.assertEqual(Path(second['dest']).read_bytes(), good.read_bytes())
        self.assertFalse(list(self.root.rglob('*.tmp')))

    def test_missing_or_changed_source(self):
        one, two, three = [self.sample(n + '.pdf', b'same') for n in ['one', 'two', 'three']]
        self.prepare(one, two, three, ready=True)
        one.write_bytes(b'diff')
        two.rename(self.root / 'renamed.pdf')
        self.batch.rows[2].pop('sha')
        with patch('main.run_worker') as worker:
            self.batch.clean(self.root)
        worker.assert_not_called()
        self.assertEqual(self.events[-1]['backup'], '')
        for row in self.batch.rows:
            self.assertEqual(row['status'], 'failed')
            self.assertIn('备份失败', row['errors'][0])
            self.assertNotIn('dest', row)
            self.assertNotIn('backup', row)
        self.assertFalse(list(self.root.rglob('*.tmp')))

    def test_disk_full_during_backup(self):
        src = self.sample('报价.pdf', b'original')
        self.prepare(src, ready=True)
        with patch('main.os.fsync', side_effect=OSError('模拟磁盘满')), patch('main.run_worker') as worker:
            self.batch.clean(self.root)
        worker.assert_not_called()
        row, = self.batch.rows
        self.assertIn('备份失败', row['errors'][0])
        self.assertNotIn('backup', row)
        self.assertNotIn('dest', row)
        self.assertFalse(list(self.root.rglob('*.tmp')))
        self.assertEqual(src.read_bytes(), b'original')

    def test_cancelled_after_verified_backup(self):
        first = self.sample('first.pdf', b'original')
        second = self.sample('second.pdf', b'other')
        self.prepare(first, second, ready=True)
        def stop(**event):
            self.events.append(event)
            if event.get('title') == '正在清理并复检':
                self.cancel.touch()
        self.batch.send = stop
        with patch('main.run_worker') as worker:
            self.batch.clean(self.root)
        worker.assert_not_called()
        self.assertTrue(self.events[-1]['cancelled'])
        one, two = self.batch.rows
        self.assertEqual(Path(one['backup']).read_bytes(), first.read_bytes())
        self.assertNotIn('backup', two)
        self.assertFalse(list(self.batch.output.rglob('*.pdf')))
        self.assertFalse(list(self.root.rglob('*.tmp')))

    def test_backup_tampering_during_processing_blocks_publication(self):
        src = self.sample('test.pdf', b'original')
        self.prepare(src)
        def tamper(**event):
            if event.get('title') == '正在分类保存原件':
                (self.batch.backup / src.name).write_bytes(b'changed!')
        self.batch.send = tamper
        self.batch.clean(self.root)
        row, = self.batch.rows
        self.assertIn('备份复核失败', row['errors'][0])
        self.assertNotIn('backup', row)
        self.assertFalse(list(self.batch.output.rglob('*.pdf')))
        self.assertFalse(list(self.root.rglob('*.tmp')))
        self.assertEqual(src.read_bytes(), b'original')

    def test_cannot_escape_or_overwrite(self):
        src = self.sample('test.docx', b'original')
        self.prepare(src)
        row, = self.batch.rows
        root = main.make_output(self.root)
        for path in [Path('../escape/bad.docx'), self.root / 'outside.docx', Path('x:bad.docx')]:
            with self.assertRaises(ValueError):
                main.backup_original(src, path, row, root, None)
        self.assertFalse((self.root / 'escape').exists())
        self.assertFalse((self.root / 'outside.docx').exists())
        target = root / src.name
        target.write_bytes(b'preserve existing')
        other = main.backup_original(src, Path(src.name), row, root, None)
        self.assertNotEqual(Path(other), target)
        self.assertEqual(target.read_bytes(), b'preserve existing')
        self.assertEqual(Path(other).read_bytes(), src.read_bytes())


if __name__ == '__main__':
    unittest.main()
