"""服务器结果观察窗口及刷新截止时间；模拟设备与时间，不消耗资源。"""
from pathlib import Path
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image

from bot.bot import BookmarkBot, BotStopped
from bot.fast_shop import FastShop, FastFlowError

ROOT = Path(__file__).resolve().parents[1]


class SlowResponseTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        with Image.open(ROOT / 'tests/fixtures/fast_shop_top.png') as image:
            self.shop = image.convert('RGB')
        self.dev = SimpleNamespace(stop_event=threading.Event(), fast_capture_active=True,
            tap=Mock(return_value=True), screenshot=Mock(side_effect=lambda:self.shop.copy()))
        self.bot = BookmarkBot(self.dev, ROOT / 'point_2026.lua',
            cfg={'save_dir':self.directory.name}, log=Mock())
        self.bot.shop_ready = Mock(return_value=True)
        self.bot._persist_stats = Mock()
        self.bot.v.set_frame(self.shop)
        self.fast = FastShop(self.bot)
        self.fast.balance = 13050
        self.fast.pending = {'paid':True,'before':13050}
        self.clock = 0.
        def pause(seconds):
            self.bot._check_stop()
            # 核对秒级结果与截止时间，用半秒代表性观测替代数百张相同画面。
            self.clock += max(seconds, .5)
        self.bot._pause = Mock(side_effect=pause)
        timer = patch('bot.fast_shop.time.monotonic', side_effect=lambda:self.clock)
        timer.start()
        self.addCleanup(timer.stop)

    def test_paid_result_can_arrive_at_five_ten_or_twenty_seconds(self):
        for delay in (5, 10, 20):
            with self.subTest(delay=delay):
                self.clock = 0.
                self.fast.pending = {'paid':True,'before':13050}
                self.fast._pending_wait = None
                self.fast.reader.read = Mock(side_effect=lambda image:13050 if self.clock < delay else 13047)
                self.bot._persist_stats.reset_mock()
                self.bot.log.reset_mock()
                count = self.bot.stats.refreshes
                self.fast.confirm_pending()
                self.fast.confirm_pending()
                self.assertEqual(self.bot.stats.refreshes,count + 1)
                self.bot._persist_stats.assert_called_once_with()
                self.dev.tap.assert_not_called()
                notices = [c for c in self.bot.log.call_args_list if '游戏响应较慢' in c.args[0]]
                self.assertEqual(len(notices), int(delay > 8))

    def test_observing_same_pending_refresh_does_not_restart_its_timeout(self):
        self.fast.pending = None
        self.fast.reader.read = Mock(return_value=13050)
        self.fast.top_gate.ready = Mock(return_value=True)
        self.bot.v.cmp = Mock(return_value=(1,1))
        self.assertTrue(self.fast.refresh())
        self.assertIsNotNone(self.fast.pending)
        self.clock = 15
        with self.assertRaises(FastFlowError):
            self.fast.confirm_pending()
        self.assertGreaterEqual(self.clock,30)
        self.assertLess(self.clock,30.1)
        self.assertEqual(self.dev.tap.call_count,2)
        self.assertEqual(self.bot.stats.refreshes,0)
        self.assertIsNotNone(self.fast.pending)
        notices = [c for c in self.bot.log.call_args_list if '游戏响应较慢' in c.args[0]]
        self.assertEqual(len(notices),1)

    def test_stop_during_extended_refresh_observation_preserves_pending(self):
        self.fast.reader.read = Mock(return_value=13050)
        def pause(seconds):
            self.clock += max(seconds, .5)
            if self.clock >= 10:
                self.bot.request_stop()
            self.bot._check_stop()
        self.bot._pause.side_effect = pause
        with self.assertRaises(BotStopped):
            self.fast.confirm_pending()
        self.assertLess(self.clock,30)
        self.assertIsNotNone(self.fast.pending)
        self.assertEqual(self.bot.stats.refreshes,0)
        self.dev.tap.assert_not_called()

    def test_new_top_and_paid_result_can_be_delayed_twenty_seconds(self):
        for delay in (5, 10, 20):
            with self.subTest(delay=delay):
                self.clock = 0.
                self.fast.pending = None
                self.fast.balance = 13050
                self.fast.reader.read = Mock(side_effect=lambda image:13050 if self.clock < delay else 13047)
                self.fast.top_gate.ready = Mock(side_effect=lambda *args:self.clock >= delay)
                self.bot.v.cmp = Mock(return_value=(1,1))
                self.dev.tap.reset_mock()
                self.bot._persist_stats.reset_mock()
                count = self.bot.stats.refreshes
                self.assertTrue(self.fast.refresh())
                self.assertGreaterEqual(self.clock,delay)
                self.assertEqual(self.bot.stats.refreshes,count + 1)
                self.assertIsNone(self.fast.pending)
                self.assertEqual(self.dev.tap.call_count,2)
                self.bot._persist_stats.assert_called_once_with()
