"""命令行旧参数兼容、帮助与连接失败提示；不连接模拟器。"""
import contextlib
import io
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from bot.mumu import MuMuError

from bot.records import DataStore
from console import launcher, run_bot


class ConsoleTests(unittest.TestCase):
    def test_invalid_device_configuration_does_not_open_history(self):
        output = io.StringIO()
        with patch("sys.argv", ["run_bot.py"]), contextlib.redirect_stdout(output), \
             patch.object(run_bot, "open_store") as opened, \
             patch.object(run_bot, "Device", side_effect=MuMuError(
                 "请在助手的设置中选择刷取设备。", "请选择 MuMu 设备")):
            self.assertEqual(run_bot.main(), 2)
        opened.assert_not_called()
        self.assertIn("在助手的设置中选择", output.getvalue())

    def test_legacy_rest_argument_is_explicitly_ignored_without_changing_core_settings(self):
        for args in ([], ['--rest-every', '20']):
            with self.subTest(args=args), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                store = DataStore(root / 'data')
                bot = SimpleNamespace(run=Mock(), end_status='completed', end_reason='',
                                      stats=SimpleNamespace(as_dict=lambda: {'refreshes': 1}))
                device = SimpleNamespace(is_running=lambda: True, connect=lambda: True,
                                         serial='fake-device', close=Mock())
                output = io.StringIO()
                try:
                    with patch.object(run_bot, 'ROOT', root), \
                         patch.object(run_bot, 'open_store', return_value=store), \
                         patch.object(run_bot, 'Device', return_value=device), \
                         patch.object(run_bot, 'BookmarkBot', return_value=bot) as created, \
                         patch('sys.argv', ['run_bot.py', '--max-refresh', '1'] + args), \
                         contextlib.redirect_stdout(output):
                        self.assertEqual(run_bot.main(), 0)
                    settings = created.call_args.kwargs['cfg']
                    self.assertNotIn('rest_every', settings)
                    self.assertEqual(settings['max_refresh'], 1)
                    self.assertTrue(settings['fast_mode'])
                    self.assertEqual('已停用' in output.getvalue(), bool(args))
                    bot.run.assert_called_once()
                finally:
                    store.close()

    def test_help_hides_legacy_option_without_opening_device_or_history(self):
        output = io.StringIO()
        with patch('sys.argv', ['run_bot.py', '--help']), \
             patch.object(run_bot, 'Device') as device, \
             patch.object(run_bot, 'open_store') as opened, \
             contextlib.redirect_stdout(output), self.assertRaises(SystemExit) as result:
            run_bot.main()
        self.assertEqual(result.exception.code, 0)
        self.assertIn('--max-refresh', output.getvalue())
        self.assertNotIn('--rest-every', output.getvalue())
        device.assert_not_called()
        opened.assert_not_called()

    def test_connection_failure_gives_actions_without_requiring_root(self):
        device = SimpleNamespace(index=1, is_running=lambda: True,
                                 connect=Mock(return_value=False))
        logs = []
        with patch('bot.device.Device', return_value=device), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(launcher._precheck(logs.append), (False, None))
        message = logs[-1]
        self.assertIn('ADB 连接失败', message)
        self.assertIn('重试', message)
        self.assertNotIn('ROOT', message)
