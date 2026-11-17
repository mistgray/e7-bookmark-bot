"""重启期间保留刷新结果、恢复后核对，以及公告正文变化的回归。"""
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch

from PIL import Image

from bot.bot import BookmarkBot,BotStopped
from bot.fast_shop import FastShop,FastFlowError

ROOT=Path(__file__).resolve().parents[1]


class RestartRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.directory=tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.dev=SimpleNamespace(stop_event=threading.Event(),fast_capture_active=True,
            screenshot=Mock(),tap=Mock(return_value=True),swipe=Mock(return_value=True),close=Mock())
        self.bot=BookmarkBot(self.dev,ROOT/'point_2026.lua',
            cfg={'save_dir':self.directory.name,'max_refresh':1},log=Mock())
        self.fast=FastShop(self.bot)
        self.fast.pending={'paid':True,'before':13050};self.fast.balance=13050
        self.bot._fast=self.fast
        with Image.open(ROOT/'tests/fixtures/announcement_header.png') as im:
            self.notice=Image.new('RGB',(1280,720),(25,27,39));self.notice.paste(im,(0,0))
        with Image.open(ROOT/'tests/fixtures/fast_shop_top.png') as im:self.shop=im.convert('RGB')
        self.clock=0.
        def pause(seconds):
            self.bot._check_stop();self.clock+=seconds
        self.bot._pause=Mock(side_effect=pause)
        clock=patch('bot.bot.time.monotonic',side_effect=lambda:self.clock)
        clock.start();self.addCleanup(clock.stop)

    def prepare_recovery(self):
        self.bot.v.set_frame(self.notice)
        self.fast.reader.read=Mock(return_value=None)
        self.bot._disable_fast_mode('refresh interrupted during game restart')
        self.assertIs(self.bot._pending_refresh,self.fast)
        self.assertIsNone(self.bot.v.img)
        self.assertIsNone(self.bot._fast)

    def test_announcement_content_does_not_change_detection(self):
        for color in ((181,182,186),(255,255,255),(0,0,0),(210,155,40)):
            with self.subTest(color=color):
                image=self.notice.copy();image.paste(color,(340,190,1160,645))
                self.bot.v.set_frame(image)
                self.assertEqual(self.bot.classify_page(),'announce')

    def test_header_colors_and_frame_are_required(self):
        image=self.notice.copy();image.paste((0,0,0),(340,60,660,130))
        self.bot.v.set_frame(image)
        self.assertFalse(self.bot._on_announcement())
        for path in ('fast_shop_top.png','fast_shop_bottom.png','daily_signin_header.png','collaboration_signin_header.png'):
            with Image.open(ROOT/'tests/fixtures'/path) as im:self.bot.v.set_frame(im.convert('RGB'))
            self.assertFalse(self.bot._on_announcement(),path)

    def test_disable_preserves_unknown_result_without_wait_or_game_actions(self):
        self.prepare_recovery()
        self.bot._pause.assert_not_called();self.dev.screenshot.assert_not_called()
        self.dev.tap.assert_not_called()
        self.assertFalse(self.bot.refresh())

    def test_confirmed_resource_change_is_counted_once_after_recovery(self):
        self.prepare_recovery()
        self.bot.v.set_frame(self.shop);self.bot.shop_ready=Mock(return_value=True)
        self.fast.reader.read.return_value=13047
        self.assertTrue(self.bot._confirm_recovered_refresh())
        self.assertTrue(self.bot._confirm_recovered_refresh())
        self.assertEqual(self.bot.stats.refreshes,1)
        self.assertEqual(self.bot.stats.spent_diamond,3)
        self.dev.tap.assert_not_called()

    def test_unchanged_quantity_is_not_proof_that_refresh_was_cancelled(self):
        self.prepare_recovery()
        self.bot.v.set_frame(self.shop);self.bot.shop_ready=Mock(return_value=True)
        self.dev.screenshot.return_value=self.shop
        self.fast.reader.read.return_value=13050
        self.assertFalse(self.bot._confirm_recovered_refresh(timeout=1))
        self.assertGreaterEqual(self.clock,1)
        self.assertGreaterEqual(self.dev.screenshot.call_count,3)
        self.assertIs(self.bot._pending_refresh,self.fast)
        self.assertIsNotNone(self.fast.pending)
        self.assertEqual(self.bot.stats.refreshes,0)
        self.assertEqual(self.bot.stats.spent_diamond,0)
        self.assertTrue(any('天空石余额' in call.args[0] for call in self.bot.log.call_args_list))
        self.assertNotIn('天空石不足',self.bot.end_reason)

    def test_delayed_resource_change_after_recovery_is_counted_once(self):
        for delay in (5, 10, 20):
            with self.subTest(delay=delay):
                self.clock = 0.
                self.bot.stats.refreshes = 0
                self.bot.stats.spent_diamond = 0
                self.fast.pending = {'paid': True, 'before': 13050}
                self.bot._pending_refresh = self.fast
                self.bot.v.set_frame(self.shop)
                self.bot.shop_ready = Mock(return_value=True)
                self.dev.screenshot.return_value = self.shop
                self.fast.reader.read = Mock(side_effect=lambda image:13050 if self.clock < delay else 13047)
                self.assertTrue(self.bot._confirm_recovered_refresh())
                self.assertTrue(self.bot._confirm_recovered_refresh())
                self.assertGreaterEqual(self.clock, delay)
                self.assertEqual(self.bot.stats.refreshes,1)
                self.assertEqual(self.bot.stats.spent_diamond,3)
                self.dev.tap.assert_not_called()

    def test_unexpected_quantity_stops_without_guessing_or_more_refreshes(self):
        self.prepare_recovery()
        self.bot.v.set_frame(self.shop);self.bot.shop_ready=Mock(return_value=True)
        self.dev.screenshot.return_value=self.shop
        self.fast.reader.read.return_value=13042
        self.assertFalse(self.bot._confirm_recovered_refresh(timeout=1))
        self.assertIn('13050 → 13042',self.bot.end_reason)
        self.assertEqual(self.bot.stats.refreshes,0)
        self.dev.tap.assert_not_called()

    def test_unchanged_loading_page_does_not_confirm_cancelled_refresh(self):
        self.prepare_recovery()
        self.dev.screenshot.return_value=self.notice
        self.fast.reader.read.return_value=13050
        self.assertFalse(self.bot._confirm_recovered_refresh(timeout=1))
        self.assertIsNotNone(self.bot._pending_refresh)
        self.assertEqual(self.bot.stats.refreshes,0)

    def test_stop_during_confirmation_preserves_pending_and_sends_no_input(self):
        self.prepare_recovery();self.dev.stop_event.set()
        with self.assertRaises(BotStopped):self.bot._confirm_recovered_refresh()
        self.assertIsNotNone(self.bot._pending_refresh)
        self.dev.tap.assert_not_called();self.dev.screenshot.assert_not_called()

    def test_refresh_failure_enters_full_recovery_before_result_confirmation(self):
        states={'initial':True,'refreshed':False,'recovered':False}
        self.fast.pending=None
        self.bot._start_fast_mode=Mock()
        self.bot.shop_ready=Mock(return_value=True);self.bot.in_shop=Mock(return_value=True)
        self.bot.settlement=Mock();self.bot.save_anomaly=Mock()
        def ensure_ready():
            self.bot.v.set_frame(self.shop)
            if states['refreshed']:
                self.clock+=30  # The original game recovery may take well beyond 15 seconds.
                states['recovered']=True
                self.fast.reader.read.return_value=13047
            return True
        self.bot.ensure_ready=Mock(side_effect=ensure_ready)
        self.fast.scan_stock=Mock()
        self.fast.can_paid_refresh=Mock(return_value=True)
        self.fast.reader.read=Mock(return_value=None)
        def interrupted_refresh():
            states['refreshed']=True
            self.fast.pending={'paid':True,'before':13050}
            self.bot.v.set_frame(self.notice)
            raise FastFlowError('new stock not available while game restarts')
        self.fast.refresh=Mock(side_effect=interrupted_refresh)
        scans=[]
        def scan():
            self.assertTrue(states['recovered'])
            self.assertEqual(self.bot.stats.refreshes,1)
            scans.append(self.bot._scroll_offset)
        self.bot.scan_and_buy=Mock(side_effect=scan)
        self.bot.scroll_down=Mock(return_value=True)
        self.bot.run()
        self.assertEqual(self.bot.end_status,'completed')
        self.assertEqual(self.bot.ensure_ready.call_count,2)
        self.assertEqual(scans,[0,290])
        self.assertEqual(self.bot.stats.spent_diamond,3)
        self.assertGreaterEqual(self.clock,30)
        self.dev.tap.assert_not_called()


if __name__=='__main__':unittest.main()
