"""免费刷新结果、付费分支及售罄对照；使用固定实测图，不连接游戏。"""
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from bot.bot import BookmarkBot, BotStopped
from bot.fast_shop import FastShop, FastFlowError
from bot.fast_vision import TOP_CENTERS, BOTTOM_CENTERS

ROOT = Path(__file__).resolve().parents[1]


class FreeRefreshTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dev = SimpleNamespace(stop_event=threading.Event(), fast_capture_active=True,
            screenshot=Mock(), close=Mock())
        self.bot = BookmarkBot(self.dev, ROOT / 'point_2026.lua',
            cfg={'save_dir': self.temp.name, 'result_timeout': .8}, log=Mock())
        self.bot._persist_stats = Mock()
        self.bot.shop_ready = Mock(return_value=True)
        self.bot.tap = Mock(return_value=True)
        self.bot.v.cmp = Mock(return_value=None)
        with Image.open(ROOT / 'tests/fixtures/fast_shop_top.png') as im:
            self.top = im.convert('RGB')
        self.dev.screenshot.return_value = self.top
        self.fast = FastShop(self.bot)
        self.bot._fast = self.fast
        self.fast.balance = 13047
        self.fast.old_top = self.top.copy()
        self.fast.old_top.paste(self.top.crop((550, 385, 650, 480)), (550, 95))
        self.clock = 0.
        def pause(seconds):
            self.bot._check_stop()
            self.clock += seconds
        self.bot._pause = Mock(side_effect=pause)
        timer = patch('bot.fast_shop.time.monotonic', side_effect=lambda: self.clock)
        timer.start()
        self.addCleanup(timer.stop)

    def same_stock_at_bottom(self):
        bottom = self.top.copy()
        for top, lower in zip(TOP_CENTERS[2:], BOTTOM_CENTERS[:2]):
            bottom.paste(self.top.crop((540, top - 90, 670, top + 5)), (540, lower - 90))
        return bottom

    def test_free_refresh_stays_fast_and_does_not_wait_for_missing_payment_popup(self):
        self.bot._refresh_ordinary = Mock()
        self.assertTrue(self.bot.refresh())
        self.assertIs(self.bot._fast, self.fast)
        self.assertEqual(self.bot.stats.refreshes, 1)
        self.assertEqual(self.bot.stats.spent_diamond, 0)
        self.assertLess(self.clock, 1)
        self.bot._refresh_ordinary.assert_not_called()
        self.bot.tap.assert_called_once_with('商店_立即更新')

    def test_unchanged_sky_without_new_stock_does_not_prove_free_refresh(self):
        self.fast.old_top = self.top.copy()
        with self.assertRaises(FastFlowError):
            self.fast.refresh()
        self.assertEqual(self.bot.stats.refreshes, 0)
        self.assertEqual(self.bot.stats.spent_diamond, 0)
        self.bot.tap.assert_called_once_with('商店_立即更新')

    def test_new_stock_without_stable_positions_is_not_counted(self):
        self.fast.upper_gate.update = Mock(return_value=False)
        with self.assertRaises(FastFlowError):
            self.fast.refresh()
        self.assertEqual(self.bot.stats.refreshes, 0)

    def test_obscured_shop_does_not_count_as_free_refresh(self):
        self.bot.shop_ready.return_value = False
        with self.assertRaises(FastFlowError):
            self.fast.refresh()
        self.assertEqual(self.bot.stats.refreshes, 0)

    def test_changed_or_unreadable_sky_does_not_count_as_free_refresh(self):
        for quantity in (13044, None):
            with self.subTest(quantity=quantity):
                self.clock = 0.
                self.fast.reader.read = Mock(return_value=quantity)
                with self.assertRaises(FastFlowError):
                    self.fast.refresh()
                self.assertEqual(self.bot.stats.refreshes, 0)

    def test_sold_top_rows_use_post_purchase_bottom_comparison(self):
        self.fast.purchased = {1, 2}
        self.fast.old_bottom = self.same_stock_at_bottom()
        self.assertFalse(self.fast.changed_unpurchased_row(self.top))
        # 同一商品位的旧库存与新库存不同；底屏对照取于购买完成后。
        self.fast.old_bottom.paste(self.top.crop((563, 110, 637, 170)), (563, 182))
        self.assertTrue(self.fast.changed_unpurchased_row(self.top))
        self.assertTrue(self.fast.refresh())
        self.assertEqual(self.bot.stats.refreshes, 1)
        self.assertEqual(self.bot.stats.spent_diamond, 0)

    def test_only_sold_appearance_or_lower_rows_loading_does_not_prove_new_stock(self):
        self.fast.purchased = {1, 2}
        self.fast.old_bottom = self.same_stock_at_bottom()
        self.fast.old_top.paste((0, 0, 0), (550, 385, 650, 625))
        with self.assertRaises(FastFlowError):
            self.fast.refresh()
        self.assertEqual(self.bot.stats.refreshes, 0)

    def test_paid_popup_still_confirms_once_and_counts_three_sky(self):
        self.bot.v.cmp.side_effect = [(1, 1)]
        self.fast.reader.read = Mock(return_value=13044)
        self.fast.top_gate.ready = Mock(return_value=True)
        self.assertTrue(self.fast.refresh())
        self.assertEqual(self.bot.stats.refreshes, 1)
        self.assertEqual(self.bot.stats.spent_diamond, 3)
        self.assertEqual([x.args[0] for x in self.bot.tap.call_args_list],
                         ['商店_立即更新', '商店_刷新弹窗_确认'])
        self.fast.observe_refresh()
        self.assertEqual(self.bot.stats.refreshes, 1)

    def test_stop_during_free_confirmation_never_counts_or_confirms_payment(self):
        self.bot._pause.side_effect = BotStopped()
        with self.assertRaises(BotStopped):
            self.fast.refresh()
        self.assertEqual(self.bot.stats.refreshes, 0)
        self.bot.tap.assert_called_once_with('商店_立即更新')


if __name__ == '__main__':
    unittest.main()
