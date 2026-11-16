"""命令行购买偏好和确认提示；不连接设备。"""
import contextlib
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from console import launcher, run_bot
from bot.records import DataStore


class FriendshipConsoleTests(unittest.TestCase):
    def test_command_line_needs_an_explicit_purchase_choice_and_ignores_legacy_preferences(self):
        for saved, flag, expected in ((False, [], False), (True, [], False),
                                      (False, ['--buy-friend'], True), (True, ['--no-buy-friend'], False)):
            with self.subTest(saved=saved, flag=flag), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                config = root / 'config.json'
                config.write_text(json.dumps({'buy_friend': saved}), encoding='utf-8')
                before = config.read_bytes()
                store = DataStore(root / 'data')
                bot = SimpleNamespace(run=Mock(), end_status='completed', end_reason='',
                                      stats=SimpleNamespace(as_dict=lambda: {}))
                device = SimpleNamespace(is_running=lambda: True, connect=lambda: True,
                                         serial='fake-device', close=Mock())
                try:
                    with patch.object(run_bot, 'ROOT', root), \
                         patch.object(run_bot, 'open_store', return_value=store), \
                         patch.object(run_bot, 'Device', return_value=device), \
                         patch.object(run_bot, 'BookmarkBot', return_value=bot) as created, \
                         patch('sys.argv', ['run_bot.py', '--max-refresh', '1'] + flag), \
                         contextlib.redirect_stdout(io.StringIO()):
                        self.assertEqual(run_bot.main(), 0)
                    self.assertEqual(created.call_args.kwargs['cfg']['buy_friend'], expected)
                    self.assertEqual(config.read_bytes(), before)
                    bot.run.assert_called_once()
                finally:
                    store.close()

    def test_menu_confirmation_passes_an_explicit_purchase_choice(self):
        for enabled in (False, True):
            output = io.StringIO()
            with self.subTest(enabled=enabled), patch('builtins.input', return_value='y'), \
                 patch.object(launcher, 'run_bot') as started, contextlib.redirect_stdout(output):
                launcher.confirm_and_run(5, buy_friend=enabled)
                args = started.call_args.args[0]
                self.assertIn('--buy-friend' if enabled else '--no-buy-friend', args)
                self.assertEqual('18,000' in output.getvalue(), enabled)

    def test_menu_cancel_does_not_start_purchasing(self):
        with patch('builtins.input', return_value='n'), patch.object(launcher, 'run_bot') as started, \
             contextlib.redirect_stdout(io.StringIO()):
            launcher.confirm_and_run(5, buy_friend=True)
        started.assert_not_called()

    def test_menu_friend_warning_rejects_empty_answer(self):
        with patch('builtins.input', side_effect=['y', '']), patch.object(launcher, 'run_bot') as started, \
             contextlib.redirect_stdout(io.StringIO()):
            launcher.confirm_and_run(5, buy_friend=True)
        started.assert_not_called()


if __name__ == '__main__':
    unittest.main()
