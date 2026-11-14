"""程序旁数据、数据库一致性迁移和更新保留；全部使用临时目录。"""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from bot import paths
from tools import portable


class PortableTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name).resolve()

    def source(self):
        source = self.root / 'old/E7Helper'
        source.mkdir(parents=True)
        database = sqlite3.connect(str(source / 'history.sqlite'))
        database.execute('PRAGMA journal_mode=WAL')
        database.execute('CREATE TABLE runs(id TEXT PRIMARY KEY, log_path TEXT, refreshes INTEGER)')
        database.execute("INSERT INTO runs VALUES ('one','logs/日期/第一局.log',69)")
        database.commit()
        (source / 'logs/日期').mkdir(parents=True)
        (source / 'logs/日期/第一局.log').write_text('完整的运行经过\n', encoding='utf-8')
        (source / 'diagnostics/empty').mkdir(parents=True)
        return source, database

    def build(self):
        build = self.root / 'builds/package'
        package = build / 'dist/E7BookmarkBot'
        package.mkdir(parents=True)
        (package / 'E7BookmarkBot.exe').write_bytes(b'new program')
        (package / 'selftest_ok.txt').write_text('ok v-test checked', encoding='utf-8')
        (package / 'library.dll').write_bytes(b'library')
        portable.write_json(build / 'manifest.json', dict(status='passed', app_version='v-test',
            git=dict(dirty=False, commit='test-commit'), tests=dict(success=True, tests=1),
            exe_sha256=portable.sha(package / 'E7BookmarkBot.exe')))
        release = self.root / 'release/E7BookmarkBot'
        (release / 'data/logs').mkdir(parents=True)
        (release / 'data/empty').mkdir()
        (release / 'E7BookmarkBot.exe').write_bytes(b'old program')
        (release / 'config.json').write_text('{"personal":true}', encoding='utf-8')
        (release / 'data/history.sqlite').write_bytes(b'unchanged database')
        (release / 'data/logs/run.log').write_text('原日志', encoding='utf-8')
        return build, package, release

    def test_data_root_uses_executable_or_source_location_instead_of_cwd(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(paths, 'FROZEN', True), \
             patch.object(paths.sys, 'executable', str(self.root / 'portable/E7BookmarkBot.exe')):
            self.assertEqual(paths.data_root(), self.root / 'portable/data')
        with patch.dict(os.environ, {}, clear=True), patch.object(paths, 'FROZEN', False), \
             patch.object(paths, '__file__', str(self.root / 'source/bot/paths.py')):
            self.assertEqual(paths.data_root(), self.root / 'source/data')

    def test_environment_override_remains_isolated(self):
        with patch.dict(os.environ, {'E7_HELPER_DATA_DIR':str(self.root / 'test-only')}, clear=True):
            self.assertEqual(paths.data_root(), self.root / 'test-only')
            self.assertFalse(paths.data_root().exists())

    def test_install_entry_parses_with_windows_powershell_default_encoding(self):
        script = Path(__file__).resolve().parents[1] / 'tools/install.ps1'
        command = r'''$tokens=$null; $errors=$null;
[System.Management.Automation.Language.Parser]::ParseInput(
    [System.IO.File]::ReadAllText($env:E7_INSTALL_SCRIPT, [System.Text.Encoding]::Default),
    [ref]$tokens, [ref]$errors) | Out-Null;
if($errors.Count){$errors | Out-String | Write-Output; exit 1}'''
        result = subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-Command', command],
            env=dict(os.environ, E7_INSTALL_SCRIPT=str(script)), capture_output=True,
            creationflags=subprocess.CREATE_NO_WINDOW, timeout=15)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_migration_includes_committed_wal_and_preserves_relative_log_paths(self):
        source, database = self.source()
        self.addCleanup(database.close)
        self.assertTrue((source / 'history.sqlite-wal').exists())
        target = self.root / 'release/E7BookmarkBot/data'
        receipt = portable.migrate(source, target, self.root)
        self.assertEqual(receipt['database']['rows'], {'runs':1})
        with closing(sqlite3.connect(str(target / 'history.sqlite'))) as copied:
            self.assertEqual(copied.execute('SELECT * FROM runs').fetchone(),
                ('one', 'logs/日期/第一局.log', 69))
            self.assertEqual(copied.execute('PRAGMA quick_check').fetchone()[0], 'ok')
        self.assertEqual((target / 'logs/日期/第一局.log').read_text(encoding='utf-8'), '完整的运行经过\n')
        self.assertTrue((target / 'diagnostics/empty').is_dir())
        self.assertTrue(source.exists())

    def test_successful_migration_archives_original_after_verification(self):
        source, database = self.source()
        database.close()
        sidecars = {'history.sqlite-wal', 'history.sqlite-shm', 'history.sqlite-journal'}
        original = portable.tree(source, sidecars)
        target = self.root / 'release/E7BookmarkBot/data'
        receipt = portable.migrate(source, target, self.root, archive=True)
        self.assertEqual(receipt['status'], 'migrated')
        self.assertFalse(source.exists())
        self.assertEqual(portable.tree(Path(receipt['backup']), sidecars), original)
        self.assertTrue((target / 'history.sqlite').is_file())

    def test_existing_destination_is_never_overwritten(self):
        source, database = self.source()
        database.close()
        target = self.root / 'data'
        target.mkdir()
        (target / 'history.sqlite').write_bytes(b'keep existing')
        with self.assertRaises(FileExistsError):
            portable.migrate(source, target, self.root, archive=True)
        self.assertEqual((target / 'history.sqlite').read_bytes(), b'keep existing')
        self.assertTrue(source.exists())

    def test_migration_rechecks_idle_state_before_promoting_data(self):
        source, database = self.source()
        database.close()
        target = self.root / 'data'
        def busy():
            raise RuntimeError('assistant started')
        with self.assertRaisesRegex(RuntimeError, 'assistant started'):
            portable.migrate(source, target, self.root, archive=True, before_commit=busy)
        self.assertTrue(source.exists())
        self.assertFalse(target.exists())

    def test_corrupt_database_does_not_promote_or_archive(self):
        source, database = self.source()
        database.close()
        (source / 'history.sqlite').write_bytes(b'corrupt')
        target = self.root / 'data'
        with self.assertRaises(sqlite3.DatabaseError):
            portable.migrate(source, target, self.root, archive=True)
        self.assertFalse(target.exists())
        self.assertTrue(source.exists())

    def test_install_preserves_all_data_configuration_and_empty_directories(self):
        build, package, release = self.build()
        expected = portable.tree(release / 'data')
        receipt = portable.install(build, self.root)
        self.assertEqual(portable.tree(release / 'data'), expected)
        self.assertEqual((release / 'config.json').read_text(encoding='utf-8'), '{"personal":true}')
        self.assertEqual((release / 'E7BookmarkBot.exe').read_bytes(), b'new program')
        self.assertEqual((Path(receipt['backup']) / 'E7BookmarkBot.exe').read_bytes(), b'old program')
        self.assertFalse((Path(receipt['backup']) / 'data').exists())

    def test_failed_promotion_restores_old_program_and_data(self):
        build, package, release = self.build()
        expected = portable.tree(release)
        stage = build / 'install-stage/E7BookmarkBot'
        rename = Path.rename
        def fail_stage(path, target):
            if path == stage:
                raise OSError('rename blocked')
            return rename(path, target)
        with patch.object(Path, 'rename', fail_stage):
            with self.assertRaisesRegex(OSError, 'rename blocked'):
                portable.install(build, self.root)
        self.assertEqual(portable.tree(release), expected)

    def test_changed_executable_is_rejected_before_replacing_release(self):
        build, package, release = self.build()
        expected = portable.tree(release)
        (package / 'E7BookmarkBot.exe').write_bytes(b'tampered')
        with self.assertRaises(ValueError):
            portable.install(build, self.root)
        self.assertEqual(portable.tree(release), expected)

    def test_install_rechecks_idle_state_before_moving_release(self):
        build, package, release = self.build()
        expected = portable.tree(release)
        def busy():
            raise RuntimeError('assistant started')
        with self.assertRaisesRegex(RuntimeError, 'assistant started'):
            portable.install(build, self.root, before_commit=busy)
        self.assertEqual(portable.tree(release), expected)

    def test_package_cannot_include_runtime_data(self):
        build, package, release = self.build()
        (package / 'data').mkdir()
        with self.assertRaises(ValueError):
            portable.install(build, self.root)

    def test_changes_during_staging_are_preserved_and_install_stops(self):
        build, package, release = self.build()
        copytree = portable.shutil.copytree
        def changed(*args, **kwargs):
            result = copytree(*args, **kwargs)
            (release / 'data/logs/run.log').write_text('刚追加的新日志', encoding='utf-8')
            return result
        with patch.object(portable.shutil, 'copytree', side_effect=changed):
            with self.assertRaisesRegex(RuntimeError, '准备过程中变化'):
                portable.install(build, self.root)
        self.assertEqual((release / 'data/logs/run.log').read_text(encoding='utf-8'), '刚追加的新日志')
        self.assertEqual((release / 'E7BookmarkBot.exe').read_bytes(), b'old program')


if __name__ == '__main__':
    unittest.main()
