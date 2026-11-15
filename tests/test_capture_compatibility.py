"""原生接口故障与游戏慢响应分开处理；模拟时间、接口和设备，不连接模拟器。"""
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from bot.bot import BookmarkBot, BotStopped
from bot.capture import CaptureUnavailable
from bot.device import Device
from bot.fast_shop import FastShop, FastFlowError
from bot.purchase import PurchaseEvidence
from bot.fast_vision import load_assets

ROOT = Path(__file__).resolve().parents[1]


class CaptureCompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        with Image.open(ROOT / 'tests/fixtures/fast_shop_top.png') as image:
            self.top = image.convert('RGB')
        with Image.open(ROOT / 'tests/fixtures/fast_shop_bottom.png') as image:
            self.bottom = image.convert('RGB')
        self.frame = self.top
        self.clock = 0.
        timer = patch('bot.device.time.monotonic', side_effect=lambda:self.clock)
        timer.start()
        self.addCleanup(timer.stop)
        self.dev = Device.__new__(Device)
        self.dev.index = 0
        self.dev.mgr = Path('MuMu/nx_main/MuMuManager.exe')
        self.dev.stop_event = threading.Event()
        self.dev.log = Mock()
        self.dev._native_capture = None
        self.dev._fast_capture_attempted = False
        self.dev.tap = Mock(return_value=True)
        self.dev._screenshot_adb = Mock(side_effect=self.adb_frame)
        self.native = SimpleNamespace(read=Mock(side_effect=lambda:self.frame.copy()), close=Mock())
        self.factory = patch('bot.capture.MuMuCapture', return_value=self.native).start()
        self.addCleanup(patch.stopall)
        self.bot = BookmarkBot(self.dev, ROOT / 'point_2026.lua',
            cfg={'save_dir':self.directory.name}, log=Mock())
        self.bot._persist_stats = Mock()
        self.bot.shop_ready = Mock(return_value=True)
        self.bot.v.set_frame(self.top)
        def pause(seconds):
            self.bot._check_stop()
            self.clock += seconds
        self.bot._pause = Mock(side_effect=pause)
        self.fast = FastShop(self.bot)
        self.bot._fast = self.fast

    def adb_frame(self):
        self.clock += .35
        return self.frame.copy()

    def prepare_scan(self):
        self.bot.iter_targets = Mock(side_effect=lambda region:iter(()))
        self.fast._reference = Mock()
        def swipe(*args, **kwargs):
            self.frame = self.bottom
            return True
        self.dev.swipe = Mock(side_effect=swipe)

    def test_native_loss_completes_full_scan_with_slower_adb_without_changing_mode(self):
        self.assertTrue(self.fast.activate())
        self.native.read.side_effect = RuntimeError('interface disconnected')
        self.prepare_scan()
        self.fast.scan_stock()
        self.assertIs(self.bot._fast, self.fast)
        self.assertFalse(self.bot._fast_blocked)
        self.assertFalse(self.dev.fast_capture_active)
        self.assertGreaterEqual(self.dev._screenshot_adb.call_count, 8)
        self.assertEqual(self.dev.swipe.call_count, 1)
        self.dev.tap.assert_not_called()
        self.assertEqual(self.bot.stats.refreshes, 0)
        self.assertEqual(self.fast._capture_source[0], 'adb')

    def test_missing_native_interface_still_activates_fast_from_fresh_adb(self):
        self.factory.side_effect = CaptureUnavailable('SDK absent')
        self.bot._fast = None
        self.assertTrue(self.bot._start_fast_mode())
        self.assertEqual(self.bot._fast.balance, 13047)
        self.assertFalse(self.bot._fast_blocked)
        self.clock = 100
        self.assertFalse(self.dev.start_fast_capture(retry=True))
        self.factory.assert_called_once()
        self.dev.tap.assert_not_called()

    def test_retries_are_spaced_and_only_resume_native_after_a_valid_read(self):
        self.assertTrue(self.fast.activate())
        self.native.read.side_effect = RuntimeError('interface disconnected')
        self.fast.snap()
        self.native.read.side_effect = lambda:self.frame.copy()
        self.clock = 29
        self.assertFalse(self.dev.start_fast_capture(retry=True))
        self.assertEqual(self.factory.call_count, 1)
        self.clock = 31
        self.assertTrue(self.dev.start_fast_capture(retry=True))
        self.fast.snap()
        self.assertEqual(self.factory.call_count, 2)
        self.assertTrue(self.dev.fast_capture_active)
        self.assertEqual(self.fast._capture_source[0], 'native')

    def test_safe_new_scan_can_restore_native(self):
        self.assertTrue(self.fast.activate())
        self.native.read.side_effect = RuntimeError('interface disconnected')
        self.fast.snap()
        self.clock = 31
        self.native.read.side_effect = lambda:self.frame.copy()
        self.prepare_scan()
        self.fast.scan_stock()
        self.assertTrue(self.dev.fast_capture_active)
        self.assertEqual(self.factory.call_count, 2)
        self.assertIs(self.bot._fast, self.fast)
        self.dev.tap.assert_not_called()

    def test_scan_does_not_reconnect_native_with_an_unconfirmed_transaction(self):
        for transaction in ('refresh', 'purchase'):
            with self.subTest(transaction=transaction):
                self.fast.pending = {'paid':True, 'before':13050} if transaction == 'refresh' else None
                self.bot._pending_purchase = {} if transaction == 'purchase' else None
                with patch.object(self.dev, 'start_fast_capture') as start:
                    with patch.object(self.fast, 'snap', side_effect=FastFlowError('end test before input')):
                        with self.assertRaises(FastFlowError):
                            self.fast.scan_stock()
                start.assert_not_called()
        self.dev.tap.assert_not_called()

    def test_source_change_resets_position_samples_instead_of_mixing_them(self):
        self.assertTrue(self.fast.activate())
        self.fast.snap()
        self.assertFalse(self.fast.upper_gate.update(self.top, True, self.clock))
        self.native.read.side_effect = RuntimeError('interface disconnected')
        self.fast.snap()
        self.assertFalse(self.fast.upper_gate.update(self.top, True, self.clock))
        self.fast.snap()
        self.assertTrue(self.fast.upper_gate.update(self.top, True, self.clock))
        # Reopening also resets samples and restores the original native interval.
        self.clock = 31
        self.native.read.side_effect = lambda:self.frame.copy()
        self.assertTrue(self.dev.start_fast_capture(retry=True))
        self.fast.snap()
        self.assertFalse(self.fast.upper_gate.update(self.top, True, self.clock))
        self.assertEqual(self.fast.upper_gate.max_gap, .20)

    def test_slow_adb_does_not_accept_a_scrolled_or_obscured_frame(self):
        self.fast.snap()
        self.assertFalse(self.fast.upper_gate.update(self.top, True, self.clock))
        moved = self.top.copy()
        moved.paste(self.top.crop((540, 80, 1250, 710)), (540, 86))
        self.frame = moved
        self.fast.snap()
        self.assertFalse(self.fast.upper_gate.update(moved, True, self.clock))
        self.frame = self.top
        self.fast.snap()
        self.assertFalse(self.fast.upper_gate.update(self.top, False, self.clock))
        self.fast.snap()
        self.assertFalse(self.fast.upper_gate.update(self.top, True, self.clock))

    def test_very_long_gap_still_requires_new_position_samples(self):
        self.fast.snap()
        self.assertFalse(self.fast.upper_gate.update(self.top, True, self.clock))
        self.clock += 5
        self.fast.snap()
        self.assertFalse(self.fast.upper_gate.update(self.top, True, self.clock))

    def test_failed_native_and_adb_frame_discards_old_frame_and_keeps_pending_refresh(self):
        self.assertTrue(self.fast.activate())
        self.fast.pending = {'paid':True, 'before':13050}
        self.native.read.side_effect = RuntimeError('interface disconnected')
        self.dev._screenshot_adb.side_effect = None
        self.dev._screenshot_adb.return_value = None
        with self.assertRaises(FastFlowError):
            self.fast.snap()
        self.assertIsNone(self.bot.v.img)
        self.assertIsNone(self.bot._frame_source)
        self.assertIsNotNone(self.fast.pending)
        self.assertEqual(self.bot.stats.refreshes, 0)
        self.dev.tap.assert_not_called()

    def test_wrong_adb_dimensions_cannot_scan_or_confirm_refresh(self):
        self.frame = Image.new('RGB', (720, 1280))
        self.fast.pending = {'paid':True, 'before':13050}
        with self.assertRaisesRegex(FastFlowError, '尺寸不符'):
            self.fast.snap()
        self.assertEqual(self.bot.stats.refreshes, 0)
        self.assertIsNotNone(self.fast.pending)
        self.dev.tap.assert_not_called()

    def test_refresh_dispatch_does_not_switch_business_flow_due_to_adb_source(self):
        self.fast.refresh = Mock(return_value=True)
        self.assertTrue(self.bot.refresh())
        self.fast.refresh.assert_called_once_with()
        self.assertIs(self.bot._fast, self.fast)
        self.assertFalse(self.bot._fast_blocked)

    def test_adb_confirms_pending_debit_once_without_another_payment(self):
        self.fast.pending = {'paid':True, 'before':13050}
        self.fast.confirm_pending()
        self.fast.confirm_pending()
        self.assertEqual(self.bot.stats.refreshes, 1)
        self.assertEqual(self.bot.stats.spent_diamond, 3)
        self.bot._persist_stats.assert_called_once_with()
        self.dev.tap.assert_not_called()

    def test_adb_new_top_can_be_read_before_balance_changes_then_counts_once(self):
        old = self.top.copy()
        old.paste(self.top.crop((550, 385, 650, 480)), (550, 95))
        old.paste(self.top.crop((550, 530, 650, 625)), (550, 240))
        self.fast.old_top = old
        self.fast.balance = 13050
        self.fast.reader.read = Mock(side_effect=lambda image:13050 if self.clock < 2 else 13047)
        self.bot.v.cmp = Mock(return_value=(1, 1))
        self.assertTrue(self.fast.refresh())
        self.assertLess(self.clock, 2)
        self.assertIsNotNone(self.fast.pending)
        self.assertEqual(self.bot.stats.refreshes, 0)
        self.fast.confirm_pending()
        self.assertEqual(self.bot.stats.refreshes, 1)
        self.assertEqual(self.bot.stats.spent_diamond, 3)
        self.assertEqual(self.dev.tap.call_count, 2)
        self.assertIs(self.bot._fast, self.fast)

    def test_free_refresh_uses_adb_stable_frames_without_opening_payment(self):
        self.fast.old_top = self.top.copy()
        self.fast.old_top.paste(self.top.crop((550, 385, 650, 480)), (550, 95))
        self.fast.balance = 13047
        self.bot.v.cmp = Mock(return_value=None)
        self.assertTrue(self.fast.refresh())
        self.assertEqual(self.bot.stats.refreshes, 1)
        self.assertEqual(self.bot.stats.spent_diamond, 0)
        self.assertEqual(self.dev.tap.call_count, 1)
        self.assertGreaterEqual(self.dev._screenshot_adb.call_count, 2)
        self.assertIs(self.bot._fast, self.fast)

    def test_native_loss_during_purchase_wait_still_records_only_one_payment(self):
        self.assertTrue(self.fast.activate())
        self.bot.wait_for = Mock(return_value=True)
        sold = self.top.copy()
        sold.paste(Image.fromarray(load_assets().count_zero).convert('RGB'), (1090, 439))
        self.frame = sold
        self.native.read.side_effect = [sold.copy(), RuntimeError('interface disconnected')]
        self.assertTrue(self.bot._buy('mul_神秘奖牌', (593, 421), (1180, 469),
                                      (540, 370, 670, 510)))
        self.assertEqual(self.bot.stats.found['mul_神秘奖牌'], 1)
        self.assertEqual(self.bot.stats.spent_gold, 280000)
        self.assertEqual(self.dev.tap.call_count, 2)
        self.assertEqual(self.dev._screenshot_adb.call_count, 2)
        self.bot._persist_stats.assert_called_once_with(purchase='mul_神秘奖牌')
        self.assertIs(self.bot._fast, self.fast)

    def test_network_result_delayed_twenty_seconds_keeps_native_capture(self):
        self.assertTrue(self.fast.activate())
        # 本项检查慢响应不切换截图后端；行位置的短间隔稳定性由其他用例覆盖。
        def observe_pause(seconds):
            self.bot._check_stop()
            self.clock += max(seconds, .5)
        self.bot._pause.side_effect = observe_pause
        old = self.top.copy()
        old.paste(self.top.crop((550, 385, 650, 480)), (550, 95))
        old.paste(self.top.crop((550, 530, 650, 625)), (550, 240))
        self.fast.old_top = old
        self.fast.balance = 13050
        self.fast.reader.read = Mock(side_effect=lambda image:13050 if self.clock < 20 else 13047)
        self.native.read.side_effect = lambda:(old if self.clock < 20 else self.top).copy()
        self.bot.v.cmp = Mock(return_value=(1, 1))
        self.assertTrue(self.fast.refresh())
        self.assertGreaterEqual(self.clock, 20)
        self.assertEqual(self.bot.stats.refreshes, 1)
        self.assertTrue(self.dev.fast_capture_active)
        self.factory.assert_called_once()
        self.dev._screenshot_adb.assert_not_called()
        self.assertEqual(self.dev.tap.call_count, 2)

    def test_stop_before_safe_retry_or_new_capture_performs_no_work(self):
        self.dev.stop_event.set()
        with self.assertRaises(BotStopped):
            self.fast.scan_stock()
        self.factory.assert_not_called()
        self.dev._screenshot_adb.assert_not_called()
        self.dev.tap.assert_not_called()

    def test_stop_during_native_failure_does_not_start_adb(self):
        self.assertTrue(self.fast.activate())
        def interrupted():
            self.dev.stop_event.set()
            raise RuntimeError('interface disconnected')
        self.native.read.side_effect = interrupted
        with self.assertRaises(BotStopped):
            self.fast.snap()
        self.assertIsNone(self.bot.v.img)
        self.dev._screenshot_adb.assert_not_called()

    def test_purchase_sold_samples_are_restarted_when_capture_source_changes(self):
        sold = self.top.copy()
        sold.paste(Image.fromarray(load_assets().count_zero).convert('RGB'), (1090, 439))
        evidence = PurchaseEvidence(self.top, (1180, 469))
        self.assertFalse(evidence.observe(sold.copy(), 0, source=('native', 1)))
        self.assertFalse(evidence.observe(sold.copy(), .4, source=('adb', 2)))
        self.assertTrue(evidence.observe(sold.copy(), .8, source=('adb', 2)))


if __name__ == '__main__':
    unittest.main()
