"""快速刷取恢复资格、连续失败、停止及完整循环；不连接真实设备。"""
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from bot.bot import BookmarkBot, BotStopped, ScanIncomplete
from bot.fast_shop import FastShop, FastFlowError

ROOT = Path(__file__).resolve().parents[1]


class FastResumeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dev = SimpleNamespace(stop_event=threading.Event(), fast_capture_active=True,
            start_fast_capture=Mock(return_value=True), close=Mock())
        self.bot = BookmarkBot(self.dev, ROOT / 'point_2026.lua',
            cfg={'save_dir': self.temp.name, 'max_refresh': 0, 'result_timeout': .8}, log=Mock())
        with Image.open(ROOT / 'tests/fixtures/fast_shop_top.png') as im:
            self.shop = im.convert('RGB')
        self.bot.v.set_frame(self.shop)
        self.bot.shop_ready = Mock(return_value=True)
        self.bot._persist_stats = Mock()
        self.fast = FastShop(self.bot)
        self.bot._fast = self.fast
        self.clock = 0.
        def pause(seconds):
            self.bot._check_stop()
            self.clock += seconds
        self.bot._pause = Mock(side_effect=pause)
        timer = patch('bot.bot.time.monotonic', side_effect=lambda: self.clock)
        timer.start()
        self.addCleanup(timer.stop)

    def test_temporary_flow_failure_can_reconnect_only_after_result_is_confirmed(self):
        self.fast.pending = {'paid': True, 'before': 13050}
        self.fast.reader.read = Mock(return_value=None)
        self.bot._disable_fast_mode(FastFlowError('game restarting'))
        self.assertTrue(self.bot._fast_resume_pending)
        self.assertIs(self.bot._pending_refresh, self.fast)
        self.bot.v.set_frame(self.shop)
        self.bot._start_fast_mode = Mock()
        self.bot._resume_fast_mode()
        self.bot._start_fast_mode.assert_not_called()
        self.fast.reader.read.return_value = 13047
        self.assertTrue(self.bot._confirm_recovered_refresh())
        self.bot._resume_fast_mode()
        self.bot._start_fast_mode.assert_called_once_with(recovering=True)
        self.assertEqual(self.bot.stats.refreshes, 1)

    def test_flow_failure_with_adb_capture_can_reopen_fast_after_recovery(self):
        self.dev.fast_capture_active = False
        self.bot._disable_fast_mode(FastFlowError('native unavailable'))
        self.assertFalse(self.bot._fast_blocked)
        self.bot.v.set_frame(self.shop)
        self.bot._start_fast_mode = Mock()
        self.bot._resume_fast_mode()
        self.bot._start_fast_mode.assert_called_once_with(recovering=True)

    def test_native_read_interrupted_while_game_is_away_can_reconnect_after_recovery(self):
        self.dev.fast_capture_active = False
        self.bot.shop_ready.return_value = False
        self.bot._disable_fast_mode(FastFlowError('game display interrupted'))
        self.assertTrue(self.bot._fast_resume_pending)
        self.assertFalse(self.bot._fast_blocked)

    def test_unexpected_error_does_not_reopen(self):
        self.bot._disable_fast_mode(ValueError('invalid assets'))
        self.assertTrue(self.bot._fast_blocked)
        self.assertFalse(self.bot._fast_resume_pending)

    def test_shared_scan_incomplete_can_reopen_fast_after_fresh_shop_check(self):
        self.bot._disable_fast_mode(ScanIncomplete('shop not ready after last row'))
        self.assertFalse(self.bot._fast_blocked)
        self.assertTrue(self.bot._fast_resume_pending)
        self.assertIsNone(self.bot.v.img)
        self.dev.screenshot = Mock(return_value=self.shop)
        self.assertTrue(self.bot.snap())
        self.bot._resume_fast_mode()
        self.assertIsNotNone(self.bot._fast)
        self.dev.start_fast_capture.assert_called_once_with(retry=True)

    def test_stopping_before_reopening_sends_no_capture_request(self):
        self.bot._fast_resume_pending = True
        self.dev.stop_event.set()
        with self.assertRaises(BotStopped):
            self.bot._resume_fast_mode()
        self.dev.start_fast_capture.assert_not_called()

    def test_reopening_rechecks_new_native_frame_and_wallet(self):
        self.dev.screenshot = Mock(return_value=self.shop)
        self.bot._fast = None
        self.bot._fast_resume_pending = True
        self.bot._resume_fast_mode()
        self.dev.start_fast_capture.assert_called_once_with(retry=True)
        self.assertIsNotNone(self.bot._fast)
        self.assertEqual(self.bot._fast.balance, 13047)
        self.assertEqual(self.bot._fast_resumed_at, 0)

    def test_failed_reinitialization_stays_in_ordinary_mode(self):
        self.dev.start_fast_capture.return_value = False
        self.dev.screenshot = Mock(return_value=None)
        self.bot._fast = None
        self.bot._fast_resume_pending = True
        self.bot._resume_fast_mode()
        self.assertIsNone(self.bot._fast)
        self.assertTrue(self.bot._fast_blocked)
        self.dev.close.assert_called_once()

    def test_wrong_page_or_unreadable_wallet_does_not_enable_fast_mode(self):
        for clear in (False, True):
            with self.subTest(clear=clear):
                self.dev.screenshot = Mock(return_value=Image.new('RGB', (1280, 720)))
                self.bot.shop_ready.return_value = clear
                self.bot._fast = None
                self.bot._fast_blocked = False
                self.assertFalse(self.bot._start_fast_mode(recovering=True))
                self.assertIsNone(self.bot._fast)
                self.assertTrue(self.bot._fast_blocked)

    def prepare_run(self, fasts):
        self.bot._fast = None
        self.bot.in_shop = Mock(return_value=True)
        def ready():
            self.bot.v.set_frame(self.shop)
            return True
        self.bot.ensure_ready = Mock(side_effect=ready)
        self.bot.scan_and_buy = Mock()
        self.bot.scroll_down = Mock(return_value=True)
        self.bot.settlement = Mock()
        self.bot.save_anomaly = Mock()
        for fast in fasts:
            fast.pending = None
            fast.activate = Mock(return_value=True)
        return patch('bot.bot.FastShop', side_effect=fasts)

    def test_stop_while_initial_wallet_is_unreadable_prevents_more_capture(self):
        self.dev.screenshot = Mock(return_value=Image.new('RGB', (1280, 720)))
        def pause(seconds):
            self.clock += seconds
            self.bot.request_stop()
            self.bot._check_stop()
        self.bot._pause.side_effect = pause
        with self.assertRaises(BotStopped):
            self.bot._start_fast_mode()
        self.dev.screenshot.assert_called_once_with()

    def test_second_flow_failure_recovers_fast_instead_of_switching_to_ordinary(self):
        first = Mock(scan_stock=Mock(side_effect=FastFlowError('first timeout')))
        second = Mock(scan_stock=Mock(side_effect=FastFlowError('second timeout')))
        third = Mock()
        with self.prepare_run([first, second, third]) as factory:
            self.bot.run()
        self.assertEqual(factory.call_count, 3)
        second.activate.assert_called_once_with(reconnect=True)
        third.activate.assert_called_once_with(reconnect=True)
        self.assertFalse(self.bot._fast_blocked)
        self.bot.scan_and_buy.assert_not_called()
        self.assertEqual(self.bot.end_status, 'completed')

    def test_persistent_flow_failure_has_a_finite_recovery_budget(self):
        fasts = [Mock(scan_stock=Mock(side_effect=FastFlowError('persistent timeout')))
                 for _ in range(4)]
        with self.prepare_run(fasts) as factory:
            self.bot.run()
        self.assertEqual(factory.call_count, 4)
        self.bot.scan_and_buy.assert_not_called()
        self.assertEqual(self.bot.end_status, 'failed')
        self.assertIn('连续三次恢复', self.bot.end_reason)

    def test_initial_transient_unreadable_frame_is_retried_without_blocking_fast(self):
        self.dev.screenshot = Mock(side_effect=[Image.new('RGB', (1280, 720)), self.shop])
        self.bot._fast = None
        self.assertTrue(self.bot._start_fast_mode())
        self.assertEqual(self.dev.screenshot.call_count, 2)
        self.assertFalse(self.bot._fast_blocked)

    def test_completed_new_fast_cycle_allows_later_independent_recovery(self):
        self.bot.cfg['max_refresh'] = 1
        first = Mock(scan_stock=Mock(side_effect=FastFlowError('first timeout')))
        second = Mock()
        def refreshed():
            self.bot.stats.refreshes += 1
            return True
        second.refresh.side_effect = refreshed
        with self.prepare_run([first, second]):
            self.bot.run()
        self.assertEqual(second.scan_stock.call_count, 2)
        self.assertEqual(self.bot._fast_failures, 0)
        self.assertIsNone(self.bot._fast_resumed_at)
        self.bot.v.set_frame(self.shop)
        self.bot._disable_fast_mode(FastFlowError('later independent interruption'))
        self.assertTrue(self.bot._fast_resume_pending)
        self.assertFalse(self.bot._fast_blocked)


if __name__ == '__main__':
    unittest.main()
