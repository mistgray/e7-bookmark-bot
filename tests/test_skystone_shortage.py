"""余额不足的弹窗使用实拍文字区域，设备与刷新点击均为离线模拟。"""
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from bot.bot import BookmarkBot, REFRESH_POPUP, SHOP_MARKS, SKYSTONE_SHORTAGE_MESSAGE
from bot.fast_shop import FastShop
from bot.history import record_stats
from bot.records import DataStore
from bot.vision import rgb


ROOT = Path(__file__).resolve().parents[1]


class SkystoneShortageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = DataStore(Path(temp.name))
        self.addCleanup(self.store.close)
        self.dev = SimpleNamespace(stop_event=threading.Event(), screenshot=Mock(),
                                   tap=Mock(return_value=True), close=Mock())
        self.bot = BookmarkBot(self.dev, ROOT / "point_2026.lua",
                               cfg={"save_dir": temp.name, "max_refresh": 4}, log=Mock())
        self.shop = Image.new("RGB", (1280, 720), (30, 30, 30))
        self.confirm = self.shop.copy()
        for image, marks in ((self.shop, SHOP_MARKS), (self.confirm, (REFRESH_POPUP,))):
            for mark in marks:
                for x, y, color in self.bot.p["cmp"][mark]:
                    image.putpixel((x, y), rgb(color))
        with Image.open(ROOT / "tests/fixtures/skystone_shortage_text.png") as image:
            self.popup = Image.new("RGB", (1280, 720), (14, 24, 36))
            self.popup.paste(image, (535, 115))

    def test_requires_both_text_regions(self):
        title_only = self.popup.copy()
        title_only.paste((10, 20, 30), (554, 204, 726, 281))
        for frame in (self.shop, self.confirm, title_only):
            self.bot.v.set_frame(frame)
            self.assertFalse(self.bot._on_skystone_purchase_prompt())
        self.bot.v.set_frame(self.popup)
        self.assertTrue(self.bot._on_skystone_purchase_prompt())

    def test_shortage_on_startup_is_detected_before_input(self):
        self.dev.wait_foreground = Mock(return_value=True)
        self.dev.screenshot.return_value = self.popup
        self.bot.run()
        self.assertEqual(self.bot.end_status, "stopped")
        self.dev.tap.assert_not_called()

    def test_both_modes_stop_before_repeating_refresh_and_keep_confirmed_stats(self):
        for fast_mode in (False, True):
            for after_confirm in (False, True):
                with self.subTest(fast_mode=fast_mode, after_confirm=after_confirm):
                    self._run_with_shortage(fast_mode, after_confirm)

    def _run_with_shortage(self, fast_mode, after_confirm):
        # Each case uses a new run, including its own retained stats.
        session = self.store.start_run("real", 4, "gui")
        bot = BookmarkBot(self.dev, ROOT / "point_2026.lua",
                          cfg={"session": session, "max_refresh": 4, "fast_mode": fast_mode},
                          log=session.log)
        bot.stats.refreshes = 1
        bot.stats.spent_diamond = 3
        bot.stats.found["mul_誓约书签"] = 1
        bot.stats.spent_gold = 184000
        self.dev.tap.reset_mock()
        frames = [self.shop]
        if after_confirm:
            frames.append(self.confirm)
        frames.append(self.popup)
        self.dev.screenshot.side_effect = frames
        bot.ensure_ready = Mock(side_effect=bot.snap)
        bot.scan_and_buy = Mock()
        bot.scroll_down = Mock(return_value=True)
        bot.save_anomaly = Mock()
        bot._start_fast_mode = Mock()
        if fast_mode:
            bot._fast = FastShop(bot)
            bot._fast.balance = 2
            bot._fast.scan_stock = Mock()
            bot._fast.reader.read = Mock(side_effect=AssertionError("read obscured balance"))
        with patch("bot.bot.time.sleep"):
            bot.run()
        session.finish(bot.stats.as_dict(), bot.end_status, bot.end_reason)

        self.assertEqual(bot.end_status, "stopped")
        self.assertEqual(bot.end_reason, "")
        bot.ensure_ready.assert_called_once()
        bot.save_anomaly.assert_not_called()
        taps = ["商店_立即更新"]
        if after_confirm:
            taps.append("商店_刷新弹窗_确认")
        self.assertEqual([c.args for c in self.dev.tap.call_args_list],
                         [bot.p["xy"][name] for name in taps])
        self.assertIn(SKYSTONE_SHORTAGE_MESSAGE, session.log_path.read_text(encoding="utf-8"))
        record = self.store.history_record(session.id)
        self.assertEqual((record["refreshes"], record["diamonds"], record["bookmarks"], record["gold"]),
                         (1, 3, 1, 184000))
        self.assertEqual(record_stats(record)["stop_cause"], "insufficient_skystones")
        self.assertIn(session.id, [row["id"] for row in self.store.history_page()["rows"]])
