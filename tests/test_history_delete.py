"""单局删除、关联文件范围与失败保留；全部使用临时数据库和文件。"""
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest

from bot.records import DataStore


class HistoryDeleteTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = DataStore(self.root)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def record(self, mode='real', status='completed'):
        session = self.store.start_run(mode, 100, 'test')
        stats = {'refreshes': 100, 'found': {'mul_誓约书签': 1}, 'spent_gold': 184000}
        session.snapshot(stats, purchase='mul_誓约书签')
        if status != 'running':
            session.finish(stats, status)
        performance = session.log_path.with_suffix('.performance.json')
        performance.write_text('{}', encoding='utf-8')
        incident = session.diagnostic_dir / 'first'
        incident.mkdir(parents=True)
        (incident / 'context.json').write_text('{}', encoding='utf-8')
        (incident / 'current.png').write_bytes(b'test frame')
        return session

    def events(self, session):
        return self.store.connection.execute('SELECT count(*) FROM purchases WHERE run_id=?',
                                             (session.id,)).fetchone()[0]

    def test_deletes_one_run_and_its_artifacts_without_touching_other_runs_or_application_log(self):
        first, other = self.record(), self.record()
        self.store.log('application log retained')
        self.assertTrue(self.store.delete_history(first.id))
        self.assertIsNone(self.store.history_record(first.id))
        self.assertEqual(self.events(first), 0)
        self.assertFalse(first.log_path.exists())
        self.assertFalse(first.log_path.with_suffix('.performance.json').exists())
        self.assertFalse(first.diagnostic_dir.exists())
        self.assertIsNotNone(self.store.history_record(other.id))
        self.assertEqual(self.events(other), 1)
        self.assertTrue(other.log_path.exists())
        self.assertTrue(other.diagnostic_dir.is_dir())
        self.assertTrue(self.store.app_log.exists())
        self.assertTrue((self.root / 'history.sqlite').exists())
        self.assertEqual(self.store.history_overview()['summary']['refreshes'], 100)

    def test_simulated_and_interrupted_runs_can_be_deleted(self):
        for mode, status in (('simulation', 'completed'), ('real', 'interrupted')):
            with self.subTest(mode=mode, status=status):
                session = self.record(mode, status)
                self.assertTrue(self.store.delete_history(session.id))
                self.assertIsNone(self.store.history_record(session.id))

    def test_running_run_and_all_its_files_are_preserved(self):
        session = self.record(status='running')
        with self.assertRaisesRegex(ValueError, '运行中'):
            self.store.delete_history(session.id)
        self.assertTrue(session.log_path.exists())
        self.assertTrue(session.diagnostic_dir.exists())
        self.assertEqual(self.events(session), 1)
        self.assertEqual(self.store.history_record(session.id)['status'], 'running')

    def test_missing_files_and_repeated_deletion_are_safe(self):
        session = self.record()
        self.store.cleanup()
        self.assertFalse(session.log_path.exists())
        self.assertTrue(self.store.delete_history(session.id))
        self.assertFalse(self.store.delete_history(session.id))
        self.assertFalse(self.store.delete_history('not-a-record'))

    def test_file_failure_keeps_database_rows_and_can_retry_after_partial_cleanup(self):
        session = self.record()
        def remove(path):
            if path.suffix == '.json':
                raise PermissionError('file is open')
            path.unlink()
        with self.assertRaises(PermissionError):
            self.store.delete_history(session.id, remove=remove)
        self.assertFalse(session.log_path.exists())
        self.assertTrue(session.log_path.with_suffix('.performance.json').exists())
        self.assertIsNotNone(self.store.history_record(session.id))
        self.assertEqual(self.events(session), 1)
        self.assertTrue(self.store.delete_history(session.id))
        self.assertIsNone(self.store.history_record(session.id))

    def test_database_failure_rolls_back_purchase_rows_and_record_together(self):
        session = self.record()
        self.store.connection.execute("CREATE TRIGGER deny_run_delete BEFORE DELETE ON runs "
                                      "BEGIN SELECT RAISE(ABORT, 'blocked'); END")
        self.store.connection.commit()
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.delete_history(session.id)
        self.assertIsNotNone(self.store.history_record(session.id))
        self.assertEqual(self.events(session), 1)
        self.store.connection.execute('DROP TRIGGER deny_run_delete')
        self.store.connection.commit()
        self.assertTrue(self.store.delete_history(session.id))

    def test_invalid_or_other_run_log_paths_are_rejected_before_any_file_is_removed(self):
        other = self.record()
        for path in (str(self.root.parent / 'outside.log'), '../outside.log',
                     str(other.log_path.relative_to(self.root))):
            with self.subTest(path=path):
                session = self.record()
                with self.store.connection:
                    self.store.connection.execute('UPDATE runs SET log_path=? WHERE id=?', (path, session.id))
                with self.assertRaises(ValueError):
                    self.store.delete_history(session.id)
                self.assertTrue(session.log_path.exists())
                self.assertTrue(session.diagnostic_dir.exists())
                self.assertIsNotNone(self.store.history_record(session.id))
        self.assertTrue(other.log_path.exists())

    def test_directory_link_is_rejected_before_deleting_real_logs(self):
        session = self.record()
        outside = self.root / 'other-data'
        outside.mkdir()
        marker = outside / 'keep.txt'
        marker.write_text('keep', encoding='utf-8')
        link = session.diagnostic_dir / 'linked'
        try:
            os.symlink(str(outside), str(link), target_is_directory=True)
        except (OSError, NotImplementedError):
            # Windows 创建符号链接可能要求权限；普通目录联接也应被拒绝。
            if os.name != 'nt':
                self.skipTest('Creating directory links is not available')
            result = subprocess.run([os.environ.get('COMSPEC', r'C:\Windows\System32\cmd.exe'),
                                     '/d', '/c', 'mklink', '/J', str(link), str(outside)],
                                    capture_output=True, timeout=5)
            if result.returncode:
                self.skipTest('Creating directory links is not available')
        with self.assertRaisesRegex(ValueError, '链接'):
            self.store.delete_history(session.id)
        self.assertTrue(session.log_path.exists())
        self.assertTrue(marker.exists())


if __name__ == '__main__':
    unittest.main()
