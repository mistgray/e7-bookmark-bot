"""第三方分发缺项会阻止构建交付；全程使用独立假文件，不联网。"""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from tools import distribution


class DistributionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source, self.bundle, self.cache = (self.root / name for name in ('source', 'bundle', 'cache'))
        notices = self.source / 'third_party'
        (notices / 'licenses').mkdir(parents=True)
        for name in ('README.md', 'SOURCES.md', 'licenses/example.txt'):
            (notices / name).write_text('test notice', encoding='utf-8')
        qt = self.bundle / '_internal/PySide6'
        qt.mkdir(parents=True)
        for name in ('Qt6Core.dll', 'Qt6Gui.dll', 'Qt6Widgets.dll'):
            (qt / name).write_bytes(b'test library')
        self.cache.mkdir()
        self.archive = self.cache / 'example-source.tar.xz'
        self.archive.write_bytes(b'test source archive')
        self.data = dict(versions={}, licenses={'licenses/example.txt':distribution.sha(notices/'licenses/example.txt')},
            source_archives=[dict(name=self.archive.name, sha256=distribution.sha(self.archive), url='https://example.invalid/source')])
        self.save_catalog()

    def save_catalog(self):
        (self.source/'third_party/manifest.json').write_text(json.dumps(self.data), encoding='utf-8')

    def prepare(self):
        return distribution.prepare(self.source, self.bundle, self.cache, self.root)

    def test_valid_package_retains_notices_and_all_corresponding_source_without_network(self):
        with patch.object(distribution.urllib.request, 'urlopen', side_effect=AssertionError('network access')):
            result = self.prepare()
        self.assertEqual(result['license_files'], 1)
        self.assertEqual((self.bundle/'third_party/licenses/example.txt').read_text(), 'test notice')
        with zipfile.ZipFile(self.root/result['source_package']) as archive:
            self.assertEqual(archive.read(self.archive.name), self.archive.read_bytes())
            self.assertIn('README.md', archive.namelist())
            self.assertEqual(json.loads(archive.read('source-manifest.json')), self.data['source_archives'])
        self.assertEqual(result['source_sha256'], distribution.sha(self.root/result['source_package']))

    def test_missing_or_modified_notice_stops_before_copying_or_creating_deliverables(self):
        notice = self.source/'third_party/licenses/example.txt'
        notice.write_text('different', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, '许可文本哈希不符'):
            self.prepare()
        notice.unlink()
        with self.assertRaisesRegex(ValueError, '缺少第三方资料'):
            self.prepare()
        self.assertFalse((self.bundle/'third_party').exists())
        self.assertFalse((self.root/distribution.SOURCE_PACK).exists())

    def test_unreviewed_libraries_and_excluded_plugins_prevent_delivery(self):
        qt = self.bundle/'_internal/PySide6'
        for name in ('Qt6VirtualKeyboard.dll', 'Qt6Charts.dll', 'qtvirtualkeyboardplugin.dll', 'qpdf.dll'):
            with self.subTest(name=name):
                path = qt/name
                path.write_bytes(b'test')
                with self.assertRaisesRegex(ValueError, '未核对的 Qt 组件'):
                    self.prepare()
                path.unlink()
        self.assertFalse((self.bundle/'third_party').exists())

    def test_dependency_version_change_requires_updated_notices(self):
        self.data['versions'] = {'CPython':'0.0.0'}
        self.save_catalog()
        with self.assertRaisesRegex(ValueError, '依赖版本变化'):
            self.prepare()

    def test_missing_or_damaged_source_archive_is_not_substituted_by_an_upstream_link(self):
        self.archive.write_bytes(b'wrong source')
        with self.assertRaisesRegex(ValueError, '对应源码哈希不符'):
            self.prepare()
        self.archive.unlink()
        with self.assertRaisesRegex(ValueError, '缺少第三方资料'):
            self.prepare()
        self.assertFalse((self.bundle/'third_party').exists())


if __name__ == '__main__':
    unittest.main()
